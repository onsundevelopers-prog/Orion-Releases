# Release checklist

A build is **not** production-ready because it compiles or because CI is green. It is ready
when every line below is ticked with evidence. Current status reflects v1.0.6.

Legend: ✅ done · ⚠️ partial · ❌ missing · n/a not applicable yet

---

## 1. Code health

| Item | Status | Evidence / gap |
|---|---|---|
| All tests pass | ✅ | 14/14, `TEST_RESULTS.md` §1 |
| Tests run on every change, not only tags | ❌ | CI triggers on `v*` and manual only (TD-21) |
| Security-critical code has tests | ❌ | No Python tests; Modbus and PQC untested (TD-23) |
| No known P1 defects open | ❌ | BUG-001…004, 007 open |
| Fuzz targets clean | ❌ | None exist |
| Lint and format clean | ❌ | No linter configured |
| No unused dependencies | ❌ | `pymodbus`, `numpy` unjustified (TD-32) |
| No dead code in the tree | ❌ | `fold/`, `upstream/main.js`, duplicated HUD (TD-29…31) |
| No secrets tracked | ❌ | `.env/Grok/Grok` (SEC-01) |
| No runtime data tracked | ❌ | DB, logs, screen capture (SEC-09) |

## 2. Security

| Item | Status | Evidence / gap |
|---|---|---|
| Local control channel authenticated | ❌ | SEC-02 |
| Origin checked / browser path closed | ❌ | SEC-02 |
| Transport authenticated (not just encrypted) | ❌ | SEC-03 |
| Replay protection | ❌ | SEC-03 |
| Audit log, tamper-evident | ❌ | SEC-07 |
| Cloud egress is opt-in and disclosed | ❌ | SEC-06 |
| Scan targets allowlisted | ❌ | SEC-05 |
| Dependency vulnerability scan in CI | ❌ | TD-43 |
| Threat model documented | ⚠️ | `SECURITY_AUDIT.md` is a start; no per-deployment model |

## 3. Packaging and distribution

| Item | Status | Evidence / gap |
|---|---|---|
| Windows installer installs cleanly | ⚠️ | Shipped; **not verified by us on a real machine** |
| macOS installer runs its services | ❌ | No bundled interpreter (BUG-007) |
| Code signed | ❌ | `CSC_IDENTITY_AUTO_DISCOVERY: "false"` (SEC-08) |
| Notarised | ❌ | Not configured |
| Update mechanism with signature + rollback | ❌ | None exists |
| Checksums published with assets | ❌ | None |
| Version matches the tag | ❌ | 1.0.5 vs v1.0.6 (BUG-009) |
| Permanent download names resolve | ✅ | 200 × 3, `TEST_RESULTS.md` §2 |

## 4. Capability honesty

| Item | Status | Evidence |
|---|---|---|
| Public copy matches implemented features | ✅ | This repository's README is accurate |
| HawkWire site describes no unbuilt capability | ✅ | Its README and ENGINEERING.md are explicit |
| `Orion-PQC-Core` README separates exists / proposed / simulation | ❌ | TD-35 |
| No compliance, certification or latency claim without evidence | ✅ | None made; must stay that way |
| Simulated telemetry is labelled everywhere it appears | ⚠️ | Labelled in READMEs, not in the app UI |

## 5. Operational readiness

| Item | Status | Evidence / gap |
|---|---|---|
| Deployment assumptions documented | ❌ | Stage 2 output |
| Fail-open / fail-closed documented per deployment | ❌ | ADR-007 decision made; no implementation |
| Rollback procedure | ❌ | None |
| Incident runbook | ❌ | None |
| Resource limits (connections, memory, disk) | ❌ | BUG-003, BUG-011 |
| Graceful shutdown verified | ⚠️ | `before-quit` stops children; not tested against a hung child |
| Monitoring / health endpoint | ❌ | None |

---

## Gate for the next release (v1.0.7)

Minimum to ship an honest patch release of the desktop app:

1. BUG-007 fixed (macOS runtime) **or** the macOS assets withdrawn from the site until they work.
2. BUG-009 fixed (version from tag).
3. CI runs tests on push.
4. SEC-01 key rotated and the file purged.
5. `README` notes state that the app's local services are a simulation.

Gate for any release that calls itself a security product: every ❌ in §2 and §5.

## Gate for inline deployment

Not satisfiable by a checklist alone. Requires: Stage 1 complete, Stage 2 replay clean on
captures from the target environment, a rollback tested in that environment, and written
authorisation from the asset owner. None of that exists today, and no document in this
repository should be read as implying otherwise.
