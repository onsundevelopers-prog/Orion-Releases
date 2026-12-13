"""Configuration for the Orion engine.

All settings live in one JSON file inside ORION_HOME (``~/.orion`` on POSIX,
``%LOCALAPPDATA%\\Orion`` on Windows). API keys are never written to that file:
it stores only the *name* of the environment variable that holds the key.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    "providers": [
        {
            "id": "lmstudio",
            "kind": "openai",
            "base_url": "http://127.0.0.1:1234/v1",
            "model": "",
            "api_key_env": "",
            "local": True,
        },
        {
            "id": "ollama",
            "kind": "openai",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "",
            "api_key_env": "",
            "local": True,
        },
        {
            "id": "openai",
            "kind": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "api_key_env": "OPENAI_API_KEY",
            "local": False,
        },
    ],
    "routing": {
        "mode": "local_first",
        "allow_cloud": False,
        "preferred_provider": "",
        "preferred_model": "",
        "timeout_s": 120,
        "fallback": True,
    },
    "memory": {
        "db": "memory.db",
        "retrieve": 6,
        "max_items": 5000,
    },
    "tools": {
        "root": "",
        "allow_shell": False,
        "allowed_commands": ["git status", "git log", "git diff", "python -V", "node -v", "npm test"],
        "max_read_bytes": 200000,
        "web_timeout_s": 20,
    },
    "voice": {
        "wake_word": "orion",
        "wake_word_enabled": False,
        "voice": "",
        "rate": 0,
        "stt_model": "base",
        "speak_replies": False,
    },
    "computer": {
        "allow": False,
    },
    "server": {
        "host": "127.0.0.1",
        "port": 8767,
        "token_env": "ORION_TOKEN",
    },
    "agent": {
        "max_steps": 6,
        "temperature": 0.4,
        "max_tokens": 1024,
    },
}


def home() -> Path:
    """Return the durable data directory for Orion."""
    override = os.environ.get("ORION_HOME")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return Path(base) / "Orion"
    return Path(os.path.expanduser("~")) / ".orion"


def _merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-merge ``patch`` onto a copy of ``base``."""
    result = copy.deepcopy(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


class Config:
    """Read/write Orion settings.

    A missing or corrupt file falls back to defaults instead of crashing the
    engine, and a broken file is kept as ``config.json.bad`` so the user can
    recover what they typed.
    """

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.directory = home()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = Path(path) if path else self.directory / "config.json"
        self.data: Dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load_error: str | None = None
        self.load()

    def load(self) -> Dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self.data
        except OSError as exc:
            self.load_error = f"could not read {self.path}: {exc}"
            return self.data
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            self.load_error = f"invalid JSON in {self.path}: {exc}"
            try:
                self.path.replace(self.path.with_suffix(".json.bad"))
            except OSError:
                pass
            return self.data
        if isinstance(parsed, dict):
            self.data = _merge(DEFAULT_CONFIG, parsed)
        else:
            self.load_error = f"{self.path} does not contain an object"
        return self.data

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=str(self.path.parent), prefix="config.", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(self.data, stream, indent=2, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, dotted: str, value: Any, persist: bool = True) -> None:
        parts = dotted.split(".")
        node = self.data
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value
        if persist:
            self.save()

    @property
    def providers(self) -> list[Dict[str, Any]]:
        value = self.data.get("providers")
        return value if isinstance(value, list) else []

    @property
    def data_dir(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory

    def tool_root(self) -> Path:
        raw = str(self.get("tools.root") or "").strip()
        root = Path(raw).expanduser() if raw else self.data_dir / "workspace"
        root.mkdir(parents=True, exist_ok=True)
        return root


def load(path: str | os.PathLike[str] | None = None) -> Config:
    return Config(path)
