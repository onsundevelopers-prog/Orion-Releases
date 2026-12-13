# Test results

Every result below was produced in this workspace on 2026-12-02. Commands are reproducible
from the repository root. Nothing here is a plan; failed or absent coverage is listed as
such.

---

## 1. Desktop application test suite

```bash
npm install --prefix proof/tools --no-audit --no-fund ws@8 jsdom@25   # deps only, no electron
NODE_PATH="$PWD/proof/tools/node_modules" \
  node --test desktop/test/link.test.js desktop/test/ui.test.js
```

Result: **14 pass, 0 fail, 0 skipped** (3.14 s).

| Suite | Test | Result |
|---|---|---|
| link | registers, sends commands, records both sides | pass |
| link | commands refused while the service is unreachable | pass |
| link | reconnects after the service drops, keeps the transcript | pass |
| link | history survives a restart and can be cleared | pass |
| link | persona selection reaches the server | pass |
| ui | first launch opens onboarding automatically | pass |
| ui | connect step runs a real check, reports failure honestly | pass |
| ui | passing check reported as connected; choices saved | pass |
| ui | returning users go straight to the console | pass |
| ui | navigation switches panes, HUD loads only when online | pass |
| ui | offline service disables sending and explains why | pass |
| ui | sending uses the shared command channel | pass |
| ui | settings toggles write through to persisted state | pass |
| ui | service facts come from the real backend status | pass |

These run against the real `link.js` (over a real WebSocket server) and the real renderer in
jsdom. They do **not** cover `backend.js`, `windows.js`, `settings.js` or `main/index.js`,
and nothing here opens a real window.

---

## 2. Release asset availability

```bash
BASE=https://github.com/onsundevelopers-prog/Orion-Releases/releases/latest/download
for f in OrionSetup.zip OrionSetup-arm64.dmg OrionSetup-x64.dmg; do
  curl -sSI -L "$BASE/$f" | grep -iE '^HTTP/|^content-length:'
done
```

| Asset | Status | Bytes |
|---|---|---|
| `OrionSetup.zip` | 200 | 115,906,832 |
| `OrionSetup-arm64.dmg` | 200 | 99,052,115 |
| `OrionSetup-x64.dmg` | 200 | 103,630,009 |

The permanent links work. That says nothing about whether the installers run correctly —
see `KNOWN_LIMITATIONS.md`.

---

## 3. Modbus/TCP handler, hostile input

```bash
python3 proof/modbus-probe.py
```

The probe imports the shipped `handle_modbus_client` from
`upstream/orion_pqc_server.py` with `websockets` and `alfred_voice` stubbed, starts it on a
loopback port, and sends real frames.

| # | Frame | Observed | Verdict |
|---|---|---|---|
| A1 | FC3 read 1 register | 11 bytes | correct |
| A2 | FC6 write reg 3 = 88 | 12 bytes | correct |
| A3 | FC3 read back reg 3 | 11 bytes | correct |
| B1 | FC 0x05 write single coil | **no reply** | BUG-002 |
| B2 | FC 0x0F write multiple coils | **no reply** | BUG-002 |
| B3 | FC 0x2B unknown | **no reply** | BUG-002 |
| C1 | MBAP length = 0 | connection closed | BUG-006 |
| C2 | MBAP length = 1 (empty PDU) | connection closed | BUG-006 |
| C3 | MBAP length = 0xFFFF, no body | **no reply, task parked** | BUG-003 |
| D1 | FC3 start=65535 count=1 | 11 bytes of zeros | BUG-005 |
| D2 | FC3 start=0 count=65535 | connection closed | BUG-004 |
| D3 | FC16 count=2, byte count=1, 2 bytes | **partial write, closed** | BUG-001 |
| D4 | FC16 count=2, byte count=4, 2 bytes | **partial write, closed** | BUG-001 |

State before: `[5000, 6000, 75, 1]`. After the hostile frames: `[1, 6000, 88, 1]` — register 1
(grid voltage) was overwritten by the truncated FC16 in D3, with no exception response.

This is the single most important measurement in the audit: it is a **state corruption** in
the only protocol the ecosystem can speak, produced by one malformed packet, silently.

---

## 4. Static checks performed

| Check | Method | Result |
|---|---|---|
| HUD duplication | `diff -q desktop/hud/cortex.js upstream/hud/cortex.js` (+ 2 files) | identical (no output) |
| macOS runtime bundling | read workflow conditions + `desktop/runtime/` contents | **no interpreter bundled** (BUG-007) |
| Crypto in the product path | `grep -rn 'pqcrypto\|ml_kem\|AESGCM'` across the repo | only `requirements.txt`, CI import check, and `pqc_transport.py`; **no call site in the server** |
| Electron hardening | read `windows.js` webPreferences | `contextIsolation:true`, `sandbox:true`, `nodeIntegration:false` |
| Blueprint integrity | `git hash-object` vs remote blob | matched in the earlier session (site component) |

---

## 5. Not tested — and why

| Area | Status |
|---|---|
| Real Electron window launch | **Not possible here**: no window server, no GL libraries, no root to install them. The `--smoke-test` path exists and should run on a real desktop. |
| Modbus against a real PLC or simulator suite | **Not authorised and not available.** All results come from protocol-level frames only. |
| Installer execution on Windows/macOS | Requires the owner's machines. |
| PQC transport correctness | No test vectors exist in the repository; none were added (code unchanged). See `SECURITY_AUDIT.md` SEC-03 for what a KAT suite must cover. |
| Fuzzing | Not run. `proof/modbus-probe.py` is a hand-written subset; a `cargo-fuzz` target is Stage 1 work. |
| Performance | No benchmark exists, therefore **no performance claim is made anywhere**. |
| HawkWire site render | Not rendered (no browser). Typecheck was run in the earlier session; visual state unverified. |

No test was skipped or weakened to make a build pass. Where a check could not run, it is
listed above rather than reported as green.
