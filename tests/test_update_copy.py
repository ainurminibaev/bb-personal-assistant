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
        self.said, self.reds, self.rows = [], [], [["bot_privacy", "OK"], ["programs", "OK"]]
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
        states = {"OK": uc.acceptance.OK, "UNCHECKED": uc.acceptance.UNCHECKED}
        one.checks = lambda: sorted([[name, uc.acceptance.FAIL, text] for name, text in self.reds] + [[n, states[s], ""] for n, s in self.rows])
        self.stand(one, V[0])
        return one

    def test_the_rows_are_read_as_the_acceptance_writes_them(self):
        one, row = uc.Installation(ME, self.one.data, self.one.workspace), uc.acceptance._row
        rows = [row("tools", uc.acceptance.FAIL, "a tool is not there", "add it"), row("programs", uc.acceptance.OK, "all run")]
        answer = namedtuple("Done", "returncode stdout stderr")
        said = {}
        one.runner.run = lambda *args, timeout=None: answer(said["code"], said["text"], "")
        said.update(code=1, text=json.dumps({"rows": rows, "dropped": {"idle": "0.4.76"}}))
        self.assertEqual(one.checks(), [["programs", uc.acceptance.OK, ""], ["tools", uc.acceptance.FAIL, "a tool is not there"]])
        self.assertEqual(one.dropped, {"idle": "0.4.76"})
        for code, text in ((1, ""), (1, "{}"), (2, json.dumps({"rows": rows})), (0, json.dumps({"rows": []}))):
            with self.subTest(code=code, text=text[:9]), self.assertRaises(uc.Refused):
                said.update(code=code, text=text)
                one.checks()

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
        cache = Path(one.data) / "plugins" / "cache" / "git"
        shutil.rmtree(cache, ignore_errors=True)   # BB deletes what it replaces
        for plugin, v in names.items():
            (cache / plugin / v["sha"] / "node_modules" / "one" / "cache").mkdir(parents=True)
            (cache / plugin / v["sha"] / "node_modules" / "one" / "cache" / f"{plugin}.js").write_text(v["version"])
        (folder / "list").write_text(json.dumps({"plugins": [{"id": k, "version": v["version"], "rootDir": str(cache / k / v["sha"])}
                                                            for k, v in names.items()] + [{"id": "other", "version": "1", "rootDir": "/"}]}))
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

    def test_the_former_versions_come_back_with_their_files(self):
        folder = self.make(1)
        self.stand(self.one, V[1])
        there = [Path(row["rootDir"]) for row in json.loads((Path(self.one.data) / "bin" / "list").read_text())["plugins"][:2]]
        out = self.top / "out"
        out.mkdir()
        shutil.unpack_archive(folder / "programs.tar", out, filter="tar")
        for plugin, now_there in zip(uc.PLUGINS.values(), there):
            former = now_there.parent / V[0]["bridge" if plugin == "telegram-projects" else "platform"]["sha"]
            self.assertFalse(former.exists())
            self.assertTrue((out / str(former)[1:] / "node_modules" / "one" / "cache" / f"{plugin}.js").is_file())

    def test_without_the_place_of_the_versions_nothing_is_begun(self):
        (Path(self.one.data) / "bin" / "list").write_text(json.dumps({"plugins": [
            {"id": plugin, "version": V[0][part]["version"]} for part, plugin in uc.PLUGINS.items()]}))
        self.refused(lambda: self.make(1), "where the files")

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
        self.reds = [["composition", "one part"]]                             # one was mended
        self.rows.append(["rights", "OK"])
        self.accept()
        self.assertIn("still red, as before the update or left by a person:\n- composition: one part", self.said)   # it is not hidden

    def test_a_line_a_person_has_read_is_recorded(self):
        folder = self.make(1)
        self.stand(self.one, V[1])
        self.reds = [["keys", "a file"], ["guard", "differs"]]
        self.refused(lambda: self.accept(known=["keys"]), "guard: differs")
        self.reds = [["keys", "a file"]]
        self.accept(known=["keys"])
        about = json.loads((folder / uc.ABOUT).read_text())
        self.assertEqual(about["known"], ["keys"])
        self.assertIn(["keys", uc.acceptance.FAIL, "a file"], about["checks_after"])

    def test_a_check_given_up_on_purpose_is_not_a_lost_one(self):
        self.reds = [["idle", "sessions are kept"]]
        self.make(1)
        self.stand(self.one, V[1])
        self.reds = []
        self.refused(self.accept, "idle: this check is not in the acceptance any more")
        self.one.dropped = {"idle": "0.0.1"}        # it was given up long before the version that stood
        self.refused(self.accept, "idle: this check is not in the acceptance any more")
        self.one.dropped = {"access": "99.0.0"}     # another one
        self.refused(self.accept, "idle: this check is not in the acceptance any more")
        self.one.dropped = {"idle": "99.0.0"}
        self.accept()

    def test_a_check_without_an_answer_is_not_a_good_one(self):
        self.update(1)
        self.make(2)
        self.stand(self.one, V[2])
        self.rows = [["bot_privacy", "UNCHECKED"], ["programs", "OK"]]    # the bridge keeps silent
        self.refused(self.accept, "bot_privacy: не проверено")
        self.rows = [["programs", "OK"]]
        self.refused(self.accept, "bot_privacy: this check is not in the acceptance any more")
        self.rows = [["bot_privacy", "OK"], ["programs", "UNCHECKED"]]    # they wait for their next runs
        self.accept()
        self.assertEqual(len(self.lie()), 1)

    def test_the_programs_must_still_be_there_and_not_red(self):
        self.make(1)
        self.stand(self.one, V[1])
        self.rows = [["bot_privacy", "OK"]]
        self.refused(self.accept, "programs: this check is not")
        self.reds = [["programs", "one is broken"]]
        self.refused(self.accept, "programs: one is broken")

    def test_a_check_that_had_no_answer_before_does_not_hold(self):
        self.rows = [["bot_privacy", "UNCHECKED"]]
        self.make(1)
        self.stand(self.one, V[1])
        self.accept()

    def test_a_failed_update_mended_by_a_newer_version(self):
        self.update(1)
        folder = self.make(2, rollback=self.rollback(self.one, 2))
        self.stand(self.one, V[3])
        self.refused(self.accept, "--to-bridge and --to-platform")
        self.refused(lambda: self.accept(named=V[2]), "other versions stand")
        self.accept(named=V[3])
        about = json.loads((folder / uc.ABOUT).read_text())
        self.assertEqual((about["to"], about["accepted_versions"]), (V[2], V[3]))
        self.assertEqual(self.lie(), [folder.name])
        self.stand(self.one, V[0])
        last = self.make(1)
        self.stand(self.one, V[1])
        self.accept()
        self.assertEqual(self.lie(), [last.name])
        self.assertEqual(list(Path(self.one.home).glob("*rollback-*")), [])

    def test_the_former_versions_are_not_an_accepted_update(self):
        self.make(1)
        self.refused(lambda: self.accept(named=V[0]), "after a rollback")

    def killed(self, one):
        """The process goes away without any cleaning: only what lies on the disk is left."""
        pid = os.fork()
        if not pid:
            try:
                with patch.object(uc, "digest", lambda path: os._exit(9)):
                    uc.make(one, V[1], None, self.place, lambda text: None)
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)

    def test_a_killed_making_is_cleaned_by_the_next_one(self):
        other = self.installation("two")
        self.killed(self.one)
        self.second = 10
        self.killed(other)
        mine, theirs = [next(p for p in self.place.iterdir() if json.loads((p / uc.ABOUT).read_text())["installation"]["data"] == one.data)
                        for one in (self.one, other)]
        self.assertTrue((mine / "bridge.db").exists())
        self.refused(self.accept, "no unfinished update")
        self.refused(lambda: uc.undone(self.one, self.place, self.said.append), "no unfinished update")
        self.second = 30
        fresh = self.update(1)
        self.assertEqual(self.lie(), sorted([theirs.name, fresh.name]))
        self.assertIn(f"removed: {mine} (its making was interrupted)", self.said)

    def test_a_failure_is_told_without_a_traceback(self):
        account = ["--account", ME, "--data", self.one.data, "--workspace", self.one.workspace]
        to = ["--to-bridge", f"1.0.1:{'1' * 40}", "--to-platform", f"2.0.1:{'5' * 40}"]
        for error in (OSError(28, "No space left"), sqlite3.OperationalError("locked"), uc.subprocess.TimeoutExpired("tar", 900)):
            with self.subTest(type(error).__name__), patch.object(uc, "make", side_effect=error), patch.object(uc.os, "geteuid", return_value=0), \
                    self.assertRaises(SystemExit) as caught:
                uc.main(["make", *account, *to])
            self.assertTrue(str(caught.exception).startswith("update-copy make: "))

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
        for name in ("bridge.db", "files.tar", "programs.tar"):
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
        for key in ("files", "checks_before", "checks_after", "accepted_versions", "known"):
            about.pop(key)
        if os.getuid() == 0:
            about["installation"]["account"] = "owner"
        (folder / uc.ABOUT).write_text(json.dumps(about))
        second = self.update(2)
        self.assertEqual(self.lie(), [second.name])


if __name__ == "__main__":
    unittest.main()
