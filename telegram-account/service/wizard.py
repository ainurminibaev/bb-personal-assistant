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
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from .audit import AuditLogger
from .client_adapter import (
    ClientFactory,
    InvalidPasswordError,
    PasswordNeededError,
    SessionRevokedError,
    TelegramClientProtocol,
    TgDialog,
    TgUser,
)
from .crypto_store import EncryptedConnectionStore
from .models import ChatPermissions, ConnectionRecord, IntegrationMode, ServiceError, TrustedCaller, connection_id_for

LINK_TTL_SECONDS = 15 * 60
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
    existing_permissions: dict[str, dict[str, Any]] = field(default_factory=dict)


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

    def _cleanup_expired(self) -> None:
        now = self.clock()
        expired_tokens = [tok for tok, s in self._by_token.items() if now > s.expires_at]
        for tok in expired_tokens:
            sess = self._by_token.pop(tok, None)
            if sess and sess.browser_sid:
                self._by_sid.pop(sess.browser_sid, None)
            if sess:
                self._schedule_close(sess)

    def _schedule_close(self, sess: SetupSession) -> None:
        if sess.wait_task and not sess.wait_task.done():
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

        self.audit.record(actor_user_id=uid, mode=mode, action="start_connect", outcome="ok")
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
        if sess is None or self.clock() > sess.expires_at:
            raise ServiceError("link_expired", "Срок действия ссылки истёк. Запросите новую ссылку у бота в личке.")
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

        # If an active encrypted connection already exists for this mode/owner, jump straight to chat permissions.
        conn_id = connection_id_for(sess.mode, sess.requester_telegram_id)
        existing = self.store.load_by_id(conn_id)
        if existing is not None:
            client = self.client_factory(existing.session_string)
            try:
                await client.connect()
                me = await client.get_me()
                if me is not None and (sess.mode == "shared" or me.id == sess.requester_telegram_id):
                    sess.client = client
                    sess.signed_in_user = me
                    sess.dialogs, sess.dialogs_truncated = await self._load_sorted_dialogs(client)
                    sess.existing_permissions = {cid: p.to_dict() for cid, p in existing.permissions.items()}
                    sess.phase = "chats"
                    self.audit.record(
                        actor_user_id=sess.requester_telegram_id,
                        mode=sess.mode,
                        connection_id=conn_id,
                        action="wizard_open_permissions",
                        outcome="ok",
                    )
                    return sid, await self.get_state(sid)
                await client.disconnect()
            except SessionRevokedError:
                await client.disconnect()

        # New connection (or revoked session) -> start QR login directly.
        client = self.client_factory("")
        await client.connect()
        sess.client = client
        try:
            qr = await client.qr_login()
            sess.qr_data_url = render_qr_data_url(qr.url)
        except Exception:
            sess.client = None
            sess.phase = "error"
            await client.disconnect()
            self._by_sid.pop(sid, None)
            self._by_token.pop(sess.link_token, None)
            raise
        sess.phase = "qr"
        sess.wait_task = asyncio.create_task(self._await_qr_completion(sess, qr.wait))

        self.audit.record(actor_user_id=sess.requester_telegram_id, mode=sess.mode, action="wizard_qr_shown", outcome="ok")
        return sid, {"phase": sess.phase, "mode": sess.mode, "qr_data_url": sess.qr_data_url}

    async def _finalize_signed_in_user(self, sess: SetupSession, user: TgUser) -> None:
        assert sess.client is not None
        if sess.mode == "personal" and user.id != sess.requester_telegram_id:
            try:
                await sess.client.log_out()
            finally:
                await sess.client.disconnect()
                sess.client = None
            sess.phase = "error"
            sess.error_code = "account_mismatch"
            sess.error_message = "Вы вошли под другим аккаунтом Telegram. В личном режиме нужен ваш собственный аккаунт."
            self.audit.record(
                actor_user_id=sess.requester_telegram_id,
                mode=sess.mode,
                action="wizard_signin",
                outcome="denied",
                reason="account_mismatch",
            )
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
        sess.existing_permissions = {cid: p.to_dict() for cid, p in preserved_permissions.items()}
        sess.dialogs, sess.dialogs_truncated = await self._load_sorted_dialogs(sess.client)
        sess.qr_data_url = ""
        sess.phase = "chats"
        self.audit.record(
            actor_user_id=sess.requester_telegram_id,
            mode=sess.mode,
            connection_id=conn_id,
            action="wizard_signin",
            outcome="ok",
        )

    async def _await_qr_completion(self, sess: SetupSession, wait_fn: Callable[[float], Awaitable[TgUser]]) -> None:
        try:
            remaining = max(5.0, sess.expires_at - self.clock())
            user = await wait_fn(min(remaining, 120.0))
            await self._finalize_signed_in_user(sess, user)
        except PasswordNeededError:
            sess.qr_data_url = ""
            sess.phase = "2fa"
        except asyncio.CancelledError:
            pass
        except Exception:
            sess.phase = "error"
            sess.error_code = "qr_failed"
            sess.error_message = "Вход по QR не завершился. Запросите новую ссылку у бота."
            if sess.client is not None:
                await sess.client.disconnect()
                sess.client = None

    def _require_browser_session(self, sid: str | None) -> SetupSession:
        self._cleanup_expired()
        if not sid:
            raise ServiceError("unauthorized", "Отсутствует сессия страницы настройки.")
        sess = self._by_sid.get(sid)
        if sess is None or self.clock() > sess.expires_at:
            raise ServiceError("session_expired", "Сессия настройки истекла. Запросите новую ссылку у бота.")
        return sess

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
            out["existing_permissions"] = sess.existing_permissions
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
            self.audit.record(
                actor_user_id=sess.requester_telegram_id,
                mode=sess.mode,
                action="wizard_2fa",
                outcome="denied",
                reason="invalid_password",
            )
            raise ServiceError("invalid_password", "Неверный пароль двухэтапной защиты.")
        sess.error_code = ""
        sess.error_message = ""
        await self._finalize_signed_in_user(sess, user)
        return await self.get_state(sid)

    async def save_permissions(self, sid: str | None, items: list[dict[str, Any]]) -> dict[str, Any]:
        sess = self._require_browser_session(sid)
        if sess.phase != "chats" or sess.client is None or sess.signed_in_user is None:
            raise ServiceError("invalid_phase", "Сначала завершите вход в Telegram.")

        dialogs_by_id = {d.id: d for d in sess.dialogs}
        permissions: dict[str, ChatPermissions] = {}
        for item in items or []:
            if not isinstance(item, dict):
                continue
            cid = item.get("chat_id")
            if not isinstance(cid, int) or isinstance(cid, bool) or cid not in dialogs_by_id:
                continue
            read = bool(item.get("read", False))
            write = bool(item.get("write", False))
            download = bool(item.get("download", False))
            if not (read or write or download):
                continue
            dlg = dialogs_by_id[cid]
            permissions[str(cid)] = ChatPermissions(
                read=read,
                write=write,
                download=download,
                title=dlg.title,
                chat_type=dlg.chat_type,
            )

        now_ts = int(self.clock())
        conn_id = connection_id_for(sess.mode, sess.requester_telegram_id)
        existing = self.store.load_by_id(conn_id)
        next_version = (existing.version + 1) if existing else 1
        record = ConnectionRecord(
            connection_id=conn_id,
            mode=sess.mode,
            owner_user_id=sess.requester_telegram_id,
            telegram_user_id=sess.signed_in_user.id,
            session_string=sess.client.export_session(),
            permissions=permissions,
            version=next_version,
            created_at=existing.created_at if existing else now_ts,
            updated_at=now_ts,
        )
        self.store.save(record)

        await sess.client.disconnect()
        sess.client = None
        sess.phase = "done"
        self._by_token.pop(sess.link_token, None)
        if sess.browser_sid:
            self._by_sid.pop(sess.browser_sid, None)

        self.audit.record(
            actor_user_id=sess.requester_telegram_id,
            mode=sess.mode,
            connection_id=conn_id,
            action="wizard_save_permissions",
            outcome="ok",
        )
        return {"saved": True, "connection_id": conn_id, "permitted_chats": len(permissions)}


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
        except Exception:
            await self._send_json(writer, HTTPStatus.BAD_REQUEST, {"ok": False, "error": {"code": "invalid_json", "message": "Malformed JSON."}})
            return

        try:
            if method == "POST" and path == "/api/start":
                new_sid, res = await self.manager.start_session(str(payload.get("token") or ""))
                cookie = f"vallis_tg_sid={new_sid}; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age={LINK_TTL_SECONDS}"
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res}, extra_headers={"Set-Cookie": cookie})
            elif method == "GET" and path == "/api/state":
                res = await self.manager.get_state(sid)
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res})
            elif method == "POST" and path == "/api/2fa":
                res = await self.manager.submit_2fa(sid, str(payload.get("password") or ""))
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res})
            elif method == "POST" and path == "/api/save-permissions":
                items = payload.get("permissions")
                res = await self.manager.save_permissions(sid, items if isinstance(items, list) else [])
                clear_cookie = "vallis_tg_sid=; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
                await self._send_json(writer, HTTPStatus.OK, {"ok": True, "result": res}, extra_headers={"Set-Cookie": clear_cookie})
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
