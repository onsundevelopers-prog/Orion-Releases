# Technical debt register

Debt is recorded only where it costs something measurable: a defect risk, a blocked
capability, or work that must be redone. Items are ordered by paydown priority within
category. Cross-references point at the detailed evidence.

Effort: **S** ≤ half a day, **M** ≤ three days, **L** > three days.

---

## A. Structural debt (blocks the mission)

| ID | Debt | Impact | Effort | Evidence |
|---|---|---|---|---|
| TD-01 | **No HawkWire data plane exists.** No capture, no parser, no policy engine, no enforcement, no audit. | The entire product premise is unbuilt. Everything else is support. | L | `REPOSITORY_AUDIT.md` §3 |
| TD-02 | **One 1,110-line Python module owns the simulator, transport, chat, AI and recon.** | Cannot be tested in isolation; cannot be secured piecemeal; every change risks all of it. | L | `SYSTEM_ARCHITECTURE.md` §2 |
| TD-03 | **No control plane.** The app talks to a chat socket; there is no device model, policy schema, revision, or API. | Orion, the CLI and HawkWire cannot share state or identity. | L | §3 I-3, I-4 |
| TD-04 | **No identity anywhere.** No accounts, tokens, roles, or credential lifecycle. | Blocks authz, audit attribution and multi-operator use. | L | SEC-02 |
| TD-05 | **Control is substring matching** (`if any(k in cmd_lower for k in [...])`). | "heal" inside an unrelated sentence restores a breaker. Unvalidatable, unauditable. | M | §3 |
| TD-06 | **The simulator is the product's only data source, in-process with the server.** | Any "integration test" tests the app against itself. | M | ARCHITECTURE §5 |

## B. Correctness debt (measured bugs)

| ID | Debt | Impact | Effort | Evidence |
|---|---|---|---|---|
| TD-07 | Hand-rolled Modbus/TCP framing with no validation: no length bounds, no function-code dispatch table, no exception responses, no address limits, no request/response correlation. | Six reproducible defects (BUG-001…006, 011), one of which corrupts state. | M | `TEST_RESULTS.md` §3 |
| TD-08 | 1-based `REGISTERS` with `idx = start if start >= 1 else start + 1`. | Address 0 aliases address 1; wire addresses are 0-based. | S | ARCHITECTURE §5 |
| TD-09 | `struct.pack(">BB", 3, count * 2)` overflows for `count > 127`. | Silent connection close on a legal-looking read. | S | BUG-004 |
| TD-10 | Non-atomic FC16: registers are written one at a time as the frame is parsed. | A truncated frame leaves a **partial write** applied. In a control system that is a safety defect. | S | BUG-001 |
| TD-11 | `except Exception: pass` in the protocol handler and the event notifier. | Every failure is invisible; nothing can be diagnosed in the field. | S | SEC-07 |
| TD-12 | No idle timeout on Modbus connections; no cap on concurrent connections or frame size. | Unbounded task/socket growth from one client. | S | BUG-003, BUG-011 |

## C. Security debt

See `SECURITY_AUDIT.md` for the full findings. Paydown order there is authoritative;
summarised here so the register is complete.

| ID | Debt | Effort |
|---|---|---|
| TD-13 | Committed credential in `.env/Grok/Grok` (SEC-01) | S (owner) |
| TD-14 | Unauthenticated, origin-unchecked loopback control socket (SEC-02) | M |
| TD-15 | Unauthenticated KEM, raw secret as key, no replay protection (SEC-03) | M |
| TD-16 | Swarm socket bound to `0.0.0.0`, self-encapsulated (SEC-04) | S |
| TD-17 | No audit log, no failure counters (SEC-07) | M |
| TD-18 | Unsigned, unnotarised, non-updatable installers (SEC-08) | M |
| TD-19 | Cloud LLM egress on by default, undisclosed (SEC-06) | S |
| TD-20 | Committed runtime artefacts: DB, screen capture, logs (SEC-09) | S |

## D. Build, test and release debt

| ID | Debt | Impact | Effort |
|---|---|---|---|
| TD-21 | CI runs only on a `v*` tag or manually. No PR/branch test. | A broken commit reaches a tag before anyone knows. | S |
| TD-22 | `npm install` in CI instead of `npm ci`. | The lockfile can silently drift from what ships. | S |
| TD-23 | No Python test suite at all. | The Modbus and PQC code — the security-critical parts — have zero regression coverage. | M |
| TD-24 | No linter, formatter, or type checker for JS or Python. | Style and type defects reach release. | S |
| TD-25 | `--smoke-test` exists but never runs in CI. | The only whole-app check is manual. | S |
| TD-26 | Python dependencies unpinned, no hashes; `pqcrypto>=0.3.4` resolves to a retired PQClean wrapper or a rewritten 1.x. | Builds are not reproducible; the crypto backend can change underfoot. | S |
| TD-27 | macOS bundles no interpreter while Windows does. | The macOS download cannot start its own services (BUG-007). | M |
| TD-28 | Version numbers drift from tags (`1.0.5` in `package.json` for tag `v1.0.6`). | Asset names contradict the release; support confusion. | S |

## E. Duplication and dead weight

| ID | Debt | Impact | Effort |
|---|---|---|---|
| TD-29 | `desktop/hud/*` committed as a copy of root `hud/*` (1,479 lines, identical today). | Two copies to keep in step; the sync script exists but the copies are still in git. | S |
| TD-30 | `fold/jarvis-desktop/` dead prototype (658 lines). | Reader confusion; implies a stack the project does not use. | S |
| TD-31 | `upstream/main.js` legacy shell with `nodeIntegration: true`. | Dangerous template for future edits (SEC-10). | S |
| TD-32 | Unused declared dependencies (`pymodbus`, `numpy` for `random.uniform`, Windows-only modules in the server path). | Installer size, attack surface, false impression of what the code does. | S |
| TD-33 | Private repo carries 30 MB `voices.json`, duplicated mp3s, `.txt` debris, committed logs. | Clone size, review noise, accidental disclosure. | S |
| TD-34 | HawkWire's `hawkwire-landing.tsx` is 2,922 lines with CSS in template strings; one 508 KB chunk. | Any change is risky; parse time is poor. | M |

## F. Documentation debt

| ID | Debt | Impact | Effort |
|---|---|---|---|
| TD-35 | `Orion-PQC-Core/README.md` describes a "post-quantum communication platform" with features that are not wired up. | Overstates capability to anyone evaluating the project — the opposite of the HawkWire README's honesty. | S |
| TD-36 | No CLI reference, no configuration reference, no deployment guide, no security documentation. | Operators cannot adopt or audit it. | M |
| TD-37 | No architecture documentation before this directory. | Every new contributor re-derives the system. | — done |

---

## Paydown order (next three increments)

1. **TD-13** rotate the key (owner), **TD-20/TD-33** purge artefacts, **TD-31/TD-30/TD-29**
   delete dead and duplicate code. Cheap, immediately reduces risk and confusion.
2. **TD-07…TD-12** replace the Modbus handler with a validated library plus the regression
   suite from `proof/modbus-probe.py`. This is the first real product code.
3. **TD-21…TD-26** make CI gate every change, with Python tests and pinned dependencies, so
   steps 1 and 2 cannot regress.
