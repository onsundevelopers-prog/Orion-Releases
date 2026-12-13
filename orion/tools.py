"""The tool registry: every capability Orion can actually execute.

Each tool declares a JSON-schema subset, a permission level and a handler. The
registry validates the arguments before the handler runs, and every write,
execute or destructive tool needs an explicit approval callback. Handlers are
real: they touch the real filesystem, the real clock and the real network.

Nothing in this module pretends to work. When the platform cannot do something
the tool raises ``ToolError`` with the reason, and the assistant reports it.
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

USER_AGENT = "OrionAssistant/2.0 (+local)"
MAX_OUTPUT = 12000
PRIVATE_HOST_RE = re.compile(r"^(127\.|10\.|192\.168\.|169\.254\.|::1$|fc|fd|0\.0\.0\.0)", re.I)


class ToolError(RuntimeError):
    """The tool ran and failed, or refused. The message is user-facing."""


class ToolInputError(ToolError):
    """The arguments did not match the tool's schema."""


class PermissionDenied(ToolError):
    """The tool needs a permission the user has not granted."""


@dataclass
class Tool:
    name: str
    description: str
    schema: Dict[str, Any]
    permission: str
    handler: Callable[..., Awaitable[Any]]
    group: str = "general"

    def spec(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "permission": self.permission,
            "input": self.schema,
        }


@dataclass
class ToolContext:
    """What a single call is allowed to do."""

    permissions: set = field(default_factory=lambda: {"read"})
    approve: Optional[Callable[[str, Dict[str, Any], str], Awaitable[bool]]] = None
    emit: Optional[Callable[[str, Dict[str, Any]], Any]] = None
    dry_run: bool = False


def validate_args(schema: Dict[str, Any], value: Any, path: str = "args") -> Any:
    """Validate (and lightly coerce) a value against a JSON-schema subset."""
    if not schema:
        return value
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(value, dict):
            raise ToolInputError(f"{path} must be an object")
        properties = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in value:
                raise ToolInputError(f"{path}.{key} is required")
        cleaned: Dict[str, Any] = {}
        for key, item in value.items():
            if key in properties:
                cleaned[key] = validate_args(properties[key], item, f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                raise ToolInputError(f"{path}.{key} is not a valid argument")
            else:
                cleaned[key] = item
        for key, item in properties.items():
            if key not in cleaned and "default" in item:
                cleaned[key] = item["default"]
        return cleaned
    if expected == "array":
        if not isinstance(value, list):
            raise ToolInputError(f"{path} must be a list")
        item_schema = schema.get("items") or {}
        return [validate_args(item_schema, item, f"{path}[{index}]") for index, item in enumerate(value)]
    if expected == "string":
        if not isinstance(value, str):
            raise ToolInputError(f"{path} must be a string")
        if len(value) > int(schema.get("maxLength", 100000)):
            raise ToolInputError(f"{path} is too long")
        if "enum" in schema and value not in schema["enum"]:
            raise ToolInputError(f"{path} must be one of {schema['enum']}")
        return value
    if expected == "boolean":
        if isinstance(value, bool):
            return value
        raise ToolInputError(f"{path} must be true or false")
    if expected in ("number", "integer"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolInputError(f"{path} must be a number")
        if expected == "integer" and float(value) != int(value):
            raise ToolInputError(f"{path} must be a whole number")
        number = int(value) if expected == "integer" else float(value)
        if "minimum" in schema and number < schema["minimum"]:
            raise ToolInputError(f"{path} must be at least {schema['minimum']}")
        if "maximum" in schema and number > schema["maximum"]:
            raise ToolInputError(f"{path} must be at most {schema['maximum']}")
        return number
    return value


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: List[tuple[str, str]]) -> None:
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("p", "br", "div", "li", "h1", "h2", "h3", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            text = data.strip()
            if text:
                self.parts.append(text)

    def text(self) -> str:
        joined = " ".join(self.parts)
        joined = re.sub(r"[ \t]+", " ", joined)
        joined = re.sub(r"\n\s*\n+", "\n", joined)
        return joined.strip()


def html_to_text(markup: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(markup or "")
    return parser.title.strip(), parser.text()


class Toolbox:
    """All tools, bound to this Orion installation."""

    def __init__(self, config: Any, memory: Any, computer: Any = None, voice: Any = None) -> None:
        self.config = config
        self.memory = memory
        self.computer = computer
        self.voice = voice
        self.root = Path(config.tool_root()).resolve()
        self.registry: Dict[str, Tool] = {}
        self._register_all()

    # -- registry ------------------------------------------------------
    def register(self, tool: Tool) -> None:
        if tool.name in self.registry:
            raise ValueError(f"duplicate tool {tool.name}")
        self.registry[tool.name] = tool

    def specs(self, allowed: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        names = set(allowed) if allowed is not None else set(self.registry)
        return [self.registry[name].spec() for name in sorted(self.registry) if name in names]

    def describe(self, allowed: Optional[Iterable[str]] = None) -> str:
        return json.dumps(self.specs(allowed), indent=1, sort_keys=True)

    async def call(self, name: str, args: Any, ctx: ToolContext) -> Any:
        tool = self.registry.get(name)
        if tool is None:
            raise ToolError(f"there is no tool named {name!r}")
        if tool.permission != "read" and tool.permission not in ctx.permissions:
            if ctx.approve is None:
                raise PermissionDenied(
                    f"{name} needs {tool.permission} permission, which is off in settings"
                )
            reason = f"{name} wants {tool.permission} access"
            approved = await ctx.approve(name, args if isinstance(args, dict) else {}, reason)
            if not approved:
                raise PermissionDenied(f"the user declined {name}")
        cleaned = validate_args(tool.schema, args if args is not None else {})
        started = time.time()
        result = tool.handler(cleaned, ctx)
        if asyncio.iscoroutine(result):
            result = await result
        return {
            "tool": name,
            "ok": True,
            "result": result,
            "duration_ms": int((time.time() - started) * 1000),
        }

    # -- registration --------------------------------------------------
    def _register_all(self) -> None:
        b = self.register
        b(Tool("time.now", "Current local date and time.", {"type": "object", "properties": {}}, "read", self._time_now))
        b(Tool("memory.save", "Store a durable fact, preference or decision.",
               _obj({"text": {"type": "string", "maxLength": 2000},
                     "kind": {"type": "string", "enum": ["fact", "preference", "project", "decision", "instruction"]},
                     "tags": {"type": "array", "items": {"type": "string"}}}, ["text"]),
               "write", self._memory_save, "memory"))
        b(Tool("memory.search", "Search saved memories by meaning and keywords.",
               _obj({"query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 20}}, ["query"]),
               "read", self._memory_search, "memory"))
        b(Tool("memory.list", "List saved memories, newest first.",
               _obj({"kind": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}),
               "read", self._memory_list, "memory"))
        b(Tool("memory.delete", "Delete one saved memory by id.",
               _obj({"id": {"type": "string"}}, ["id"]), "destructive", self._memory_delete, "memory"))

        b(Tool("tasks.create", "Create a persistent task or reminder.",
               _obj({"text": {"type": "string", "maxLength": 1000}, "due": {"type": "string"}}, ["text"]),
               "write", self._task_create, "productivity"))
        b(Tool("tasks.list", "List open tasks.", _obj({}), "read", self._task_list, "productivity"))
        b(Tool("tasks.complete", "Mark a task done.", _obj({"id": {"type": "string"}}, ["id"]),
               "write", self._task_complete, "productivity"))
        b(Tool("notes.create", "Write a note.", _obj({"text": {"type": "string", "maxLength": 20000},
                                                      "title": {"type": "string"}}, ["text"]),
               "write", self._note_create, "productivity"))
        b(Tool("notes.search", "Search notes.", _obj({"query": {"type": "string"}}, ["query"]),
               "read", self._note_search, "productivity"))

        b(Tool("fs.list", "List a directory inside the Orion workspace.",
               _obj({"path": {"type": "string"}}), "read", self._fs_list, "files"))
        b(Tool("fs.read", "Read a text file inside the workspace.",
               _obj({"path": {"type": "string", "maxLength": 1000}}, ["path"]), "read", self._fs_read, "files"))
        b(Tool("fs.search", "Find files by name or contents inside the workspace.",
               _obj({"query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}, ["query"]),
               "read", self._fs_search, "files"))
        b(Tool("fs.write", "Create or replace a text file in the workspace.",
               _obj({"path": {"type": "string"}, "text": {"type": "string"}}, ["path", "text"]),
               "write", self._fs_write, "files"))
        b(Tool("fs.mkdir", "Create a folder in the workspace.", _obj({"path": {"type": "string"}}, ["path"]),
               "write", self._fs_mkdir, "files"))
        b(Tool("fs.move", "Move a file inside the workspace.",
               _obj({"path": {"type": "string"}, "destination": {"type": "string"}}, ["path", "destination"]),
               "write", self._fs_move, "files"))
        b(Tool("fs.rename", "Rename a file inside the workspace.",
               _obj({"path": {"type": "string"}, "name": {"type": "string"}}, ["path", "name"]),
               "write", self._fs_rename, "files"))
        b(Tool("fs.organize", "Sort a folder's files into subfolders by type. Dry run unless confirm is true.",
               _obj({"path": {"type": "string"}, "confirm": {"type": "boolean", "default": False}}),
               "write", self._fs_organize, "files"))

        b(Tool("system.info", "OS, CPU, memory and disk facts for this machine.", _obj({}), "read", self._system_info, "system"))
        b(Tool("system.processes", "Top processes by CPU.", _obj({"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
               "read", self._system_processes, "system"))
        b(Tool("system.network", "Hostname, addresses and local model ports.", _obj({}), "read", self._system_network, "system"))
        b(Tool("system.startup", "List programs registered to start with Windows.",
               _obj({}), "read", self._system_startup, "system"))

        b(Tool("web.fetch", "Fetch a public web page and return its readable text.",
               _obj({"url": {"type": "string", "maxLength": 2000}}, ["url"]), "read", self._web_fetch, "research"))
        b(Tool("web.search", "Search the web and return real result links.",
               _obj({"query": {"type": "string", "maxLength": 500},
                     "limit": {"type": "integer", "minimum": 1, "maximum": 10}}, ["query"]),
               "read", self._web_search, "research"))
        b(Tool("research.gather", "Collect real sources for a question: search, fetch and excerpt each page.",
               _obj({"query": {"type": "string", "maxLength": 500},
                     "max_sources": {"type": "integer", "minimum": 1, "maximum": 6, "default": 4}}, ["query"]),
               "read", self._research_gather, "research"))

        b(Tool("apps.open", "Open an allow-listed application.",
               _obj({"app": {"type": "string", "enum": sorted(_APPS)}}, ["app"]), "execute", self._apps_open, "system"))
        b(Tool("shell.run", "Run one allow-listed command in the workspace. Needs approval.",
               _obj({"command": {"type": "string", "maxLength": 500}}, ["command"]),
               "execute", self._shell_run, "system"))
        b(Tool("dev.tests", "Run the project's test suite. Needs approval.",
               _obj({"suite": {"type": "string", "enum": ["python", "desktop"]}}, ["suite"]),
               "execute", self._dev_tests, "development"))

        b(Tool("computer.status", "Whether screen and input control are available.", _obj({}), "read", self._computer_status, "computer"))
        b(Tool("computer.screenshot", "Capture the screen to a PNG in the workspace.",
               _obj({"path": {"type": "string", "default": "screenshots/screen.png"}}), "execute", self._computer_screenshot, "computer"))
        b(Tool("computer.windows", "List visible windows.", _obj({}), "read", self._computer_windows, "computer"))
        b(Tool("computer.focus", "Bring a window to the front.",
               _obj({"title": {"type": "string"}}, ["title"]), "execute", self._computer_focus, "computer"))
        b(Tool("computer.click", "Click at screen coordinates.",
               _obj({"x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0}}),
               "execute", self._computer_click, "computer"))
        b(Tool("computer.type", "Type text into the focused window.",
               _obj({"text": {"type": "string", "maxLength": 2000}}, ["text"]), "execute", self._computer_type, "computer"))
        b(Tool("voice.status", "Speech input and output availability.", _obj({}), "read", self._voice_status, "voice"))

    # -- helpers -------------------------------------------------------
    def _resolve(self, relative: Any) -> Path:
        raw = str(relative or ".").strip()
        candidate = Path(raw)
        resolved = (candidate if candidate.is_absolute() else self.root / candidate).resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise PermissionDenied(f"{resolved} is outside the Orion workspace ({self.root})")
        return resolved

    def _check_url(self, url: str) -> str:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        if parsed.scheme not in ("http", "https"):
            raise ToolInputError("only http and https URLs are allowed")
        host = parsed.hostname or ""
        if not host:
            raise ToolInputError("the URL has no host")
        allow_local = bool(self.config.get("tools.allow_local_http"))
        if PRIVATE_HOST_RE.match(host) and not allow_local and host not in ("localhost",):
            raise PermissionDenied("private addresses are blocked; set tools.allow_local_http to allow them")
        if host in ("localhost", "127.0.0.1", "::1") and not allow_local:
            raise PermissionDenied("local addresses are blocked; set tools.allow_local_http to allow them")
        return urllib.parse.urlunparse(parsed)

    def _http(self, url: str, timeout: Optional[float] = None, max_bytes: int = 400000) -> tuple[str, str, str]:
        checked = self._check_url(url)
        timeout = float(timeout or self.config.get("tools.web_timeout_s", 20) or 20)
        request = urllib.request.Request(checked, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(max_bytes)
                charset = response.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, "replace"), response.geturl(), response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            raise ToolError(f"{checked} returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ToolError(f"could not fetch {checked}: {getattr(exc, 'reason', exc)}") from exc

    # -- memory --------------------------------------------------------
    def _time_now(self, args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
        now = time.time()
        return {"iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "epoch": now, "timezone": time.tzname}

    def _memory_save(self, args, ctx):
        record = self.memory.save(args["text"], args.get("kind") or "fact", args.get("tags") or [], "assistant")
        return {"saved": record["id"], "kind": record["kind"], "text": record["text"]}

    def _memory_search(self, args, ctx):
        return {"results": self.memory.search(args["query"], args.get("limit") or self.config.get("memory.retrieve", 6))}

    def _memory_list(self, args, ctx):
        return {"results": self.memory.list(args.get("kind"), args.get("limit") or 20)}

    def _memory_delete(self, args, ctx):
        return {"deleted": self.memory.delete(args["id"]), "id": args["id"]}

    # -- productivity --------------------------------------------------
    def _task_create(self, args, ctx):
        text = args["text"]
        if args.get("due"):
            text = f"{text} (due {args['due']})"
        record = self.memory.save(text, "task", ["open"], "assistant")
        return {"id": record["id"], "text": record["text"], "status": "open"}

    def _task_list(self, args, ctx):
        tasks = [item for item in self.memory.list("task", 100) if "open" in item["tags"].split(",")]
        return {"tasks": tasks, "count": len(tasks)}

    def _task_complete(self, args, ctx):
        record = self.memory.get(args["id"])
        if record is None or record["kind"] != "task":
            raise ToolError(f"no task with id {args['id']}")
        updated = self.memory.update(args["id"], tags="done")
        return {"id": updated["id"], "status": "done", "text": updated["text"]}

    def _note_create(self, args, ctx):
        title = args.get("title") or ""
        record = self.memory.save(f"{title}\n{args['text']}".strip(), "note", ["note"], "assistant")
        return {"id": record["id"], "title": title}

    def _note_search(self, args, ctx):
        return {"results": self.memory.search(args["query"], 10, kind="note")}

    # -- files ---------------------------------------------------------
    def _fs_list(self, args, ctx):
        target = self._resolve(args.get("path") or ".")
        if not target.exists():
            raise ToolError(f"{target} does not exist")
        if not target.is_dir():
            raise ToolError(f"{target} is not a folder")
        entries = []
        for item in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))[:200]:
            stat = item.stat()
            entries.append({"name": item.name, "type": "dir" if item.is_dir() else "file",
                            "bytes": stat.st_size, "modified": stat.st_mtime})
        return {"path": str(target), "entries": entries}

    def _fs_read(self, args, ctx):
        target = self._resolve(args["path"])
        if not target.is_file():
            raise ToolError(f"{target} is not a file")
        limit = int(self.config.get("tools.max_read_bytes", 200000) or 200000)
        if target.stat().st_size > limit:
            raise ToolError(f"{target.name} is larger than the {limit} byte limit")
        try:
            return {"path": str(target), "text": target.read_text(encoding="utf-8", errors="replace")}
        except OSError as exc:
            raise ToolError(f"could not read {target}: {exc}") from exc

    def _fs_search(self, args, ctx):
        query = args["query"].lower()
        limit = int(args.get("limit") or 20)
        hits: List[Dict[str, Any]] = []
        skip = {".git", "node_modules", "__pycache__", "dist", "release", ".venv", ".scratch", ".orion"}
        for base, dirs, files in os.walk(self.root):
            dirs[:] = [name for name in dirs if name not in skip]
            for name in files:
                path = Path(base) / name
                if query in name.lower():
                    hits.append({"path": str(path.relative_to(self.root)), "match": "name"})
                elif path.suffix.lower() in {".txt", ".md", ".py", ".js", ".ts", ".json", ".css", ".html"}:
                    try:
                        if path.stat().st_size > 200000:
                            continue
                        text = path.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    if query in text.lower():
                        hits.append({"path": str(path.relative_to(self.root)), "match": "content"})
                if len(hits) >= limit:
                    return {"query": args["query"], "hits": hits, "truncated": True}
        return {"query": args["query"], "hits": hits, "truncated": False}

    def _fs_write(self, args, ctx):
        target = self._resolve(args["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(args["text"], encoding="utf-8")
        return {"path": str(target), "bytes": target.stat().st_size}

    def _fs_mkdir(self, args, ctx):
        target = self._resolve(args["path"])
        target.mkdir(parents=True, exist_ok=True)
        return {"path": str(target)}

    def _fs_move(self, args, ctx):
        source = self._resolve(args["path"])
        destination = self._resolve(args["destination"])
        if not source.exists():
            raise ToolError(f"{source} does not exist")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        return {"from": str(source), "to": str(destination)}

    def _fs_rename(self, args, ctx):
        source = self._resolve(args["path"])
        if not source.exists():
            raise ToolError(f"{source} does not exist")
        name = str(args["name"]).strip()
        if not name or "/" in name or "\\" in name:
            raise ToolInputError("the new name must be a plain file name")
        target = source.with_name(name)
        source.rename(target)
        return {"from": str(source), "to": str(target)}

    def _fs_organize(self, args, ctx):
        folder = self._resolve(args.get("path") or ".")
        confirm = bool(args.get("confirm"))
        moved: List[Dict[str, str]] = []
        for item in sorted(folder.iterdir()):
            if not item.is_file():
                continue
            bucket = _bucket(item.suffix)
            target = folder / bucket / item.name
            if confirm and not ctx.dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(item), str(target))
            moved.append({"file": item.name, "to": f"{bucket}/{item.name}"})
        return {"folder": str(folder), "planned": moved, "applied": confirm}

    # -- system --------------------------------------------------------
    def _system_info(self, args, ctx):
        info: Dict[str, Any] = {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "hostname": socket.gethostname(),
            "workspace": str(self.root),
        }
        try:
            usage = shutil.disk_usage(str(self.root))
            info["disk"] = {"total_gb": round(usage.total / 1e9, 1), "free_gb": round(usage.free / 1e9, 1)}
        except OSError as exc:
            info["disk"] = {"error": str(exc)}
        info["memory"] = _memory_facts()
        return info

    def _system_processes(self, args, ctx):
        limit = int(args.get("limit") or 10)
        try:
            import psutil  # type: ignore
        except ImportError:
            psutil = None
        if psutil is not None:
            rows = []
            for process in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
                rows.append(process.info)
            rows.sort(key=lambda item: item.get("cpu_percent") or 0, reverse=True)
            return {"source": "psutil", "processes": rows[:limit]}
        if os.name == "nt":
            output = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15)
            return {"source": "tasklist", "output": output.stdout[:MAX_OUTPUT]}
        output = subprocess.run(["ps", "-eo", "pid,comm,pcpu,pmem", "--sort=-pcpu"], capture_output=True, text=True, timeout=15)
        lines = output.stdout.splitlines()[: limit + 1]
        return {"source": "ps", "lines": lines}

    def _system_network(self, args, ctx):
        facts: Dict[str, Any] = {"hostname": socket.gethostname()}
        try:
            facts["local_ip"] = socket.gethostbyname(socket.gethostname())
        except OSError:
            facts["local_ip"] = None
        facts["local_model_ports"] = {
            "lmstudio_1234": _port_open("127.0.0.1", 1234),
            "ollama_11434": _port_open("127.0.0.1", 11434),
        }
        facts["internet"] = _port_open("1.1.1.1", 443, timeout=2.0)
        return facts

    def _system_startup(self, args, ctx):
        if os.name != "nt":
            return {"supported": False, "reason": "startup entries are read from the Windows registry only"}
        try:
            output = subprocess.run(
                ["reg", "query", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"],
                capture_output=True, text=True, timeout=10,
            )
        except OSError as exc:
            raise ToolError(f"could not read startup entries: {exc}") from exc
        entries = [line.strip() for line in output.stdout.splitlines() if line.strip()]
        return {"supported": True, "entries": entries}

    # -- web ------------------------------------------------------------
    def _web_fetch(self, args, ctx):
        markup, final_url, content_type = self._http(args["url"])
        if "html" in content_type or markup.lstrip().startswith("<"):
            title, text = html_to_text(markup)
        else:
            title, text = "", markup
        return {"url": final_url, "title": title, "text": text[:MAX_OUTPUT], "truncated": len(text) > MAX_OUTPUT}

    def _web_search(self, args, ctx):
        query = urllib.parse.quote_plus(args["query"])
        markup, _, _ = self._http(f"https://html.duckduckgo.com/html/?q={query}", timeout=20)
        results = _parse_ddg(markup, int(args.get("limit") or 6))
        if not results:
            raise ToolError("the search engine returned no parsable results (it may be rate-limiting this machine)")
        return {"query": args["query"], "results": results}

    def _research_gather(self, args, ctx):
        query = args["query"]
        max_sources = int(args.get("max_sources") or 4)
        try:
            found = self._web_search({"query": query, "limit": max_sources + 2}, ctx)["results"]
        except ToolError as exc:
            raise ToolError(f"search failed: {exc}") from exc
        sources: List[Dict[str, Any]] = []
        seen: set = set()
        for item in found:
            if len(sources) >= max_sources:
                break
            url = item["url"]
            if url in seen:
                continue
            seen.add(url)
            entry: Dict[str, Any] = {"title": item.get("title") or url, "url": url}
            try:
                page = self._web_fetch({"url": url}, ctx)
                entry["title"] = page.get("title") or entry["title"]
                entry["excerpt"] = (page.get("text") or "")[:1500]
                entry["ok"] = True
            except ToolError as exc:
                entry["ok"] = False
                entry["error"] = str(exc)
            sources.append(entry)
        if not sources:
            raise ToolError("no sources could be collected")
        return {
            "query": query,
            "collected_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "sources": [dict(item, n=index + 1) for index, item in enumerate(sources)],
            "note": "Cite these URLs only. A failed fetch is listed with its error, never replaced by an invented source.",
        }

    # -- actions --------------------------------------------------------
    def _apps_open(self, args, ctx):
        app = args["app"]
        table = _APPS.get(app)
        if not table:
            raise ToolError(f"{app} is not in the allow list")
        key = "win32" if os.name == "nt" else ("darwin" if sys.platform == "darwin" else "linux")
        command = table.get(key)
        if not command:
            raise ToolError(f"{app} has no launcher for this platform")
        try:
            subprocess.Popen(command, cwd=str(self.root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise ToolError(f"could not start {app}: {exc}") from exc
        return {"opened": app, "command": command}

    def _shell_run(self, args, ctx):
        command = str(args["command"]).strip()
        if not self.config.get("tools.allow_shell"):
            raise PermissionDenied("shell access is off; set tools.allow_shell to true to use it")
        if re.search(r"[;&|><`$\n]", command):
            raise ToolInputError("shell metacharacters are not allowed in an approved command")
        allowed = [str(item) for item in (self.config.get("tools.allowed_commands") or [])]
        if not any(command == prefix or command.startswith(prefix + " ") for prefix in allowed):
            raise PermissionDenied(f"{command!r} is not in tools.allowed_commands")
        try:
            parts = shlex.split(command, posix=os.name != "nt")
        except ValueError as exc:
            raise ToolInputError(f"could not parse the command: {exc}") from exc
        try:
            completed = subprocess.run(
                parts, cwd=str(self.root), capture_output=True, text=True, timeout=120,
                env={**os.environ, "ORION_WORKSPACE": str(self.root)},
            )
        except subprocess.TimeoutExpired as exc:
            raise ToolError("the command did not finish within 120 seconds") from exc
        except OSError as exc:
            raise ToolError(f"could not run {parts[0]}: {exc}") from exc
        return {
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout[-MAX_OUTPUT:],
            "stderr": completed.stderr[-MAX_OUTPUT:],
        }

    def _dev_tests(self, args, ctx):
        if args["suite"] == "python":
            command = f"{shlex.quote(sys.executable)} -m unittest discover -s tests"
        else:
            command = "npm test"
        return self._shell_run({"command": command}, ctx)

    # -- computer -------------------------------------------------------
    def _require_computer(self):
        if self.computer is None:
            raise ToolError("the computer driver is not loaded")
        state = self.computer.available()
        if not state.get("available"):
            raise ToolError(state.get("reason") or "screen control is not available on this machine")
        return self.computer

    def _computer_status(self, args, ctx):
        if self.computer is None:
            return {"available": False, "reason": "the computer driver is not loaded"}
        return self.computer.available()

    def _computer_screenshot(self, args, ctx):
        driver = self._require_computer()
        target = self._resolve(args.get("path") or "screenshots/screen.png")
        return {"path": str(driver.screenshot(target))}

    def _computer_windows(self, args, ctx):
        return {"windows": self._require_computer().windows()}

    def _computer_focus(self, args, ctx):
        return {"focused": self._require_computer().focus(args["title"])}

    def _computer_click(self, args, ctx):
        self._require_computer().click(int(args["x"]), int(args["y"]))
        return {"clicked": [int(args["x"]), int(args["y"])]}

    def _computer_type(self, args, ctx):
        self._require_computer().type(args["text"])
        return {"typed": len(args["text"])}

    # -- voice ----------------------------------------------------------
    def _voice_status(self, args, ctx):
        if self.voice is None:
            return {"available": False, "reason": "the voice engine is not loaded"}
        return self.voice.status()


def _obj(properties: Dict[str, Any], required: Optional[Iterable[str]] = None,
         additional: bool = False) -> Dict[str, Any]:
    schema: Dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": additional}
    if required:
        schema["required"] = list(required)
    return schema


def _bucket(suffix: str) -> str:
    suffix = suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}:
        return "Images"
    if suffix in {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt"}:
        return "Documents"
    if suffix in {".mp3", ".wav", ".flac", ".m4a", ".ogg"}:
        return "Audio"
    if suffix in {".mp4", ".mov", ".mkv", ".avi", ".webm"}:
        return "Video"
    if suffix in {".zip", ".7z", ".rar", ".tar", ".gz"}:
        return "Archives"
    if suffix in {".py", ".js", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".c", ".cpp", ".h"}:
        return "Code"
    return "Other"


_APPS = {
    "notepad": {"win32": ["notepad.exe"], "darwin": ["open", "-a", "TextEdit"], "linux": ["gedit"]},
    "calculator": {"win32": ["calc.exe"], "darwin": ["open", "-a", "Calculator"], "linux": ["gnome-calculator"]},
    "explorer": {"win32": ["explorer.exe"], "darwin": ["open", "."], "linux": ["xdg-open", "."]},
    "browser": {"win32": ["cmd", "/c", "start", ""], "darwin": ["open", "-a", "Safari"], "linux": ["xdg-open", "https://"]},
    "terminal": {"win32": ["wt.exe"], "darwin": ["open", "-a", "Terminal"], "linux": ["x-terminal-emulator"]},
    "settings": {"win32": ["cmd", "/c", "start", "ms-settings:"], "darwin": ["open", "x-apple.systempreferences:"], "linux": ["gnome-control-center"]},
}


# -- module helpers ----------------------------------------------------
def _memory_facts() -> Dict[str, Any]:
    if os.name == "nt":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return {
                    "total_gb": round(status.ullTotalPhys / 1e9, 1),
                    "available_gb": round(status.ullAvailPhys / 1e9, 1),
                    "load_percent": status.dwMemoryLoad,
                }
        except Exception:  # noqa: BLE001
            return {}
    try:
        facts: Dict[str, Any] = {}
        with open("/proc/meminfo", encoding="utf-8") as stream:
            for line in stream:
                key, _, value = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    facts[key] = round(int(value.split()[0]) / 1e6, 1)
        return {"total_gb": facts.get("MemTotal"), "available_gb": facts.get("MemAvailable")}
    except OSError:
        return {}


def _port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


DDG_RESULT_RE = re.compile(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
DDG_SNIPPET_RE = re.compile(r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>', re.S)


def _strip_tags(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup or "")).strip()


def _ddg_url(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if "duckduckgo.com" in parsed.netloc:
        target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
        if target:
            return urllib.parse.unquote(target)
    return href


def _parse_ddg(markup: str, limit: int) -> List[Dict[str, str]]:
    snippets = DDG_SNIPPET_RE.findall(markup or "")
    results: List[Dict[str, str]] = []
    for index, (href, raw_title) in enumerate(DDG_RESULT_RE.findall(markup or "")):
        url = _ddg_url(href)
        if not url.startswith(("http://", "https://")):
            continue
        results.append({
            "title": _strip_tags(raw_title),
            "url": url,
            "snippet": _strip_tags(snippets[index])[:400] if index < len(snippets) else "",
        })
        if len(results) >= limit:
            break
    return results
