"""Unix domain socket server with Linux SO_PEERCRED UID verification and JSON-line RPC dispatcher."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import socket
import struct
import sys
import traceback
from pathlib import Path
from typing import Any, Awaitable, Callable

from .audit import AuditLogger
from .client_adapter import ClientFactory, FloodWait, SessionRevokedError
from .crypto_store import EncryptedConnectionStore
from .models import ConnectionRecord, IntegrationMode, ServiceError, TrustedCaller, connection_id_for, sanitize_params

ActionHandler = Callable[[TrustedCaller, dict[str, Any]], Awaitable[dict[str, Any]]]

# A 20 MiB attachment, base64-encoded, plus the small RPC envelope.
MAX_REQUEST_BYTES = 28 * 1024 * 1024

SYSTEMD_FIRST_FD = 3


def systemd_listener(path: Path) -> socket.socket | None:
    """Take ownership of the one Unix stream socket passed by systemd."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()):
        return None
    count = os.environ.pop("LISTEN_FDS", "0")
    os.environ.pop("LISTEN_PID", None)
    os.environ.pop("LISTEN_FDNAMES", None)
    if count != "1":
        raise RuntimeError("Expected exactly one activation socket from systemd.")
    listener = socket.socket(fileno=SYSTEMD_FIRST_FD)
    try:
        listener.set_inheritable(False)
        if (listener.family != socket.AF_UNIX or listener.type != socket.SOCK_STREAM
                or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
                or listener.getsockname() != str(path)):
            raise RuntimeError("The systemd activation socket does not match the Telegram Unix listener.")
        return listener
    except BaseException:
        listener.close()
        raise


def get_peer_uid(sock: socket.socket) -> int:
    """Return kernel-verified peer UID via SO_PEERCRED."""
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", creds)
    return int(uid)


def telegram_unavailable(exc: BaseException) -> bool:
    """Telegram's side failed for a while: a server error (5xx such as RPC_CALL_FAIL) or Telethon giving up after its
    own retries ("Request was unsuccessful N time(s)"), also when it hides inside another error."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        names = {c.__name__ for c in type(exc).__mro__}
        if names & {"ServerError", "RpcCallFailError", "RpcMcgetFailError", "TimedOutError"}:
            return True
        if isinstance(exc, ValueError) and str(exc).startswith("Request was unsuccessful"):
            return True
        exc = exc.__cause__ or exc.__context__  # type: ignore[assignment]
    return False


# Reading actions the owner's own group may use like his private chat (С29, 21.12); writes and permissions stay there.
OWN_GROUP_READS = frozenset({"list_chats", "list_topics", "read_history", "search_messages", "dump_messages",
                             "download_media", "watch_poll"})

class TelegramIntegrationDispatcher:
    """Core service dispatcher enforcing caller identity, isolation, and metadata-only auditing."""

    def __init__(
        self,
        *,
        store: EncryptedConnectionStore,
        audit: AuditLogger,
        client_factory: ClientFactory,
        wizard: Any = None,
        permissions: Any = None,
        reader: Any = None,
        writer: Any = None,
        watch_hub: Any = None,
    ):
        self.store = store
        self.audit = audit
        self.client_factory = client_factory
        self.wizard = wizard
        self.permissions = permissions
        self.reader = reader
        self.writer = writer
        self._handlers: dict[str, ActionHandler] = {
            "health": self._handle_health,
            "status": self._handle_status,
            "disconnect": self._handle_disconnect,
        }
        if wizard is not None:
            self._handlers["start_connect"] = wizard.start_connect
        if permissions is not None:
            self._handlers["set_permissions"] = permissions.set_permissions
        if reader is not None:
            self._handlers["list_chats"] = reader.list_chats
            self._handlers["list_topics"] = reader.list_topics
            self._handlers["read_history"] = reader.read_history
            self._handlers["search_messages"] = reader.search_messages
            self._handlers["dump_messages"] = reader.dump_messages
            self._handlers["download_media"] = reader.download_media
            self._handlers["reactions_check"] = reader.reactions_check
        if watch_hub is not None:
            self._handlers["watch_poll"] = watch_hub.poll
        if writer is not None:
            self._handlers["execute_write"] = writer.execute_write
            self._handlers["prepare_digest"] = writer.prepare_digest
            self._handlers["reactions_cleanup"] = writer.reactions_cleanup
            self._handlers["raw_call"] = writer.raw_call

    def register(self, action: str, handler: ActionHandler) -> None:
        self._handlers[action] = handler

    async def dispatch_raw(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "error": {"code": "invalid_request", "message": "Request must be a JSON object."}}
        action = str(payload.get("action") or "").strip()
        if not action:
            return {"ok": False, "error": {"code": "missing_action", "message": "Action is required."}}

        if action == "health":
            res = await self._handle_health(None, {})  # type: ignore[arg-type]
            return {"ok": True, "result": res}
        if action == "installation_owner":
            # The installation's own scripts (same UID as BB, already checked) act as the owner of a session
            # the installation moved in; they learn whose it is here instead of keeping the id themselves.
            return self._installation_owner()

        try:
            caller = TrustedCaller.from_dict(payload.get("caller"))  # type: ignore[arg-type]
            clean_params = sanitize_params(payload.get("params"))
            handler = self._handlers.get(action)
            if handler is None:
                raise ServiceError("unknown_action", f"Unknown action: {action}")
            if (action in OWN_GROUP_READS and caller.chat_kind == "group" and clean_params.get("mode", "personal") == "personal"
                    and self.reader is not None and await self.reader.owners_own_group(caller)):
                # The owner's own forum of topics (only he and bots) reads his personal Telegram like his private chat.
                caller = dataclasses.replace(caller, chat_kind="owner")
            result = await handler(caller, clean_params)
            return {"ok": True, "result": result}
        except ServiceError as err:
            uid = None
            raw_caller = payload.get("caller")
            if isinstance(raw_caller, dict):
                v = raw_caller.get("telegramUserId") or raw_caller.get("telegram_user_id")
                if isinstance(v, int) and not isinstance(v, bool):
                    uid = v
            self.audit.record(actor_user_id=uid, action=action, outcome="denied", reason=err.code)
            return {"ok": False, "error": err.to_dict()}
        except FloodWait as wait:
            # The account's FloodGuard already logged the wait; nothing was sent to Telegram for this request.
            self.audit.record(actor_user_id=None, action=action, outcome="flood_wait", reason=f"{wait.seconds}s")
            return {"ok": False, "error": {"code": "flood_wait", "message": str(wait), "retry_after": wait.seconds}}
        except Exception as exc:
            if telegram_unavailable(exc):
                # Telegram's own servers failed (RPC_CALL_FAIL and other 5xx) and Telethon's retries ran out: nothing
                # is wrong with the session or the service; the caller should try again later (night of 20→21.12).
                self.audit.record(actor_user_id=None, action=action, outcome="telegram_unavailable",
                                  reason=type(exc).__name__)
                print(f"telegram unavailable in {action}: {type(exc).__name__}", file=sys.stderr, flush=True)
                return {"ok": False, "error": {"code": "telegram_unavailable",
                                               "message": "Telegram is temporarily unavailable; try again in a few minutes."}}
            self.audit.record(actor_user_id=None, action=action, outcome="error", reason=type(exc).__name__)
            # Where it broke, without the message: an exception text can carry chat data.
            frames = traceback.extract_tb(exc.__traceback__)
            place = ", ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames[-3:])
            print(f"internal error in {action}: {type(exc).__name__} at {place}", file=sys.stderr, flush=True)
            return {"ok": False, "error": {"code": "internal_error", "message": "Internal service error."}}

    def _installation_owner(self) -> dict[str, Any]:
        owners = []
        for cid in self.store.list_ids():
            if not cid.startswith("personal-"):
                continue
            rec = self.store.load_by_id(cid)
            if rec is not None and rec.imported:
                owners.append(rec.owner_user_id)
        if len(owners) != 1:
            return {"ok": False, "error": {"code": "no_installation_session",
                                           "message": "No session was moved into this service by the installation."}}
        self.audit.record(actor_user_id=owners[0], action="installation_owner", outcome="ok")
        return {"ok": True, "result": {"owner_user_id": owners[0]}}

    def resolve_connection(
        self,
        caller: TrustedCaller,
        mode: IntegrationMode,
        *,
        for_management: bool = False,
        allow_group_personal: bool = False,
    ) -> ConnectionRecord:
        uid = caller.require_user()
        if mode == "personal":
            if caller.chat_kind == "group" and not allow_group_personal:
                raise ServiceError(
                    "personal_dm_only",
                    "Personal Telegram actions are available only in your private chat with the bot.",
                )
            rec = self.store.load("personal", uid)
            if rec is None:
                raise ServiceError(
                    "not_connected",
                    "Personal Telegram account is not connected.",
                    details={"needs_setup": True, "setup_reason": "not_connected", "mode": "personal", "can_setup": True},
                )
            if rec.owner_user_id != uid:
                raise ServiceError("access_denied", "Access denied.")
            return rec
        if mode == "shared":
            if for_management and not caller.is_admin:
                raise ServiceError("admin_required", "Only an administrator can manage the shared Telegram connection.")
            rec = self.store.load("shared")
            if rec is None:
                raise ServiceError(
                    "not_connected",
                    "Shared Telegram account is not connected.",
                    details={"needs_setup": True, "setup_reason": "not_connected", "mode": "shared", "can_setup": caller.is_admin},
                )
            return rec
        raise ServiceError("invalid_mode", f"Unsupported mode: {mode}")

    async def _handle_health(self, _caller: TrustedCaller | None, _params: dict[str, Any]) -> dict[str, Any]:
        return {
            "service": "vallis-tg",
            "status": "ok",
            "connections": len(self.store.list_ids()),
        }

    async def _handle_status(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode_filter = params.get("mode")
        modes: list[IntegrationMode] = ["personal", "shared"]
        if mode_filter in ("personal", "shared"):
            modes = [mode_filter]

        summary: dict[str, Any] = {}
        for mode in modes:
            if mode == "personal" and caller.chat_kind == "group":
                summary["personal"] = {"state": "hidden_in_group"}
                continue
            rec = self.store.load(mode, uid if mode == "personal" else 0)
            if rec is None:
                summary[mode] = {"state": "not_connected", "chats": []}
                continue
            live_state = "active"
            if params.get("check_live", False):
                client = self.client_factory(rec.session_string)
                try:
                    await client.connect()
                    me = await client.get_me()
                    if me is None or me.id != rec.telegram_user_id:
                        live_state = "revoked"
                except SessionRevokedError:
                    live_state = "revoked"
                finally:
                    await client.disconnect()
            visible_chats = [
                {"chat_id": int(cid), "title": p.title, "read": p.read, "write": p.write, "download": p.download}
                for cid, p in rec.permissions.items()
                if p.read or p.write or p.download
            ]
            summary[mode] = {
                "state": live_state,
                "version": rec.version,
                "chats": visible_chats,
            }
            if rec.all_chats:
                # Every chat is open except the ones listed as closed; the list itself comes from list_chats.
                summary[mode]["all_chats"] = True
                summary[mode]["closed_chats"] = [
                    {"chat_id": int(cid), "title": p.title} for cid, p in rec.permissions.items()
                    if not (p.read or p.write or p.download)
                ]
            if rec.imported:
                summary[mode]["imported"] = True
        self.audit.record(actor_user_id=uid, action="status", outcome="ok")
        return {"actor_user_id": uid, "connections": summary}

    async def _handle_disconnect(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        if mode not in ("personal", "shared"):
            raise ServiceError("invalid_mode", "Mode must be 'personal' or 'shared'.")
        rec = self.resolve_connection(caller, mode, for_management=True, allow_group_personal=True)
        if rec.imported:
            # The installation moved its own session in; logging out would leave it nothing to roll back to,
            # and forgetting it here would leave the live connection behind. The installer gives it back.
            raise ServiceError(
                "imported_connection",
                "This Telegram session was moved in by the installation; it is returned by the installation's rollback.",
            )
        logged_out = False
        client = self.client_factory(rec.session_string)
        try:
            await client.connect()
            try:
                logged_out = await client.log_out()
            except SessionRevokedError:
                logged_out = True
        finally:
            await client.disconnect()
        cid = connection_id_for(mode, uid if mode == "personal" else 0)
        deleted = self.store.delete(cid)
        if self.wizard is not None:
            await self.wizard.cancel_for_owner(uid, mode)
        self.audit.record(
            actor_user_id=uid,
            mode=mode,
            connection_id=cid,
            action="disconnect",
            outcome="ok",
        )
        return {
            "disconnected": deleted,
            "logged_out": logged_out,
            "mode": mode,
            "hint": "Проверьте Telegram → Настройки → Устройства, чтобы убедиться, что сессия завершена.",
        }


class UnixSocketServer:
    """Asyncio Unix socket server verifying SO_PEERCRED UID on every incoming connection."""

    def __init__(
        self,
        socket_path: Path,
        allowed_uids: set[int],
        dispatcher: TelegramIntegrationDispatcher,
    ):
        self.socket_path = Path(socket_path)
        self.allowed_uids = set(allowed_uids)
        self.dispatcher = dispatcher
        self._server: asyncio.AbstractServer | None = None
        self._local_socket_identity: tuple[int, int] | None = None

    async def start(self) -> None:
        cleanup = {"cleanup_socket": False} if sys.version_info >= (3, 13) else {}
        listener = systemd_listener(self.socket_path)
        if listener is not None:
            try:
                self._server = await asyncio.start_unix_server(self._handle_client, sock=listener, limit=MAX_REQUEST_BYTES, **cleanup)
            except BaseException:
                listener.close()
                raise
            return
        if os.environ.get("VALLIS_TG_REQUIRE_ACTIVATION") == "1":
            raise RuntimeError("Telegram service must be started by its systemd socket unit.")
        self.socket_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        # Never replace another listener, including a systemd socket from an incorrect process.
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(self.socket_path))
            entry = self.socket_path.lstat()
            self._local_socket_identity = (entry.st_dev, entry.st_ino)
            os.chmod(self.socket_path, 0o600)
            self._server = await asyncio.start_unix_server(self._handle_client, sock=listener, limit=MAX_REQUEST_BYTES, **cleanup)
        except BaseException:
            listener.close()
            await self.stop()
            raise

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self._local_socket_identity is not None:
            try:
                entry = self.socket_path.lstat()
                if (entry.st_dev, entry.st_ino) == self._local_socket_identity:
                    self.socket_path.unlink()
            except FileNotFoundError:
                pass
            self._local_socket_identity = None

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_sock = writer.get_extra_info("socket")
            peer_uid = get_peer_uid(raw_sock)
            if peer_uid not in self.allowed_uids:
                self.dispatcher.audit.record(
                    actor_user_id=None,
                    action="socket_connect",
                    outcome="denied",
                    reason=f"unauthorized_uid:{peer_uid}",
                )
                resp = {"ok": False, "error": {"code": "unauthorized_uid", "message": "Peer UID is not allowed."}}
                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
                return

            try:
                raw_line = await reader.readline()
            except ValueError:
                raw_line = b""
                writer.write(b'{"ok":false,"error":{"code":"request_too_large","message":"Request exceeds size limit."}}\n')
                await writer.drain()
            if not raw_line:
                return
            if len(raw_line) > MAX_REQUEST_BYTES:
                resp = {"ok": False, "error": {"code": "request_too_large", "message": "Request exceeds size limit."}}
            else:
                try:
                    payload = json.loads(raw_line.decode("utf-8"))
                except Exception:
                    resp = {"ok": False, "error": {"code": "invalid_json", "message": "Malformed JSON request."}}
                else:
                    resp = await self.dispatcher.dispatch_raw(payload)
            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
