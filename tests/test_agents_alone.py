"""С185: in a turn where agents alone speak, a call of a connected tool that deletes something or gives access waits for a
person; every other call, and every turn with a person in it, goes as before. All the names here are made up."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import acceptance, organization, setup   # noqa: E401, E402
import test_guest_thread_guard as fixture   # noqa: E402

spec = importlib.util.spec_from_file_location("guard_of_deeds", ROOT / "hooks" / "guest-thread-guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

A_PERSON = [  # (tool, what it is given): a person decides
    ("delete_page", {}), ("set_access", {}), ("get_or_set_access", {}), ("check_and_grant_permission", {}), ("share_sheet", {}), ("remove_everyone", {}),
    ("board", {"action": "delete"}), ("board", {"action": "list_delete"}), ("board", {"action": "deleteByFilter"}), ("board", {"op": "trash"}),
    ("board", {"actions": ["delete"]}), ("board", {"action": ["add", "delete"]}), ("board", {"operations": [{"type": "delete"}]}),
    ("board", {"operations": [{"type": "grant"}]}), ("board", {"type": "delete"}), ("board", {"http_method": "DELETE"}), ("board", {"status": "deleted"}),
    ("board", {"deleted": True}), ("board", {"deleted": 1}), ("board", {"deleted": "true"}), ("board", {"deleted": "yes"}), ("board", {"trashed": True}),
    ("board", {"clear_values": True}), ("board", {"requests": [{"deleteSheet": {}}]}), ("board", {"requests": [{"deleteSheet": {}, "x": 1}]}),
    ("board", {"requests": {"deleteSheet": {}}}), ("board", {"requests": [{"addPermission": {"who": 1}}]}), ("board", {"body": '{"action":"delete"}'}),
    ("api_request", {"body": '{"items":[{"action":"delete"}]}'}), ("api_request", {"path": "things/5/delete"}), ("batch", {"cmd": {"a": "thing.delete?id=1"}}),
    ("batch", {"cmd": ["thing.list", "thing.delete?id=1"]}), ("call", {"method": "thing.item.delete"}), ("board", {"action": "setOwner"}),
    ("board", {"action": "user_add"}), ("members", {"action": "update"}), ("staff", {"action": "transfer"}), ("staff", {"action": "dismiss"}),
    ("disk", {"action": "file_getExternalLink"}), ("disk", {"action": "get_public_url"}), ("papers", {"action": "document_enable"}), ("cards", {"action": "merge"}),
    ("cards", {"action": "details_reset"}), ("letters", {"action": "message_removecrmactivity"}), ("events", {"action": "unbind"}),
    ("update_file", {"writers_can_share": True}), ("update_file", {"copy_requires_writer_permission": False}), ("update_file", {"permissions": [{"who": 1}]}),
    ("board", {"a": {"b": {"c": [{"permanent": True, "action": "delete"}]}}}),
    *((f"{verb}_rows", {}) for verb in ("erase", "wipe", "drop", "truncate", "prune", "expunge", "uninstall", "discard", "del", "rm", "deletes", "deleting", "deletion")),
    ("empty_trash", {}), ("folder_empty", {}), ("bulkdelete", {}), ("deletemany", {}), ("board", {"action": "bulkremove"}), ("board", {"empty_trash": True}),
    ("make_public", {}), ("set_visibility", {"visibility": "public"}), ("update_page", {"public": True}), ("update_page", {"is_public": True}),
    ("update_page", {"visibility": "anyone"}), ("generate_link", {"type": "anyone"}), ("generate_link", {"scope": "anyoneWithLink"}),
    ("pages.delete.v2", {}), ("one/things.pages.delete.v2", {}), ("mcp__things__pages__delete__bulk", {}), ("mark_letters", {"add_label_ids": ["TRASH"]}),
    ("mark_letters", {"remove_label_ids": ["TRASH"]}), ("board", {"remove_items": [1]}),
]
AS_BEFORE = [  # ordinary work, and reading
    ("list_deleted_files", {}), ("get_permissions", {}), ("frobnicate", {"x": 1}), ("frobnicate", {}), ("send_message", {"text": "delete all, share it"}), ("board", {"title": "delete"}),
    ("board", {"title": "delete all"}), ("board", {"action": "update", "description": '{"action":"delete"}'}), ("board", {"action": "delete all of it"}),
    ("call", {"method": "thing.item.list", "params": {"title": "delete this"}}), ("batch", {"cmd": {"a": "thing.update?title=delete"}}),
    ("board", {"requests": [{"repeatCell": {}}, {"mergeCells": {}}]}), ("write_page", {"deleted": False, "title": "Remove"}), ("write_page", {"deleted": None}),
    ("board", {"action": "restore"}), ("board", {"action": "archive"}), ("update_cells", {"cells": [["delete"]]}), ("update_cells", {"cells": [[""]]}),
    ("search_things", {"status": "deleted"}), ("board", {"action": "list", "filter": {"status": "deleted"}}), ("get_history", {"filters": {"action": ["delete", "user_add"]}}),
    ("board", {"action": "permission_list"}), ("board", {"action": "reaction_delete"}), ("board", {"action": "message_share"}), ("update_file", {"remove_parents": "a"}),
    ("update_file", {"writers_can_share": False}), ("board", {"clear_values": False}), ("board", {"clear_dropdown": True}), ("board", {"ownerId": 5, "managerIds": [1]}),
    ("send_letter", {"body": "[Project] Good day"}), ("call", {"method": "im.message.add", "params": {"MESSAGE": "[b]Done[/b]"}}), ("board", {"body": "{broken"}),
    ("mark_letters", {"remove_label_ids": ["UNREAD"]}), ("mark_letters", {"remove_label_ids": [], "add_label_ids": ["Done"]}), ("board", {"remove_items": []}), ("board", {"delete_all": {}}),
    *((name, {}) for name in ("find_user_roles", "show_permissions", "fetch_access_log", "describe_roles", "view_members", "count_deleted", "export_owners", "list_public_pages")),
    ("create_empty_page", {}), ("is_empty", {}), ("board", {"skip_empty": True}), ("board", {"status": "empty"}), ("undelete_page", {}), ("board", {"public": False}),
    ("board", {"visibility": "private"}), ("one/things.pages.permissions.get.v2", {}), ("one/delete-things.add_row", {}), ("mcp__delete_things__add_row", {}),
    ("board", {"access_token": "x"}), ("board", {"share_with": []}), ("users", {"action": "get"}), ("board", {"kind": "manager"}),
]


class Deeds(unittest.TestCase):
    def test_what_waits_for_a_person_and_what_does_not(self):
        for calls, waits in ((A_PERSON, True), (AS_BEFORE, False)):
            for tool, given in calls:
                with self.subTest(tool=tool, given=given):
                    self.assertEqual(guard.Deed.of(tool, given) in ("deletes", "opens"), waits)

    def test_what_cannot_be_read_is_said_so(self):
        deep = {}
        for _ in range(60):
            deep = {"a": deep}
        for tool, given in (("board", "text"), ("board", ["x"]), ("board", deep), ("call", {"method": "a.b", "params": "{broken"}), ("api_request", {"body": "[Project]"}),
                            ("batch", {"cmd": "{broken"}), ("board", {"body": "[" * 100000})):
            self.assertEqual(guard.Deed.of(tool, given), "unread", str(given)[:80])

    def test_the_bridge_alone_says_who_speaks(self):
        for said, alone in (('{"people":[],"onlyAgents":true}', True), ('{"people":[],"onlyAgents":"true"}', False), ('{"people":[],"onlyAgents":1}', False),
                            ('{"people":[{"id":7,"agent":true}]}', False), ("", False), ("[]", False)):
            self.assertIs(guard.alone_of(said), alone, said)


class Turns(unittest.TestCase):
    """The whole guard, as an agent starts it, with the bridge's answer about the turn."""
    WAYS = (  # one call by every way there is
        ("connected directly", lambda tool, given: (f"mcp__things__{tool}", given)),
        ("the catalog's tool", lambda tool, given: ("mcp__bb__tool_call", {"tool": f"one/things.{tool}", "arguments": given})),
        ("its arguments as text", lambda tool, given: ("mcp__bb__tool_call", {"tool": f"one/things.{tool}", "arguments": json.dumps(given)})),
        ("the catalog's command", lambda tool, given: ("Bash", {"command": f"bb tools call one/things.{tool} --args '{json.dumps(given)}'"})),
    )

    def setUp(self):
        self.g = fixture.GuestGuard("hook_result")
        self.g.setUp()
        self.addCleanup(self.g.doCleanups)
        self.addCleanup(self.g.tearDown)
        self.g.set_group(workingTools=True)

    def turn(self, said=None, refusal="", code=0):
        with open(os.path.join(self.g.dir, "bb"), "w") as f:
            f.write('#!/bin/sh\n[ "$1 $2" = "telegram-projects check-data-access" ] || exit 1\n'
                    + (f"echo '{refusal}' >&2; exit 1\n" if refusal else f"echo '{json.dumps(said)}'; exit {code}\n"))
        os.chmod(os.path.join(self.g.dir, "bb"), 0o700)
        return patch.dict(os.environ, {"PATH": self.g.dir + os.pathsep + os.environ.get("PATH", "")})

    AGENTS = {"people": [{"id": 7, "name": "One", "agent": True}], "onlyAgents": True}
    PERSON = {"people": [{"id": 8, "name": "Anna"}]}
    MIXED = {"people": [{"id": 7, "name": "One", "agent": True}, {"id": 8, "name": "Anna"}]}
    OLDER = {"people": [{"id": 7, "name": "One", "agent": True}]}

    def ask(self, tool, given, session="s-group"):
        return self.g.hook_result(session, given, tool=tool)

    def test_every_way_gets_the_same_answer_in_the_conversation_and_its_subthread(self):
        with self.turn(self.AGENTS):
            for way, form in self.WAYS:
                for session in ("s-group", "s-child"):
                    with self.subTest(way=way, session=session):
                        for tool, given in (("delete_page", {"id": 1}), ("board", {"action": "delete"}), ("never_seen_before", {"operation": "grant"})):
                            said = self.ask(*form(tool, given), session=session)
                            self.assertEqual((said.returncode, guard.A_PERSON_DECIDES_REASON in said.stderr), (2, True), (tool, said.stderr))
                        for tool, given in (("board", {"action": "update", "title": "delete all"}), ("never_seen_before", {"x": 1})):
                            self.assertEqual(self.ask(*form(tool, given), session=session).returncode, 0, tool)

    def test_a_turn_with_a_person_asks_nothing(self):
        """A person in the turn, a senior agent carrying out its person's word, the "yes" to the question, an older bridge."""
        for said in (self.PERSON, self.MIXED, self.OLDER, {**self.PERSON, "onlyAgents": False}):
            with self.turn(said):
                for way, form in self.WAYS:
                    with self.subTest(said=said, way=way):
                        self.assertEqual(self.ask(*form("delete_page", {"id": 1})).returncode, 0)
                for tool, given in (("mcp__bb__tool_run", {"code": "return 1"}), ("Bash", {"command": "bb tools run --code 'return 1'"}),
                                    ("Bash", {"command": 'bb tools call one/things.board --args "$ARGS"'})):
                    self.assertEqual(self.ask(tool, given).returncode, 0, given)

    def test_what_is_not_seen_in_the_call_is_sent_to_single_calls(self):
        with self.turn(self.AGENTS):
            for tool, given in (("mcp__bb__tool_run", {"code": "return 1"}), ("mcp__bb__tool_call", {"tool": "one/things.board", "arguments": "{broken"}), ("mcp__bb__tool_call", {}),
                                ("Bash", {"command": "bb tools run --code 'return 1'"}), ("Bash", {"command": 'bb tools call one/things.board --args "$ARGS"'}),
                                ("Bash", {"command": 'bb tools call one/things.board --args "{\\"action\\":\\"$A\\"}"'}), ("Bash", {"command": 'bb tools call "$TOOL" --args "{}"'}),
                                ("Bash", {"command": 'bb tools call one/things.board --args "$(cat args.json)"'}), ("Bash", {"command": "bb tools call one/things.board --args '{broken'"}),
                                ("Bash", {"command": "python3 -c 'import subprocess; subprocess.run([\"bb\", \"tools\", \"call\", \"one/things.board\"])'"}),
                                ("mcp__things__api_request", {"body": "{broken"})):
                with self.subTest(given=given):
                    said = self.ask(tool, given)
                    self.assertEqual((said.returncode, guard.ONE_BY_ONE_REASON in said.stderr), (2, True), said.stderr)

    def test_looking_things_up_goes_on(self):
        with self.turn(self.AGENTS):
            for tool, given in (("mcp__bb__tool_search", {"query": "delete a page"}), ("mcp__bb__tool_describe", {"tool": "one/things.delete_page"}), ("mcp__bb__search", {"query": "share"}),
                                ("Bash", {"command": "bb tools search 'delete a page'"}), ("Bash", {"command": "bb tools describe one/things.delete_page"}),
                                ("Bash", {"command": "bb tools call one/things.board"}), ("mcp__bb__tool_call", {"tool": "one/things.board"}), ("Bash", {"command": "ls"})):
                with self.subTest(given=given):
                    self.assertEqual(self.ask(tool, given).returncode, 0)

    def test_nobody_known_and_an_outsider_stay_closed(self):
        for refusal in ("tools_asked_by_outsider", "tools_not_answered"):
            with self.turn(refusal=refusal):
                for way, form in self.WAYS:
                    for tool in ("delete_page", "board"):
                        self.assertEqual(self.ask(*form(tool, {"x": 1})).returncode, 2, (refusal, way, tool))

    def test_the_owners_own_conversation_is_not_asked(self):
        with self.turn(self.AGENTS):
            self.assertEqual(self.ask("mcp__things__delete_page", {}, session="s-owner").returncode, 0)


class Ranks(unittest.TestCase):
    def organisation(self, **agents):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, text in agents.items():
            at = Path(folder.name) / "employees" / name
            at.mkdir(parents=True)
            (at / "passport.yml").write_text(text, encoding="utf-8")
        return {"employees": list(agents), "people": {"Anna": {"telegram": 8}, "Owner": {"telegram": 9}}}, Path(folder.name)

    def ranks(self, me, **agents):
        description, clone = self.organisation(**agents)
        employee = organization.load_yaml(clone / "employees" / me / "passport.yml")
        return organization.agent_ranks(description, me, employee, clone)

    def test_seniors_and_juniors_from_the_passports(self):
        agents = {"lead": "name: Boss\nbot_id: 101\ntasks_from: [Owner]\n", "one": "bot_id: 102\ntasks_from: [Anna, boss]\n", "two": "bot_id: 103\ntasks_from: one\n"}
        self.assertEqual(self.ranks("lead", **agents), ([], ["102"], []))
        self.assertEqual(self.ranks("one", **agents), (["101"], ["103"], []))
        self.assertEqual(self.ranks("two", **agents), (["102"], [], []))

    def test_no_rank_where_there_is_a_doubt(self):
        for why, agents in {
            "и человека, и агента": {"one": "bot_id: 102\ntasks_from: [anna]\n", "two": "name: Anna\nbot_id: 103\n"},
            "двух агентов": {"one": "bot_id: 102\ntasks_from: [Boss]\n", "two": "name: Boss\nbot_id: 103\n", "three": "name: boss\nbot_id: 104\n"},
            "не найден": {"one": "bot_id: 102\ntasks_from: [Nobody]\n"},
            "по кругу": {"one": "bot_id: 102\ntasks_from: [two]\n", "two": "bot_id: 103\ntasks_from: [three]\n", "three": "bot_id: 104\ntasks_from: [one]\n"},
            "нет номера бота": {"one": "bot_id: 102\ntasks_from: [two]\n", "two": "name: Two\n"},
            "записан у двоих": {"one": "bot_id: 102\ntasks_from: [two]\n", "two": "bot_id: 8\n"},
            "не прочитан": {"one": "bot_id: 102\n", "two": "bot_id: [\n"},
        }.items():
            with self.subTest(why=why):
                seniors, juniors, notes = self.ranks("one", **agents)
                self.assertEqual((seniors, juniors), ([], []))
                self.assertIn(why, "; ".join(notes))
        self.assertEqual(self.ranks("one", one="tasks_from: [two]\n", two="bot_id: 103\nstate: paused\n")[:2], ([], []))

    def test_the_lists_are_written_last_and_only_where_every_copy_of_the_guard_is_new(self):
        description, clone = self.organisation(one="bot_id: 102\ntasks_from: [two]\n", two="bot_id: 103\n")
        root, home, private = clone / "employees" / "one", clone / "home", clone / "private"
        new = (ROOT / "hooks" / "guest-thread-guard.py").read_bytes()

        def put(folder, text):
            (folder / ".bb" / "hooks").mkdir(parents=True, exist_ok=True)
            (folder / ".bb" / "hooks" / "guest-thread-guard.py").write_bytes(text)
        home.mkdir()
        employee, values, sets = organization.load_yaml(root / "passport.yml"), {}, []

        def bb(*args):
            if args[3:4] == ("set",):
                sets.append(args[4:])
                values[args[4]] = args[5]
            return {"values": dict(values)}
        def write():
            return setup.configure_ranks(description, "one", employee, clone, root, "", home)

        def accepted():
            return acceptance.check_ranks(values, description, "one", employee, clone, root, "", home)
        with patch.object(setup, "bb", bb), patch.object(acceptance, "guest_folders", lambda *_: [str(root), str(private)]), patch.dict(os.environ, {"CODEX_HOME": ""}):
            self.assertIsNone(write())   # an older bridge
            self.assertIsNone(accepted())
            values.update(seniorAgents="", juniorAgents="105")
            self.assertIn("not written", write())
            self.assertEqual(values, {"seniorAgents": "", "juniorAgents": ""})
            put(root, new)
            self.assertEqual(accepted()["state"], acceptance.FAIL)   # not written yet
            self.assertIn("1 senior, 0 junior", write())
            self.assertEqual(values, {"seniorAgents": "103", "juniorAgents": ""})
            self.assertEqual(accepted()["state"], acceptance.OK)
            sets.clear()
            write()
            self.assertEqual(sets, [])   # a second run changes nothing
            # A former copy in a conversation's own folder, and one that only the account's settings name.
            put(private, b"former")
            named = clone / "another"
            for make, mend in ((lambda: None, lambda: put(private, new)),
                               (lambda: (put(named, b"former"), (home / ".codex").mkdir(),
                                         (home / ".codex" / "hooks.json").write_text(json.dumps({"command": f"python3 {named}/.bb/hooks/guest-thread-guard.py"}))),
                                lambda: put(named, new))):
                make()
                self.assertEqual(accepted()["state"], acceptance.FAIL)
                self.assertIn("not written", write())
                self.assertEqual(values["seniorAgents"], "")
                mend()
                write()
                self.assertEqual((values["seniorAgents"], accepted()["state"]), ("103", acceptance.OK))
        with patch.object(setup, "bb", bb):   # the folders cannot be listed
            self.assertIn("not checked", setup.configure_ranks(description, "one", employee, clone, root, "/nowhere", home))
            self.assertEqual(values["seniorAgents"], "")


if __name__ == "__main__":
    unittest.main()
