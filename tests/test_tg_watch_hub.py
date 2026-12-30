"""С29 on the service side: one connection per account, new messages by events, FLOOD_WAIT waited out and logged."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "telegram-account"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_tg_client import FakeTelegramBackend  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import FloodGuard, FloodWait, TgDialog, TgMessage, TgReaction, TgUser  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord  # noqa: E402
from service.operations_read import ReadOperations  # noqa: E402
from service.shared_clients import SharedClients  # noqa: E402
from service.unix_server import TelegramIntegrationDispatcher  # noqa: E402
from service.watch_hub import WatchHub  # noqa: E402

OWNER, PERSON, OTHER = 20001, 20009, 20010
CHAT_A, CHAT_B, CLOSED = 5001, 5002, 5003  # invented private chats


def caller() -> dict:
    return {"threadId": "thr_owner", "rootThreadId": "thr_owner", "chatKind": "owner", "chatId": OWNER, "topicId": 0,
            "telegramUserId": OWNER, "isOwner": True, "isAdmin": True, "hasBotAccess": True}


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class WatchHubTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        generate_key_file(base / "k")
        self.store = EncryptedConnectionStore(base / "state", base / "k")
        self.audit_path = base / "audit.jsonl"
        self.audit = AuditLogger(self.audit_path)
        self.backend = FakeTelegramBackend()
        self.backend.add_account("sess_owner", TgUser(id=OWNER, first_name="Owner"),
                                 dialogs=[TgDialog(id=c, title=f"Chat {c}", chat_type="private") for c in (CHAT_A, CHAT_B, CLOSED)])
        self.backend.add_message(TgMessage(id=10, chat_id=CHAT_A, date_iso="2026-12-19T10:00:00+00:00",
                                           sender_id=OWNER, sender_name="Owner", text="question"))
        self.store.save(ConnectionRecord(
            connection_id=f"personal-{OWNER}", mode="personal", owner_user_id=OWNER, telegram_user_id=OWNER,
            session_string="sess_owner",
            permissions={str(CHAT_A): ChatPermissions(read=True, title="Пётр"), str(CHAT_B): ChatPermissions(read=True, title="Анна")},
        ))
        self.clock = Clock()
        self.clients = SharedClients(self.backend.factory)
        self.reader = ReadOperations(store=self.store, audit=self.audit, client_factory=self.clients.factory,
                                     download_root=base / "downloads")
        self.hub = WatchHub(audit=self.audit, reader=self.reader, clients=self.clients, clock=self.clock)
        self.dispatcher = TelegramIntegrationDispatcher(store=self.store, audit=self.audit, client_factory=self.clients.factory,
                                                        reader=self.reader, watch_hub=self.hub)
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)

    def run_(self, coro):
        return self.loop.run_until_complete(coro)

    def poll(self, *chats: tuple[int, int]) -> dict:
        return self.run_(self.dispatcher.dispatch_raw({
            "action": "watch_poll", "caller": caller(),
            "params": {"mode": "personal", "chats": [{"chat_id": c, "after": a} for c, a in chats]},
        }))

    def say(self, mid: int, chat: int = CHAT_A, sender: int = PERSON) -> None:
        self.backend.push("sess_owner", TgMessage(id=mid, chat_id=chat, date_iso="2026-12-19T10:01:00+00:00",
                                                  sender_id=sender, sender_name="Пётр", text=f"m{mid}"))

    def audit_rows(self) -> list[dict]:
        return [json.loads(line) for line in self.audit_path.read_text().splitlines()] if self.audit_path.exists() else []

    def test_one_connection_for_every_subscription_and_answers_by_events(self) -> None:
        first = self.poll((CHAT_A, 10), (CHAT_B, 0))
        self.assertTrue(first["ok"], first)
        self.assertEqual(self.backend.connects, 1)
        self.assertEqual(sorted(self.backend.requests), ["get_me", f"iter_messages:{CHAT_A}", f"iter_messages:{CHAT_B}"])

        # Ten minutes of polling every 30 s: answers come by events; Telegram is asked only to reconcile every 5 minutes.
        self.say(11); self.say(12); self.say(13, sender=OWNER)
        seen: list[tuple[int, bool]] = []
        for step in range(1, 21):
            self.clock.now += 30
            res = self.poll((CHAT_A, 10), (CHAT_B, 0))
            self.assertTrue(res["ok"], res)
            if step == 1:
                seen = [(m["id"], m["own"]) for m in res["result"]["chats"][0]["messages"]]
        self.assertEqual(seen, [(11, False), (12, False), (13, True)])
        self.assertEqual(self.backend.connects, 1, "one connection for the whole time")
        self.assertLessEqual(len(self.backend.requests), 1 + 2 * 3, self.backend.requests)

        # An ordinary tool call while subscriptions hold the connection uses the same connection.
        hist = self.run_(self.dispatcher.dispatch_raw({"action": "read_history", "caller": caller(),
                                                       "params": {"mode": "personal", "chat_id": CHAT_A}}))
        self.assertTrue(hist["ok"], hist)
        self.assertEqual(self.backend.connects, 1)

    def reactions(self, after: int = 10) -> list[tuple[int, str, str]]:
        return [(r["message_id"], r["by"], r["sign"]) for r in self.poll((CHAT_A, after))["result"]["chats"][0]["reactions"]]

    def test_a_reaction_of_the_other_side_comes_by_the_event_and_costs_no_request(self) -> None:
        self.assertEqual(self.reactions(), [])
        before = list(self.backend.requests)
        at = "2026-12-19T10:02:00+00:00"
        self.backend.react("sess_owner", CHAT_A, 10, [TgReaction(PERSON, "👍", at)])
        self.assertEqual(self.reactions(), [(10, "Пётр", "👍")], "named by the chat, the answer carries no message")
        self.backend.react("sess_owner", CHAT_A, 10, [TgReaction(PERSON, "🔥", at)])
        self.assertEqual(self.reactions(), [(10, "Пётр", "🔥")])
        self.backend.react("sess_owner", CHAT_A, 10, [])
        self.assertEqual(self.reactions(), [])
        self.assertEqual(self.backend.requests, before, "Telegram was not asked once")

    def test_own_reactions_and_those_on_other_peoples_messages_are_not_handed_over(self) -> None:
        self.poll((CHAT_A, 10))
        self.say(11)
        at = "2026-12-19T10:02:00+00:00"
        self.backend.react("sess_owner", CHAT_A, 10, [TgReaction(OWNER, "👍", at, own=True)])
        self.backend.react("sess_owner", CHAT_A, 11, [TgReaction(OTHER, "👍", at)])
        self.assertEqual(self.reactions(), [])

    def test_a_lost_reaction_event_is_found_by_the_usual_reconcile(self) -> None:
        self.poll((CHAT_A, 10))
        self.backend.react("sess_owner", CHAT_A, 10, [TgReaction(PERSON, "👍", "2026-12-19T10:02:00+00:00")], event=False)
        self.clock.now += 200
        self.assertEqual(self.reactions(), [])
        self.clock.now += 100
        self.assertEqual(self.reactions(), [(10, "Пётр", "👍")])
        self.assertEqual(self.backend.requests.count(f"iter_messages:{CHAT_A}"), 2)

    def test_a_reaction_under_a_message_sent_through_this_connection_is_found_in_half_a_minute(self) -> None:
        self.poll((CHAT_A, 10))
        # Telegram does not push back what this very connection has sent.
        self.backend.add_message(TgMessage(id=12, chat_id=CHAT_A, date_iso="2026-12-19T10:01:00+00:00", sender_id=OWNER, sender_name="Owner", text="q2"))
        self.backend.react("sess_owner", CHAT_A, 12, [TgReaction(PERSON, "👍", "2026-12-19T10:02:00+00:00")])
        self.clock.now += 10
        self.assertEqual(self.reactions(), [], "not more often than every half a minute")
        self.clock.now += 20
        self.assertEqual(self.reactions(), [(12, "Пётр", "👍")])
        for _ in range(8):
            self.clock.now += 30
            self.poll((CHAT_A, 10))
        self.assertEqual(self.backend.requests.count(f"iter_messages:{CHAT_A}"), 2, "read once for it, then as usual")

    @unittest.skipUnless(importlib.util.find_spec("telethon"), "telethon is not installed")
    def test_both_kinds_of_telegram_updates_name_who_reacted(self) -> None:
        from telethon import types as t
        from service.client_adapter import TelethonAdapter
        date = datetime(2026, 12, 19, 10, 2, tzinfo=timezone.utc)
        put = lambda: t.MessagePeerReaction(peer_id=t.PeerUser(PERSON), date=date, reaction=t.ReactionEmoji("👍"))
        marks = lambda named: t.MessageReactions(results=[t.ReactionCount(t.ReactionEmoji("👍"), 1)], recent_reactions=[put()] if named else None)
        edit = lambda reactions: t.UpdateEditMessage(t.Message(id=10, peer_id=t.PeerUser(PERSON), date=date, message="q", reactions=reactions), 1, 1)
        got, handlers = [], []
        adapter = object.__new__(TelethonAdapter)
        adapter._client = type("Client", (), {"add_event_handler": lambda _self, handler, _event: handlers.append(handler)})()
        adapter.on_reactions(lambda *a: got.append(a))
        for update in (t.UpdateMessageReactions(peer=t.PeerChannel(1234), msg_id=7, reactions=marks(True)), edit(marks(True)), edit(marks(False)), edit(None)):
            self.run_(handlers[0](update))
        who = [TgReaction(PERSON, "👍", date.isoformat())]
        self.assertEqual(got, [(-1000000001234, 7, ["👍"], who), (PERSON, 10, ["👍"], who), (PERSON, 10, [], [])], "counted without names — left as it was")

    def test_the_connection_is_given_back_when_nobody_polls(self) -> None:
        self.assertTrue(self.poll((CHAT_A, 0))["ok"])
        self.assertTrue(self.clients.is_connected("sess_owner"))
        self.clock.now += 601
        self.run_(self.hub.expire())
        self.assertFalse(self.clients.is_connected("sess_owner"))
        self.assertEqual(self.hub.status()["accounts"], 0)

    def test_flood_wait_is_waited_out_logged_once_and_never_repeated(self) -> None:
        self.assertTrue(self.poll((CHAT_A, 10))["ok"])
        before = len(self.backend.requests)
        self.clock.now += 300
        self.backend.flood_next = 120                        # the reconcile read gets FLOOD_WAIT 120 s
        res = self.poll((CHAT_A, 10))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["result"]["flood_wait_seconds"], 120)
        self.say(11)                                         # events still arrive: they cost no request
        for _ in range(3):                                   # 30 s polls inside the wait: nothing goes to Telegram
            self.clock.now += 30
            res = self.poll((CHAT_A, 10))
            self.assertTrue(res["ok"])
            self.assertIn("flood_wait_seconds", res["result"])
        self.assertEqual(len(self.backend.requests), before)
        self.assertEqual([m["id"] for m in res["result"]["chats"][0]["messages"]], [11])
        floods = [r for r in self.audit_rows() if r.get("outcome") == "flood_wait"]
        self.assertEqual(len(floods), 1)
        self.assertEqual(floods[0]["reason"], "120s")
        self.clock.now += 31                                 # 121 s after the wait began: one read, then quiet
        res = self.poll((CHAT_A, 10))
        self.assertNotIn("flood_wait_seconds", res["result"])
        self.assertEqual(len(self.backend.requests), before + 1)

    def test_flood_wait_on_connecting_blocks_reconnecting(self) -> None:
        self.backend.flood_next = 90                         # get_me right after connecting
        res = self.poll((CHAT_A, 10))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "flood_wait")
        self.assertEqual(res["error"]["retry_after"], 90)
        connects = self.backend.connects
        for _ in range(2):
            self.clock.now += 30
            self.assertEqual(self.poll((CHAT_A, 10))["error"]["code"], "flood_wait")
        self.assertEqual(self.backend.connects, connects, "no new connection while Telegram asked to wait")
        self.assertFalse(self.clients.is_connected("sess_owner"))
        self.clock.now += 31
        self.assertTrue(self.poll((CHAT_A, 10))["ok"])

    def test_only_chats_with_the_read_right(self) -> None:
        res = self.poll((CHAT_A, 10), (CLOSED, 0))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "chat_access_denied")
        self.assertEqual(self.backend.connects, 0, "a refusal opens no connection")

    # С29, 21.12: an answer reaches the plugin within seconds — a held watch_poll returns on the event.

    def held(self, wait: float, *chats: tuple[int, int]):
        return self.dispatcher.dispatch_raw({
            "action": "watch_poll", "caller": caller(),
            "params": {"mode": "personal", "wait_seconds": wait, "chats": [{"chat_id": c, "after": a} for c, a in chats]},
        })

    def test_a_held_poll_returns_as_soon_as_the_person_writes(self) -> None:
        self.assertTrue(self.poll((CHAT_A, 10), (CHAT_B, 0))["ok"])
        before = len(self.backend.requests)
        self.loop.call_later(0.2, self.say, 11)
        started = self.loop.time()
        res = self.run_(self.held(10, (CHAT_A, 10), (CHAT_B, 0)))
        took = self.loop.time() - started
        self.assertTrue(res["ok"], res)
        self.assertEqual([m["id"] for m in res["result"]["chats"][0]["messages"]], [11])
        self.assertLess(took, 2, "returned on the event, not after the whole wait")
        self.assertEqual(len(self.backend.requests), before, "the wait costs no request to Telegram")
        self.assertEqual(self.hub._waiters, [])

    def test_a_message_in_another_chat_does_not_end_the_wait_and_nothing_new_returns_empty(self) -> None:
        self.assertTrue(self.poll((CHAT_A, 10), (CHAT_B, 0))["ok"])
        self.loop.call_later(0.1, self.say, 30, CHAT_B)
        started = self.loop.time()
        res = self.run_(self.held(0.6, (CHAT_A, 10)))
        self.assertGreaterEqual(self.loop.time() - started, 0.55)
        self.assertEqual(res["result"]["chats"][0]["messages"], [])

    def test_something_already_new_answers_at_once_and_the_wait_is_bounded(self) -> None:
        self.assertTrue(self.poll((CHAT_A, 10))["ok"])
        self.say(11)
        started = self.loop.time()
        res = self.run_(self.held(10, (CHAT_A, 10)))
        self.assertLess(self.loop.time() - started, 0.5)
        self.assertEqual([m["id"] for m in res["result"]["chats"][0]["messages"]], [11])
        for bad in (11, -1, True, "5"):
            res = self.run_(self.held(bad, (CHAT_A, 10)))
            self.assertEqual(res["error"]["code"], "invalid_wait", bad)

    # С29, 21.12: the owner's own forum of topics (only he and bots) reads his personal Telegram like his private chat.
    def group_caller(self, chat: int, owner: bool = True) -> dict:
        return {**caller(), "chatKind": "group", "chatId": chat, "topicId": 7,
                "telegramUserId": OWNER if owner else PERSON, "isOwner": owner, "isAdmin": owner}

    def test_the_owners_own_forum_subscribes_and_reads_like_his_private_chat(self) -> None:
        OWN, SHARED, BOT = -1007001, -1007002, 30001
        self.backend.people[OWN] = [(OWNER, False), (BOT, True)]
        self.backend.people[SHARED] = [(OWNER, False), (BOT, True), (PERSON, False)]
        ask = lambda action, who, params: self.run_(self.dispatcher.dispatch_raw({"action": action, "caller": who, "params": params}))
        poll = {"mode": "personal", "chats": [{"chat_id": CHAT_A, "after": 0}]}

        own = ask("watch_poll", self.group_caller(OWN), poll)
        self.assertTrue(own["ok"], own)
        hist = ask("read_history", self.group_caller(OWN), {"mode": "personal", "chat_id": CHAT_A})
        self.assertTrue(hist["ok"], hist)
        self.assertEqual(self.backend.requests.count(f"chat_people:{OWN}"), 1, "checked once, then remembered")

        shared = ask("watch_poll", self.group_caller(SHARED), poll)
        self.assertEqual(shared["error"]["code"], "personal_dm_only", "a group with someone else stays a group")
        guest = ask("watch_poll", self.group_caller(OWN, owner=False), poll)
        self.assertFalse(guest["ok"])
        self.assertNotIn(f"chat_people:{OWN}", self.backend.requests[-1:], "a non-owner turn never asks")
        unknown = ask("read_history", self.group_caller(-1007003), {"mode": "personal", "chat_id": CHAT_A})
        self.assertEqual(unknown["error"]["code"], "personal_dm_only", "members not known — not promoted")
        self.assertTrue(any(r.get("action") == "owner_group" and r.get("chat_id") == OWN for r in self.audit_rows()))


class FloodGuardTests(unittest.TestCase):
    def test_guard_logs_each_wait_once_and_blocks_until_it_passes(self) -> None:
        clock, logged = Clock(), []
        guard = FloodGuard(clock=clock, on_wait=logged.append)
        guard.check()
        err = guard.hit(45)
        self.assertIsInstance(err, FloodWait)
        self.assertEqual(logged, [45])
        clock.now += 44
        with self.assertRaises(FloodWait) as ctx:
            guard.check()
        self.assertEqual(ctx.exception.seconds, 1)
        clock.now += 1
        guard.check()
        named = []
        g = FloodGuard(clock=clock, on_wait=lambda s, what=None: named.append((s, what)))
        g.hit(28, "GetUnreadMentionsRequest")
        self.assertEqual(named, [(28, "GetUnreadMentionsRequest")])
        # Telegram limited one kind of request: only it waits; the assistant's reads go on (stand of 19.12:
        # the hourly reactions pass blocked every read of the account for minutes).
        with self.assertRaises(FloodWait):
            g.check("GetUnreadMentionsRequest")
        g.check("GetHistoryRequest")
        self.assertEqual(g.remaining(), 28)
        self.assertEqual(g.remaining("GetHistoryRequest"), 0)

    @unittest.skipUnless(__import__("importlib").util.find_spec("telethon"), "telethon is not installed")
    def test_the_real_client_sends_nothing_while_waiting(self) -> None:
        from telethon import functions  # type: ignore[import-not-found]

        from service.client_adapter import TelethonAdapter

        from service import client_adapter

        self.addCleanup(client_adapter._ACCOUNTS.clear)
        adapter = TelethonAdapter(1, "0" * 32, "")
        self.assertEqual(adapter._client.flood_sleep_threshold, 0)
        adapter.flood_guard.hit(120)  # longer than a short wait: refused at once, nothing sent

        async def call() -> None:
            await adapter._client._call(None, functions.help.GetConfigRequest())

        with self.assertRaises(FloodWait):
            asyncio.new_event_loop().run_until_complete(call())

    @unittest.skipUnless(__import__("importlib").util.find_spec("telethon"), "telethon is not installed")
    def test_the_real_client_asks_for_a_chat_once_per_ttl(self) -> None:
        """Stand 19.12: every read cost get_entity + history; the chat is now asked of Telegram once per ENTITY_TTL."""
        from service import client_adapter

        adapter = client_adapter.TelethonAdapter(1, "0" * 32, "")
        asked: list[int] = []

        async def get_entity(chat_id: int) -> object:
            asked.append(chat_id)
            return object()

        async def no_messages(*_a: object, **_k: object):
            return
            yield

        adapter._client.get_entity = get_entity
        adapter._client.iter_messages = no_messages
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        for _ in range(3):
            loop.run_until_complete(adapter.iter_messages(CHAT_A, limit=5))
        self.assertEqual(asked, [CHAT_A])
        adapter._entities[CHAT_A] = (adapter._entities[CHAT_A][0] - client_adapter.ENTITY_TTL - 1, None)
        loop.run_until_complete(adapter.iter_messages(CHAT_A, limit=5))
        self.assertEqual(asked, [CHAT_A, CHAT_A])


if __name__ == "__main__":
    unittest.main()
