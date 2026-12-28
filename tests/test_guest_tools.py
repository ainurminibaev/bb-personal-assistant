"""The organisation's own working tools: the list the installation writes and how the guard and the acceptance read it."""
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import acceptance  # noqa: E402
import completeness  # noqa: E402

spec = importlib.util.spec_from_file_location("guest_guard_tools", ROOT / "hooks" / "guest-thread-guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
TOOLS = {"commands": ["board-tasks"], "sockets": ["/run/board/board.sock"], "keyFiles": ["/etc/board/token"]}


class GuestTools(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.source = self.top / "guest-tools.json"
        self.source.write_text(json.dumps(TOOLS))
        self.etc = self.top / "etc"

    def put(self, uid=os.getuid()):
        return completeness.put_guest_tools(uid, self.source, self.etc)

    def test_the_list_is_put_once_and_the_rest_of_the_file_stays(self):
        self.etc.mkdir()
        path = self.etc / f"{os.getuid()}.json"
        path.write_text('{"guestSecrets": ["TRACKER_API_KEY"]}')
        self.assertTrue(self.put())
        self.assertEqual(json.loads(path.read_text()), {"guestSecrets": ["TRACKER_API_KEY"], "workTools": TOOLS})
        self.assertEqual((path.stat().st_mode & 0o777, self.put(), len(list(self.etc.iterdir()))), (0o644, False, 1))

    def test_named_guest_threads_stay_until_they_are_taken_away(self):
        path = self.etc / f"{os.getuid()}.json"
        named = {"thr_window": ["board-tasks"]}
        for source, kept in (({**TOOLS, "guestThreads": named}, named), (TOOLS, named), ({"workTools": TOOLS, "guestThreads": {}}, {})):
            self.source.write_text(json.dumps(source))
            self.put()
            self.assertEqual(json.loads(path.read_text()), {"workTools": TOOLS, "guestThreads": kept})
            self.assertFalse(self.put())
        linked = {"tools": [{"name": "Трекер", "connections": ["tracker"]}], "guestThreads": {"thr_window": ["connection:tracker"]}}
        self.source.write_text(json.dumps(linked)); self.put()
        self.assertEqual(json.loads(path.read_text())["guestThreads"], linked["guestThreads"])
        for wrong in ({"thr_window": ["connection:tracker"]}, {"thr_window": ["other"]}, {"window": []}, {"THR_window": []}, {"thr_window": "board-tasks"}, []):
            self.source.write_text(json.dumps({**TOOLS, "guestThreads": wrong}))
            with self.assertRaises(ValueError):
                self.put()

    def test_a_misspelled_field_of_the_server_is_named(self):
        self.put()
        path = self.etc / f"{os.getuid()}.json"
        path.write_text(json.dumps({"workTools": TOOLS, "guestThread": {"thr_window": ["board-tasks"]}}))
        with self.assertRaisesRegex(ValueError, "guestThread"):
            self.put()
        (self.top / "employee").mkdir()
        (self.top / "employee" / "guest-tools.json").write_text(json.dumps(TOOLS))

        def row():
            with patch.object(acceptance, "guest_folders", return_value=["/x"]):
                return acceptance.check_guest_tools(self.top / "employee", None, lambda *a, **k: SimpleNamespace(
                    stdout=json.dumps({"count": 1, "tools": TOOLS, "wrong": []})), self.etc)
        self.assertIn("незнакомые поля: guestThread", row()["text"])
        path.write_text(json.dumps({"workTools": TOOLS, "guestThreads": {"thr_window": ["board-tasks"]}}))
        self.assertIn("guestThreads", row()["text"])
        self.source.write_text(json.dumps({**TOOLS, "guestThreads": {"thr_window": ["board-tasks"]}}))
        (self.top / "employee" / "guest-tools.json").write_text(self.source.read_text())
        self.assertEqual(row()["state"], acceptance.OK)

    def test_the_same_list_mends_the_rights_of_the_file(self):
        self.put()
        path = self.etc / f"{os.getuid()}.json"
        for one, mode, right in ((path, 0o666, 0o644), (self.etc, 0o777, 0o755)):
            one.chmod(mode)
            self.assertTrue(self.put())
            self.assertEqual((one.stat().st_mode & 0o777, self.put()), (right, False))

    def test_a_wrong_list_is_named_and_nothing_is_written(self):
        for wrong in ([], {"command": []}, {"commands": "x"}, {"commands": ["/bin/x"]}, {"commands": ["board tasks"]}, {"commands": [".tool"]}, {"commands": ["a:b"]}, {"keyFiles": ["/etc/x/"]}, {"sockets": ["run/x"]}):
            self.source.write_text(json.dumps(wrong))
            with self.assertRaises(ValueError):
                self.put()
        self.assertFalse(self.etc.exists())

    def test_a_wrong_list_does_not_replace_the_one_that_stands(self):
        self.put()
        path = self.etc / f"{os.getuid()}.json"
        before = path.read_bytes()
        self.source.write_text('{"commands": ["board tasks"]}')
        with self.assertRaises(ValueError):
            self.put()
        self.assertEqual(path.read_bytes(), before)
        path.write_text("{")
        self.source.write_text(json.dumps(TOOLS))
        with self.assertRaisesRegex(ValueError, "не разбирается"):
            self.put()

    @unittest.skipIf(os.getuid(), "the list belongs to root")
    def test_the_guard_reads_what_was_put(self):
        self.put()
        with patch.object(guard, "GUEST_SECRETS_DIR", str(self.etc)):
            self.assertEqual(guard.organisation_tools(), {**TOOLS, "gitRemotes": []})
            self.assertEqual(guard.guest_secrets(), [])
        with patch.object(guard, "GUEST_SECRETS_DIR", str(self.top / "none")):
            self.assertEqual(guard.organisation_tools(), {"commands": [], "sockets": [], "keyFiles": [], "gitRemotes": []})

    @unittest.skipIf(os.getuid(), "the list belongs to root")
    def test_a_conversation_fed_by_another_program_is_a_guest_one_with_its_named_command_only(self):
        data, work = self.top / "data", self.top / "work"
        (data / "plugins" / "telegram-projects").mkdir(parents=True); work.mkdir(); (work / "AGENTS.md").write_text("x")
        with contextlib.closing(sqlite3.connect(data / "bb.db")) as con, con:
            con.execute("create table events(thread_id text, provider_thread_id text)")
            con.execute("create table environments(id text primary key, path text)")
            con.execute("create table threads(id text primary key, parent_thread_id text, project_id text, environment_id text)")
            con.execute("insert into environments values('e', ?)", (str(work),))
            for one, parent in (("thr_window", None), ("thr_part", "thr_window"), ("thr_owner", None)):
                con.execute("insert into threads values(?,?,'p','e')", (one, parent)); con.execute("insert into events values(?,?)", (one, "s-" + one[4:]))
        with contextlib.closing(sqlite3.connect(data / "plugins" / "telegram-projects" / "data.db")) as con, con:
            con.execute("create table state(key text primary key, value text)")
            con.execute("insert into state values('rights:install-kind', '\"employee\"')")
        self.etc.mkdir(mode=0o755)
        listed = self.etc / f"{os.getuid()}.json"
        listed.write_text(json.dumps({"workTools": {"commands": ["board-tasks", "store-admin"]}, "guestThreads": {"thr_window": ["board-tasks", "connection:my-tracker"]}}))
        listed.chmod(0o644)

        def call(session, tool, given):
            for kept in (guard.NAMED, guard.OWNERS, guard.ASKED):
                kept.clear()
            for kept in self.top.glob("c-*"):   # what an earlier call found out is not the list
                kept.unlink()
            said, event = io.StringIO(), {"session_id": session, "tool_name": tool, "tool_input": given, "cwd": str(work)}
            with patch("sys.stdin", io.StringIO(json.dumps(event))), patch("sys.argv", ["guard"]), contextlib.redirect_stderr(said):
                return guard.main(), said.getvalue()

        run = lambda text: ("Bash", {"command": text})
        opened = [run("board-tasks overview"), run("board-tasks card A-1 | jq .id"), run("ls"), run("bb status"), run("cat AGENTS.md"),
                  ("mcp__my-tracker__get_task", {"id": "1"}), ("mcp__my_tracker__set_task", {"id": "1"})]
        closed = [run(text) for text in ("store-admin list", "bb tools search x", "bb telegram-projects search-history x", "bb telegram-projects send --person owner --text x",
                  "bb personal-assistant case list --all", "bb personal-assistant case list --here", "bb thread log thr_owner", "bb thread tell thr_owner x", "vallis-browser open https://example.org/", "vallis-commitments list --chat -100",
                  "echo x >> AGENTS.md")] + [("mcp__tracker__get_task", {"id": "1"}), ("mcp__bb-bridge__telegram_conversation_archive", {"query": "x"}),
                  ("mcp__bb-bridge__image_generate", {"prompt": "x"}), ("mcp__bb-bridge__tool_call", {"tool": "a/b.c", "arguments": {}})]
        with patch.object(guard, "GUEST_SECRETS_DIR", str(self.etc)), patch.object(guard, "data_dir_setting", return_value=str(data)), \
                patch.object(guard, "owners_turn", wraps=guard.owners_turn), patch.object(guard, "cache_path", lambda one: str(self.top / ("c-" + one))), \
                patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.top), "PATH": "/usr/bin:/bin", "HOME": str(self.top)}, clear=True):
            for session in ("s-window", "s-part"):
                for one in opened:
                    self.assertEqual(call(session, *one)[0], 0, (session, one, call(session, *one)[1]))
                for one in closed:
                    self.assertEqual(call(session, *one)[0], 2, (session, one))
            self.assertIn("ask the agent in the messenger", call("s-window", *closed[1])[1].replace("ask the \"\n", ""))
            for one in (*opened, *closed):
                self.assertEqual(call("s-owner", *one)[0], 0, ("the owner's own thread", one))
            self.assertEqual(guard.organisation_check([])["threads"], {"thr_window": ["board-tasks", "connection:my-tracker"]})
            # A list that is wrong opens nothing, and does not make the conversation the owner's.
            for wrong in (json.dumps({"guestThreads": {"window": "x", "thr_window": ["board-tasks"]}}), json.dumps({"guestThreads": {"thr_window ": ["board-tasks"]}}),
                          json.dumps({"guestThreads": {"window": "thr_window"}}), json.dumps({"guestThreads": {"thr_window": ["bad name!", "board-tasks"]}}),
                          json.dumps({"guestThreads": {"thr_window": "x"}}), '{"guestThreads": {"thr_window": ['):
                listed.write_text(wrong)
                self.assertTrue(guard.organisation_check([])["unreadable"])
                for one in (closed[1], closed[6], closed[-4]):
                    self.assertEqual(call("s-window", *one)[0], 2, (wrong, one))
                self.assertEqual(call("s-owner", *closed[6])[0], 0 if wrong.endswith("}") else 2, wrong)   # cut short, it may have named more
            right = {"thr_window": ["board-tasks"]}
            for wrong in (json.dumps({"guestThread": right}).encode(), json.dumps({"guestthreads": right}).encode(), json.dumps({"guestThreads": right}).encode("utf-16"),
                          json.dumps({"guestThreads": {"THR_window": []}}).encode(), json.dumps({"guestThreads": {"xthr_window": []}}).encode()):
                listed.write_bytes(wrong)
                for one in (closed[1], closed[6], closed[-4]):
                    self.assertEqual(call("s-window", *one)[0], 2, (wrong, one))
                self.assertEqual(call("s-owner", *closed[6])[0], 0, wrong)
            # A list that is there and cannot be read says nothing about any conversation the bridge does not know.
            with patch.object(guard, "open", side_effect=lambda path, *a, **k: (_ for _ in ()).throw(PermissionError(path)) if str(path) == str(listed) else open(path, *a, **k), create=True):
                for one in (closed[1], closed[6], closed[-4]):
                    self.assertEqual(call("s-window", *one)[0], 2, one)
                with contextlib.closing(sqlite3.connect(data / "plugins" / "telegram-projects" / "data.db")) as con, con:
                    con.execute("insert into state values('chat:binding:0', ?)", (json.dumps({"threadId": "thr_owner"}),))
                self.assertEqual(call("s-owner", *closed[6])[0], 0, "the owner's own chat is known to the bridge")
            for wrong in ('{"guestThreads": {"thr_win', '{"guestSecrets": [], "guestThr', '{"guestThreads": {"thr_other": [], "thr_wi'):
                listed.write_text(wrong)
                self.assertEqual(call("s-window", *closed[6])[0], 2, wrong)
                self.assertEqual(call("s-owner", *closed[6])[0], 0, wrong)

    def test_running_a_command_differs_from_naming_it(self):
        for text in ("board-tasks order", "cd docs && board-tasks order | head"):
            self.assertTrue(guard.organisation_command(text, ["board-tasks"]), text)
        for text in ("rg board-tasks docs", "git commit -m 'board-tasks: words'", "cat docs/board-tasks.md", "ls"):
            self.assertFalse(guard.organisation_command(text, ["board-tasks"]), text)

    def test_the_acceptance_shows_the_list(self):
        def row(said):
            with patch.object(acceptance, "guest_folders", return_value=["/x"]):
                return acceptance.check_guest_tools(self.top / "employee", None, lambda *a, **k: SimpleNamespace(stdout=said))
        self.assertIsNone(row('{"count": 0, "wrong": []}'))
        self.assertEqual(row('{"count": 3, "wrong": []}')["state"], acceptance.OK)
        self.assertEqual(row('{"count": 3, "wrong": ["команды x нет"]}')["state"], acceptance.FAIL)
        self.assertEqual(row("")["state"], acceptance.FAIL)
        (self.top / "employee").mkdir()
        (self.top / "employee" / "guest-tools.json").write_text(json.dumps(TOOLS))
        self.assertEqual(row(json.dumps({"count": 3, "tools": TOOLS, "wrong": []}))["state"], acceptance.OK)
        self.assertEqual(row('{"count": 0, "tools": {}, "wrong": []}')["state"], acceptance.FAIL)


if __name__ == "__main__":
    unittest.main()
