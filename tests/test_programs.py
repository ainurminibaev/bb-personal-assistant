import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import acceptance
import programs

T = 1_000_000


def run(at, status="succeeded", output="", exit_code=0):
    return {"id": f"arun_{at}", "startedAt": at, "status": status, "output": output, "exitCode": exit_code}


OLD_ERROR, NEW_ERROR = "AssertionError: card 755", "vallis-browser: no conversation is seen above it"


class Compare(unittest.TestCase):
    def state(self, *runs):
        return programs.compare(list(runs), T)

    def test_worked_before_and_fails_after(self):
        self.assertEqual(self.state(run(T + 5, "failed", NEW_ERROR), run(T - 5)), "broken")
        self.assertEqual(self.state(run(T - 5, "skipped"), run(T + 5, "failed", NEW_ERROR)), "broken")   # a quiet run is a good one

    def test_failed_before_is_not_blamed_on_the_update_unless_the_cause_is_new(self):
        self.assertEqual(self.state(run(T - 5, "failed", OLD_ERROR), run(T + 5, "failed", "AssertionError: card 810")), "failing")
        self.assertEqual(self.state(run(T - 5, "failed", OLD_ERROR), run(T + 5, "failed", NEW_ERROR)), "changed")

    def test_the_newest_run_decides(self):
        self.assertEqual(self.state(run(T - 5), run(T + 5, "failed", NEW_ERROR), run(T + 9)), "works")
        self.assertEqual(self.state(run(T - 5), run(T + 5), run(T + 9, "failed", NEW_ERROR)), "broken")

    def test_runs_that_tell_nothing_are_passed_over(self):
        self.assertEqual(self.state(run(T - 5), run(T + 5, "running")), "waiting")
        self.assertEqual(self.state(run(T - 5), run(T + 5, "skipped", exit_code=None)), "waiting")       # cut off by a restart of BB
        self.assertEqual(self.state(run(T + 5, "failed", NEW_ERROR)), "unknown")
        self.assertEqual(self.state(), "waiting")

    def test_the_first_of_the_plugins_of_one_update_counts(self):
        with tempfile.TemporaryDirectory() as home:
            made = {}
            for name, at in (("bridge", 1_000_000), ("platform", 1_000_900), ("old", 1_000_000 - 90_000)):
                made[name] = f"{home}/{name}"
                os.mkdir(made[name])
                os.utime(made[name], (at, at))
            self.assertEqual(programs.updated_at([made["platform"], made["bridge"]]), 1_000_000_000)
            self.assertEqual(programs.updated_at([made["platform"], made["old"]]), 1_000_900_000)
            self.assertIsNone(programs.updated_at([None, f"{home}/none"]))


class Rows(unittest.TestCase):
    def row(self, *kinds):
        journal = {"broken": [run(T - 5), run(T + 5, "failed", NEW_ERROR)], "works": [run(T + 5)], "waiting": [run(T - 5)],
                   "failing": [run(T - 5, "failed", OLD_ERROR), run(T + 5, "failed", OLD_ERROR)]}
        def bb(*args):
            if args[:2] == ("project", "list"):
                return [{"id": "proj_1"}]
            if args[:2] == ("automation", "list"):
                return [{"id": f"auto_{k}", "name": k, "enabled": True, "execution": {"mode": "script"}} for k in kinds] + [
                    {"id": "auto_off", "enabled": False, "execution": {"mode": "script"}}, {"id": "auto_agent", "enabled": True, "execution": {"mode": "agent"}}]
            return {"runs": journal[args[2].removeprefix("auto_")]}
        with patch.object(programs, "updated_at", lambda folders: T):
            return acceptance.programs_row(bb, [])

    def test_a_broken_program_is_named(self):
        row = self.row("works", "broken", "waiting")
        self.assertEqual(row["state"], acceptance.FAIL)
        self.assertIn("«broken» (auto_broken)", str(row))
        self.assertIn("ещё не запускались: «waiting»", str(row))
        self.assertNotIn("«works»", str(row))

    def test_nothing_broken(self):
        self.assertEqual(self.row("works", "failing")["state"], acceptance.OK)
        self.assertEqual(self.row()["state"], acceptance.OK)
        self.assertEqual(self.row("works", "waiting")["state"], acceptance.UNCHECKED)


class Browser(unittest.TestCase):
    def go(self, runs, made=0):
        asked = []
        def shell(words, **k):
            asked.append((words[2], k.get("env", {}).get("BB_THREAD_ID")))
            return SimpleNamespace(returncode=made, stdout=json.dumps({"id": "auto_probe"}) if not made else "", stderr="no such project")
        answers = iter(runs)
        def bb(*args):
            asked.append((args[1], None))
            return {"runs": [next(answers)]} if args[1] == "runs" else {}
        return programs.browser_by_program(bb, "proj_1", "thr_owner", wait=len(runs), run=shell, pause=lambda s: None), asked

    def test_the_page_opens_and_the_schedule_is_taken_away(self):
        said, asked = self.go([run(1, "running"), run(1, output="opened")])
        self.assertEqual(said, "")
        self.assertEqual(asked, [("create", "thr_owner"), ("run", None), ("runs", None), ("runs", None), ("delete", None)])

    def test_what_went_wrong_is_said_and_the_schedule_is_taken_away(self):
        for runs, why in (([run(1, "failed", NEW_ERROR, 1)], "no conversation"), ([run(1, "running")], "не закончилась"), ([run(1, "skipped")], "без ответа")):
            said, asked = self.go(runs)
            with self.subTest(why=why):
                self.assertIn(why, said)
                self.assertEqual(asked[-1][0], "delete")

    def test_no_schedule_no_run(self):
        said, asked = self.go([], made=1)
        self.assertIn("no such project", said)
        self.assertEqual([what for what, _ in asked], ["create"])


if __name__ == "__main__":
    unittest.main()
