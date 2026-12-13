# Orion assistant engine (v2)

Status: implemented in this workspace on 2026-12-13. Everything marked **[ran]** was
executed here; everything unmarked is a design statement, not a test result.

## 1. Repository finding

`https://github.com/Jackal447/Orion-PQC-Core` returns **404** for an unauthenticated
request (checked through the GitHub API). The user `Jackal447` exists; the repository is
private, renamed or does not exist. The workspace already contains the Orion source it is
built from: the Electron shell in `desktop/`, the Python core snapshot in `upstream/`, and
the release host `onsundevelopers-prog/Orion-Releases`. The engine below was added to this
repository. Nothing was copied from OpenJarvis.

`open-jarvis/OpenJarvis` (Apache-2.0) was cloned and read for architecture only: provider
engines, agent registry, memory, tools, scheduler and desktop overlay. No source was
reused, so no licence notice is required; the reference is recorded here.

## 2. Why a new engine

The shipped `orion_pqc_server.py` is a 1,110-line message handler: it matches keywords,
simulates a 500 kV substation, and calls LM Studio or OpenRouter directly. It has no
memory, no tools, no agents, no scheduler, no session authentication and no tests. The
desktop app's own audit (`REPOSITORY_AUDIT.md`) says the same.

The new engine is separate, standard-library only, and testable:

| Module | Responsibility |
|---|---|
| `orion/config.py` | One JSON file in `ORION_HOME`; keys are env-var **names**, never values |
| `orion/providers.py` | OpenAI-compatible providers (LM Studio, Ollama, llama.cpp, vLLM, OpenRouter, OpenAI), health, streaming, local-first fallback |
| `orion/memory.py` | SQLite memories + conversation history, BM25 retrieval, secret redaction |
| `orion/tools.py` | 35 tools with JSON-schema validation, workspace sandbox, permission levels, approvals |
| `orion/agents.py` | Six agents, routing, tool loop, handoff, cancellation, step limit |
| `orion/scheduler.py` | Durable schedules and run history, retry with backoff, supervised loop |
| `orion/voice.py` | SAPI / `say` / `espeak-ng` speech out, faster-whisper speech in, wake-word parsing |
| `orion/computer.py` | Windows screenshot, window list, focus, click, type through Win32 |
| `orion/pqc.py` | ML-KEM-768 + ML-DSA-65 through liboqs, X25519 + HKDF + AES-GCM hybrid, replay window |
| `orion/wsserver.py` | Minimal RFC 6455 server (no dependency) |
| `orion/server.py` | Local WebSocket API, approvals, status, memory/tasks/voice/model messages |
| `orion/__main__.py` | `serve`, `ask`, `status`, `models`, `doctor`, `memory`, `tasks`, `security`, `voice` |

## 3. Data flow

```
console / orb
   │  ws://127.0.0.1:8767 (loopback, optional ORION_TOKEN)
   ▼
orion.server ──► Orchestrator ──► ModelRouter ──► LM Studio | Ollama | cloud
   │                 │
   │                 ├─► MemoryStore (SQLite, retrieval, history)
   │                 └─► Toolbox ──► files | system | web | research | tasks | computer
   ▼
events: status, agent, assistant_delta, assistant_replace, tool_start, tool_result,
        approval_request, assistant_done, notification
```

The model asks for a tool with one JSON object:

```json
{"tool": "fs.write", "args": {"path": "briefing.md", "text": "# Briefing"}}
```

That protocol works on every local server, because they do not agree on native function
calling. An unknown tool name in a fenced block is never executed.

## 4. Security model

- Server binds `127.0.0.1` only. A non-loopback bind is refused unless `ORION_TOKEN` is set.
- If `ORION_TOKEN` is set, `hello` must carry it.
- Origin header is checked; `file://`, `app://` and loopback origins are allowed.
- Tools validate arguments before execution.
- Files are confined to the workspace (`tools.root`, default `ORION_HOME/workspace`).
- Every write, execute and destructive tool needs an approval callback. The desktop sends
  only `read` permission with a command, so the user is asked for each one.
- Shell commands must match `tools.allowed_commands` and may not contain `; & | > < ` $`.
- Private and link-local URLs are blocked unless `tools.allow_local_http` is true.
- API keys are read from environment variables; they are never written to config or memory.
- Memory redacts API keys, GitHub tokens, bearer tokens and `password=`-style text.
- Computer control needs `computer.allow` **and** per-action approval.
- PQC operations raise when the library is missing. There is no hand-made cipher fallback.

## 5. What was verified here **[ran]**

```
python3 -m unittest discover -s tests -t .     -> 63 tests, 0 failures, 2 skipped
cd desktop && npm test                         -> 16 tests, 0 failures
python3 -m orion status                        -> real subsystem report
python3 -m orion doctor                        -> real provider health, no fabrication
```

The two skips are the ML-KEM/ML-DSA and hybrid-session tests: `liboqs-python` is not
installed in this VM. The code path is written and the test is not weakened; it runs once
the library is present.

`tests/test_integration.py` starts a real HTTP model server, a real engine and a real
WebSocket client, then drives: user command → streamed tool call → approval → `fs.write`
→ final streamed answer → file on disk. That is the production path end to end.

The console layout **was** measured and seen in Chromium at 1180×780 with the real CSS and
`app.js` and a stubbed preload bridge (`artifacts/app-view.png`): one-row status strip, no
horizontal overflow, streaming caret, approval bar above the composer, hidden panes at
0×0. Electron itself still did not run here, so window transparency, the tray and the
native frameless behaviour remain unverified.

The measurement found a real pre-existing defect: `.pane { display: flex }` overrode the
`hidden` attribute, so all three panes were laid out side by side and each got a third of
the window. `[hidden] { display: none !important; }` fixes it.

## 6. Setup

### Models (local first)

1. Start LM Studio and load a model, server on `127.0.0.1:1234`, **or** run `ollama serve`
   and `ollama pull llama3.1`.
2. `python3 -m orion doctor` — `providers[].reachable` must be true for one of them.
3. Cloud is off by default. To allow it: `routing.allow_cloud: true` in
   `~/.orion/config.json` and the key in the named environment variable
   (for example `OPENAI_API_KEY`). The UI never asks for a key in a text field.

### Voice

- Speech out: built into Windows (SAPI), macOS (`say`) or Linux (`espeak-ng`).
- Speech in: `pip install faster-whisper sounddevice`. The model downloads on first use.
- Wake word: `voice.wake_word_enabled: true`. `voice.status` reports
  `wake_word_ready` only when a transcription backend exists. The listener reports
  `listening: false` until it is started; it never claims to listen while idle.

### Post-quantum

```bash
pip install liboqs-python cryptography   # plus the liboqs C library
python3 -m orion security                # available: true only when both are usable
```

`orion/pqc.py` implements ML-KEM-768 (FIPS 203), ML-DSA-65 (FIPS 204), an
X25519 + ML-KEM-768 hybrid through HKDF-SHA256, AES-256-GCM records with a counter nonce
and a 64-record replay window. It does **not** make all Orion data quantum-resistant:
it protects a session that explicitly uses it. Encryption at rest is the operating
system's; TLS is still needed for anything crossing a network.

### Computer control (Windows)

Set `computer.allow: true`. Tools: `computer.status`, `computer.screenshot`,
`computer.windows`, `computer.focus`, `computer.click`, `computer.type`. Each action is
approved in the app. Not tested here because this VM is Linux.

### Desktop

`desktop/main/backend.js` now starts `python -m orion serve` on port **8767** before the
optional telemetry services. The orb and console talk to that engine. `npm run dist:win`
packages `orion/` into `resources/app/orion`.

## 7. Known limitations (do not overstate these)

1. **PQC library absent.** `security.available` is false here. The hybrid session is
   untested in this environment. liboqs must be built for the target platform.
2. **Computer use is Windows-only and unexecuted here.** The ctypes calls are written
   against the Win32 API, but no Windows machine was available to run them.
3. **Wake-word listener is not a continuous service.** `VoiceEngine.listen_once` records
   one clip and transcribes it; there is no always-on loop yet. The status tells the truth.
4. **UI not seen.** Streaming, status chips, approvals and the model list are implemented
   and unit-tested at the protocol level, but this VM cannot render Electron.
5. **No VAD/noise suppression beyond faster-whisper's `vad_filter`.**
6. **No update channel or code signing.** Installers are still unsigned.
7. **Scheduler runs only while the engine runs.** Closing Orion stops schedules; the UI
   reports `scheduler.running` from the live loop.
8. **Web search uses DuckDuckGo's HTML endpoint.** It needs a network and can be
   rate-limited; the tool then says so instead of inventing results.
9. **No TLS for the local socket.** Loopback only, with an optional token. Anything
   remote needs the hybrid session plus a TLS terminator.
10. **No benchmark.** No latency or memory figure is claimed.
