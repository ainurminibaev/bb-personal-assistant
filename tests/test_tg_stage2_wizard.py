"""Stage 2 tests: HTTPS setup wizard, 15-min one-time link directly to QR+2FA (no 6-digit code), me.id match, and existing-connection permission editing."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import http.client
import json
import sys
import tempfile
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "telegram-account"))
sys.path.insert(0, str(ROOT / "tests"))

from fake_tg_client import FakeTelegramBackend  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import TelethonAdapter, TgDialog, TgQrLoginHandle, TgUser  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord, ServiceError, TrustedCaller  # noqa: E402
from service.unix_server import TelegramIntegrationDispatcher  # noqa: E402
from service.wizard import (  # noqa: E402
    LINK_TTL_SECONDS, PAGE_IDLE_TTL_SECONDS, PAGE_MAX_TTL_SECONDS, QR_REFRESH_LEAD_SECONDS,
    WizardHttpServer, WizardManager, render_qr_data_url,
)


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
        entries = self._audit_entries()
        self.assertEqual([e["action"] for e in entries], [
            "start_connect", "wizard_link_opened", "wizard_qr_shown", "wizard_qr_scan_accepted",
            "wizard_2fa_requested", "wizard_2fa", "wizard_signin", "wizard_save_permissions",
        ])
        self.assertEqual(entries[5]["reason"], "invalid_password")
        self.assertEqual(len({e["attempt_id"] for e in entries}), 1)

    def _audit_entries(self) -> list[dict]:
        return [json.loads(line) for line in self.audit.log_path.read_text(encoding="utf-8").splitlines()]

    def test_qr_refresh_under_same_cookie_then_sign_in(self) -> None:
        for returns_same_token in (False, True):
            with self.subTest(returns_same_token=returns_same_token):
                asyncio.run(self._qr_refresh_under_same_cookie(returns_same_token))

    async def _qr_refresh_under_same_cookie(self, returns_same_token: bool) -> None:
        uid = 71230 + returns_same_token
        wizard = self._make_wizard()
        client = self.backend.factory("")
        wizard.client_factory = lambda _: client
        window_open = asyncio.Event()
        allow_refresh = asyncio.Event()
        allow_scan = asyncio.Event()
        start = self.now[0]
        exported_at = []
        waited_for = []

        async def first_wait(timeout):
            waited_for.append(timeout)
            window_open.set()
            await allow_refresh.wait()
            self.now[0] += timeout
            raise TimeoutError

        async def refreshed_wait(timeout):
            await allow_scan.wait()
            user = TgUser(id=uid, first_name="Not in audit")
            self.backend.add_account("demo-auth-session", user)
            client.session_string = "demo-auth-session"
            return user

        first = TgQrLoginHandle("tg://login?token=demo-old-qr", start + 30, first_wait)

        async def qr_login():
            exported_at.append(self.now[0])
            if len(exported_at) == 1 or (returns_same_token and len(exported_at) == 2):
                return first
            return TgQrLoginHandle("tg://login?token=demo-new-qr", self.now[0] + 30, refreshed_wait)

        client.qr_login = qr_login
        http = WizardHttpServer(wizard)
        port = await http.start()
        try:
            link = await wizard.start_connect(make_caller(uid), {"mode": "personal"})
            token = link["url"].split("#", 1)[1]
            status, headers, raw = await asyncio.to_thread(http_req, port, "POST", "/api/start", {"token": token})
            self.assertEqual(status, 200)
            cookie = headers["set-cookie"].split(";", 1)[0]
            first_image = json.loads(raw)["result"]["qr_data_url"]
            await asyncio.wait_for(window_open.wait(), 1)
            allow_refresh.set()
            status, _, raw = await asyncio.to_thread(http_req, port, "GET", "/api/state", None, cookie)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["result"]["phase"], "qr")
            self.assertNotEqual(json.loads(raw)["result"]["qr_data_url"], first_image)
            self.assertEqual(exported_at[1], start + 30 - QR_REFRESH_LEAD_SECONDS)
            self.assertEqual(exported_at[-1], start + (30 if returns_same_token else 30 - QR_REFRESH_LEAD_SECONDS))
            self.assertEqual(waited_for, [30 - QR_REFRESH_LEAD_SECONDS, QR_REFRESH_LEAD_SECONDS] if returns_same_token else [30 - QR_REFRESH_LEAD_SECONDS])
            sess = next(iter(wizard._by_sid.values()))
            allow_scan.set()
            await asyncio.wait_for(sess.wait_task, 1)
            status, _, raw = await asyncio.to_thread(http_req, port, "GET", "/api/state", None, cookie)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["result"]["phase"], "chats")
            self.assertNotIn("qr_data_url", json.loads(raw)["result"])
            await wizard.cancel_for_owner(uid, "personal")
            self.assertFalse(client.connected)
        finally:
            await http.stop()

        actions = [e["action"] for e in self._audit_entries() if e.get("attempt_id") == sess.attempt_id]
        self.assertEqual(actions, ["start_connect", "wizard_link_opened", "wizard_qr_shown"] +
            (["wizard_qr_expired"] if returns_same_token else []) +
            ["wizard_qr_refreshed", "wizard_qr_scan_accepted", "wizard_signin"])
        audit_text = self.audit.log_path.read_text(encoding="utf-8")
        for secret in (token, cookie, "demo-auth-session", "demo-old-qr", "demo-new-qr", "Not in audit"):
            self.assertNotIn(secret, audit_text)
        for entry in self._audit_entries():
            self.assertLessEqual(entry.keys(), {"ts", "attempt_id", "mode", "action", "outcome", "reason"})

    def test_link_expiry_stops_qr_wait_and_requests_new_link(self) -> None:
        async def scenario() -> None:
            uid = 71239
            wizard = self._make_wizard()
            client = self.backend.factory("")
            wizard.client_factory = lambda _: client
            start = await wizard.start_connect(make_caller(uid), {"mode": "personal"})
            token = start["url"].split("#", 1)[1]
            self.now[0] += LINK_TTL_SECONDS - 2
            issued = self.now[0]

            async def no_scan(timeout):
                self.assertEqual(timeout, 2)
                self.now[0] += timeout
                raise TimeoutError

            async def qr_login():
                self.assertEqual(self.now[0], issued)  # no new export after link expiry
                return TgQrLoginHandle("tg://login?token=demo-expiry", issued + 30, no_scan)

            client.qr_login = qr_login
            sid, _ = await wizard.start_session(token)
            await wizard._by_sid[sid].wait_task
            self.assertFalse(client.connected)
            with self.assertRaises(ServiceError) as err:
                await wizard.get_state(sid)
            self.assertEqual(err.exception.code, "session_expired")
            self.assertIn("Запросите новую ссылку", err.exception.message)
            self.assertEqual([e["action"] for e in self._audit_entries()], [
                "start_connect", "wizard_link_opened", "wizard_qr_shown", "wizard_link_expired",
            ])
        asyncio.run(scenario())

    def test_upstream_error_uses_static_reason_without_leaking_details(self) -> None:
        async def scenario() -> None:
            wizard = self._make_wizard()
            client = self.backend.factory("")
            wizard.client_factory = lambda _: client

            async def wait(_timeout):
                raise RuntimeError("Private upstream details: auth key and phone")

            async def qr_login():
                return TgQrLoginHandle("tg://login?token=demo-error", self.now[0] + 30, wait)

            client.qr_login = qr_login
            start = await wizard.start_connect(make_caller(71240), {"mode": "personal"})
            sid, _ = await wizard.start_session(start["url"].split("#", 1)[1])
            await wizard._by_sid[sid].wait_task
            state = await wizard.get_state(sid)
            self.assertEqual(state["error_code"], "qr_failed")
            self.assertNotIn("Private upstream details", state["error"])
            self.assertNotIn("qr_data_url", state)
            self.assertFalse(client.connected)
            event = self._audit_entries()[-1]
            self.assertEqual((event["action"], event["reason"]), ("wizard_error", "qr_failed"))
            self.assertNotIn("Private upstream details", self.audit.log_path.read_text(encoding="utf-8"))
        asyncio.run(scenario())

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

    def test_dialogs_include_last_message_at_sorted_newest_first_and_truncation(self) -> None:
        DEMO_USER = 10002
        dialogs = [
            TgDialog(id=-100201, title="Old Group", chat_type="group", last_message_at="2026-01-10T08:00:00+00:00"),
            TgDialog(id=100202, title="No Date Bot", chat_type="bot", last_message_at=""),
            TgDialog(id=-100203, title="Newest Channel", chat_type="channel", last_message_at="2026-12-08T09:30:00+00:00"),
            TgDialog(id=100204, title="Mid Private", chat_type="private", last_message_at="2026-12-07T15:00:00Z"),
        ]
        self.backend.add_account("sess_10002", TgUser(id=DEMO_USER, first_name="AlexDemo"), dialogs=dialogs)
        self.store.save(ConnectionRecord(
            connection_id=f"personal-{DEMO_USER}",
            mode="personal",
            owner_user_id=DEMO_USER,
            telegram_user_id=DEMO_USER,
            session_string="sess_10002",
            permissions={},
        ))

        async def scenario() -> None:
            wizard = self._make_wizard()
            start = await wizard.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok = start["url"].split("#", 1)[1]
            _, state = await wizard.start_session(tok)
            self.assertEqual(state["phase"], "chats")
            self.assertFalse(state["dialogs_truncated"])
            self.assertEqual([d["id"] for d in state["dialogs"]], [-100203, 100204, -100201, 100202])
            self.assertEqual(state["dialogs"][0]["last_message_at"], "2026-12-08T09:30:00+00:00")
            self.assertEqual(state["dialogs"][3]["chat_type"], "bot")

            # Truncation detection when account has more dialogs than dialog_limit
            limited_wizard = WizardManager(
                store=self.store,
                audit=self.audit,
                client_factory=self.backend.factory,
                public_origin="https://setup.example.test",
                clock=lambda: self.now[0],
                dialog_limit=3,
            )
            start2 = await limited_wizard.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok2 = start2["url"].split("#", 1)[1]
            _, state2 = await limited_wizard.start_session(tok2)
            self.assertTrue(state2["dialogs_truncated"])
            self.assertEqual(state2["dialogs_limit"], 3)
            self.assertEqual(len(state2["dialogs"]), 3)

        asyncio.run(scenario())

    def test_mass_save_over_200_dialogs_over_http_and_rejects_unknown_ids(self) -> None:
        DEMO_USER = 10003
        total = 550
        dialogs = [
            TgDialog(
                id=-100000 - i if i % 2 == 0 else 20000 + i,
                title=f"Demo Chat {i}",
                chat_type=["private", "group", "channel", "bot", "forum"][i % 5],
                last_message_at=f"2026-12-08T{i % 24:02d}:{i % 60:02d}:00+00:00",
            )
            for i in range(1, total + 1)
        ]
        self.backend.add_account("sess_10003", TgUser(id=DEMO_USER, first_name="MassDemo"), dialogs=dialogs)
        self.store.save(ConnectionRecord(
            connection_id=f"personal-{DEMO_USER}",
            mode="personal",
            owner_user_id=DEMO_USER,
            telegram_user_id=DEMO_USER,
            session_string="sess_10003",
            permissions={},
        ))
        wizard = self._make_wizard()

        async def scenario() -> None:
            http_srv = WizardHttpServer(wizard)
            port = await http_srv.start()
            try:
                start = await wizard.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
                tok = start["url"].split("#", 1)[1]
                status, hdrs, raw = await asyncio.to_thread(http_req, port, "POST", "/api/start", {"token": tok})
                self.assertEqual(status, 200)
                sid_cookie = hdrs["set-cookie"].split(";", 1)[0]
                body = json.loads(raw)["result"]
                self.assertEqual(len(body["dialogs"]), total)
                self.assertFalse(body["dialogs_truncated"])

                payload = [
                    {"chat_id": d["id"], "read": True, "write": True, "download": True}
                    for d in body["dialogs"]
                ]
                # Inject an unknown chat ID (must be ignored by server)
                payload.append({"chat_id": -100999, "read": True, "write": True, "download": True})
                status, _, raw_save = await asyncio.to_thread(
                    http_req, port, "POST", "/api/save-permissions", {"permissions": payload}, sid_cookie
                )
                self.assertEqual(status, 200)
                saved = json.loads(raw_save)["result"]
                self.assertTrue(saved["saved"])
                self.assertEqual(saved["permitted_chats"], total)
            finally:
                await http_srv.stop()

        asyncio.run(scenario())

        rec = self.store.load("personal", DEMO_USER)
        self.assertIsNotNone(rec)
        self.assertEqual(len(rec.permissions), total)
        self.assertFalse(rec.get_chat_permissions(-100999).read)

    def _connected_for_page_lifetime(self) -> tuple[int, WizardManager]:
        uid = 10876
        dialogs = [TgDialog(id=20000 + i, title=f"Demo {i}", chat_type="private") for i in range(550)]
        self.backend.add_account("page-life-demo-session", TgUser(id=uid, first_name="Demo"), dialogs=dialogs)
        self.store.save(ConnectionRecord(
            connection_id=f"personal-{uid}", mode="personal", owner_user_id=uid, telegram_user_id=uid,
            session_string="page-life-demo-session",
            permissions={"99999": ChatPermissions(read=True, title="Outside listed dialogs")},
        ))
        return uid, self._make_wizard()

    def test_active_permissions_page_outlives_link_but_not_absolute_cap(self) -> None:
        uid, wizard = self._connected_for_page_lifetime()

        async def scenario() -> None:
            server = WizardHttpServer(wizard)
            port = await server.start()
            async def req(path, payload=None, cookie=None):
                http, headers, raw = await asyncio.to_thread(
                    http_req, port, "GET" if payload is None else "POST", path, payload, cookie,
                )
                return http, headers, json.loads(raw)
            try:
                created = self.now[0]
                one_time = await wizard.start_connect(make_caller(uid), {"mode": "personal"})
                token = one_time["url"].split("#")[1]
                self.assertEqual(one_time["expires_in_seconds"], LINK_TTL_SECONDS)
                self.now[0] += 60
                http, headers, state = await req("/api/start", {"token": token})
                self.assertEqual(http, 200)
                self.assertEqual(len(state["result"]["dialogs"]), 550)
                self.assertIn(f"Max-Age={PAGE_MAX_TTL_SECONDS}", headers["set-cookie"])
                cookie = headers["set-cookie"].split(";", 1)[0]

                # The unconsumed link expiry still runs from issue time, and another cookie is not authorized.
                self.assertEqual((await req("/api/activity", {}, "vallis_tg_sid=not-the-session"))[0], 401)
                for elapsed in range(600, PAGE_MAX_TTL_SECONDS, 600):
                    self.now[0] = created + elapsed
                    self.assertEqual((await req("/api/activity", {}, cookie))[0], 200)
                    if elapsed == 1200:
                        self.assertEqual((await req("/api/start", {"token": token}))[0], 410)
                        http, _, patch_result = await req("/api/patch-permissions", {
                            "changes": [{"chat_id": 20549, "download": True}],
                        }, cookie)
                        self.assertEqual(http, 200)
                        self.assertEqual(patch_result["result"]["last_saved_at"], int(self.now[0]))
                self.now[0] = created + PAGE_MAX_TTL_SECONDS - 1
                self.assertEqual((await req("/api/activity", {}, cookie))[0], 200)
                self.now[0] += 1
                http, _, result = await req("/api/save-permissions", {
                    "changes": [{"chat_id": 20549, "download": False}],
                }, cookie)
                self.assertEqual(http, 401)
                self.assertEqual(result["error"]["code"], "session_expired")
                rec = self.store.load("personal", uid)
                self.assertTrue(rec.get_chat_permissions(20549).download)
                self.assertTrue(rec.get_chat_permissions(99999).read)
            finally:
                await server.stop()
        asyncio.run(scenario())

    def test_idle_page_cannot_save_and_partial_changes_are_persistent(self) -> None:
        uid, wizard = self._connected_for_page_lifetime()

        async def scenario() -> None:
            server = WizardHttpServer(wizard)
            port = await server.start()
            async def req(path, payload=None, cookie=None):
                http, headers, raw = await asyncio.to_thread(
                    http_req, port, "GET" if payload is None else "POST", path, payload, cookie,
                )
                return http, headers, json.loads(raw)
            async def open_page():
                link = await wizard.start_connect(make_caller(uid), {"mode": "personal"})
                http, headers, state = await req("/api/start", {"token": link["url"].split("#")[1]})
                self.assertEqual(http, 200)
                return headers["set-cookie"].split(";", 1)[0], state["result"]
            async def patch(cookie, *changes):
                return await req("/api/patch-permissions", {"changes": changes}, cookie)
            try:
                idle, _ = await open_page()
                active, _ = await open_page()
                changes = [{"chat_id": cid, "read": True, "write": True, "download": True} for cid in range(20000, 20550)]
                self.assertEqual((await patch(idle, *changes))[0], 200)
                self.assertEqual((await patch(idle, {"chat_id": 20549, "write": False}))[0], 200)
                self.assertEqual((await patch(idle, {"chat_id": 20548, "read": False, "write": False, "download": False}))[0], 200)
                self.assertEqual((await patch(idle, {"chat_id": 20549, "download": False}, {"chat_id": 20550, "read": True}))[0], 400)
                self.assertEqual((await patch(idle, {"chat_id": 20549, "download": "false"}))[0], 400)
                self.now[0] += PAGE_IDLE_TTL_SECONDS - 1
                # Merely reading state never extends the idle deadline.
                self.assertEqual((await req("/api/state", cookie=idle))[0], 200)
                self.assertEqual((await req("/api/activity", {}, active))[0], 200)
                self.now[0] += 2
                for cookie in (idle, None):
                    http, _, result = await req("/api/save-permissions", {"changes": []}, cookie)
                    self.assertEqual(http, 401)
                    self.assertEqual(result["error"]["code"], "session_expired")
                    self.assertIn("Время страницы вышло", result["error"]["message"])
                    self.assertIn("Сохранённые права на месте", result["error"]["message"])
                    self.assertIn("Запросите новую ссылку", result["error"]["message"])
                    self.assertNotIn("Отсутствует сессия", result["error"]["message"])
                _, reopened = await open_page()
                self.assertIn("99999", reopened["existing_permissions"])
                self.assertIsNone(reopened["last_saved_at"])
                self.assertNotIn("20548", reopened["existing_permissions"])
                self.assertTrue(reopened["existing_permissions"]["20549"]["download"])
                self.assertFalse(reopened["existing_permissions"]["20549"]["write"])
                http, headers, final = await req("/api/save-permissions", {
                    "changes": [{"chat_id": 20549, "download": False}],
                }, active)
                self.assertEqual(http, 200)
                self.assertIn("Max-Age=0", headers["set-cookie"])
                self.assertEqual(final["result"]["permitted_chats"], 550)
                self.assertEqual((await req("/api/activity", {}, active))[0], 401)
                rec = self.store.load("personal", uid)
                self.assertTrue(rec.get_chat_permissions(20549).read)
                self.assertFalse(rec.get_chat_permissions(20549).download)
            finally:
                await server.stop()
        asyncio.run(scenario())

    def test_telethon_adapter_list_dialogs_detects_bot_and_last_message_at(self) -> None:
        dt_bot = datetime(2026, 12, 8, 10, 15, 0, tzinfo=timezone.utc)
        dt_priv = datetime(2026, 12, 7, 9, 0, 0, tzinfo=timezone.utc)
        fake_dialogs = [
            SimpleNamespace(id=30001, name="HelperBot", is_group=False, entity=SimpleNamespace(bot=True, username="helper_bot"), date=dt_bot, message=None),
            SimpleNamespace(id=30002, name="Alice", is_group=False, entity=SimpleNamespace(bot=False, username="alice"), date=None, message=SimpleNamespace(date=dt_priv)),
            SimpleNamespace(id=-100303, name="News", is_group=False, entity=SimpleNamespace(broadcast=True, username="news"), date=None, message=None),
            SimpleNamespace(id=-100304, name="Topics", is_group=True, entity=SimpleNamespace(forum=True, megagroup=True), date=dt_bot, message=None),
        ]

        class _StubClient:
            async def iter_dialogs(self, limit=None):
                for item in (fake_dialogs if limit is None else fake_dialogs[:limit]):
                    yield item

        from service.client_adapter import _Account

        adapter = object.__new__(TelethonAdapter)
        adapter._client = _StubClient()
        adapter._account = _Account()
        result = asyncio.run(adapter.list_dialogs(limit=10))
        self.assertEqual([(d.id, d.chat_type, d.last_message_at) for d in result], [
            (30001, "bot", dt_bot.isoformat()),
            (30002, "private", dt_priv.isoformat()),
            (-100303, "channel", ""),
            (-100304, "forum", dt_bot.isoformat()),
        ])

    def test_wizard_html_has_filters_tabs_bulk_controls_and_no_external_assets(self) -> None:
        html = (ROOT / "telegram-account" / "service" / "wizard.html").read_text(encoding="utf-8")
        for token in (
            "Все чаты",
            "С доступом",
            "Лички",
            "Группы",
            "Каналы",
            "Боты",
            "Поиск по названию",
            "Разрешить всё",
            "Выбрать все",
            "Разрешить всё выбранным",
            "Снять права с выбранных",
            "Сохранить права",
            "dialogs_truncated",
            "Напишите боту в личке",
        ):
            self.assertIn(token, html)
        self.assertNotIn("<script src=", html.lower())
        self.assertNotIn("<link ", html.lower())

    def test_qr_signin_persists_immediately_default_deny_and_survives_restart(self) -> None:
        DEMO_USER = 10004
        DEMO_SESSION = "persisted_qr_session_10004"
        dialogs = [
            TgDialog(id=-100411, title="Alpha Team", chat_type="group", last_message_at="2026-12-08T08:00:00+00:00"),
            TgDialog(id=20412, title="Bob Demo", chat_type="private", last_message_at="2026-12-08T09:00:00+00:00"),
        ]
        self.backend.dialogs[DEMO_USER] = dialogs
        self.backend.add_account(DEMO_SESSION, TgUser(id=DEMO_USER, first_name="PersistDemo"), dialogs=dialogs)
        self.backend.qr_outcome = {
            "require_2fa": False,
            "user": TgUser(id=DEMO_USER, first_name="PersistDemo"),
            "session_string": DEMO_SESSION,
            "qr_url": "tg://login?token=demo-persist-qr",
        }
        wizard1 = self._make_wizard()
        dispatcher1 = TelegramIntegrationDispatcher(
            store=self.store,
            audit=self.audit,
            client_factory=self.backend.factory,
            wizard=wizard1,
        )

        async def scenario() -> None:
            # 1. Start QR login and complete QR without calling save_permissions
            start1 = await wizard1.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok1 = start1["url"].split("#", 1)[1]
            sid1, st1 = await wizard1.start_session(tok1)
            self.assertEqual(st1["phase"], "qr")
            await asyncio.sleep(0.05)
            st1_after = await wizard1.get_state(sid1)
            self.assertEqual(st1_after["phase"], "chats")
            self.assertEqual(st1_after["existing_permissions"], {})

            # 2. Immediately saved in store with empty permissions (strict default-deny)
            rec = self.store.load("personal", DEMO_USER)
            self.assertIsNotNone(rec)
            self.assertEqual(rec.session_string, DEMO_SESSION)
            self.assertEqual(rec.permissions, {})
            self.assertEqual(rec.version, 1)

            # 3. Dispatcher status reports connected with 0 permitted chats
            status_res = await dispatcher1.dispatch_raw({
                "action": "status",
                "caller": {
                    "threadId": f"thr_{DEMO_USER}", "rootThreadId": f"thr_{DEMO_USER}",
                    "chatKind": "person", "chatId": DEMO_USER, "topicId": 0,
                    "telegramUserId": DEMO_USER, "isOwner": False, "isAdmin": False, "hasBotAccess": True,
                },
                "params": {"mode": "personal"},
            })
            self.assertTrue(status_res["ok"])
            personal_status = status_res["result"]["connections"]["personal"]
            self.assertEqual(personal_status["state"], "active")
            self.assertEqual(personal_status["chats"], [])

            # 4. Simulate service restart with a brand-new WizardManager: new link opens chats directly without QR!
            wizard2 = self._make_wizard()
            start2 = await wizard2.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok2 = start2["url"].split("#", 1)[1]
            sid2, st2 = await wizard2.start_session(tok2)
            self.assertEqual(st2["phase"], "chats")
            self.assertEqual(len(st2["dialogs"]), 2)

            # 5. Saving permissions increments version cleanly and preserves created_at
            self.now[0] += 30
            saved = await wizard2.save_permissions(sid2, [{"chat_id": -100411, "read": True, "write": False, "download": False}])
            self.assertTrue(saved["saved"])
            rec2 = self.store.load("personal", DEMO_USER)
            self.assertIsNotNone(rec2)
            self.assertEqual(rec2.version, 2)
            self.assertEqual(rec2.created_at, rec.created_at)
            self.assertTrue(rec2.get_chat_permissions(-100411).read)
            self.assertFalse(rec2.get_chat_permissions(20412).read)

        asyncio.run(scenario())

    def test_link_error_messages_include_bot_dm_hint(self) -> None:
        DEMO_USER = 10005
        wizard = self._make_wizard()

        async def scenario() -> None:
            # invalid_link
            with self.assertRaises(ServiceError) as ctx_inv:
                await wizard.start_session("")
            self.assertEqual(ctx_inv.exception.code, "invalid_link")
            self.assertIn("Запросите новую ссылку у бота в личке", ctx_inv.exception.message)

            # link_expired (unknown or expired token)
            with self.assertRaises(ServiceError) as ctx_exp:
                await wizard.start_session("nonexistent-expired-token")
            self.assertEqual(ctx_exp.exception.code, "link_expired")
            self.assertIn("Запросите новую ссылку у бота в личке", ctx_exp.exception.message)

            # link_used
            self.backend.qr_outcome = {
                "require_2fa": False,
                "user": TgUser(id=DEMO_USER, first_name="UsedDemo"),
                "session_string": "sess_used_10005",
            }
            start = await wizard.start_connect(make_caller(DEMO_USER), {"mode": "personal"})
            tok = start["url"].split("#", 1)[1]
            await wizard.start_session(tok)
            with self.assertRaises(ServiceError) as ctx_used:
                await wizard.start_session(tok)
            self.assertEqual(ctx_used.exception.code, "link_used")
            self.assertIn("Запросите новую ссылку у бота в личке", ctx_used.exception.message)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
