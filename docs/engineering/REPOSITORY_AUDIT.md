# Repository audit — Phase One

Audited 2026-12-02. Method: every file in the workspace repository was read; the private
`Jackal447/Orion-PQC-Core` and `onsundevelopers-prog/hawkwire` trees were enumerated via
the GitHub API; the desktop test suite was executed against the real renderer and link
code; the shipped Modbus handler was driven with malformed frames
(`proof/modbus-probe.py`). Claims below are marked **[read]**, **[ran]** or **[api]**.

---

## 1. Inventory

### 1.1 `Orion-Releases` (this workspace) — download host

| Path | Lines | Role |
|---|---|---|
| `.github/workflows/desktop-app.yml` | 185 | Build + test + publish Windows/macOS installers on a `v*` tag |
| `desktop/main/index.js` | 567 | App lifecycle, tray, shortcut, all IPC, smoke test |
| `desktop/main/backend.js` | 255 | Finds a Python interpreter, spawns/stops services, reports status honestly |
| `desktop/main/link.js` | 226 | One WebSocket, transcript persistence, reconnect with backoff |
| `desktop/main/settings.js` | 101 | Atomic JSON settings store |
| `desktop/main/windows.js` | 229 | Window creation, transparency flags, eased bounds animation |
| `desktop/main/preload/{app,orb}.js` | 34 / 22 | Narrow `contextBridge` surfaces |
| `desktop/renderer/app/app.js` | 682 | Console, HUD embed, settings, onboarding |
| `desktop/renderer/app/app.css` | 934 | App styling |
| `desktop/renderer/orb/orb.js` | 579 | WebGL orb shader + chat |
| `desktop/renderer/orb/orb.css` | 574 | Orb + chat styling |
| `desktop/hud/*`, `desktop/orion_hud.html` | 1,479 | **Copies** of the private repo's HUD, synced at build time |
| `desktop/test/{link,ui}.test.js` | 536 | 14 tests (5 protocol, 9 renderer) |
| `desktop/scripts/*.mjs`, `build/*` | 289 | HUD sync, runtime marker, icon generation |
| `upstream/` | ~2,700 | Partial snapshot of the private source repo (**not** the source of truth) |
| `fold/jarvis-desktop/` | 658 | Dead prototype: Tauri-era `App.tsx`, old Electron shell |
| `proof/` | — | Untracked verification artefacts from earlier sessions + this audit |

### 1.2 `Jackal447/Orion-PQC-Core` (private) **[api]**

89 root entries. Python ~20 modules; a 30 MB `voices.json`; four mp3s duplicated in
`audio/` and `website/audio/`; committed logs, a SQLite database, a screen capture, and
`.env/Grok/Grok`. No `desktop/` in this repo's `main` (the Electron app is built from the
release repository's copy).

Key modules: `orion_pqc_server.py` (50,701 B), `alfred_voice.py` (26 KB),
`substation_plc.py` (5.3 KB), `pqc_transport.py` (1.3 KB), `orion_swarm_pqc.py` (2.9 KB),
`cairn_blackboard.py`, `orion_memory.py`, `orion_tools.py`, `orion_vision.py`,
`orion_sentinel.py`, `orion_eagle_eye.py`, `orion_tactical.py`, `lattice_os.py`,
`os_execution_node.py`, `orion_watchdog.py`.

### 1.3 `onsundevelopers-prog/hawkwire` (private) **[api]**

Static site. `src/components/hawkwire-landing.tsx` alone is 137 KB (2,922 lines) with CSS
in template strings; bundle is a single 508 KB chunk. One test file
(`tests/navigation.test.mjs`, 3.3 KB) checking that header/CTA links point at sections
that exist. `ENGINEERING.md` documents its own gaps (P1: contact form is a `mailto:`
handoff; P2: dead legal links; P2: permanent "All systems normal" badge).

---

## 2. What works

Verified by execution, not inspection.

| Capability | Evidence |
|---|---|
| Link protocol: register, command, transcript, reconnect, persona, history | `npm test` 5/5 **[ran]** |
| Renderer: onboarding 4 steps, honest failure, nav, offline state, settings write-through, real backend facts | `npm test` 9/9 **[ran]** |
| Electron security posture | `contextIsolation:true`, `sandbox:true`, `nodeIntegration:false`, minimal preload **[read]** |
| Settings/history durability | temp-file + rename, corrupt-file fallback **[read]** |
| Backend failure reporting | distinct `no-python` / `no-scripts` / `spawn-failed` / `timeout` with the interpreter and log paths surfaced in Settings **[read]** |
| Released installers | v1.0.6 assets present and resolving (Windows zip, two dmgs) **[ran]** |
| Neutral, unresolvable-on-failure chat | offline send returns `{ok:false,reason:'offline'}`; no canned answers **[read]** |

This is a genuinely decent desktop shell. The problems are in the product underneath it.

## 3. What is incomplete

| # | Item | Reality |
|---|---|---|
| I-1 | **HawkWire data plane** | Does not exist. No parser, no policy engine, no capture, no enforcement. |
| I-2 | **Orion CLI** | Does not exist. No entry point, no subcommands. |
| I-3 | **Orion control plane / management API** | Does not exist. The app talks to a chat socket, not to a management API. |
| I-4 | **Device & policy management** | Does not exist. No device model, no policy schema, no revisions. |
| I-5 | **Audit log** | Does not exist. Decisions are `print()` and ephemeral `feed` messages. |
| I-6 | **Authentication / identity** | Does not exist. The socket accepts anything on loopback. |
| I-7 | **PQC in the product path** | `pqc_transport.py` is never imported by the server. Dead code. |
| I-8 | **Update mechanism** | Not configured. No `autoUpdater`, no feed, no signature. |
| I-9 | **macOS service runtime** | No Python bundled for macOS (BUG-007). |
| I-10 | **Alerting** | Only in-chat `feed` strings. Nothing persistent, nothing actionable. |

## 4. What is broken

Full detail in `BUG_TRACKER.md`; measured results in `TEST_RESULTS.md` §3.

| ID | Sev | Defect |
|---|---|---|
| BUG-001 | P1 | Malformed FC16 is **partially applied**: register 1 went 5000 → 1 with no exception response **[ran]** |
| BUG-002 | P1 | Unimplemented function code (0x05, 0x0F, 0x2B) gets **no reply at all**; a real client hangs **[ran]** |
| BUG-003 | P1 | `MBAP length = 0xFFFF` parks the handler forever — unbounded read, no timeout **[ran]** |
| BUG-004 | P1 | `FC3 count > 127` closes the connection silently (byte-count byte overflows) **[ran]** |
| BUG-005 | P2 | `FC3 start=65535` returns a fabricated zero for a register that does not exist **[ran]** |
| BUG-006 | P2 | `MBAP length 0/1` closes the connection with no exception response **[ran]** |
| BUG-007 | P1 | macOS installer bundles no interpreter, so its services cannot start on a clean Mac **[read]** |
| BUG-008 | P2 | `desktop/hud/*` is a committed duplicate of the root `hud/*`; identical today, free to drift **[ran]** |
| BUG-009 | P3 | `version 1.0.5` while tag is `v1.0.6`; dmg filenames disagree with the release **[read]** |
| BUG-011 | P2 | No idle timeout on Modbus connections → unbounded task/socket growth |

## 5. Duplicate and dead code

| Item | Assessment |
|---|---|
| `desktop/hud/`, `desktop/orion_hud.html` vs root `hud/`, `orion_hud.html` | Byte-identical today (`diff -q` silent) **[ran]**. Two committed copies of 1,479 lines, one synced at build time. One must go. |
| `audio/*.mp3` vs `website/audio/*.mp3` | Identical blobs, both committed. |
| `fold/jarvis-desktop/` | Dead prototype. `App.tsx` (427 lines) has no build config, no dependencies installed, and nothing references it. **Delete.** |
| `upstream/main.js` | Legacy shell with `nodeIntegration:true, contextIsolation:false`. Superseded by `desktop/main/`. Deleting it removes a real hazard. |
| `orion_swarm_pqc.py`, `lattice_os.py`, `os_execution_node.py` | Not imported by the server. Unwired experiments. |
| `beware` files in the private repo: `cd $HOMEOneDriveDesktop.txt`, `import json.txt`, `map_viewer.py.txt`, `latest_target.json`, `beacon_*.log`, `pqc_server.log` | Shell/notes/log debris committed alongside source. |

## 6. Dependency audit

| Dependency | Version | Verdict |
|---|---|---|
| `electron` | ^33.2.0 | Fine, but not pinned (caret) — a release build should pin. |
| `electron-builder` | ^25.1.8 | Fine. |
| `ws` | ^8.18.0 | Fine, actively maintained. |
| `jsdom` (dev) | ^25.0.1 | Fine. |
| `pqcrypto` | `>=0.3.4` | **Unpinned and the 0.3.x line wraps PQClean, which is retired/archived.** 1.0.0 (Aug 2026) moved to Rust implementations. Pin it, and prefer `cryptography>=48` (ML-KEM/ML-DSA, OpenSSL/AWS-LC backend) for anything shipped. |
| `cryptography` | `>=42` | Too old a floor for PQC; 48+ is where ML-KEM/ML-DSA live. |
| `websockets` | `>=12,<16` | Fine. |
| `pymodbus` | `>=3.6` | **Declared but unused** — the Modbus server is hand-rolled. Either use it or drop it. |
| `numpy` | `>=1.26,<3` | Pulled in for the noise terms; not justified for `random.uniform`. |
| `faster-whisper`, `kokoro-onnx` | — | Heavy (ctranslate2, onnxruntime). Reasonable for voice, but they dominate installer size and are not required to run the product. |
| `comtypes`, `pycaw`, `mss`, `pillow`, `sounddevice`, `psutil` | — | Windows-only, imported by modules not in the desktop path. |

No `package-lock.json` for the Python side (no hashes, no reproducibility). The desktop
lockfile exists and is respected by CI (`npm install` — note: `npm ci` would be stricter).

## 7. Build, test and CI

| Aspect | State |
|---|---|
| Desktop tests | 14, all passing **[ran]** |
| Python tests | **none** — no `test_*.py`, no pytest config |
| Renderer/UI tests | jsdom only; no real browser, no window-server test |
| End-to-end | `--smoke-test` in `main/index.js` exists (good) but is not run in CI |
| CI trigger | `v*` tag or manual. **No test on pull requests or branch pushes.** |
| CI matrix | `windows-latest`, `macos-latest` |
| Lint / format | none configured for JS or Python |
| Type checking | none; the Electron code is plain JS without JSDoc typedefs |
| Code signing | explicitly disabled (`CSC_IDENTITY_AUTO_DISCOVERY: "false"`) |
| `npm ci` vs `npm install` | uses `npm install`, which can drift from the lockfile |
| Python reproducibility | none (no pinned requirements with hashes) |

## 8. Documentation

| Document | State |
|---|---|
| `README.md` (this repo) | Accurate and honest. |
| `hawkwire/README.md` | **Exemplary** — states plainly what is and is not implemented. |
| `hawkwire/ENGINEERING.md` | Good: layout, invariants, known gaps. |
| `Jackal447/Orion-PQC-Core/README.md` | Overstates: calls the project a "post-quantum communication … platform" and lists features (memory, sentinel, eagle eye) that are not wired into the product. Its own caveat ("do not connect to live infrastructure") is the honest part. |
| Architecture docs | None for Orion/Core. This directory is the first. |
| CLI reference | N/A — no CLI. |
| Security documentation | None. |

## 9. Summary judgement

The **desktop shell is real software** and its security posture is better than its
surroundings. Everything it talks to is a **simulation demo with a security-themed name**.
HawkWire is a **web page about a product that does not exist yet**.

The mission can be pursued — but it must start by naming that plainly, which is what the
roadmap does: build the data plane from nothing, make the control plane real, and stop
calling the simulator a crypto core until it is one.
