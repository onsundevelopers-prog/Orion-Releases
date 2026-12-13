# Orion Releases

Downloadable builds of **Orion PQC Core** — a transparent floating orb that opens into an
AI chat and a full console for the Orion control plane. The source code is private and does
not live here; this repository holds the finished installers and the assistant engine that
the app runs.

## Download

Latest Windows build:
https://github.com/onsundevelopers-prog/Orion-Releases/releases/latest/download/OrionSetup.zip

That address is permanent: every new release replaces the file behind it, so a link to it
never breaks. macOS builds (`.dmg`) are on the [releases page](https://github.com/onsundevelopers-prog/Orion-Releases/releases).

1. Download `OrionSetup.zip` and extract it.
2. Run `OrionSetup.exe`.
3. **The build is unsigned**, so Windows SmartScreen will warn on first run. Choose
   “More info” then “Run anyway” if you trust the build. macOS will refuse the disk image
   until it is signed; that is expected.

Windows 10 and 11, 64-bit.

## What you get

A single application, not a window that opens a browser:

- **The orb.** A 112×112 floating sphere with no frame and no background — the sphere is the
  only thing drawn, on a genuinely transparent window. Drag it anywhere.
- **Click it** and it expands into a compact chat. `Ctrl+Shift+O` (⌘⇧O on macOS) summons it
  from anywhere; the tray icon does the same.
- **The app window** has three tabs: a console, the live HUD, and settings — including the
  first-run onboarding that checks your machine and tells you what is missing.
- **One assistant thread**, shared by the orb and the window: streaming replies, visible
  tool steps, approval prompts before anything is written or executed, and a status strip
  that reads the real engine state.

Closing the chat does not quit: the orb stays in the tray until you quit from there.

## The assistant engine

The conversation is served by `orion/` in this repository, a provider-independent engine:

- **Models:** LM Studio, Ollama and any OpenAI-compatible server, local first. Cloud is off
  until you enable it, and it never sends anything without a key you configure.
- **Memory:** SQLite, survives restarts, retrieved by relevance, with secrets redacted.
- **Tools:** files, system facts, web search and page reading, cited research gathering,
  tasks, notes, approved shell commands, approved Windows screen control.
- **Agents:** personal assistant, research, coding, productivity, monitoring, system,
  with handoffs.
- **Schedules:** durable and retried, but only while the engine runs.
- **Voice:** system speech out (SAPI/`say`/`espeak-ng`), faster-whisper speech in,
  wake-word parsing.
- **Security:** ML-KEM-768, ML-DSA-65 and an X25519 hybrid through liboqs, plus a
  loopback-only API with an optional token.

Run it without the desktop shell:

```bash
python3 -m orion serve        # ws://127.0.0.1:8767
python3 -m orion doctor       # what is reachable, and what is missing
python3 -m orion ask "summarise my tasks"
python3 -m orion memory list
python3 -m orion tasks list
```

The engine has no third-party dependency for chat, memory, tools, agents or the server.
Speech input needs `faster-whisper` and `sounddevice`; post-quantum sessions need
`liboqs-python` and `cryptography`.

Setup, the protocol, the security model and the exact test results are in
[`docs/engineering/JARVIS_ENGINE.md`](docs/engineering/JARVIS_ENGINE.md). That file also
lists what is **not** verified — Windows screen control, the installer, and any visual
state all need a real desktop.

## What the installer does

- **Bundles a Python runtime**, so Python, pip and a terminal are not needed.
- Installs to `%LOCALAPPDATA%` with Start-menu and desktop shortcuts.
- Starts the Orion engine and stops it when you quit.
- Logs, memory and model caches stay in `%LOCALAPPDATA%\Orion` and survive an uninstall.

## What it needs from your machine

Orion answers through a local model server on `127.0.0.1:1234` (LM Studio's default) or
`127.0.0.1:11434` (Ollama). Start one and load a model before expecting replies; with
nothing listening, the chat says so instead of inventing an answer. Voice models are
downloaded on first use, so the first voice interaction needs a network connection.

## When something is wrong

Open **Settings → Services**. It shows the interpreter the app chose, where it looked for the
engine, which parts it found, and the log paths — every value read from the real backend
rather than assumed. Logs are in `%APPDATA%\Orion\logs`.

`python3 -m orion doctor` prints the same facts from a terminal.

To force a specific interpreter, set `ORION_PYTHON` to its full path before launching.

## Building from source

The app is built by the `Desktop app` workflow from the private source repository. Pushing a
`v*` tag builds and tests both platforms, then attaches `OrionSetup.zip` and the disk images
to a new release — which is what moves the download link above to the new build.

Run the tests from a checkout:

```bash
python3 -m unittest discover -s tests -t .
cd desktop && npm ci && npm test
```

## Licence

No licence is granted yet beyond installing the software for evaluation. Distribution and
commercial use are not permitted without written permission.
