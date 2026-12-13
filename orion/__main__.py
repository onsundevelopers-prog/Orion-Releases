"""Command line entry point: ``python -m orion <command>``."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from .agents import AGENTS, Orchestrator
from .computer import ComputerDriver
from .config import Config
from .memory import MemoryStore
from .pqc import status as pqc_status
from .providers import ModelRouter, ProviderError
from .scheduler import Scheduler
from .server import OrionServer
from .tools import Toolbox
from .voice import VoiceEngine


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str))


async def _ask(args: argparse.Namespace) -> int:
    config = Config()
    memory = MemoryStore(config.data_dir / "memory.db")
    router = ModelRouter(config)
    voice = VoiceEngine(config)
    computer = ComputerDriver(config, config.tool_root())
    toolbox = Toolbox(config, memory, computer, voice)
    orchestrator = Orchestrator(config, router, memory, toolbox, voice)
    if args.provider:
        try:
            router.select(args.provider, args.model or "")
        except ProviderError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    def emit(kind: str, payload: Dict[str, Any]) -> None:
        if kind == "assistant_delta":
            sys.stdout.write(str(payload.get("text") or ""))
            sys.stdout.flush()
        elif kind == "tool_start":
            print(f"\n[tool] {payload.get('tool')} {json.dumps(payload.get('args'))}", file=sys.stderr)
        elif kind == "tool_result":
            status = "ok" if payload.get("ok") else "failed"
            print(f"\n[tool {status}] {payload.get('tool')}", file=sys.stderr)

    result = await orchestrator.respond(
        args.text, args.conversation or "cli",
        emit=emit, permissions={"read", "write"},
        approve=_cli_approval, agent_name=args.agent,
    )
    print()
    if not result.get("ok"):
        print(result.get("error") or result.get("text") or "failed", file=sys.stderr)
        return 1
    if args.speak:
        _print(voice.speak(str(result.get("text") or "")))
    return 0


async def _cli_approval(tool: str, argv: Dict[str, Any], reason: str) -> bool:
    if not sys.stdin.isatty():
        return False
    answer = input(f"\nOrion wants to run {tool} ({reason}). Allow? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orion", description="Orion assistant engine")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="run the local engine")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)

    sub.add_parser("status", help="print engine and model status")
    sub.add_parser("models", help="list provider health")
    sub.add_parser("security", help="report post-quantum availability")
    sub.add_parser("voice", help="report speech input and output")
    sub.add_parser("doctor", help="check every subsystem and print what is missing")

    ask = sub.add_parser("ask", help="send one request")
    ask.add_argument("text")
    ask.add_argument("--agent", choices=sorted(AGENTS))
    ask.add_argument("--provider")
    ask.add_argument("--model")
    ask.add_argument("--conversation")
    ask.add_argument("--speak", action="store_true")

    memory = sub.add_parser("memory", help="inspect and edit memory")
    memory.add_argument("action", choices=["list", "search", "add", "delete"])
    memory.add_argument("value", nargs="?")

    tasks = sub.add_parser("tasks", help="inspect schedules")
    tasks.add_argument("action", choices=["list", "add", "run", "remove"])
    tasks.add_argument("value", nargs="?")
    tasks.add_argument("--prompt")
    tasks.add_argument("--interval", type=int, default=3600)

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    if args.command == "serve":
        server = OrionServer(Config())
        try:
            asyncio.run(server.serve_forever(args.host, args.port))
        except KeyboardInterrupt:
            return 0
        return 0

    if args.command == "ask":
        return asyncio.run(_ask(args))

    config = Config()
    if args.command == "status":
        memory = MemoryStore(config.data_dir / "memory.db")
        voice = VoiceEngine(config)
        _print({
            "config": str(config.path),
            "load_error": config.load_error,
            "routing": config.get("routing"),
            "voice": voice.status(),
            "memory": {"items": len(memory.list(None, 1000)), "database": str(memory.path)},
            "scheduler": Scheduler(config.data_dir / "schedules.db").status(),
            "security": pqc_status(),
            "workspace": str(config.tool_root()),
        })
        return 0
    if args.command == "models":
        router = ModelRouter(config)
        _print({"providers": [status.as_dict() for status in asyncio.run(router.health_all())],
                "active": router.status()})
        return 0
    if args.command == "security":
        _print(pqc_status())
        return 0
    if args.command == "voice":
        _print(VoiceEngine(config).status())
        return 0
    if args.command == "doctor":
        memory = MemoryStore(config.data_dir / "memory.db")
        router = ModelRouter(config)
        health = asyncio.run(router.health_all())
        voice = VoiceEngine(config)
        computer = ComputerDriver(config, config.tool_root())
        checks = {
            "python": sys.version.split()[0],
            "config": str(config.path),
            "workspace": str(config.tool_root()),
            "memory_db": str(memory.path),
            "providers": [status.as_dict() for status in health],
            "voice": voice.status(),
            "computer": computer.available(),
            "security": pqc_status(),
        }
        reachable = [status for status in health if status.reachable]
        checks["ready"] = bool(reachable)
        checks["next_step"] = None if reachable else "start LM Studio on 127.0.0.1:1234 (or Ollama on :11434) and load a model"
        _print(checks)
        return 0 if reachable else 1
    if args.command == "memory":
        store = MemoryStore(config.data_dir / "memory.db")
        if args.action == "list":
            _print(store.list(None, 100))
        elif args.action == "search" and args.value:
            _print(store.search(args.value, 10))
        elif args.action == "add" and args.value:
            _print(store.save(args.value, "fact", [], "cli"))
        elif args.action == "delete" and args.value:
            _print({"deleted": store.delete(args.value)})
        else:
            parser.error("memory search/add/delete needs a value")
        return 0
    if args.command == "tasks":
        scheduler = Scheduler(config.data_dir / "schedules.db")
        if args.action == "list":
            _print({"schedules": scheduler.list(), "status": scheduler.status()})
        elif args.action == "add" and args.value and args.prompt:
            _print(scheduler.add(args.value, args.prompt, args.interval))
        elif args.action == "remove" and args.value:
            _print({"removed": scheduler.remove(args.value)})
        elif args.action == "run" and args.value:
            _print(asyncio.run(scheduler.run_now(args.value)))
        else:
            parser.error("tasks add needs a name and --prompt")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
