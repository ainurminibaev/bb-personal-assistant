"""An account with many chats under Telegram's limits: the case that rolled the owner's installation back on 19.12.

The hourly reactions pass and chat search loaded the whole dialog list (GetDialogs) again and again; Telegram
answered with FLOOD_WAITs, and the service then refused every request of the account for minutes. Now:
only the limited kind of request waits, a short wait is waited out once, and one dialog list per account is
shared, with the previous one returned while Telegram asks to wait.
"""
from __future__ import annotations

import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-account"))

from service import client_adapter  # noqa: E402
from service.client_adapter import FloodGuard, FloodWait, TelethonAdapter, _Account  # noqa: E402

HAS_TELETHON = __import__("importlib").util.find_spec("telethon") is not None
CHATS = 500


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def many_dialogs(n: int = CHATS):
    for i in range(1, n + 1):
        yield type("Dialog", (), {"id": -1000000000 - i, "entity": f"entity:{i}", "name": f"Chat {i}",
                                  "is_group": False, "date": None, "message": None})()


class DialogClient:
    """iter_dialogs over 500 chats; raises a FLOOD_WAIT when told to."""

    def __init__(self) -> None:
        self.loads = 0
        self.flood: int | None = None

    async def iter_dialogs(self, limit=None):
        self.loads += 1
        if self.flood is not None:
            raise FloodWait(self.flood)
        for d in many_dialogs():
            yield d

    async def get_entity(self, chat_id):
        raise ValueError("Could not find the input entity")


def adapter_over(client) -> TelethonAdapter:
    a = TelethonAdapter.__new__(TelethonAdapter)
    a._entities = {}
    a._account = _Account()
    a.flood_guard = a._account.guard
    a._client = client
    return a


class SharedDialogListTest(unittest.TestCase):
    def test_five_hundred_chats_are_loaded_once_for_search_and_unknown_chats(self) -> None:
        client = DialogClient()
        a = adapter_over(client)

        async def scenario():
            self.assertEqual(len(await a.list_dialogs(limit=200)), 200)
            self.assertEqual(len(await a.list_dialogs(limit=None)), CHATS)
            for i in (1, 250, 500):  # chats known only by id after a restart
                self.assertEqual(await a._entity(-1000000000 - i), f"entity:{i}")
        asyncio.run(scenario())
        self.assertEqual(client.loads, 1)

    def test_while_telegram_asks_to_wait_the_previous_list_is_given_without_waiting(self) -> None:
        client = DialogClient()
        a = adapter_over(client)
        asyncio.run(a.list_dialogs(limit=None))
        a._account.dialogs.at -= client_adapter.DIALOGS_FRESH + 1  # the list is old now
        client.flood = 27
        started = time.monotonic()
        stale = asyncio.run(a.list_dialogs(limit=None))
        self.assertEqual(len(stale), CHATS)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(client.loads, 2)

    def test_without_any_list_a_flood_wait_is_said_as_it_is(self) -> None:
        client = DialogClient()
        client.flood = 27
        with self.assertRaises(FloodWait):
            asyncio.run(adapter_over(client).list_dialogs(limit=None))

    def test_the_list_and_the_waits_outlive_a_reconnection(self) -> None:
        self.addCleanup(client_adapter._ACCOUNTS.clear)
        first, second = client_adapter._account("session-a"), client_adapter._account("session-a")
        self.assertIs(first, second)
        self.assertIsNot(first, client_adapter._account("session-b"))


@unittest.skipUnless(HAS_TELETHON, "telethon is not installed")
class ShortWaitTest(unittest.TestCase):
    """The real Telethon client class; only the network call underneath is replaced."""

    def setUp(self) -> None:
        from telethon import TelegramClient, errors, functions
        from telethon.sessions import StringSession

        self.errors, self.functions = errors, functions
        self.clock, self.sleeps, self.logged, self.sent = Clock(), [], [], []
        self.answers: list = []

        async def network(_self, sender, request, ordered=False, flood_sleep_threshold=None):
            self.sent.append(type(request).__name__)
            answer = self.answers.pop(0) if self.answers else "ok"
            if isinstance(answer, Exception):
                raise answer
            return answer

        async def sleep(seconds):
            self.sleeps.append(seconds)
            self.clock.now += seconds

        for p in (patch.object(TelegramClient, "_call", network), patch("asyncio.sleep", sleep)):
            p.start()
            self.addCleanup(p.stop)
        self.client = client_adapter._guarded_client_class()(StringSession(), 1, "0" * 32, flood_sleep_threshold=0)
        self.client.flood_guard = FloodGuard(clock=self.clock, on_wait=lambda s, what=None: self.logged.append((s, what)))

    def call(self, request):
        return asyncio.new_event_loop().run_until_complete(self.client._call(None, request))

    def flood(self, seconds):
        return self.errors.FloodWaitError(request=None, capture=seconds)

    def test_a_short_wait_is_waited_out_once_and_the_request_goes_again(self) -> None:
        self.answers = [self.flood(27)]
        self.assertEqual(self.call(self.functions.messages.GetDialogsRequest(None, 0, None, 100, 0)), "ok")
        self.assertEqual(self.sleeps, [27])
        self.assertEqual(self.sent, ["GetDialogsRequest", "GetDialogsRequest"])
        self.assertEqual(self.logged, [(27, "GetDialogsRequest")])

    def test_a_second_wait_or_a_long_one_is_refused_without_more_requests(self) -> None:
        self.answers = [self.flood(20), self.flood(20)]
        with self.assertRaises(FloodWait):
            self.call(self.functions.help.GetConfigRequest())
        self.assertEqual(len(self.sent), 2)
        self.sent.clear()
        self.sleeps.clear()
        self.answers = [self.flood(300)]
        with self.assertRaises(FloodWait):
            self.call(self.functions.help.GetNearestDcRequest())
        self.assertEqual((self.sent, self.sleeps), (["GetNearestDcRequest"], []))

    def test_other_requests_go_on_while_one_kind_waits(self) -> None:
        self.client.flood_guard.hit(300, "GetDialogsRequest")
        self.assertEqual(self.call(self.functions.help.GetConfigRequest()), "ok")
        with self.assertRaises(FloodWait):
            self.call(self.functions.messages.GetDialogsRequest(None, 0, None, 100, 0))
        self.assertEqual(self.sent, ["GetConfigRequest"])


if __name__ == "__main__":
    unittest.main()
