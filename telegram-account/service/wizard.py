"""One-time HTTPS setup wizard for QR + 2FA Telegram login and per-chat permission selection (Stage 2)."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import json
from io import BytesIO
import secrets
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .audit import AuditLogger
from .client_adapter import (
    ClientFactory,
    InvalidPasswordError,
    PasswordNeededError,
    SessionRevokedError,
    TelegramClientProtocol,
    TgDialog,
    TgQrLoginHandle,
    TgUser,
)
from .crypto_store import EncryptedConnectionStore
from .models import ConnectionRecord, IntegrationMode, ServiceError, TrustedCaller, connection_id_for
from .permissions import apply_chat_permissions

LINK_TTL_SECONDS = 15 * 60
PAGE_IDLE_TTL_SECONDS = 15 * 60
PAGE_MAX_TTL_SECONDS = 60 * 60
PAGE_EXPIRED_MESSAGE = "Время страницы вышло. Сохранённые права на месте. Запросите новую ссылку у бота в личке."
QR_REFRESH_LEAD_SECONDS = 4.0  # leave time for the browser’s 1.5 s poll
LINK_EXPIRED_MESSAGE = "Срок действия ссылки истёк. Запросите новую ссылку у бота в личке."
MAX_HTTP_BODY = 2 * 1024 * 1024
WIZARD_DIALOG_LIMIT = 2000


def _dialog_sort_ts(value: str) -> float:
    if not value:
        return float("-inf")
    try:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return float("-inf")


def validate_public_origin(origin: str) -> str:
    parsed = urlsplit(origin.strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ServiceError("invalid_origin", "Public wizard origin must be an https:// origin without path or query.")
    return f"https://{parsed.netloc}"


def render_qr_data_url(qr_url: str) -> str:
    """Render a high-contrast QR entirely in memory, never as process arguments."""
    try:
        import qrcode
        from qrcode.image.svg import SvgPathFillImage
    except ImportError as exc:
        raise ServiceError("qr_renderer_unavailable", "Не удалось построить QR-код: модуль QR не установлен. Сообщите администратору.") from exc
    try:
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
        qr.add_data(qr_url)
        qr.make(fit=True)
        stream = BytesIO()
        qr.make_image(image_factory=SvgPathFillImage).save(stream)
        return "data:image/svg+xml;base64," + base64.b64encode(stream.getvalue()).decode("ascii")
    except (ValueError, qrcode.exceptions.DataOverflowError) as exc:
        raise ServiceError("qr_render_failed", "Не удалось построить QR-код. Запросите новую ссылку у бота.") from exc


@dataclass
class SetupSession:
    link_token: str
    mode: IntegrationMode
    requester_telegram_id: int
    created_at: float
    expires_at: float
    attempt_id: str = field(default_factory=lambda: secrets.token_hex(12))
    link_consumed: bool = False
    browser_sid: str | None = None
    phase: str = "ready"  # ready | qr | 2fa | chats | done | error
    qr_data_url: str = ""
    error_code: str = ""
    error_message: str = ""
    client: TelegramClientProtocol | None = None
    wait_task: asyncio.Task[Any] | None = None
    signed_in_user: TgUser | None = None
    dialogs: list[TgDialog] = field(default_factory=list)
    dialogs_truncated: bool = False
    connection_session: str = ""
    last_saved_at: int | None = None


class WizardManager:
    """Manages 15-minute one-time setup links leading directly to QR+2FA login (or chat rights if already connected)."""

    def __init__(
        self,
        *,
        store: EncryptedConnectionStore,
        audit: AuditLogger,
        client_factory: ClientFactory,
        public_origin: str,
        clock: Callable[[], float] = time.time,
        dialog_limit: int = WIZARD_DIALOG_LIMIT,
    ):
        self.store = store
        self.audit = audit
        self.client_factory = client_factory
        self.public_origin = validate_public_origin(public_origin)
        self.clock = clock
        self.dialog_limit = max(1, int(dialog_limit))
        self._by_token: dict[str, SetupSession] = {}
        self._by_sid: dict[str, SetupSession] = {}

    async def _load_sorted_dialogs(self, client: TelegramClientProtocol) -> tuple[list[TgDialog], bool]:
        fetched = await client.list_dialogs(limit=self.dialog_limit + 1)
        truncated = len(fetched) > self.dialog_limit
        dialogs = list(fetched[: self.dialog_limit])
        dialogs.sort(key=lambda d: _dialog_sort_ts(d.last_message_at), reverse=True)
        return dialogs, truncated

    def _audit_step(self, sess: SetupSession, action: str, *, outcome: str = "ok", reason: str | None = None) -> None:
        self.audit.record(
            actor_user_id=None,
            mode=sess.mode,
            attempt_id=sess.attempt_id,
            action=action,
            outcome=outcome,
            reason=reason,
        )

    def _expire_session(self, sess: SetupSession) -> None:
        if self._by_token.pop(sess.link_token, None) is None:
            return
        self._audit_step(sess, "wizard_link_expired", outcome="expired")
        if sess.browser_sid:
            self._by_sid.pop(sess.browser_sid, None)
        self._schedule_close(sess)

    def _cleanup_expired(self) -> None:
        now = self.clock()
        for sess in list(self._by_token.values()):
            if now >= sess.expires_at:
                self._expire_session(sess)

    def _schedule_close(self, sess: SetupSession) -> None:
        if sess.wait_task and sess.wait_task is not asyncio.current_task() and not sess.wait_task.done():
            sess.wait_task.cancel()
        if sess.client is not None:
            client = sess.client
            sess.client = None
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(client.disconnect())
            except RuntimeError:
                pass

    async def cancel_for_owner(self, owner_user_id: int, mode: IntegrationMode) -> int:
        cancelled = 0
        for tok, sess in list(self._by_token.items()):
            if sess.mode == mode and (mode == "shared" or sess.requester_telegram_id == owner_user_id):
                self._by_token.pop(tok, None)
                if sess.browser_sid:
                    self._by_sid.pop(sess.browser_sid, None)
                if sess.wait_task and not sess.wait_task.done():
                    sess.wait_task.cancel()
                if sess.client is not None:
                    await sess.client.disconnect()
                    sess.client = None
                cancelled += 1
        return cancelled

    async def start_connect(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        self._cleanup_expired()
        uid = caller.require_user()
        mode = params.get("mode")
        if mode not in ("personal", "shared"):
            raise ServiceError("mode_required", "Choose connection mode: 'personal' or 'shared'.")
        if mode == "shared" and not caller.is_admin:
            raise ServiceError("admin_required", "Only an administrator can configure the shared company Telegram.")

        now = self.clock()
        token = secrets.token_urlsafe(32)
        sess = SetupSession(
            link_token=token,
            mode=mode,
            requester_telegram_id=uid,
            created_at=now,
            expires_at=now + LINK_TTL_SECONDS,
        )
        self._by_token[token] = sess
        url = f"{self.public_origin}/connect#{token}"

        self._audit_step(sess, "start_connect")
        return {
            "url": url,
            "mode": mode,
            "expires_in_seconds": LINK_TTL_SECONDS,
            "deliver_in_dm_only": True,
        }

    def _get_unconsumed_session(self, link_token: str) -> SetupSession:
        self._cleanup_expired()
        if not link_token or not isinstance(link_token, str):
            raise ServiceError("invalid_link", "Ссылка недействительна или устарела. Запросите новую ссылку у бота в личке.")
        sess = self._by_token.get(link_token)
        if sess is None:
            raise ServiceError("link_expired", LINK_EXPIRED_MESSAGE)
        if sess.link_consumed:
            raise ServiceError("link_used", "Ссылка уже использована. Запросите новую ссылку у бота в личке.")
        return sess

    async def start_session(self, link_token: str) -> tuple[str, dict[str, Any]]:
        """Consume the one-time link, bind HttpOnly browser session, and start QR (or open chat rights if connected)."""
        sess = self._get_unconsumed_session(link_token)
        sess.link_consumed = True
        sid = secrets.token_urlsafe(32)
        sess.browser_sid = sid
        self._by_sid[sid] = sess
        self._audit_step(sess, "wizard_link_opened")

        try:
            await self._begin_sign_in(sess)
        except Exception as exc:
            await self._set_error(sess, "qr_start_failed", "Не удалось начать вход. Запросите новую ссылку у бота.")
            self._by_sid.pop(sid, None)
            self._by_token.pop(sess.link_token, None)
            if isinstance(exc, ServiceError):
                raise
            raise ServiceError(sess.error_code, sess.error_message) from None
        return sid, await self.get_state(sid)

    async def _begin_sign_in(self, sess: SetupSession) -> None:
        # For an existing connection, go straight to permissions instead of creating a QR.
        existing = self.store.load_by_id(connection_id_for(sess.mode, sess.requester_telegram_id))
        if existing is not None:
            client = self.client_factory(existing.session_string)
            sess.client = client
            try:
                await client.connect()
                me = await client.get_me()
                if me is not None and (sess.mode == "shared" or me.id == sess.requester_telegram_id):
                    sess.signed_in_user = me
                    sess.dialogs, sess.dialogs_truncated = await self._load_sorted_dialogs(client)
                    self._open_permissions(sess, existing.session_string)
                    self._audit_step(sess, "wizard_open_permissions")
                    return
            except SessionRevokedError:
                pass
            await client.disconnect()
            sess.client = None

        client = self.client_factory("")
        sess.client = client
        await client.connect()
        qr = await client.qr_login()
        if qr.expires_at <= self.clock():
            raise ServiceError("qr_start_failed", "Telegram вернул просроченный QR-код. Запросите новую ссылку у бота.")
        sess.qr_data_url = render_qr_data_url(qr.url)
        sess.phase = "qr"
        self._audit_step(sess, "wizard_qr_shown")
        sess.wait_task = asyncio.create_task(self._run_qr_login(sess, client, qr))

    async def _set_error(self, sess: SetupSession, code: str, message: str, *, outcome: str = "error") -> None:
        sess.qr_data_url = ""
        sess.phase = "error"
        sess.error_code = code
        sess.error_message = message
        self._audit_step(sess, "wizard_error", outcome=outcome, reason=code)
        client, sess.client = sess.client, None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                # Never let an upstream exception (which may contain login data) escape the task.
                self._audit_step(sess, "wizard_error", outcome="error", reason="disconnect_failed")

    async def _finalize_signed_in_user(self, sess: SetupSession, user: TgUser) -> None:
        assert sess.client is not None
        if sess.mode == "personal" and user.id != sess.requester_telegram_id:
            try:
                await sess.client.log_out()
            finally:
                await sess.client.disconnect()
                sess.client = None
            await self._set_error(sess, "account_mismatch", "Вы вошли под другим аккаунтом Telegram. В личном режиме нужен ваш собственный аккаунт.", outcome="denied")
            return

        sess.signed_in_user = user
        now_ts = int(self.clock())
        conn_id = connection_id_for(sess.mode, sess.requester_telegram_id)
        existing = self.store.load_by_id(conn_id)
        preserved_permissions = dict(existing.permissions) if existing else {}
        next_version = (existing.version + 1) if existing else 1
        record = ConnectionRecord(
            connection_id=conn_id,
            mode=sess.mode,
            owner_user_id=sess.requester_telegram_id,
            telegram_user_id=user.id,
            session_string=sess.client.export_session(),
            permissions=preserved_permissions,
            version=next_version,
            created_at=existing.created_at if existing else now_ts,
            updated_at=now_ts,
        )
        self.store.save(record)
        sess.dialogs, sess.dialogs_truncated = await self._load_sorted_dialogs(sess.client)
        sess.qr_data_url = ""
        self._open_permissions(sess, record.session_string)
        self._audit_step(sess, "wizard_signin")

    async def _run_qr_login(self, sess: SetupSession, client: TelegramClientProtocol, qr: TgQrLoginHandle) -> None:
        # One Telethon waiter at a time: after a scan it completes the login exchange
        # before returning success or PasswordNeededError. Never cancel it for refresh.
        try:
            refresh_early = True
            while True:
                now = self.clock()
                if now >= sess.expires_at:
                    self._expire_session(sess)
                    return
                lead = QR_REFRESH_LEAD_SECONDS if refresh_early and qr.expires_at - now > QR_REFRESH_LEAD_SECONDS else 0.0
                deadline = min(sess.expires_at, qr.expires_at - lead)
                if deadline > now:
                    try:
                        user = await qr.wait(deadline - now)
                    except PasswordNeededError:
                        self._audit_step(sess, "wizard_qr_scan_accepted")
                        sess.qr_data_url = ""
                        sess.phase = "2fa"
                        self._audit_step(sess, "wizard_2fa_requested")
                        return
                    except TimeoutError:
                        pass
                    else:
                        self._audit_step(sess, "wizard_qr_scan_accepted")
                        await self._finalize_signed_in_user(sess, user)
                        return

                if self.clock() >= sess.expires_at or deadline == sess.expires_at:
                    self._expire_session(sess)
                    return
                expired = not lead or self.clock() >= qr.expires_at
                if expired:
                    self._audit_step(sess, "wizard_qr_expired", outcome="expired")
                # Telethon qr_login() exports a new token via QRLogin.recreate().
                replacement = await client.qr_login()
                if self.clock() >= sess.expires_at:
                    self._expire_session(sess)
                    return
                if replacement.url == qr.url or replacement.expires_at <= self.clock():
                    if expired:
                        raise ServiceError("qr_refresh_failed", "Telegram не выдал свежий QR-код.")
                    # If the server still serves the active token, wait out its
                    # remaining lifetime rather than loop on exports.
                    refresh_early = False
                    continue
                sess.qr_data_url = render_qr_data_url(replacement.url)
                self._audit_step(sess, "wizard_qr_refreshed")
                qr = replacement
                refresh_early = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, ServiceError) and exc.code == "qr_refresh_failed" else "qr_failed"
            await self._set_error(sess, code, "Вход по QR не завершился. Запросите новую ссылку у бота.")

    def _require_browser_session(self, sid: str | None) -> SetupSession:
        self._cleanup_expired()
        sess = self._by_sid.get(sid) if sid else None
        if sess is None:
            raise ServiceError("session_expired", PAGE_EXPIRED_MESSAGE)
        return sess

    def _extend_permissions_session(self, sess: SetupSession) -> None:
        sess.expires_at = min(self.clock() + PAGE_IDLE_TTL_SECONDS, sess.created_at + PAGE_MAX_TTL_SECONDS)

    def _open_permissions(self, sess: SetupSession, connection_session: str) -> None:
        if self.clock() >= sess.expires_at or self._by_token.get(sess.link_token) is not sess:
            self._expire_session(sess)
            raise ServiceError("session_expired", PAGE_EXPIRED_MESSAGE)
        sess.connection_session = connection_session
        sess.phase = "chats"
        self._extend_permissions_session(sess)
        self._schedule_close(sess)  # rights editing uses cached dialogs and does not need a Telegram client

    def _permission_record(self, sess: SetupSession) -> ConnectionRecord:
        if sess.phase != "chats" or sess.signed_in_user is None:
            raise ServiceError("invalid_phase", "Сначала завершите вход в Telegram.")
        conn_id = connection_id_for(sess.mode, sess.requester_telegram_id)
        record = self.store.load_by_id(conn_id)
        if (record is None or record.telegram_user_id != sess.signed_in_user.id
                or record.session_string != sess.connection_session):
            self._expire_session(sess)
            raise ServiceError("session_expired", PAGE_EXPIRED_MESSAGE)
        return record

    def record_activity(self, sid: str | None) -> dict[str, Any]:
        sess = self._require_browser_session(sid)
        if sess.phase != "chats":
            raise ServiceError("invalid_phase", "Сначала завершите вход в Telegram.")
        self._extend_permissions_session(sess)
        return {"active": True}

    async def get_state(self, sid: str | None) -> dict[str, Any]:
        sess = self._require_browser_session(sid)
        out: dict[str, Any] = {"phase": sess.phase, "mode": sess.mode}
        if sess.phase == "qr":
            out["qr_data_url"] = sess.qr_data_url
        elif sess.phase == "2fa" and sess.error_message:
            out["error"] = sess.error_message
        elif sess.phase == "chats":
            out["dialogs"] = [
                {
                    "id": d.id,
                    "title": d.title,
                    "chat_type": d.chat_type,
                    "last_message_at": d.last_message_at,
                }
                for d in sess.dialogs
            ]
            out["dialogs_limit"] = self.dialog_limit
            out["dialogs_truncated"] = sess.dialogs_truncated
            record = self._permission_record(sess)
            out["existing_permissions"] = {cid: p.to_dict() for cid, p in record.permissions.items()}
            out["last_saved_at"] = sess.last_saved_at
        elif sess.phase == "error":
            out["error_code"] = sess.error_code
            out["error"] = sess.error_message
        return out

    async def submit_2fa(self, sid: str | None, password: str) -> dict[str, Any]:
        sess = self._require_browser_session(sid)
        if sess.phase != "2fa" or sess.client is None:
            raise ServiceError("invalid_phase", "Пароль двухэтапной защиты сейчас не ожидается.")
        try:
            user = await sess.client.sign_in_password(password)
        except InvalidPasswordError:
            sess.error_code = "invalid_password"
            sess.error_message = "Неверный пароль двухэтапной защиты."
            self._audit_step(sess, "wizard_2fa", outcome="denied", reason="invalid_password")
            raise ServiceError("invalid_password", "Неверный пароль двухэтапной защиты.") from None
        except Exception:
            await self._set_error(sess, "password_check_failed", "Не удалось проверить пароль. Запросите новую ссылку у бота.")
        else:
            sess.error_code = ""
            sess.error_message = ""
            try:
                await self._finalize_signed_in_user(sess, user)
            except Exception:
                await self._set_error(sess, "signin_failed", "Не удалось завершить вход. Запросите новую ссылку у бота.")
        return await self.get_state(sid)

    async def save_permissions(
        self, sid: str | None, items: list[dict[str, Any]], *, patch: bool = False, finish: bool = True,
    ) -> dict[str, Any]:
        sess = self._require_browser_session(sid)
        record = self._permission_record(sess)
        dialogs_by_id = {d.id: d for d in sess.dialogs}
        known_flags = ("read", "write", "download")
        previous = dict(record.permissions)
        if not patch:
            # Older pages send the complete selection of displayed dialogs.
            record.permissions = {cid: p for cid, p in previous.items() if int(cid) not in dialogs_by_id}
        for item in items:
            cid = item.get("chat_id") if isinstance(item, dict) else None
            if type(cid) is not int or cid not in dialogs_by_id:
                if patch:
                    raise ServiceError("invalid_permissions", "Не удалось сохранить права: чат не найден на странице.")
                continue
            flags = {flag: item[flag] for flag in known_flags if flag in item}
            if patch and (not flags or any(type(value) is not bool for value in flags.values())):
                raise ServiceError("invalid_permissions", "Не удалось сохранить права: проверьте отметки и повторите.")
            dlg = dialogs_by_id[cid]
            apply_chat_permissions(record, cid, flags, dlg.title, dlg.chat_type)

        if record.permissions != previous:
            record.version += 1
            record.updated_at = int(self.clock())
            self.store.save(record)
        if items or not patch:
            sess.last_saved_at = int(self.clock())

        if finish:
            sess.phase = "done"
            self._by_token.pop(sess.link_token, None)
            if sess.browser_sid:
                self._by_sid.pop(sess.browser_sid, None)
            self._schedule_close(sess)
            self._audit_step(sess, "wizard_save_permissions")
        else:
            self._extend_permissions_session(sess)
            self._audit_step(sess, "wizard_patch_permissions")
        return {
            "saved": True, "connection_id": record.connection_id,
            "permitted_chats": len(record.permissions), "last_saved_at": sess.last_saved_at,
        }


class WizardHttpServer:
    """Minimal asyncio HTTP/1.1 server bound strictly to 127.0.0.1 for the setup wizard."""

    def __init__(self, manager: WizardManager, *, host: str = "127.0.0.1", port: int = 0):
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ServiceError("unsafe_bind", "Wizard HTTP server must bind to loopback only.")
        self.manager = manager
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self._html = (Path(__file__).resolve().parent / "wizard.html").read_bytes()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_conn, self.host, self.port)
        sockets = self._server.sockets or []
        if sockets:
            self.port = int(sockets[0].getsockname()[1])
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not req_line:
                return
            parts = req_line.decode("latin-1").strip().split(" ")
            if len(parts) < 2:
                await self._send_json(writer, HTTPStatus.BAD_REQUEST, {"ok": False, "error": {"code": "bad_request", "message": "Malformed request."}})
                return
            method, raw_target = parts[0].upper(), parts[1]
            path = urlsplit(raw_target).path

            headers: dict[str, str] = {}
            while True:
                hline = await asyncio.wait_for(reader.readline(), timeout=10.0)
                if hline in (b"", b"\r\n", b"\n"):
                    break
                if b":" in hline:
                    k, v = hline.decode("latin-1").split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            body = b""
            cl_raw = headers.get("content-length")
            if cl_raw:
                cl = int(cl_raw)
                if cl > MAX_HTTP_BODY:
                    await self._send_json(writer, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": {"code": "too_large", "message": "Body too large."}})
                    return
                if cl > 0:
                    body = await asyncio.wait_for(reader.readexactly(cl), timeout=10.0)

            sid = self._extract_cookie(headers.get("cookie", ""), "vallis_tg_sid")
            await self._route(writer, method, path, body, sid)
        except Exception:
            try:
                await self._send_json(writer, HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": {"code": "internal_error", "message": "Server error."}})
            except Exception:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    def _extract_cookie(cookie_header: str, name: str) -> str | None:
        for part in cookie_header.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() == name:
                    return v.strip()
        return None

    async def _route(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        body: bytes,
        sid: str | None,
    ) -> None:
        if method == "GET" and path in ("/", "/connect"):
            await self._send_raw(writer, HTTPStatus.OK, "text/html; charset=utf-8", self._html)
            return

        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
        except Exception:
            await self._send_json(writer, HTTPStatus.BAD_REQUEST, {"ok": False, "error": {"code": "invalid_json", "message": "Malformed JSON."}})
            return

        try:
            if method == "POST" and path == "/api/start":
                new_sid, res = await self.manager.start_session(str(payload.get("token") or ""))
                cookie = f"vallis_tg_sid={new_sid}; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age={PAGE_MAX_TTL_SECONDS}"
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res}, extra_headers={"Set-Cookie": cookie})
            elif method == "GET" and path == "/api/state":
                res = await self.manager.get_state(sid)
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res})
            elif method == "POST" and path == "/api/2fa":
                res = await self.manager.submit_2fa(sid, str(payload.get("password") or ""))
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res})
            elif method == "POST" and path == "/api/activity":
                res = self.manager.record_activity(sid)
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res})
            elif method == "POST" and path in ("/api/patch-permissions", "/api/save-permissions"):
                finish = path == "/api/save-permissions"
                patch = not finish or "changes" in payload
                items = payload.get("changes" if patch else "permissions")
                self.manager._require_browser_session(sid)
                if not isinstance(items, list):
                    raise ServiceError("invalid_permissions", "Не удалось сохранить права: проверьте отметки и повторите.")
                res = await self.manager.save_permissions(sid, items, patch=patch, finish=finish)
                extra_headers = {"Set-Cookie": "vallis_tg_sid=; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"} if finish else None
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res}, extra_headers=extra_headers)
            else:
                await self._send_json(writer, HTTPStatus.NOT_FOUND, {"ok": False, "error": {"code": "not_found", "message": "Not found."}})
        except ServiceError as err:
            status = HTTPStatus.UNAUTHORIZED if err.code in ("unauthorized", "session_expired", "invalid_password") else HTTPStatus.BAD_REQUEST
            if err.code in ("link_expired", "link_used"):
                status = HTTPStatus.GONE
            await self._send_json(writer, status, {"ok": False, "error": err.to_dict()})

    async def _send_json(
        self,
        writer: asyncio.StreamWriter,
        status: HTTPStatus,
        obj: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await self._send_raw(writer, status, "application/json; charset=utf-8", raw, extra_headers=extra_headers)

    async def _send_raw(
        self,
        writer: asyncio.StreamWriter,
        status: HTTPStatus,
        content_type: str,
        body: bytes,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        hdrs = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Connection": "close",
        }
        if extra_headers:
            hdrs.update(extra_headers)
        head = f"HTTP/1.1 {status.value} {status.phrase}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
        writer.write(head.encode("latin-1") + body)
        await writer.drain()
