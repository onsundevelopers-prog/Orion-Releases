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

### BUG-007 · P1 · The macOS build ships no Python runtime, so its services cannot start

**Where:** `.github/workflows/desktop-app.yml` — "Bundle the Python runtime" is
`if: runner.os == 'Windows'`. `package.json` — `predist:mac` is `npm run sync:hud` only;
`ensure-runtime.mjs` runs for `prepack:dir` and `predist:win`.

**Effect:** the `.dmg` contains `resources/runtime/NO-INTERPRETER.txt` and nothing else.
`backend.js` probes `resources/runtime/{pythonw.exe,python.exe,bin/python3}`, finds none,
falls back to `python3` on `PATH`. On a stock Mac there is no `python3` without the Xcode
command-line tools, so first launch reports "No Python interpreter was found" and the chat
never connects.

**Verified by:** reading the workflow condition, the npm scripts and `desktop/runtime/`
(contains only the marker file).

**Why it matters:** we published macOS downloads that cannot perform their primary function
on a clean machine.

**Fix:** a macOS runtime step (python-build-standalone, arm64 + x64), `ensure-runtime` in
`predist:mac`, and a CI assertion that the packaged app finds its interpreter.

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

## Closed

None. Nothing has been fixed yet; Stage 1 closes BUG-001…006 and 011 together by replacing
the handler.

---

## Notes on what is *not* a bug

- The simulated reactor and grid physics (`random.uniform`, fake SCRAM interlocks) are
  labelled simulations and are not claimed to model a real plant. They are a product-framing
  problem, not a defect.
- `random.randint` transaction IDs are not a cryptographic weakness; they are logged here
  only because they prevent duplicate-reply detection.
