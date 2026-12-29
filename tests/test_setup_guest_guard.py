"""setup.py installs the guest thread guard for Codex and Claude Code once, without duplicates."""
import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from setup import install_guest_guard  # noqa: E402


class SetupGuard(unittest.TestCase):
    def test_install_is_idempotent_and_keeps_other_settings(self):
        package = Path(__file__).resolve().parent.parent
        root = Path(tempfile.mkdtemp())
        (root / ".claude").mkdir()
        (root / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
        target = install_guest_guard(package, root, "/data/bb")
        install_guest_guard(package, root, "/data/bb")
        self.assertEqual(json.loads(target.with_name("guest-thread-guard.json").read_text())["dataDir"], "/data/bb")
        self.assertTrue(target.is_file())
        claude = json.loads((root / ".claude" / "settings.json").read_text())
        codex = json.loads((root / ".codex" / "hooks.json").read_text())
        self.assertEqual(claude["permissions"], {"allow": ["Bash(ls)"]})
        for data in (claude, codex):
            groups = data["hooks"]["PreToolUse"]
            self.assertEqual(len(groups), 1)
            self.assertIn(str(target), groups[0]["hooks"][0]["command"])

    def test_a_rerun_keeps_the_limits_set_next_to_the_guard(self):
        package = Path(__file__).resolve().parent.parent
        root = Path(tempfile.mkdtemp())
        target = install_guest_guard(package, root, "/data/bb")
        settings = target.with_name("guest-thread-guard.json")
        settings.write_text(json.dumps({"dataDir": "/data/bb", "maxSchedules": 20, "guestSchedules": False}))
        install_guest_guard(package, root, "/data/bb-moved")
        self.assertEqual(json.loads(settings.read_text()),
                         {"dataDir": "/data/bb-moved", "maxSchedules": 20, "guestSchedules": False})
        settings.write_text("{broken")
        with self.assertRaises(SystemExit):
            install_guest_guard(package, root, "/data/bb")


    def test_installer_persists_my_telegram_socket_for_hooks_without_environment(self):
        import os
        from unittest.mock import patch

        package = Path(__file__).resolve().parents[1]
        socket = "/run/example-tg/custom.sock"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.dict(os.environ, {"VALLIS_TG_SOCKET": socket}):
                target = install_guest_guard(package, root, "/data/bb")
            with patch.dict(os.environ, {"VALLIS_TG_SOCKET": ""}):
                install_guest_guard(package, root, "/data/bb")
            self.assertEqual(json.loads(target.with_name("guest-thread-guard.json").read_text())["telegramSocket"], socket)


if __name__ == "__main__":
    unittest.main()


class ConversationFolders(unittest.TestCase):
    """С76: the guard knows the owner's folder and reaches conversation folders through the account's settings."""

    def test_private_folder_and_account_level_hooks(self):
        import os
        from unittest.mock import patch
        from setup import conversation_folders
        package = Path(__file__).resolve().parent.parent
        home = Path(tempfile.mkdtemp())
        clone = Path(tempfile.mkdtemp())
        root = clone / "employees" / "alpha"
        root.mkdir(parents=True)
        (root / "AGENTS.md").write_text("# role\n")
        folders, rules, allow = conversation_folders("employee", root, clone, home)
        self.assertEqual(folders, home / "conversations")
        self.assertEqual(rules, root / "AGENTS.md")
        self.assertIn(clone / "shared", allow)
        self.assertIn(root / ".mcp.json", allow)
        self.assertNotIn(root / "local", allow)
        assistant = Path(tempfile.mkdtemp()) / "personal-assistant"
        self.assertEqual(conversation_folders("assistant", assistant, None, home)[0],
                         assistant.parent / "personal-assistant-conversations")
        self.assertIsNone(conversation_folders("assistant", assistant, None, home)[1])
        with patch.dict(os.environ, {"CODEX_HOME": ""}):
            target = install_guest_guard(package, root, "/data/bb", (root, allow), user_level=True, home=home)
            install_guest_guard(package, root, "/data/bb", (root, allow), user_level=True, home=home)
        settings = json.loads(target.with_name("guest-thread-guard.json").read_text())
        self.assertEqual(settings["privateRoot"], str(root))
        self.assertIn(str(root / "AGENTS.md"), settings["privateAllow"])
        for config in (home / ".codex" / "hooks.json", home / ".claude" / "settings.json",
                       root / ".codex" / "hooks.json", root / ".claude" / "settings.json"):
            groups = json.loads(config.read_text())["hooks"]["PreToolUse"]
            self.assertEqual(len(groups), 1, config)
            self.assertIn(str(target), groups[0]["hooks"][0]["command"])
        # without own folders nothing reaches the account's settings
        other_home = Path(tempfile.mkdtemp())
        install_guest_guard(package, Path(tempfile.mkdtemp()), "/data/bb", home=other_home)
        self.assertFalse((other_home / ".claude" / "settings.json").exists())


class TwoCopies(unittest.TestCase):
    """One employee with two working copies on one account: the account is guarded by one entry."""

    def setUp(self):
        import os, sqlite3
        from unittest.mock import patch
        base = Path(tempfile.mkdtemp()); self.addCleanup(__import__("shutil").rmtree, base, True)
        self.home, self.data, bin_ = base / "home", base / "bb", base / "bin"
        for folder in (self.home, self.data, bin_):
            folder.mkdir()
        self.first, self.second = (base / name / "employees" / "alpha" for name in ("one", "two"))
        for root in (self.first, self.second):
            root.mkdir(parents=True)
        self.db = sqlite3.connect(self.data / "bb.db")
        self.db.execute("create table project_sources (project_id text, path text)")
        self.projects(self.first, self.second)
        self.trust(True)
        env = patch.dict(os.environ, {"CODEX_HOME": ""})
        env.start(); self.addCleanup(env.stop); self.addCleanup(self.db.close)
        self.put(self.first)

    def projects(self, *roots):
        with self.db:
            self.db.execute("delete from project_sources")
            self.db.executemany("insert into project_sources values (?,?)", [(str(n), str(root)) for n, root in enumerate(roots)])

    def trust(self, yes):
        """What the check of Codex's own trust answers."""
        import setup
        from types import SimpleNamespace
        from unittest.mock import patch
        run = patch.object(setup.subprocess, "run", return_value=SimpleNamespace(returncode=0 if yes else 1))
        run.start(); self.addCleanup(run.stop)

    def put(self, root):
        return install_guest_guard(Path(__file__).resolve().parent.parent, root, self.data, user_level=True, home=self.home)

    def entries(self):
        found = [json.loads(config.read_text())["hooks"]["PreToolUse"]
                 for config in (self.home / ".codex" / "hooks.json", self.home / ".claude" / "settings.json")]
        return [[Path(h["command"].split(" ", 1)[1]).parents[2] for group in groups for h in group["hooks"]] for groups in found]

    def test_the_second_copy_adds_no_second_entry_and_keeps_its_own_guard(self):
        self.put(self.second); self.put(self.second)
        self.assertEqual(self.entries(), [[self.first]] * 2)
        for config in (".codex/hooks.json", ".claude/settings.json"):
            self.assertIn(str(self.second), (self.second / config).read_text())

    def test_any_doubt_adds_the_entry(self):
        guard = self.first / ".bb" / "hooks" / "guest-thread-guard.py"
        settings = guard.with_name("guest-thread-guard.json")
        def older(): guard.write_text("# another release")
        def gone(): guard.unlink()
        def other_bb(): settings.write_text(json.dumps({"dataDir": "/another/bb"}))
        def other_limits(): settings.write_text(json.dumps({"dataDir": str(self.data), "guestSchedules": 1}))
        def not_a_project(): self.projects(self.first)
        def not_allowed(): self.trust(False)
        for doubt in (older, gone, other_bb, other_limits, not_a_project, not_allowed):
            with self.subTest(doubt.__name__):
                self.setUp()
                guard = self.first / ".bb" / "hooks" / "guest-thread-guard.py"; settings = guard.with_name("guest-thread-guard.json")
                doubt(); self.put(self.second)
                self.assertEqual(self.entries(), [[self.first, self.second]] * 2)

    def test_another_employee_gets_an_entry_of_its_own(self):
        other = self.second.with_name("beta"); other.mkdir(); self.projects(self.first, other)
        self.put(other)
        self.assertEqual(self.entries(), [[self.first, other]] * 2)


class ChannelFolders(unittest.TestCase):
    """Folders for another channel of the bridge: conversations in Telegram stay where they are."""

    def run_it(self, values, guard=True):
        import os
        from unittest.mock import patch
        import setup
        home = Path(tempfile.mkdtemp())
        root = home / "work" / "employees" / "alpha"
        root.mkdir(parents=True)
        (root / "employee.yml").write_text("name: alpha\n")
        (root / "AGENTS.md").write_text("# role\n")
        if guard:
            install_guest_guard(Path(__file__).resolve().parent.parent, root, "/data/bb")
        calls, runs = [], []
        def bb(*args):
            calls.append(args)
            return {"dataDir": "/data/bb"} if args == ("status",) else {"values": {"installKind": "employee", **values}}
        with patch.object(setup, "bb", bb), patch.object(setup.subprocess, "run", lambda a, **k: runs.append(a)), \
                patch.dict(os.environ, {"HOME": str(home), "CODEX_HOME": ""}), patch("builtins.print"):
            setup.channel_folders_main(["--workspace", str(root)])
        return home, root, [c[4:] for c in calls if "set" in c], runs

    def test_the_account_gets_the_guard_and_telegrams_own_setting_is_never_written(self):
        home, root, written, runs = self.run_it({"channels": "", "conversationFoldersRoot": "", "conversationRulesFile": ""})
        self.assertEqual(written, [("conversationRulesFile", str(root / "AGENTS.md"))])
        self.assertTrue((home / "conversations").is_dir())
        guard = str(root / ".bb" / "hooks" / "guest-thread-guard.py")
        for config in (home / ".codex" / "hooks.json", home / ".claude" / "settings.json"):
            self.assertIn(guard, config.read_text())
        settings = json.loads((root / ".bb" / "hooks" / "guest-thread-guard.json").read_text())
        self.assertEqual(settings["channelPrivateRoot"], str(root))
        self.assertIn(str(root.parent.parent / "shared"), settings["channelPrivateAllow"])
        self.assertFalse([a for a in settings["channelPrivateAllow"] if a.endswith((".mcp.json", "config.toml"))])
        self.assertNotIn("privateRoot", settings, "a group in Telegram with a folder of its choice keeps it")
        self.assertEqual([a[2:] for a in runs], [[str(root), str(home / "conversations")]], "Codex is asked to allow the guard")
        self.assertEqual(self.run_it({"channels": "", "conversationRulesFile": "/own.md"})[2], [])

    def test_nothing_is_changed_where_it_cannot_work(self):
        with self.assertRaisesRegex(SystemExit, "no other channels"):
            self.run_it({"conversationFoldersRoot": ""})
        with self.assertRaisesRegex(SystemExit, "no guest guard"):
            self.run_it({"channels": ""}, guard=False)
        for kind in ("assistant", ""):
            with self.assertRaisesRegex(SystemExit, "only an employee"):
                self.run_it({"channels": "", "installKind": kind})


class SameFolder(unittest.TestCase):
    def test_a_link_path_and_its_real_path_are_one_project(self):
        import os
        from setup import same_folder
        real = Path(tempfile.mkdtemp())
        link = Path(tempfile.mkdtemp()) / "stand"
        os.symlink(real, link)
        self.assertTrue(same_folder(str(link), real))
        self.assertTrue(same_folder(str(real), link))
        self.assertFalse(same_folder(str(Path(tempfile.mkdtemp())), real))
        self.assertFalse(same_folder(None, real))
