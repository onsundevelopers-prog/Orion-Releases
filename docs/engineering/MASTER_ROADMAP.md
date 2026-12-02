# Master roadmap

The mission index. Status is stated as of the last update; every claim of completion links
to evidence.

**Current stage: Stage 0 (truth and hygiene) — not started, blocked on an owner action.**

| Document | Purpose |
|---|---|
| `SYSTEM_ARCHITECTURE.md` | As-built and target architecture, data flow, trust boundaries |
| `REPOSITORY_AUDIT.md` | What exists, what works, what is broken, dependencies, CI |
| `SECURITY_AUDIT.md` | 11 findings with severity, evidence, remediation |
| `TECHNICAL_DEBT.md` | 37 debt items with impact, effort, paydown order |
| `IMPLEMENTATION_ROADMAP.md` | Stages 0–6 with exit criteria |
| `PROGRESS.md` | What was done, when, with evidence |
| `TASK_TRACKER.md` | Every task: status, next action, owner |
| `BUG_TRACKER.md` | Reproducible defects with severity and repro steps |
| `ARCHITECTURE_DECISIONS.md` | ADR-001…ADR-008 |
| `TEST_RESULTS.md` | Commands run and what they returned |
| `RELEASE_CHECKLIST.md` | Gate that must be green before a build is called ready |
| `KNOWN_LIMITATIONS.md` | Honest limits, including what this environment cannot verify |

---

## The finding that shapes everything

The mission describes three products: an inline OT proxy, a post-quantum core, and an
operator application. What exists is **one good desktop shell talking to a simulation demo,
next to a landing page about a product nobody has started**.

- **HawkWire** has no parser, no policy engine, no capture, no enforcement. Its own README
  says so. This is not a gap to close in passing; it is the main body of work.
- **Orion-PQC-Core** is a Modbus *simulator* with an LLM chat front end. Its
  `pqc_transport.py` is a correct-ish use of ML-KEM-768 that the product never calls.
- **Orion** (desktop) is the only part that behaves like shipping software: sandboxed
  renderer, narrow preload, honest failure reporting, 14 passing tests.

So the roadmap builds the product from the ground up, in an order where nothing is trusted
before it is tested, and Stages 5–6 (the parts that already look finished) come last because
their backend is going to be replaced.

---

## Stage status

| Stage | Title | Status | Gate |
|---|---|---|---|
| 0 | Truth and hygiene | **Blocked** — needs the owner to rotate the leaked key (SEC-01) | No secret in git |
| 1 | Modbus correctness + regression suite | Not started | BUG-001…006, 011 tests green; fuzz clean |
| 2 | HawkWire data plane v0 (observe only) | Not started | Replay returns stable decisions; latency measured |
| 3 | Identity + authenticated PQC transport | Not started | MITM fails, replay rejected, KATs pass |
| 4 | Control plane + CLI | Not started | Two-account isolation; every command real |
| 5 | Operator application | Not started | No dead control; install verified on real devices |
| 6 | Release engineering | Not started | Signed, reproducible, rollback demonstrated |

Details and exit criteria: `IMPLEMENTATION_ROADMAP.md`.

---

## Non-negotiables carried forward

1. No LLM in the enforcement path. Ever.
2. No capability claim without a measurement or a test.
3. No inline deployment before shadow-mode replay is clean on real captures.
4. No "production ready" label without `RELEASE_CHECKLIST.md` fully green.
5. Fail-closed is a configured decision, documented per deployment, not a default inherited
   from a demo.

---

## Why these documents live here

This workspace can only write to `Orion-Releases`. The documents describe the whole
ecosystem, so they are versioned here for now and should move to the source repositories
(`Jackal447/Orion-PQC-Core` for Core, a new `hawkwire` product directory or repository for
the data plane) as soon as those repositories accept automated commits. Nothing in this
directory is a release artefact; it is engineering record.
