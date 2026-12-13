# Task tracker

Status: **todo** · **doing** · **blocked** · **done**. Every `done` task has evidence in
`TEST_RESULTS.md` or `PROGRESS.md`. Every `blocked` task names its blocker.

| ID | Task | Stage | Status | Next action / blocker |
|---|---|---|---|---|
| T-001 | Audit all three repositories and write Phase One documents | 0 | **done** | — (13 documents in this directory) |
| T-002 | Run the desktop suite | 0 | **done** | 14/14 pass |
| T-003 | Probe the Modbus handler with hostile frames | 0 | **done** | 6 defects found, `BUG_TRACKER.md` |
| T-004 | Rotate the OpenRouter key | 0 | **blocked** | **Owner action.** Revoke in the OpenRouter dashboard, issue a new key |
| T-005 | `git rm --cached .env/Grok/Grok`, ignore it, purge from history | 0 | **blocked** | Needs T-004 first; history rewrite is irreversible and needs owner approval |
| T-006 | Remove committed runtime artefacts (`orion_memory.db`, `screen_recon.jpg`, logs) | 0 | todo | Owner approval (history purge) |
| T-007 | Delete `fold/jarvis-desktop/` | 0 | todo | Confirm nothing references it (none found) |
| T-008 | Delete `upstream/main.js` and the duplicated `desktop/hud/` copy | 0 | todo | Gitignore the generated HUD output; keep root as source |
| T-009 | Correct `Orion-PQC-Core/README.md` to separate exists/proposed/simulation | 0 | todo | Needs write access to that repo from a session that can push |
| T-010 | Add PR/push CI trigger and switch to `npm ci` | 0 | todo | Edit `.github/workflows/desktop-app.yml` |
| T-011 | Verify Rust toolchain availability (local + CI) | 1 | todo | `rustup` install; if unavailable, ADR-003 fallback to C11 |
| T-012 | Create `orion-modbus` crate: MBAP parse, dispatch table, exception responses | 1 | todo | Depends T-011 |
| T-013 | Atomic multi-register writes with full-frame validation | 1 | todo | Closes BUG-001 |
| T-014 | Quantity/address validation and limits | 1 | todo | Closes BUG-004, BUG-005 |
| T-015 | Idle timeout, frame-size cap, connection cap | 1 | todo | Closes BUG-003, BUG-006, BUG-011 |
| T-016 | Portable the probe into a regression suite asserting exception PDUs | 1 | todo | Closes BUG-002; source: `proof/modbus-probe.py` |
| T-017 | proptest + `cargo-fuzz` target on the PDU decoder, run in CI | 1 | todo | Depends T-012 |
| T-018 | Bundle a Python runtime for macOS (arm64 + x64) | 1 | todo | Closes BUG-007; python-build-standalone |
| T-019 | Derive app version from the tag; fail on mismatch | 1 | todo | Closes BUG-009 |
| T-020 | Capture backends: pcap replay first, then AF_PACKET / Npcap | 2 | todo | Replay enables CI without privileges |
| T-021 | TCP stream reassembly + request/response correlation by (tid, unit) | 2 | todo | Needs T-012 |
| T-022 | Point-map model + signed YAML loader | 2 | todo | Needs a schema decision |
| T-023 | Pure `decide()` policy function, allow/deny vocabulary | 2 | todo | ADR-001 |
| T-024 | Hash-chained audit log + failure counters | 2 | todo | SEC-07 |
| T-025 | Measure decode+decide latency; publish as a measurement | 2 | todo | No claim before this exists |
| T-026 | ML-DSA-87 signatures + HKDF combiner in the transport | 3 | todo | ADR-005; supersedes `pqc_transport.py` |
| T-027 | Replay window, sequence numbers in AEAD AAD, rekeying | 3 | todo | SEC-03 |
| T-028 | KATs for ML-KEM-768 / ML-DSA-87 + interop test | 3 | todo | Blocks any PQC claim |
| T-029 | Bind swarm socket to loopback; remove self-encapsulation | 3 | todo | SEC-04 |
| T-030 | Token + origin rejection on the local control socket | 0 | todo | SEC-02; can be done before the control plane exists |
| T-031 | Control-plane service: REST + WSS, roles, audit on every mutation | 4 | todo | Depends T-026 |
| T-032 | Domain model: Device, PointMap, Policy revision, Deployment, Alert | 4 | todo | Depends T-031 |
| T-033 | Signed policy bundles with revision stamps, verified by HawkWire | 4 | todo | ADR-006, ADR-007 |
| T-034 | CLI: login/status/devices/policies/audit/diagnostics/version | 4 | todo | Every command must be real; `--json`, distinct exit codes |
| T-035 | Integration tests for the CLI against a real control plane | 4 | todo | Includes two-account isolation |
| T-036 | Replace chat-first shell with Overview/Devices/Policies/Audit/Alerts | 5 | todo | Depends T-032 |
| T-037 | Design tokens + one dark theme, no decorative effects | 5 | todo | Keep the orb; it works |
| T-038 | Automated "no dead control" check (every `data-action` has a listener) | 5 | todo | Mission requirement |
| T-039 | Verify install/uninstall/update on real Windows and macOS | 5 | **blocked** | Requires the owner's machines |
| T-040 | Code signing (Authenticode) and notarisation (Developer ID) | 6 | **blocked** | Needs certificates the owner must obtain |
| T-041 | Signed update manifests + rollback | 6 | todo | Depends T-040 |
| T-042 | Pinned dependencies with hashes; SBOM; reproducible builds | 6 | todo | TD-26 |
| T-043 | Dependency vulnerability scan in CI | 6 | todo | `npm audit`, `pip-audit`, `cargo-audit` |

---

## Immediate next three

1. **T-004** (owner) — nothing else in Stage 0 can be finished safely while a live key sits
   in the repository.
2. **T-030** — a per-install token and `Origin` rejection is small, self-contained, and
   removes the only cross-origin path into the product.
3. **T-011 → T-012** — confirm the toolchain, then the parser, because every later stage
   depends on a Modbus implementation that can be trusted with hostile bytes.
