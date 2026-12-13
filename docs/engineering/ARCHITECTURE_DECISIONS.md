# Architecture decisions

Numbered, dated, reversible unless stated. An ADR is superseded by writing a new one, never
by editing history.

---

## ADR-001 · Enforcement is a pure function, and no model may sit inside it

**Date:** 2026-12-02 · **Status:** accepted · **Irreversible in spirit**

**Context.** The ecosystem currently routes operator intent through an LLM persona and a
keyword matcher, and runs two LLM "defence bots" that write conclusions into a shared
blackboard. That is a reasonable demo of an analyst assistant and an unacceptable basis for
allowing a write to a PLC.

**Decision.** Policy evaluation is a deterministic, side-effect-free function
`decide(request, session, policy) → Decision`. An LLM may draft a policy offline, summarise
an incident, or explain a decision; it can never produce a `Decision` and can never be
consulted in the enforcement path. The desktop app's assistant is a *client* feature and is
architecturally separated from HawkWire.

**Consequences.** Policies must be expressible in a small, reviewable vocabulary. The
"autonomous bots" become an optional analysis feature with no authority, and must be
relabelled. Every decision becomes reproducible from a capture + a policy revision, which is
what makes replay testing possible.

---

## ADR-002 · The simulator is a development dependency, never a product component

**Date:** 2026-12-02 · **Status:** accepted

**Context.** `orion_pqc_server.py` is both the chat/server process and the Modbus device. The
desktop app spawns it as a "local service", so users' first experience of the product is a
simulated nuclear reactor.

**Decision.** The simulation moves to a separate, clearly-labelled test fixture
(`tools/simulator/`) with no import relationship to the data plane. The shipping product
ships no simulated plant. Demos use the simulator explicitly.

**Consequences.** The desktop app needs a real backend or an explicit "demo mode" banner.
Ship-blocking: no user should ever mistake simulated telemetry for plant data. Removes the
possibility of an "integration test" that only exercises the app against itself.

---

## ADR-003 · Modbus/TCP is implemented in Rust behind a C-ABI-free boundary

**Date:** 2026-12-02 · **Status:** proposed (needs toolchain verification)

**Context.** The mission calls for Rust/C++ engineering. The existing parser is 40 lines of
`struct` with six reproducible defects. The data plane needs bounded parsing, zero-copy
where it matters, and a fuzz target.

**Decision.** A standalone `orion-modbus` crate: pure library, no I/O, no globals, no panics
on input, with proptest and `cargo-fuzz` targets. The capture/forward layer depends on it.
Python keeps the control plane and the simulation.

**Rationale.** Memory safety for a parser that faces hostile bytes; deterministic limits;
a fuzz ecosystem that is mature; and a library that can be reused by the simulator so both
sides speak one implementation.

**Risk / open question.** No Rust toolchain is present in this environment
(`cargo`/`rustc` absent). Before Stage 1 starts, verify the toolchain can be installed and
that CI runners have it. If not, the fallback is a C11 library with libFuzzer — **not** more
Python `struct`.

---

## ADR-004 · HawkWire ships in observe-only mode first

**Date:** 2026-12-02 · **Status:** accepted

**Context.** A bump-in-the-wire proxy that mis-parses a protocol passes traffic it believes
it inspected — the worst failure mode in the category. There is no field data, no capture
corpus, and no test lab.

**Decision.** Stage 2 produces decisions and audit records only; no forwarding, no dropping.
Inline enforcement is enabled only after replay against captures from the target environment
produces zero protocol-desync events.

**Consequences.** Honest marketing ("watch first, block later" — already the HawkWire site's
stated position). Operators get value before risk. It also gives us the corpus needed to
prove the parser.

---

## ADR-005 · ML-KEM for confidentiality, ML-DSA for authentication, HKDF between them

**Date:** 2026-12-02 · **Status:** proposed (supersedes the current `pqc_transport.py`)

**Context.** SEC-03: the current transport is an unauthenticated KEM whose raw secret is used
directly as an AES key, with no replay protection.

**Decision.** ML-KEM-768 (FIPS 203) + ML-DSA-87 (FIPS 204) signatures over the KEM public key
and transcript hash; `HKDF-SHA256` to derive separate send/recv keys; 64-bit sequence numbers
bound as AEAD associated data; replay window; periodic rekey. Implementations come from
vetted libraries — `pqcrypto` pinned (`==1.*`, Rust backends) or `cryptography>=48` — never
hand-written primitives.

**Rationale.** The KEM gives confidentiality against a future quantum adversary; the
signature gives authentication, which the current code entirely lacks; the KDF gives a place
to bind the transcript and separate directions.

**Consequences.** Larger handshake payloads and a trust-anchor enrolment step (no TOFU).
Test vectors and an interop test become mandatory before any claim is made.

---

## ADR-006 · One identity and one API for CLI, desktop and HawkWire management

**Date:** 2026-12-02 · **Status:** accepted

**Context.** Today the desktop app is the only client, and it authenticates nothing.

**Decision.** A single control-plane API, authenticated with ADR-005 credentials, is the only
way to read or change configuration. The CLI and the desktop app are both clients with the
same authorisation rules; neither gets an internal shortcut. HawkWire verifies a signed
policy bundle rather than trusting a caller.

**Consequences.** The CLI is not a wrapper around the app; it is a first-class client, which
is what makes organisational deployment scriptable. Also means the desktop app can be closed
without affecting enforcement (see ADR-007).

---

## ADR-007 · The data plane never blocks on the control plane

**Date:** 2026-12-02 · **Status:** accepted

**Context.** Industrial availability outranks management convenience. A proxy that stops
forwarding because a UI is closed is an outage.

**Decision.** HawkWire enforces the last verified policy bundle, stamped with its revision.
If no valid bundle exists, the configured fail-mode applies (`fail-closed` for enforcement
deployments, `fail-open` only for observe mode) and the condition is recorded and alerted.

**Consequences.** Policy freshness is a monitored property, not an assumption. Every decision
carries the revision that produced it, so an audit can be replayed exactly.

---

## ADR-008 · Renderers stay sandboxed; the legacy shell is deleted

**Date:** 2026-12-02 · **Status:** accepted

**Context.** `desktop/main/windows.js` is correctly hardened
(`contextIsolation:true`, `sandbox:true`, `nodeIntegration:false`, narrow preload).
`upstream/main.js` is not (`nodeIntegration:true`, `contextIsolation:false`).

**Decision.** All renderers are sandboxed with a minimal `contextBridge` surface. No
`nodeIntegration` anywhere. The legacy shell is deleted, and any future privileged operation
is an explicit IPC handler in the main process, validated there.

**Consequences.** Slightly more IPC boilerplate; a materially smaller attack surface if a
renderer ever renders untrusted content (the chat already does).
