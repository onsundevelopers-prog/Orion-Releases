import os
import tempfile
import unittest
from pathlib import Path

from orion import pqc
from orion.computer import ComputerDriver
from orion.config import Config
from orion.voice import VoiceEngine, detect_wake_word
from tests.helpers import TempHome


class WakeWordTests(unittest.TestCase):
    def test_wake_word_extraction(self):
        self.assertEqual(detect_wake_word("Hey Orion, open the files"), "open the files")
        self.assertEqual(detect_wake_word("orion what is the time"), "what is the time")
        self.assertEqual(detect_wake_word("Orion!"), "")
        self.assertIsNone(detect_wake_word("orions belt is bright"))
        self.assertIsNone(detect_wake_word("hello there"))
        self.assertIsNone(detect_wake_word(""))

    def test_custom_word(self):
        self.assertEqual(detect_wake_word("jarvis, status", "jarvis"), "status")


class VoiceStatusTests(TempHome):
    def test_status_is_honest(self):
        config = self.config()
        engine = VoiceEngine(config)
        status = engine.status()
        self.assertIn("tts", status)
        self.assertIn("stt", status)
        self.assertFalse(status["wake_word_ready"]) if status["stt"] is None else None
        self.assertEqual(status["wake_word"], "orion")
        self.assertFalse(status["listening"])

    def test_speak_reports_missing_backend(self):
        config = self.config()
        engine = VoiceEngine(config)
        if engine.tts_backend() is None:
            result = engine.speak("hello")
            self.assertFalse(result["ok"])
            self.assertIn("text-to-speech", result["reason"])
        else:
            self.assertFalse(engine.speak("")["ok"])

    def test_microphone_requires_a_backend(self):
        engine = VoiceEngine(self.config())
        if engine.stt_backend() is None:
            result = engine.listen_once(1)
            self.assertFalse(result["ok"])
            self.assertIn("speech recognition", result["reason"])


class ComputerTests(TempHome):
    def test_not_windows_is_reported(self):
        config = self.config()
        driver = ComputerDriver(config, config.tool_root())
        state = driver.available()
        if os.name != "nt":
            self.assertFalse(state["available"])
            self.assertIn("Windows only", state["reason"])
        else:
            self.assertIn("screen", state)

    def test_disabled_control_is_refused(self):
        config = self.config(computer__allow=False)
        driver = ComputerDriver(config, config.tool_root())
        state = driver.available()
        self.assertFalse(state["available"])
        with self.assertRaises(Exception):
            driver.click(1, 1)


class PqcTests(unittest.TestCase):
    def test_status_never_overclaims(self):
        state = pqc.status()
        self.assertIn(state["available"], (True, False))
        self.assertEqual(state["kem"], "ML-KEM-768")
        self.assertEqual(state["signature"], "ML-DSA-65")
        self.assertIn("notes", state)
        if not state["available"]:
            with self.assertRaises(pqc.CryptoUnavailable):
                pqc.generate_identity()

    def test_roundtrip_when_the_library_exists(self):
        state = pqc.status()
        if not state["available"]:
            self.skipTest("liboqs and cryptography are not installed: " + "; ".join(state["notes"]))
        identity = pqc.generate_identity()
        signature = pqc.sign(b"hello", identity["secret"])
        self.assertTrue(pqc.verify(b"hello", signature, identity["public"]))
        self.assertFalse(pqc.verify(b"tampered", signature, identity["public"]))

    def test_hybrid_session_when_available(self):
        if not pqc.status()["available"]:
            self.skipTest("liboqs is not installed")
        import oqs

        with oqs.KeyEncapsulation(pqc.KEM_ALGORITHM) as responder:
            kem_public = responder.generate_keypair()
            from cryptography.hazmat.primitives.asymmetric import x25519

            responder_private = x25519.X25519PrivateKey.generate()
            responder_public = responder_private.public_key().public_bytes_raw()
            initiator, ciphertext, initiator_public = pqc.HybridSession.initiate(kem_public, responder_public)
            from cryptography.hazmat.primitives import serialization

            accepted = pqc.HybridSession.respond(
                responder.export_secret_key(), ciphertext, initiator_public,
                responder_private.private_bytes(
                    serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
                ),
                responder_public,
            )
        record = initiator.seal(b"secret", b"aad")
        self.assertEqual(accepted.open(record, b"aad"), b"secret")
        with self.assertRaises(pqc.CryptoError):
            accepted.open(record, b"aad")
        with self.assertRaises(pqc.CryptoError):
            accepted.open(record[:-1] + bytes([record[-1] ^ 1]), b"aad")


if __name__ == "__main__":
    unittest.main()
