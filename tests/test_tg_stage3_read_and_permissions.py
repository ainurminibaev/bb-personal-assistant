"""Stage 3 tests: default-deny, manager-only permission updates, two-user isolation, shared reads, and needs_setup refusals."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "telegram-account"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_tg_client import FakeTelegramBackend  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import TgAttachment, TgDialog, TgMessage, TgTopic, TgUser  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord  # noqa: E402
from service.operations_read import ReadOperations  # noqa: E402
from service.permissions import PermissionManager  # noqa: E402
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


class Stage3ReadAndPermissionsTests(unittest.TestCase):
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
        self.CHAT_X = -100101
        self.CHAT_Y = -100102
        self.SHARED_OPEN = -100201
        self.SHARED_CLOSED = -100202

        self.backend.add_account(
            "sess_alice",
            TgUser(id=self.ALICE, first_name="AliceDemo"),
            dialogs=[
                TgDialog(id=self.CHAT_X, title="Chat Alpha", chat_type="forum"),
                TgDialog(id=self.CHAT_Y, title="Chat Secret", chat_type="group"),
            ],
        )
        self.backend.add_account(
            "sess_company",
            TgUser(id=self.COMPANY, first_name="CompanyDemo"),
            dialogs=[
                TgDialog(id=self.SHARED_OPEN, title="Company News", chat_type="supergroup"),
                TgDialog(id=self.SHARED_CLOSED, title="Board Private", chat_type="supergroup"),
            ],
        )
        self.backend.topics[self.CHAT_X] = [TgTopic(id=42, title="Release Plan"), TgTopic(id=43, title="Random")]
        self.backend.add_message(
            TgMessage(
                id=1, chat_id=self.CHAT_X, date_iso="2026-12-01T10:00:00+00:00",
                sender_id=10009, sender_name="Ivan", text="Deploy report ready",
                topic_id=42, attachment=TgAttachment(filename="../../etc/report.pdf", size_bytes=12),
                url="https://t.me/c/101/1",
            ),
            media=b"PDF_CONTENT!",
        )
        self.backend.add_message(
            TgMessage(
                id=2, chat_id=self.CHAT_Y, date_iso="2026-12-01T11:00:00+00:00",
                sender_id=10009, sender_name="Ivan", text="Top secret salary note",
                url="https://t.me/c/102/2",
            ),
        )
        self.backend.add_message(
            TgMessage(
                id=10, chat_id=self.SHARED_OPEN, date_iso="2026-12-02T09:00:00+00:00",
                sender_id=10001, sender_name="AliceDemo", text="Weekly company update",
                url="https://t.me/c/201/10",
            ),
        )
        self.backend.add_message(
            TgMessage(
                id=11, chat_id=self.SHARED_CLOSED, date_iso="2026-12-02T09:30:00+00:00",
                sender_id=10001, sender_name="AliceDemo", text="Closed board minutes",
                url="https://t.me/c/202/11",
            ),
        )
        self.backend.unread_reactions[(self.CHAT_X, None)] = {"unread_reactions": 3, "unread_mentions": 1}

        self.store.save(ConnectionRecord(
            connection_id=f"personal-{self.ALICE}",
            mode="personal",
            owner_user_id=self.ALICE,
            telegram_user_id=self.ALICE,
            session_string="sess_alice",
            permissions={},
        ))
        self.store.save(ConnectionRecord(
            connection_id="shared",
            mode="shared",
            owner_user_id=self.ALICE,
            telegram_user_id=self.COMPANY,
            session_string="sess_company",
            permissions={
                str(self.SHARED_OPEN): ChatPermissions(read=True, write=False, download=False, title="Company News", chat_type="supergroup"),
            },
        ))

        self.perms = PermissionManager(store=self.store, audit=self.audit, client_factory=self.backend.factory)
        self.reader = ReadOperations(
            store=self.store,
            audit=self.audit,
            client_factory=self.backend.factory,
            download_root=self.base / "downloads",
            max_download_bytes=1024,
        )
        self.dispatcher = TelegramIntegrationDispatcher(
            store=self.store,
            audit=self.audit,
            client_factory=self.backend.factory,
            permissions=self.perms,
            reader=self.reader,
        )

    def test_chat_permission_schema_drops_legacy_topic_field(self) -> None:
        perms = ChatPermissions.from_dict({"read": True, "topics": [7]})
        self.assertNotIn("topics", perms.to_dict())
        self.assertTrue(perms.allows("read"))
        self.assertFalse(perms.allows("download"))

    def test_default_deny_needs_setup_and_direct_permission_update_by_manager(self) -> None:
        async def scenario() -> None:
            alice_dm = caller_env(self.ALICE)

            # Case 1 (needs_setup: missing_permission): default-deny returns needs_setup=True + missing_permission="read"
            denied = await self.dispatcher.dispatch_raw({
                "action": "read_history",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X},
            })
            self.assertFalse(denied["ok"])
            self.assertEqual(denied["error"]["code"], "chat_access_denied")
            self.assertTrue(denied["error"]["needs_setup"])
            self.assertEqual(denied["error"]["setup_reason"], "missing_permission")
            self.assertEqual(denied["error"]["missing_permission"], "read")
            self.assertTrue(denied["error"]["can_setup"])

            # Alice enables read on "Alpha" via set_permissions (after agent confirmed in conversation)
            applied = await self.dispatcher.dispatch_raw({
                "action": "set_permissions",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_query": "Alpha", "read": True},
            })
            self.assertTrue(applied["ok"])
            self.assertEqual(applied["result"]["chat_id"], self.CHAT_X)
            self.assertTrue(applied["result"]["permissions"]["read"])
            self.assertFalse(applied["result"]["permissions"]["download"])

            # Read, topics, search, dump, reactions_check work on CHAT_X
            hist = await self.dispatcher.dispatch_raw({
                "action": "read_history",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X, "topic_id": 42},
            })
            self.assertTrue(hist["ok"])
            self.assertIn("Deploy report", hist["result"]["messages"][0]["text"])

            topics = await self.dispatcher.dispatch_raw({
                "action": "list_topics",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X},
            })
            self.assertTrue(topics["ok"])
            self.assertEqual(len(topics["result"]["topics"]), 2)

            # Global search never leaks unpermitted CHAT_Y
            search_secret = await self.dispatcher.dispatch_raw({
                "action": "search_messages",
                "caller": alice_dm,
                "params": {"mode": "personal", "query": "salary"},
            })
            self.assertEqual(search_secret["result"]["results"], [])

            search_hit = await self.dispatcher.dispatch_raw({
                "action": "search_messages",
                "caller": alice_dm,
                "params": {"mode": "personal", "query": "Deploy"},
            })
            self.assertEqual(len(search_hit["result"]["results"]), 1)

            reacts = await self.dispatcher.dispatch_raw({
                "action": "reactions_check",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X},
            })
            self.assertEqual(reacts["result"]["chats"][0]["unread_reactions"], 3)

            # Download without download=True flag returns needs_setup with missing_permission="download"
            dl_denied = await self.dispatcher.dispatch_raw({
                "action": "download_media",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X, "message_id": 1},
            })
            self.assertFalse(dl_denied["ok"])
            self.assertTrue(dl_denied["error"]["needs_setup"])
            self.assertEqual(dl_denied["error"]["missing_permission"], "download")

            # Enable download=True -> download works and strips path traversal
            await self.dispatcher.dispatch_raw({
                "action": "set_permissions",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X, "download": True},
            })
            dl_ok = await self.dispatcher.dispatch_raw({
                "action": "download_media",
                "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X, "message_id": 1},
            })
            self.assertTrue(dl_ok["ok"])
            saved = Path(dl_ok["result"]["path"])
            self.assertEqual(saved.read_bytes(), b"PDF_CONTENT!")
            self.assertIn(self.reader.download_root, saved.resolve().parents)

        asyncio.run(scenario())

    def test_two_user_isolation_not_connected_needs_setup_and_shared_mode(self) -> None:
        rec = self.store.load("personal", self.ALICE)
        rec.permissions[str(self.CHAT_X)] = ChatPermissions(read=True, title="Chat Alpha")
        self.store.save(rec)

        async def scenario() -> None:
            alice_dm = caller_env(self.ALICE, chat_kind="person", is_admin=True)
            alice_group = caller_env(self.ALICE, chat_kind="group", is_admin=True)
            bob_dm = caller_env(self.BOB, chat_kind="person", is_admin=False)

            # Case 2 (needs_setup: not_connected): Bob has no personal Telegram -> returns not_connected + needs_setup=True,
            # NEVER disclosing Alice's personal chat X!
            bob_personal = await self.dispatcher.dispatch_raw({
                "action": "read_history",
                "caller": bob_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X},
            })
            self.assertFalse(bob_personal["ok"])
            self.assertEqual(bob_personal["error"]["code"], "not_connected")
            self.assertTrue(bob_personal["error"]["needs_setup"])
            self.assertEqual(bob_personal["error"]["setup_reason"], "not_connected")
            self.assertTrue(bob_personal["error"]["can_setup"])
            self.assertNotIn("Alpha", bob_personal["error"]["message"])

            # Alice cannot read personal chat inside a group thread
            in_group = await self.dispatcher.dispatch_raw({
                "action": "read_history",
                "caller": alice_group,
                "params": {"mode": "personal", "chat_id": self.CHAT_X},
            })
            self.assertFalse(in_group["ok"])
            self.assertEqual(in_group["error"]["code"], "personal_dm_only")
            self.assertTrue(in_group["error"]["needs_setup"])
            self.assertTrue(in_group["error"]["can_setup"])

            # Shared mode: both Alice and Bob read SHARED_OPEN, both get needs_setup on SHARED_CLOSED
            # (with can_setup=True only for admin Alice, False for non-admin Bob).
            for who, expected_can_setup in ((alice_dm, True), (bob_dm, False)):
                ok_shared = await self.dispatcher.dispatch_raw({
                    "action": "read_history",
                    "caller": who,
                    "params": {"mode": "shared", "chat_id": self.SHARED_OPEN},
                })
                self.assertTrue(ok_shared["ok"])
                self.assertEqual(ok_shared["result"]["messages"][0]["text"], "Weekly company update")

                denied_shared = await self.dispatcher.dispatch_raw({
                    "action": "read_history",
                    "caller": who,
                    "params": {"mode": "shared", "chat_id": self.SHARED_CLOSED},
                })
                self.assertFalse(denied_shared["ok"])
                self.assertTrue(denied_shared["error"]["needs_setup"])
                self.assertEqual(denied_shared["error"]["can_setup"], expected_can_setup)

            # Non-admin Bob cannot change shared permissions
            bob_shared_perm = await self.dispatcher.dispatch_raw({
                "action": "set_permissions",
                "caller": bob_dm,
                "params": {"mode": "shared", "chat_id": self.SHARED_CLOSED, "read": True},
            })
            self.assertFalse(bob_shared_perm["ok"])
            self.assertEqual(bob_shared_perm["error"]["code"], "admin_required")

        asyncio.run(scenario())

    def test_history_marks_messages_written_from_the_connected_account(self) -> None:
        # С29: a subscription to a person's answer must not wake the thread on the owner's own messages.
        self.backend.add_message(TgMessage(
            id=3, chat_id=self.CHAT_X, date_iso="2026-12-01T10:05:00+00:00",
            sender_id=self.ALICE, sender_name="AliceDemo", text="Thanks, looking", topic_id=42,
        ))

        async def scenario() -> None:
            alice_dm = caller_env(self.ALICE)
            applied = await self.dispatcher.dispatch_raw({
                "action": "set_permissions", "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X, "read": True},
            })
            self.assertTrue(applied["ok"])
            hist = await self.dispatcher.dispatch_raw({
                "action": "read_history", "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X, "topic_id": 42},
            })
            self.assertTrue(hist["ok"])
            own = {m["id"]: m["own"] for m in hist["result"]["messages"]}
            self.assertEqual(own, {1: False, 3: True})

            shared = await self.dispatcher.dispatch_raw({
                "action": "read_history", "caller": alice_dm,
                "params": {"mode": "shared", "chat_id": self.SHARED_OPEN},
            })
            self.assertTrue(shared["ok"])
            # The shared account is the company's: Alice's message there is a person's, not the account's own.
            self.assertEqual([m["own"] for m in shared["result"]["messages"]], [False])

        asyncio.run(scenario())

    def test_history_gives_the_selected_quote_signed_as_the_original_words(self) -> None:
        # С148: «Да» to one of several questions — the agent sees which one, and does not take it for the answer.
        from types import SimpleNamespace as NS
        from service.client_adapter import _to_tg_message

        def message(mid: int, reply: object) -> TgMessage:
            return _to_tg_message(NS(id=mid, date=None, sender_id=self.BOB, sender=NS(first_name="BobDemo"),
                                     raw_text="Да", reply_to=reply), self.CHAT_X, None, None)

        same_peer = NS(channel_id=-self.CHAT_X - 10**12) if self.CHAT_X < -10**12 else NS(chat_id=-self.CHAT_X)
        for m in (
            message(20, NS(reply_to_msg_id=9, quote_text="Берём вторник?")),
            message(21, NS(reply_to_msg_id=9, quote_text=None)),
            message(22, None),
            message(23, NS(reply_to_msg_id=5, quote_text="Смета готова?", reply_to_peer_id=NS(channel_id=777))),
            message(24, NS(reply_to_msg_id=None, quote_text="Кто едет?", reply_from=NS(from_name="X"))),
            message(25, NS(reply_to_msg_id=9, quote_text="Берём среду?", reply_to_peer_id=same_peer)),
        ):
            self.backend.add_message(m)

        async def scenario() -> None:
            alice_dm = caller_env(self.ALICE)
            ask = {"action": "read_history", "caller": alice_dm, "params": {"mode": "personal", "chat_id": self.CHAT_X}}
            closed = await self.dispatcher.dispatch_raw(ask)
            self.assertFalse(closed["ok"])
            self.assertNotIn("вторник", json.dumps(closed, ensure_ascii=False))
            await self.dispatcher.dispatch_raw({
                "action": "set_permissions", "caller": alice_dm,
                "params": {"mode": "personal", "chat_id": self.CHAT_X, "read": True},
            })
            hist = await self.dispatcher.dispatch_raw(ask)
            self.assertTrue(hist["ok"], hist)
            got = {m["id"]: m for m in hist["result"]["messages"]}
            self.assertEqual((got[20]["text"], got[20]["reply_to_id"]), ("Да", 9))
            self.assertEqual(got[20]["reply_quote"]["text"], "Берём вторник?")
            self.assertIn("not of sender_name", got[20]["reply_quote"]["whose"])
            self.assertNotIn("other_chat", got[20]["reply_quote"])
            self.assertEqual(got[21]["reply_to_id"], 9)
            for plain in (21, 22):
                self.assertNotIn("reply_quote", got[plain])
            self.assertEqual((got[23]["reply_quote"]["text"], got[23]["reply_quote"]["other_chat"]), ("Смета готова?", True))
            self.assertTrue(got[24]["reply_quote"]["other_chat"])
            self.assertNotIn("other_chat", got[25]["reply_quote"])

        asyncio.run(scenario())



if __name__ == "__main__":
    unittest.main()
