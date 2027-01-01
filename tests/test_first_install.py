"""С188: a new assistant works with its owner only; that it is new is written down first and never guessed."""
import contextlib, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import acceptance  # noqa: E402
import first_install  # noqa: E402
import setup  # noqa: E402

PACKAGE = Path(__file__).resolve().parents[1]
TEMPLATE = PACKAGE / "projects.md"


class Folder(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ws"
        self.root.mkdir()
        self.path = self.root / first_install.RECORD

    def put(self, text):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(text)

    def lived_in(self):
        (self.root / "projects.md").write_text("| Проект | Папка |\n| Склад | /srv/store |\n", encoding="utf-8")


class Record(Folder):
    def test_it_is_whole_and_says_who_it_is(self):
        self.assertIsNone(first_install.read(self.root))
        record = first_install.write(self.root, True, "1.2.3", now=0)
        self.assertEqual(record, {"schema": 1, "first": True, "version": "1.2.3", "at": "1970-01-01T00:00:00Z"})
        self.assertEqual(first_install.read(self.root), record)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["installation.json"])   # nothing half-written is left

    def test_a_second_one_never_takes_its_place(self):
        first_install.write(self.root, True, "1.2.3")
        with self.assertRaises(FileExistsError):
            first_install.write(self.root, False, "1.2.3")
        self.assertTrue(first_install.read(self.root)["first"])
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["installation.json"])

    def test_who_is_let_in(self):
        self.assertFalse(first_install.says_first(None))   # stood before the record
        self.assertTrue(first_install.says_first(first_install.write(self.root, True, "1")))
        self.path.unlink()
        self.assertFalse(first_install.says_first(first_install.write(self.root, False, "1")))
        self.assertFalse(first_install.says_first(first_install.BROKEN))

    def test_what_is_not_a_record_is_broken_and_not_absent(self):
        for text in ("", "{", "[]", "null", '{"schema": 1}', '{"schema": 2, "first": false}', '{"schema": 1, "first": 0}',
                     '{"schema": 1, "first": "no"}', "[" * 4000, " " * 5000 + '{"schema": 1, "first": false}'):
            with self.subTest(text=text[:30]):
                self.put(text)
                self.assertEqual(first_install.read(self.root), first_install.BROKEN)
        self.path.unlink()
        elsewhere = self.root / "other.json"
        elsewhere.write_text('{"schema": 1, "first": false}')
        for make in (lambda: self.path.symlink_to(elsewhere), lambda: self.path.symlink_to(self.root / "nowhere"),
                     lambda: self.path.mkdir(), lambda: os.mkfifo(self.path)):
            make()
            self.assertEqual(first_install.read(self.root), first_install.BROKEN)
            self.path.rmdir() if self.path.is_dir() and not self.path.is_symlink() else self.path.unlink()


class Decide(Folder):
    def decide(self, stands=False, bot=False, said=None, ask=None):
        return first_install.decide(self.root, stands, bot, TEMPLATE, said, ask)

    def refused(self, words, **kwargs):
        with self.assertRaises(SystemExit) as stop:
            self.decide(**kwargs)
        self.assertIn(words, str(stop.exception))

    def test_an_empty_folder_is_a_new_assistant(self):
        self.assertIs(self.decide(), True)
        self.put_answers()
        self.assertIs(self.decide(), True)
        self.assertIs(first_install.decide(self.root / "none yet", False, False, TEMPLATE), True)

    def put_answers(self):
        self.path.parent.mkdir(exist_ok=True)
        (self.path.parent / "modules.yml").write_text("modules: {}\n")

    def test_one_that_stands_is_left_as_it_is(self):
        self.lived_in()
        self.assertIsNone(self.decide(stands=True, bot=True))
        for said in ("first", "moved"):
            self.refused("уже стоит", stands=True, said=said)
        self.assertFalse(self.path.exists())

    def test_a_folder_with_something_in_it_is_asked_about_not_guessed(self):
        self.lived_in()
        self.refused("--first-install")
        self.assertIs(self.decide(said="first"), True)
        self.assertIs(self.decide(said="moved"), False)
        answers = iter(("", "да", " Перенос "))
        self.assertIs(self.decide(ask=lambda text: next(answers)), False)
        self.assertIs(self.decide(ask=lambda text: "впервые"), True)

    def test_a_move_needs_something_of_the_earlier_assistant(self):
        self.refused("не похоже на перенос", said="moved")
        (self.root / "notes.txt").write_text("x")
        (self.root / "projects.md").write_bytes(TEMPLATE.read_bytes())   # the list as the platform gives it
        self.refused("не похоже на перенос", said="moved")
        cases = self.root / "local" / "cases"
        cases.mkdir(parents=True)
        self.refused("не похоже на перенос", said="moved")
        (cases / "one.md").write_text("x")
        self.assertIs(self.decide(said="moved"), False)

    def test_the_bot_of_another_owner_is_not_a_new_assistant(self):
        self.refused("уже есть бот", bot=True)
        self.refused("уже есть бот", bot=True, said="first")
        self.assertIs(self.decide(bot=True, said="moved"), False)

    def test_what_is_written_is_not_changed_by_a_flag(self):
        first_install.write(self.root, True, "1")
        self.lived_in()
        self.assertIsNone(self.decide())   # interrupted and repeated: still new
        self.assertIsNone(self.decide(said="first"))
        self.refused("уже записано", said="moved")
        self.path.unlink()
        first_install.write(self.root, False, "1")
        self.assertIsNone(self.decide(said="moved"))
        self.refused("уже записано", said="first")
        self.put("{")
        self.assertIsNone(self.decide())
        self.refused("уже записано", said="moved")


class Runs(Folder):
    """setup up to the first plugin; what BB and the server answer is the test's."""
    PREFLIGHT, PROVIDERS, QUESTIONS, SIGNED = [], [{"id": "codex", "available": True}], [], True

    def run_setup(self, *extra, projects=(), plugins=(), tty=False, answers=()):
        self.calls, self.seen = [], []

        def fake_bb(*args):
            self.calls.append(args)
            if args == ("machine", "list"):
                return [{"id": "host", "status": "connected"}]
            if args == ("plugin", "list"):
                return {"plugins": list(plugins)}
            if args == ("project", "list"):
                return list(projects)
            if args == ("provider", "list"):
                return self.PROVIDERS
            if args == ("status",):
                return {"dataDir": str(self.root.parent / "data")}
            if args[:3] == ("plugin", "rpc", "call"):
                return {"owner": 7, "chatBindings": []}
            if args[:2] == ("plugin", "install"):
                self.seen.append(first_install.read(self.root))
                raise SystemExit("stopped at the first plugin")
            raise AssertionError(args)
        argv = ["setup.py", "--workspace", str(self.root), "--machine", "host", *extra]
        asked = iter(answers)
        with patch.object(sys, "argv", argv), patch.object(setup, "bb", fake_bb), \
                patch.object(setup, "at_terminal", lambda: tty), patch("builtins.input", lambda text="": next(asked)), \
                patch.object(setup.completeness, "questions", return_value=self.QUESTIONS), \
                patch.object(setup.completeness.agent_for_a_new_one, "__defaults__", (lambda command: self.SIGNED,)), \
                patch.object(setup.completeness, "facts_of", return_value=(None, MagicMock())), \
                patch.object(setup.completeness, "standing", return_value={}), \
                (patch.object(setup.completeness, "preflight", return_value=[]) if self.PREFLIGHT is not None else contextlib.nullcontext()), \
                self.assertRaises(SystemExit) as stop:
            setup._main()   # without the lock of the account the tests run under
        return str(stop.exception)


class Installer(Runs):
    """The record is written after the confirmation and before the first plugin; what stops earlier leaves nothing."""
    def test_a_new_one_is_written_down_before_the_first_plugin(self):
        self.assertIn("stopped at the first plugin", self.run_setup("--yes"))
        self.assertEqual([one["first"] for one in self.seen], [True])
        self.assertEqual(self.seen[0]["version"], setup.own_version(PACKAGE))
        self.run_setup("--yes")   # repeated after the stop
        self.assertEqual([one["first"] for one in self.seen], [True])

    def test_not_confirmed_leaves_no_record(self):
        self.assertIn("confirmation", self.run_setup())
        self.assertFalse(self.path.exists())

    def test_not_written_installs_nothing(self):
        with patch.object(first_install.os, "link", side_effect=OSError(28, "No space left on device")):
            text = self.run_setup("--yes")
        self.assertIn("Ничего не поставлено", text)
        self.assertIn("No space left", text)
        self.assertIn(str(self.path), text)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.seen, [])

    def test_a_folder_with_something_is_refused_or_asked(self):
        self.lived_in()
        self.assertIn("--moved", self.run_setup("--yes"))
        self.assertEqual(self.seen, [])
        self.run_setup("--yes", "--moved")
        self.assertEqual([one["first"] for one in self.seen], [False])
        self.path.unlink()
        self.run_setup("--yes", tty=True, answers=["впервые"])
        self.assertEqual([one["first"] for one in self.seen], [True])

    def test_one_that_stands_gets_no_record(self):
        self.lived_in()
        projects = [{"id": "p", "sources": [{"hostId": "host", "path": str(self.root.resolve())}]}]
        self.run_setup("--yes", projects=projects)
        self.assertEqual(self.seen, [None])
        self.assertIn("уже стоит", self.run_setup("--yes", "--moved", projects=projects))

    def test_the_flags_are_for_an_assistant(self):
        for flag in ("--first-install", "--moved"):
            self.assertIn("are for an assistant", self.run_setup("--yes", "--kind", "employee", flag))


class Guard(unittest.TestCase):
    def test_the_guard_stays_closed_when_the_record_is_lost(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = setup.install_guest_guard(PACKAGE, root, "/data/bb").with_name("guest-thread-guard.json")
        self.assertNotIn("ownerOnly", json.loads(settings.read_text()))
        setup.install_guest_guard(PACKAGE, root, "/data/bb", owner_only=True)
        setup.install_guest_guard(PACKAGE, root, "/data/bb")   # lost by the next run
        self.assertIs(json.loads(settings.read_text())["ownerOnly"], True)


class Light(Runs):
    """A new assistant is held only by what it cannot answer without; the rest is a list at the end."""
    PROBLEMS = [("speech, pdf", "root", "служба сервера не стоит", "администратор"), ("context-mode", "node-version", "Node не найден", "")]

    def test_what_is_missing_on_the_server_does_not_hold_it(self):
        with patch.object(setup.completeness, "preflight", return_value=self.PROBLEMS), patch("builtins.print") as said:
            self.assertIn("stopped at the first plugin", self.go("--yes"))
        self.assertIn("Установка идёт дальше", " ".join(str(c.args[0]) for c in said.call_args_list if c.args))

    def go(self, *extra, **kwargs):
        """run_setup with its own answer to the preflight left to the test."""
        with patch.object(self, "PREFLIGHT", None):
            return self.run_setup(*extra, **kwargs)

    def test_one_carried_over_is_measured_in_full(self):
        self.lived_in()
        with patch.object(setup.completeness, "preflight", return_value=self.PROBLEMS):
            self.assertIn("не выполнены предусловия", self.go("--yes", "--moved"))
        self.assertFalse(self.path.exists())

    def test_without_an_agent_it_works_on_nothing_starts(self):
        for providers in ([], [{"id": "codex", "available": False}], {"providers": []}, [{"id": "acp-other", "available": True}]):
            with patch.object(self, "PROVIDERS", providers):
                self.assertIn("нет ни Codex, ни Claude Code", self.run_setup("--yes"))
        with patch.object(self, "SIGNED", False):
            self.assertIn("вход не выполнен: Codex – codex login", self.run_setup("--yes"))
        self.assertFalse(self.path.exists())
        with patch.object(self, "SIGNED", None):
            self.assertIn("stopped at the first plugin", self.run_setup("--yes"))

    def test_one_signed_in_agent_is_enough(self):
        both = [{"id": "codex", "available": True}, {"id": "claude-code", "available": True}]

        def said(codex, claude):
            return setup.completeness.agent_for_a_new_one(both, wanted, lambda command: {"codex": codex, "claude": claude}[command[0]])
        wanted = ""
        for pair, agent in (((True, False), ""), ((True, True), ""), ((True, None), ""), ((None, True), "claude-code"), ((False, True), "claude-code")):
            self.assertEqual(said(*pair), ("", "", agent))   # BB takes Codex by itself: another agent has to be named
        self.assertIn("Claude Code не проверен", said(False, None)[1])
        self.assertIn("claude auth login", said(False, False)[0])
        wanted = "codex"   # named, or the assistant works on it already: signed in elsewhere is not enough
        self.assertEqual(said(True, False), ("", "", ""))
        self.assertIn("--provider claude-code", said(False, True)[0])
        self.assertNotIn("--provider", said(False, False)[0])
        self.assertIn("Codex не проверен", said(None, True)[1])
        wanted = "claude-code"
        self.assertEqual(said(False, True), ("", "", ""))
        wanted = "pi"
        self.assertIn("pi не проверен", said(True, True)[1])

    def test_the_agent_an_assistant_works_on(self):
        rows = [{"id": "a", "createdAt": 1, "providerId": "codex"}, {"id": "b", "createdAt": 2, "providerId": "claude-code"}]

        def bb(*args):
            return {"thread": rows[0]} if args[1] == "show" else rows
        at_work = setup.completeness.agent_at_work
        self.assertEqual(at_work(bb, "p", "a"), "codex")          # the owner's conversation
        self.assertEqual(at_work(bb, "p"), "claude-code")         # the last one begun
        self.assertEqual(at_work(lambda *args: [], "p"), "codex")   # BB's own choice
        self.assertEqual(at_work(MagicMock(side_effect=OSError), "p", "a"), "")

    def test_the_agent_is_asked_and_its_words_are_not_shown(self):
        program = self.root / "agent"

        def answer(text):
            program.write_text(f"#!/bin/sh\n{text}\n")
            program.chmod(0o755)
            return setup.completeness.signed_in(("agent", "status"), lambda name: str(program))
        with patch("builtins.print") as printed:
            self.assertIs(answer("echo ann@example.com; exit 0"), True)
            self.assertIs(answer("echo no >&2; exit 1"), False)
            self.assertIsNone(answer("exit 2"))   # an older one without this command
        printed.assert_not_called()
        self.assertIsNone(setup.completeness.signed_in(("fp-no-such-agent", "status"), lambda name: None))

    def test_questions_are_asked_at_a_terminal_and_listed_without_one(self):
        question = [{"name": "agent-mail", "question": "Почта?", "recommended": "yes"}]
        with patch.object(self, "QUESTIONS", question):
            self.assertIn("нет ответа на вопросы модулей", self.run_setup("--yes"))
            asked = []
            with patch.object(setup, "ask_module", side_effect=lambda q: asked.append(q) or ("no", None, None)):
                self.run_setup("--yes", tty=True)
        self.assertEqual([q["name"] for q in asked], ["agent-mail"])

    def test_a_paid_key_nobody_has_is_not_advised(self):
        registry = {"mail": {"setting": {"env": "FP_TEST_KEY", "file": "~/.secrets/key"}}, "drive": {}}
        asked = [{"name": "mail", "question": "", "recommended": "yes"}, {"name": "drive", "question": "", "recommended": "yes"}]

        def advised():
            return [q["recommended"] for q in setup.completeness.without_a_key(asked, registry, self.root)]
        self.assertEqual(advised(), ["no", "yes"])
        with patch.dict(os.environ, {"FP_TEST_KEY": "x"}):
            self.assertEqual(advised(), ["yes", "yes"])
        (self.root / ".secrets").mkdir()
        (self.root / ".secrets" / "key").write_text("x")
        self.assertEqual(advised(), ["yes", "yes"])

    def test_node_of_the_terminal_is_shown_with_its_place(self):
        node = self.root / ".nvm" / "node"
        node.parent.mkdir()
        node.write_text("#!/bin/sh\necho v24.15.1\n")
        node.chmod(0o755)
        found = setup.completeness.terminal_node(self.PROBLEMS, "24.15.0", lambda name: str(node))
        self.assertEqual(found[0], self.PROBLEMS[0])
        self.assertIn(f"Node 24.15.1 есть ({node})", found[1][2])
        self.assertIn("после смены версии", found[1][2])
        self.assertEqual(setup.completeness.terminal_node(self.PROBLEMS, "24.16.0", lambda name: str(node)), self.PROBLEMS)
        self.assertEqual(setup.completeness.terminal_node(self.PROBLEMS, "24.15.0", lambda name: None), self.PROBLEMS)

    def test_the_end_says_what_is_not_there_and_what_to_do_next(self):
        registry = {"pdf": {"what": "PDF"}, "gh": {"what": "GitHub"}, "bridge": {"what": "Мост", "core": True}}
        report = {"missing": [{"name": "pdf", "state": "absent", "broken": False, "why": "не стоит"},
                              {"name": "gh", "state": "absent", "broken": False, "why": "нужен вход"}]}
        self.assertEqual(setup.completeness.core_missing(report, registry), [])
        text = setup.completeness.render_new(report, registry, self.PROBLEMS, False, "ann")
        for words in ("Чего пока нет (2)", "pdf – PDF", "sudo python3 setup.py server-modules --account ann\n", "нужен вход", "ГОТОВ К ШАГУ 3", "только вам"):
            self.assertIn(words, text)
        self.assertIn("УСТАНОВКА ЗАКОНЧЕНА", setup.completeness.render_new({"missing": []}, registry, [], True, "ann"))
        report["missing"].append({"name": "bridge", "state": "absent", "broken": False, "why": "не стоит"})
        self.assertEqual(setup.completeness.core_missing(report, registry), ["bridge"])

    def test_the_advice_is_what_really_helps(self):
        registry = {name: {"what": f"{name} (С10, С20)"} for name in ("gh", "backup", "docker", "updates-executor", "browser", "reading", "codex-cli")}
        row = {"state": "absent", "broken": False, "why": "не стоит"}
        report = {"expected": 9, "missing": [dict(row, name=name) for name in ("gh", "backup", "docker", "updates-executor", "codex-cli")]
                  + [dict(row, name="browser", state="error", broken=True, why="диск переполнен"), dict(row, name="reading", state="error", broken=True, why="venv")]}
        report = setup.completeness.for_one(report)
        self.assertEqual(report["expected"], 7)
        problems = [("browser", "user-manager", "нет systemd", ""), ("reading", "python-venv", "поставьте python3-venv", "")]
        text = "\n".join(setup.completeness.optional_lines(report, registry, problems, "ann"))
        for words in ("Не работает (2)", "причина: диск переполнен", "как поставить: поставьте python3-venv", "sudo apt install gh", "npm install -g @openai/codex", "остановите BB"):
            self.assertIn(words, text)
        for words in ("docker", "updates-executor", "нет systemd", "С10", "повторите установку"):
            self.assertNotIn(words, text)

    def test_the_step_that_remains_is_said_when_the_bot_is_paired(self):
        said = [setup.completeness.render_new({"missing": []}, {}, [], paired, "ann", left="Остался шаг 5") for paired in (True, False)]
        self.assertIn("Остался шаг 5", said[0])
        self.assertNotIn("Остался шаг 5", said[1])   # first things first
        with patch.object(setup.shutil, "which", lambda program: None):
            self.assertEqual(setup.guard_step(PACKAGE, self.root), "")   # no Codex here

    def test_a_part_without_a_sign_in_is_something_to_add(self):
        row = {"name": "image-gen", "state": "needs_login", "broken": True, "why": "no login"}
        report = {"missing": [row], "expected": 1}
        registry = {"image-gen": {"what": "картинки"}}
        said = "\n".join(setup.completeness.optional_lines(setup.completeness.for_one(report), registry, [], "ann"))
        self.assertNotIn("Не работает", said)
        self.assertNotIn("no login", said)
        self.assertIn("codex login", said)
        stopped = dict(row, state="error")
        self.assertTrue(setup.completeness.for_one(dict(report, missing=[stopped]))["missing"][0]["broken"])

    def test_the_second_agent_is_not_offered_to_who_has_it(self):
        asked = [{"name": "claude-code", "question": "", "recommended": "no"}]
        for path, left in ((None, 1), ("/usr/bin/claude", 0)):
            self.assertEqual(len(setup.completeness.without_a_key(asked, {"claude-code": {}}, self.root, which=lambda _: path)), left)

    def test_a_stranger_reads_plain_russian(self):
        import plain_ru
        for line in ("Guest thread guard installed and allowed in Codex.", "Owner: the pairing code is good for владелец only.",
                     "Codex ChatGPT apps already off.", "Files in chats: accepted.",
                     "reader: The virtual environment was not created\nbecause of x. Setup goes on; the tools list at the end says what to do."):
            self.assertNotRegex(plain_ru.say(line), "installed|owner|already|accepted|Setup")
        self.assertEqual(plain_ru.say("Something else."), "Something else.")

    def test_the_confirmation_is_in_the_language_asked_for(self):
        for language, reply, words, agreed in (("ru", "да", "Установить", True), ("ru", "", "Установить", False), ("en", "y", "Install", True), ("en", "n", "Install", False)):
            with patch("builtins.input", return_value=reply) as asked:
                self.assertIs(setup.agreed(language), agreed)
            self.assertIn(words, asked.call_args.args[0])


class Confirmed(Folder):
    """The bot can be given an owner only after the platform and the bridge have both said they remember."""
    def confirm(self, platform, bridge=(0, '{"required": true, "people": "closed"}')):
        self.told, asked = [], []

        def fake_bb(*args):
            self.told.append((args[3:5], json.loads(Path(args[-1]).read_text())))
            if isinstance(platform, Exception):
                raise platform
            return platform

        def run(command, **_):
            asked.append(command)
            return subprocess.CompletedProcess(command, bridge[0], bridge[1], "")
        with patch.object(setup, "bb", fake_bb), patch.object(setup.subprocess, "run", run):
            setup.confirm_people(self.root)
        return asked

    def stopped(self, words, *args):
        with self.assertRaises(SystemExit) as stop:
            self.confirm(*args)
        self.assertIn("НЕ ЗАКОНЧЕНА", str(stop.exception))
        self.assertIn(words, str(stop.exception))

    def test_a_new_one_needs_both(self):
        first_install.write(self.root, True, "1")
        self.assertEqual(self.confirm({"required": True}), [["bb", "telegram-projects", "people-gate"]])
        self.assertEqual(self.told, [(("personal-assistant", "installationRecorded"), {"folder": str(self.root)})])
        for answer in (subprocess.CalledProcessError(1, "bb"), {}, None, ValueError("x")):
            self.stopped("платформа", answer)
        for bridge in ((1, ""), (0, ""), (0, "null"), (0, '{"required": false}'), (0, '{"required": 1}'), (2, '{"required": true}')):
            self.stopped("0.9.133", {"required": True}, bridge)

    def test_a_moved_one_does_not_ask_the_bridge(self):
        first_install.write(self.root, False, "1")
        self.assertEqual(self.confirm({"required": False}), [])
        self.assertEqual(len(self.confirm({"required": True})), 1)   # the platform remembers it was new

    def test_a_broken_record_stops_setup(self):
        self.put("{")
        self.stopped("испорчена", {"required": True})
        self.assertEqual(self.told, [])

    def test_an_older_bridge_does_not_start_a_new_one(self):
        def arrive(version):
            installed = {"telegram-projects": {"version": version}} if version else {}
            with patch.object(setup, "bb", lambda *a: {"owner": None, "chatBindings": []}):
                return setup.arrival_of(MagicMock(arrival=None), self.root, True, installed, PACKAGE)
        self.assertIs(arrive(None), True)
        self.assertIs(arrive("0.9.133"), True)
        for version in ("0.9.132", "0.9.9", "0.10"):
            with self.assertRaises(SystemExit) as stop:
                arrive(version)
            self.assertIn("НЕ НАЧАТА", str(stop.exception))
        self.assertFalse(self.path.exists())


class Acceptance(Folder):
    OPEN, CLOSED = {"required": False, "state": "open", "missing": []}, {"required": True, "state": "closed", "missing": ["release"]}

    def setUp(self):
        super().setUp()
        self.home = self.root.parent / "home"
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(self.home / ".codex")}))
        self.guard(True)

    def guard(self, closed, root=None):
        return setup.install_guest_guard(PACKAGE, root or self.root, "/data/bb", user_level=True, home=self.home, owner_only=closed).with_suffix(".json")

    def row(self, gate, keeps=True, report=None):
        def bb(*args):
            self.assertEqual(json.loads(Path(args[-1]).read_text()), {})
            if gate is None:
                raise subprocess.CalledProcessError(1, "bb")
            return gate
        row = acceptance.check_people(self.root, bb, report, lambda: keeps, self.home)
        return row and (row["state"], row["text"])

    def test_one_that_stood_before(self):
        self.assertIsNone(self.row(self.OPEN))
        self.assertEqual(self.row(None)[0], acceptance.UNCHECKED)
        for part in ("missing", "later", "no"):
            self.assertEqual(self.row(self.OPEN, report={part: [{"name": "bb-isolation"}]})[0], acceptance.OWNER)
        self.assertIsNone(self.row(self.OPEN, report={"later": [{"name": "backup"}], "missing": [], "no": []}))

    def test_a_new_one_is_kept_by_both(self):
        first_install.write(self.root, True, "1")
        self.assertEqual(self.row(self.CLOSED)[0], acceptance.OK)
        self.assertIn("мост", self.row(self.CLOSED, keeps=False)[1])
        for gate, keeps in ((self.CLOSED, False), (self.OPEN, True), (None, True)):
            self.assertEqual(self.row(gate, keeps)[0], acceptance.FAIL)

    def test_the_guard_of_a_new_one_says_the_owner_only(self):
        first_install.write(self.root, True, "1")
        settings = self.guard(True)
        whole = settings.read_text()
        for text in ('{"dataDir": "/data/bb"}', '{"dataDir": "/data/bb", "ownerOnly": "true"}', "{", "[]"):
            settings.write_text(text)
            state, said = self.row(self.CLOSED)
            self.assertEqual(state, acceptance.FAIL, text)
            self.assertIn(".codex/hooks.json", said)
        settings.unlink()
        self.assertEqual(self.row(self.CLOSED)[0], acceptance.FAIL)
        settings.write_text(whole)
        self.assertEqual(self.row(self.CLOSED)[0], acceptance.OK)
        for place, state in ((self.root, acceptance.FAIL), (self.home, acceptance.OK)):   # the account has none without folders of conversations
            for config in (place / ".claude/settings.json", place / ".codex/hooks.json"):
                stood = config.read_text()
                config.write_text("{}")
                self.assertEqual(self.row(self.CLOSED)[0], state, config)
                config.unlink()
                self.assertEqual(self.row(self.CLOSED)[0], state, config)
                config.write_text("{")
                self.assertEqual(self.row(self.CLOSED)[0], acceptance.FAIL, config)
                config.write_text(stood)

    def test_a_guard_of_the_project_alone(self):
        first_install.write(self.root, True, "1")
        for name in (".claude/settings.json", ".codex/hooks.json"):
            (self.home / name).unlink()
        self.assertEqual(self.row(self.CLOSED)[0], acceptance.OK)

    def test_another_guard_in_the_account(self):
        first_install.write(self.root, True, "1")
        other = self.guard(False, self.root.parent / "other")
        self.assertEqual(self.row(self.CLOSED)[0], acceptance.OK)   # ours stands beside it, and one refusal is enough
        account = self.home / ".claude/settings.json"
        account.write_text(account.read_text().replace(str(self.root), str(self.root.parent / "other")))
        self.assertEqual(self.row(self.CLOSED)[0], acceptance.FAIL)
        other.write_text('{"ownerOnly": true}')
        self.assertEqual(self.row(self.CLOSED)[0], acceptance.OK)

    def test_the_guard_of_one_that_stood_before_is_not_asked(self):
        self.guard(True).write_text('{"dataDir": "/data/bb"}')
        self.assertIsNone(self.row(self.OPEN))
        first_install.write(self.root, False, "1")
        self.assertIsNone(self.row(self.OPEN))

    def test_lost_or_broken_is_red(self):
        lost = {"required": False, "state": "broken", "missing": ["record"]}
        self.assertEqual(self.row(lost)[0], acceptance.FAIL)
        self.assertNotIn("закрыты", self.row(lost)[1])
        self.assertIn("закрыты", self.row({"required": True, "state": "closed", "missing": ["record", "release"]})[1])
        self.put("{")
        self.assertEqual(self.row(self.OPEN)[0], acceptance.FAIL)


if __name__ == "__main__":
    unittest.main()
