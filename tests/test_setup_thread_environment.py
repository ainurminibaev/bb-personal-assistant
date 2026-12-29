"""С135: the installer turns on the bridge's newThreadsInCheckout for an employee whose folder lies inside the
organization's copy; other installations and a bridge without the setting are left as they are."""
import sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import setup  # noqa: E402


class ThreadEnvironment(unittest.TestCase):
    def sets(self, values, kind="employee", in_copy=True):
        calls = []
        def bb(*args):
            calls.append(args)
            return {"values": dict(values)} if args == ("plugin", "config", "telegram-projects") else {}
        with tempfile.TemporaryDirectory() as d, patch.object(setup, "bb", bb), \
                patch.object(setup, "VOICE_ROUTER", Path("/nonexistent/no/such/file")):
            setup.configure_bridge(kind, Path(d) / "inbox", "host_a", in_copy=in_copy)
        return [c[4:] for c in calls if c[:4] == ("plugin", "config", "telegram-projects", "set")]

    base = {"installKind": "employee", "telegramInboxRoot": "/in", "telegramFileHostId": "host_a"}

    def test_an_employee_in_the_organization_copy_gets_new_threads_in_its_folder(self):
        self.assertIn(("newThreadsInCheckout", "true"), self.sets({**self.base, "newThreadsInCheckout": False}))

    def test_already_on_not_set_again(self):
        self.assertNotIn(("newThreadsInCheckout", "true"), self.sets({**self.base, "newThreadsInCheckout": True}))

    def test_outside_a_copy_and_an_older_bridge_left_alone(self):
        self.assertNotIn(("newThreadsInCheckout", "true"),
                         self.sets({**self.base, "newThreadsInCheckout": False}, in_copy=False))
        self.assertNotIn(("newThreadsInCheckout", "true"), self.sets(dict(self.base)))   # bridge before 0.9.101


if __name__ == "__main__":
    unittest.main()
