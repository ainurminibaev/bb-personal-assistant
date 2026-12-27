"""setup.py approves the organization's people (curators among them) in a new employee's bridge: added to the list,
nothing removed, the owner not listed; with no people — a line saying the curator cannot give tasks yet."""
import json, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import setup  # noqa: E402

ORG = {"people": {"Владелец": {"telegram": 1001}, "Куратор": {"telegram": 2002}, "Без ID": {"note": "x"}}}


class Access(unittest.TestCase):
    def run_with(self, current, description=ORG, owner=1001, working=False):
        sent = []
        def bb(*args):
            if args[-1] == "rightsAccess":
                return list(current)
            if "rightsAccessSet" in args:
                sent.append(json.loads(Path(args[-1]).read_text())["people"])
                return sent[-1]
            return {}
        with patch.object(setup, "bb", bb):
            line = setup.configure_access(description, owner, working)
        return line, sent

    def test_curator_added_existing_kept_owner_skipped(self):
        line, sent = self.run_with([{"id": 3003, "name": "Тестер"}])
        self.assertEqual(sent, [[{"id": 3003, "name": "Тестер"}, {"id": 2002, "name": "Куратор"}]])
        self.assertIn("Куратор", line)
        self.assertNotIn("Владелец", line)

    def test_working_installation_keeps_its_list(self):
        line, sent = self.run_with([{"id": 3003, "name": "Тестер"}], working=True)
        self.assertEqual(sent, [])
        self.assertIn("described, without access — Куратор", line)
        self.assertIn("with access, not described — Тестер", line)
        self.assertNotIn("Владелец", line)
        line, sent = self.run_with([{"id": 2002, "name": "Куратор"}], working=True)
        self.assertEqual((line, sent), ("Access: unchanged by the update.", []))
        line, sent = self.run_with([], working=True)   # an empty list may be the owner's decision too
        self.assertEqual(sent, [])

    def test_nothing_to_add(self):
        line, sent = self.run_with([{"id": 2002, "name": "Куратор"}])
        self.assertEqual(sent, [])
        self.assertIn("approved", line)

    def test_no_people(self):
        line, sent = self.run_with([], {"people": {}})
        self.assertEqual(sent, [])
        self.assertIn("cannot give tasks", line)


if __name__ == "__main__":
    unittest.main()
