"""С180: the owner's Telegram ID is said once, reaches the bridge before a pairing code, and the acceptance compares the two."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import acceptance  # noqa: E402
import organization  # noqa: E402
import setup  # noqa: E402

PEOPLE = {"people": {"Анна": {"telegram": 1001}, "Борис": {"telegram": 1002}, "Вера": {}}}
FRESH = {"owner": None, "ownerExpected": None, "ownerRefused": None, "ownerPairing": "owner_not_set"}
PAIRED = {**FRESH, "owner": 1001, "ownerPairing": "bound"}


class WhoIsTheOwner(unittest.TestCase):
    def test_the_passports_name_is_looked_up_among_the_people(self):
        for config, said in (({"owner": "Анна"}, ("Анна", 1001)), ({"owner": ["Борис"]}, ("Борис", 1002)), ({"owner": "Вера"}, ("Вера", None)),
                             ({"owner": "Гость"}, ("Гость", None)), ({"owner": ["Анна", "Борис"]}, (None, None)), ({}, (None, None))):
            self.assertEqual(organization.owner_person(PEOPLE, config), said, config)

    def test_a_number_that_is_no_id_is_not_used(self):
        for wrong in (True, 0, -5, "1001", 1.5):
            self.assertEqual(organization.owner_person({"people": {"Анна": {"telegram": wrong}}}, {"owner": "Анна"}), ("Анна", None))


class TheBridgeIsTold(unittest.TestCase):
    def told(self, status, code=0, name="Анна", tid=1001, first_by=None):
        calls = []

        def run(command, **_):
            calls.append(command)
            return SimpleNamespace(returncode=code, stdout=json.dumps({"state": "set"}), stderr="")
        return setup.configure_owner(name, tid, status, run, first_by), calls

    def test_the_id_goes_to_the_bridge(self):
        line, calls = self.told(FRESH)
        self.assertEqual(calls, [["bb", "telegram-projects", "expect-owner", "--id", "1001", "--name", "Анна"]])
        self.assertIn("Анна only", line)
        self.assertIsNone(self.told(PAIRED)[0], "nothing to say when the paired owner is the same person")

    def test_without_an_id_it_asks_and_never_chooses_the_first_to_send(self):
        line, calls = self.told(FRESH, tid=None)
        self.assertIn("organization.yml", line); self.assertIn("--owner-telegram-id", line)
        self.assertEqual(calls, [])

    def test_a_paired_bot_whose_description_names_no_id_is_said(self):
        run = lambda *a, **k: self.fail("the bridge is not asked")
        self.assertIn("nothing to compare", setup.configure_owner("Вера", None, PAIRED, run, described=True))
        self.assertIsNone(setup.configure_owner(None, None, PAIRED, run), "an assistant without an organization")

    def test_a_refusal_changes_nothing_and_is_named(self):
        for code, word in ((1, "expect-owner --id 1001"), (3, "another person"), (4, "profile"), (2, "not set")):
            line, calls = self.told(PAIRED, code)
            self.assertIn(word, line); self.assertEqual(len(calls), 1)

    def test_the_first_to_send_is_only_a_persons_word_and_the_report_says_so(self):
        for status in (FRESH, PAIRED, {"owner": None}, {**FRESH, "ownerExpected": {"mode": "first"}, "ownerPairing": "ready"}):
            for tid in (None, 1001):
                for code in range(5):
                    for word in (None, "", "  "):
                        calls = self.told(status, code, tid=tid, first_by=word)[1]
                        self.assertFalse([c for c in calls if "--first-to-send" in c], (status, tid, code, word))
        line, calls = self.told(FRESH, tid=None, first_by="Борис")
        self.assertEqual(calls, [["bb", "telegram-projects", "expect-owner", "--first-to-send"]])
        self.assertIn("WHOEVER SENDS", line); self.assertIn("by the word of Борис", line)
        self.assertNotIn("WHOEVER SENDS", self.told(FRESH, 1, tid=None, first_by="Борис")[0], "a refused choice is not reported as made")
        self.assertIn("WHOEVER SENDS", self.told({**FRESH, "ownerExpected": {"mode": "first"}, "ownerPairing": "ready"}, tid=None)[0], "an earlier choice is said too")
        self.assertEqual(self.told(PAIRED, tid=None, first_by="Борис"), (None, []), "a paired bot stays with its owner")
        waits = {**FRESH, "ownerExpected": {"mode": "id", "id": 1001, "name": "Анна"}, "ownerPairing": "ready"}
        for status, tid in ((FRESH, 1001), (waits, None), (waits, 1001)):
            line, calls = self.told(status, tid=tid, first_by="Борис")
            self.assertIn("not changed", line); self.assertEqual(calls, [], "an ID that is known is not replaced")

    def test_the_same_refusal_comes_before_anything_is_installed(self):
        waits = {**FRESH, "ownerExpected": {"mode": "id", "id": 1001, "name": "Анна"}}
        args = SimpleNamespace(owner_telegram_id=None, owner_first_to_send_by="Борис")

        def check(answer, code=0, description=None, config=None):
            with patch.object(setup.subprocess, "run", return_value=SimpleNamespace(returncode=code, stdout=answer)):
                setup.check_owner_arguments(args, description, config)
        check(json.dumps(FRESH)), check("", 1), check("not json"), check(json.dumps(PAIRED), description=PEOPLE, config={"owner": "Вера"})
        for answer, description, config in ((json.dumps(waits), None, None), (json.dumps(FRESH), PEOPLE, {"owner": "Анна"})):
            with self.assertRaisesRegex(SystemExit, "Nothing is installed"):
                check(answer, description=description, config=config)
        args.owner_telegram_id = 1001
        with self.assertRaisesRegex(SystemExit, "Nothing is installed"):
            check(json.dumps(FRESH))
        args.owner_first_to_send_by = " "
        with self.assertRaisesRegex(SystemExit, "name the person"):
            check(json.dumps(FRESH))
        source = Path(setup.__file__).read_text(encoding="utf-8")
        self.assertLess(source.index("    check_owner_arguments(args"), source.index('bb("plugin", "install"'))

    def test_the_parameter_is_not_left_out_in_silence_when_there_is_a_description(self):
        args = SimpleNamespace(owner_telegram_id=1001, owner_name=None, owner_first_to_send_by=None)
        setup.check_owner_arguments(args, PEOPLE, {"owner": "Анна"})  # the same ID as in the description
        setup.check_owner_arguments(args, None, None)  # an assistant without an organization
        for config in ({}, {"owner": "Вера"}):  # the description names no ID
            for first_by in (None, "Борис"):
                args.owner_first_to_send_by = first_by
                with self.assertRaisesRegex(SystemExit, "Nothing is installed") as refused:
                    setup.check_owner_arguments(args, PEOPLE, config)
                self.assertNotIn("1001", str(refused.exception))
        args.owner_telegram_id, args.owner_first_to_send_by = 1002, None
        with self.assertRaisesRegex(SystemExit, "Nothing is installed"):
            setup.check_owner_arguments(args, PEOPLE, {"owner": "Анна"})

    def test_an_older_bridge_is_left_as_it_is(self):
        line, calls = self.told({"owner": None})
        self.assertIn("update the bridge", line); self.assertEqual(calls, [])
        self.assertEqual(self.told({"owner": 1001}), (None, []))

    def test_an_assistant_takes_the_parameter_or_asks(self):
        args = SimpleNamespace(owner_telegram_id=None, owner_name="Анна", yes=False, owner_first_to_send_by=None, language="ru")
        with patch.object(setup.sys, "stdin", SimpleNamespace(isatty=lambda: True)), patch("builtins.input", return_value="1001") as asked:
            self.assertEqual(setup.owner_of(args, None, None, FRESH), ("Анна", 1001))
            self.assertIn("Ваш числовой", asked.call_args.args[0])
            self.assertEqual(setup.owner_of(args, None, None, PAIRED), ("Анна", None))
            self.assertEqual(asked.call_count, 1)
            args.owner_telegram_id = 1002
            self.assertEqual(setup.owner_of(args, None, None, FRESH), ("Анна", 1002))
            self.assertEqual(setup.owner_of(args, PEOPLE, {"owner": "Анна"}, FRESH), ("Анна", 1001), "the description comes first")
        for wrong in ("0", "-1", "x", "1 2"):
            with self.assertRaises(Exception):
                setup.positive_id(wrong)


class TheAcceptance(unittest.TestCase):
    def row(self, status, owner="Анна", description=PEOPLE):
        return acceptance.check_owner(status, description, {"owner": owner})

    def test_the_same_person_passes_and_another_one_is_red_with_both_names(self):
        self.assertEqual(self.row(PAIRED)["state"], acceptance.OK)
        row = self.row(PAIRED, "Борис")
        self.assertEqual(row["state"], acceptance.FAIL)
        self.assertIn("Анна", row["text"]); self.assertIn("Борис", row["text"])
        self.assertIn("человек не из описания", self.row({**PAIRED, "owner": 7})["text"])

    def test_before_pairing(self):
        ready = {**FRESH, "ownerPairing": "ready"}
        self.assertEqual(self.row({**ready, "ownerExpected": {"mode": "id", "id": 1001, "name": "Анна"}})["state"], acceptance.OK)
        self.assertEqual(self.row({**ready, "ownerExpected": {"mode": "id", "id": 1002, "name": "Борис"}})["state"], acceptance.FAIL)
        for status in (FRESH, {**ready, "ownerExpected": {"mode": "first"}}, {**FRESH, "ownerPairing": "profile_differs"}):
            self.assertEqual(self.row(status)["state"], acceptance.FAIL, status)

    def test_no_id_is_said_and_numbers_are_never_shown(self):
        self.assertEqual(self.row(PAIRED, "Вера")["state"], acceptance.FAIL)
        self.assertEqual(self.row(FRESH, description=None)["state"], acceptance.FAIL)
        self.assertEqual(self.row(PAIRED, description=None)["state"], acceptance.UNCHECKED)
        for status in (FRESH, PAIRED, {**PAIRED, "owner": 7654321}):
            for owner in ("Анна", "Борис", "Вера"):
                row = self.row(status, owner)
                self.assertNotRegex(row["text"] + row["action"], r"\d{4}")

    def test_an_older_bridge_gives_no_row(self):
        self.assertIsNone(self.row({"owner": 1001}))


if __name__ == "__main__":
    unittest.main()
