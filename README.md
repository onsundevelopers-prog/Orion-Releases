# Orion Releases

Downloadable builds of **Orion PQC Core** — a transparent floating orb that opens into an
AI chat and a full console for the Orion control plane. The source code is private and does
not live here; this repository holds only the finished installers.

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
- Chat and the app share one connection and one transcript. Replies are streamed from the
  local services, and a failure is shown as a failure, never as a canned answer.

Closing the chat does not quit: the orb stays in the tray until you quit from there.

## What the installer does

- **Bundles a Python runtime**, so Python, pip and a terminal are not needed.
- Installs to `%LOCALAPPDATA%` with Start-menu and desktop shortcuts.
- Starts the Orion services and stops them when you quit.
- Logs and model caches stay in `%LOCALAPPDATA%\Orion` and survive an uninstall.

## What it needs from your machine

Orion answers through a local model server on `127.0.0.1:1234` (LM Studio's default). Start
one and load a model before expecting replies; with nothing listening, the chat says so
instead of inventing an answer. Voice models are downloaded on first use, so the first voice
interaction needs a network connection.

## When something is wrong

Open **Settings → Services**. It shows the interpreter the app chose, where it looked for the
service scripts, which of them it found, and the log paths — every value read from the real
backend rather than assumed. Logs are in `%APPDATA%\Orion\logs`.

To force a specific interpreter, set `ORION_PYTHON` to its full path before launching.

## Building from source

This repository is a download host; the app is built by the `Desktop app` workflow from the
private source repository. Pushing a `v*` tag builds and tests both platforms, then attaches
`OrionSetup.zip` and the disk images to a new release — which is what moves the download link
above to the new build.

## Licence

No licence is granted yet beyond installing the software for evaluation. Distribution and
commercial use are not permitted without written permission.
