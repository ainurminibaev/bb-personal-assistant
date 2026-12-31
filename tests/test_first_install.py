"""С188: a new assistant works with its owner only; that it is new is written down first and never guessed."""
import json, os, subprocess, sys, tempfile, unittest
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


class Installer(Folder):
    """The record is written after the confirmation and before the first plugin; what stops earlier leaves nothing."""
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
                return [{"id": "codex", "available": True}]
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
                patch.object(setup.completeness, "questions", return_value=[]), \
                patch.object(setup.completeness, "facts_of", return_value=(None, MagicMock())), \
                patch.object(setup.completeness, "standing", return_value={}), \
                patch.object(setup.completeness, "preflight", return_value=[]), \
                self.assertRaises(SystemExit) as stop:
            setup._main()   # without the lock of the account the tests run under
        return str(stop.exception)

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

    def row(self, gate, keeps=True, report=None):
        def bb(*args):
            self.assertEqual(json.loads(Path(args[-1]).read_text()), {})
            if gate is None:
                raise subprocess.CalledProcessError(1, "bb")
            return gate
        row = acceptance.check_people(self.root, bb, report, lambda: keeps)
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

    def test_lost_or_broken_is_red(self):
        lost = {"required": False, "state": "broken", "missing": ["record"]}
        self.assertEqual(self.row(lost)[0], acceptance.FAIL)
        self.assertNotIn("закрыты", self.row(lost)[1])
        self.assertIn("закрыты", self.row({"required": True, "state": "closed", "missing": ["record", "release"]})[1])
        self.put("{")
        self.assertEqual(self.row(self.OPEN)[0], acceptance.FAIL)


if __name__ == "__main__":
    unittest.main()
