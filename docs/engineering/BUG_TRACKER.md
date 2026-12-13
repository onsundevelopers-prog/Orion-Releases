# Bug tracker

Every entry was **reproduced** in this workspace. "Measured" means the output is quoted in
`TEST_RESULTS.md`. Severity: **P1** = wrong or unsafe behaviour in the product path;
**P2** = incorrect behaviour reachable by a user or peer; **P3** = cosmetic/metadata.

Repro command for anything in §1: `python3 proof/modbus-probe.py` (needs `upstream/`).

---

## Open

### BUG-001 · P1 · A malformed FC16 write is partially applied and silently truncated

**Where:** `upstream/orion_pqc_server.py`, `handle_modbus_client`, FC 16 branch.

```python
start, count, _ = struct.unpack(">HHB", pdu[1:6])
for i in range(count):
    v = struct.unpack(">H", pdu[6 + i * 2 : 8 + i * 2])[0]
    if 0 < idx + i < len(REGISTERS):
        REGISTERS[idx + i] = v
```

The byte-count field is ignored, the frame is not validated before mutation, and each
register is written as it is parsed. A frame that declares two registers but carries one
writes the first, then raises `struct.error` on the short slice — swallowed by
`except Exception: pass`.

**Measured:** frame `FC16 start=1 count=2 byte_count=1 data=0x0001` →
`NO REPLY - server closed the connection`, and **register 1 changed 5000 → 1** (grid
voltage 500 kV became 0.1 kV). A second probe with a 4-byte count and 2 bytes of data
behaved identically.

**Why it matters:** in a control system a partially applied multi-register write is worse
than a rejected one. The client gets no exception PDU, so it believes the write failed while
half of it is live.

**Fix:** parse and validate the entire PDU (byte count == 2 × quantity, quantity ≤ 123,
range in bounds), then apply atomically. Return exception 0x03 (illegal data value) on
mismatch. Covered by Stage 1 tests.

---

### BUG-002 · P1 · Unimplemented function codes get no reply at all

**Where:** same handler; only FC 3, 6 and 16 have branches.

**Measured:** FC 0x05, FC 0x0F and FC 0x2B each → `NO REPLY - client would hang until its
own timeout`.

**Why it matters:** the Modbus spec requires exception 0x01 (illegal function). A real
master blocks on the socket until its own timeout, then treats the device as failed. Every
unsupported request becomes a connection stall — the easiest possible denial of service
against a supervisory system.

**Fix:** a dispatch table with an explicit default that returns exception 0x01.

---

### BUG-003 · P1 · An oversized MBAP length field parks the handler forever

**Where:** `mbap = await reader.readexactly(7)` then `pdu = await reader.readexactly(length - 1)`.

**Measured:** `length = 0xFFFF` with no body → `NO REPLY - client would hang`. The task stays
parked in `readexactly` waiting for 65,534 bytes that never arrive. There is no socket
timeout and no frame-size cap.

**Why it matters:** one client can create unlimited permanently-parked tasks, each holding a
buffer, with a 9-byte packet. Memory and task-table exhaustion, no authentication required.

**Fix:** reject `length` outside `2..=254`, apply an idle/read timeout, cap concurrent
connections.

---

### BUG-004 · P1 · A large read quantity closes the connection instead of answering

**Where:** `res_pdu = struct.pack(">BB", 3, count * 2) + …`.

**Measured:** `FC3 start=0 count=65535` → `NO REPLY - server closed the connection`.
`count * 2 = 131070` does not fit the one-byte field, so `struct.pack` raises and the bare
`except` closes the socket.

**Why it matters:** a legal-looking (if out-of-spec) read produces a dropped connection with
no diagnostic. It also proves the missing quantity limit: the spec maximum is 125 registers.

**Fix:** quantity validation with exception 0x03; never `struct.pack` an unvalidated value.

---

### BUG-005 · P2 · Reads outside the register map return fabricated zeros

**Where:** `idx = start if start >= 1 else start + 1`, then
`regs = REGISTERS[idx : idx + count]`, padded with zeros to `count`.

**Measured:** `FC3 start=65535 count=1` → `11 bytes` (a normal reply containing 0).

**Why it matters:** the server invents data for addresses that do not exist. A control
system acting on a fabricated zero is the classic "silent wrong answer". The spec requires
exception 0x02 (illegal data address).

**Fix:** validate the whole requested range against the point map; exception 0x02 otherwise.

---

### BUG-006 · P2 · Degenerate MBAP lengths close the connection silently

**Measured:** `length = 0` → closed; `length = 1` (empty PDU) → closed. `readexactly(-1)`
raises, and `pdu[0]` on an empty PDU raises `IndexError`; both swallowed.

**Fix:** length validation before any read (see BUG-003).

---

### BUG-007 · P1 · Fixed · The macOS build ships no Python runtime, so its services cannot start

**Where:** `.github/workflows/desktop-app.yml` — "Bundle the Python runtime" was
`if: runner.os == 'Windows'`. `package.json` — `predist:mac` was `npm run sync:hud` only;
`ensure-runtime.mjs` ran for `prepack:dir` and `predist:win`.

**Effect:** the `.dmg` contained `resources/runtime/NO-INTERPRETER.txt` and nothing else.
`backend.js` probes `resources/runtime/{pythonw.exe,python.exe,bin/python3}`, found none,
fell back to `python3` on `PATH`. On a stock Mac there is no `python3` without the Xcode
command-line tools, so first launch reported "No Python interpreter was found" and the chat
never connected.

**Verified by:** reading the workflow condition, the npm scripts and `desktop/runtime/`
(contained only the marker file).

**Why it matters:** we published macOS downloads that cannot perform their primary function
on a clean machine.

**Fixed:** python.org publishes no embeddable macOS build, so the Windows approach could not
carry over. `desktop/scripts/fetch-runtime.mjs` downloads a pinned, relocatable CPython
(python-build-standalone `20261201`, CPython 3.11.18 — the same minor as the Windows
interpreter) for a named platform and architecture, extracts it to `desktop/runtime`, where
`backend.js` already probes `bin/python3`, installs the service dependencies from
`requirements.txt` when present and the core set otherwise, and then proves the bundle can
import what the services actually use. `dist:mac` fetches the host architecture's runtime;
`dist:mac:arm64` and `dist:mac:x64` each fetch their own. CI builds the two disk images
separately, because electron-builder copies `runtime/` verbatim and one shared interpreter
would leave the other slice with the wrong CPU architecture.

**Verified:** download, extraction, dependency install and the import checks were exercised
end to end on Linux, which uses the same archive layout and the same code path
(`pqcrypto.kem.ml_kem_768`, `pqcrypto.sign.ml_dsa_87`, `websockets.asyncio.server`,
`AESGCM` all import from the bundled interpreter). Idempotent re-runs, the arch-change path
and the unsupported-platform guard were checked. The macOS bundle itself has not been built
or launched — there is no Apple host here — so the `.dmg` half is reasoned and
exercised, not observed. BUG-012 still keeps the installed app from starting its services.

---

### BUG-008 · P2 · The HUD is committed twice and can drift

`desktop/hud/*` and `desktop/orion_hud.html` are copies of the private repository's root
`hud/*` and `orion_hud.html`, produced by `scripts/sync-hud.mjs` at build time — but the
copies are also committed. **Measured:** `diff -q` reports no difference today (1,479 lines
identical). The risk is structural: two sources of truth, silently diverging the first time
someone edits one.

**Fix:** generate into gitignored output; keep the root copy as the only source.

---

### BUG-009 · P3 · Version metadata contradicts the release tag

`desktop/package.json` says `1.0.5`; the tag is `v1.0.6`; the versioned macOS assets are
therefore named `Orion-1.0.5-*.dmg` inside a `v1.0.6` release. The permanent-name assets are
unaffected, so downloads work, but support and provenance are muddled.

**Fix:** derive the version from the tag in CI (or fail the build when they disagree).

---

### BUG-011 · P2 · Modbus connections have no idle timeout

`handle_modbus_client` loops on `readexactly` with no timeout. An idle client holds a task
and a socket indefinitely. Combined with BUG-003 this is a trivial resource-exhaustion path.
Windows in particular has a low default half-open limit.

**Fix:** `asyncio.wait_for(..., timeout=idle)` and a connection cap.

---

### BUG-012 · P1 · The packaged application ships neither the service scripts nor the HUD

**Where:** `desktop/package.json` `extraResources` copies `*.py`, `requirements.txt`,
`orion_hud.html` and `hud/**` from the repository root. None of them exist in this
repository: `git ls-files '*.py'` returns only `desktop/build/generate-icons.py` and
`proof/modbus-probe.py`, and the root holds no `hud/` or `orion_hud.html`.
`scripts/sync-hud.mjs` states the assumption itself — the HUD "stays owned by the repository
root (hud/ and orion_hud.html)".

**Effect:** `resources/app` in the shipped installer contains no `substation_plc.py`,
`orion_pqc_server.py` or `alfred_voice.py`, so `backend.js` reports `no-scripts`: "The Orion
service scripts were not found in ...". This happens on Windows and macOS alike. BUG-007's
interpreter is necessary but not sufficient — until this is fixed the app has a Python to
run and nothing to run with it.

**Verified by:** `git ls-files` over the whole repository, `ls -A` at the root, and the
`extraResources` filters in `package.json`.

**Why it matters:** this is why the installed application's primary function has never
worked on either platform. It predates BUG-007 and is not caused by it.

**Fix (owner decision, not code):** the services live in the private
`Jackal447/Orion-PQC-Core`. Either the three service modules plus `hud/` and
`orion_hud.html` move into this repository — recommended: they are the product, and the app
cannot ship without them — or CI checks the private repository out with a read token and
stages the files before `electron-builder` runs. Do not paper over it with stub scripts: a
stub makes the build succeed and the product silently non-functional.

---

## Closed

None of the Modbus protocol defects have been fixed yet; Stage 1 closes BUG-001…006 and 011
together by replacing the handler.

- **BUG-007** — macOS builds now carry their own interpreter (see above). The installed app
  still cannot start its services because of BUG-012, which is a packaging-source decision
  only the owner can make.

---

## Notes on what is *not* a bug

- The simulated reactor and grid physics (`random.uniform`, fake SCRAM interlocks) are
  labelled simulations and are not claimed to model a real plant. They are a product-framing
  problem, not a defect.
- `random.randint` transaction IDs are not a cryptographic weakness; they are logged here
  only because they prevent duplicate-reply detection.
