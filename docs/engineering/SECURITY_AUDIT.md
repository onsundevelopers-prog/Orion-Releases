# Security audit — Phase One

Scope: `Orion` desktop (`desktop/`), `Orion-PQC-Core` Python services, `pqc_transport.py`,
`orion_swarm_pqc.py`, the release pipeline, and the HawkWire site.

Method: source read in full for the security-relevant modules; the Modbus handler driven
with hostile frames; the PQC transport read line by line against FIPS 203 / NIST KEM
guidance. **No penetration testing was performed against any running industrial system,
and none was authorised.** Findings below are code-level and reproducible locally.

Severity scale: **Critical** = immediate third-party compromise or credential loss;
**High** = a remote or same-machine attacker gains control or confidentiality;
**Medium** = meaningful weakening or missing defence-in-depth; **Low** = hygiene.

---

## Findings

### SEC-01 · Critical · A credential is committed to the repository

`Jackal447/Orion-PQC-Core/.env/Grok/Grok` is a tracked 179-byte blob, and
`orion_pqc_server.py` loads exactly this path:

```python
def _load_local_env():
    env_path = Path(__file__).resolve().with_name(".env")
    if env_path.is_dir():
        env_path = env_path / "Grok" / "Grok"
    ...
            os.environ.setdefault(key, value)
```

A tracked `.env`-shaped file beneath a directory named `Grok` in a project whose only
env-driven secret is `OPENROUTER_API_KEY` must be treated as a leaked API key.

**Remediation (requires the owner — cannot be done here):**
1. Revoke the OpenRouter key and issue a new one.
2. `git rm --cached` the file, add `.env/` to `.gitignore`, and purge it from history
   (`git filter-repo`), because it remains retrievable in past commits.
3. Load secrets from the OS keychain or the user's environment, never from a file inside
   the repository.

The value was deliberately **not** read, printed or copied during this audit.

### SEC-02 · High · The control channel is unauthenticated and reachable by any web page

`orion_pqc_server.py` serves `ws://127.0.0.1:8765` with no token, no session, no peer
check. `handle_ws_client` accepts a connection and immediately trusts every message it
receives, including:

- `{"type":"command","text":"inject fault"}` → writes Modbus registers
- `{"type":"command","text":"scan network"}` → spawns an nmap sweep of `192.168.2.0/24`
- `{"type":"persona","id":...}`, `{"type":"feed",...}` → broadcasts to every other client

Loopback is not an authorisation boundary. Two consequences:

1. **Any process of any user on the machine can drive the interface.**
2. **Any website the user visits can do the same.** WebSockets are not protected by the
   same-origin policy: a page can open `ws://127.0.0.1:8765` and the server performs no
   `Origin` check. A malicious or compromised page could inject faults, trigger LAN scans
   from the user's machine, and read the operator's whole conversation feed.

**Remediation:** require a per-install bearer token generated at first run, pass it in the
first message or a header, reject absent/invalid tokens, and reject `Origin` values that
are not `null`/absent (native clients) — never trust a page origin. Bind the socket to a
Unix domain socket or a named pipe on platforms that support it, which removes the browser
surface entirely.

### SEC-03 · High · The post-quantum transport provides no authentication, no key derivation, no replay protection

`pqc_transport.py`:

```python
self.public_key, self.secret_key = keygen()          # ML-KEM-768
ciphertext, shared_secret = encaps(peer_public_key)  # KEM
self.session_key = shared_secret                     # raw KEM secret
...
aesgcm = AESGCM(self.session_key)                    # used directly as the AES key
nonce = os.urandom(12)
return nonce + aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
```

What is right: ML-KEM-768 (FIPS 203, NIST category 3), a vetted implementation, AES-256-GCM
from `cryptography`, fresh 96-bit random nonce per message, AES-GCM tag checked on decrypt.

What is missing, and why each matters:

| Gap | Consequence |
|---|---|
| No signature or pre-shared trust anchor on `peer_public_key` | **Unauthenticated KEM = MITM.** An attacker substitutes their own ML-KEM public key, decapsulates both directions, and reads everything. ML-KEM does not authenticate peers by itself. |
| Raw KEM secret used directly as the AES-256-GCM key | The KEM produces a uniformly random 32-byte secret, so this is not catastrophic, but NIST guidance is to run the secret (with the ciphertexts and public keys) through a KDF/combiner. Without it, there is no place to bind the transcript. |
| No replay protection | A captured datagram decrypts and is accepted forever. No sequence number, no window, no timestamp, no sender binding. |
| No key confirmation, no rekeying | A session key lives for the object's lifetime. No forward secrecy after compromise. |
| `except Exception` around decryption | Failures become a printed string and an `ENCRYPTED_RAW` record; nothing counts, alerts or closes. |
| `raw_data[:12]` without a length check | A short datagram produces a nonce shorter than 12 bytes; the library raises, the caller swallows it. |

**Remediation:** ML-DSA-87 (FIPS 204) signature over the ML-KEM public key and a transcript
hash; `HKDF-SHA256(salt=transcript_hash, ikm=kem_secret, info="orion/1 session keys")`;
separate `k_send`/`k_recv`; a 64-bit counter inside the AEAD associated data plus a replay
window; rekey every N messages or T minutes; every failure increments a counter and is
logged. Add KATs for ML-KEM-768 and ML-DSA-87 and an interop test with a second
implementation.

### SEC-04 · High · The swarm channel listens on every interface and encrypts only to itself

`orion_swarm_pqc.py`:

```python
self.sock.bind(("0.0.0.0", local_port))       # every interface
...
pub_key = getattr(self.kyber, "public_key", None)
cipher = self.kyber.encapsulate_shared_key(pub_key)   # encapsulate to own key
self.kyber.decapsulate_shared_key(cipher)             # decapsulate with own key
```

The comment says "Self-encapsulate a valid shared secret so encryption works out of the
box." That is the whole problem: the session key is derived from the node's own key pair,
so **no other node can ever decrypt the traffic**, and the payload is protected only from
observers who lack the process's memory. It is not a channel; it is a local symmetric
cipher with extra steps. Meanwhile UDP `:9999` is exposed on all interfaces in a product
that otherwise binds loopback, inviting both scanning and spoofed datagrams.

**Remediation:** bind loopback or a named interface, require a peer public key from a
trusted source, authenticate it (SEC-03), never self-encapsulate, and reject unknown
senders before decryption.

### SEC-05 · Medium · Chat text can launch an nmap scan of arbitrary hosts

`run_nmap_recon(target, mode)` executes:

```python
args = ["nmap", "-Pn", "-sV", "-p", "502,5020,20000,44818", "-oX", "-", target]
```

Argument lists (not a shell string) mean there is **no shell injection**, which is good.
But `target` is taken from a chat message (`re.search` for an IPv4 literal), and "scan
network" hardcodes a `192.168.2.0/24` sweep. There is no allowlist, no confirmation, no
operator identity, and no record of who asked. Scanning hosts the organisation does not
own is a legal and contractual problem before it is a technical one.

**Remediation:** a signed scan-target allowlist; an explicit confirmation step for any
target outside it; every scan recorded with the requesting identity; the feature disabled
by default.

### SEC-06 · Medium · Local telemetry leaves the machine by default, undisclosed

`query_lm_studio` puts grid/reactor telemetry and blackboard contents into the system
prompt, and `_try_openrouter` sends that prompt to `https://openrouter.ai` whenever
`OPENROUTER_API_KEY` is set and mode is `auto`. The UI does not say so, and there is no
opt-in. For an OT product, "your plant readings were sent to a third party" must be a
visible, revocable choice.

**Remediation:** default to local-only; require explicit opt-in per deployment; show the
destination in Settings; redact telemetry from any cloud prompt unless consent is recorded;
log every egress with its prompt hash.

### SEC-07 · Medium · Security-relevant failures are silently discarded; there is no audit trail

`handle_modbus_client` ends with `except Exception: pass` and the blackboard's `_notify`
does the same. A malformed frame, a partial write, a decryption failure and a broadcast
failure are indistinguishable from success. Nothing records that a write happened, who
asked for it, or which policy allowed it. A security product without an audit log cannot
answer the only question an incident responder asks.

**Remediation:** hash-chained append-only audit records (actor, action, target, decision,
policy revision, timestamp); per-category failure counters exported to the HUD; exceptions
logged with context, never `pass`.

### SEC-08 · Medium · Installers are unsigned, unnotarised, and cannot be updated safely

`CSC_IDENTITY_AUTO_DISCOVERY: "false"` in CI, no notarisation step, no `autoUpdater`, no
signed update feed. Users are told to click through SmartScreen and to override Gatekeeper.
That is a working distribution channel for malware wearing the product's name, and there is
no mechanism to ship a security fix to an installed base.

**Remediation:** Authenticode for Windows, Developer ID + notarisation for macOS; signed
update manifests; staged rollout with rollback; publish checksums and a detached signature
alongside every asset.

### SEC-09 · Medium · Committed artefacts that can contain user or system data

`orion_memory.db` (SQLite conversation memory), `screen_recon.jpg` (a screen capture),
`pqc_server.log`, `beacon_error.log`, `latest_target.json`. Any of these may carry host
names, usernames, network layout or conversation content into a repository that is shared
with collaborators.

**Remediation:** purge from the tree and from history; add `*.db`, `*.log`, `*.jpg`,
`latest_target.json` to `.gitignore`; keep runtime data under `%LOCALAPPDATA%` (the
desktop app already does this correctly).

### SEC-10 · Low · A legacy shell with Node integration enabled is still in the tree

`upstream/main.js` creates a `BrowserWindow` with `nodeIntegration: true` and
`contextIsolation: false`, loading `orion_hud.html`. It is not what ships (the Electron app
in `desktop/` is correctly hardened), but it is the kind of file someone copies when adding
"just one feature", and it grants any injected script full Node privileges.

**Remediation:** delete it, and record in `ARCHITECTURE_DECISIONS.md` that renderers run
sandboxed with a narrow preload.

### SEC-11 · Low · Non-cryptographic randomness where values look security-relevant

`random.randint(100, 999)` generates Modbus transaction IDs and `random.uniform` drives the
simulated physics. Neither is a cryptographic use, which is fine, but `random` is the wrong
module in a codebase whose neighbours are cryptographic: it invites the habit. Transaction
IDs should be a monotonic counter, which is also what makes duplicate-reply detection
possible (see BUG-001's root cause).

---

## Cryptographic review summary

`docs/engineering/SYSTEM_ARCHITECTURE.md` calls the PQC module dead code with respect to the
data path, and that is the correct description: **the desktop app authenticates nothing and
encrypts nothing.** The ML-KEM work is a correct use of a correct primitive in a wrapper
that provides confidentiality against a passive observer and nothing else.

**What the implementation protects against:** a passive observer of the UDP datagrams
(SEC-04 caveat: only if the key were shared with a peer, which it is not).

**What it does not protect against:** an active attacker (no authentication), replay (no
sequence), a compromised endpoint (no forward secrecy), a malicious local process (SEC-02),
or a hostile web page (SEC-02).

No claim of FIPS validation, certification or third-party audit is made anywhere in this
document, and none may be made without a lab and a report.

---

## Order of work

1. SEC-01 — rotate and purge the key. **Owner action, blocks everything else.**
2. SEC-02, SEC-07 — token + origin rejection + audit log. These protect the users who exist today.
3. SEC-03, SEC-04 — authenticated PQC transport, or remove it from the tree until it is one.
4. SEC-08, SEC-06, SEC-05 — release signing, egress consent, scan allowlist.
5. SEC-09, SEC-10, SEC-11 — hygiene, in the same commit as the code they touch.
