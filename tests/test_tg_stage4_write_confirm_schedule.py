"""Stage 4 tests: direct write actions, personal owner-DM enforcement, shared write checks, BB-scheduled execution re-check, needs_setup, and digest."""
from __future__ import annotations

import asyncio
import base64
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "telegram-account"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_tg_client import FakeTelegramBackend  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import TgAttachment, TgMessage, TgUser  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord  # noqa: E402
from service.operations_read import ReadOperations  # noqa: E402
from service.operations_write import WriteOperations  # noqa: E402
from service.unix_server import TelegramIntegrationDispatcher  # noqa: E402


def caller_env(uid: int, *, chat_kind: str = "person", is_admin: bool = False) -> dict:
    return {
        "threadId": f"thr_{uid}_{chat_kind}",
        "rootThreadId": f"thr_{uid}_{chat_kind}",
        "chatKind": chat_kind,
        "chatId": uid if chat_kind != "group" else -100999888,
        "topicId": 0,
        "telegramUserId": uid,
        "isOwner": is_admin,
        "isAdmin": is_admin,
        "hasBotAccess": True,
    }


class Stage4WriteAndScheduleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.key_path = self.base / "telegram.key"
        generate_key_file(self.key_path)
        self.store = EncryptedConnectionStore(self.base / "state", self.key_path)
        self.audit = AuditLogger(self.base / "audit.jsonl")
        self.backend = FakeTelegramBackend()

        self.ALICE = 10001
        self.BOB = 10002
        self.COMPANY = 30001
        self.CHAT_SRC = -100301
        self.CHAT_DST = -100302
        self.CHAT_RO = -100303
        self.SHARED_RW = -100401
        self.SHARED_RO = -100402

        self.backend.add_account("sess_alice", TgUser(id=self.ALICE, first_name="AliceDemo"))
        self.backend.add_account("sess_company", TgUser(id=self.COMPANY, first_name="CompanyDemo"))
        self.backend.add_message(TgMessage(
            id=101, chat_id=self.CHAT_SRC, date_iso="2026-12-05T10:00:00+00:00",
            sender_id=10005, sender_name="Elena", text="Sprint demo moved to Friday",
            topic_id=5, url="https://t.me/c/301/101",
        ))
        self.backend.add_message(TgMessage(
            id=102, chat_id=self.CHAT_RO, date_iso="2026-12-05T12:00:00+00:00",
            sender_id=10005, sender_name="Elena", text="Unpermitted secret chat msg",
            url="https://t.me/c/303/102",
        ))
        self.backend.unread_reactions[(self.CHAT_DST, None)] = {"unread_reactions": 2, "unread_mentions": 1}

        self.store.save(ConnectionRecord(
            connection_id=f"personal-{self.ALICE}",
            mode="personal",
            owner_user_id=self.ALICE,
            telegram_user_id=self.ALICE,
            session_string="sess_alice",
            permissions={
                str(self.CHAT_SRC): ChatPermissions(read=True, write=False, title="Source Chat"),
                str(self.CHAT_DST): ChatPermissions(read=True, write=True, title="Target Chat"),
            },
        ))
        self.store.save(ConnectionRecord(
            connection_id="shared",
            mode="shared",
            owner_user_id=self.ALICE,
            telegram_user_id=self.COMPANY,
            session_string="sess_company",
            permissions={
                str(self.SHARED_RW): ChatPermissions(read=True, write=True, title="Company Outbound"),
                str(self.SHARED_RO): ChatPermissions(read=True, write=False, title="Company ReadOnly"),
            },
        ))

        self.reader = ReadOperations(
            store=self.store, audit=self.audit, client_factory=self.backend.factory,
            download_root=self.base / "downloads",
        )
        self.writer = WriteOperations(
            store=self.store, audit=self.audit, client_factory=self.backend.factory,
            reader=self.reader,
        )
        self.dispatcher = TelegramIntegrationDispatcher(
            store=self.store, audit=self.audit, client_factory=self.backend.factory,
            reader=self.reader, writer=self.writer,
        )

    def test_attachment_rpc_never_opens_paths_supplied_by_the_agent(self) -> None:
        async def scenario() -> None:
            attachment = self.base / "fixture.txt"
            attachment.write_text("test data", encoding="utf-8")
            reply = await self.dispatcher.dispatch_raw({
                "action": "execute_write", "caller": caller_env(self.ALICE),
                "params": {"chat_id": self.CHAT_DST, "file_path": str(attachment)},
            })
            self.assertFalse(reply["ok"])
            self.assertEqual(reply["error"]["code"], "attachment_path_not_allowed")
            self.assertEqual(self.backend.sent_actions, [])

        asyncio.run(scenario())

    def test_an_edit_replaces_the_file_of_an_own_message_only(self) -> None:
        async def scenario() -> None:
            own = self.store.load("personal", self.ALICE).telegram_user_id
            for number, sender in ((501, own), (502, own + 1)):
                self.backend.add_message(TgMessage(
                    id=number, chat_id=self.CHAT_DST, date_iso="2026-12-24T13:00:00+00:00", sender_id=sender,
                    sender_name="Example", text="caption", attachment=TgAttachment("old.png", 3)), b"old")
            picture = {"name": "new.png", "data": base64.b64encode(b"new").decode()}

            async def edit(**params):
                reply = await self.dispatcher.dispatch_raw({
                    "action": "execute_write", "caller": caller_env(self.ALICE),
                    "params": {"chat_id": self.CHAT_DST, "action_kind": "edit_message", **params},
                })
                return reply if reply["ok"] else reply["error"]["code"]
            done = await edit(message_id=501, attachment=picture, as_media=True)
            self.assertTrue(done["ok"], done)
            sent = self.backend.sent_actions.pop()
            self.assertEqual((sent["message_id"], sent["new_text"], sent["file"], sent["as_media"]), (501, "", ("new.png", b"new"), True))
            self.assertTrue((await edit(message_id=501, attachment=picture, text=" \n"))["ok"])
            self.assertEqual(self.backend.sent_actions.pop()["new_text"], "", "blank is no new text")
            self.assertEqual(await edit(message_id=502, attachment=picture), "not_own_message")
            self.assertEqual(await edit(message_id=503, attachment=picture), "message_not_found")
            source = {"chat_id": self.CHAT_DST, "message_id": 502}
            for refused in ({"attachment_source": source}, {"attachments": [picture, picture]}, {"attachment": picture, "voice": True},
                            {"attachment": picture, "attachment_source": source}, {"attachment": {"name": "x", "data": "?"}}):
                self.assertEqual(await edit(message_id=501, **refused), "invalid_attachment", refused)
            self.assertEqual(await edit(message_id=501, file_path="/etc/hosts"), "attachment_path_not_allowed")
            self.assertEqual(await edit(message_id=501), "empty_message")
            self.assertEqual(self.backend.sent_actions, [])

        asyncio.run(scenario())

    def test_send_attachment_checks_source_download_and_accepts_verified_bytes(self) -> None:
        async def scenario() -> None:
            self.backend.add_message(TgMessage(
                id=104, chat_id=self.CHAT_SRC, date_iso="2026-12-05T13:00:00+00:00",
                sender_id=105, sender_name="Example", text="", attachment=TgAttachment("source.txt", 4),
            ), b"test")
            async def send(**params):
                return await self.dispatcher.dispatch_raw({
                    "action": "execute_write", "caller": caller_env(self.ALICE),
                    "params": {"chat_id": self.CHAT_DST, **params},
                })
            source = {"chat_id": self.CHAT_SRC, "message_id": 104}
            refused = await send(attachment_source=source)
            self.assertFalse(refused["ok"])
            self.assertEqual(refused["error"]["missing_permission"], "download")
            rec = self.store.load("personal", self.ALICE)
            rec.permissions[str(self.CHAT_SRC)].download = True
            self.store.save(rec)
            self.assertTrue((await send(attachment_source=source))["ok"])
            self.assertEqual(Path(self.backend.sent_actions[-1]["file_path"]).name, "source.txt")
            self.assertTrue((await send(attachment={"name": "output.txt", "data": base64.b64encode(b"test").decode()}))["ok"])
            path = Path(self.backend.sent_actions[-1]["file_path"])
            self.assertEqual(path.name, "output.txt")
            self.assertFalse(path.exists(), "temporary upload is removed after sending")
        asyncio.run(scenario())

    def test_all_write_actions_owner_dm_only_and_needs_setup_on_missing_write(self) -> None:
        sample_file = self.base / "report.txt"
        sample_file.write_text("demo attachment content", encoding="utf-8")

        async def scenario() -> None:
            alice_dm = caller_env(self.ALICE, chat_kind="person")
            alice_group = caller_env(self.ALICE, chat_kind="group")
            bob_dm = caller_env(self.BOB, chat_kind="person")

            # Personal sending from a group is blocked (must coordinate & send in owner's DM!)
            in_group = await self.dispatcher.dispatch_raw({
                "action": "execute_write",
                "caller": alice_group,
                "params": {"mode": "personal", "chat_id": self.CHAT_DST, "text": "From group"},
            })
            self.assertFalse(in_group["ok"])
            self.assertEqual(in_group["error"]["code"], "personal_dm_only")

            # Another user (Bob) cannot send from Alice's personal connection -> gets not_connected + needs_setup
            bob_try = await self.dispatcher.dispatch_raw({
                "action": "execute_write",
                "caller": bob_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_DST, "text": "Hijack"},
            })
            self.assertFalse(bob_try["ok"])
            self.assertEqual(bob_try["error"]["code"], "not_connected")
            self.assertTrue(bob_try["error"]["needs_setup"])
            self.assertEqual(bob_try["error"]["setup_reason"], "not_connected")

            # Missing write permission on CHAT_SRC returns needs_setup=True + missing_permission="write"
            no_write = await self.dispatcher.dispatch_raw({
                "action": "execute_write",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_SRC, "text": "No write right"},
            })
            self.assertFalse(no_write["ok"])
            self.assertEqual(no_write["error"]["code"], "chat_write_denied")
            self.assertTrue(no_write["error"]["needs_setup"])
            self.assertEqual(no_write["error"]["setup_reason"], "missing_permission")
            self.assertEqual(no_write["error"]["missing_permission"], "write")

            # All 5 Friday write actions succeed for Alice in DM on permitted chats
            for params in [
                {"action_kind": "send_message", "chat_id": self.CHAT_DST, "text": "Привет!", "attachment": {"name": sample_file.name, "data": base64.b64encode(sample_file.read_bytes()).decode()}},
                {"action_kind": "edit_message", "chat_id": self.CHAT_DST, "message_id": 9001, "text": "Исправлено", "no_preview": True},
                {"action_kind": "forward_message", "source_chat_id": self.CHAT_SRC, "message_id": 101, "chat_id": self.CHAT_DST},
                {"action_kind": "click_button", "chat_id": self.CHAT_DST, "message_id": 9001, "button_text": "OK"},
                {"action_kind": "mark_reactions_read", "chat_id": self.CHAT_DST, "kinds": ["reactions", "mentions"]},
            ]:
                res = await self.dispatcher.dispatch_raw({"action": "execute_write", "caller": alice_dm, "params": {"mode": "personal", **params}})
                self.assertTrue(res["ok"], f"Failed for {params['action_kind']}: {res}")

            # Forwarding from unpermitted source chat returns needs_setup + missing_permission="read"
            bad_fwd = await self.dispatcher.dispatch_raw({
                "action": "execute_write",
                "caller": alice_dm,
                "params": {"mode": "personal", "action_kind": "forward_message", "source_chat_id": self.CHAT_RO, "message_id": 102, "chat_id": self.CHAT_DST},
            })
            self.assertFalse(bad_fwd["ok"])
            self.assertEqual(bad_fwd["error"]["code"], "source_read_denied")
            self.assertTrue(bad_fwd["error"]["needs_setup"])
            self.assertEqual(bad_fwd["error"]["missing_permission"], "read")

            # Account-wide reaction clear without explicit chat_id is forbidden
            bad_react = await self.dispatcher.dispatch_raw({
                "action": "execute_write",
                "caller": alice_dm,
                "params": {"mode": "personal", "action_kind": "mark_reactions_read"},
            })
            self.assertFalse(bad_react["ok"])
            self.assertEqual(bad_react["error"]["code"], "chat_id_required")

        asyncio.run(scenario())
        self.assertEqual(
            [a["kind"] for a in self.backend.sent_actions],
            ["send_message", "edit_message", "forward_message", "click_button", "mark_reactions_read"],
        )

    def test_shared_mode_write_and_bb_scheduled_recheck_and_digest(self) -> None:
        async def scenario() -> None:
            alice_dm = caller_env(self.ALICE, chat_kind="person", is_admin=True)
            bob_group = caller_env(self.BOB, chat_kind="group", is_admin=False)

            # Shared mode: Bob can write to SHARED_RW, denied on SHARED_RO with needs_setup (can_setup=False for non-admin)
            ro_denied = await self.dispatcher.dispatch_raw({
                "action": "execute_write",
                "caller": bob_group,
                "params": {"mode": "shared", "chat_id": self.SHARED_RO, "text": "No write"},
            })
            self.assertFalse(ro_denied["ok"])
            self.assertEqual(ro_denied["error"]["code"], "chat_write_denied")
            self.assertTrue(ro_denied["error"]["needs_setup"])
            self.assertFalse(ro_denied["error"]["can_setup"])

            rw_ok = await self.dispatcher.dispatch_raw({
                "action": "execute_write",
                "caller": bob_group,
                "params": {"mode": "shared", "chat_id": self.SHARED_RW, "text": "Отчёт компании готов"},
            })
            self.assertTrue(rw_ok["ok"])

            # Simulate BB automation firing later after service restart: fresh store/writer re-checks live rights!
            restarted_store = EncryptedConnectionStore(self.base / "state", self.key_path)
            restarted_reader = ReadOperations(
                store=restarted_store, audit=self.audit, client_factory=self.backend.factory,
                download_root=self.base / "downloads",
            )
            restarted_writer = WriteOperations(
                store=restarted_store, audit=self.audit, client_factory=self.backend.factory,
                reader=restarted_reader,
            )
            restarted_disp = TelegramIntegrationDispatcher(
                store=restarted_store, audit=self.audit, client_factory=self.backend.factory,
                reader=restarted_reader, writer=restarted_writer,
            )

            # 1. Scheduled call succeeds while write permission is still active
            sched_ok = await restarted_disp.dispatch_raw({
                "action": "execute_write",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_DST, "text": "По расписанию BB"},
            })
            self.assertTrue(sched_ok["ok"])

            # 2. If write permission is revoked before the BB schedule fires -> blocked with chat_write_denied!
            rec = restarted_store.load("personal", self.ALICE)
            rec.permissions[str(self.CHAT_DST)].write = False
            restarted_store.save(rec)
            sched_revoked = await restarted_disp.dispatch_raw({
                "action": "execute_write",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_DST, "text": "После отзыва права"},
            })
            self.assertFalse(sched_revoked["ok"])
            self.assertEqual(sched_revoked["error"]["code"], "chat_write_denied")

            # 3. Digest bundle returns permitted chats with links and excludes unpermitted chats
            digest = await restarted_disp.dispatch_raw({
                "action": "prepare_digest",
                "caller": alice_dm,
                "params": {"mode": "personal", "since": "2026-12-01T00:00:00+00:00"},
            })
            self.assertTrue(digest["ok"])
            self.assertEqual(digest["result"]["total_messages"], 1)
            self.assertEqual(digest["result"]["chats"][0]["messages"][0]["url"], "https://t.me/c/301/101")

            # 4. Disconnect revokes session and blocks subsequent scheduled sends/reads with needs_setup
            disc = await restarted_disp.dispatch_raw({
                "action": "disconnect",
                "caller": alice_dm,
                "params": {"mode": "personal"},
            })
            self.assertTrue(disc["ok"])
            after_disc = await restarted_disp.dispatch_raw({
                "action": "execute_write",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_DST, "text": "После отключения"},
            })
            self.assertFalse(after_disc["ok"])
            self.assertEqual(after_disc["error"]["code"], "not_connected")
            self.assertTrue(after_disc["error"]["needs_setup"])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
