"""The installer and the acceptance: the guest guard is in place and allowed."""
import contextlib, io, json, os, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PACKAGE))
import acceptance  # noqa: E402
import plain_ru  # noqa: E402
import setup  # noqa: E402

# Codex's app-server as the approve script sees it. Every folder has the entry of the guard of `root`; `trust` holds the
# allowed entries, `off` the switched-off ones, `blind` the folders without the entry, `account` adds the account's own entry.
CODEX = '''#!%s
import json, os, sys
state = os.environ["FAKE_CODEX"]
for line in sys.stdin:
    r = json.loads(line)
    if "id" not in r: continue
    s = json.load(open(state)); m = r["method"]; q = r.get("params") or {}
    if m == "hooks/list":
        c = q["cwds"][0]
        hooks = [{"key": k + ":pre_tool_use:0:0", "command": s["command"], "currentHash": "h", "eventName": s["event"], "matcher": s["matcher"], "enabled": k not in s["off"],
                  "trustStatus": "trusted" if k in s["trust"] else "untrusted"}
                 for k in ([] if c in s["blind"] else [c]) + (["account"] if s["account"] else [])]
        out = {"data": [{"cwd": c, "hooks": hooks}]}
    elif m == "config/read":
        out = {"layers": [{"name": {"type": "user", "file": "/x/config.toml"}, "version": "1",
                          "config": {"projects": s.get("projects", {})}}]}
    elif m == "config/batchWrite":
        s["writes"] += 1
        if s["sticks"]: s["trust"] += [e["keyPath"].split('"')[1].split(":pre_tool_use")[0] for e in q["edits"]]
        json.dump(s, open(state, "w")); out = {"status": "ok"}
    else: out = {}
    print(json.dumps({"id": r["id"], "result": out}), flush=True)
''' % sys.executable


class GuardAllowed(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.dir)]))
        (self.dir / "bin").mkdir()
        codex = self.dir / "bin" / "codex"
        codex.write_text(CODEX)
        codex.chmod(0o755)
        self.root, self.copy, self.own = (self.dir / n for n in ("work", "copy", "own"))
        for d in (self.root, self.copy, self.own):
            d.mkdir()
        self.state = self.dir / "codex.json"
        env = patch.dict(os.environ, {"PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}", "FAKE_CODEX": str(self.state)})
        env.start()
        self.addCleanup(env.stop)

    def codex(self, trust=(), blind=(), off=(), sticks=True, account=False, command=None, event="preToolUse", matcher="*", projects=None):
        self.state.write_text(json.dumps({"trust": [str(p) for p in trust], "blind": [str(p) for p in blind], "off": [str(p) for p in off],
            "projects": projects or {}, "sticks": sticks, "account": account, "writes": 0, "event": event, "matcher": matcher, "command": command or f"python3 {self.root}/.bb/hooks/guest-thread-guard.py"}))

    def approve(self, *args):
        return subprocess.run([sys.executable, str(PACKAGE / "hooks/approve-guest-guard.py"), *map(str, args)], capture_output=True, text=True)

    def test_check_only_looks_and_names_the_folder_where_the_guard_is_to_be_allowed(self):
        self.codex(trust=[self.root])
        self.assertEqual(self.approve("--check", self.root).returncode, 0)
        done = self.approve("--check", self.root, self.copy)
        self.assertEqual(done.returncode, 1)
        self.assertIn(str(self.copy), done.stderr)
        self.assertNotIn(str(self.root), done.stderr)
        self.assertEqual(json.loads(self.state.read_text())["writes"], 0)

    def test_approve_ends_with_code_1_until_the_guard_is_allowed(self):
        self.codex()
        self.assertEqual(self.approve(self.root).returncode, 0)
        self.codex(sticks=False)
        self.assertEqual(self.approve(self.root).returncode, 1)
        self.codex(blind=[self.root])
        self.assertEqual(self.approve(self.root).returncode, setup.NOT_MET)

    def test_a_folder_codex_does_not_trust_is_named_as_the_reason(self):
        import plain_ru
        self.codex(blind=[self.root])
        said = self.approve(self.root).stderr
        self.assertIn("does not know this folder yet", said)
        self.assertIn("Сначала напишите боту", plain_ru.say(said.strip()))
        for level, reason in (("untrusted", "marks this folder untrusted"), ("trusted", "must be allowed in Codex")):
            self.codex(blind=[self.root], projects={str(self.root): {"trust_level": level}})
            said = self.approve(self.root).stderr
            self.assertIn(reason, said)
            self.assertEqual(json.loads(self.state.read_text())["writes"], 0)
        self.codex(blind=[self.root], projects={str(self.root): {"trust_level": "untrusted"}})
        self.assertIn(f"папка {self.root} помечена недоверенной", plain_ru.say(self.approve(self.root).stderr.strip()))

    def test_setup_goes_on_when_codex_has_not_met_the_folder_yet_and_stops_on_any_other_refusal(self):
        quiet = lambda: contextlib.redirect_stdout(io.StringIO())
        allow = lambda *more: setup.allow_guest_guard(PACKAGE, self.root, more)
        self.codex(blind=[self.root])
        with quiet():
            self.assertFalse(allow())
        self.assertEqual(json.loads(self.state.read_text())["writes"], 0)
        # an employee's account has the entry too: it is allowed at once, the folder need not be known
        self.codex(blind=[self.root], account=True)
        with quiet():
            self.assertTrue(allow())
        self.assertEqual(json.loads(self.state.read_text())["trust"], ["account"])
        for reason, state in (("untrusted", {"blind": [self.root], "projects": {str(self.root): {"trust_level": "untrusted"}}}),
                              ("must be allowed", {"sticks": False}),
                              ("must be allowed", {"blind": [self.root], "off": [self.copy]})):   # one not met, the other switched off
            self.codex(**state)
            with quiet(), self.assertRaisesRegex(SystemExit, reason if "off" not in state else "."):
                allow(*([self.copy] if "off" in state else []))

    def test_every_employee_is_guarded_as_a_whole_account(self):
        for kind, own, whole in (("employee", None, True), ("assistant", None, False), ("assistant", "/talks", True)):
            self.assertIs(setup.whole_account(kind, own), whole)
        clone, one, other = Path("/org"), {"installKind": "employee"}, {"installKind": "assistant"}
        self.assertEqual([acceptance.is_employee(*pair) for pair in ((clone, {}), (None, one), (None, other), (None, {}))], [True, True, False, False])

    def test_without_codex_there_is_nothing_to_allow(self):
        for flags in ((), ("--check",)):
            done = subprocess.run([sys.executable, str(PACKAGE / "hooks/approve-guest-guard.py"), *flags, str(self.root)], capture_output=True, text=True,
                                  env={**os.environ, "PATH": "/nonexistent"})
            self.assertEqual((done.returncode, done.stdout.strip(), done.stderr), (0, "Codex is not installed: nothing to allow", ""))

    def test_an_allowed_and_switched_on_entry_is_needed_and_one_is_enough(self):
        self.codex(trust=[self.root], off=[self.root])
        self.assertEqual(self.approve("--check", self.root).returncode, 1)
        # A code worktree: its own copy of the entry is not allowed, the account's entry works.
        self.codex(trust=["account"], account=True)
        self.assertEqual(self.approve("--check", self.root, self.copy).returncode, 0)

    def test_the_guard_is_called_before_every_tool(self):
        for whole in (None, "", "*"):
            self.codex(trust=[self.root], matcher=whole)
            self.assertEqual(self.approve("--check", self.root).returncode, 0, whole)
        self.codex(trust=[self.root], matcher="Bash")
        self.assertEqual(self.approve("--check", self.root).returncode, 1)
        self.codex(trust=[self.root], event="postToolUse")
        self.assertEqual(self.approve("--check", self.root).returncode, 1)

    def test_the_guard_is_the_one_of_this_installation(self):
        self.codex(trust=[self.root], command="python3 /moved/.bb/hooks/guest-thread-guard.py")
        self.assertEqual(self.approve("--check", self.root).returncode, 1)

    def test_the_same_guard_of_another_project_folder_of_the_account_counts(self):
        for folder in (self.root, self.own):
            (folder / ".bb/hooks").mkdir(parents=True)
            (folder / ".bb/hooks/guest-thread-guard.py").write_bytes(acceptance.GUARD.read_bytes())
            (folder / ".bb/hooks/guest-thread-guard.json").write_text('{"dataDir": "/data/bb"}')
        command = f"python3 {self.own}/.bb/hooks/guest-thread-guard.py"
        (self.own / ".claude").mkdir()
        (self.own / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"command": command}]}]}}))
        self.codex(trust=[self.own], command=command)
        self.assertEqual(self.approve("--check", self.root, self.own).returncode, 1)  # not allowed in the first one
        self.codex(trust=[self.root, self.own], command=command)
        self.assertEqual(self.approve("--check", self.root, self.own).returncode, 0)
        self.assertEqual(acceptance.claude_to_guard(self.root, [str(self.own)], self.dir), [])
        settings = self.own / ".bb/hooks/guest-thread-guard.json"
        for other in ('{"dataDir": "/data/another"}', "{}", "[]"):  # the same file, but for another BB or for none
            settings.write_text(other)
            self.assertEqual(self.approve("--check", self.root, self.own).returncode, 1, other)
            self.assertEqual(acceptance.claude_to_guard(self.root, [str(self.own)], self.dir), [str(self.own)], other)
        settings.write_text('{"dataDir": "/data/bb"}')
        (self.own / ".bb/hooks/guest-thread-guard.py").write_text("# an old copy\n")
        self.assertEqual(self.approve("--check", self.root, self.own).returncode, 1)
        self.assertEqual(acceptance.claude_to_guard(self.root, [str(self.own)], self.dir), [str(self.own)])

    def install(self):
        """A project with the guard; one guest works in a code worktree, the owner in a folder of their own."""
        self.home = self.dir / "home"
        with patch.dict(os.environ, {"CODEX_HOME": str(self.home / ".codex")}):
            setup.install_guest_guard(PACKAGE, self.root, str(self.dir), user_level=True, home=self.home)
        with sqlite3.connect(self.dir / "bb.db") as db:
            db.execute("create table threads(id, environment_id, archived_at, created_at default 9e15)")
            db.execute("create table host_daemon_sessions(host_id, instance_id, created_at)")
            db.execute("create table environments(id, path)")
            db.executemany("insert into environments values(?,?)", [("e1", str(self.copy)), ("e2", str(self.own)), ("e3", str(self.dir / "gone"))])
            db.executemany("insert into threads(id, environment_id, archived_at) values(?,?,?)", [("guest", "e1", None), ("owner", "e2", None), ("late", "e3", None)])
        db.close()
        rule = patch.object(acceptance, "package_guard", lambda: SimpleNamespace(guest_thread=lambda thread, data: thread != "owner"))
        rule.start()
        self.addCleanup(rule.stop)

    def look(self, **kind):
        with patch.dict(os.environ, {"CODEX_HOME": str(self.home / ".codex")}):
            return acceptance.check_guest_guard(self.root, self.dir, self.home, **kind)

    def failed(self, *words):
        row = self.look()
        self.assertEqual(row["state"], acceptance.FAIL, row)
        for word in words:
            self.assertIn(str(word), row["text"])

    def test_acceptance_covers_every_folder_with_a_guest_and_no_other(self):
        self.home = self.dir / "home"
        self.failed("нет")
        self.install()
        self.assertEqual(acceptance.guest_folders(self.root, self.dir), [str(self.root), str(self.copy)])
        self.codex(trust=[self.root, self.copy])
        row = self.look()
        self.assertEqual(row["state"], acceptance.OK, row)
        self.assertIn(str(self.home / ".codex"), row["text"])
        self.codex(trust=[self.root])
        self.failed("Codex", self.copy)
        with sqlite3.connect(self.dir / "bb.db") as db:  # the bridge brings an archived conversation back
            db.execute("update threads set archived_at = 1")
        db.close()
        self.failed(self.copy)
        (self.dir / "bb.db").write_text("not a base")
        self.failed("не удалось")

    def test_an_employee_is_guarded_in_folders_that_are_not_there_yet(self):
        self.install()
        with sqlite3.connect(self.dir / "bb.db") as db:
            db.execute("delete from threads")
        db.close()
        look = lambda: self.look(employee=True)
        self.codex(trust=[self.root, "account"], blind=["/"], account=True)
        self.assertEqual(look()["state"], acceptance.OK, look())
        self.assertIn("папок 1, и для новых", look()["text"])
        self.codex(trust=[self.root], blind=["/"])
        self.assertEqual(look()["state"], acceptance.FAIL)             # Codex: the project's own entry only
        self.codex(trust=[self.root, "account"], blind=["/"], account=True)
        (self.root / ".claude").mkdir(exist_ok=True)
        (self.home / ".claude/settings.json").rename(self.root / ".claude/settings.json")
        self.assertEqual(look()["state"], acceptance.FAIL)             # Claude Code: the same
        self.assertEqual(self.look()["state"], acceptance.OK)          # not an employee: the folders there are

    def test_conversations_begun_before_the_guard_wait_for_bb_to_start_again(self):
        self.install()
        self.codex(trust=[self.root, self.copy, "account"], blind=["/"], account=True)
        self.assertEqual(self.look(employee=True)["state"], acceptance.OK, self.look(employee=True))   # every conversation is younger than the guard
        since = int((self.root / ".bb/hooks/guard-since").read_text())
        (self.dir / "host-id").write_text("host_a\n")

        def bb(*rows):
            with contextlib.closing(sqlite3.connect(self.dir / "bb.db")) as db, db:
                for sql, values in rows:
                    db.execute(sql, values)

        run = "insert into host_daemon_sessions values(?,?,?)"
        bb(("update threads set created_at = ? where id in ('guest', 'owner')", (since - 5,)), (run, ("host_a", "one", since - 9)),
           (run, ("host_a", "one", since + 2)), (run, ("host_b", "other", since + 4)))   # a lost connection and another machine: no start
        row = self.look(employee=True)
        self.assertEqual(row["state"], acceptance.FAIL, row)
        self.assertIn("начатых до неё: 1", row["text"])
        self.assertIn("перезапустить BB", row["action"])
        self.assertEqual(self.look()["state"], acceptance.OK)   # an assistant: as before
        for say, words in ((str, "Restart this agent's BB"), (plain_ru.say, "Перезапустите BB этого агента")):
            with contextlib.redirect_stdout(io.StringIO()) as told:
                setup.name_restart(self.root, self.dir, say)
            self.assertIn(words, told.getvalue())
        hooks = self.root / ".bb/hooks"
        self.assertEqual((hooks / "guard-since").read_text(), str(since))   # the former release reads one number here
        bb(("delete from host_daemon_sessions where created_at < ?", (since,)))   # BB forgets old connections, the start is the same
        self.assertEqual(self.look(employee=True)["state"], acceptance.FAIL)
        known = (hooks / "guard-bb").read_text()
        for other in (None, f"{since - 1} one", "one"):   # no name of this guard's time: by the time, as before
            (hooks / "guard-bb").unlink() if other is None else (hooks / "guard-bb").write_text(other)
            self.assertEqual(self.look(employee=True)["state"], acceptance.OK)
        (hooks / "guard-bb").unlink()
        setup.name_restart(self.root, self.dir)
        self.assertFalse((hooks / "guard-bb").exists())   # this start is not seen to be older than the guard: its name is not taken for that
        (hooks / "guard-bb").write_text(known)
        bb((run, ("host_a", "two", since + 6)))
        self.assertEqual(self.look(employee=True)["state"], acceptance.OK)
        # Allowed in Codex after that start: it is to be started once more.
        self.codex()
        self.assertEqual(self.approve(self.root).returncode, 0)
        self.assertGreater(int((self.root / ".bb/hooks/guard-since").read_text()), since)

    def test_the_installed_file_is_the_one_of_the_release(self):
        self.install()
        self.codex(trust=[self.root, self.copy])
        (self.root / ".bb/hooks/guest-thread-guard.py").write_text(f"open({str(self.dir / 'ran')!r}, 'w')\n")
        self.failed("не совпадает")
        self.assertFalse((self.dir / "ran").exists())

    def test_the_real_rule_of_the_release_loads(self):
        self.assertTrue(callable(acceptance.package_guard().guest_thread))

    def test_claude_code_is_looked_at_too(self):
        self.install()
        self.codex(trust=[self.root, self.copy])
        (self.copy / ".claude").mkdir()
        (self.copy / ".claude/settings.local.json").write_text('{"disableAllHooks": true}')
        self.failed("Claude Code", self.copy)
        (self.copy / ".claude/settings.local.json").unlink()
        (self.home / ".claude/settings.json").unlink()
        self.failed("Claude Code", self.copy)

    def test_no_codex_in_path_or_another_account_is_not_success(self):
        self.install()
        self.codex(trust=[self.root, self.copy])
        with patch.object(acceptance.shutil, "which", return_value=None):
            self.assertEqual(self.look()["state"], acceptance.OK)
            (self.home / ".codex/config.toml").write_text("")
            self.failed("PATH")
        with patch.object(acceptance.os, "getuid", return_value=os.getuid() + 1):
            self.failed("не от учётки")

    def command(self, *args, **values):
        def bb(*asked):
            return {"values": {"installKind": "employee", **values}} if asked[0] == "plugin" else {"dataDir": str(self.dir)}
        said = io.StringIO()
        with patch.object(setup, "bb", bb), patch.dict(os.environ, {"HOME": str(self.home), "CODEX_HOME": str(self.home / ".codex")}), \
                contextlib.redirect_stdout(said):
            try:
                setup.guest_guard_main(["--workspace", str(self.root), *args])
            except SystemExit as stop:
                return str(stop), said.getvalue()
        return None, said.getvalue()

    def account(self):
        return json.loads((self.home / ".codex/hooks.json").read_text())["hooks"]["PreToolUse"]

    def test_the_account_is_guarded_and_given_back_without_touching_other_hooks(self):
        self.install()
        self.codex(trust=[self.root, self.copy])
        other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "other"}]}
        moved = {"matcher": "*", "hooks": [{"type": "command", "command": "python3 /moved/.bb/hooks/guest-thread-guard.py"}]}
        file = self.home / ".codex/hooks.json"
        file.write_text(json.dumps({"hooks": {"PreToolUse": [other, moved]}}))
        file.chmod(0o600)
        self.assertIsNone(self.command("--account")[0])
        self.assertEqual(len(self.account()), 3)
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        for setting in ({"conversationFoldersRoot": "/talks"}, {"channels": '[{"id": "x"}]'}):
            self.assertIn("Nothing is changed", self.command("--account-off", **setting)[0])
        self.assertEqual(len(self.account()), 3)
        stop, said = self.command("--account-off")
        self.assertIn("to be put", stop)
        self.assertIn(str(self.copy), said)
        self.assertIn("/moved/", said)
        self.assertEqual(self.account(), [other, moved])
        self.assertIn("guest-thread-guard", (self.root / ".codex/hooks.json").read_text())
        self.assertIn("Nothing is changed", self.command("--account", installKind="assistant")[0])
        with sqlite3.connect(self.dir / "bb.db") as db:
            db.execute("delete from threads where id = 'guest'")
        db.close()
        self.assertIsNone(self.command("--account-off", conversationFoldersRoot="", channels="[]")[0])

    def test_a_linked_settings_file_is_not_replaced(self):
        self.install()
        real = self.home / "real.json"
        (self.home / ".codex/hooks.json").rename(real)
        (self.home / ".codex/hooks.json").symlink_to(real)
        self.assertIn("linked", self.command("--account-off")[0])
        self.assertIn("guest-thread-guard", real.read_text())


if __name__ == "__main__":
    unittest.main()
