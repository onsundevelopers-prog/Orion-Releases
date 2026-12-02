# Implementation roadmap

The order below is chosen so that each stage makes the next one *possible*, and so that no
stage requires trusting something that has not been tested. Stages are gated: a stage is
not complete until its exit criteria are demonstrated, and the evidence goes in
`TEST_RESULTS.md`.

Guiding constraints, from the mission and from the audit:

- Enforcement is deterministic. No model, local or cloud, ever decides whether a write is
  allowed. Models may summarise and propose; a human approves; the policy engine decides.
- Nothing goes inline in a real network until replay and shadow validation are clean.
- A capability that does not exist is never described as if it does (the HawkWire README is
  the model to follow).
- No stage claims production readiness without a measurement to back it.

---

## Stage 0 — Truth and hygiene *(days, mostly deletion)*

**Goal:** make the repositories say what they are, and remove the things that are actively
dangerous.

- Rotate the OpenRouter key; purge `.env/Grok/Grok` from the working tree **and history**
  (SEC-01). Owner action — blocks the rest.
- Remove `orion_memory.db`, `screen_recon.jpg`, logs, `latest_target.json` from tracking
  (SEC-09); add ignore rules.
- Delete `fold/jarvis-desktop/`, `upstream/main.js`, the duplicated `desktop/hud/` copy
  (TD-29/30/31).
- Correct `Orion-PQC-Core/README.md` so it separates "exists" / "proposed"/ "simulation",
  as the HawkWire README does (TD-35). Keep the honest caveat.
- Rename the shipping product surface where it overclaims: "Orion PQC Core" stays the
  repository name, but the desktop app's own copy must not imply authenticated PQC
  transport until SEC-03 is fixed.

**Exit criteria:** no secret in tracked files; no runtime data in tracked files; dead code
gone; both READMEs match reality; `git log --all -- .env` shows the file removed.

---

## Stage 1 — A Modbus/TCP implementation that is correct before it is fast

**Goal:** replace the hand-rolled framing with validated code and a regression suite that
encodes everything the probe found.

Work:

1. `orion-modbus` — a small crate with:
   - strict MBAP parse (protocol id must be 0, length 2..=254, unit id 0..=255)
   - PDU dispatch table for FC 0x01/0x02/0x03/0x04/0x05/0x06/0x0F/0x10, and **exception 01
     for anything else** — never silence
   - validated quantity limits (2000 coils / 125 registers read, 1968/123 write)
   - address arithmetic in 0-based wire space; a separate point map for device 1-based docs
   - **atomic** multi-register writes: parse and validate the whole frame, then apply
   - per-connection idle timeout, max frame size, max concurrent connections
2. Regression suite derived from `proof/modbus-probe.py`: every hostile frame becomes a
   test asserting the *specified* response (an exception PDU), not merely "no crash".
3. Property tests: for random valid frames, encode→decode round-trips; for random bytes,
   the parser never panics and always terminates.
4. Fuzz target (`cargo-fuzz`) on the PDU decoder, run for a fixed budget in CI.

**Exit criteria:** every BUG-001…006 and BUG-011 test passes; fuzz corpus clean for 10
minutes; no `unwrap()` on input-derived data; `cargo test` green on Windows, macOS, Linux.

---

## Stage 2 — HawkWire data plane v0: observe only

**Goal:** see real traffic and produce decisions without touching it.

- Capture backend: Linux `AF_PACKET`, Windows Npcap, plus **pcap replay** (the backend that
  makes CI possible — no privileges, fully deterministic).
- Flow tracking: 5-tuple, TCP reassembly for the Modbus stream, request/response correlation
  by (transaction id, unit id), outstanding-request table with timeouts.
- Point map loaded from a signed YAML file: device, unit id, function codes, address ranges,
  writable/read-only, expected value ranges.
- Policy evaluation as a pure function. v0 policy vocabulary is deliberately tiny:
  `allow` / `deny` on (device, unit, function code, address range) with a default action.
- Decision records emitted to a hash-chained JSONL audit file and to a metrics endpoint.

**Not in this stage:** forwarding, blocking, configuration API, UI.

**Exit criteria:** replaying a captured trace produces a stable decision list; decision count
equals request count (no silent drops); a deliberately malformed frame is recorded as a
protocol error and does not desynchronise the session; latency of the *decode + decide* path
measured and published (target: p99 under 200 µs on the CI runner, stated as a measurement,
not a marketing claim).

---

## Stage 3 — Identity and authenticated transport

**Goal:** make SEC-03 true, because every later stage depends on knowing who is asking.

- ML-KEM-768 for KEM, **ML-DSA-87** for signatures, HKDF-SHA256 combiner, separate
  send/recv keys, 64-bit sequence numbers in AEAD associated data, replay window, rekeying.
- Key lifecycle: generation in the OS keystore, rotation, revocation list, expiry.
- Test vectors: FIPS 203 / FIPS 204 KATs, plus an interop test against a second
  implementation (e.g. `cryptography>=48`).
- Enrolment: an operator-issued, out-of-band trust anchor. No TOFU.

**Exit criteria:** MITM test with a substituted key fails and is logged; replay of a captured
datagram is rejected; KATs pass; a compromised endpoint's old traffic stays unreadable after
rekey (forward secrecy demonstrated).

---

## Stage 4 — Control plane and CLI

**Goal:** the "simple CLI, complex backend" the mission asks for — with real operations only.

- Control plane service: versioned REST + WSS, authenticated with Stage 3 credentials,
  role-based authorisation (viewer / operator / admin), every mutation audited.
- Domain model: `Device`, `PointMap`, `Policy` (revisioned, immutable once published),
  `Deployment`, `AuditEvent`, `Alert`.
- Policy distribution to HawkWire as a signed bundle with a revision stamp; HawkWire records
  the revision on every decision.
- CLI: `orion login | status | devices | policies | audit | diagnostics | version`, plus
  `orion policy apply|diff|rollback`. Every command maps to a real API call, prints
  machine-readable JSON with `--json`, and uses distinct exit codes.

**Exit criteria:** two-account isolation test; expired credential rejected with a clear
message; every CLI command covered by an integration test against a real control plane;
`orion --help` output matches the implemented surface exactly.

---

## Stage 5 — Operator application

**Goal:** Orion becomes the interface to the real control plane, not to a chat socket.

- Replace the chat-first shell with: Overview, Devices, Policies, Audit, Alerts, Diagnostics,
  Settings. Keep the orb as the summonable assistant — it is the product's signature and it
  already works.
- Design system: tokens for type, spacing, radius, colour; one dark theme done properly; no
  decorative gradients, no fake charts.
- Every state: loading, empty, error, offline, permission-denied. Every action: optimistic
  where safe, explicit confirmation for anything that changes a device.
- Keyboard navigation and focus management; window resize down to the declared minimum.

**Exit criteria:** no control in the app without a working handler; automated check that
every `data-action` in the DOM has a listener; the app functions with the control plane
stopped (read-only, clearly labelled); install/uninstall/update verified on real Windows and
macOS machines.

---

## Stage 6 — Release engineering

- Signing: Authenticode; Developer ID + notarisation; signed update manifests; rollback.
- Reproducible builds; pinned dependencies with hashes; SBOM.
- CI gates: tests, fuzz budget, lint, typecheck, dependency audit on every PR.
- Release candidates with a documented test run each; release notes that state limitations.

**Exit criteria:** a clean machine installs, runs, updates and rolls back without a manual
step; the artefact hash matches a rebuild; `RELEASE_CHECKLIST.md` fully ticked.

---

## Sequencing rationale

HawkWire's parser comes before anything that touches the network (Stage 1 → 2) because a
proxy that mis-parses Modbus is worse than no proxy: it will pass traffic it believes it
inspected. Identity comes before the control plane (Stage 3 → 4) because authorisation
without authentication is theatre. The operator app comes last (Stage 5) because building UI
against a socket that will be replaced is the most reliable way to waste a month.
