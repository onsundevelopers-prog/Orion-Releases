# Progress log

Newest first. Each entry states what was done and how it was verified. A "verified" line
means a command was run in this workspace and its output is quoted in `TEST_RESULTS.md`.

---

## 2026-12-13 · Assistant engine v2

**Done**

- Added `orion/`: provider routing (LM Studio, Ollama, any OpenAI-compatible endpoint,
  local first), SQLite memory with BM25 retrieval and secret redaction, 35 validated tools
  with workspace confinement and approvals, six agents with a tool loop and handoff,
  durable scheduler, voice adapters, Windows computer driver, PQC adapter and a
  dependency-free WebSocket server.
- Wired the desktop: engine started by `backend.js`, streaming, tool and approval events,
  a real status strip, approval bar, stop button and a model panel.
- Fixed a real layout defect found by measuring the console in Chromium: hidden panes were
  still laid out because `.pane { display: flex }` beat `[hidden]`.
- Wrote `tests/` (63 tests) and two link protocol tests; documented
  `docs/engineering/JARVIS_ENGINE.md`.

**Verified**

- `python3 -m unittest discover -s tests -t .` → 63 pass, 2 skipped (liboqs absent).
- `cd desktop && npm test` → 16 pass.
- `tests/test_integration.py` drives a real HTTP model, the engine, a WebSocket client, an
  approval and a real file write.
- Chromium at 1180×780: pane 970 px, status strip 918×32 in one row, no overflow.

**Not verified**

- Windows screen control, Electron windows, installers, PQC operations (library absent)
  and any always-on wake-word loop.

---

## 2026-12-02 · Phase One: repository intelligence

**Done**

- Read every file in this workspace repository (`desktop/`, `upstream/`, `fold/`, CI,
  packaging) and enumerated the two private repositories through the GitHub API.
- Traced the real data flow from an operator keystroke to a Modbus register write, and
  found that it passes through substring matching in a chat handler.
- Established that **HawkWire has no product code** — it is a static site, exactly as its
  own README states.
- Established that **the PQC transport is not in the product's data path**: the desktop app
  speaks plaintext WebSocket to `127.0.0.1:8765`, and `orion_pqc_server.py` never imports
  `pqc_transport`.
- Ran the existing desktop suite: **14/14 pass**.
- Wrote `proof/modbus-probe.py`, which imports the shipped `handle_modbus_client` (with
  unrelated dependencies stubbed) and drives it with 12 hostile frames. Found six defects,
  including a **partially applied FC16 write** that changed register 1 from 5000 to 1.
- Confirmed `desktop/hud/*` is byte-identical to the root `hud/*` (committed duplicate).
- Confirmed the macOS build bundles **no Python interpreter**, so its services cannot start
  on a clean Mac.
- Confirmed the three published download URLs resolve (200, sizes match v1.0.6 assets).
- Investigated `pqcrypto`: 0.3.x wraps PQClean, which is retired and archived; 1.0.0 moved to
  Rust implementations. Recommended pinning, or `cryptography>=48` for shipped code.
- Wrote the thirteen engineering documents in this directory.

**Verified**

- `NODE_PATH=… node --test desktop/test/link.test.js desktop/test/ui.test.js` → 14 pass, 0 fail.
- `python3 proof/modbus-probe.py` → 12 frames, results in `TEST_RESULTS.md` §3.
- `diff -q desktop/hud/cortex.js upstream/hud/cortex.js` → no output (identical).
- `curl -sSI -L …/releases/latest/download/OrionSetup{,-arm64,-x64}…` → 200 × 3.

**Not done, deliberately**

- No product code was changed. The mission says not to refactor before understanding the
  system, and the understanding changed what the system is.
- No key rotation, no history purge, no commit to the private repositories: those are owner
  actions (SEC-01) and irreversible.

**Next**

1. Owner rotates the OpenRouter key and purges `.env/Grok/Grok` (SEC-01).
2. Stage 0 deletions (dead prototype, legacy shell, duplicated HUD, committed artefacts).
3. Stage 1: the `orion-modbus` crate plus the regression suite from the probe.

---

## Earlier (prior sessions, summarised)

- v1.0.4–v1.0.6 of the desktop app built and published; orb reworked into an iridescent
  Siri-style plasma with a rim-only halo.
- Permanent macOS asset names added to the release workflow; macOS rows added to the
  HawkWire site on branch `feat/macos-download` (PR #1 open).
- Verified the orb shader by parsing it and by a pixel-exact JS mirror; **not** visually
  verified in a browser — this VM cannot launch one (no GL libraries, no root).
