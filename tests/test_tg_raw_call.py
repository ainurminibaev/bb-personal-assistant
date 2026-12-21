"""raw_call: any Telegram method over the owner's own connection, by the service's rules (owner's decision 20.12).

Reads go freely (a chat's read right; the whole account only when every chat is open), a change needs write in
every chat it names and is journaled, dangerous methods are refused, the answer is JSON without binary data, and
FLOOD_WAIT behaves as for every other action.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-account"))

from service import client_adapter  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import FloodGuard, FloodWait, TgUser  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord, ServiceError  # noqa: E402

HAS_TELETHON = __import__("importlib").util.find_spec("telethon") is not None

OWNER = 900001
FRIEND = 7001                  # a private chat (made-up ids)
GROUP = -1001234567890          # a supergroup
OWNER_CALLER = {"chatKind": "owner", "telegramUserId": OWNER, "isOwner": True, "isAdmin": True, "hasBotAccess": True}


class FakeAdapter:
    """What raw_call needs of a connection: the raw Telethon call, chats by id, the account itself."""

    def __init__(self, sent: list, answers: list, raw=None) -> None:
        from telethon import types

        self.sent, self.answers = sent, answers
        self.entities = {FRIEND: types.InputPeerUser(user_id=FRIEND, access_hash=11),
                         GROUP: types.InputPeerChannel(channel_id=1234567890, access_hash=22)}
        self.raw = raw

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def get_me(self):
        return TgUser(id=OWNER)

    async def resolve_entity(self, chat_id: int):
        if chat_id not in self.entities:
            raise ValueError("Could not find the input entity")
        return self.entities[chat_id]

    def raw_client(self):
        if self.raw is not None:
            return self.raw

        async def call(request):
            self.sent.append(request)
            answer = self.answers.pop(0) if self.answers else None
            if isinstance(answer, Exception):
                raise answer
            return answer
        return call


@unittest.skipUnless(HAS_TELETHON, "telethon is not installed")
class RawCallTest(unittest.TestCase):
    def setUp(self) -> None:
        from telethon import functions, types

        from service.operations_read import ReadOperations
        from service.operations_write import WriteOperations
        from service.unix_server import TelegramIntegrationDispatcher

        self.functions, self.types = functions, types
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        generate_key_file(base / "k")
        self.store = EncryptedConnectionStore(base / "state", base / "k")
        self.audit_path = base / "audit.jsonl"
        audit = AuditLogger(self.audit_path)
        self.save()
        self.sent: list = []
        self.answers: list = []
        self.raw = None
        factory = lambda _session: FakeAdapter(self.sent, self.answers, self.raw)  # noqa: E731
        reader = ReadOperations(store=self.store, audit=audit, client_factory=factory, download_root=base / "dl")
        writer = WriteOperations(store=self.store, audit=audit, client_factory=factory, reader=reader)
        self.dispatcher = TelegramIntegrationDispatcher(store=self.store, audit=audit, client_factory=factory,
                                                        reader=reader, writer=writer)

    def save(self, *, all_chats=True, permissions=None) -> None:
        self.store.save(ConnectionRecord(connection_id=f"personal-{OWNER}", mode="personal", owner_user_id=OWNER,
                                         telegram_user_id=OWNER, session_string="sess_owner", all_chats=all_chats,
                                         imported=True, permissions=permissions or {}))

    def call(self, method, params=None, caller=None, **extra):
        payload = {"action": "raw_call", "caller": caller or OWNER_CALLER,
                   "params": {"method": method, "params": params or {}, **extra}}
        return asyncio.new_event_loop().run_until_complete(self.dispatcher.dispatch_raw(payload))

    def journal(self) -> list[dict]:
        if not self.audit_path.exists():
            return []
        return [json.loads(line) for line in self.audit_path.read_text().splitlines()]

    def refused(self, res, code) -> None:
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["error"]["code"], code, res)

    # Reads

    def test_a_read_in_a_chat_goes_and_comes_back_as_json_without_binary_data(self) -> None:
        t = self.types
        self.answers.append([t.PhotoStrippedSize(type="i", bytes=b"\x01\x02\x03"),
                             t.updates.State(pts=1, qts=0, date=dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc),
                                             seq=0, unread_count=2)])
        res = self.call("messages.GetHistory", {"peer": FRIEND, "offset_id": 0, "offset_date": None, "add_offset": 0,
                                                "limit": 5, "max_id": 0, "min_id": 0, "hash": 0})
        self.assertTrue(res["ok"], res)
        out = res["result"]
        self.assertEqual((out["method"], out["kind"], out["chats"]), ("messages.GetHistory", "read", [FRIEND]))
        self.assertEqual(out["result"][0]["bytes"], {"_binary_bytes": 3})
        self.assertEqual(out["result"][1]["date"], "2026-12-20T00:00:00+00:00")
        request = self.sent[0]
        self.assertIsInstance(request, self.functions.messages.GetHistoryRequest)
        self.assertEqual(request.peer, self.types.InputPeerUser(user_id=FRIEND, access_hash=11))
        self.assertEqual([(e["action"], e["outcome"], e["chat_id"], e["reason"]) for e in self.journal()],
                         [("raw_call:messages.GetHistory", "ok", FRIEND, "read")])

    def test_the_method_may_be_named_as_in_telethon(self) -> None:
        for name in ("functions.messages.GetPeerDialogsRequest", "messages.GetPeerDialogsRequest"):
            res = self.call(name, {"peers": [{"_": "InputDialogPeer", "peer": FRIEND}]})
            self.refused(res, "invalid_params")  # a ready-made input peer, even wrapped, is not accepted
        res = self.call("messages.GetPeerDialogs", {"peers": [FRIEND, GROUP]})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["result"]["chats"], sorted([FRIEND, GROUP]))

    def test_a_nested_type_without_fields_is_built(self) -> None:
        # ChannelParticipantsRecent, InputMessagesFilterEmpty…: no fields of their own (stand 21.12).
        res = self.call("messages.Search", {"peer": FRIEND, "q": "", "filter": {"_": "InputMessagesFilterEmpty"},
                                            "min_date": None, "max_date": None, "offset_id": 0, "add_offset": 0,
                                            "limit": 1, "max_id": 0, "min_id": 0, "hash": 0})
        self.assertTrue(res["ok"], res)
        self.refused(self.call("messages.Search", {"peer": FRIEND, "q": "", "filter": {"_": "InputMessagesFilterEmpty", "x": 1},
                                                   "min_date": None, "max_date": None, "offset_id": 0, "add_offset": 0,
                                                   "limit": 1, "max_id": 0, "min_id": 0, "hash": 0}), "invalid_params")

    def test_a_read_over_the_whole_account_needs_every_chat_open(self) -> None:
        params = {"offset_date": None, "offset_id": 0, "offset_peer": {"_": "InputPeerEmpty"}, "limit": 5, "hash": 0}
        self.assertTrue(self.call("messages.GetDialogs", params)["ok"])
        self.save(permissions={str(GROUP): ChatPermissions(read=False)})
        self.refused(self.call("messages.GetDialogs", params), "raw_call_read_closed_chats")
        self.save(all_chats=False, permissions={str(FRIEND): ChatPermissions(read=True, write=True)})
        # Even naming an open chat: GetDialogs from an offset chat lists every chat.
        self.refused(self.call("messages.GetDialogs", {**params, "offset_peer": FRIEND}), "raw_call_needs_all_chats")
        self.refused(self.call("messages.SendReaction", {"peer": FRIEND, "msg_id": 1}), "raw_call_needs_all_chats")
        self.assertEqual(len(self.sent), 1)

    def test_a_read_in_a_closed_chat_is_refused(self) -> None:
        self.save(permissions={str(FRIEND): ChatPermissions(read=False, write=True)})
        self.refused(self.call("messages.GetPeerDialogs", {"peers": [FRIEND]}), "raw_call_read_closed_chats")
        self.refused(self.call("messages.GetPeerDialogs", {"peers": [GROUP]}), "raw_call_read_closed_chats")
        self.assertEqual(self.sent, [])

    # Changes

    def test_a_change_goes_with_write_in_its_chat_and_is_journaled(self) -> None:
        self.answers.append(self.types.Updates(updates=[], users=[], chats=[], date=dt.datetime(2026, 12, 20), seq=0))
        res = self.call("messages.SendReaction",
                        {"peer": GROUP, "msg_id": 5, "reaction": [{"_": "ReactionEmoji", "emoticon": "👍"}]})
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["result"]["kind"], res["result"]["chats"]), ("change", [GROUP]))
        self.assertEqual(self.sent[0].peer, self.types.InputPeerChannel(channel_id=1234567890, access_hash=22))
        self.assertEqual(self.sent[0].reaction, [self.types.ReactionEmoji(emoticon="👍")])
        self.assertIn(("raw_call:messages.SendReaction", "ok", GROUP, "change"),
                      [(e["action"], e["outcome"], e["chat_id"], e["reason"]) for e in self.journal()])

    def test_a_change_where_write_is_closed_is_refused_before_telegram(self) -> None:
        self.save(permissions={str(GROUP): ChatPermissions(read=True)})
        res = self.call("channels.EditTitle", {"channel": GROUP, "title": "New"})
        self.refused(res, "chat_write_denied")
        self.assertTrue(res["error"]["needs_setup"])
        self.assertEqual(self.sent, [])
        self.assertEqual([(e["action"], e["outcome"], e["reason"]) for e in self.journal()],
                         [("raw_call", "denied", "chat_write_denied")])

    def test_a_basic_group_named_by_chat_id_is_its_place(self) -> None:
        self.save(permissions={"-555": ChatPermissions(read=True)})
        res = self.call("messages.EditChatTitle", {"chat_id": 555, "title": "New"})
        self.refused(res, "chat_write_denied")

    def test_a_change_without_a_chat_has_no_right_to_allow_it(self) -> None:
        for method, params in (("messages.DeleteMessages", {"id": [1, 2]}),
                               ("account.UpdateProfile", {"about": "x"}),
                               ("contacts.ImportContacts", {"contacts": []})):
            with self.subTest(method=method):
                self.refused(self.call(method, params), "raw_call_no_place")
        self.assertEqual(self.sent, [])
        # Deleting own messages has its own action with a named chat; the refusal points there (С140).
        hint = self.call("messages.DeleteMessages", {"id": [1], "revoke": True})
        self.assertIn("tg_account_delete", hint["error"]["message"])

    # Refusals whatever the rights

    def test_dangerous_methods_are_refused(self) -> None:
        for method, params in (
            ("auth.LogOut", {}),
            ("auth.ResetAuthorizations", {}),
            ("account.ResetAuthorization", {"hash": 1}),
            ("auth.ExportAuthorization", {"dc_id": 2}),
            ("account.DeleteAccount", {"reason": "x"}),
            ("account.GetPassword", {}),
            ("account.UpdatePasswordSettings", {}),
            ("account.SendChangePhoneCode", {}),
            ("account.ChangePhone", {}),
            ("account.SetAccountTTL", {}),
            ("account.InitTakeoutSession", {}),
            ("account.RegisterDevice", {}),
            ("wallet.ExportSecretPhrase", {}),
            ("InvokeWithLayer", {}),
            ("upload.GetFile", {}),
            ("payments.SendStarsForm", {}),
            ("messages.SendPaidReaction", {}),
        ):
            with self.subTest(method=method):
                res = self.call(method, params)
                if res["error"]["code"] == "unknown_method":
                    continue  # not in this Telethon version
                self.refused(res, "raw_call_forbidden")
        res = self.call("messages.SendMessage", {"peer": FRIEND, "message": "hi", "allow_paid_stars": 10})
        self.refused(res, "raw_call_forbidden")
        self.assertEqual(self.sent, [])

    def test_only_the_owner_from_the_owners_conversation(self) -> None:
        for caller, extra in (
            ({**OWNER_CALLER, "chatKind": "person"}, {}),
            ({**OWNER_CALLER, "chatKind": "group"}, {}),
            ({**OWNER_CALLER, "isOwner": False}, {}),
            (OWNER_CALLER, {"mode": "shared"}),
        ):
            with self.subTest(caller=caller, extra=extra):
                self.refused(self.call("messages.GetPeerDialogs", {"peers": [FRIEND]}, caller, **extra),
                             "raw_call_owner_only")
        other = {**OWNER_CALLER, "telegramUserId": OWNER + 1}
        self.refused(self.call("messages.GetPeerDialogs", {"peers": [FRIEND]}, other), "not_connected")
        self.assertEqual(self.sent, [])

    def test_chats_are_named_by_id_never_by_a_ready_made_peer(self) -> None:
        res = self.call("messages.GetPeerDialogs",
                        {"peers": [{"_": "InputDialogPeer", "peer": {"_": "InputPeerUser", "user_id": 1, "access_hash": 2}}]})
        self.refused(res, "invalid_params")
        res = self.call("channels.EditTitle", {"channel": {"_": "InputChannel", "channel_id": 1, "access_hash": 2},
                                               "title": "x"})
        self.refused(res, "invalid_params")
        self.refused(self.call("messages.GetPeerDialogs", {"peers": [424242]}), "chat_not_found")
        self.assertEqual(self.sent, [])

    def test_saved_messages_are_named_me(self) -> None:
        res = self.call("messages.GetPeerDialogs", {"peers": ["me"]})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["result"]["chats"], [OWNER])
        self.assertEqual(self.sent[0].peers, [self.types.InputDialogPeer(peer=self.types.InputPeerSelf())])

    def test_mistakes_are_said_plainly(self) -> None:
        self.refused(self.call("messages.NoSuchThing"), "unknown_method")
        self.refused(self.call("rm -rf"), "unknown_method")
        res = self.call("messages.GetPeerDialogs", {"peers": [FRIEND], "colour": 1})
        self.refused(res, "invalid_params")
        self.assertIn("peers", res["error"]["message"])
        self.refused(self.call("messages.GetPeerDialogs", {}), "invalid_params")
        self.refused(self.call("messages.GetHistory", {"peer": FRIEND, "offset_id": "x", "offset_date": None,
                                                       "add_offset": 0, "limit": 1, "max_id": 0, "min_id": 0,
                                                       "hash": 0}), "invalid_params")
        self.assertEqual(self.sent, [])

    def test_telegram_refusal_and_too_large_answer(self) -> None:
        from telethon import errors

        self.answers.append(errors.ChatWriteForbiddenError(request=None))
        res = self.call("messages.SendReaction", {"peer": GROUP, "msg_id": 5})
        self.refused(res, "telegram_rejected")
        self.assertIn("ChatWriteForbidden", res["error"]["message"])
        self.answers.append([self.types.ReactionEmoji(emoticon="x" * 1000)] * 1000)
        self.refused(self.call("messages.GetPeerDialogs", {"peers": [FRIEND]}), "result_too_large")

    def test_flood_wait_is_said_as_for_every_action(self) -> None:
        self.answers.append(FloodWait(42))
        res = self.call("messages.GetPeerDialogs", {"peers": [FRIEND]})
        self.refused(res, "flood_wait")
        self.assertEqual(res["error"]["retry_after"], 42)


@unittest.skipUnless(HAS_TELETHON, "telethon is not installed")
class RawCallThroughTheGuardTest(unittest.TestCase):
    """The real guarded Telethon client underneath: a short wait is waited out once, a long one refused."""

    def test_short_and_long_waits(self) -> None:
        from telethon import TelegramClient, errors
        from telethon.sessions import StringSession

        from service import raw_call

        sent, sleeps, answers = [], [], []

        async def network(_self, sender, request, ordered=False, flood_sleep_threshold=None):
            sent.append(type(request).__name__)
            answer = answers.pop(0) if answers else None
            if isinstance(answer, Exception):
                raise answer
            return answer

        now = [1_000_000.0]

        async def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        with patch.object(TelegramClient, "_call", network), patch("asyncio.sleep", sleep):
            client = client_adapter._guarded_client_class()(StringSession(), 1, "0" * 32, flood_sleep_threshold=0)
            client.flood_guard = FloodGuard(clock=lambda: now[0])
            adapter = FakeAdapter([], [], raw=client)
            rec = ConnectionRecord(connection_id="personal-1", mode="personal", owner_user_id=OWNER,
                                   telegram_user_id=OWNER, session_string="s", all_chats=True, imported=True)
            run = lambda: asyncio.new_event_loop().run_until_complete(  # noqa: E731
                raw_call.run(adapter, rec, "messages.GetPeerDialogs", {"peers": [FRIEND]}))
            answers.append(errors.FloodWaitError(request=None, capture=20))
            self.assertEqual(run()[1], "read")
            self.assertEqual((sent, sleeps), (["GetPeerDialogsRequest"] * 2, [20]))
            answers.append(errors.FloodWaitError(request=None, capture=600))
            with self.assertRaises(FloodWait):
                run()
            with self.assertRaises(FloodWait):
                run()  # nothing goes to Telegram while it asked to wait
            self.assertEqual(len(sent), 3)


@unittest.skipUnless(HAS_TELETHON, "telethon is not installed")
class ClassificationTest(unittest.TestCase):
    def test_every_telethon_method_is_read_change_or_refused(self) -> None:
        from telethon.tl import alltlobjects

        from service import raw_call

        counts = {"read": 0, "change": 0, "forbidden": 0}
        for cls in alltlobjects.tlobjects.values():
            if not cls.__module__.startswith("telethon.tl.functions"):
                continue
            ns = cls.__module__.split(".")[-1]
            name = f"{ns}.{cls.__name__[:-7]}"
            try:
                kind = raw_call.classify(name)
            except ServiceError as err:
                self.assertEqual(err.code, "raw_call_forbidden")
                kind = "forbidden"
            counts[kind] += 1
            if ns in ("auth", "upload", "functions", "wallet") or "Password" in name:
                self.assertEqual(kind, "forbidden", name)
        self.assertGreater(counts["read"], 200)
        self.assertGreater(counts["change"], 200)
        for name, kind in (("messages.GetBotCallbackAnswer", "change"), ("account.GetAuthorizations", "read"),
                           ("messages.ReadHistory", "change"), ("contacts.ResolveUsername", "read")):
            self.assertEqual(raw_call.classify(name), kind, name)


if __name__ == "__main__":
    unittest.main()
