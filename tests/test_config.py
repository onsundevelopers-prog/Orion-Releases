import json
import unittest

from tests.helpers import TempHome


class ConfigTests(TempHome):
    def test_defaults_and_merge(self):
        config = self.config(routing__allow_cloud=True)
        self.assertEqual(config.get("routing.mode"), "local_first")
        self.assertTrue(config.get("routing.allow_cloud"))
        self.assertEqual(config.get("server.port"), 8767)

    def test_saves_and_reloads(self):
        config = self.config()
        config.set("voice.wake_word", "jarvis")
        again = self.config()
        self.assertEqual(again.get("voice.wake_word"), "jarvis")

    def test_api_keys_are_never_written(self):
        config = self.config()
        text = config.path.read_text(encoding="utf-8")
        self.assertIn("api_key_env", text)
        self.assertNotIn("sk-live", text)
        config.set("providers", [{"id": "x", "base_url": "http://127.0.0.1:1/v1", "local": True}])
        self.assertNotIn("api_key", config.path.read_text(encoding="utf-8").replace("api_key_env", ""))

    def test_corrupt_file_is_kept_and_defaults_load(self):
        config = self.config()
        config.path.write_text("{not json", encoding="utf-8")
        reloaded = self.config()
        self.assertIsNotNone(reloaded.load_error)
        self.assertEqual(reloaded.get("routing.mode"), "local_first")
        self.assertTrue(config.path.with_suffix(".json.bad").exists())

    def test_atomic_save_leaves_no_temp_files(self):
        config = self.config()
        config.set("memory.retrieve", 9)
        leftovers = [item.name for item in config.path.parent.iterdir() if item.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        self.assertEqual(json.loads(config.path.read_text())["memory"]["retrieve"], 9)

    def test_tool_root_is_created(self):
        config = self.config()
        self.assertTrue(config.tool_root().is_dir())


if __name__ == "__main__":
    unittest.main()
