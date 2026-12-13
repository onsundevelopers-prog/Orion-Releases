# System architecture — as built, and as it must become

Status: **Phase One, 2026-12-02.** Everything in "as built" was read from the code, or
observed by running it (`docs/engineering/TEST_RESULTS.md`). Everything in "target" is a
proposal with a rationale, not a description of anything that exists.

---

## 1. What actually exists

Three repositories, three very different maturity levels.

| Artefact | Repository | What it is | Runtime |
|---|---|---|---|
| **Orion** (desktop) | `Orion-Releases` → `desktop/` (source: `Jackal447/Orion-PQC-Core`) | Electron shell: transparent floating orb, chat, three-pane app | Electron 33 + Node |
| **Orion-PQC-Core** | `Jackal447/Orion-PQC-Core` (private) | Python: Modbus *simulator*, WebSocket C2 hub, LLM personas, "blackboard", PQC transport module | CPython 3.11 (bundled on Windows only) |
| **HawkWire** | `onsundevelopers-prog/hawkwire` (private) | Static Vite/React marketing site | Vite 6, no server |

There is **no HawkWire product**. Its README says so in its second paragraph:

> This repository contains a website and nothing else. There is no protocol parser, no
> policy engine, no backend, no agent and no enforcement path in this codebase.

There is no `Rust` or `C++` component anywhere in the ecosystem, and no code that sits
inline in a network path. The mission's premise — an inline Modbus bump-in-the-wire proxy
— describes software that has not been started.

---

## 2. As-built runtime topology

```
                    ┌──────────────────────── Electron (desktop/) ───────────────────────┐
                    │ main/index.js   windows.js   settings.js                            │
                    │   ├── orb window 112×112 transparent, always-on-top                │
                    │   ├── app window 1180×780, three panes (console / HUD / settings)   │
                    │   ├── tray, global shortcut ⌘⇧O, single-instance lock               │
                    │   ├── link.js  ── one WebSocket, 250-message transcript on disk     │
                    │   └── backend.js ── spawns Python services, owns their PIDs          │
                    └───────────────┬──────────────────────────────┬────────────────────┘
                                    │ ws://127.0.0.1:8765          │ child_process.spawn
                                    │ (JSON, no auth, no TLS)      │ (python -u *.py)
                                    ▼                              ▼
                    ┌───────────────────── orion_pqc_server.py (1110 lines) ──────────────┐
                    │ WebSocket C2 hub  :8765   ◄── commands, telemetry, TTS, persona      │
                    │ Modbus/TCP server :5020   ◄── hand-rolled MBAP, FC 3 / 6 / 16 only   │
                    │ physics loop 1 Hz        ── random.uniform() "grid" + "reactor"      │
                    │ CairnBlackboard          ── facts / intents / hints, in memory       │
                    │ 2 × GrokWorkerBot        ── LLM loop over the blackboard             │
                    │ nmap subprocess          ── recon from chat text                     │
                    └──────┬───────────────────────────┬──────────────────────┬────────────┘
                           │ urllib (no TLS verify      │ urllib             │ subprocess
                           │  concern — https)          │                    │
                           ▼                            ▼                    ▼
                    OpenRouter (cloud LLM)      LM Studio :1234        nmap binary
                                                (local LLM)
```

Not shown, because nothing calls it: `pqc_transport.py` (ML-KEM-768 + AES-GCM) and
`orion_swarm_pqc.py` (UDP datagrams). **The desktop app's only channel — the WebSocket —
is plaintext and unauthenticated.** The PQC module is dead code with respect to the
product's actual data path.

### Trust boundaries as implemented

| Boundary | Current control | Assessment |
|---|---|---|
| Electron renderer → main | `contextIsolation: true`, `sandbox: true`, `nodeIntegration: false`, narrow `contextBridge` | **Correct.** This is the one thing already built the right way. |
| Any local process → C2 `:8765` | none | No token, no origin check. See SEC-02. |
| Any web page → C2 `:8765` | none | Browsers may open `ws://127.0.0.1:8765` cross-origin. |
| C2 → cloud LLM | HTTPS, key from `.env` | Telemetry leaves the machine; undocumented in UI. |
| Installer → user | none | Unsigned, unnotarised, no update channel. |

---

## 3. Data flow: one command, end to end

1. Operator types `restore grid` in the orb or console.
2. `renderer/app.js` → `window.orion.sendCommand()` → IPC `orion:command`.
3. `main/index.js` → `link.sendCommand()` → `{type:"command"}` over the socket.
4. `handle_ws_client` lowercases the text and matches **keyword substrings**:
   `"restore"` → `send_loopback_modbus_fc06(4, 1)` + `(14, 1)`.
5. That function opens a TCP connection to `127.0.0.1:5020` and writes a Modbus frame.
6. `handle_modbus_client` mutates a module-global `REGISTERS` list.
7. The 1 Hz physics loop reads `REGISTERS` and broadcasts `modbus_telemetry` to all HUD
   clients.
8. Any other client on `:8765` sees the same telemetry; the desktop updates the HUD.

Two things follow from this trace. **Control is string matching, not a command model** —
there is no parser, no argument validation, no notion of an operator identity, and no way
to tell an authorised command from a mistyped one. And **the "PLC" and the "orion server"
are the same process**, so the Modbus server is not simulating an external device: it is
the app's own state, reachable by anything on loopback.

---

## 4. Target architecture

The mission asks for four separable things. Keeping them separable is the single most
important architectural decision available, because today they are one Python file.

```
 ┌────────────┐   ┌──────────────┐   ┌───────────────┐   ┌──────────────┐
 │  CAPTURE   │──►│   DECODE     │──►│    POLICY     │──►│  ENFORCE     │
 │ AF_PACKET  │   │ Modbus/TCP   │   │ deterministic │   │ forward /    │
 │ / pcap     │   │ PDU + session│   │ allow-list    │   │ refuse +     │
 │ (Rust)     │   │ correlation  │   │ (pure fn)     │   │ exception    │
 └────────────┘   └──────────────┘   └───────────────┘   └──────┬───────┘
        │                 │                   │                 │
        └─────────────────┴─────────┬─────────┴─────────────────┘
                                    ▼
                          ┌──────────────────┐        ┌─────────────────┐
                          │  AUDIT (append-  │───────►│ CONTROL PLANE   │
                          │  only, signed)   │        │ REST + WS, auth │
                          └──────────────────┘        │ (Python/Go)     │
                                                      └────────┬────────┘
                                        ┌──────────────────────┼──────────────┐
                                        ▼                      ▼              ▼
                                   ┌─────────┐          ┌────────────┐  ┌──────────┐
                                   │  ORION  │          │  orion CLI │  │  HUD     │
                                   │ Electron│          │ (same API) │  │ (web)    │
                                   └─────────┘          └────────────┘  └──────────┘
```

Rules that follow, and that later phases must not violate:

1. **Policy evaluation is a pure function.** `decide(packet, session, policy) → Decision`
   with no I/O, no clock, no LLM, no network. This is what makes it testable, replayable
   and auditable. An LLM may *propose* a policy offline; it may never sit in the decision.
2. **The data plane never blocks on the control plane.** If Orion is closed, HawkWire
   keeps enforcing its last signed policy. If the policy is missing or fails to verify,
   the configured fail-mode applies and is recorded.
3. **Every decision is recorded before it is acted on** (or dropped with a counter
   increment if the audit sink is full — see fail-mode).
4. **One identity model.** The CLI, the desktop app and HawkWire's management API
   authenticate with the same PQC-backed credential and the same authorisation rules.
   No component gets a private shortcut.
5. **The desktop app is a client.** It holds no industrial state and makes no enforcement
   decision. Deleting Orion cannot change what HawkWire permits.

### Interfaces to be specified (not yet written)

| Interface | Direction | Contract |
|---|---|---|
| `IF-1` capture → decode | in-proc | byte stream + 5-tuple + timestamps |
| `IF-2` decode → policy | in-proc | `ModbusRequest`, `ModbusResponse`, `SessionState` |
| `IF-3` policy → enforce | in-proc | `Decision{allow, deny, reason, policy_revision}` |
| `IF-4` HawkWire → audit | push | append-only records, hash-chained |
| `IF-5` Orion/CLI → control plane | HTTPS + WSS | versioned REST, mTLS or PQC credential |
| `IF-6` control plane → HawkWire | pull + verify | signed policy bundle, revision-stamped |

---

## 5. Where the current architecture is actively wrong

These are not style opinions; each is a correctness or safety problem.

- **The simulator and the server share one process and one global.** Any test of "the
  proxy" today would be testing the app against itself. A HawkWire data plane must have
  no import path to the simulation code.
- **Enforcement is keyword matching inside a chat handler.** `if any(k in cmd_lower for k
  in ["restore", "close breaker", "reset grid", "heal"])` will fire on the word "heal"
  inside an unrelated sentence. For a control product that is a defect, not a shortcut.
- **`REGISTERS` is 1-based with index 0 unused** and `idx = start if start >= 1 else
  start + 1`, so address 0 and address 1 are the same register. Modbus addresses are
  0-based on the wire. This aliasing is invisible in the demo and wrong in a real map.
- **There is no session or request/response correlation.** Responses echo the transaction
  ID, but nothing tracks outstanding requests, so a duplicate or out-of-order reply cannot
  be detected — which is exactly what a bump-in-the-wire proxy exists to inspect.

---

## 6. Decision records

Architectural choices made in this phase are recorded in
`docs/engineering/ARCHITECTURE_DECISIONS.md` (ADR-001 … ADR-008), including the choice of
language for the data plane and the decision not to put the simulator in the product path.
