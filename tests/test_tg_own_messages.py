"""«My last message here» (С103): the account's own messages in a private chat and in a topic.

The other person wrote last, and the service said that the account had written nothing: the library takes `limit`
messages of everybody and only then drops the others'. The real Telethon client reads here; only the network under it
is replaced.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-account"))

from service import client_adapter  # noqa: E402
from service.client_adapter import TelethonAdapter, _Account  # noqa: E402

HAS_TELETHON = __import__("importlib").util.find_spec("telethon") is not None
ME, FRIEND, FORUM = 100, 200, 300
FORUM_CHAT = -1000000000000 - FORUM
NOON = dt.datetime(2026, 1, 15, 12, 0, tzinfo=dt.timezone.utc)


@unittest.skipUnless(HAS_TELETHON, "telethon is not installed")
class OwnMessagesTest(unittest.TestCase):
    def read(self, mine, total, chat=FRIEND, **params):
        """`total` messages a minute apart, the newest has the greatest id; `mine` — ids of the account's own."""
        from telethon import TelegramClient, functions, types
        from telethon.sessions import StringSession

        me = types.User(id=ME, is_self=True, access_hash=1, first_name="Me")
        friend = types.User(id=FRIEND, access_hash=1, first_name="Friend")
        forum = types.Channel(id=FORUM, title="Forum", photo=types.ChatPhotoEmpty(), date=NOON, access_hash=1, megagroup=True)
        peer = types.PeerUser(FRIEND) if chat == FRIEND else types.PeerChannel(FORUM)
        self.requests = []

        async def network(_self, _sender, request, ordered=False, flood_sleep_threshold=None):
            self.requests.append(type(request).__name__)
            if isinstance(request, functions.users.GetUsersRequest):
                return [me]
            ids = [i for i in range(total, 0, -1) if not request.offset_id or i < request.offset_id]
            found = [types.Message(id=i, peer_id=peer, from_id=types.PeerUser(ME if i in mine else FRIEND), out=i in mine,
                                   date=NOON - dt.timedelta(minutes=total - i), message=f"m{i}") for i in ids[:request.limit]]
            return types.messages.MessagesSlice(count=total, messages=found, topics=[], chats=[forum], users=[me, friend])

        async def scenario():
            a = TelethonAdapter.__new__(TelethonAdapter)
            a._account = _Account()
            a.flood_guard = a._account.guard
            a._entities = {chat: (time.monotonic(), friend if chat == FRIEND else forum)}
            a._client = TelegramClient(StringSession(), 1, "x")
            with patch.object(TelegramClient, "_call", network):
                return await a.iter_messages(chat, from_me=True, **params)

        found = asyncio.run(scenario())
        return [m.id for m in found], found.complete

    def test_the_last_own_message_is_found_behind_the_other_persons(self) -> None:
        self.assertEqual(self.read({7}, 10, limit=1), ([7], True))
        self.assertEqual(self.read({10}, 10, limit=1), ([10], True))

    def test_the_limit_counts_own_messages_and_a_page_without_them_does_not_end_the_search(self) -> None:
        self.assertEqual(self.read({3, 5, 150, 290}, 300, limit=3), ([290, 150, 5], True))

    def test_nothing_of_ones_own_in_the_whole_chat_or_since_a_time_is_a_sure_answer(self) -> None:
        self.assertEqual(self.read(set(), 30, limit=1), ([], True))
        since = (NOON - dt.timedelta(minutes=60)).isoformat()
        self.assertEqual(self.read({5}, 300, limit=1, since_iso=since), ([], True))
        self.assertEqual(self.read({250}, 300, limit=1, since_iso=since), ([250], True))

    def test_a_look_through_cut_short_is_not_called_complete(self) -> None:
        with patch.object(client_adapter, "OWN_LOOK_THROUGH", 200):
            self.assertEqual(self.read({5}, 300, limit=1), ([], False))
            self.assertEqual(self.read({250, 5}, 300, limit=2), ([250], False))

    def test_a_topic_is_looked_through_too(self) -> None:
        self.assertEqual(self.read({7}, 10, chat=FORUM_CHAT, topic_id=4, limit=1), ([7], True))
        self.assertIn("GetRepliesRequest", self.requests)

    def test_a_whole_group_is_still_filtered_by_telegram(self) -> None:
        self.read({7}, 10, chat=FORUM_CHAT, limit=1)
        self.assertIn("SearchRequest", self.requests)


if __name__ == "__main__":
    unittest.main()
