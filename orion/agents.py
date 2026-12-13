"""Agents and the orchestration loop.

One request can need several steps: search, read the results, write a file,
answer. The orchestrator runs that loop against a real model, executes real
tools, and streams both the answer and the execution status.

The model asks for a tool by replying with a JSON object naming the tool. That
protocol works with every local server, because none of them agree on native
function calling.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from .providers import ModelRouter, ProviderError

Emit = Callable[[str, Dict[str, Any]], Any]


@dataclass
class AgentSpec:
    name: str
    title: str
    description: str
    prompt: str
    tools: Optional[List[str]] = None
    max_steps: int = 6

    def spec(self) -> Dict[str, Any]:
        return {"name": self.name, "title": self.title, "description": self.description}


AGENTS: Dict[str, AgentSpec] = {
    "assistant": AgentSpec(
        "assistant",
        "Personal Assistant",
        "General questions, planning and everyday requests.",
        "You are Orion, a calm and precise personal assistant. Be brief and direct. "
        "When a tool can do the job, use it instead of explaining how the user could do it. "
        "Never invent facts, files, sources or results. Report a failure as a failure.",
    ),
    "research": AgentSpec(
        "research",
        "Research Agent",
        "Multi-step web research with real, cited sources.",
        "You are Orion's research agent. Gather evidence with research.gather, read the "
        "excerpts, and answer only from them. Put a numbered citation like [1] after every "
        "claim and end with a Sources list that copies the exact URLs you were given. "
        "If the evidence is thin or contradictory, say so. Never invent a source or a URL.",
    ),
    "coding": AgentSpec(
        "coding",
        "Coding Agent",
        "Reads code, finds defects and runs approved tests.",
        "You are Orion's coding agent. Read the real files before you describe them. Quote "
        "the line you changed. Run a test only with dev.tests, which needs approval. Never "
        "claim a test passed unless the tool result says so.",
    ),
    "productivity": AgentSpec(
        "productivity",
        "Productivity Agent",
        "Tasks, notes, reminders and schedules.",
        "You are Orion's productivity agent. Keep tasks short and concrete. Use tasks.create "
        "for anything the user must not forget, and notes.create for durable text.",
    ),
    "monitoring": AgentSpec(
        "monitoring",
        "Monitoring Agent",
        "Recurring checks that report meaningful changes.",
        "You are Orion's monitoring agent. Compare the new reading with the previous one and "
        "report only real changes. If a check fails, say which check and why.",
    ),
    "system": AgentSpec(
        "system",
        "System Agent",
        "Computer facts, files and approved actions.",
        "You are Orion's system agent. Inspect before you act. Any action that changes the "
        "machine needs the user's approval, which the tool layer requests for you.",
    ),
}

RESEARCH_WORDS = {"research", "source", "sources", "cite", "citation", "study", "paper", "latest", "news", "compare", "report", "investigate"}
CODING_WORDS = {"code", "bug", "repo", "repository", "test", "tests", "refactor", "stack", "trace", "compile", "function", "error", "commit"}
PRODUCTIVITY_WORDS = {"task", "tasks", "remind", "reminder", "note", "notes", "schedule", "calendar", "todo", "deadline"}
MONITOR_WORDS = {"monitor", "watch", "alert", "recurring", "every", "briefing", "digest"}
SYSTEM_WORDS = {"computer", "screen", "file", "files", "folder", "open", "app", "application", "disk", "process", "cpu", "memory", "window", "click"}


def choose_agent(text: str) -> str:
    """Pick an agent from an explicit mention, else from word scores."""
    lowered = f" {str(text or '').lower()} "
    for name in AGENTS:
        if f" {name} agent" in lowered or f"use {name}" in lowered:
            return name
    scores = {
        "research": _score(lowered, RESEARCH_WORDS),
        "coding": _score(lowered, CODING_WORDS),
        "productivity": _score(lowered, PRODUCTIVITY_WORDS),
        "monitoring": _score(lowered, MONITOR_WORDS),
        "system": _score(lowered, SYSTEM_WORDS),
    }
    best = max(scores, key=lambda key: scores[key])
    return best if scores[best] >= 1 else "assistant"


def _score(text: str, words: Iterable[str]) -> int:
    return sum(1 for word in words if f" {word} " in text or f" {word}s " in text)


FENCED_RE = re.compile(r"```(?:json|tool)?\s*(\{.*?\})\s*```", re.S)


def extract_tool_call(text: str, known: Iterable[str]) -> Optional[Dict[str, Any]]:
    """Return ``{"tool", "args"}`` only if the text is a call to a known tool."""
    candidates: List[str] = FENCED_RE.findall(text or "")
    stripped = (text or "").strip()
    if stripped.startswith("{"):
        candidates.append(stripped)
    start, end = stripped.find("{"), stripped.rfind("}")
    if 0 <= start < end:
        candidates.append(stripped[start : end + 1])
    names = set(known)
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        name = data.get("tool") or data.get("name")
        if isinstance(name, str) and name in names:
            args = data.get("args", data.get("arguments", {}))
            return {"tool": name, "args": args if isinstance(args, dict) else {}}
    return None


class Orchestrator:
    """Runs one request through an agent, its tools and the model."""

    def __init__(self, config: Any, router: ModelRouter, memory: Any, toolbox: Any, voice: Any = None) -> None:
        self.config = config
        self.router = router
        self.memory = memory
        self.toolbox = toolbox
        self.voice = voice
        self.last_activity = "idle"

    # -- prompt --------------------------------------------------------
    def system_prompt(self, agent: AgentSpec, memories: List[Dict[str, Any]]) -> str:
        tools = self.toolbox.describe(agent.tools)
        memory_block = "\n".join(f"- {item['text']}" for item in memories) or "(nothing yet)"
        return (
            f"{agent.prompt}\n\n"
            f"You have these tools:\n{tools}\n\n"
            "To use a tool, reply with only a JSON object and nothing else:\n"
            '{"tool": "tool.name", "args": {}}\n'
            "You will then receive a message starting with TOOL RESULT. Continue until you can "
            "answer the user in plain text. Do not wrap the final answer in JSON.\n"
            "Ask for approval in words before a destructive action; the tool layer also asks.\n\n"
            f"What you remember about the user:\n{memory_block}\n"
        )

    def history_messages(self, conversation_id: str, limit: int = 20) -> List[Dict[str, str]]:
        rows = self.memory.history(conversation_id, limit)
        return [{"role": row["role"], "content": row["text"]} for row in rows if row["role"] in ("user", "assistant")]

    # -- main loop -----------------------------------------------------
    async def respond(
        self,
        text: str,
        conversation_id: str,
        emit: Optional[Emit] = None,
        cancel: Optional[asyncio.Event] = None,
        permissions: Optional[set] = None,
        approve: Optional[Callable[[str, Dict[str, Any], str], Awaitable[bool]]] = None,
        agent_name: Optional[str] = None,
        depth: int = 0,
    ) -> Dict[str, Any]:
        emit = emit or (lambda kind, payload: None)
        cancel = cancel or asyncio.Event()
        permissions = set(permissions or {"read"})
        conversation_id = conversation_id or uuid.uuid4().hex

        agent = AGENTS.get(agent_name or choose_agent(text), AGENTS["assistant"])
        memories = self.memory.search(text, int(self.config.get("memory.retrieve", 6) or 6))
        self.memory.append_message(conversation_id, "user", text)
        emit("agent", {"name": agent.name, "title": agent.title})
        emit("status", {"activity": f"{agent.title} is working", "agent": agent.name})

        messages: List[Dict[str, str]] = [{"role": "system", "content": self.system_prompt(agent, memories)}]
        messages.extend(self.history_messages(conversation_id, 20))
        if not messages or messages[-1].get("content") != text:
            messages.append({"role": "user", "content": text})

        tool_names = set(self.toolbox.registry) | (set(agent.tools) if agent.tools else set(self.toolbox.registry))
        tool_names.add("agent.handoff")
        steps = max(1, int(self.config.get("agent.max_steps", 6) or 6))
        if agent.max_steps:
            steps = min(steps, agent.max_steps)

        for step in range(steps):
            if cancel.is_set():
                return self._cancelled(conversation_id, emit)

            answer_parts: List[str] = []
            emitted = 0
            try:
                async for delta in self.router.stream(
                    messages,
                    temperature=float(self.config.get("agent.temperature", 0.4) or 0.4),
                    max_tokens=int(self.config.get("agent.max_tokens", 1024) or 1024),
                ):
                    if cancel.is_set():
                        break
                    answer_parts.append(delta)
                    emitted += len(delta)
                    emit("assistant_delta", {"text": delta, "conversation": conversation_id})
            except ProviderError as exc:
                emit("error", {"message": str(exc), "kind": "provider"})
                return {"ok": False, "error": str(exc), "conversation": conversation_id}

            if cancel.is_set():
                return self._cancelled(conversation_id, emit)

            answer = "".join(answer_parts).strip()
            if not answer:
                message = "The model returned an empty reply."
                emit("error", {"message": message, "kind": "empty"})
                return {"ok": False, "error": message, "conversation": conversation_id}

            call = extract_tool_call(answer, tool_names)
            if call is None:
                self.memory.append_message(conversation_id, "assistant", answer)
                emit("assistant_done", {"text": answer, "conversation": conversation_id, "agent": agent.name})
                emit("status", {"activity": "idle", "agent": agent.name})
                return {"ok": True, "text": answer, "conversation": conversation_id, "agent": agent.name, "steps": step + 1}

            # The text was a tool request, not an answer: take it back from the UI.
            emit("assistant_replace", {"text": "", "conversation": conversation_id})
            emit("tool_start", {"tool": call["tool"], "args": call["args"], "step": step + 1})
            messages.append({"role": "assistant", "content": answer})
            try:
                if call["tool"] == "agent.handoff":
                    result = await self._handoff(call["args"], conversation_id, emit, cancel, permissions, approve, depth)
                else:
                    result = await self.toolbox.call(
                        call["tool"], call["args"],
                        self._context(permissions, approve, emit),
                    )
                ok = bool(result.get("ok", True))
                emit("tool_result", {"tool": call["tool"], "ok": ok, "result": result.get("result"), "duration_ms": result.get("duration_ms")})
                messages.append({
                    "role": "user",
                    "content": "TOOL RESULT " + json.dumps(result, default=str)[:8000],
                })
            except Exception as exc:  # noqa: BLE001 - tool failures are data
                if isinstance(exc, asyncio.CancelledError):
                    raise
                emit("tool_result", {"tool": call["tool"], "ok": False, "error": str(exc)})
                messages.append({"role": "user", "content": f"TOOL ERROR {call['tool']}: {exc}"})

        message = f"I stopped after {steps} steps without a final answer. Ask again, or split the task into smaller parts."
        self.memory.append_message(conversation_id, "assistant", message)
        emit("assistant_done", {"text": message, "conversation": conversation_id, "agent": agent.name, "truncated": True})
        emit("status", {"activity": "idle", "agent": agent.name})
        return {"ok": False, "error": "step-limit", "text": message, "conversation": conversation_id}

    def _context(self, permissions: set, approve: Any, emit: Emit) -> Any:
        from .tools import ToolContext

        return ToolContext(permissions=permissions, approve=approve, emit=emit)

    def _cancelled(self, conversation_id: str, emit: Emit) -> Dict[str, Any]:
        message = "Stopped at your request."
        emit("assistant_done", {"text": message, "cancelled": True, "conversation": conversation_id})
        emit("status", {"activity": "idle"})
        return {"ok": False, "cancelled": True, "text": message, "conversation": conversation_id}

    async def _handoff(self, args: Dict[str, Any], conversation_id: str, emit: Emit, cancel: asyncio.Event,
                       permissions: set, approve: Any, depth: int) -> Dict[str, Any]:
        target = str(args.get("agent") or "").strip()
        if depth >= 1:
            raise RuntimeError("an agent cannot hand off twice in one request")
        if target not in AGENTS:
            raise RuntimeError(f"unknown agent {target!r}; choose one of {sorted(AGENTS)}")
        task = str(args.get("task") or "").strip()
        if not task:
            raise RuntimeError("agent.handoff needs a task")
        emit("handoff", {"from": "assistant", "to": target, "task": task})
        result = await self.respond(
            task, conversation_id, emit=emit, cancel=cancel, permissions=permissions,
            approve=approve, agent_name=target, depth=depth + 1,
        )
        return {"tool": "agent.handoff", "ok": bool(result.get("ok")), "result": {"agent": target, "text": result.get("text") or result.get("error")}}
