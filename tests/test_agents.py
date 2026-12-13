import asyncio
import json
import unittest

from orion.agents import Orchestrator, choose_agent, extract_tool_call
from orion.memory import MemoryStore
from orion.tools import Toolbox
from tests.helpers import TempHome


class FakeRouter:
    """A scripted model. It stands in for the network, not for a result."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    async def stream(self, messages, temperature=0.4, max_tokens=1024, model=None):
        self.seen.append(list(messages))
        reply = self.replies.pop(0) if self.replies else "no more replies"
        for index in range(0, len(reply), 7):
            yield reply[index:index + 7]


class AgentTests(TempHome):
    def setUp(self):
        super().setUp()
        self.config_obj = self.config(agent__max_steps=4)
        self.memory = MemoryStore(self.home / "memory.db")
        self.toolbox = Toolbox(self.config_obj, self.memory)

    def tearDown(self):
        self.memory.close()
        super().tearDown()

    def orchestrator(self, replies):
        router = FakeRouter(replies)
        return Orchestrator(self.config_obj, router, self.memory, self.toolbox), router

    def test_choose_agent(self):
        self.assertEqual(choose_agent("research the latest PQC papers"), "research")
        self.assertEqual(choose_agent("there is a bug in the repo tests"), "coding")
        self.assertEqual(choose_agent("remind me to call Sam"), "productivity")
        self.assertEqual(choose_agent("use the monitoring agent"), "monitoring")
        self.assertEqual(choose_agent("what is the weather"), "assistant")

    def test_extract_tool_call(self):
        known = {"fs.read", "memory.save"}
        self.assertEqual(extract_tool_call('{"tool": "fs.read", "args": {"path": "a"}}', known),
                         {"tool": "fs.read", "args": {"path": "a"}})
        self.assertEqual(extract_tool_call('```json\n{"tool": "memory.save", "args": {"text": "x"}}\n```', known),
                         {"tool": "memory.save", "args": {"text": "x"}})
        self.assertIsNone(extract_tool_call('{"tool": "made.up", "args": {}}', known))
        self.assertIsNone(extract_tool_call('{"answer": "plain JSON, not a call"}', known))
        self.assertIsNone(extract_tool_call("Just an answer.", known))

    def test_tool_loop_then_answer(self):
        orchestrator, _ = self.orchestrator([
            json.dumps({"tool": "fs.write", "args": {"path": "report.txt", "text": "done"}}),
            "The report is saved.",
        ])
        events = []
        approvals = []

        async def approve(tool, args, reason):
            approvals.append(tool)
            return True

        result = asyncio.run(orchestrator.respond(
            "write a report", "c1", emit=lambda kind, payload: events.append((kind, payload)),
            permissions={"read"}, approve=approve,
        ))
        self.assertTrue(result["ok"])
        self.assertEqual(result["text"], "The report is saved.")
        self.assertTrue((self.config_obj.tool_root() / "report.txt").exists())
        self.assertIn("fs.write", approvals)
        kinds = [kind for kind, _ in events]
        self.assertIn("tool_start", kinds)
        self.assertIn("tool_result", kinds)
        self.assertIn("assistant_done", kinds)
        history = self.memory.history("c1")
        self.assertEqual([row["role"] for row in history], ["user", "assistant"])

    def test_denied_tool_is_reported_to_the_model(self):
        orchestrator, router = self.orchestrator([
            json.dumps({"tool": "fs.write", "args": {"path": "x.txt", "text": "no"}}),
            "I could not save it because permission was denied.",
        ])

        async def deny(tool, args, reason):
            return False

        result = asyncio.run(orchestrator.respond("save x", "c2", permissions={"read"}, approve=deny))
        self.assertTrue(result["ok"])
        self.assertFalse((self.config_obj.tool_root() / "x.txt").exists())
        last_messages = router.seen[-1]
        self.assertTrue(any("TOOL ERROR" in message["content"] for message in last_messages))

    def test_cancel_before_the_first_step(self):
        orchestrator, _ = self.orchestrator(["unused"])
        cancel = asyncio.Event()
        cancel.set()
        result = asyncio.run(orchestrator.respond("hello", "c3", cancel=cancel))
        self.assertTrue(result["cancelled"])

    def test_step_limit_is_reported(self):
        replies = [json.dumps({"tool": "fs.list", "args": {}}) for _ in range(4)]
        orchestrator, _ = self.orchestrator(replies)
        result = asyncio.run(orchestrator.respond("loop", "c4", permissions={"read"}))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "step-limit")
        self.assertIn("stopped after", result["text"])

    def test_handoff_runs_the_other_agent(self):
        orchestrator, _ = self.orchestrator([
            json.dumps({"tool": "agent.handoff", "args": {"agent": "research", "task": "find sources"}}),
            "The research agent found three sources.",
            "Here is the summary.",
        ])
        events = []
        result = asyncio.run(orchestrator.respond(
            "research this", "c5", emit=lambda kind, payload: events.append(kind), permissions={"read"},
        ))
        self.assertTrue(result["ok"])
        self.assertIn("handoff", events)
        self.assertIn("Here is the summary.", result["text"])

    def test_memories_reach_the_prompt(self):
        self.memory.save("The user is called Sam")
        orchestrator, router = self.orchestrator(["Hello Sam."])
        asyncio.run(orchestrator.respond("what is my name", "c6"))
        system = router.seen[0][0]["content"]
        self.assertIn("Sam", system)

    def test_provider_error_is_reported(self):
        class Broken:
            async def stream(self, *args, **kwargs):
                from orion.providers import ProviderError
                raise ProviderError("nothing is listening on 127.0.0.1:1234")
                yield ""

        orchestrator = Orchestrator(self.config_obj, Broken(), self.memory, self.toolbox)
        events = []
        result = asyncio.run(orchestrator.respond("hi", "c7", emit=lambda kind, payload: events.append(kind)))
        self.assertFalse(result["ok"])
        self.assertIn("nothing is listening", result["error"])
        self.assertIn("error", events)


if __name__ == "__main__":
    unittest.main()
