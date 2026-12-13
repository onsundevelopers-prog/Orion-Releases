import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from orion.scheduler import Scheduler


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "schedules.db"
        self.scheduler = Scheduler(self.path, tick_s=0.05)

    def tearDown(self):
        self.scheduler.close()
        self.tmp.cleanup()

    def test_add_and_persist(self):
        created = self.scheduler.add("Morning briefing", "Summarise the day", 3600)
        self.scheduler.close()
        self.scheduler = Scheduler(self.path)
        again = self.scheduler.get(created["id"])
        self.assertEqual(again["name"], "Morning briefing")
        self.assertEqual(again["interval_s"], 3600)

    def test_due_only_returns_enabled_schedules(self):
        due = self.scheduler.add("Due now", "x", 30, start_in=0)
        self.scheduler.add("Later", "y", 3600)
        names = [item["name"] for item in self.scheduler.due()]
        self.assertEqual(names, ["Due now"])
        self.scheduler.set_enabled(due["id"], False)
        self.assertEqual(self.scheduler.due(), [])

    def test_run_once_records_success(self):
        calls = []

        async def runner(prompt, agent):
            calls.append((prompt, agent))
            return {"ok": True, "text": "done"}

        schedule = self.scheduler.add("Job", "do it", 60, "assistant", start_in=0)
        self.scheduler._runner = runner
        result = asyncio.run(self.scheduler.run_once(schedule))
        self.assertTrue(result["ok"])
        self.assertEqual(calls, [("do it", "assistant")])
        updated = self.scheduler.get(schedule["id"])
        self.assertEqual(updated["last_status"], "ok")
        self.assertGreater(updated["next_run_at"], time.time())
        self.assertEqual(len(self.scheduler.history()), 1)

    def test_failure_backs_off_and_is_recorded(self):
        async def runner(prompt, agent):
            raise RuntimeError("model offline")

        schedule = self.scheduler.add("Job", "do it", 60, start_in=0)
        self.scheduler._runner = runner
        result = asyncio.run(self.scheduler.run_once(schedule))
        self.assertFalse(result["ok"])
        updated = self.scheduler.get(schedule["id"])
        self.assertEqual(updated["failures"], 1)
        self.assertIn("model offline", updated["last_error"])
        self.assertGreaterEqual(updated["next_run_at"] - updated["last_run_at"], 120)

    def test_no_runner_is_an_honest_error(self):
        schedule = self.scheduler.add("Job", "x", 60)
        self.assertFalse(asyncio.run(self.scheduler.run_once(schedule))["ok"])

    def test_loop_runs_a_due_schedule(self):
        ran = []

        async def runner(prompt, agent):
            ran.append(prompt)
            return {"ok": True, "text": "ok"}

        async def scenario():
            self.scheduler.start(runner)
            self.scheduler.add("Now", "tick", 30, start_in=0)
            for _ in range(40):
                await asyncio.sleep(0.05)
                if ran:
                    break
            await self.scheduler.stop()

        asyncio.run(scenario())
        self.assertIn("tick", ran)


if __name__ == "__main__":
    unittest.main()
