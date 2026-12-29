"""С159: the executor updates one line by itself. The files are real (a small package in place of context-mode, its base,
npm and node as scripts); BB is a double that remembers the limit, the turns and the order of calls."""
import hashlib
import json
import os
import pwd
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from updates import apply, channel, installation_lock, observe, summary
from updates.__main__ import zero_release

NODE = r'''#!/usr/bin/env python3
# context-mode in small: version, setup, one hook that writes a record; the new version changes the base.
import json, os, sqlite3, sys
from pathlib import Path
if sys.argv[1] == "--version": print("v24.22.3"); sys.exit()
script = Path(sys.argv[1]); version = json.loads((script.parent / "package.json").read_text())["version"]
home = Path(os.environ["HOME"])
if script.name == "cli.mjs":
    if sys.argv[2] == "--version": print(version)
    else:
        (home / "trusted").write_text("yes")
        if (home / "shifts").exists(): (home / "settings").write_text("guard@1 ours")   # rewrites the list: the guard moves
        print(json.dumps({"agents": [{"id": "codex", "status": "PASS"}]}))
    sys.exit()
call = json.load(sys.stdin); mine = {"2.2.1": 6, "2.2.24": 9}.get(version, 9)
folder = home / ".context-mode/projects" / call["cwd"].replace("/", "-"); folder.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(folder / "context.db") as db:
    schema = db.execute("PRAGMA user_version").fetchone()[0]
    if schema > mine or (home / "broken").exists(): sys.exit(0)   # silent, as the real one
    db.execute("CREATE TABLE IF NOT EXISTS events(session_id TEXT, body TEXT, created_at INTEGER)")
    db.execute(f"PRAGMA user_version={mine}")
    db.execute("INSERT INTO events VALUES(?,?,?)", (call["session_id"], call["prompt"], int(__import__("time").time() * 1000)))
'''
NPM = '''#!/bin/sh
[ -e "$HOME/offline" ] && { echo "no network" >&2; exit 1; }
mkdir -p "$3/node_modules" && cp -r "$HOME/registry/context-mode" "$3/node_modules/"
'''


class Broken(BaseException):
    """The server went down here."""


class Place(apply.Installation):
    """The installation with a counter of outside steps: `stop` is the number of the step the break comes at."""

    def __init__(self, folder):
        self.base = Path(folder)
        self.home, self.bin = self.base / "home", self.base / "runtime" / "node" / "bin"
        self.bin.mkdir(parents=True)
        self.home.mkdir()
        for name, text in (("node", NODE), ("npm", NPM)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        (self.home / "settings").write_text("ours guard@1")
        self.max, self.turns, self.stopped, self.steps, self.stop, self.half, self.hook_state = None, [], [], [], None, False, None
        self.at_step, self.rollout = {}, False
        outer = self

        class TheRunner:
            home, runtime = self.home, self.base / "runtime"

            def which(self, program):
                return program if program == "codex" else None

            def run(self, *args, timeout=None):
                env = {"HOME": str(outer.home), "PATH": f"{outer.bin}:/usr/bin:/bin"}
                return subprocess.run(args, text=True, capture_output=True, env=env, cwd="/")

            def bb(self, *args):
                return outer.bb(*args)
        super().__init__({"mode": "auto", "window": "00:00-23:59", "timezone": "UTC", "name": "kit"}, TheRunner())
        self.settings = [self.home / "settings"]

    def went(self, name):
        self.steps.append(name)
        if name in self.at_step:
            self.at_step.pop(name)()
        return len(self.steps) == self.stop

    def files(self, action, **more):
        broken = self.went(action)
        if broken and self.half and action in ("swap", "back"):
            old = self.work / "old"
            if action == "swap":
                os.rename(self.package, old)
            elif old.is_dir():
                if self.package.exists():
                    os.rename(self.package, self.work / "failed")
                os.rename(old, self.package)   # the program is back, the records not yet
            raise Broken
        if broken and not self.half:
            raise Broken   # before the action
        answer = super().files(action, **more)
        if broken:
            raise Broken   # after it
        return answer

    def bb(self, *args):
        if args[0] == "plugin":
            return [{"id": "context-mode-rollout", "enabled": self.rollout}, {"id": "secrets", "enabled": True}]
        if args[0] == "thread":
            if args[1] == "stop":
                self.stopped.append(args[2])
                return {}
            return [{"id": t, "status": "active", "queuedWork": "waiting", "providerId": "codex"} for t in self.turns] + [
                {"id": "held", "status": "pending", "queuedWork": "waiting", "providerId": "codex"}]
        if args[1] == "status":
            return {"globalLimit": self.max}
        broken = self.went(f"limit {args[2]}")
        if broken and not self.half:
            raise Broken
        self.max = None if args[2] == "unlimited" else int(args[2])
        if broken:
            raise Broken
        return {}

    def hooks(self):
        """The guard stands in the settings and is allowed while its place in the list is the one it was allowed at."""
        listed = (self.home / "settings").read_text().split()
        return {"state": self.hook_state or ("trusted" if (self.home / "trusted").exists() else "waiting"), "others": [],
                "allowed": [["preToolUse", h.split("@")[0]] for n, h in enumerate(listed) if h.endswith(f"@{n}")]}

    # what the test reads

    def record(self, text):
        call = {"session_id": "s", "cwd": "/work", "prompt": text}
        subprocess.run([self.node, self.package / "hook.mjs"], input=json.dumps(call), text=True, check=True,
                       env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})

    def records(self):
        with sqlite3.connect(self.store / "-work" / "context.db") as db:
            return db.execute("PRAGMA user_version").fetchone()[0], [r[0] for r in db.execute("SELECT body FROM events")]


def package(folder, version):
    folder = Path(folder)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    (folder / "package.json").write_text(json.dumps({"version": version, "engines": {"node": ">=24.15.0"}}))
    for name in ("cli.mjs", "hook.mjs", "server.mjs"):
        (folder / name).write_text(f"// {version} {name}\n")
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in sorted(folder.iterdir())]
    (folder / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    return "sha256:" + hashlib.sha256((folder / "SHA256SUMS").read_bytes()).hexdigest()


class Kit(unittest.TestCase):
    def setUp(self):
        self.place, self.journal, self.state, self.told = self.fresh()

    def fresh(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        place = Place(folder)
        package(place.package, "2.2.1")
        self.wanted = {"version": "2.2.24", "artifact": package(place.home / "registry" / "context-mode", "2.2.24")}
        (place.home / "trusted").write_text("yes")
        place.record("first")
        return place, apply.Journal(Path(folder) / "state" / "journal.json"), {}, []

    def go(self, now=None, ready=True, sends=True, **wanted):
        wanted = {**self.wanted, **wanted}
        fact = self.place.version()
        row = {"id": "context-mode", "state": "match" if fact == wanted["version"] else "behind", "fact": fact,
               "release": wanted["version"]}
        return apply.step(self.place, row, wanted, ready, now or time.time(), self.state, self.journal,
                          lambda text: sends and not self.told.append(text), sleep=lambda s: None)

    def assertOld(self):
        self.assertEqual(self.place.version(), "2.2.1")
        self.assertIsNone(self.place.files("check")["differs"])
        self.assertEqual(self.place.records(), (6, ["first"]))
        self.assertEqual((self.place.home / "settings").read_text(), "ours guard@1")

    def assertNew(self):
        self.assertEqual(self.place.version(), "2.2.24")
        self.assertIsNone(self.place.files("check", artifact=self.wanted["artifact"])["differs"])
        self.assertEqual(self.place.records()[1], ["first"])


class TheUpdate(Kit):
    def test_updates_and_keeps_the_records(self):
        self.place.max = 3
        seen, attempt = self.go()
        self.assertEqual(attempt["outcome"], "applied")
        self.assertNew()
        self.assertEqual((self.place.max, self.journal.read()["phase"], seen["alerts"]), (3, "watching", []))
        self.assertTrue(self.place.work.exists())      # the snapshot waits for a real record
        time.sleep(0.01)
        self.journal.write(**{**self.journal.read(), "at": int(time.time()) - 5})
        self.place.record("second")
        self.assertEqual(self.go()[1]["note"], "works")
        self.assertFalse(self.place.work.exists())
        self.assertEqual(self.place.records(), (9, ["first", "second"]))
        self.assertIsNone(self.journal.read())
        self.assertEqual(self.told, [])

    def test_a_record_of_the_same_second_before_the_update_is_not_a_new_one(self):
        self.go()
        at = self.journal.read()["at"]
        with sqlite3.connect(self.place.store / "-work" / "context.db") as db:
            db.execute("UPDATE events SET created_at=?", (int(at * 1000) - 1,))
        self.assertNotEqual((self.go()[1] or {}).get("note"), "works")
        self.assertTrue(self.place.work.exists())

    def test_switched_off_not_ready_or_outside_the_window_only_looks(self):
        for change in ({"mode": "observe"}, {"mode": "ask"}, {"window": "03:00-03:01"}):
            self.place.profile = {**self.place.profile, "mode": "auto", "window": "00:00-23:59", **change}
            self.assertIsNone(self.go(now=1_800_000_000)[1])
        self.place.profile = {**self.place.profile, "mode": "auto", "window": "00:00-23:59"}
        self.assertIsNone(self.go(ready=False)[1])
        self.assertEqual({s for s in self.place.steps if s != "check"}, set())
        self.assertOld()

    def test_a_release_without_the_print_of_the_files_changes_nothing(self):
        self.assertIsNone(self.go(artifact=None)[1])
        self.assertOld()

    def test_another_package_under_the_same_version_is_refused_before_the_pause(self):
        (self.place.home / "registry" / "context-mode" / "hook.mjs").write_text("// other\n")
        self.assertEqual(self.go()[1]["outcome"], "failed")
        self.assertNotIn("limit 0", self.place.steps)
        self.assertOld()
        self.place.steps.clear()
        self.assertIsNone(self.go()[1])                # this version is not tried again
        self.assertNotIn("stage", self.place.steps)
        self.assertEqual(len(self.told), 1)

    def test_no_network_is_not_a_failure_of_the_version(self):
        (self.place.home / "offline").write_text("")
        self.assertEqual(self.go()[1]["outcome"], "deferred")
        (self.place.home / "offline").unlink()
        self.assertEqual(self.go()[1]["outcome"], "applied")

    def test_a_version_that_leaves_no_record_goes_back(self):
        self.place.at_step["swap"] = lambda: (self.place.home / "broken").write_text("")
        self.assertEqual(self.go()[1]["outcome"], "failed")
        (self.place.home / "broken").unlink()
        self.assertOld()
        self.assertIsNone(self.place.max)
        self.place.record("after")
        self.assertEqual(self.place.records(), (6, ["first", "after"]))

    def test_another_updater_in_the_same_bb_keeps_this_one_away(self):
        self.place.rollout = True
        self.assertEqual(self.go()[1]["outcome"], "deferred")
        self.assertEqual({s for s in self.place.steps if s != "check"}, set())
        self.assertOld()

    def test_an_altered_hook_stops_the_update(self):
        self.place.hook_state = "altered"
        self.assertIsNone(self.go()[1])
        self.assertOld()

    def test_no_turn_since_the_update_is_not_silence(self):
        old = apply.last_turn
        self.addCleanup(setattr, apply, "last_turn", old)
        with sqlite3.connect(self.place.store / "-work" / "context.db") as db:
            db.execute("UPDATE events SET created_at=1000")
        apply.last_turn = lambda place, now: int(time.time() * 1000) - 5000
        self.go()
        self.told.clear()
        for _ in range(2):
            self.assertEqual(self.go()[0]["alerts"], [])
        self.assertEqual(self.place.version(), "2.2.24")

    def test_silence_under_turns_after_the_update_brings_the_old_one_back(self):
        self.go()
        self.journal.write(**{**self.journal.read(), "at": int(time.time()) + 10})
        old = apply.last_turn
        self.addCleanup(setattr, apply, "last_turn", old)
        apply.last_turn = lambda place, now: int(time.time() * 1000) + apply.SILENT_MS * 2
        self.assertEqual(self.go()[1]["note"], "returned")
        self.assertOld()
        self.assertIsNone(self.journal.read())


class HooksOfOthers(Kit):
    """The guard of the guest conversations lies in the same file: it runs before, during and after, or nothing changes."""

    GUARD = [["preToolUse", "guard"]]

    def test_setup_that_moves_the_guard_brings_everything_back(self):
        (self.place.home / "shifts").write_text("")
        self.assertEqual(self.go()[1]["outcome"], "failed")
        self.assertOld()
        self.assertEqual(self.place.hooks()["allowed"], self.GUARD)
        self.assertNotIn("lost", [k for k, v in self.state.items() if v])

    def test_the_same_when_only_the_permission_is_given_again(self):
        self.go()
        self.journal.clear()
        (self.place.home / "trusted").unlink()
        (self.place.home / "shifts").write_text("")
        self.assertEqual(self.go()[1]["outcome"], "failed")
        self.assertEqual(self.place.hooks()["allowed"], self.GUARD)
        self.assertIsNone(self.journal.read())
        self.assertFalse(self.place.work.exists())

    def test_nothing_is_tried_where_setup_would_rewrite_the_list(self):
        for state in ("absent", "altered", "unknown", "off"):
            self.place.hook_state = state
            self.go()
            self.assertEqual([s for s in self.place.steps if s != "check"], [], state)
        self.assertOld()

    def test_a_hook_switched_off_by_a_person_is_only_shown(self):
        self.go()
        self.journal.clear()
        self.told.clear()
        self.place.hook_state = "off"
        seen, attempt = self.go()
        self.assertEqual((seen["hooks"], seen["alerts"], attempt, self.told), ("off", [], None, []))

    def silent(self):
        old = apply.last_turn
        self.addCleanup(setattr, apply, "last_turn", old)
        apply.last_turn = lambda place, now: int(time.time() * 1000) + apply.SILENT_MS * 2

    def test_what_came_after_the_update_survives_the_return(self):
        self.go()
        (self.place.home / "settings").write_text("ours guard@1 newer@2")
        self.silent()
        self.assertEqual(self.go()[1]["note"], "returned")
        self.assertEqual(self.place.version(), "2.2.1")
        self.assertEqual((self.place.home / "settings").read_text(), "ours guard@1 newer@2")
        self.assertEqual(self.state["lost"], [])

    def test_a_guard_lost_in_the_return_is_said_at_once_and_until_it_is_back(self):
        self.go()
        self.silent()
        self.place.at_step["back"] = lambda: (self.place.home / "settings").write_text("guard@1 ours")
        self.go()
        text = "после возврата context-mode чужой хук перестал быть разрешён, проверьте защиту разговоров"
        self.assertIn(text, "\n".join(self.told))
        self.assertIn(text, self.go()[0]["alerts"])
        (self.place.home / "settings").write_text("ours guard@1")
        self.assertNotIn(text, self.go()[0]["alerts"])


    def test_one_of_two_records_of_the_same_guard_is_missed(self):
        account, project = ["preToolUse", "guard", "/home/hooks.json"], ["preToolUse", "guard", "/work/.codex/hooks.json"]
        self.assertEqual(apply.lost([account, project], {"allowed": [project]}), [account])
        self.assertEqual(apply.lost([account, account], {"allowed": [account]}), [account])
        self.assertEqual(apply.lost([account, project], {"allowed": [project, account]}), [])

    def broken(self, step):
        """A break after `step` of the replacement; what stands then."""
        self.place.at_step[step] = lambda: (_ for _ in ()).throw(Broken())
        with self.assertRaises(Broken):
            self.go()

    def test_a_guard_installed_after_a_break_survives_the_recovery(self):
        self.broken("probe")
        (self.place.home / "settings").write_text("ours guard@1 newer@2")
        apply.recover(self.place, self.journal, self.state)
        self.assertEqual((self.place.version(), self.place.max), ("2.2.1", None))
        self.assertEqual((self.place.home / "settings").read_text(), "ours guard@1 newer@2")
        self.assertEqual(self.state["lost"], [])

    def test_the_same_in_the_middle_of_giving_the_permission_again(self):
        self.go()
        self.journal.clear()
        (self.place.home / "trusted").unlink()
        self.broken("clean")
        self.assertEqual(self.journal.read()["phase"], "hooks")
        (self.place.home / "settings").write_text("ours guard@1 newer@2")
        apply.recover(self.place, self.journal, self.state)
        self.assertEqual((self.place.home / "settings").read_text(), "ours guard@1 newer@2")
        self.assertIsNone(self.journal.read())

    def test_a_silent_codex_never_costs_a_new_guard(self):
        for phase in ("replacing", "hooks"):
            for silent in ({1}, {2}, {1, 2}, {1, 2, 3}, {3}):
                self.place, self.journal, self.state, self.told = self.fresh()
                if phase == "hooks":
                    self.go()
                    self.journal.clear()
                    (self.place.home / "trusted").unlink()
                self.broken("probe" if phase == "replacing" else "clean")
                self.assertEqual(self.journal.read()["phase"], phase)
                (self.place.home / "settings").write_text("ours guard@1 newer@2")
                asked, answer = [], self.place.hooks

                def hooks():
                    asked.append(1)
                    return {"state": "unknown", "others": [], "allowed": []} if len(asked) in silent else answer()
                self.place.hooks = hooks
                apply.recover(self.place, self.journal, self.state)
                where = f"{phase}, silent {silent}"
                self.assertEqual((self.place.home / "settings").read_text(), "ours guard@1 newer@2", where)
                self.assertIsNone(self.place.max, where)
                if 2 in silent:   # the last look told nothing: it is said, not passed over
                    self.assertTrue(self.state["lost"], where)

    def test_a_guard_moved_right_before_a_break_is_put_back(self):
        self.broken("probe")
        (self.place.home / "settings").write_text("guard@1 ours")
        apply.recover(self.place, self.journal, self.state)
        self.assertOld()
        self.assertEqual(self.state["lost"], [])

    def test_a_guard_moved_and_a_new_one_are_not_overwritten_but_said(self):
        self.broken("probe")
        (self.place.home / "settings").write_text("guard@1 newer@1 ours")
        apply.recover(self.place, self.journal, self.state)
        self.assertEqual((self.place.home / "settings").read_text(), "guard@1 newer@1 ours")
        self.assertEqual(self.state["lost"], self.GUARD)


class Answers(Kit):
    """What the account's processes answer is not trusted: neither its form nor its words."""

    def test_a_wrong_form_ends_only_this_line(self):
        for answer in ('{"record": "soon"}', '[1]', '{"record": true}', '"x"', "null"):
            real = self.place.runner.run
            self.place.runner.run = lambda *a, timeout=None: subprocess.CompletedProcess(a, 0, answer, "")
            seen, attempt = apply.step(
                self.place, {"id": "context-mode", "state": "behind", "fact": "2.2.1", "release": "2.2.24"}, self.wanted, True,
                time.time(), self.state, self.journal, self.told.append)
            self.place.runner.run = real
            self.assertEqual((attempt["outcome"], seen["alerts"]), ("unseen", []), answer)

    def test_words_of_the_account_do_not_reach_the_owner(self):
        self.place.hooks = lambda: {"state": "trusted", "others": ["preToolUse: call-this-number.py"], "allowed": []}
        (self.place.home / "registry" / "context-mode" / "hook.mjs").write_text("// other\n")
        self.go()
        self.go()
        self.assertEqual(self.told, ["новый или изменённый хук ждёт разрешения\ncontext-mode 2.2.24 не встал, работает прежний"])

    def test_the_form_of_what_codex_lists(self):
        place = self.place
        ours = apply.HOOK.format(node=os.path.realpath(place.node), package=os.path.realpath(place.package))
        good = [{"eventName": e, "command": ours, "trustStatus": "trusted", "enabled": True, "sourcePath": "/h"} for e in apply.EVENTS]
        guard = {"eventName": "preToolUse", "command": "python3 /x/guard.py", "trustStatus": "trusted", "enabled": True,
                 "sourcePath": "/home/hooks.json"}

        def state(listed):
            place.runner.run = lambda *a, timeout=None: subprocess.CompletedProcess(a, 0, json.dumps(listed), "")
            return apply.Installation.hooks(place)
        self.assertEqual(state(good + [guard]), {"state": "trusted", "others": [], "allowed": [["preToolUse", guard["command"], "/home/hooks.json"]]})
        self.assertEqual(state([{**good[0], "enabled": False}, *good[1:]])["state"], "off")
        self.assertEqual(state([{**good[0], "trustStatus": "untrusted"}, *good[1:]])["state"], "waiting")
        self.assertEqual(state([{**good[0], "command": ours + " --more", "trustStatus": "modified"}, *good[1:]])["state"], "altered")
        self.assertEqual(state([{**h, "command": ours.replace("/node", "/other")} for h in good])["state"], "absent")
        self.assertEqual(state([{**guard, "trustStatus": "modified"}, *good])["allowed"], [])
        for wrong in ({}, [1], [{"eventName": "x"}], None):
            self.assertIn(state(wrong)["state"], ("unknown", "absent"))


class Installer(unittest.TestCase):
    """`setup.py` takes the lock of its account; the executor takes the same one and the server's busyLocks."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        real, installation_lock.FOLDER = installation_lock.FOLDER, self.folder
        self.addCleanup(setattr, installation_lock, "FOLDER", real)
        self.uid = os.getuid()

    def ours(self, *paths, uid=None):
        with observe._installer_waits(paths, self.uid if uid is None else uid) as ours:
            return ours

    def test_the_executor_leaves_the_line_while_setup_runs(self):
        with installation_lock.installer():
            self.assertFalse(self.ours())
            with installation_lock.installer():     # what setup.py starts does not wait for it
                pass
            self.assertFalse(self.ours())
        self.assertTrue(self.ours())
        self.assertNotIn(installation_lock.MARK, os.environ)

    def test_setup_waits_for_the_executor_and_then_says_so(self):
        with observe._installer_waits([], self.uid) as ours:
            self.assertTrue(ours)
            with self.assertRaises(SystemExit):
                with installation_lock.installer(wait=0):
                    self.fail("both at once")
        with installation_lock.installer(wait=0):
            pass

    def test_another_account_is_not_held_up(self):
        if self.uid:
            self.skipTest("needs root")
        with installation_lock.installer():
            self.assertTrue(self.ours(uid=65534))
        self.assertEqual((self.folder / "vallis-installation-65534.lock").stat().st_uid, 65534)

    def test_a_lock_that_cannot_be_opened_is_not_ours(self):
        self.assertFalse(self.ours(str(self.folder / "none" / "x.lock")))
        self.assertTrue(self.ours(str(self.folder / "x.lock")))
        name = self.folder / f"vallis-installation-{self.uid}.lock"
        name.unlink()
        name.symlink_to("/etc/passwd")
        self.assertFalse(self.ours())
        name.unlink()
        os.mkfifo(name)
        self.assertFalse(self.ours())
        with self.assertRaisesRegex(SystemExit, str(name)):   # a line for a person, not a trace
            with installation_lock.installer():
                pass

    def test_setup_really_takes_it(self):
        root = Path(__file__).resolve().parent.parent
        code = ("import sys, os; sys.path.insert(0, sys.argv.pop(1)); import setup; from pathlib import Path\n"
                "from updates import installation_lock as l, observe; l.FOLDER = Path(sys.argv.pop(1))\n"
                "def inside():\n"
                "    with observe._installer_waits([], os.getuid()) as ours: print('free' if ours else 'held')\n"
                "setup._main = inside; setup.main()")
        for args, seen in ((["guest-guard"], "held"), (["tools", "install"], "held"), (["tools", "status"], "free")):
            done = subprocess.run(["python3", "-B", "-c", code, str(root), str(self.folder), *args], text=True, capture_output=True)
            self.assertEqual(done.stdout.strip(), seen, done.stderr)


class Turns(Kit):
    def test_a_running_turn_puts_it_off(self):
        self.place.turns = ["t"]
        self.assertEqual(self.go()[1]["outcome"], "deferred")
        self.assertNotIn("limit 0", self.place.steps)
        self.assertOld()

    def test_a_turn_right_before_the_replacement_puts_it_off(self):
        for moment in ("limit 0", "snapshot"):
            self.place.at_step[moment] = lambda: self.place.turns.append("t")
            self.assertEqual(self.go()[1]["outcome"], "deferred", moment)
            self.assertNotIn("swap", self.place.steps)
            self.assertIsNone(self.place.max)
            self.assertIsNone(self.journal.read())
            self.assertOld()
            self.place.turns.clear()
        self.assertEqual(self.go()[1]["outcome"], "applied")

    def test_a_record_during_the_snapshot_puts_it_off(self):
        real = Place.files

        def files(place, action, **more):
            answer = real(place, action, **more)
            if action == "snapshot":
                time.sleep(0.01)
                place.record("late")
            return answer
        Place.files = files
        self.addCleanup(setattr, Place, "files", real)
        self.assertEqual(self.go()[1]["outcome"], "deferred")
        self.assertEqual(self.place.records(), (6, ["first", "late"]))

    def test_new_work_is_held_for_the_whole_replacement_and_then_let_go(self):
        seen = {}
        for step in ("snapshot", "swap", "probe"):
            self.place.at_step[step] = lambda step=step: seen.update({step: self.place.max})
        self.go()
        self.assertEqual(seen, {"snapshot": 0, "swap": 0, "probe": 0})
        self.assertIsNone(self.place.max)

    def test_a_pause_of_the_owner_is_left_alone(self):
        self.place.max = 0
        self.assertEqual(self.go()[1]["outcome"], "deferred")
        self.assertEqual(self.place.max, 0)
        self.assertOld()


class Breaks(Kit):
    """The server goes down at every step, before it, after it and in the middle; also once more during the return."""

    def whole(self, where):
        self.assertIsNone(self.place.max, where)
        self.assertIn((self.journal.read() or {"phase": None})["phase"], (None, "watching"), where)
        with self.subTest(where):
            self.assertOld() if self.place.version() == "2.2.1" else self.assertNew()
            self.place.record("after")
            self.assertEqual(self.place.records()[1][-1], "after")

    def count(self):
        self.go()
        return len(self.place.steps)

    def test_every_step(self):
        ends = set()
        for half in (False, True):
            for stop in range(1, self.count() + 1):
                self.place, self.journal, self.state, self.told = self.fresh()
                self.place.stop, self.place.half = stop, half
                try:
                    self.go()
                except Broken:
                    pass
                where = f"{'in or after' if half else 'before'} {self.place.steps[-1]} ({stop})"
                self.place.stop = None
                apply.recover(self.place, self.journal, self.state)
                self.whole(where)
                ends.add(self.place.version())
        self.assertEqual(ends, {"2.2.1", "2.2.24"})

    def test_the_return_is_broken_off_too(self):
        for half in (False, True):
            for second in range(1, 6):
                self.place, self.journal, self.state, self.told = self.fresh()
                self.place.at_step["probe"] = self.down
                with self.assertRaises(Broken):
                    self.go()
                self.place.stop, self.place.half = len(self.place.steps) + second, half
                try:
                    apply.recover(self.place, self.journal, self.state)
                except Broken:
                    pass
                self.place.stop = None
                apply.recover(self.place, self.journal, self.state)
                self.whole(f"second {second}, half {half}")
                self.assertOld_version()

    def assertOld_version(self):
        self.assertEqual(self.place.version(), "2.2.1")

    def down(self):
        raise Broken


class OnlyThisLine(unittest.TestCase):
    def test_another_line_of_a_signed_release_changes_nothing(self):
        self.assertEqual(apply.SELF_APPLY, ("context-mode",))
        row, wanted = {"state": "behind"}, {"version": "9.9.9", "artifact": "sha256:" + "a" * 64}
        profile = {"mode": "auto", "window": "00:00-23:59", "timezone": "UTC"}
        self.assertIsNone(apply.why_not("context-mode", profile, row, wanted, True, 0, {}))
        for name in ("codex-cli", "bb-app", "platform", "context-mode-2"):
            self.assertEqual(apply.why_not(name, profile, row, wanted, True, 0, {}), "not in the list of what changes itself")

    def test_the_pass_hands_over_only_this_line(self):
        called = []
        real, apply.step = apply.step, lambda *a, **k: (called.append(a[1]["id"]), ({"alerts": []}, None))[1]
        self.addCleanup(setattr, apply, "step", real)
        release = {"components": {n: {"version": "9.9.9", "artifact": "sha256:" + "a" * 64} for n in ("codex-cli", "context-mode")}}
        profile = {"id": "i", "name": "kit", "account": pwd.getpwuid(os.getuid()).pw_name, "mode": "auto"}
        with tempfile.TemporaryDirectory() as folder:
            for ids in (["codex-cli"], ["codex-cli", "context-mode"]):
                report = {"ready": {"ok": True}, "components": [{"id": i, "state": "behind", "fact": "1.0.0"} for i in ids]}
                observe._context_mode(profile, report, (None, release, {}, None), 0, {}, Path(folder))
        self.assertEqual(called, ["context-mode"])


class Alerts(Kit):
    def test_each_reason_once_and_again_only_after_it_closed(self):
        self.go()
        self.place.hook_state = "altered"
        for _ in range(3):
            self.go()
        self.assertEqual(self.told, ["хук context-mode изменён, сам не принят"])
        self.place.hook_state = None
        self.go()
        self.place.hook_state = "altered"
        self.go()
        self.assertEqual(len(self.told), 2)

    def test_a_message_that_did_not_leave_is_sent_again(self):
        self.place.hook_state = "altered"
        self.go(sends=False)
        self.go()
        self.assertEqual(len(self.told), 1)

    def test_trust_taken_away_is_returned_and_said_once(self):
        self.go()
        self.journal.clear()
        (self.place.home / "trusted").unlink()
        for _ in range(3):
            seen, _ = self.go()
        self.assertEqual((seen["hooks"], self.told), ("trusted", ["доверие к хукам context-mode снималось, возвращено"]))

    def test_trust_is_not_returned_to_changed_files(self):
        self.go()
        self.journal.clear()
        (self.place.home / "trusted").unlink()
        (self.place.package / "hook.mjs").write_text("// other\n")
        for _ in range(3):
            seen, _ = self.go()
        self.assertEqual((seen["hooks"], seen["files"], len(self.told)), ("waiting", "altered", 1))

    def test_behind_for_a_day(self):
        self.place.profile["mode"] = "observe"
        now = time.time()
        self.go(now=now)
        self.assertEqual(self.told, [])
        self.go(now=now + 90000)
        self.go(now=now + 95000)
        self.assertEqual(len(self.told), 1)


    def test_what_cannot_be_looked_at_is_in_the_report_and_not_a_message(self):
        shutil.move(self.place.package, self.place.base / "elsewhere")
        self.place.version = lambda: "2.2.1"
        seen, attempt = self.go()
        self.assertEqual((attempt["outcome"], self.told, seen["alerts"]), ("unseen", [], []))
        self.assertIn("not in ", attempt["note"])


class Center(unittest.TestCase):
    def report(self, **watch):
        row = {"id": "context-mode", "kind": "npm", "state": "match", "fact": "2.2.24", "release": "2.2.24", "watch": watch}
        return {"components": [row], "platform": "0.4.64", "release": 3, "at": 7200, "name": "kit", "organization": "org",
                "received": 0, "attempt": None}

    def test_the_summary_names_the_reason_and_the_detail_the_hooks(self):
        report = self.report(hooks="waiting", record=3_600_000, alerts=["хуки context-mode ждут разрешения"])
        self.assertEqual(summary.state_of({"id": "i"}, {"i": {"installation": report}}, 60),
                         ("not-ready", "хуки context-mode ждут разрешения"))
        self.assertIn("хуки ждут разрешения, запись 60 мин назад", summary.detail(report))

    def test_the_release_of_the_stand_names_the_files(self):
        artifact = "sha256:" + "b" * 64
        release = zero_release(self.report(files="own-list", artifact=artifact), 1, 0)
        self.assertEqual(channel.check_release(release)["components"]["context-mode"], {"version": "2.2.24", "artifact": artifact})
        with self.assertRaises(ValueError):
            zero_release(self.report(files="altered", artifact=artifact), 1, 0)


if __name__ == "__main__":
    unittest.main()
