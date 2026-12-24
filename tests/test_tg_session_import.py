"""An installation moves its existing Telegram session into «My Telegram» and its own scripts go through the service.

The scenarios behind the owner's decision of 19.12: one Telegram tool with the session inside; the session has one
client at a time; a rollback gives the same session back. No live Telegram: Telethon only builds a session file.
"""
from __future__ import annotations

import asyncio
import base64
import importlib.machinery
import importlib.util
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "telegram-account"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_tg_client import FakeTelegramBackend, FakeTelegramClient  # noqa: E402
from service import import_session as importer  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import TelethonAdapter, TgDialog, TgMessage, TgUser, _Account  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord, ServiceError  # noqa: E402
from service.operations_read import ReadOperations  # noqa: E402
from service.operations_write import WriteOperations  # noqa: E402
from service.permissions import apply_chat_permissions  # noqa: E402
from service.shared_clients import SharedClients  # noqa: E402
from service.unix_server import TelegramIntegrationDispatcher, UnixSocketServer  # noqa: E402

OWNER = 70001
FRIEND_CHAT = 70100
GROUP_CHAT = -1007020
AUTH_KEY = bytes(range(256))


def make_session_file(path: Path) -> None:
    from telethon.crypto import AuthKey
    from telethon.sessions import SQLiteSession

    session = SQLiteSession(str(path))
    session.set_dc(2, "192.0.2.10", 443)
    session.auth_key = AuthKey(data=AUTH_KEY)
    session.save()
    session.close()


def load_call_cli():
    path = ROOT / "deploy/telegram-integration/vallis-tg-call"
    loader = importlib.machinery.SourceFileLoader("vallis_tg_call", str(path))
    spec = importlib.util.spec_from_loader("vallis_tg_call", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class SessionImportTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.key = self.base / "telegram.key"
        generate_key_file(self.key)
        self.store = EncryptedConnectionStore(self.base / "state", self.key)
        self.app = self.base / "telegram-app.env"
        self.app.write_text("TELEGRAM_API_ID=12345\nTELEGRAM_API_HASH=" + "a" * 32 + "\n")
        self.app.chmod(0o600)
        self.sessions = self.base / "sessions"
        self.sessions.mkdir()
        self.real = self.sessions / "personal.session"
        make_session_file(self.real)
        self.real.chmod(0o600)
        self.link = self.sessions / "owner.session"
        self.link.symlink_to(self.real)
        self.record = self.base / "imported-session.json"

    def move_in(self, **kwargs):
        return importer.import_session(session_file=self.link, store=self.store, app_env=self.app,
                                       record_path=self.record, all_chats=True, whoami=lambda s: OWNER, **kwargs)

    def test_the_session_moves_in_place_and_comes_back_the_same(self) -> None:
        result = self.move_in()
        rec = self.store.load("personal", OWNER)
        self.assertTrue(rec.imported and rec.all_chats)
        self.assertEqual(rec.telegram_user_id, OWNER)
        from telethon.sessions import StringSession
        restored = StringSession(rec.session_string)
        self.assertEqual(restored.auth_key.key, AUTH_KEY)
        self.assertEqual((restored.dc_id, restored.port), (2, 443))
        # Not copied: the file itself is renamed aside and closed to everyone; the old path opens nothing.
        self.assertFalse(self.real.exists())
        moved = Path(result["moved_to"])
        self.assertEqual(moved.parent, self.sessions)
        self.assertEqual(moved.stat().st_mode & 0o777, 0)
        self.assertEqual([p.name for p in self.sessions.iterdir() if p.name.endswith(".session")], ["owner.session"])
        self.assertFalse(self.link.exists())  # the link of the old scripts is dangling now
        self.assertNotIn(base64.b64encode(AUTH_KEY[:24]).decode(), self.record.read_text())

        back = importer.give_back(store=self.store, record_path=self.record)
        self.assertEqual(back["restored"], str(self.real))
        self.assertIsNone(self.store.load("personal", OWNER))
        self.assertEqual(self.real.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(self.real) as db:
            self.assertEqual(db.execute("SELECT auth_key FROM sessions").fetchone()[0], AUTH_KEY)
        self.assertFalse(moved.exists())
        self.assertFalse(self.record.exists())

    def test_a_session_held_open_by_another_process_is_not_moved(self) -> None:
        holder = subprocess.Popen([sys.executable, "-c", "import sys,time; f=open(sys.argv[1],'rb'); time.sleep(30)",
                                   str(self.real)])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        deadline = time.time() + 10
        while not importer._holders(self.real) and time.time() < deadline:
            time.sleep(0.05)
        with self.assertRaises(ServiceError) as err:
            self.move_in()
        self.assertEqual(err.exception.code, "session_in_use")
        self.assertTrue(self.real.exists())
        self.assertIsNone(self.store.load("personal", OWNER))

    def test_moving_in_twice_and_giving_back_over_a_new_file_are_refused(self) -> None:
        self.move_in()
        with self.assertRaises(ServiceError) as err:
            self.move_in()
        self.assertEqual(err.exception.code, "already_imported")
        self.real.write_bytes(b"a new session someone made meanwhile")
        with self.assertRaises(ServiceError) as err:
            importer.give_back(store=self.store, record_path=self.record)
        self.assertEqual(err.exception.code, "original_exists")
        self.assertIsNotNone(self.store.load("personal", OWNER))

    def test_the_command_line_names_no_path_an_old_layout_names_the_file_by_the_phone(self) -> None:
        import io
        from contextlib import redirect_stderr, redirect_stdout
        phone = self.sessions / "70000000000.session"
        os.rename(self.real, phone)
        real = importer.import_session
        base = ["--state-dir", str(self.base / "state"), "--key", str(self.key), "--record", str(self.record)]
        move = base + ["--session-file", str(phone), "--app-env", str(self.app), "--all-chats"]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(importer, "import_session", lambda **kw: real(whoami=lambda s: OWNER, **kw)), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(importer.main(move), 0)
            self.assertEqual(importer.main(move), 1)  # already moved in
            self.assertEqual(importer.main(base + ["--give-back"]), 0)
        self.assertNotIn("70000000000", out.getvalue() + err.getvalue())
        self.assertIn('"moved_in": true', out.getvalue())
        self.assertIn('"given_back": true', out.getvalue())
        self.assertIn("already_imported", err.getvalue())
        self.assertTrue(phone.exists())

    def test_all_chats_opens_every_chat_but_a_closed_one_stays_closed(self) -> None:
        rec = ConnectionRecord(connection_id=f"personal-{OWNER}", mode="personal", owner_user_id=OWNER,
                               telegram_user_id=OWNER, session_string="s", all_chats=True, imported=True)
        self.assertTrue(rec.get_chat_permissions(FRIEND_CHAT).allows("write"))
        apply_chat_permissions(rec, GROUP_CHAT, {"read": False, "write": False, "download": False}, "Group", "group")
        self.assertFalse(rec.get_chat_permissions(GROUP_CHAT).allows("read"))
        again = ConnectionRecord.from_dict(rec.to_dict())
        self.assertFalse(again.get_chat_permissions(GROUP_CHAT).allows("read"))
        self.assertTrue(again.get_chat_permissions(FRIEND_CHAT).allows("download"))
        plain = ConnectionRecord(connection_id="personal-1", mode="personal", owner_user_id=1, telegram_user_id=1,
                                 session_string="s")
        self.assertFalse(plain.get_chat_permissions(FRIEND_CHAT).allows("read"))


class InstallationScriptsThroughTheServiceTest(unittest.TestCase):
    """The installation's scripts call the service as the owner; one connection serves call after call."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        key = self.base / "telegram.key"
        generate_key_file(key)
        self.store = EncryptedConnectionStore(self.base / "state", key)
        self.audit = AuditLogger(self.base / "audit.jsonl")
        self.backend = FakeTelegramBackend()
        self.backend.add_account("sess_owner", TgUser(id=OWNER, first_name="Owner"), dialogs=[
            TgDialog(id=FRIEND_CHAT, title="Friend Example", chat_type="private", username="friend_example"),
            TgDialog(id=GROUP_CHAT, title="Team Group", chat_type="supergroup"),
        ])
        for mid, sender, text in ((1, FRIEND_CHAT, "hello"), (2, OWNER, "mine"), (3, FRIEND_CHAT, "bye")):
            self.backend.add_message(TgMessage(id=mid, chat_id=FRIEND_CHAT, date_iso=f"2026-12-19T10:0{mid}:00+00:00",
                                               sender_id=sender, sender_name="x", text=text))
        self.backend.add_message(TgMessage(id=50, chat_id=GROUP_CHAT, date_iso="2026-12-19T10:05:00+00:00",
                                           sender_id=OWNER, sender_name="x", text="own in group"))
        self.store.save(ConnectionRecord(connection_id=f"personal-{OWNER}", mode="personal", owner_user_id=OWNER,
                                         telegram_user_id=OWNER, session_string="sess_owner", all_chats=True,
                                         imported=True))
        self.clients = SharedClients(self.backend.factory, linger=0.3)
        factory = self.clients.factory
        self.reader = ReadOperations(store=self.store, audit=self.audit, client_factory=factory,
                                     download_root=self.base / "downloads")
        self.writer = WriteOperations(store=self.store, audit=self.audit, client_factory=factory, reader=self.reader)
        self.dispatcher = TelegramIntegrationDispatcher(store=self.store, audit=self.audit, client_factory=factory,
                                                        reader=self.reader, writer=self.writer)
        self.cli = load_call_cli()

    def run_with_socket(self, scenario):
        async def main():
            path = Path(tempfile.mkdtemp(dir="/tmp")) / "tg.sock"
            server = UnixSocketServer(path, {os.getuid()}, self.dispatcher)
            await server.start()
            try:
                loop = asyncio.get_running_loop()
                call = lambda action, params=None: loop.run_in_executor(  # noqa: E731
                    None, lambda: self.cli.call(action, params or {}, str(path)))
                return await scenario(call)
            finally:
                await server.stop()
                path.parent.rmdir() if path.parent.exists() and not any(path.parent.iterdir()) else None
        return asyncio.run(main())

    def test_when_telegram_deletes_fewer_the_answer_names_which_stayed(self) -> None:
        self.backend.add_message(TgMessage(id=4, chat_id=FRIEND_CHAT, date_iso="2026-12-19T10:04:00+00:00",
                                           sender_id=OWNER, sender_name="x", text="mine too"))
        original = FakeTelegramClient.delete_messages

        async def only_first(client, chat_id, message_ids):
            return await original(client, chat_id, message_ids[:1])

        async def scenario(call):
            with patch.object(FakeTelegramClient, "delete_messages", only_first):
                res = await call("execute_write", {"chat_id": FRIEND_CHAT, "action_kind": "delete_messages",
                                                   "message_ids": [2, 4]})
            self.assertTrue(res["ok"], res)
            self.assertEqual((res["result"]["deleted"], res["result"]["deleted_ids"],
                              res["result"]["not_deleted_ids"]), (1, [2], [4]))

        self.run_with_socket(scenario)

    def test_scripts_find_read_send_and_delete_through_one_connection(self) -> None:
        async def scenario(call):
            found = await call("list_chats", {"query": "@friend_example"})
            self.assertTrue(found["ok"], found)
            self.assertEqual([c["chat_id"] for c in found["result"]["chats"]], [FRIEND_CHAT])
            history = await call("read_history", {"chat_id": FRIEND_CHAT, "limit": 10})
            self.assertEqual([m["text"] for m in history["result"]["messages"]][-1:], ["bye"])
            newer = await call("read_history", {"chat_id": FRIEND_CHAT, "after_id": 1})
            self.assertEqual(sorted(m["id"] for m in newer["result"]["messages"]), [2, 3])
            mine = await call("read_history", {"chat_id": FRIEND_CHAT, "from_me": True})
            self.assertEqual([(m["text"], m["own"]) for m in mine["result"]["messages"]], [("mine", True)])
            self.assertIs(mine["result"]["complete"], True)
            self.assertNotIn("complete", newer["result"])
            sent = await call("execute_write", {"chat_id": FRIEND_CHAT, "text": "ok", "no_preview": True})
            self.assertTrue(sent["ok"], sent)
            album = await call("execute_write", {"chat_id": FRIEND_CHAT, "text": "photos", "attachments": [
                {"name": "a.jpg", "data": base64.b64encode(b"A").decode()},
                {"name": "b.jpg", "data": base64.b64encode(b"B").decode()}]})
            self.assertTrue(album["ok"], album)
            def ids(res):  # every answer names each id: deleted / not found here / not the account's own (С140)
                body = res["result"] if res["ok"] else res["error"]
                return body["deleted_ids"], body["not_found_ids"], body["not_own_ids"]
            refused = await call("execute_write", {"chat_id": FRIEND_CHAT, "action_kind": "delete_messages",
                                                   "message_ids": [1, 2]})
            self.assertEqual(refused["error"]["code"], "not_own_message")
            self.assertEqual(ids(refused), ([], [], [1]))
            # An own message from another chat is not "in this chat": nothing is deleted anywhere.
            elsewhere = await call("execute_write", {"chat_id": FRIEND_CHAT, "action_kind": "delete_messages",
                                                     "message_ids": [2, 50, 3]})
            self.assertEqual(elsewhere["error"]["code"], "message_not_in_chat")
            self.assertEqual(ids(elsewhere), ([], [50], [3]))
            self.assertEqual([m.id for m in self.backend.messages[GROUP_CHAT]], [50])
            self.assertEqual([m.id for m in self.backend.messages[FRIEND_CHAT]][:3], [1, 2, 3])
            deleted = await call("execute_write", {"chat_id": FRIEND_CHAT, "action_kind": "delete_messages",
                                                   "message_ids": [2, 2]})
            self.assertEqual(deleted["result"]["deleted"], 1)
            self.assertEqual(ids(deleted), ([2], [], []))
            # The person's words stayed; only the account's own message went.
            self.assertEqual([m.id for m in self.backend.messages[FRIEND_CHAT]], [1, 3])
            self.assertEqual(self.backend.connects, 1)
            await asyncio.sleep(0.6)
            self.assertFalse(self.clients.is_connected("sess_owner"))  # the idle connection closes after linger

        self.run_with_socket(scenario)
        sends = [a for a in self.backend.sent_actions if a["kind"] == "send_message"]
        self.assertTrue(sends[0]["no_preview"])
        self.assertEqual(sends[1]["album"], [b"A", b"B"])

    def test_the_reactions_clean_up_runs_over_the_service_connection_for_an_all_chats_session(self) -> None:
        from service import reactions_cleanup
        seen = {}

        async def fake_cleanup(client, **kwargs):
            seen.update(kwargs, client=client)
            return {"cleared_scopes": 0, "status_violations": 0, "before": {"reactions": 0}}

        async def scenario(call):
            with patch.object(reactions_cleanup, "cleanup", fake_cleanup):
                ok = await call("reactions_cleanup", {"run": "auto", "min_age_minutes": 60,
                                                      "kinds": ["reactions", "mentions"]})
                self.assertTrue(ok["ok"], ok)
                bad = await call("reactions_cleanup", {"run": "everything"})
                self.assertEqual(bad["error"]["code"], "invalid_params")
                rec = self.store.load("personal", OWNER)
                rec.all_chats = False
                self.store.save(rec)
                refused = await call("reactions_cleanup", {"run": "audit"})
                self.assertEqual(refused["error"]["code"], "all_chats_required")
        self.run_with_socket(scenario)
        self.assertEqual((seen["mode"], seen["min_age_minutes"], seen["dry_run"]), ("auto", 60, False))

    def test_without_a_moved_in_session_the_scripts_get_no_owner(self) -> None:
        self.store.save(ConnectionRecord(connection_id=f"personal-{OWNER}", mode="personal", owner_user_id=OWNER,
                                         telegram_user_id=OWNER, session_string="sess_owner"))

        async def scenario(call):
            reply = await call("read_history", {"chat_id": FRIEND_CHAT})
            self.assertEqual(reply["error"]["code"], "no_installation_session")
        self.run_with_socket(scenario)
        self.assertEqual(self.backend.connects, 0)

    def test_a_moved_in_session_is_not_logged_out_from_a_chat(self) -> None:
        async def scenario():
            reply = await self.dispatcher.dispatch_raw({"action": "disconnect", "caller": {
                "chatKind": "owner", "telegramUserId": OWNER, "isOwner": True, "hasBotAccess": True}, "params": {}})
            self.assertEqual(reply["error"]["code"], "imported_connection")
        asyncio.run(scenario())
        self.assertEqual(self.backend.logged_out_sessions, [])
        self.assertIsNotNone(self.store.load("personal", OWNER))

    def test_an_internal_error_names_the_place_in_the_journal_but_no_data(self) -> None:
        import io
        from contextlib import redirect_stderr

        async def broken(caller, params):
            raise AttributeError("secret chat text")

        self.dispatcher._handlers["list_topics"] = broken
        err = io.StringIO()
        with redirect_stderr(err):
            out = self.run_with_socket(lambda call: call("list_topics", {"chat_id": GROUP_CHAT}))
        self.assertEqual(out["error"]["code"], "internal_error")
        self.assertRegex(err.getvalue(), r"internal error in list_topics: AttributeError at unix_server.py:\d+, test_tg_session_import.py:\d+")
        self.assertNotIn("secret", err.getvalue())

    def test_status_says_every_chat_is_open_except_the_closed_ones(self) -> None:
        rec = self.store.load("personal", OWNER)
        rec.permissions[str(GROUP_CHAT)] = ChatPermissions(title="Team Group")
        self.store.save(rec)

        async def scenario():
            return await self.dispatcher.dispatch_raw({"action": "status", "caller": {
                "chatKind": "owner", "telegramUserId": OWNER, "isOwner": True, "hasBotAccess": True}, "params": {}})
        personal = asyncio.run(scenario())["result"]["connections"]["personal"]
        self.assertTrue(personal["all_chats"] and personal["imported"])
        self.assertEqual(personal["closed_chats"], [{"chat_id": GROUP_CHAT, "title": "Team Group"}])


class UnknownChatAfterRestartTest(unittest.TestCase):
    def test_a_chat_known_only_by_id_loads_the_dialogs_once(self) -> None:
        adapter = TelethonAdapter.__new__(TelethonAdapter)
        adapter._entities = {}
        adapter._account = _Account()
        seen = set()
        calls = {"dialogs": 0, "lookups": 0}

        class Client:
            async def get_entity(self, chat_id):
                calls["lookups"] += 1
                if chat_id not in seen:
                    raise ValueError("Could not find the input entity")
                return f"entity:{chat_id}"

            async def iter_dialogs(self, limit=None):
                calls["dialogs"] += 1
                yield type("Dialog", (), {"id": FRIEND_CHAT, "entity": f"entity:{FRIEND_CHAT}", "name": "Friend",
                                          "is_group": False, "date": None, "message": None})()

        adapter._client = Client()
        self.assertEqual(asyncio.run(adapter._entity(FRIEND_CHAT)), f"entity:{FRIEND_CHAT}")
        with self.assertRaises(ValueError):
            asyncio.run(adapter._entity(GROUP_CHAT))  # not in the dialogs either, and no second load within 10 min
        self.assertEqual(calls["dialogs"], 1)

    def test_forum_topics_are_asked_the_way_the_installed_telethon_knows(self) -> None:
        # Telethon 1.46 has the topic requests in messages.* only; channels.* raised AttributeError on the stand.
        adapter = TelethonAdapter.__new__(TelethonAdapter)
        adapter._entities = {GROUP_CHAT: (time.monotonic(), "forum-entity")}
        adapter._account = _Account()
        sent = []

        class Topic:
            id, title = 3, "Тема"

        class Client:
            async def __call__(self, request):
                sent.append(request)
                return type("Resp", (), {"topics": [Topic()]})()

            async def get_entity(self, chat_id):
                return "forum-entity"

        adapter._client = Client()
        topics = asyncio.run(adapter.list_topics(GROUP_CHAT, limit=5))
        self.assertEqual([(t.id, t.title) for t in topics], [(3, "Тема")])
        self.assertEqual(type(sent[0]).__name__, "GetForumTopicsRequest")
        self.assertEqual((sent[0].peer, sent[0].limit), ("forum-entity", 5))


    def test_a_preview_only_edit_sends_the_current_text_and_not_modified_is_a_plain_answer(self) -> None:
        from telethon import errors
        adapter = TelethonAdapter.__new__(TelethonAdapter)
        adapter._entities = {FRIEND_CHAT: (time.monotonic(), "friend-entity")}
        adapter._account = _Account()
        edits = []

        class Client:
            unchanged = False

            async def get_messages(self, entity, ids):
                return type("Msg", (), {"text": "**see** https://example.org", "message": "see https://example.org", "entities": ["bold"]})()

            async def edit_message(self, entity, message_id, text, link_preview=True, **extra):
                if self.unchanged:
                    raise errors.MessageNotModifiedError(request=None)
                edits.append((entity, message_id, text, link_preview, extra))

        adapter._client = Client()
        self.assertTrue(asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "", no_preview=True)))
        self.assertEqual(edits, [("friend-entity", 5, "see https://example.org", False, {"formatting_entities": ["bold"]})])
        photo = Path("/tmp/picture.png")
        asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "", file_path=photo, as_media=True))
        self.assertEqual(edits[-1], ("friend-entity", 5, "see https://example.org", True,
                                     {"file": str(photo), "force_document": False, "formatting_entities": ["bold"]}))
        asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "new", file_path=photo))
        self.assertEqual(edits[-1][2:], ("new", True, {"file": str(photo), "force_document": True}))
        adapter._client.unchanged = True
        with self.assertRaises(ServiceError) as err:
            asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "", no_preview=True))
        self.assertEqual(err.exception.code, "not_modified")

    def test_a_refused_edit_says_why_and_an_outage_keeps_its_own_answer(self) -> None:
        from telethon import errors
        adapter = TelethonAdapter.__new__(TelethonAdapter)
        adapter._entities = {FRIEND_CHAT: (time.monotonic(), "friend-entity")}
        adapter._account = _Account()

        class Client:
            async def edit_message(self, *args, **kwargs):
                raise self.error

        adapter._client = Client()
        for name in ("MessageEditTimeExpiredError", "MediaCaptionTooLongError", "MediaGroupedInvalidError", "ChatWriteForbiddenError"):
            adapter._client.error = getattr(errors, name)(request=None)
            with self.assertRaises(ServiceError) as err:
                asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "new", file_path=Path("/tmp/picture.png")))
            self.assertEqual(err.exception.code, "telegram_rejected")
            self.assertIn(name, err.exception.message)
            self.assertNotIn("caused by", err.exception.message)
        for name in ("RpcCallFailError", "AuthKeyUnregisteredError"):
            adapter._client.error = getattr(errors, name)(request=None)
            with self.assertRaises(getattr(errors, name)):
                asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "new"))

    def test_a_kept_caption_keeps_its_mention_of_a_person(self) -> None:
        from unittest.mock import AsyncMock

        from telethon import errors, types
        adapter = TelethonAdapter.__new__(TelethonAdapter)
        adapter._entities = {FRIEND_CHAT: (time.monotonic(), "friend-entity")}
        adapter._account = _Account()
        edits = []
        bold = types.MessageEntityBold(5, 3)

        class Client:
            known = True

            async def get_messages(self, entity, ids):
                return type("Msg", (), {"message": "Anna see", "entities": [types.MessageEntityMentionName(0, 4, 77), bold]})()

            async def get_input_entity(self, user_id):
                if not self.known:
                    raise ValueError("Could not find the input entity")
                return types.InputPeerUser(user_id, 99)

            async def edit_message(self, entity, message_id, text, link_preview=True, **extra):
                edits.append(extra["formatting_entities"])

        adapter._client = Client()
        asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "", file_path=Path("/tmp/picture.png")))
        mention, other = edits[0]
        self.assertEqual((type(mention).__name__, mention.offset, mention.length), ("InputMessageEntityMentionName", 0, 4))
        self.assertEqual(mention.user_id, types.InputUser(77, 99))
        self.assertTrue(bytes(mention))
        self.assertIs(other, bold)
        adapter._client.known = False
        with self.assertRaises(ServiceError) as err:
            asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "", no_preview=True))
        self.assertEqual(err.exception.code, "mention_unresolved")
        adapter._client.get_input_entity = AsyncMock(side_effect=errors.UserIdInvalidError(request=None))
        with self.assertRaises(ServiceError) as err:
            asyncio.run(adapter.edit_message(FRIEND_CHAT, 5, "", no_preview=True))
        self.assertEqual(err.exception.code, "mention_unresolved")
        self.assertEqual(len(edits), 1)


if __name__ == "__main__":
    unittest.main()
