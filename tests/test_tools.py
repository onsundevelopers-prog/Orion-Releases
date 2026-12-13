import asyncio
import json
import unittest
from pathlib import Path

from orion.memory import MemoryStore
from orion.tools import PermissionDenied, ToolContext, ToolInputError, Toolbox, validate_args
from tests.helpers import TempHome


async def allow(tool, args, reason):
    return True


async def deny(tool, args, reason):
    return False


class ToolTests(TempHome):
    def setUp(self):
        super().setUp()
        self.config_obj = self.config()
        self.memory = MemoryStore(self.home / "memory.db")
        self.toolbox = Toolbox(self.config_obj, self.memory)
        self.read = ToolContext(permissions={"read"})
        self.write = ToolContext(permissions={"read", "write", "execute"}, approve=allow)

    def tearDown(self):
        self.memory.close()
        super().tearDown()

    def test_every_tool_has_a_schema_and_permission(self):
        for name, tool in self.toolbox.registry.items():
            self.assertIn(tool.permission, {"read", "write", "execute", "destructive"}, name)
            self.assertTrue(tool.description, name)
            self.assertIn(tool.schema.get("type"), {"object", None}, name)

    def test_unknown_tool_is_an_error(self):
        with self.assertRaises(Exception):
            asyncio.run(self.toolbox.call("nope.nope", {}, self.read))

    def test_write_needs_approval(self):
        denied = ToolContext(permissions={"read"}, approve=deny)
        with self.assertRaises(PermissionDenied):
            asyncio.run(self.toolbox.call("fs.write", {"path": "x.txt", "text": "no"}, denied))
        self.assertFalse((self.config_obj.tool_root() / "x.txt").exists())

    def test_write_then_read(self):
        result = asyncio.run(self.toolbox.call("fs.write", {"path": "notes/a.txt", "text": "hello"}, self.write))
        self.assertTrue(result["ok"])
        read = asyncio.run(self.toolbox.call("fs.read", {"path": "notes/a.txt"}, self.read))
        self.assertEqual(read["result"]["text"], "hello")

    def test_paths_cannot_escape_the_workspace(self):
        with self.assertRaises(PermissionDenied):
            asyncio.run(self.toolbox.call("fs.read", {"path": "../../etc/passwd"}, self.read))
        with self.assertRaises(PermissionDenied):
            asyncio.run(self.toolbox.call("fs.write", {"path": "/tmp/orion-escape.txt", "text": "x"}, self.write))

    def test_missing_argument_is_rejected_before_the_handler(self):
        with self.assertRaises(ToolInputError):
            asyncio.run(self.toolbox.call("fs.read", {}, self.read))

    def test_shell_is_off_by_default(self):
        with self.assertRaises(PermissionDenied):
            asyncio.run(self.toolbox.call("shell.run", {"command": "git status"}, self.write))

    def test_shell_only_runs_allow_listed_commands(self):
        self.config_obj.set("tools.allow_shell", True)
        with self.assertRaises(PermissionDenied):
            asyncio.run(self.toolbox.call("shell.run", {"command": "rm -rf /"}, self.write))
        with self.assertRaises(ToolInputError):
            asyncio.run(self.toolbox.call("shell.run", {"command": "git status; rm -rf /"}, self.write))

    def test_organize_dry_run_does_not_move_files(self):
        root = self.config_obj.tool_root()
        (root / "a.png").write_bytes(b"x")
        result = asyncio.run(self.toolbox.call("fs.organize", {"path": "."}, self.write))
        self.assertIn("Images/a.png", [item["to"] for item in result["result"]["planned"]])
        self.assertTrue((root / "a.png").exists())
        asyncio.run(self.toolbox.call("fs.organize", {"path": ".", "confirm": True}, self.write))
        self.assertTrue((root / "Images" / "a.png").exists())

    def test_tasks_persist_through_memory(self):
        created = asyncio.run(self.toolbox.call("tasks.create", {"text": "ship Orion"}, self.write))
        listed = asyncio.run(self.toolbox.call("tasks.list", {}, self.read))
        self.assertEqual(listed["result"]["count"], 1)
        asyncio.run(self.toolbox.call("tasks.complete", {"id": created["result"]["id"]}, self.write))
        self.assertEqual(asyncio.run(self.toolbox.call("tasks.list", {}, self.read))["result"]["count"], 0)

    def test_system_info_is_real(self):
        result = asyncio.run(self.toolbox.call("system.info", {}, self.read))["result"]
        self.assertTrue(result["platform"])
        self.assertIn("disk", result)

    def test_private_urls_are_blocked(self):
        self.config_obj.set("tools.allow_local_http", False)
        toolbox = Toolbox(self.config_obj, self.memory)
        with self.assertRaises(PermissionDenied):
            asyncio.run(toolbox.call("web.fetch", {"url": "http://127.0.0.1:1234/v1/models"}, self.read))

    def test_schema_validation(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 2}}, "required": ["n"]}
        self.assertEqual(validate_args(schema, {"n": 3}), {"n": 3})
        with self.assertRaises(ToolInputError):
            validate_args(schema, {"n": 1})
        with self.assertRaises(ToolInputError):
            validate_args(schema, {})
        with self.assertRaises(ToolInputError):
            validate_args(schema, {"n": "3"})

    def test_specs_are_json_serialisable(self):
        text = self.toolbox.describe()
        self.assertIn("fs.read", text)
        json.loads(text)


if __name__ == "__main__":
    unittest.main()
