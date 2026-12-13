"""The local Orion service.

A WebSocket API on loopback for the desktop app and the CLI. It owns the
conversation state, runs the orchestrator, asks the user for approval before a
write or an execute step, and reports real subsystem status.

Messages are JSON objects with a ``type``. Every reply is JSON too. The old
desktop client's ``hud_register``/``command`` messages still work, so the orb
keeps talking to a real model while the app is upgraded.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .agents import AGENTS, Orchestrator
from .computer import ComputerDriver
from .config import Config
from .memory import MemoryStore
from .pqc import status as pqc_status
from .providers import ModelRouter, ProviderError
from .scheduler import Scheduler
from .tools import Toolbox
from .voice import VoiceEngine
from .wsserver import WebSocketConnection, WebSocketError

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


@dataclass(eq=False)
class Client:
    conn: WebSocketConnection
    conversation: str = ""
    legacy: bool = False
    closed: bool = False
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    sender: Optional[asyncio.Task] = None

    def emit(self, kind: str, payload: Dict[str, Any]) -> None:
        if not self.closed:
            message = dict(payload)
            message["type"] = kind
            self.queue.put_nowait(message)


class OrionServer:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.memory = MemoryStore(config.data_dir / "memory.db")
        self.router = ModelRouter(config)
        self.voice = VoiceEngine(config)
        self.computer = ComputerDriver(config, config.tool_root())
        self.toolbox = Toolbox(config, self.memory, self.computer, self.voice)
        self.orchestrator = Orchestrator(config, self.router, self.memory, self.toolbox, self.voice)
        self.scheduler = Scheduler(config.data_dir / "schedules.db")
        self.clients: set[Client] = set()
        self.cancels: Dict[str, asyncio.Event] = {}
        self.approvals: Dict[str, asyncio.Future] = {}
        self.tasks: Dict[str, asyncio.Task] = {}
        self._health: tuple[float, List[Dict[str, Any]]] = (0.0, [])
        self._server: Optional[asyncio.AbstractServer] = None
        self.started_at = time.time()
        self._writer_task: Optional[asyncio.Task] = None
        self.token = os.environ.get(str(config.get("server.token_env") or "ORION_TOKEN"), "").strip()

    # -- lifecycle -----------------------------------------------------
    async def start(self, host: Optional[str] = None, port: Optional[int] = None) -> int:
        host = host or str(self.config.get("server.host") or "127.0.0.1")
        port = int(port or self.config.get("server.port") or 8767)
        if host not in LOOPBACK and not self.token:
            raise RuntimeError("refusing to listen on a non-loopback address without ORION_TOKEN")
        self._server = await asyncio.start_server(self._handle, host, port, limit=2 * 1024 * 1024)
        socket = self._server.sockets[0] if self._server.sockets else None
        bound = socket.getsockname()[1] if socket else port
        self.scheduler.start(self._scheduled)
        return int(bound)

    async def stop(self) -> None:
        for client in list(self.clients):
            await self._drop(client)
        for task in list(self.tasks.values()):
            task.cancel()
        await self.scheduler.stop()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self.memory.close()
        self.scheduler.close()

    async def serve_forever(self, host: Optional[str] = None, port: Optional[int] = None) -> None:
        bound = await self.start(host, port)
        print(json.dumps({"event": "ready", "host": host or "127.0.0.1", "port": bound,
                          "pid": os.getpid()}), flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            await self.stop()

    # -- connection ----------------------------------------------------
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        client = Client(conn=WebSocketConnection(reader, writer, str(peer)))
        try:
            await client.conn.handshake(self._origin_allowed)
        except (WebSocketError, ConnectionError, OSError):
            return
        client.sender = asyncio.create_task(self._sender(client), name=f"orion-send-{id(client)}")
        self.clients.add(client)
        try:
            while True:
                raw = await client.conn.recv()
                if raw is None:
                    break
                try:
                    message = json.loads(raw)
                except ValueError:
                    client.emit("error", {"message": "the message is not valid JSON"})
                    continue
                if not isinstance(message, dict):
                    client.emit("error", {"message": "the message must be an object"})
                    continue
                try:
                    await self._dispatch(client, message)
                except Exception as exc:  # noqa: BLE001 - reported to the client
                    client.emit("error", {"message": f"{type(exc).__name__}: {exc}"})
        except (ConnectionError, OSError, WebSocketError):
            pass
        finally:
            await self._drop(client)

    async def _drop(self, client: Client) -> None:
        if client.closed:
            return
        client.closed = True
        self.clients.discard(client)
        if client.sender is not None:
            client.sender.cancel()
        try:
            await client.conn.close()
        except (OSError, WebSocketError):
            pass

    def _origin_allowed(self, origin: str) -> bool:
        value = origin.lower()
        return value.startswith(("app://", "file://", "http://127.0.0.1", "http://localhost", "https://127.0.0.1"))

    async def _sender(self, client: Client) -> None:
        try:
            while not client.closed:
                message = await client.queue.get()
                if client.legacy and message.get("type") == "assistant_done" and message.get("text"):
                    await client.conn.send_json({"type": "feed", "speaker": "ORION", "text": message["text"]})
                await client.conn.send_json(message)
        except (ConnectionError, OSError, WebSocketError, asyncio.CancelledError):
            pass

    async def _broadcast(self, kind: str, payload: Dict[str, Any]) -> None:
        for client in list(self.clients):
            client.emit(kind, payload)

    # -- dispatch ------------------------------------------------------
    async def _dispatch(self, client: Client, message: Dict[str, Any]) -> None:
        kind = str(message.get("type") or "")
        if kind == "hud_register":
            client.legacy = True
            client.conversation = client.conversation or uuid.uuid4().hex
            client.emit("status", await self.status_report())
            return
        if kind == "hello":
            if self.token and str(message.get("token") or "") != self.token:
                client.emit("token_required", {"message": "this engine needs ORION_TOKEN"})
                await asyncio.sleep(0.05)
                await self._drop(client)
                return
            client.legacy = False
            client.conversation = str(message.get("conversation") or uuid.uuid4().hex)
            self.memory.ensure_conversation(client.conversation, str(message.get("title") or ""))
            client.emit("hello_ack", {
                "conversation": client.conversation,
                "capabilities": ["streaming", "tools", "memory", "agents", "tasks", "voice"],
                "agents": [spec.spec() for spec in AGENTS.values()],
                "status": await self.status_report(),
            })
            return
        if kind == "ping":
            client.emit("pong", {"at": time.time()})
            return
        if kind == "status":
            client.emit("status", await self.status_report())
            return
        if kind == "command":
            if self.token and not client.conversation:
                client.emit("token_required", {"message": "send hello with the token first"})
                return
            await self._command(client, message)
            return
        if kind == "cancel":
            await self._cancel(client, message)
            return
        if kind == "approve":
            await self._approve(message)
            return
        if kind == "models":
            client.emit("models", {"providers": await self.provider_health(), "active": self.router.status()})
            return
        if kind == "model.select":
            try:
                self.router.select(str(message.get("provider") or ""), str(message.get("model") or ""))
            except ProviderError as exc:
                client.emit("error", {"message": str(exc)})
                return
            client.emit("models", {"providers": await self.provider_health(), "active": self.router.status()})
            return
        if kind in ("memory.list", "memory.search", "memory.save", "memory.delete"):
            await self._memory(client, kind, message)
            return
        if kind == "history":
            conversation = str(message.get("conversation") or client.conversation)
            client.emit("history", {"conversation": conversation, "messages": self.memory.history(conversation, 100)})
            return
        if kind.startswith("tasks."):
            await self._tasks(client, kind, message)
            return
        if kind == "voice.status":
            client.emit("voice", self.voice.status())
            return
        if kind == "voice.speak":
            client.emit("voice", self.voice.speak(str(message.get("text") or "")))
            return
        if kind == "voice.stop":
            client.emit("voice", {"stopped": self.voice.stop()})
            return
        if kind == "config.get":
            client.emit("config", {"data": self.config.data})
            return
        if kind == "config.set":
            key = str(message.get("key") or "")
            if key not in ("routing.allow_cloud", "routing.preferred_provider", "routing.mode",
                           "computer.allow", "voice.wake_word_enabled", "voice.voice", "voice.rate"):
                client.emit("error", {"message": f"{key} cannot be set from the app"})
                return
            self.config.set(key, message.get("value"))
            client.emit("config", {"data": self.config.data})
            return
        if kind == "security.status":
            client.emit("security", pqc_status())
            return
        client.emit("error", {"message": f"unknown message type {kind!r}"})

    # -- commands ------------------------------------------------------
    async def _command(self, client: Client, message: Dict[str, Any]) -> None:
        text = str(message.get("text") or "").strip()
        if not text:
            client.emit("error", {"message": "the command is empty"})
            return
        conversation = client.conversation or str(message.get("conversation") or uuid.uuid4().hex)
        client.conversation = conversation
        self.memory.ensure_conversation(conversation, text[:80])
        # Echo the user's turn so every client shows it in the same order as the
        # reply. The assistant handler does the same for its own messages.
        client.emit("feed", {"speaker": "USER", "text": text})
        running = self.tasks.get(conversation)
        if running is not None and not running.done():
            client.emit("error", {"message": "a task is already running in this conversation", "conversation": conversation})
            return
        permissions = set(message.get("permissions") or ["read"])
        cancel = asyncio.Event()
        self.cancels[conversation] = cancel
        client.emit("status", {"activity": "thinking", "conversation": conversation, "agent": None})
        task = asyncio.create_task(
            self._respond(client, text, conversation, permissions, cancel),
            name=f"orion-turn-{conversation[:8]}",
        )
        self.tasks[conversation] = task
        task.add_done_callback(lambda _task: self.tasks.pop(conversation, None))

    async def _respond(self, client: Client, text: str, conversation: str, permissions: set,
                       cancel: asyncio.Event) -> None:
        emit = client.emit
        try:
            result = await self.orchestrator.respond(
                text, conversation, emit=emit, cancel=cancel, permissions=permissions,
                approve=lambda tool, args, reason: self._request_approval(client, tool, args, reason),
            )
            if result.get("ok") and self.config.get("voice.speak_replies") and self.voice.tts_backend():
                self.voice.speak(str(result.get("text") or ""))
        finally:
            self.cancels.pop(conversation, None)
            for other in list(self.clients):
                if other is client:
                    other.emit("status", {"activity": "idle", "conversation": conversation})

    async def _cancel(self, client: Client, message: Dict[str, Any]) -> None:
        conversation = str(message.get("conversation") or client.conversation)
        event = self.cancels.get(conversation)
        if event is None:
            client.emit("status", {"activity": "idle", "conversation": conversation})
            return
        event.set()
        client.emit("status", {"activity": "stopping", "conversation": conversation})

    # -- approvals -----------------------------------------------------
    async def _request_approval(self, client: Client, tool: str, args: Dict[str, Any], reason: str) -> bool:
        identifier = uuid.uuid4().hex
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.approvals[identifier] = future
        client.emit("approval_request", {"id": identifier, "tool": tool, "args": args, "reason": reason})
        try:
            return bool(await asyncio.wait_for(future, timeout=300))
        except asyncio.TimeoutError:
            return False
        finally:
            self.approvals.pop(identifier, None)

    async def _approve(self, message: Dict[str, Any]) -> None:
        identifier = str(message.get("id") or "")
        future = self.approvals.get(identifier)
        if future is None or future.done():
            return
        future.set_result(bool(message.get("allow")))

    # -- memory and tasks ----------------------------------------------
    async def _memory(self, client: Client, kind: str, message: Dict[str, Any]) -> None:
        try:
            if kind == "memory.list":
                client.emit("memory", {"items": self.memory.list(message.get("kind"), int(message.get("limit") or 50))})
            elif kind == "memory.search":
                client.emit("memory", {"items": self.memory.search(str(message.get("query") or ""), int(message.get("limit") or 10))})
            elif kind == "memory.save":
                item = self.memory.save(str(message.get("text") or ""), str(message.get("kind") or "fact"),
                                        message.get("tags") or [], "user")
                client.emit("memory", {"saved": item})
            else:
                client.emit("memory", {"deleted": self.memory.delete(str(message.get("id") or ""))})
        except (ValueError, KeyError) as exc:
            client.emit("error", {"message": str(exc)})

    async def _tasks(self, client: Client, kind: str, message: Dict[str, Any]) -> None:
        if kind == "tasks.list":
            client.emit("tasks", {"schedules": self.scheduler.list(), "status": self.scheduler.status(),
                                  "runs": self.scheduler.history(None, 10)})
        elif kind == "tasks.add":
            schedule = self.scheduler.add(
                str(message.get("name") or "Scheduled task"),
                str(message.get("prompt") or ""),
                int(message.get("interval_s") or 3600),
                str(message.get("agent") or ""),
            )
            client.emit("tasks", {"added": schedule, "schedules": self.scheduler.list()})
        elif kind == "tasks.remove":
            removed = self.scheduler.remove(str(message.get("id") or ""))
            client.emit("tasks", {"removed": removed, "schedules": self.scheduler.list()})
        elif kind == "tasks.run":
            result = await self.scheduler.run_now(str(message.get("id") or ""))
            client.emit("tasks", {"run": result, "schedules": self.scheduler.list()})
        elif kind == "tasks.toggle":
            changed = self.scheduler.set_enabled(str(message.get("id") or ""), bool(message.get("enabled")))
            client.emit("tasks", {"changed": changed, "schedules": self.scheduler.list()})
        else:
            client.emit("error", {"message": f"unknown task command {kind}"})

    # -- scheduler -----------------------------------------------------
    async def _scheduled(self, prompt: str, agent: str) -> Dict[str, Any]:
        async def deny(tool: str, args: Dict[str, Any], reason: str) -> bool:
            return False

        result = await self.orchestrator.respond(
            prompt,
            f"scheduled-{uuid.uuid4().hex[:8]}",
            emit=lambda kind, payload: asyncio.create_task(self._broadcast(kind, payload)),
            permissions={"read"},
            approve=deny,
            agent_name=agent or None,
        )
        await self._broadcast("notification", {
            "title": "Scheduled task finished",
            "ok": bool(result.get("ok")),
            "text": result.get("text") or result.get("error") or "",
            "at": time.time(),
        })
        return result

    # -- status --------------------------------------------------------
    async def provider_health(self) -> List[Dict[str, Any]]:
        cached_at, cached = self._health
        if time.time() - cached_at < 15 and cached:
            return cached
        statuses = await self.router.health_all()
        self._health = (time.time(), [status.as_dict() for status in statuses])
        return self._health[1]

    async def status_report(self) -> Dict[str, Any]:
        voice = self.voice.status()
        security = pqc_status()
        return {
            "engine": "orion",
            "version": "2.0.0",
            "uptime_s": int(time.time() - self.started_at),
            "platform": platform.platform(),
            "model": self.router.status(),
            "providers": await self.provider_health(),
            "voice": voice,
            "security": {
                "available": security["available"],
                "kem": security["kem"],
                "signature": security["signature"],
                "notes": security["notes"],
            },
            "computer": self.computer.available(),
            "scheduler": self.scheduler.status(),
            "memory": {"items": len(self.memory.list(None, 500)), "database": str(self.memory.path)},
            "workspace": str(self.toolbox.root),
            "conversation": None,
        }
