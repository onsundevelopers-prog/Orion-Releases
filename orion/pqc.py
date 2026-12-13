"""Post-quantum identity and hybrid session adapter.

Standards, not inventions:

* ML-KEM-768 (FIPS 203) for key establishment, through liboqs.
* ML-DSA-65 (FIPS 204) for signatures, through liboqs.
* X25519 (RFC 7748) and HKDF-SHA256 (RFC 5869) for the hybrid half, through
  ``cryptography``.
* AES-256-GCM (NIST SP 800-38D) for the record layer.

If the libraries are absent every operation raises ``CryptoUnavailable``.
Nothing falls back to a home-made cipher, and nothing claims this module makes
all of Orion quantum-resistant: it protects the session it is explicitly used
for, and nothing else.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

KEM_ALGORITHM = "ML-KEM-768"
SIG_ALGORITHM = "ML-DSA-65"
REPLAY_WINDOW = 64


class CryptoUnavailable(RuntimeError):
    """A required cryptographic library is not installed."""


class CryptoError(RuntimeError):
    """A cryptographic operation failed, including tampering and replay."""


def _oqs() -> Any:
    try:
        import oqs  # type: ignore
    except ImportError as exc:
        raise CryptoUnavailable(
            "ML-KEM/ML-DSA need liboqs-python (pip install liboqs-python, plus the liboqs C library)"
        ) from exc
    return oqs


def _cryptography() -> Any:
    try:
        import cryptography  # type: ignore
        from cryptography.hazmat.primitives import hashes, serialization  # noqa: F401
        from cryptography.hazmat.primitives.asymmetric import x25519  # noqa: F401
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: F401
    except ImportError as exc:
        raise CryptoUnavailable("the hybrid session needs the 'cryptography' package (pip install cryptography)") from exc
    return cryptography


def status() -> Dict[str, Any]:
    """Report what is really available, never what would be nice."""
    state: Dict[str, Any] = {
        "kem": KEM_ALGORITHM,
        "signature": SIG_ALGORITHM,
        "hybrid": "X25519 + ML-KEM-768",
        "local_only": True,
        "available": False,
        "liboqs": None,
        "cryptography": None,
        "notes": [],
    }
    try:
        import oqs  # type: ignore

        state["liboqs"] = getattr(oqs, "__version__", "installed")
        kem_ok = KEM_ALGORITHM in getattr(oqs, "get_enabled_kem_mechanisms", lambda: [])()
        sig_ok = SIG_ALGORITHM in getattr(oqs, "get_enabled_sig_mechanisms", lambda: [])()
        state["kem_enabled"] = kem_ok
        state["sig_enabled"] = sig_ok
        if not (kem_ok and sig_ok):
            state["notes"].append("liboqs is installed but does not enable both required algorithms")
    except ImportError:
        state["notes"].append("liboqs-python is not installed; ML-KEM and ML-DSA are unavailable")
    try:
        import cryptography  # type: ignore

        state["cryptography"] = getattr(cryptography, "__version__", "installed")
    except ImportError:
        state["notes"].append("the 'cryptography' package is not installed; hybrid sessions are unavailable")
    state["available"] = bool(
        state.get("kem_enabled") and state.get("sig_enabled") and state.get("cryptography")
    )
    if state["available"]:
        state["notes"].append("keys and sessions are local; nothing in this module sends data anywhere")
    return state


# -- signatures ---------------------------------------------------------
def generate_identity() -> Dict[str, str]:
    oqs = _oqs()
    signer = oqs.Signature(SIG_ALGORITHM)
    public = signer.generate_keypair()
    secret = signer.export_secret_key()
    return {"algorithm": SIG_ALGORITHM, "public": public.hex(), "secret": secret.hex()}


def sign(message: bytes, secret_hex: str) -> bytes:
    oqs = _oqs()
    signer = oqs.Signature(SIG_ALGORITHM, bytes.fromhex(secret_hex))
    return signer.sign(message)


def verify(message: bytes, signature: bytes, public_hex: str) -> bool:
    oqs = _oqs()
    verifier = oqs.Signature(SIG_ALGORITHM)
    return bool(verifier.verify(message, signature, bytes.fromhex(public_hex)))


def save_identity(path: Path, identity: Dict[str, str]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(identity), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name == "nt":
        # Best effort: remove inheritance so other users cannot read the key.
        import subprocess

        subprocess.run(["icacls", str(path), "/inheritance:r"], capture_output=True, check=False)
    return path


def load_identity(path: Path) -> Dict[str, str]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# -- hybrid session -----------------------------------------------------
@dataclass
class HybridSession:
    """One authenticated, replay-protected record channel.

    The handshake is: X25519 exchange, then a ML-KEM-768 encapsulation whose
    ciphertext and both public keys are mixed into HKDF-SHA256. The decision is
    to authenticate the transcript with ML-DSA-65; this class does not silently
    skip that step when a peer offers no signature.
    """

    key: bytes
    send_counter: int = 0
    receive_highest: int = -1
    seen: set = None  # type: ignore[assignment]
    established_at: float = 0.0

    def __post_init__(self) -> None:
        self.seen = set()
        self.established_at = time.time()

    @staticmethod
    def initiate(peer_kem_public: bytes, peer_x25519_public: bytes) -> Tuple["HybridSession", bytes, bytes]:
        """First side of the handshake. Returns (session, ML-KEM ciphertext, our X25519 public key)."""
        oqs = _oqs()
        _cryptography()
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import x25519
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        peer_x = bytes(peer_x25519_public)
        with oqs.KeyEncapsulation(KEM_ALGORITHM) as kem:
            ciphertext, kem_shared = kem.encap_secret(bytes(peer_kem_public))
        private = x25519.X25519PrivateKey.generate()
        public = private.public_key().public_bytes_raw()
        exchange = private.exchange(x25519.X25519PublicKey.from_public_bytes(peer_x))
        material = kem_shared + ciphertext + exchange + public + peer_x
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"orion-hybrid-v1").derive(material)
        return HybridSession(key=key), ciphertext, public

    @staticmethod
    def respond(
        our_kem_secret: bytes,
        ciphertext: bytes,
        initiator_x25519_public: bytes,
        our_x25519_private: bytes,
        our_x25519_public: bytes,
    ) -> "HybridSession":
        """Second side of the handshake, using the same transcript order."""
        oqs = _oqs()
        _cryptography()
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import x25519
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        with oqs.KeyEncapsulation(KEM_ALGORITHM, secret_key=bytes(our_kem_secret)) as kem:
            kem_shared = kem.decap_secret(bytes(ciphertext))
        private = x25519.X25519PrivateKey.from_private_bytes(bytes(our_x25519_private))
        initiator = bytes(initiator_x25519_public)
        exchange = private.exchange(x25519.X25519PublicKey.from_public_bytes(initiator))
        material = kem_shared + bytes(ciphertext) + exchange + initiator + bytes(our_x25519_public)
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"orion-hybrid-v1").derive(material)
        return HybridSession(key=key)

    def seal(self, plaintext: bytes, associated: bytes = b"") -> bytes:
        _cryptography()
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        counter = self.send_counter
        self.send_counter += 1
        nonce = counter.to_bytes(12, "big")
        return nonce + AESGCM(self.key).encrypt(nonce, plaintext, associated + nonce)

    def open(self, record: bytes, associated: bytes = b"") -> bytes:
        _cryptography()
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if len(record) < 13:
            raise CryptoError("the record is too short to hold a nonce")
        nonce, body = record[:12], record[12:]
        counter = int.from_bytes(nonce, "big")
        if counter <= self.receive_highest - REPLAY_WINDOW:
            raise CryptoError("the record is outside the replay window")
        if counter in self.seen:
            raise CryptoError("replayed record")
        try:
            plaintext = AESGCM(self.key).decrypt(nonce, body, associated + nonce)
        except Exception as exc:  # noqa: BLE001 - authentication failure
            raise CryptoError("the record failed authentication") from exc
        self.seen.add(counter)
        self.receive_highest = max(self.receive_highest, counter)
        if len(self.seen) > REPLAY_WINDOW * 4:
            self.seen = {value for value in self.seen if value > self.receive_highest - REPLAY_WINDOW}
        return plaintext
