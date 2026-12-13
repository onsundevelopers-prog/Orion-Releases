"""Model providers and routing.

Every provider speaks the OpenAI-compatible chat API, because that one shape is
implemented by LM Studio, Ollama, llama.cpp's server, vLLM, OpenRouter and
OpenAI itself. The router prefers a local provider and only reaches the cloud if
the user enabled it and a key is present.

Nothing here invents an answer: if no provider is reachable the caller gets a
``ProviderError`` that the UI shows as-is.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, Iterable, List, Optional

Message = Dict[str, str]


class ProviderError(RuntimeError):
    """A provider could not answer. The message is user-facing."""


@dataclass
class ProviderStatus:
    id: str
    local: bool
    model: str
    reachable: bool
    models: List[str] = field(default_factory=list)
    latency_ms: Optional[int] = None
    error: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "local": self.local,
            "model": self.model,
            "reachable": self.reachable,
            "models": self.models,
            "latency_ms": self.latency_ms,
            "error": self.error,
        }


class OpenAICompatProvider:
    """A single OpenAI-compatible endpoint."""

    def __init__(self, spec: Dict[str, Any], timeout: float = 120.0) -> None:
        self.id = str(spec.get("id") or "provider")
        self.base_url = str(spec.get("base_url") or "").rstrip("/")
        self.model = str(spec.get("model") or "")
        self.api_key_env = str(spec.get("api_key_env") or "")
        self.local = bool(spec.get("local"))
        self.timeout = float(spec.get("timeout_s") or timeout)
        self._models: List[str] = []

    # -- configuration -------------------------------------------------
    def api_key(self) -> str:
        if not self.api_key_env:
            return ""
        return os.environ.get(self.api_key_env, "").strip()

    def configured(self) -> bool:
        if not self.base_url.startswith(("http://", "https://")):
            return False
        if not self.local and not self.api_key():
            return False
        return True

    def missing_requirement(self) -> str:
        if not self.base_url.startswith(("http://", "https://")):
            return "no base_url is set"
        if not self.local and not self.api_key():
            return f"the environment variable {self.api_key_env or 'API key'} is not set"
        return ""

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        key = self.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _url(self, suffix: str) -> str:
        return f"{self.base_url}{suffix}"

    # -- health --------------------------------------------------------
    def list_models(self, timeout: float = 5.0) -> List[str]:
        request = urllib.request.Request(self._url("/models"), headers=self._headers(), method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
        items = payload.get("data") if isinstance(payload, dict) else None
        models = []
        for item in items or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                models.append(item["id"])
        self._models = models
        return models

    def health(self, timeout: float = 4.0) -> ProviderStatus:
        if not self.configured():
            return ProviderStatus(self.id, self.local, self.model, False, error=self.missing_requirement())
        started = time.time()
        try:
            models = self.list_models(timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            return ProviderStatus(self.id, self.local, self.model, False, error=_describe(exc))
        model = self.model or (models[0] if models else "")
        return ProviderStatus(
            self.id,
            self.local,
            model,
            True,
            models=models,
            latency_ms=int((time.time() - started) * 1000),
        )

    # -- inference -----------------------------------------------------
    def payload(
        self,
        messages: Iterable[Message],
        model: Optional[str] = None,
        temperature: float = 0.4,
        max_tokens: int = 1024,
        stream: bool = True,
    ) -> Dict[str, Any]:
        return {
            "model": model or self.model or (self._models[0] if self._models else ""),
            "messages": list(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }

    async def stream_chat(
        self,
        messages: Iterable[Message],
        model: Optional[str] = None,
        temperature: float = 0.4,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        """Yield text deltas. Raises ProviderError if nothing arrives."""
        if not self.configured():
            raise ProviderError(f"{self.id}: {self.missing_requirement()}")

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        body = self.payload(messages, model, temperature, max_tokens, stream=True)

        def worker() -> None:
            produced = False
            try:
                request = urllib.request.Request(
                    self._url("/chat/completions"),
                    data=json.dumps(body).encode("utf-8"),
                    headers=self._headers(),
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    content_type = response.headers.get("Content-Type", "")
                    if "text/event-stream" not in content_type:
                        raw = response.read().decode("utf-8", "replace")
                        text = _message_text(json.loads(raw or "{}"))
                        if not text:
                            raise ProviderError(f"{self.id}: the model returned an empty reply")
                        loop.call_soon_threadsafe(queue.put_nowait, ("delta", text))
                        loop.call_soon_threadsafe(queue.put_nowait, ("done", None))
                        return
                    for raw_line in response:
                        line = raw_line.decode("utf-8", "replace").strip()
                        if not line or line.startswith(":"):
                            continue
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data in ("[DONE]", "DONE"):
                            break
                        try:
                            chunk = json.loads(data)
                        except ValueError:
                            continue
                        delta = _delta_text(chunk)
                        if delta:
                            produced = True
                            loop.call_soon_threadsafe(queue.put_nowait, ("delta", delta))
                if not produced:
                    raise ProviderError(f"{self.id}: the model returned an empty reply")
                loop.call_soon_threadsafe(queue.put_nowait, ("done", None))
            except BaseException as exc:  # noqa: BLE001 - forwarded to the caller
                loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))

        threading.Thread(target=worker, name=f"orion-{self.id}", daemon=True).start()

        while True:
            kind, value = await queue.get()
            if kind == "delta":
                yield value
            elif kind == "done":
                return
            else:
                raise _provider_error(self.id, value)

    async def complete(
        self,
        messages: Iterable[Message],
        model: Optional[str] = None,
        temperature: float = 0.4,
        max_tokens: int = 1024,
    ) -> str:
        parts: List[str] = []
        async for delta in self.stream_chat(messages, model, temperature, max_tokens):
            parts.append(delta)
        return "".join(parts)


def _provider_error(provider_id: str, exc: BaseException) -> ProviderError:
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        return ProviderError(f"{provider_id}: HTTP {exc.code} {detail}".strip())
    if isinstance(exc, (TimeoutError, urllib.error.URLError)):
        return ProviderError(f"{provider_id}: {_describe(exc)}")
    return ProviderError(f"{provider_id}: {type(exc).__name__}: {exc}")


def _describe(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        return f"cannot reach the server ({reason or exc})"
    if isinstance(exc, TimeoutError):
        return "the request timed out"
    return f"{type(exc).__name__}: {exc}"


def _delta_text(chunk: Any) -> str:
    try:
        choice = chunk["choices"][0]
    except (KeyError, IndexError, TypeError):
        return ""
    delta = choice.get("delta") if isinstance(choice, dict) else None
    if isinstance(delta, dict) and isinstance(delta.get("content"), str):
        return delta["content"]
    return ""


def _message_text(payload: Any) -> str:
    try:
        return str(payload["choices"][0]["message"]["content"] or "")
    except (KeyError, IndexError, TypeError):
        return ""


class ModelRouter:
    """Ordered fallback across providers, local first."""

    def __init__(self, config: Any) -> None:
        self.config = config
        self.providers: List[OpenAICompatProvider] = [
            OpenAICompatProvider(spec, timeout=float(config.get("routing.timeout_s", 120) or 120))
            for spec in config.providers
            if isinstance(spec, dict)
        ]
        self.active_id: Optional[str] = None
        self.active_model: str = ""
        self.last_error: Optional[str] = None

    def ordered(self) -> List[OpenAICompatProvider]:
        mode = str(self.config.get("routing.mode", "local_first"))
        allow_cloud = bool(self.config.get("routing.allow_cloud"))
        preferred = str(self.config.get("routing.preferred_provider") or "")
        providers = list(self.providers)
        if mode == "cloud_first":
            providers.sort(key=lambda item: (item.local, item.id))
        else:
            providers.sort(key=lambda item: (not item.local, item.id))
        usable = [p for p in providers if p.local or allow_cloud]
        if preferred:
            usable.sort(key=lambda item: (item.id != preferred, not item.local))
        return usable

    def by_id(self, provider_id: str) -> Optional[OpenAICompatProvider]:
        for provider in self.providers:
            if provider.id == provider_id:
                return provider
        return None

    def select(self, provider_id: str, model: str = "") -> None:
        provider = self.by_id(provider_id)
        if provider is None:
            raise ProviderError(f"unknown provider: {provider_id}")
        if not provider.local and not self.config.get("routing.allow_cloud"):
            raise ProviderError("cloud providers are disabled in settings (routing.allow_cloud is false)")
        if not provider.configured():
            raise ProviderError(f"{provider.id}: {provider.missing_requirement()}")
        self.active_id = provider.id
        self.active_model = model or provider.model
        if model:
            provider.model = model

    def status(self) -> Dict[str, Any]:
        provider = self.by_id(self.active_id) if self.active_id else None
        return {
            "active_provider": self.active_id,
            "active_model": self.active_model or (provider.model if provider else ""),
            "local": bool(provider.local) if provider else None,
            "mode": self.config.get("routing.mode", "local_first"),
            "allow_cloud": bool(self.config.get("routing.allow_cloud")),
            "last_error": self.last_error,
        }

    async def health_all(self) -> List[ProviderStatus]:
        results = await asyncio.gather(
            *[asyncio.to_thread(provider.health) for provider in self.providers],
            return_exceptions=True,
        )
        statuses: List[ProviderStatus] = []
        for provider, result in zip(self.providers, results):
            if isinstance(result, ProviderStatus):
                statuses.append(result)
            else:
                statuses.append(ProviderStatus(provider.id, provider.local, provider.model, False, error=str(result)))
        return statuses

    async def stream(
        self,
        messages: Iterable[Message],
        temperature: float = 0.4,
        max_tokens: int = 1024,
        model: Optional[str] = None,
    ) -> AsyncIterator[str]:
        payload_messages = list(messages)
        candidates = self.ordered()
        if self.active_id:
            active = self.by_id(self.active_id)
            if active is not None:
                candidates = [active] + [p for p in candidates if p.id != active.id]
        errors: List[str] = []
        for provider in candidates:
            if not provider.configured():
                errors.append(f"{provider.id}: {provider.missing_requirement()}")
                continue
            started = False
            try:
                async for delta in provider.stream_chat(
                    payload_messages,
                    model=model or (self.active_model if provider.id == self.active_id else None) or provider.model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                ):
                    if not started:
                        started = True
                        self.active_id = provider.id
                        self.active_model = model or provider.model
                        self.last_error = None
                    yield delta
                if started:
                    return
            except ProviderError as exc:
                errors.append(str(exc))
                if started:
                    raise
                if not bool(self.config.get("routing.fallback")):
                    raise
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{provider.id}: {exc}")
                if started:
                    raise ProviderError(f"{provider.id}: {exc}") from exc
        self.last_error = "; ".join(errors) or "no model provider is configured"
        raise ProviderError(self.last_error)
