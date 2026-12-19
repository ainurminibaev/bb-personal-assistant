"""Per-chat permission management (default-deny; changes allowed only for connection manager) — Stage 3."""
from __future__ import annotations

import time
from typing import Any, Callable

from .audit import AuditLogger
from .client_adapter import ClientFactory, SessionRevokedError
from .crypto_store import EncryptedConnectionStore
from .models import ChatPermissions, ConnectionRecord, IntegrationMode, ServiceError, TrustedCaller


def apply_chat_permissions(
    rec: ConnectionRecord, target_id: int, flags: dict[str, Any], target_title: str, target_type: str,
) -> ChatPermissions:
    """Apply explicit flags, preserve omitted flags and remove default-deny entries."""
    old_perms = rec.get_chat_permissions(target_id)
    new_perms = ChatPermissions(
        read=bool(flags["read"]) if "read" in flags and flags["read"] is not None else old_perms.read,
        write=bool(flags["write"]) if "write" in flags and flags["write"] is not None else old_perms.write,
        download=bool(flags["download"]) if "download" in flags and flags["download"] is not None else old_perms.download,
        title=target_title or old_perms.title,
        chat_type=target_type or old_perms.chat_type,
    )

    # With all_chats a closed chat needs its own entry, otherwise it would fall back to "open".
    if new_perms.read or new_perms.write or new_perms.download or rec.all_chats:
        rec.permissions[str(target_id)] = new_perms
    else:
        rec.permissions.pop(str(target_id), None)
    return new_perms


class PermissionManager:
    """Applies per-chat permissions when requested by the connection owner (personal) or admin (shared)."""

    def __init__(
        self,
        *,
        store: EncryptedConnectionStore,
        audit: AuditLogger,
        client_factory: ClientFactory,
        clock: Callable[[], float] = time.time,
    ):
        self.store = store
        self.audit = audit
        self.client_factory = client_factory
        self.clock = clock

    def _resolve_manager_connection(self, caller: TrustedCaller, mode: IntegrationMode) -> ConnectionRecord:
        uid = caller.require_user()
        if mode == "personal":
            if caller.chat_kind == "group":
                raise ServiceError(
                    "personal_dm_only", "Manage personal Telegram permissions in your private chat with the bot.",
                    details={"needs_setup": True, "setup_reason": "personal_dm_only", "mode": "personal", "can_setup": True},
                )
            rec = self.store.load("personal", uid)
            if rec is None or rec.owner_user_id != uid:
                raise ServiceError(
                    "not_connected",
                    "Personal Telegram account is not connected.",
                    details={"needs_setup": True, "setup_reason": "not_connected", "mode": "personal", "can_setup": True},
                )
            return rec
        if mode == "shared":
            if not caller.is_admin:
                raise ServiceError("admin_required", "Only an administrator can change shared Telegram permissions.")
            rec = self.store.load("shared")
            if rec is None:
                raise ServiceError(
                    "not_connected",
                    "Shared Telegram account is not connected.",
                    details={"needs_setup": True, "setup_reason": "not_connected", "mode": "shared", "can_setup": True},
                )
            return rec
        raise ServiceError("invalid_mode", f"Unsupported mode: {mode}")

    async def set_permissions(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        rec = self._resolve_manager_connection(caller, mode)

        raw_chat_id = params.get("chat_id")
        chat_query = str(params.get("chat_query") or "").strip()
        target_id: int | None = None
        target_title = ""
        target_type = ""

        if isinstance(raw_chat_id, int) and not isinstance(raw_chat_id, bool):
            target_id = raw_chat_id
            existing_perm = rec.permissions.get(str(target_id))
            if existing_perm:
                target_title = existing_perm.title
                target_type = existing_perm.chat_type

        if target_id is None or not target_title:
            client = self.client_factory(rec.session_string)
            try:
                await client.connect()
                dialogs = await client.list_dialogs(limit=200)
            except SessionRevokedError as exc:
                raise ServiceError(
                    "session_revoked",
                    "Telegram session is revoked. Please reconnect.",
                    details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode, "can_setup": True},
                ) from exc
            finally:
                await client.disconnect()

            if target_id is not None:
                match = next((d for d in dialogs if d.id == target_id), None)
                if match is None:
                    raise ServiceError("chat_not_found", "Chat not found in this Telegram account.")
                target_title = match.title
                target_type = match.chat_type
            else:
                if not chat_query:
                    raise ServiceError("chat_required", "Specify chat_id or chat_query.")
                q = chat_query.lower()
                matches = [d for d in dialogs if q in d.title.lower() or (d.username and q in d.username.lower())]
                if not matches:
                    raise ServiceError("chat_not_found", "No matching chat found in this Telegram account.")
                if len(matches) > 1:
                    exact = [d for d in matches if d.title.lower() == q]
                    if len(exact) == 1:
                        matches = exact
                    else:
                        return {
                            "needs_disambiguation": True,
                            "candidates": [{"chat_id": d.id, "title": d.title, "chat_type": d.chat_type} for d in matches[:10]],
                        }
                target_id = matches[0].id
                target_title = matches[0].title
                target_type = matches[0].chat_type

        new_perms = apply_chat_permissions(rec, target_id, params, target_title, target_type)
        rec.version += 1
        rec.updated_at = int(self.clock())
        self.store.save(rec)

        self.audit.record(
            actor_user_id=uid,
            mode=mode,
            connection_id=rec.connection_id,
            action="set_permissions",
            chat_id=target_id,
            outcome="ok",
        )
        return {
            "applied": True,
            "mode": mode,
            "chat_id": target_id,
            "chat_title": new_perms.title,
            "permissions": new_perms.to_dict(),
            "connection_version": rec.version,
        }
