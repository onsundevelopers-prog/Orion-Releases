import os
import tempfile
import unittest
from pathlib import Path

from orion.memory import MemoryStore, redact, tokenize


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "memory.db"
        self.store = MemoryStore(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_save_and_get(self):
        saved = self.store.save("The user prefers short answers", "preference", ["style"])
        self.assertEqual(saved["kind"], "preference")
        self.assertEqual(self.store.get(saved["id"])["tags"], "style")

    def test_search_ranks_the_relevant_memory(self):
        self.store.save("The HawkWire project uses a Modbus parser")
        self.store.save("The user's dog is called Piper")
        results = self.store.search("what is my dog called")
        self.assertTrue(results)
        self.assertIn("Piper", results[0]["text"])

    def test_update_and_delete(self):
        saved = self.store.save("first draft")
        updated = self.store.update(saved["id"], text="second draft", tags="edited")
        self.assertEqual(updated["text"], "second draft")
        self.assertEqual(updated["tags"], "edited")
        self.assertTrue(self.store.delete(saved["id"]))
        self.assertIsNone(self.store.get(saved["id"]))
        self.assertFalse(self.store.delete(saved["id"]))

    def test_secrets_are_redacted(self):
        saved = self.store.save("my api key is sk-abcdefghijklmnopqrstuvwx and password: hunter2")
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwx", saved["text"])
        self.assertNotIn("hunter2", saved["text"])
        self.assertIn("redacted", saved["text"])

    def test_survives_reopen(self):
        self.store.save("persist me", "fact", ["one"])
        self.store.close()
        self.store = MemoryStore(self.path)
        self.assertEqual(self.store.list()[0]["text"], "persist me")

    def test_conversation_history(self):
        self.store.append_message("c1", "user", "hello")
        self.store.append_message("c1", "assistant", "hi")
        history = self.store.history("c1")
        self.assertEqual([row["role"] for row in history], ["user", "assistant"])
        self.assertEqual(self.store.clear_history("c1"), 2)
        self.assertEqual(self.store.history("c1"), [])

    def test_empty_memory_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.save("   ")

    def test_redaction_patterns(self):
        self.assertIn("redacted", redact("token=abc123"))
        self.assertIn("redacted github token", redact("ghp_" + "a" * 30))
        self.assertEqual(tokenize("The quick brown fox"), ["quick", "brown", "fox"])


if __name__ == "__main__":
    unittest.main()
