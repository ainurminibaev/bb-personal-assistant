"""The copy before an update and the end of the previous one (С184). Every folder, account and version here is invented."""
import json
import os
import pwd
import shutil
import sqlite3
import sys
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import update_copy as uc

ME = pwd.getpwuid(os.getuid()).pw_name
V = [{"bridge": {"version": f"1.0.{n}", "sha": f"{n}" * 40}, "platform": {"version": f"2.0.{n}", "sha": f"{n + 4}" * 40}} for n in range(4)]
BB = "#!/bin/sh\nif [ \"$2\" = list ]; then cat DATA/list; else cat DATA/$3; fi\n"


class UpdateCopy(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.place = self.top / "backups"
        self.place.mkdir()
        self.said, self.reds = [], []
        self.one = self.installation("one")
        self.second = 0
        clock = uc.now

        def later():   # two updates of a test never fall on one second
            self.second += 1
            return clock().replace(microsecond=0, second=0, minute=self.second)
        patcher = patch.object(uc, "now", later)
        patcher.start()
        self.addCleanup(patcher.stop)

    def installation(self, name):
        home = self.top / name
        data = home / "data"
        for plugin in ("telegram-projects", "automations"):
            (data / "plugins" / plugin).mkdir(parents=True)
            self.base(data / "plugins" / plugin / "data.db", plugin)
        self.base(data / "bb.db", "bb")
        (data / "plugins" / "telegram-projects" / "note.txt").write_text("kept")
        (data / "bin").mkdir()
        (data / "bin" / "bb").write_text(BB.replace("DATA", str(data / "bin")))
        (data / "bin" / "bb").chmod(0o755)
        (home / "work" / "local" / "cases").mkdir(parents=True)
        (home / "work" / "local" / "cases" / "c-1.md").write_text("a case")
        one = uc.Installation(ME, data, home / "work")
        one.home = str(home)
        one.reds = lambda: [list(row) for row in self.reds]
        self.stand(one, V[0])
        return one

    @staticmethod
    def base(path, text):
        base = sqlite3.connect(path)
        base.execute("create table plugin_kv(v)")
        base.execute("create table events(v)")
        base.execute("insert into plugin_kv values(?)", (text,))
        base.execute("insert into events values('big')")
        base.commit()
        base.close()

    @staticmethod
    def stand(one, versions):
        names, folder = {plugin: versions[part] for part, plugin in uc.PLUGINS.items()}, Path(one.data) / "bin"
        (folder / "list").write_text(json.dumps({"plugins": [{"id": k, "version": v["version"]} for k, v in names.items()]}))
        for plugin, v in names.items():
            (folder / plugin).write_text(json.dumps({"resolved": f"x@v{v['version']} ({v['sha'][:12]})", "history": [
                {"version": "9" * 40, "activatedAt": 1}, {"version": v["sha"], "activatedAt": 2}]}))

    def rollback(self, one, n):
        folder = Path(one.home) / f"rollback-2.0.{n}"
        folder.mkdir(mode=0o700)
        (folder / "bridge.git").mkdir()
        return str(folder)

    def make(self, n, one=None, rollback=None):
        return uc.make(one or self.one, V[n], rollback, self.place, self.said.append)

    def accept(self, one=None, **more):
        uc.accept(one or self.one, place=self.place, say=self.said.append, **more)

    def update(self, n, one=None):
        """One whole successful update."""
        one = one or self.one
        folder = self.make(n, one, self.rollback(one, n))
        self.stand(one, V[n])
        self.accept(one)
        return folder

    def lie(self):
        return sorted(p.name for p in self.place.iterdir())

    def refused(self, call, words):
        before = self.lie()
        with self.assertRaises(uc.Refused) as caught:
            call()
        self.assertIn(words, str(caught.exception))
        self.assertEqual(self.lie(), before)

    def test_two_updates_leave_one_copy_and_one_rollback_folder(self):
        first = self.update(1)
        self.assertEqual(self.lie(), [first.name])
        second = self.update(2)
        self.assertEqual(self.lie(), [second.name])
        self.assertEqual([p.name for p in Path(self.one.home).glob("*rollback-*")], ["rollback-2.0.2"])
        about = json.loads((second / uc.ABOUT).read_text())
        self.assertEqual((about["state"], about["from"], about["to"]), ("accepted", V[1], V[2]))
        self.assertEqual((second / uc.ABOUT).stat().st_mode & 0o777, 0o600)

    def test_the_copy_holds_what_a_rollback_needs(self):
        folder = self.make(1)
        self.assertEqual(sqlite3.connect(folder / "bridge.db").execute("select v from plugin_kv").fetchall(), [("telegram-projects",)])
        out = self.top / "out"
        out.mkdir()
        shutil.unpack_archive(folder / "files.tar", out, filter="tar")
        names = [p.name for p in out.rglob("*") if p.is_file()]
        self.assertIn("c-1.md", names)
        self.assertIn("note.txt", names)
        self.assertNotIn("data.db", names)

    def test_a_large_bb_gives_the_records_of_plugins_only(self):
        with patch.object(uc, "WHOLE_BB", 1):
            folder = self.make(1)
        self.assertFalse((folder / "bb.db").exists())
        base = sqlite3.connect(folder / "bb-plugins.db")
        self.assertEqual(base.execute("select name from sqlite_master").fetchall(), [("plugin_kv",)])
        self.assertEqual(base.execute("select v from plugin_kv").fetchall(), [("bb",)])

    def test_a_failed_acceptance_keeps_the_previous_copy_and_a_rollback_removes_the_new_one(self):
        first = self.update(1)
        second = self.make(2, rollback=self.rollback(self.one, 2))
        self.stand(self.one, V[2])
        self.reds = [["guard", "the file differs"]]
        self.refused(self.accept, "the file differs")
        self.refused(lambda: uc.undone(self.one, self.place, self.said.append), "has not gone back")
        self.stand(self.one, V[1])
        uc.undone(self.one, self.place, self.said.append)
        self.assertEqual(self.lie(), [first.name])
        self.assertFalse(second.exists())
        self.assertEqual([p.name for p in Path(self.one.home).glob("*rollback-*")], ["rollback-2.0.1"])

    def test_red_lines_are_compared_by_what_they_say(self):
        self.reds = [["composition", "one part"], ["rights", "two groups"]]
        self.make(1)
        self.stand(self.one, V[1])
        self.reds = [["composition", "one part"], ["keys", "a file"]]        # as many as before, another one
        self.refused(self.accept, "keys: a file")
        self.reds = [["composition", "another part"]]                         # the same check speaks of something else
        self.refused(self.accept, "before: one part")
        self.reds = [["composition", "one part"]]                             # one went away
        self.accept()

    def test_a_line_a_person_has_read_is_recorded(self):
        folder = self.make(1)
        self.stand(self.one, V[1])
        self.reds = [["keys", "a file"], ["guard", "differs"]]
        self.refused(lambda: self.accept(known=["keys"]), "guard: differs")
        self.reds = [["keys", "a file"]]
        self.accept(known=["keys"])
        about = json.loads((folder / uc.ABOUT).read_text())
        self.assertEqual((about["known"], about["red_after"]), (["keys"], [["keys", "a file"]]))

    def test_an_unfinished_update_stops_the_next_one(self):
        folder = self.make(1)
        self.refused(lambda: self.make(2), str(folder))

    def test_other_versions_than_the_copy_was_made_for(self):
        self.make(1)
        self.refused(self.accept, "other versions stand")
        self.stand(self.one, V[2])
        self.refused(self.accept, "other versions stand")
        self.stand(self.one, {**V[1], "platform": {**V[1]["platform"], "sha": "8" * 40}})   # the number is right, the commit is not
        self.refused(self.accept, "other versions stand")

    def test_a_link_instead_of_a_database(self):
        other = self.installation("two")
        mine = Path(self.one.data) / "bb.db"
        mine.unlink()
        self.refused(lambda: self.make(1), "not a database of this account")
        mine.symlink_to(Path(other.data) / "bb.db")
        self.refused(lambda: self.make(1), "not a database of this account")

    def test_no_room_for_two(self):
        disk = namedtuple("disk", "total used free")
        with patch.object(uc.shutil, "disk_usage", return_value=disk(9, 9, 1000)):
            self.refused(lambda: self.make(1), "no room for two copies")

    def test_a_failure_while_copying_leaves_nothing(self):
        for name in ("copy_base", "check", "write"):
            with self.subTest(name), patch.object(uc, name, side_effect=OSError("stop")), self.assertRaises(OSError):
                self.make(1)
            self.assertEqual(self.lie(), [])

    def test_a_spoiled_copy_is_not_accepted(self):
        for name in ("bridge.db", "files.tar"):
            with self.subTest(name):
                folder = self.make(1)
                self.stand(self.one, V[1])
                (folder / name).write_bytes(b"spoiled" * 900)
                self.refused(self.accept, name)
                self.stand(self.one, V[0])
                uc.undone(self.one, self.place, self.said.append)

    def test_a_neighbour_is_not_touched(self):
        other = self.installation("two")
        theirs = self.update(1, other)
        unfinished = self.make(2, other)
        self.update(1)
        mine = self.update(2)
        self.assertEqual(self.lie(), sorted([theirs.name, unfinished.name, mine.name]))

    def test_what_is_not_certainly_ours_stays(self):
        old = self.update(1)
        plain = self.place / "by-hand"
        plain.mkdir(mode=0o700)
        for name, spoil in (("open", lambda f: f.chmod(0o755)), ("format", lambda f: self.edit(f, format=2)), ("kind", lambda f: self.edit(f, kind="rollback")),
                            ("text", lambda f: (f / uc.ABOUT).write_text("{")), ("list", lambda f: (f / uc.ABOUT).write_text("[]")),
                            ("versions", lambda f: self.edit(f, to={}))):
            shutil.copytree(old, self.place / name)
            spoil(self.place / name)
        shutil.copytree(old, self.top / "outside")
        (self.place / "link").symlink_to(self.top / "outside")
        shutil.copytree(old, self.place / "linked-about")
        (self.place / "linked-about" / uc.ABOUT).unlink()
        (self.place / "linked-about" / uc.ABOUT).symlink_to(self.top / "outside" / uc.ABOUT)
        new = self.update(2)
        self.assertEqual(self.lie(), sorted(["by-hand", "open", "format", "kind", "text", "list", "versions", "link", "linked-about", new.name]))
        self.assertTrue((self.top / "outside" / "bridge.db").exists())

    @staticmethod
    def edit(folder, **more):
        about = json.loads((folder / uc.ABOUT).read_text())
        (folder / uc.ABOUT).write_text(json.dumps({**about, **more}))

    def test_an_interrupted_removal_is_finished_next_time(self):
        first = self.update(1)
        real, calls = Path.unlink, []

        def stop(path, *a, **k):
            if path.parent.name == f".{first.name}.removing":
                calls.append(path.name)
                if len(calls) == 2:
                    raise OSError("power")
            return real(path, *a, **k)
        with patch.object(Path, "unlink", stop):
            second = self.update(2)
        left = self.place / f".{first.name}.removing"
        self.assertTrue((left / uc.ABOUT).exists())
        self.assertIn(second.name, self.lie())
        third = self.update(3)
        self.assertEqual(self.lie(), [third.name])

    def test_a_remainder_without_a_description_is_named_and_left(self):
        left = self.place / ".vallis-update-x.removing"
        left.mkdir(mode=0o700)
        self.update(1)
        self.assertTrue(left.exists())
        self.assertTrue([line for line in self.said if str(left) in line])

    def test_a_rollback_folder_changed_by_its_account_stays(self):
        def linked(folder):
            shutil.move(folder, self.top / "elsewhere")
            folder.symlink_to(self.top / "elsewhere")
        for n, spoil in ((1, linked), (2, lambda f: self.edit(f, made_at="another"))):
            with self.subTest(n):
                self.update(n)
                folder = Path(self.one.home) / f"rollback-2.0.{n}"
                spoil(folder)
                self.update(n + 1) if n == 2 else None
        self.assertTrue((self.top / "elsewhere" / "bridge.git").exists())
        self.assertTrue((Path(self.one.home) / "rollback-2.0.2" / "bridge.git").exists())
        self.assertEqual(len([line for line in self.said if line.startswith("left as it is")]), 2)

    def test_a_rollback_folder_lies_only_in_the_home(self):
        outside = self.top / "rollback-2.0.1"
        outside.mkdir()
        self.refused(lambda: self.make(1, rollback=str(outside)), "not a folder of this account in its home")
        self.assertEqual(list(outside.iterdir()), [])

    def test_the_first_descriptions_are_understood(self):
        """Copies described by hand before this command: no red lines, no sums of files, root's account is called "owner"."""
        folder = self.update(1)
        about = json.loads((folder / uc.ABOUT).read_text())
        for key in ("files", "red_before", "red_after", "known"):
            about.pop(key)
        if os.getuid() == 0:
            about["installation"]["account"] = "owner"
        (folder / uc.ABOUT).write_text(json.dumps(about))
        second = self.update(2)
        self.assertEqual(self.lie(), [second.name])


if __name__ == "__main__":
    unittest.main()
