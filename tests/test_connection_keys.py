"""The keys of the connections: where they lie, how they are moved, what the acceptance says. Everything here is invented."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import acceptance
import connection_keys as ck

VALUE = "DEMO=one\n"


class ConnectionKeys(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve() / "home"
        self.root = self.home / "work" / "one"
        (self.root / ".bb").mkdir(parents=True)
        self.env = self.root / ".bb" / "demo.env"
        self.env.write_text(VALUE)
        self.env.chmod(0o600)
        self.text = '{\n  "mcpServers": {\n    "demo": {"command": "x",   "envFile": ".bb/demo.env"},\n    "plain": {"command": "y"}\n  }\n}\n'
        self.list = self.root / ck.LIST
        self.list.write_text(self.text)

    def catalog(self, version):
        return lambda *a, **k: SimpleNamespace(stdout=json.dumps([{"id": "tool-catalog", "version": version}]), returncode=0)

    def run_it(self, *args, version="0.4.3"):
        with patch("sys.stdout"), patch("sys.stderr"):
            return ck.main(["--root", str(self.root), *args], self.catalog(version), self.home)

    def test_moved_and_back_as_it_was(self):
        self.assertEqual(self.run_it("--dry-run"), 0)
        self.assertEqual(self.list.read_text(), self.text)
        self.assertEqual(self.run_it(), 0)
        new = self.home / ck.FOLDER / "demo.env"
        self.assertEqual((new.read_text(), stat.S_IMODE(new.stat().st_mode), stat.S_IMODE(new.parent.stat().st_mode)), (VALUE, 0o600, 0o700))
        self.assertFalse(self.env.exists())
        self.assertEqual(self.list.read_text(), self.text.replace(".bb/demo.env", "~/.config/vallis/keys/demo.env"))
        self.assertEqual(self.run_it(), 0)   # again: nothing left to move
        self.assertEqual(self.run_it("--back"), 0)
        self.assertEqual((self.list.read_text(), self.env.read_text(), new.exists()), (self.text, VALUE, False))

    def test_nothing_changes_where_it_cannot_work(self):
        self.assertEqual(self.run_it(version="0.4.2"), 1)
        elsewhere = self.home / "list.json"
        self.list.rename(elsewhere)
        self.list.symlink_to(elsewhere)
        self.assertEqual(self.run_it(), 1)
        self.assertEqual((elsewhere.read_text(), self.env.read_text(), self.list.is_symlink()), (self.text, VALUE, True))
        self.assertFalse((self.home / ck.FOLDER).exists())

    def test_every_key_has_a_name_of_its_own(self):
        (self.root / ".bb" / "two.env").write_text("TWO=2\n")
        new = self.home / ck.FOLDER
        new.mkdir(parents=True)
        (new / "source.env").write_text("another\n")
        rows = {"первое": ".bb/demo.env", "второе": ".bb/two.env", "третье": "./.bb/demo.env"}
        self.list.write_text(json.dumps({"sources": {name: {"envFile": file} for name, file in rows.items()}}, ensure_ascii=False))
        self.assertEqual(self.run_it(), 0)
        said = json.loads(self.list.read_text())["sources"]
        self.assertEqual([Path(row["envFile"]).name for row in said.values()], ["source-2.env", "source-3.env", "source-2.env"])
        self.assertEqual([(new / f"source{n}.env").read_text() for n in ("", "-2", "-3")], ["another\n", VALUE, "TWO=2\n"])
        self.assertEqual(sorted(p.name for p in (self.root / ".bb").iterdir()), ["tool-sources.json"])

    def test_two_folders_of_one_account_keep_their_own_files(self):
        first, second = self.root, self.home / "work" / "two"
        (second / ".bb").mkdir(parents=True)
        for name in ("demo.env", "tool-sources.json"):
            (second / ".bb" / name).write_bytes((first / ".bb" / name).read_bytes())
        for step in ((), ("--back",)):
            for self.root in (first, second):
                self.assertEqual(self.run_it(*step), 0)
            if not step:
                self.assertEqual(sorted(p.name for p in (self.home / ck.FOLDER).glob("*.env")), ["demo-2.env", "demo.env"])
        for root in (first, second):
            self.assertEqual(((root / ck.LIST).read_text(), (root / ".bb" / "demo.env").read_text()), (self.text, VALUE))

    def test_broken_off_the_same_command_finishes_it(self):
        def stopped(*args, **kwargs):
            raise PermissionError("stopped")
        for step, args in (("move", ()), ("back", ("--back",))):
            with self.subTest(step):
                with patch.object(Path, "unlink", stopped):
                    self.assertEqual(self.run_it(*args), 1)
                if step == "move":
                    self.assertTrue(self.env.exists())
                    self.assertIn("прежний файл", self.row()["text"])
                self.assertEqual(self.run_it(*args), 0)
                self.assertEqual((self.env.exists(), (self.home / ck.FOLDER / "demo.env").exists()), (step == "back", step == "move"))
        self.assertEqual(self.list.read_text(), self.text)

    def row(self):
        with patch.dict(os.environ, {"HOME": str(self.home)}), patch.object(acceptance, "guest_folders", lambda *a: [str(self.root)]):
            return acceptance.check_connection_keys(self.root, None)

    def test_acceptance_names_the_connection_and_not_the_file(self):
        said = self.row()
        self.assertEqual(said["state"], acceptance.FAIL)
        self.assertIn("demo", said["text"])
        self.assertNotIn("demo.env", said["text"])
        self.run_it()
        self.assertEqual(self.row()["state"], acceptance.OK)
        self.list.write_text("{")
        self.assertIn("не читается", self.row()["text"])


if __name__ == "__main__":
    unittest.main()
