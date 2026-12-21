"""Telegram's own servers fail for a while (night of 20→21.12: RPC_CALL_FAIL on the dialog list, Telethon gave up after
five tries): the caller hears telegram_unavailable and tries later, not an internal error of the service."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "telegram-account"))

from service.audit import AuditLogger  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.unix_server import TelegramIntegrationDispatcher, telegram_unavailable  # noqa: E402

HAS_TELETHON = __import__("importlib").util.find_spec("telethon") is not None
CALLER = {"chatKind": "owner", "telegramUserId": 900001, "isOwner": True, "isAdmin": True, "hasBotAccess": True}


class TelegramUnavailableTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        generate_key_file(base / "k")
        self.audit = base / "audit.jsonl"
        self.dispatcher = TelegramIntegrationDispatcher(store=EncryptedConnectionStore(base / "s", base / "k"),
                                                        audit=AuditLogger(self.audit), client_factory=lambda s: None)

    def answer(self, exc: BaseException) -> dict:
        async def handler(_caller, _params):
            raise exc
        self.dispatcher.register("probe", handler)
        return asyncio.new_event_loop().run_until_complete(
            self.dispatcher.dispatch_raw({"action": "probe", "caller": CALLER, "params": {}}))

    def test_telethon_giving_up_after_its_retries(self) -> None:
        res = self.answer(ValueError("Request was unsuccessful 5 time(s)"))
        self.assertEqual(res["error"]["code"], "telegram_unavailable")
        self.assertIn('"outcome": "telegram_unavailable"', self.audit.read_text().replace('":"', '": "'))

    @unittest.skipUnless(HAS_TELETHON, "telethon is not installed")
    def test_a_telegram_server_error_even_wrapped(self) -> None:
        from telethon import errors

        self.assertEqual(self.answer(errors.RpcCallFailError(request=None))["error"]["code"], "telegram_unavailable")
        try:
            try:
                raise errors.RpcCallFailError(request=None)
            except errors.RpcCallFailError as inner:
                raise RuntimeError("wrapped") from inner
        except RuntimeError as outer:
            self.assertTrue(telegram_unavailable(outer))

    def test_other_errors_stay_internal(self) -> None:
        self.assertEqual(self.answer(ValueError("bad id"))["error"]["code"], "internal_error")
        self.assertEqual(self.answer(KeyError("x"))["error"]["code"], "internal_error")


if __name__ == "__main__":
    unittest.main()
