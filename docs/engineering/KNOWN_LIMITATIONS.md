# Known limitations

Two kinds of limitation: what the software cannot do, and what this engineering environment
cannot verify. Both matter, because confusing the second for the first is how a project ends
up claiming something it never tested.

---

## 1. What the product cannot do today

### HawkWire

- **There is no HawkWire product.** No capture, no parser, no policy engine, no enforcement,
  no audit. The repository is a static marketing site. Anything that reads as a working
  capability on the site is explicitly labelled an illustration.
- No Modbus shadow mode, no replay tooling, no device model.

### Orion desktop

- Its only data source is a **simulation**: a fake 500 kV substation and a fake reactor with
  `random.uniform` physics. It is not connected to, and must not be connected to, plant
  equipment.
- It talks to a **plaintext, unauthenticated** WebSocket on loopback. "PQC" in the product
  name does not describe its transport.
- On macOS the shipped build **cannot start its services** (BUG-007): no interpreter is
  bundled, and a stock Mac has none on `PATH`.
- No update mechanism. A fix requires a manual reinstall.
- Unsigned and unnotarised: SmartScreen and Gatekeeper warn, and that warning is the correct
  behaviour for an unsigned binary.
- No accounts, roles, or multi-operator support. No audit log.
- The assistant depends on an external local model server (LM Studio on `:1234`). With
  nothing listening, it degrades to a fixed telemetry sentence — which is honest, but it is
  not an answer.

### Orion-PQC-Core

- `pqc_transport.py` provides **confidentiality against a passive observer and nothing
  else**: no peer authentication (MITM is trivial), no replay protection, no key derivation,
  no rekeying (SEC-03). It is not called by the server, so it protects nothing in practice.
- `orion_swarm_pqc.py` encrypts to its own key pair and binds `0.0.0.0:9999`: it is not a
  channel (SEC-04).
- The Modbus server has six reproducible protocol defects, one of which corrupts state
  (BUG-001…006).
- No authentication on any listener. No audit trail. No tests.

### CLI

- Does not exist.

---

## 2. What this environment cannot verify

Stated plainly so no reader mistakes "not tested" for "works".

| Cannot verify | Why | What would verify it |
|---|---|---|
| Electron windows actually render | No window server, no GL libraries, no root to install them; Chromium/Playwright will not launch | `npm run smoke` on a real Windows/macOS desktop |
| The orb's appearance | Same — only the GLSL was parsed and mirrored in JS | Eyes on a real screen |
| Installers install, launch, uninstall | Needs the owner's machines | Manual run of the v1.0.7 candidates |
| Gatekeeper / SmartScreen behaviour | Needs signed binaries and real OSes | After SEC-08 |
| Modbus interop with a real device or a mature simulator | No lab, and no authorisation to touch industrial equipment | A bench with an approved PLC simulator |
| Site changes render correctly | No browser | Owner opens the Vercel preview / merged page |
| Performance of anything | No benchmarks exist | Stage 2 measurement harness |
| Fuzzing results | No fuzz target exists yet | Stage 1 |

**Not authorised, and will not be attempted:** testing against live industrial systems,
generating or replacing production keys, deploying to production, or making irreversible
infrastructure changes.

---

## 3. Claims that must not be made yet

Recorded here so they are not accidentally repeated in a README, a release note or a sales
page:

- No latency figure. None has been measured.
- No compliance claim (NERC CIP, IEC 62443, NRC 10 CFR 73.54, FIPS). None has been assessed.
- No "post-quantum secure transport" in the product path. It is a module with no call site.
- No "certified", "audited", "independently verified". Nothing has been.
- No customer, deployment or pilot. There are none.
- No production readiness. `RELEASE_CHECKLIST.md` is mostly ❌.

---

## 4. Assumptions that could change the plan

- **Rust toolchain availability** (ADR-003). If it cannot be installed here or in CI, the
  parser falls back to C11 with libFuzzer. Both are acceptable; Python `struct` is not.
- **Windows-first distribution.** The Python bundling, the Inno Setup path and most of the
  testing assume Windows. macOS is currently second-class and broken (BUG-007); Linux is
  unsupported despite build scripts existing.
- **Single-operator, single-machine use.** Everything assumes one person on one workstation.
  Multi-operator and central management are Stage 4 work, not a configuration change.
- **The private repositories are the source of truth.** This workspace holds installers and
  a partial snapshot; changes made here must be mirrored, or they will be overwritten by the
  next build.
