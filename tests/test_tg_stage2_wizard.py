"""Stage 2 tests: HTTPS setup wizard, 15-min one-time link directly to QR+2FA (no 6-digit code), me.id match, and existing-connection permission editing."""
from __future__ import annotations

import asyncio
import base64
import http.client
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "telegram-account"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_tg_client import FakeTelegramBackend  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import TgDialog, TgUser  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord, ServiceError, TrustedCaller  # noqa: E402
from service.unix_server import TelegramIntegrationDispatcher  # noqa: E402
from service.wizard import LINK_TTL_SECONDS, WizardHttpServer, WizardManager, render_qr_data_url  # noqa: E402


def make_caller(uid: int, *, is_admin: bool = False, chat_kind: str = "person") -> TrustedCaller:
    return TrustedCaller(
        thread_id=f"thr_{uid}",
        root_thread_id=f"thr_{uid}",
        chat_kind=chat_kind,
        chat_id=uid,
        topic_id=0,
        telegram_user_id=uid,
        is_owner=is_admin,
        is_admin=is_admin,
        has_bot_access=True,
    )


def http_req(port: int, method: str, path: str, body: dict | None = None, cookie: str | None = None) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers: dict[str, str] = {}
        raw = b""
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=raw if body is not None else None, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


class Stage2WizardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.key_path = self.base / "telegram.key"
        generate_key_file(self.key_path)
        self.store = EncryptedConnectionStore(self.base / "state", self.key_path)
        self.audit = AuditLogger(self.base / "audit.jsonl")
        self.backend = FakeTelegramBackend()
        self.now = [1_700_000_000.0]

    def _make_wizard(self) -> WizardManager:
        return WizardManager(
            store=self.store,
            audit=self.audit,
            client_factory=self.backend.factory,
            public_origin="https://setup.example.test",
            clock=lambda: self.now[0],
        )

    def test_qr_renderer_reports_missing_library_instead_of_drawing_placeholder(self) -> None:
        with patch.dict(sys.modules, {"qrcode": None}):
            with self.assertRaises(ServiceError) as raised:
                render_qr_data_url("tg://login?token=fixture")
        self.assertEqual(raised.exception.code, "qr_renderer_unavailable")

    def test_qr_svg_contains_a_matrix_that_changes_with_the_input(self) -> None:
        images = [render_qr_data_url(f"tg://login?token=fixture-{n}") for n in (1, 2)]
        self.assertNotEqual(*images)
        for image in images:
            prefix, payload = image.split(",", 1)
            self.assertEqual(prefix, "data:image/svg+xml;base64")
            svg = base64.b64decode(payload)
            self.assertNotIn(b"tg://", svg)
            matrix = ElementTree.fromstring(svg).find("{http://www.w3.org/2000/svg}path")
            self.assertIsNotNone(matrix)
            self.assertGreater(len(matrix.attrib["d"]), 1000)

    def test_full_direct_qr_2fa_flow_over_http_and_no_secret_leak(self) -> None:
        DEMO_USER = 10001
        DEMO_2FA = "SuperSecretDemo2FA!"
        DEMO_SESSION = "fake_session_after_2fa_10001"
        self.backend.dialogs[DEMO_USER] = [
            TgDialog(id=-100101, title="Project Alpha", chat_type="supergroup"),
            TgDialog(id=-100102, title="Secret Notes", chat_type="group"),
        ]
        self.backend.qr_outcome = {
            "require_2fa": True,
            "user": TgUser(id=DEMO_USER, first_name="VictorDemo"),
            "password": DEMO_2FA,
            "session_string": DEMO_SESSION,
            "qr_url": "tg://login?token=demo-qr-secret-payload",
        }
        wizard = self._make_wizard()
        dispatcher = TelegramIntegrationDispatcher(
            store=self.store,
            audit=self.audit,
            client_factory=self.backend.factory,
            wizard=wizard,
        )

        async def scenario() -> None:
            http_srv = WizardHttpServer(wizard)
            port = await http_srv.start()
            try:
                # 1. Start connect via dispatcher -> 15-min one-time link with #token
                res = await dispatcher.dispatch_raw({
                    "action": "start_connect",
                    "caller": {
                        "threadId": "thr_10001", "rootThreadId": "thr_10001",
                        "chatKind": "person", "chatId": DEMO_USER, "topicId": 0,
                        "telegramUserId": DEMO_USER, "isOwner": False, "isAdmin": False, "hasBotAccess": True,
                    },
                    "params": {"mode": "personal"},
                })
                self.assertTrue(res["ok"])
                url = res["result"]["url"]
                self.assertTrue(url.startswith("https://setup.example.test/connect#"))
                self.assertEqual(res["result"]["expires_in_seconds"], LINK_TTL_SECONDS)
                token = url.split("#", 1)[1]

                # 2. Preview GET /connect does NOT consume link and does NOT expose QR
                status, hdrs, html = await asyncio.to_thread(http_req, port, "GET", "/connect")
                self.assertEqual(status, 200)
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                self.assertNotIn(b"demo-qr-secret-payload", html)

                # 3. POST /api/start directly consumes one-time link, sets HttpOnly cookie, returns QR (no 6-digit code)
                status, hdrs, raw_ok = await asyncio.to_thread(http_req, port, "POST", "/api/start", {"token": token})
                self.assertEqual(status, 200)
                cookie_hdr = hdrs.get("set-cookie", "")
                self.assertIn("HttpOnly", cookie_hdr)
                self.assertIn("Secure", cookie_hdr)
                self.assertIn("SameSite=Strict", cookie_hdr)
                sid_cookie = cookie_hdr.split(";", 1)[0]
                body_ok = json.loads(raw_ok)
                self.assertEqual(body_ok["result"]["phase"], "qr")
                self.assertTrue(body_ok["result"]["qr_data_url"].startswith("data:image/svg+xml;base64,"))

                # 4. Reusing the same link is rejected (link already consumed)
                status, _, raw_reuse = await asyncio.to_thread(http_req, port, "POST", "/api/start", {"token": token})
                self.assertEqual(status, 410)
                self.assertEqual(json.loads(raw_reuse)["error"]["code"], "link_used")

                # 5. Poll state -> transitions to 2fa
                await asyncio.sleep(0.05)
                status, _, raw_state = await asyncio.to_thread(http_req, port, "GET", "/api/state", None, sid_cookie)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw_state)["result"]["phase"], "2fa")

                # 6. Wrong 2FA password rejected
                status, _, raw_bad2fa = await asyncio.to_thread(http_req, port, "POST", "/api/2fa", {"password": "wrong"}, sid_cookie)
                self.assertEqual(status, 401)
                self.assertEqual(json.loads(raw_bad2fa)["error"]["code"], "invalid_password")

                # 7. Correct 2FA password loads dialogs for selection
                status, _, raw_chats = await asyncio.to_thread(http_req, port, "POST", "/api/2fa", {"password": DEMO_2FA}, sid_cookie)
                self.assertEqual(status, 200)
                chats_body = json.loads(raw_chats)
                self.assertEqual(chats_body["result"]["phase"], "chats")
                self.assertEqual(len(chats_body["result"]["dialogs"]), 2)

                # 8. Save permissions: enable ONLY read on -100101; -100102 stays default-deny
                status, _, raw_save = await asyncio.to_thread(
                    http_req, port, "POST", "/api/save-permissions",
                    {"permissions": [{"chat_id": -100101, "read": True, "write": False, "download": False}]},
                    sid_cookie,
                )
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(raw_save)["result"]["saved"])
            finally:
                await http_srv.stop()

        asyncio.run(scenario())

        rec = self.store.load("personal", DEMO_USER)
        self.assertIsNotNone(rec)
        self.assertEqual(rec.session_string, DEMO_SESSION)
        self.assertTrue(rec.get_chat_permissions(-100101).read)
        self.assertFalse(rec.get_chat_permissions(-100101).write)
        self.assertFalse(rec.get_chat_permissions(-100102).read)

        audit_text = self.audit.log_path.read_text(encoding="utf-8")
        for secret in (DEMO_2FA, DEMO_SESSION, "demo-qr-secret-payload"):
            self.assertNotIn(secret, audit_text)

    def test_expired_link_wrong_account_and_already_connected_permissions_shortcut(self) -> None:
        DEMO_USER = 10001
        OTHER_ACCOUNT = 20099
        self.backend.qr_outcome = {
            "require_2fa": False,
            "user": TgUser(id=OTHER_ACCOUNT, first_name="WrongPerson"),
            "session_string": "wrong_person_session",
        }
        wizard = self._make_wizard()

        async def scenario() -> None:
            # Expired link (> 15 min) rejected
            start1 = await wizard.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok1 = start1["url"].split("#", 1)[1]
            self.now[0] += LINK_TTL_SECONDS + 1
            with self.assertRaises(Exception) as ctx_exp:
                await wizard.start_session(tok1)
            self.assertEqual(ctx_exp.exception.code, "link_expired")

            # Wrong Telegram account scanning QR in personal mode is logged out and rejected
            start2 = await wizard.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok2 = start2["url"].split("#", 1)[1]
            sid, _ = await wizard.start_session(tok2)
            await asyncio.sleep(0.05)
            state = await wizard.get_state(sid)
            self.assertEqual(state["phase"], "error")
            self.assertEqual(state["error_code"], "account_mismatch")

            # Non-admin cannot connect shared company account
            with self.assertRaises(Exception) as ctx_adm:
                await wizard.start_connect(make_caller(DEMO_USER, is_admin=False), {"mode": "shared"})
            self.assertEqual(ctx_adm.exception.code, "admin_required")

            # Already-connected user opening setup link (e.g. from needs_setup) goes straight to chat permissions!
            self.backend.add_account(
                "live_sess_10001",
                TgUser(id=DEMO_USER, first_name="VictorDemo"),
                dialogs=[TgDialog(id=-100501, title="Work Chat", chat_type="group")],
            )
            self.store.save(ConnectionRecord(
                connection_id=f"personal-{DEMO_USER}",
                mode="personal",
                owner_user_id=DEMO_USER,
                telegram_user_id=DEMO_USER,
                session_string="live_sess_10001",
                permissions={"-100501": ChatPermissions(read=True, write=False, title="Work Chat")},
            ))
            start3 = await wizard.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok3 = start3["url"].split("#", 1)[1]
            sid3, st3 = await wizard.start_session(tok3)
            self.assertEqual(st3["phase"], "chats")
            self.assertTrue(st3["existing_permissions"]["-100501"]["read"])
            saved = await wizard.save_permissions(sid3, [{"chat_id": -100501, "read": True, "write": True, "download": False}])
            self.assertTrue(saved["saved"])

        asyncio.run(scenario())

        self.assertIn("wrong_person_session", self.backend.logged_out_sessions)
        updated = self.store.load("personal", DEMO_USER)
        self.assertIsNotNone(updated)
        self.assertTrue(updated.get_chat_permissions(-100501).write)


if __name__ == "__main__":
    unittest.main()
