"""Plugins that only carry skills follow their tag; everything else waits for a person (С171)."""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from updates import apply, observe, skill_files, skills  # noqa: E402

URL = "https://github.com/ainurminibaev/kit.git"
LINE = {"kind": "plugin", "source": f"git:{URL}@semver:drawing/:^0.1.0", "subdirectory": "plugins/drawing"}
NOTHING = "// Nothing here.\nexport default function drawing(_bb: unknown) {}\n"
DAY = 86400


def package(folder, version, server=NOTHING, skill="How to draw.\n", front="", **manifest):
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "skills" / "drawing").mkdir(parents=True)
    (folder / "server.ts").write_text(server)
    (folder / "skills" / "drawing" / "SKILL.md").write_text(f"---\nname: drawing\ndescription: Draws\n{front}---\n{skill}")
    (folder / "package.json").write_text(json.dumps({
        "name": "bb-plugin-drawing", "version": version, "type": "module", "scripts": {"test": "true"},
        "bb": {"name": "Drawing", "description": "Draws", "skills": ["skills"], "server": "./server.ts", **manifest}}))


class Bb:
    """BB and the machine as the account sees them: git and files are real, the plugins are kept here."""

    def __init__(self, folder, repo):
        self.home, self.cache = folder, Path(tempfile.mkdtemp(dir=folder))
        self.config = folder / "gitconfig"
        self.config.write_text(f'[url "{repo}"]\n\tinsteadOf = {URL}\n[safe]\n\tdirectory = *\n')
        self.data = self.cache / "data"
        (self.data / "plugins").mkdir(parents=True)
        import sqlite3
        with contextlib.closing(sqlite3.connect(self.data / "bb.db")) as base:
            for table in skill_files.TABLES:
                base.execute(f"create table {table} (plugin_id text)")
            base.commit()
        self.here = {"other": {"id": "other", "version": "1.0.0", "source": "builtin:other", "enabled": True, "status": "running"}}
        self.calls, self.spoil, self.cut = [], set(), None

    def keep(self, table):
        import sqlite3
        with contextlib.closing(sqlite3.connect(self.data / "bb.db")) as base:
            base.execute(f"insert into {table} values ('drawing')")
            base.commit()

    def command(self):
        return ["bb"]

    def run(self, *args, timeout=None):
        if args[0] == "bb":
            return self._change(args[1:])
        env = {**os.environ, "GIT_CONFIG_GLOBAL": str(self.config), "GIT_ALLOW_PROTOCOL": "file:https"}
        return subprocess.run([sys.executable if a == apply.PYTHON[0] else a for a in args], text=True, capture_output=True, env=env)

    def bb(self, *args):
        if args == ("plugin", "list"):
            return {"plugins": [dict(p) for p in self.here.values()]}
        if args == ("skill", "list"):
            return [{"id": "s1", "name": "drawing", "pluginId": "drawing"}] if "drawing" in self.here else []
        if args == ("skill", "show", "s1"):
            return {"content": "" if self.here["drawing"]["version"] in self.spoil else "text"}
        raise AssertionError(args)

    def _change(self, args):
        self.calls.append(args)
        if self.cut and args[1] == self.cut:
            raise KeyboardInterrupt   # the machine went away right before this command
        if args[1] == "remove":
            del self.here[args[2]]
        elif args[1] == "update":
            self.put(args[args.index("--range") + 1])
        elif args[1] == "install":
            named = args[2].partition("@semver:")[2].rpartition(":")
            self.put(named[2], prefix=named[0])
        return subprocess.CompletedProcess(args, 0, "", "")

    def put(self, span, prefix="drawing/"):
        place = skills.Place({}, self, "drawing")
        line = skills.Source(URL, "drawing/", span if skills.bounds(span) else f">={span} <{span[:-1]}{int(span[-1]) + 1}", "plugins/drawing")
        version = place.newest(line)
        folder = self.cache / version
        shutil.rmtree(folder, ignore_errors=True)
        assert self.run("git", "clone", "-q", "--branch", f"drawing/v{version}", URL, str(folder)).returncode == 0
        commit = self.run("git", "-C", str(folder), "rev-parse", "HEAD").stdout.strip()
        if not (self.cache / commit).exists():
            folder.rename(self.cache / commit)
        self.here["drawing"] = {"id": "drawing", "version": version, "source": f"git:{URL}@semver:{prefix}{':' if prefix else ''}{span}",
                                "rootDir": str(self.cache / commit / "plugins" / "drawing"), "enabled": True, "status": "running"}


class Kit(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.repo = self.folder / "repo"
        self.git("init", "-q", str(self.repo), at=self.folder)
        real, skills.Place.pause = skills.Place.pause, 0
        self.addCleanup(setattr, skills.Place, "pause", real)
        self.shared, self.own, self.said, self.free, self.turns = {}, {}, [], True, False
        self.journal = apply.Journal(self.folder / "journal.json")
        self.release("0.1.0")
        self.bb = self.installation()

    def installation(self):
        bb = Bb(self.folder, self.repo)
        bb.put("^0.1.0")
        bb.calls.clear()
        return bb

    def git(self, *args, at=None):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}
        subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.org", *args], cwd=at or self.repo, check=True,
                       capture_output=True, env=env)

    def release(self, version, tag=None, extra=None, **what):
        folder = self.repo / "plugins" / "drawing"
        package(folder, version, **what)
        for name, text in (extra or {}).items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "-m", version)
        self.git("tag", tag or f"drawing/v{version}")

    def go(self, now=0, turn="first", line=None, bb=None, ready=True, journal=None):
        bb = bb or self.bb
        profile = {"id": "i-1", "dataDir": str(bb.data), **({"skills": turn} if turn else {})}

        @contextlib.contextmanager
        def hold():
            yield self.free
        real, apply.Installation = apply.Installation, lambda profile, runner: None
        try:
            return skills.step(lambda name: skills.Place(profile, bb, name), {"drawing": line or LINE}, profile, ready, now,
                               self.shared, self.own, journal or self.journal, hold, lambda text: self.said.append(text) or True,
                               quiet=lambda place: not self.turns).get("drawing")
        finally:
            apply.Installation = real

    def stands(self, version, bb=None):
        self.assertEqual((bb or self.bb).here["drawing"]["version"], version)


class TheTag(Kit):
    def test_a_new_tag_comes_by_itself_and_the_range_stays(self):
        self.release("0.1.2")
        self.assertEqual(self.go(), {"outcome": "applied", "note": "0.1.2"})
        self.stands("0.1.2")
        self.assertEqual(self.bb.here["drawing"]["source"], LINE["source"])
        self.assertEqual([c[1] for c in self.bb.calls], ["update"])
        self.assertIsNone(self.journal.read())
        self.assertIsNone(self.go())
        self.assertEqual(self.said, [])

    def test_nothing_new_nothing_touched(self):
        self.release("0.2.0")            # outside the range
        self.release("9.9.9", tag="v0.1.9")   # not the prefix of this plugin
        self.assertIsNone(self.go())
        self.assertEqual(self.bb.calls, [])

    def test_the_others_come_after_the_first_one_or_after_half_a_day(self):
        other = self.installation()
        self.release("0.1.1")
        aside = apply.Journal(self.folder / "other.json")
        self.assertEqual(self.go(turn=None, bb=other, journal=aside)["outcome"], "deferred")
        self.assertEqual(self.go(now=skills.WAIT - 1, turn=None, bb=other, journal=aside)["outcome"], "deferred")
        self.stands("0.1.0", other)
        self.assertEqual(self.go(now=60)["outcome"], "applied")
        self.assertEqual(self.go(now=61, turn=None, bb=other, journal=aside)["outcome"], "applied")
        self.stands("0.1.1", other)

    def test_on_a_server_without_the_first_one_it_comes_within_a_day(self):
        self.release("0.1.1")
        self.go(turn=None)
        self.assertEqual(self.go(now=skills.WAIT, turn=None)["outcome"], "applied")
        self.assertLess(skills.WAIT, DAY)

    def test_off_a_running_turn_an_installer_and_no_room_leave_it(self):
        self.release("0.1.1")
        self.assertIsNone(self.go(turn="off"))
        self.turns = True
        self.assertEqual(self.go()["note"], "turns are running")
        self.turns, self.free = False, False
        self.assertEqual(self.go()["note"], "an installation is going on")
        self.free = True
        self.assertEqual(self.go(ready=False)["note"], "not ready")
        self.assertEqual(self.bb.calls, [])
        self.assertEqual(self.go()["outcome"], "applied")

    def test_no_answer_from_the_repository_is_not_a_failure(self):
        shutil.move(self.repo, self.folder / "away")
        self.assertEqual(self.go()["outcome"], "deferred")
        self.assertEqual((self.said, self.bb.calls), ([], []))


class OnlySkills(Kit):
    def refused(self, **what):
        self.release("0.1.1", **what)
        row = self.go()
        self.assertEqual(row["outcome"], "manual", what)
        self.stands("0.1.0")
        self.assertEqual(self.bb.calls, [])
        self.assertIn("нужен человек", self.said[0])
        return row["note"]

    def test_code_in_the_new_version(self):
        self.assertIn("server.ts", self.refused(server="export default function a(bb: any) { bb.cli.register({}) }\n"))
        self.go()
        self.assertEqual(len(self.said), 1)   # told once

    def test_an_import_beside_the_empty_function(self):
        self.refused(server='import "./more"\n' + NOTHING)

    def test_a_dependency(self):
        self.release("0.1.1")
        path = self.repo / "plugins" / "drawing" / "package.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "version": "0.1.2", "dependencies": {"left-pad": "1"}}))
        self.git("commit", "-aqm", "0.1.2")
        self.git("tag", "drawing/v0.1.2")
        self.assertIn("dependencies", self.go()["note"])

    def test_an_app(self):
        self.refused(app="./app.tsx", extra={"app.tsx": ""})

    def test_its_own_build(self):
        self.refused(extra={"dist/server.js": "x"})

    def test_a_skill_that_gives_itself_rights(self):
        self.refused(front="allowed-tools: Bash\n")

    def test_a_skill_that_hooks(self):
        self.refused(front="hooks:\n  PreToolUse: []\n")

    def test_a_skill_that_runs_when_opened(self):
        self.refused(skill="Now: !`date`\n")

    def test_code_after_a_separator_inside_a_comment(self):
        for end in ("\u2028", "\u2029"):   # JavaScript ends the comment there
            self.assertIsNotNone(self.seen(server=f"// Nothing here.{end}run();\n{NOTHING}"), repr(end))
        self.assertIsNone(self.seen(server=f"// One.\n// Two.\n{NOTHING}"))

    def test_a_command_block_in_the_middle_of_a_line(self):
        for text in ("Now: ```!\ndate\n```\n", "> ```!\n> date\n> ```\n"):
            self.assertIn("a command", self.seen(skill=text))
        self.assertIsNone(self.seen(skill="Draw!\n```sh\ndate\n```\n"))

    def test_what_a_skill_asks_codex_to_connect(self):
        ask = "skills/drawing/vendor/other/agents/openai.yaml"
        self.assertIsNone(self.seen(files={ask: "interface: {}\ndependencies: []\n"}))   # as one of the real skills has it
        self.assertIn("dependencies", self.seen(files={ask: "dependencies:\n  tools:\n    - type: mcp\n      value: x\n"}))
        self.assertIn("dependencies", self.seen(files={ask: "dependencies: [\n"}))

    def seen(self, files=(), **what):
        folder = self.folder / "looked-at"
        package(folder, "0.1.1", **what)
        for name, text in dict(files).items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)
        return skill_files.only_skills(folder)[0]

    def test_a_branch_called_like_the_tag_does_not_hide_it(self):
        self.release("0.1.1", server="export default function a(bb: any) { bb.x() }\n")
        package(self.repo / "plugins" / "drawing", "0.1.1")
        self.git("commit", "-qam", "harmless")
        self.git("branch", "drawing/v0.1.1")
        self.assertIn("server.ts", self.go()["note"])
        self.assertEqual(self.bb.calls, [])

    def test_a_link_out_of_the_package(self):
        self.release("0.1.1")
        link = self.repo / "plugins" / "drawing" / "skills" / "drawing" / "more.md"
        link.symlink_to("/etc/passwd")
        self.git("add", "-A")
        self.git("commit", "-qm", "0.1.2")
        self.git("tag", "drawing/v0.1.2")
        self.assertIn("a link", self.go()["note"])

    def test_a_plugin_that_has_code_now_is_not_looked_for_at_all(self):
        self.release("0.1.1", server="export default function a(bb: any) { bb.x() }\n")
        self.bb.put("^0.1.0")
        self.bb.calls.clear()
        self.release("0.1.2")
        self.assertIsNone(self.go())
        self.assertEqual(self.bb.calls, [])

    def test_a_plugin_that_keeps_something(self):
        for table in skill_files.TABLES:
            bb = self.installation()
            bb.keep(table)
            self.assertEqual(skill_files.keeps(bb.data, "drawing"), table)
        self.release("0.1.1")
        self.assertEqual(self.go(bb=bb)["outcome"], "manual")
        self.assertEqual(bb.calls, [])

    def test_only_our_repositories(self):
        self.release("0.1.1")
        self.assertIsNone(self.go(line={**LINE, "source": LINE["source"].replace("ainurminibaev", "somebody")}))

    def test_the_lines_of_the_real_list_that_pass_the_first_gate_are_plugins_with_a_range(self):
        from updates import components
        for name, tool in components.load().items():
            line = skills.source(tool.get("source"), tool.get("tag_prefix"), tool.get("subdirectory"))
            if tool["kind"] == "plugin" and line:
                self.assertIsNotNone(skills.bounds(line.range), name)


class Failures(Kit):
    def test_a_skill_that_does_not_open_brings_the_previous_version_back(self):
        self.release("0.1.1")
        self.bb.spoil.add("0.1.1")
        row = self.go()
        self.assertEqual(row["outcome"], "failed")
        self.stands("0.1.0")
        self.assertIsNone(self.journal.read())
        self.assertIn("drawing 0.1.1 не встал сам, работает прежний", self.said[0])
        self.bb.calls.clear()
        self.go()
        self.assertEqual((self.bb.calls, len(self.said)), ([], 1))   # not tried again, told once
        self.release("0.1.2")
        self.assertEqual(self.go()["outcome"], "applied")
        self.assertEqual(self.bb.here["drawing"]["source"], LINE["source"])   # the range of the list is back

    def test_the_others_do_not_take_what_failed_at_the_first_one(self):
        other = self.installation()
        self.release("0.1.1")
        self.bb.spoil.add("0.1.1")
        self.go()
        self.go(now=2 * DAY, turn=None, bb=other, journal=apply.Journal(self.folder / "other.json"))
        self.stands("0.1.0", other)
        self.assertEqual(other.calls, [])

    def test_a_break_before_the_update(self):
        self.release("0.1.1")
        self.bb.cut = "update"
        with self.assertRaises(KeyboardInterrupt):
            self.go()
        self.bb.cut = None
        self.assertEqual(self.go()["note"], "interrupted")
        self.stands("0.1.0")
        self.assertIsNone(self.journal.read())

    def test_a_break_between_the_removal_and_the_return(self):
        self.release("0.1.1")
        self.bb.spoil.add("0.1.1")
        self.bb.cut = "install"
        with self.assertRaises(KeyboardInterrupt):
            self.go()
        self.assertNotIn("drawing", self.bb.here)
        self.bb.cut = None
        self.go()
        self.stands("0.1.0")

    def test_a_break_after_the_update_leaves_the_whole_new_version(self):
        self.release("0.1.1")
        real = skills.Place.verify
        skills.Place.verify = lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.go()
        finally:
            skills.Place.verify = real
        self.assertEqual(self.go()["outcome"], "applied")
        self.stands("0.1.1")


class Installer(Kit):
    """setup.py brings the source of a skill plugin to the list; the others are only shown."""

    def align(self, **line):
        import tools

        def bb(*args):
            if args[:2] in (("plugin", "list"), ("skill", "list")):
                return self.bb.bb(*args)
            if args[1] == "install" and self.refuse and args[2] == LINE["source"]:
                raise subprocess.CalledProcessError(1, args, stderr="no such tag")
            self.bb._change(args)
            return {}
        return tools.align_source("drawing", {**LINE, **line}, self.bb.here["drawing"], bb, self.bb.data)

    refuse = False

    def old_source(self):
        self.bb.put("^0.1.0", prefix="")   # how it stood before the plugin had tags of its own
        self.assertIsNotNone(skills.difference(LINE, self.bb.here["drawing"]))
        self.bb.calls.clear()

    def test_the_prefix_is_changed_by_putting_it_anew(self):
        self.old_source()
        self.assertIsNone(self.align())
        self.assertEqual([c[1] for c in self.bb.calls], ["remove", "install"])
        self.assertEqual(self.bb.here["drawing"]["source"], LINE["source"])
        self.bb.calls.clear()
        self.assertIsNone(self.align())
        self.assertEqual(self.bb.calls, [])

    def test_only_the_range_is_changed_by_an_update(self):
        self.bb.put(">=0.1.0 <1.0.0")
        self.bb.calls.clear()
        self.assertIsNone(self.align())
        self.assertEqual([c[1] for c in self.bb.calls], ["update"])
        self.assertEqual(self.bb.here["drawing"]["source"], LINE["source"])

    def test_the_former_source_comes_back_when_the_new_one_does_not_install(self):
        self.old_source()
        self.refuse = True
        self.assertIn("the source was not changed", self.align())
        self.stands("0.1.0")
        self.assertNotIn("drawing/:", self.bb.here["drawing"]["source"])

    def test_a_plugin_with_records_or_code_is_shown_and_left(self):
        import tools
        self.old_source()
        self.bb.keep("plugin_kv")
        self.assertIsNone(self.align())
        self.assertEqual(self.bb.calls, [])
        row = tools._plugin_state("drawing", LINE, "required", self.bb.here, None, {})
        self.assertEqual(row["state"], "needs_setup")
        self.assertIn("следует за метками v*, в списке drawing/v*", row["reason"])
        self.bb = self.installation()
        self.release("0.1.1", server="export default function a(bb: any) { bb.x() }\n")
        self.old_source()
        self.assertIsNone(self.align())
        self.assertEqual(self.bb.calls, [])


class OneRelease(unittest.TestCase):
    """A channel of the bridge and the bridge go out together (С170)."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)

    def plugins(self, channel, bridge="b" * 40, **more):
        here = {}
        for name, commit, version, inside in (("bitrix-channel", channel, "0.9.115", "channel-bitrix"), ("telegram-projects", bridge, "0.9.119", "")):
            if not commit:
                continue
            root = self.folder / commit
            root.mkdir(exist_ok=True)
            (root / "package.json").write_text(json.dumps({"version": version}))
            here[name] = {"id": name, "version": "0.1.0", "enabled": True, "status": "running", "rootDir": str(root / inside).rstrip("/"),
                          "source": "git:https://github.com/ainurminibaev/bb-plugin-telegram-projects.git@semver:^0.9.100", **more}
        return here

    def row(self, plugins, chosen):
        import tools
        line = tools.load()["bitrix-channel"]
        decision = (True, "organization", "") if chosen else (False, "platform", "not included by default")
        return tools.tool_state("bitrix-channel", line, decision, None, plugins, None, {})

    def test_an_older_channel_is_named_with_both_versions_chosen_or_not(self):
        for chosen in (True, False):
            row = self.row(self.plugins("a" * 40), chosen)
            self.assertEqual(row["state"], "needs_setup", chosen)
            self.assertIn("0.9.115", row["reason"])
            self.assertIn("0.9.119", row["reason"])

    def test_the_same_release_and_no_channel(self):
        self.assertEqual(self.row(self.plugins("b" * 40), True)["state"], "installed")
        self.assertEqual(self.row(self.plugins("b" * 40), False)["state"], "excluded")
        self.assertEqual(self.row(self.plugins(None), False)["state"], "excluded")
        self.assertEqual(self.row(self.plugins(None), True)["state"], "needs_setup")

    def test_a_channel_from_a_folder_is_not_compared(self):
        self.assertIsNone(skills.apart("bitrix-channel", {"release_of": "telegram-projects"},
                                       {**self.plugins("a" * 40), "bitrix-channel": {"id": "bitrix-channel", "rootDir": "/srv/channel"}}))

    def test_a_pipe_or_a_link_instead_of_the_package_file_does_not_hold_the_pass(self):
        plugins = self.plugins("a" * 40)
        path = self.folder / ("a" * 40) / "package.json"
        for put in (os.mkfifo, lambda p: os.symlink("/dev/zero", p), lambda p: p.write_text(json.dumps({"version": "1.0.0", "x": "y" * 300_000}))):
            path.unlink()
            put(path)
            code = ("import json,sys; sys.path.insert(0, sys.argv[1]); from updates import skills\n"
                    "print(skills.apart('bitrix-channel', {'release_of': 'telegram-projects'}, json.loads(sys.argv[2])))")
            done = subprocess.run([sys.executable, "-c", code, str(Path(__file__).resolve().parent.parent), json.dumps(plugins)], text=True,
                                  capture_output=True, timeout=20)
            self.assertIn("a" * 12, done.stdout, done.stderr[-300:])   # the commit instead of the version

    def test_an_organization_that_did_not_choose_it_does_not_get_it(self):
        import tools
        registry = tools.load()
        for kind in ("assistant", "employee", "agents"):
            self.assertFalse(tools.select(registry, kind)[0]["bitrix-channel"][0], kind)
        import completeness
        states, _ = completeness.expected(completeness.full_list(), "employee", {}, {})
        self.assertEqual(states["bitrix-channel"][0], "off")   # nobody is asked: an installation without it is not incomplete
        self.assertTrue(tools.select(registry, "employee", {"modules": {"bitrix-channel": "yes"}})[0]["bitrix-channel"][0])


class Sources(unittest.TestCase):
    def differs(self, source, tool=LINE, folder="plugins/drawing"):
        return skills.difference(tool, {"source": source, "rootDir": f"/x/{'a' * 40}/{folder}".rstrip("/")})

    def test_what_is_a_difference(self):
        self.assertIsNone(self.differs(LINE["source"]))
        self.assertIsNone(self.differs(f"git:{URL}@semver:drawing/:^0.1.4"))   # the same end
        self.assertIn("метками v*", self.differs(f"git:{URL}@semver:^0.1.0"))
        self.assertIn("диапазон", self.differs(f"git:{URL}@semver:drawing/:>=0.1.4 <1.0.0"))
        self.assertIn("диапазон", self.differs(f"git:{URL}@semver:drawing/:0.1.0"))
        self.assertIn("репозиторий", self.differs(LINE["source"].replace("kit", "tool")))
        self.assertIn("папка", self.differs(LINE["source"], folder="plugins/old"))

    def test_a_renamed_repository_is_the_same_source_under_both_names(self):
        now, former = next(iter(skills.RENAMED.items()))
        for listed, stands in ((now, former), (former, now), (former, former), (now, now)):
            tool = {"kind": "plugin", "source": f"git:{listed}@semver:^0.4.0"}
            plugin = {"source": f"git:{stands}@semver:^0.4.0", "rootDir": f"/x/{'a' * 40}"}
            self.assertIsNone(skills.difference(tool, plugin))
            self.assertTrue(skills.same_line(tool, plugin))
            self.assertEqual(skills.one_name(tool["source"]), skills.one_name(plugin["source"]))
            # Only the name: another range and another repository stay differences.
            self.assertIn("диапазон", skills.difference(tool, {**plugin, "source": f"git:{stands}@semver:^0.5.0"}))
            self.assertIn("репозиторий", skills.difference(tool, {**plugin, "source": f"git:{stands[:-4]}-x.git@semver:^0.4.0"}))
        for other in (None, "", "builtin:x", "path:/srv/kit", LINE["source"], former[:-4] + "-copy.git"):
            self.assertEqual(skills.one_name(other), str(other or ""))

    def test_a_folder_a_builtin_and_the_prefix_in_its_own_field(self):
        self.assertIsNone(self.differs("path:/srv/kit"))
        self.assertIsNone(self.differs("builtin:drawing"))
        apart = {"kind": "plugin", "source": f"git:{URL}@^0.1.0", "tag_prefix": "drawing/", "subdirectory": "plugins/drawing"}
        self.assertIsNone(self.differs(LINE["source"], apart))

    def test_the_profile_field(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "kit.json"
            whole = {"id": "i-1", "name": "kit", "organization": "o", "role": "employee", "ring": "canary", "mode": "observe",
                     "account": "a"}
            path.write_text(json.dumps({**whole, "skills": "first"}))
            self.assertEqual(observe.load_profile(path)["skills"], "first")
            path.write_text(json.dumps({**whole, "skills": "yes"}))
            with self.assertRaisesRegex(ValueError, re.escape("skills: first, next or off")):
                observe.load_profile(path)


if __name__ == "__main__":
    unittest.main()
