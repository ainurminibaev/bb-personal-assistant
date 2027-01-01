"""Completeness of an installation (С134, update-architecture §13): expected set, questions, answers, preconditions
before installing and the loud result after."""
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import acceptance  # noqa: E402
import codex_requirements  # noqa: E402
import completeness  # noqa: E402
import first_install  # noqa: E402
import setup  # noqa: E402
import tools  # noqa: E402

FULL = completeness.full_list()
TODAY = datetime.date(2026, 12, 20)


class FakeRunner:
    def __init__(self, answers):
        self.answers, self.calls = answers, []
        self.profile = {"account": "tester"}

    def run(self, *args, timeout=None):
        self.calls.append(args)
        out, code = self.answers.get(args[0], ("", 1))
        return subprocess.CompletedProcess(args, code, out, "")


def states_of(modules=None, kind="employee"):
    return completeness.expected(FULL, kind, {}, {"modules": modules or {}}, TODAY)[0]


class Expected(unittest.TestCase):
    def test_required_lines_are_expected_and_choices_are_asked(self):
        states = states_of()
        self.assertEqual(states["telegram-bot-api"][0], "expected")
        self.assertEqual(states["decide"][0], "expected")
        self.assertEqual(states["agent-mail"][0], "unanswered")        # on by default, still asked
        self.assertEqual(states["google-connect"][0], "unanswered-off")
        self.assertEqual(states["google-sheets"][0], "not-needed")
        self.assertNotIn("knowledge-base", states)                       # not for an employee
        asked = [q["name"] for q in completeness.questions(FULL, states)]
        self.assertEqual(sorted(asked), ["agent-mail", "employee-gh", "google-connect", "google-workspace",
                                         "telegram-integration", "vpn-egress"])

    def test_answers_close_the_questions(self):
        modules = {"agent-mail": "no", "employee-gh": "no", "google-connect": "yes", "google-workspace": "no",
                   "vpn-egress": "no",
                   "telegram-integration": {"answer": "later", "until": datetime.date(2027, 1, 10), "why": "нет адреса"},
                   "telegram-bot-api": {"answer": "later", "at": TODAY, "until": datetime.date(2026, 12, 24),
                                        "why": "ждём ключи приложения"}}
        states = states_of(modules)
        self.assertEqual(completeness.questions(FULL, states), [])
        self.assertEqual(states["agent-mail"][0], "no")
        self.assertEqual(states["google-sheets"][0], "expected")         # follows google-connect
        self.assertEqual(states["telegram-bot-api"][0], "later")
        self.assertEqual(states["telegram-integration"][0], "later")


class Answers(unittest.TestCase):
    def test_an_answer_goes_into_modules_and_keeps_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "employee.yml"
            path.write_text("kind: employee\nmodules:\n  agent-mail: no\n\nprovider: codex\n", encoding="utf-8")
            completeness.write_answer(path, "google-connect", "yes", today=TODAY)
            completeness.write_answer(path, "agent-mail", "later", "2027-01-05", "ключ после праздников", today=TODAY)
            data = tools.load_yaml(path)
            self.assertEqual(data["provider"], "codex")
            self.assertEqual(data["modules"]["google-connect"]["answer"], "yes")
            self.assertEqual(data["modules"]["agent-mail"],
                             {"answer": "later", "at": TODAY, "until": datetime.date(2027, 1, 5),
                              "why": "ключ после праздников"})
            states = completeness.expected(FULL, "employee", {}, data, TODAY)[0]
            self.assertEqual(states["agent-mail"][0], "later")
            with self.assertRaises(ValueError):
                completeness.write_answer(path, "agent-mail", "later", today=TODAY)

    def test_a_file_without_modules_gets_the_section(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "local" / "modules.yml"
            completeness.write_answer(path, "claude-code", "no", today=TODAY)
            self.assertEqual(tools.load_yaml(path)["modules"]["claude-code"]["answer"], "no")


class Backup(unittest.TestCase):
    """С169: a copy that stands is taken as it is; the owner, and nobody else, may refuse one."""

    def answer(self, **entry):
        return completeness.expected(FULL, "employee", {}, {"modules": {"backup": entry}}, TODAY)

    def test_only_the_owner_refuses_and_says_when_and_why(self):
        whole = {"answer": "no", "at": TODAY, "by": "owner", "why": "не надо"}
        states, problems = self.answer(**whole)
        self.assertEqual((states["backup"][0], problems), ("no", []))
        report = completeness.result(FULL, {"backup": states["backup"]}, {})
        self.assertTrue(report["complete"])
        self.assertIn(f"backup: копии нет, решение владельца {TODAY}: не надо", completeness.render(report))
        for missing in ("at", "by", "why"):
            states, problems = self.answer(**{k: v for k, v in whole.items() if k != missing})
            self.assertEqual(states["backup"][0], "expected", missing)
            self.assertIn("only the owner refuses", problems[0])
        self.assertIn("only the owner refuses", self.answer(**{**whole, "by": "agent"})[1][0])

    def test_the_other_required_modules_are_still_not_refused(self):
        refusable = [n for n, t in FULL.items() if t.get("refusable")]
        self.assertEqual(refusable, ["backup"])
        _, problems = completeness.expected(FULL, "employee", {}, {"modules": {"persistent-browser": {
            "answer": "no", "at": TODAY, "by": "owner", "why": "не надо"}}}, TODAY)
        self.assertIn("a required module cannot be «no»", problems[0])

    def test_the_command_writes_whose_decision_it_is(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "employee.yml"
            completeness.write_answer(path, "backup", "no", why="не надо", today=TODAY, by="owner")
            self.assertEqual(tools.load_yaml(path)["modules"]["backup"], {"answer": "no", "at": TODAY, "why": "не надо", "by": "owner"})

    def test_the_mark_of_a_copy_put_by_hand(self):
        import getpass
        import os
        import time
        from updates import observe
        with tempfile.TemporaryDirectory() as folder, patch("completeness.BACKUPS", Path(folder)):
            profile = completeness.profile(Path(folder), folder)
            facts = observe.Facts.__new__(observe.Facts)
            facts.profile, facts.plugins = profile, {}
            look = lambda: completeness.result(FULL, {"backup": ("expected", "")},
                                               completeness.standing(FULL, {"backup": ("expected", "")}, facts))
            self.assertEqual(look()["missing"][0]["state"], "absent")
            mark = Path(folder) / getpass.getuser() / "last-ok"
            mark.parent.mkdir()
            mark.write_text("1")
            self.assertTrue(look()["complete"])
            os.utime(mark, (time.time() - 30 * 3600,) * 2)
            row = look()["missing"][0]
            self.assertEqual(row["state"], "stale")
            self.assertIn("последней копии 30 ч", row["why"])

    def test_the_observation_does_not_ask_for_a_refused_copy(self):
        from updates import observe
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / "employees" / "kit"
            home.mkdir(parents=True)
            (Path(folder) / "organization.yml").write_text("name: demo\n", encoding="utf-8")
            profile = {"workspace": str(home)}
            for text, said in (("modules:\n  backup: {answer: no, at: 2026-12-28, by: owner, why: не надо}\n", True),
                               ("modules:\n  backup: {answer: no, why: не надо}\n", False), ("modules: [\n", False)):
                (home / "employee.yml").write_text(text, encoding="utf-8")
                self.assertEqual(observe.refused(profile, FULL, "backup"), said, text)
        self.assertFalse(observe.refused({}, FULL, "backup"))


class Preconditions(unittest.TestCase):
    def context(self):
        return {"account": "tester", "catalog": completeness.catalog()}

    def test_the_case_of_20_12_is_refused_before_any_change(self):
        # A new employee: Node 24.11.1, the server services absent, no user manager.
        states = states_of()
        standing = {name: None for name in states}
        standing.update({"bb-app": "0.52.0", "codex-cli": "0.179.0", "node": "24.11.1", "base-packages": "git"})
        runner = FakeRunner({"node": ("v24.11.1\n", 0), "curl": ("200", 0), "git": ("", 0)})
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "no\n", "")):
            problems = completeness.preflight(FULL, states, standing, runner, self.context())
        found = {item: (rows, wrong) for rows, item, wrong, _ in problems}
        self.assertIn("decide", found["root"][0])
        self.assertIn("telegram-bot-api", found["root"][0])
        self.assertIn("pdf", found["root"][0])
        self.assertIn("Node 24.11.1, нужен не ниже 24.15.0", found["node-version"][1])
        self.assertIn("web-reading-browsers", found["user-manager"][0])
        self.assertTrue(completeness.render_refusal(problems).startswith("УСТАНОВКА НЕ НАЧАТА"))

    def test_standing_lines_need_nothing(self):
        states = states_of()
        standing = {name: "1" for name in states}
        self.assertEqual(completeness.preflight(FULL, states, standing, FakeRunner({}), self.context()), [])

    def test_closed_network_is_named(self):
        runner = FakeRunner({"curl": ("000", 7)})
        wrong = completeness.check_precondition("egress", ["decide"], FULL, runner, self.context())
        self.assertIn("api.telegram.org", wrong)


class Result(unittest.TestCase):
    def test_missing_later_and_questions_make_it_incomplete(self):
        states = states_of({"telegram-bot-api": {"answer": "later", "at": TODAY, "until": datetime.date(2026, 12, 24),
                                                 "why": "ждём ключи"}})
        standing = {name: "1" for name in states}
        standing["pdf"] = None
        rows = [{"id": "image-gen", "state": "needs_login", "reason": "", "action": "войти в Codex"}]
        report = completeness.result(FULL, states, standing, rows)
        self.assertFalse(report["complete"])
        self.assertEqual({m["name"] for m in report["missing"]}, {"pdf", "image-gen"})
        self.assertEqual([r["name"] for r in report["later"]], ["telegram-bot-api"])
        text = completeness.render(report)
        self.assertIn("УСТАНОВКА НЕПОЛНАЯ", text)
        # С134: «стоит» and «работает» apart — the line is there, its check did not pass
        self.assertIn("не стоит 1, стоит, но не работает 1", text)
        self.assertRegex(text, r"image-gen\s+да\s+нет\s+войти в Codex")
        self.assertRegex(text, r"pdf\s+нет\s+нет\s+не стоит")
        self.assertIn("позже: telegram-bot-api — 2026-12-24: ждём ключи", text)
        self.assertEqual(acceptance.check_composition(report)["state"], acceptance.FAIL)

    def test_complete_with_later_is_the_owners_decision(self):
        modules = {n: "no" for n in ("agent-mail", "employee-gh", "google-connect", "google-workspace",
                                     "telegram-integration", "vpn-egress")}
        modules["backup"] = {"answer": "later", "at": TODAY, "until": datetime.date(2026, 12, 26), "why": "нет цели"}
        states = states_of(modules)
        standing = {name: "1" for name in states}
        standing["telegram-bot-api"] = completeness.UNCHECKED
        report = completeness.result(FULL, states, standing)
        self.assertTrue(report["complete"])
        self.assertEqual(report["unchecked"], ["telegram-bot-api"])
        self.assertTrue(completeness.render(report).startswith("Установка полная"))
        self.assertEqual(acceptance.check_composition(report)["state"], acceptance.OWNER)
        self.assertEqual(acceptance.check_composition(None)["state"], acceptance.UNCHECKED)


class WorksNotJustStands(unittest.TestCase):
    """С134: `setup.py completeness` and the acceptance count a line as standing only when `tools status` says it
    works — a mailbox skill with no accepted key stood «28 из 28» before."""

    def test_completeness_takes_the_state_of_the_tools(self):
        states = states_of({})
        standing = {name: "1" for name in states}
        rows = [{"id": "agent-mail", "state": "needs_setup", "reason": "no ключ почтового сервиса", "action": "x"}]
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(completeness, "describe", return_value=("employee", {}, {}, Path(folder) / "e.yml")), \
                patch.object(completeness, "expected", return_value=(states, [])), \
                patch.object(completeness, "facts_of", return_value=(MagicMock(), None)), \
                patch.object(completeness, "standing", return_value=standing), \
                patch.object(completeness, "tool_rows", return_value=rows) as asked, \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            code = completeness.main(["completeness", "--workspace", folder])
        asked.assert_called_once()
        self.assertEqual(code, completeness.INCOMPLETE)
        self.assertRegex(out.getvalue(), r"agent-mail\s+да\s+нет\s+no ключ почтового сервиса")

    def test_without_the_state_it_says_only_presence_was_checked(self):
        states = states_of({})
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(completeness, "describe", return_value=("employee", {}, {}, Path(folder) / "e.yml")), \
                patch.object(completeness, "expected", return_value=(states, [])), \
                patch.object(completeness, "facts_of", return_value=(MagicMock(), None)), \
                patch.object(completeness, "standing", return_value={n: "1" for n in states}), \
                patch.object(completeness, "tool_rows", return_value=None), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            completeness.main(["completeness", "--workspace", folder, "--json"])
        self.assertIn("проверено только наличие", json.loads(out.getvalue())["problems"][0])

    def test_the_updates_executor_is_found_by_its_command(self):
        self.assertIn("/usr/local/bin/vallis-updates", FULL["updates-executor"]["check_commands"])

    def test_the_agent_mail_key_is_the_agents_own(self):
        # the agent registers its own organization after the installation (21.12): not a refusal before it
        self.assertNotIn("agentmail-key", completeness.BEFORE)
        self.assertTrue(FULL["agent-mail"]["setting"]["own"])
        self.assertIn("sign-up", FULL["agent-mail"]["setting"]["how"])
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENTMAIL_API_KEY", None)
            account = MagicMock(home=Path("/nonexistent"), which=lambda p: None)
            with patch.object(completeness.tools, "Account", return_value=account):
                wrong = completeness.check_precondition("agentmail-key", ["agent-mail"], FULL, None,
                                                        {"catalog": completeness.catalog()})
        self.assertIn("нет ключа AGENTMAIL_API_KEY", wrong)


class Installer(unittest.TestCase):
    def test_a_folder_with_only_answers_counts_as_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            completeness.write_answer(root / completeness.ANSWERS, "claude-code", "no", today=TODAY)
            self.assertFalse(first_install.anything(root))
            (root / "notes.txt").write_text("x")
            self.assertTrue(first_install.anything(root))

    def run_setup(self, folder, calls, extra=()):
        def fake_bb(*args):
            calls.append(args)
            if args == ("machine", "list"):
                return [{"id": "host", "status": "connected"}]
            if args == ("plugin", "list"):
                return {"plugins": []}
            if args == ("project", "list"):
                return []
            if args == ("status",):
                return {"dataDir": str(Path(folder) / "data")}
            if args == ("provider", "list"):
                return [{"id": "codex", "available": True}]
            raise AssertionError(f"no change before the gate: {args}")
        argv = ["setup.py", "--workspace", str(Path(folder) / "ws"), "--machine", "host", *extra]
        with patch.object(sys, "argv", argv), patch.object(setup, "bb", fake_bb), \
                patch.object(completeness, "agent_for_a_new_one", return_value=("", "", "")), \
                self.assertRaises(SystemExit) as stop:
            setup.main()
        return str(stop.exception)

    def test_a_new_installation_with_open_questions_does_not_start(self):
        with tempfile.TemporaryDirectory() as folder:
            calls = []
            text = self.run_setup(folder, calls)
        self.assertTrue(text.startswith("УСТАНОВКА НЕ НАЧАТА: нет ответа на вопросы модулей"), text)
        self.assertIn("claude-code", text)
        self.assertFalse([c for c in calls if c[:2] == ("plugin", "install")])

    def test_answered_but_a_service_missing_is_refused_before_any_change(self):
        """One carried over is measured in full; a new assistant is not held by it (С188, test_first_install.py)."""
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "ws" / "local" / "cases").mkdir(parents=True)
            (Path(folder) / "ws" / "local" / "cases" / "one.md").write_text("x")
            (Path(folder) / "ws" / "projects.md").write_text("x")
            for name in ("claude-code", "agent-mail", "google-workspace", "telegram-integration", "private-history",
                         "vpn-egress"):
                completeness.write_answer(Path(folder) / "ws" / completeness.ANSWERS, name, "no", today=TODAY)
            fake = type("F", (), {"probe": lambda self, name, tool: (None if name == "pdf" else "1", "")})()
            runner = FakeRunner({})
            with patch.object(completeness, "facts_of", return_value=(fake, runner)):
                text = self.run_setup(folder, [], ["--moved"])
        self.assertTrue(text.startswith("УСТАНОВКА НЕ НАЧАТА: не выполнены предусловия"), text)
        self.assertIn("pdf: root — служба сервера не стоит: pdf", text)

    def test_questions_command_lists_open_questions(self):
        with tempfile.TemporaryDirectory() as folder, patch("builtins.print") as printed:
            self.assertEqual(completeness.main(["questions", "--workspace", folder, "--json"]), 0)
        out = printed.call_args[0][0]
        self.assertIn('"kind": "assistant"', out)
        self.assertIn("claude-code", out)


class ServerModules(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.codex = Path(folder.name) / "codex" / "requirements.toml"
        put_there = patch.object(codex_requirements, "PATH", self.codex)   # never the server's own file
        put_there.start()
        self.addCleanup(put_there.stop)

    def run_all_standing(self, *more):
        with patch.object(completeness, "server_steps", return_value=[]), patch.object(completeness.pwd, "getpwnam"), \
                patch.object(completeness.os, "geteuid", return_value=0), patch("builtins.print") as printed:
            code = completeness.server_modules(["--account", "tester", *more])
        return code, "\n".join(str(c.args[0]) for c in printed.call_args_list)

    def test_codex_hooks_are_put_once_and_shown_in_a_dry_run(self):
        code, text = self.run_all_standing("--dry-run")
        self.assertEqual((code, self.codex.exists()), (0, False))
        self.assertIn("codex-hooks: поставлю", text)
        self.assertIn("codex-hooks: поставлено", self.run_all_standing()[1])
        self.assertIn("codex-hooks: стоит", self.run_all_standing()[1])

    def test_codex_hooks_switched_off_by_the_administrator_are_named(self):
        self.codex.parent.mkdir()
        self.codex.write_text("[features]\nhooks = false\n")
        code, text = self.run_all_standing()
        self.assertEqual(code, completeness.INCOMPLETE)
        self.assertIn("codex-hooks: в файле уже задано другое значение", text)
        self.assertEqual(self.codex.read_text(), "[features]\nhooks = false\n")

    def test_a_missing_key_is_a_loud_list_and_nothing_runs(self):
        codex_requirements.put()
        with patch.object(completeness, "_ok", return_value=False), \
                patch.object(completeness, "_decide_consumers", return_value=None), \
                patch.object(completeness.Path, "exists", return_value=True), \
                patch.object(completeness.pwd, "getpwnam"), \
                patch.object(completeness.os, "geteuid", return_value=0), \
                patch.object(completeness.subprocess, "run",
                             return_value=subprocess.CompletedProcess([], 0, "", "")) as run, \
                patch("builtins.print") as printed:
            code = completeness.server_modules(["--account", "tester"])
        self.assertEqual(code, completeness.INCOMPLETE)
        text = "\n".join(str(c.args[0]) for c in printed.call_args_list)
        self.assertIn("СЛУЖБЫ СЕРВЕРА НЕ ПОЛНЫЕ (2)", text)
        self.assertIn("decide: нет ключа OpenAI", text)
        self.assertIn("telegram-bot-api: нет ключей приложения Telegram", text)
        ran = [c.args[0] for c in run.call_args_list if c.args and isinstance(c.args[0], list) and c.args[0][:1] == ["bash"]]
        self.assertEqual([r[1].rsplit("/", 2)[-2:] for r in ran], [["pdf", "install.sh"]])

    def test_a_known_key_adds_the_account_once(self):
        with patch.object(completeness, "_ok", return_value=True), \
                patch.object(completeness, "_decide_consumers", return_value=["worker"]), \
                patch.object(completeness.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            steps = {s[0]: s for s in completeness.server_steps("tester")}
        self.assertFalse(steps["decide"][1])
        self.assertEqual(steps["decide"][2][-2:], ["add-consumer", "tester"])


class Profile(unittest.TestCase):
    def test_bb_command_by_full_path(self):
        # an assistant's bb lives in the BB data folder, not on the account's PATH that the probes run with
        with patch.dict("os.environ", {"BB_CLI": "/data/app-versions/1/bb"}):
            self.assertEqual(completeness.profile(Path("/w"), "/data")["bbCommand"], ["/data/app-versions/1/bb"])
        with patch.dict("os.environ", {"BB_CLI": ""}), patch("completeness.shutil.which", return_value="/opt/bin/bb"):
            self.assertEqual(completeness.profile(Path("/w"), "/data")["bbCommand"], ["/opt/bin/bb"])


class Probes(unittest.TestCase):
    """Lines that stand under another name or in another file at an older installation (the assistant's)."""

    class NoBB:
        home = Path("/nonexistent")

        def bb(self, *args):
            raise RuntimeError("no bb")

        def which(self, program):
            return None

        def run(self, *args, timeout=None):
            return subprocess.CompletedProcess(args, 0, "uv 0.9.1\n", "")

    def facts(self, workspace):
        from updates import observe
        return observe.Facts({"workspace": str(workspace)}, self.NoBB(), FULL)

    def test_plugin_stands_only_when_running(self):
        class Facts:
            def __init__(self, plugins):
                self.plugins = plugins

            def probe(self, name, tool):
                from updates import observe
                return observe.Facts.probe(self, name, tool)
        line = {"probe": "bb-plugin", "kind": "plugin"}
        states = {"design-studio": ("expected", "")}
        for plugin, expected in (({"version": "0.1.0", "status": "running"}, "0.1.0"),
                                 ({"version": "0.1.0", "status": "failed"}, None),
                                 ({"version": "0.1.0", "status": "running", "enabled": False}, None)):
            found = completeness.standing({"design-studio": line}, states, Facts({"design-studio": plugin}))
            self.assertEqual(found["design-studio"], expected, plugin)

    def test_mcp_moved_to_the_catalog_file(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / ".bb").mkdir()
            (Path(root) / ".bb" / "tool-sources.json").write_text('{"mcpServers": {"google-workspace": {}}}')
            self.assertEqual(self.facts(root).probe("google-workspace", {"probe": "mcp"})[0], "?")

    def test_program_of_the_installation_off_the_path(self):
        with tempfile.TemporaryDirectory() as root:
            bin_ = Path(root) / "bin"
            bin_.mkdir()
            for program in ("uv", "uvx"):
                (bin_ / program).write_text("#!/bin/sh\n")
                (bin_ / program).chmod(0o755)
            (Path(root) / ".bb").mkdir()
            (Path(root) / ".bb" / "tool-sources.json").write_text('{"command": "%s/uvx"}' % bin_)
            fact = self.facts(root).probe("uv", {"probe": "command:uv --version", "names": ["uv", "uvx"]})
        self.assertEqual(fact[0], "0.9.1")

    def test_container_by_its_second_name(self):
        def inspect(args, **kwargs):
            ok = args[-1] == "old-name"
            return subprocess.CompletedProcess(args, 0 if ok else 1, "image@sha256:abc\n" if ok else "", "")
        with patch("updates.observe.shutil.which", return_value="/usr/bin/docker"), \
                patch("updates.observe.subprocess.run", side_effect=inspect):
            fact = self.facts("/nonexistent").probe("api", {"probe": "container:new-name,old-name"})
        self.assertEqual(fact[0], "sha256:abc")


if __name__ == "__main__":
    unittest.main()
