"""Direct write actions and digest source bundle (Stage 4 — simplified per owner decision)."""
from __future__ import annotations

import base64
import binascii
import tempfile
from pathlib import Path
from typing import Any

from .audit import AuditLogger
from .client_adapter import ClientFactory, SessionRevokedError
from .crypto_store import EncryptedConnectionStore
from .models import ConnectionRecord, IntegrationMode, ServiceError, TrustedCaller
from .operations_read import DEFAULT_MAX_DOWNLOAD_BYTES, ReadOperations, _safe_filename

WRITE_ACTIONS = frozenset({
    "send_message",
    "edit_message",
    "forward_message",
    "click_button",
    "mark_reactions_read",
    "delete_messages",
})
MAX_ALBUM = 10  # Telegram groups at most ten media into one album
MAX_DELETE = 100


class WriteOperations:
    """Executes write operations enforcing owner-only DM in personal mode, write rights, and needs_setup refusals."""

    def __init__(
        self,
        *,
        store: EncryptedConnectionStore,
        audit: AuditLogger,
        client_factory: ClientFactory,
        reader: ReadOperations,
    ):
        self.store = store
        self.audit = audit
        self.client_factory = client_factory
        self.reader = reader

    def _resolve_connection(self, caller: TrustedCaller, mode: IntegrationMode) -> ConnectionRecord:
        uid = caller.require_user()
        if mode == "personal":
            if caller.chat_kind == "group":
                raise ServiceError(
                    "personal_dm_only",
                    "Personal Telegram sending is coordinated and executed only in your private chat with the bot.",
                    details={"needs_setup": True, "setup_reason": "personal_dm_only", "mode": "personal", "can_setup": True},
                )
            rec = self.store.load("personal", uid)
            if rec is None or rec.owner_user_id != uid:
                raise ServiceError(
                    "not_connected",
                    "Personal Telegram account is not connected.",
                    details={
                        "needs_setup": True,
                        "setup_reason": "not_connected",
                        "mode": "personal",
                        "can_setup": True,
                    },
                )
            return rec
        if mode == "shared":
            rec = self.store.load("shared")
            if rec is None:
                raise ServiceError(
                    "not_connected",
                    "Shared Telegram account is not connected.",
                    details={
                        "needs_setup": True,
                        "setup_reason": "not_connected",
                        "mode": "shared",
                        "can_setup": caller.is_admin,
                    },
                )
            return rec
        raise ServiceError("invalid_mode", f"Unsupported mode: {mode}")

    def _check_write_permissions(
        self,
        caller: TrustedCaller,
        rec: ConnectionRecord,
        *,
        mode: IntegrationMode,
        action_kind: str,
        target_chat_id: int,
        source_chat_id: int | None,
    ) -> None:
        can_setup = mode == "personal" or caller.is_admin
        if not rec.get_chat_permissions(target_chat_id).allows("write"):
            raise ServiceError(
                "chat_write_denied",
                "Write permission is not enabled for this chat.",
                details={
                    "needs_setup": True,
                    "setup_reason": "missing_permission",
                    "missing_permission": "write",
                    "mode": mode,
                    "can_setup": can_setup,
                },
            )
        if action_kind == "forward_message":
            if source_chat_id is None or not isinstance(source_chat_id, int) or isinstance(source_chat_id, bool):
                raise ServiceError("invalid_source_chat", "Forwarding requires a valid source_chat_id.")
            if not rec.get_chat_permissions(source_chat_id).allows("read"):
                raise ServiceError(
                    "source_read_denied",
                    "Read permission is required on the source chat to forward.",
                    details={
                        "needs_setup": True,
                        "setup_reason": "missing_permission",
                        "missing_permission": "read",
                        "mode": mode,
                        "can_setup": can_setup,
                    },
                )

    async def _materialize_attachment(self, client: Any, directory: Path, payload: Any, source: Any) -> Path:
        limit = DEFAULT_MAX_DOWNLOAD_BYTES
        if source is not None:
            chat, mid = source["chat_id"], source["message_id"]
            messages = await client.iter_messages(chat, ids=[mid], limit=1)
            if not messages or messages[0].attachment is None:
                raise ServiceError("attachment_not_found", "Message has no downloadable attachment.")
            attachment = messages[0].attachment
            if attachment.size_bytes > limit:
                raise ServiceError("file_too_large", "Attachment exceeds the maximum size.")
            try:
                dest = directory / _safe_filename(attachment.filename, "attachment.bin")
                saved = await client.download_media(chat, mid, dest, limit)
                if saved.resolve().parent != directory or not saved.is_file() or saved.stat().st_size > limit:
                    raise ValueError("Invalid downloaded attachment.")
                return saved
            except (ValueError, FileNotFoundError) as exc:
                raise ServiceError("attachment_unavailable", "The source attachment could not be downloaded.") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), str):
            raise ServiceError("invalid_attachment", "Expected a validated attachment from BB.")
        data = payload["data"]
        if len(data) > ((limit + 2) // 3) * 4:
            raise ServiceError("file_too_large", "Attachment exceeds the maximum size.")
        try:
            content = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ServiceError("invalid_attachment", "Invalid attachment data.") from exc
        if len(content) > limit:
            raise ServiceError("file_too_large", "Attachment exceeds the maximum size.")
        path = directory / _safe_filename(str(payload.get("name") or ""), "attachment.bin")
        path.write_bytes(content)
        return path

    async def reactions_cleanup(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        """Count or clear unread reactions and mentions over the whole account (see reactions_cleanup.py)."""
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        rec = self._resolve_connection(caller, mode)
        if not rec.all_chats:
            raise ServiceError("all_chats_required",
                               "Account-wide clean-up needs a connection open to every chat of the account.")
        run = str(params.get("run") or "audit")
        kinds = params.get("kinds") if isinstance(params.get("kinds"), list) else None
        peer = params.get("peer")
        min_age = params.get("min_age_minutes", 60)
        if run not in ("audit", "auto", "clear-all") or (peer is not None and type(peer) is not int) \
                or type(min_age) is not int or min_age < 0:
            raise ServiceError("invalid_params", "run is audit|auto|clear-all; peer and min_age_minutes are integers.")
        from . import reactions_cleanup

        client = self.client_factory(rec.session_string)
        try:
            await client.connect()
            # The account's shared dialog list (search and unknown chats use it too): no extra full load per run.
            listing = getattr(client, "dialog_list", None)
            dialogs = (await listing()).raw if listing is not None else None
            report = await reactions_cleanup.cleanup(
                client.raw_client(), mode=run, kinds=kinds, min_age_minutes=min_age, dialogs=dialogs,
                dry_run=bool(params.get("dry_run")), peer=peer, verbose=bool(params.get("verbose")))
        except SessionRevokedError as exc:
            raise ServiceError("session_revoked", "Telegram session is revoked.",
                               details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode}) from exc
        finally:
            await client.disconnect()
        self.audit.record(actor_user_id=uid, mode=mode, connection_id=rec.connection_id,
                          action=f"reactions_cleanup:{run}", outcome="ok")
        return report

    async def raw_call(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        """Any Telegram method by name over the owner's own connection (rules in raw_call.py)."""
        uid = caller.require_user()
        if params.get("mode", "personal") != "personal" or not caller.is_owner or caller.chat_kind != "owner":
            raise ServiceError("raw_call_owner_only",
                               "raw_call works only for the owner's own Telegram, from the owner's private conversation.")
        method = params.get("method")
        call_params = params.get("params") or {}
        if not isinstance(method, str) or not isinstance(call_params, dict):
            raise ServiceError("invalid_params", "raw_call takes method (text) and params (object).")
        rec = self._resolve_connection(caller, "personal")
        from . import raw_call

        client = self.client_factory(rec.session_string)
        if not callable(getattr(client, "raw_client", None)) or not callable(getattr(client, "resolve_entity", None)):
            raise ServiceError("raw_call_unavailable", "This connection has no direct Telegram access.")
        try:
            await client.connect()
            # A refusal is journaled by the dispatcher (action raw_call, its code).
            name, kind, places, result = await raw_call.run(client, rec, method, call_params)
        except SessionRevokedError as exc:
            raise ServiceError("session_revoked", "Telegram session is revoked.",
                               details={"needs_setup": True, "setup_reason": "not_connected", "mode": "personal"}) from exc
        finally:
            await client.disconnect()
        # Metadata only: the method, whether it changed something and the chats it named; never the content.
        for chat in places or [None]:
            self.audit.record(actor_user_id=uid, mode="personal", connection_id=rec.connection_id,
                              action=f"raw_call:{name}", outcome="ok", chat_id=chat, reason=kind)
        return {"method": name, "kind": kind, "chats": places, "result": result}

    async def execute_write(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        """Execute a user-agreed write action (immediately or from a BB automation schedule)."""
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        action_kind = str(params.get("action_kind") or "send_message").strip()
        if action_kind not in WRITE_ACTIONS:
            raise ServiceError("invalid_write_action", f"Unsupported write action: {action_kind}")

        target_chat_id = params.get("chat_id") or params.get("target_chat_id")
        if not isinstance(target_chat_id, int) or isinstance(target_chat_id, bool):
            raise ServiceError("chat_id_required", "Explicit target chat_id is required (account-wide actions are forbidden).")

        topic_id = params.get("topic_id")
        if topic_id is not None and (not isinstance(topic_id, int) or isinstance(topic_id, bool)):
            raise ServiceError("invalid_topic_id", "topic_id must be an integer.")

        source_chat_id = params.get("source_chat_id")
        message_id = params.get("message_id")
        if action_kind in ("edit_message", "forward_message", "click_button"):
            if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id <= 0:
                raise ServiceError("message_id_required", f"{action_kind} requires a valid positive message_id.")

        rec = self._resolve_connection(caller, mode)
        self._check_write_permissions(
            caller,
            rec,
            mode=mode,
            action_kind=action_kind,
            target_chat_id=target_chat_id,
            source_chat_id=source_chat_id,
        )

        delete_ids = params.get("message_ids")
        if action_kind == "delete_messages":
            if (not isinstance(delete_ids, list) or not delete_ids or len(delete_ids) > MAX_DELETE
                    or any(type(i) is not int or i <= 0 for i in delete_ids)):
                raise ServiceError("message_ids_required", f"delete_messages requires 1–{MAX_DELETE} positive message_ids.")
            delete_ids = list(dict.fromkeys(delete_ids))

        text = str(params.get("text") or params.get("new_text") or "")
        if "file_path" in params:
            raise ServiceError("attachment_path_not_allowed", "The service does not accept file paths.")
        payload = params.get("attachment")
        source = params.get("attachment_source")
        album = params.get("attachments")
        if album is not None:
            if (action_kind != "send_message" or payload is not None or source is not None
                    or not isinstance(album, list) or not 2 <= len(album) <= MAX_ALBUM):
                raise ServiceError("invalid_attachment", f"An album is 2–{MAX_ALBUM} attachments of one send_message.")
            total = sum(len(a.get("data", "")) for a in album if isinstance(a, dict))
            if total > ((DEFAULT_MAX_DOWNLOAD_BYTES + 2) // 3) * 4:
                raise ServiceError("file_too_large", "The album exceeds the maximum size.")
        has_attachment = payload is not None or source is not None or album is not None
        if has_attachment and (action_kind not in ("send_message", "edit_message")
                               or (payload is not None and source is not None)):
            raise ServiceError("invalid_attachment", "Choose one attachment source for send_message or edit_message.")
        if has_attachment and action_kind == "edit_message" and (payload is None or params.get("voice")):
            raise ServiceError("invalid_attachment",
                               "edit_message replaces a file with one given file, not with another message's and not with a voice.")
        if source is not None:
            if not isinstance(source, dict):
                raise ServiceError("invalid_attachment", "Expected a source chat and message.")
            chat, mid = source.get("chat_id"), source.get("message_id")
            if type(chat) is not int or type(mid) is not int or mid <= 0:
                raise ServiceError("invalid_attachment", "Expected a source chat and message.")
            self.reader._require_chat_permission(caller, mode, chat, "download")

        if action_kind == "send_message" and not text.strip() and not has_attachment:
            raise ServiceError("empty_message", "Message text or attachment is required.")
        if action_kind == "edit_message" and not text.strip() and not params.get("no_preview") and not has_attachment:
            # Without new text an edit turns the link preview off or replaces the file; the text and its formatting stay.
            raise ServiceError("empty_message", "New message text is required for edit_message.")

        client = self.client_factory(rec.session_string)
        result_meta: dict[str, Any] = {}
        try:
            await client.connect()
            if action_kind == "send_message":
                async def send(file: Path | None = None, files: list[Path] | None = None) -> int:
                    extra: dict[str, Any] = {}
                    if files:
                        extra["album"] = files
                    if params.get("no_preview"):
                        extra["no_preview"] = True
                    return await client.send_message(
                        target_chat_id, text=text, topic_id=topic_id, file_path=file,
                        voice=bool(params.get("voice", False)), as_media=bool(params.get("as_media", False)),
                        **extra,
                    )

                if album is not None:
                    with tempfile.TemporaryDirectory(prefix="vallis-tg-send-") as temporary:
                        files = []
                        for index, item in enumerate(album):
                            folder = Path(temporary).resolve() / str(index)
                            folder.mkdir()
                            files.append(await self._materialize_attachment(client, folder, item, None))
                        mid = await send(files=files)
                elif has_attachment:
                    with tempfile.TemporaryDirectory(prefix="vallis-tg-send-") as temporary:
                        file = await self._materialize_attachment(client, Path(temporary).resolve(), payload, source)
                        mid = await send(file)
                else:
                    mid = await send()
                result_meta["message_id"] = mid
            elif action_kind == "edit_message":
                assert isinstance(message_id, int)
                no_preview = bool(params.get("no_preview", False))
                text = text if text.strip() else ""     # blank is no new text
                if has_attachment:
                    # Checked here, before the upload: in private chats an id runs across the whole account (С140).
                    found = [m for m in await client.iter_messages(target_chat_id, ids=[message_id], limit=1) if m is not None]
                    if not found:
                        raise ServiceError("message_not_found", "There is no such message in this chat.")
                    if found[0].sender_id != rec.telegram_user_id:
                        raise ServiceError("not_own_message", "Only messages the account sent as itself can get another file "
                                           "(a channel post is signed by the channel); nothing was changed.")
                    with tempfile.TemporaryDirectory(prefix="vallis-tg-send-") as temporary:
                        path = await self._materialize_attachment(client, Path(temporary).resolve(), payload, None)
                        await client.edit_message(target_chat_id, message_id, text, no_preview=no_preview,
                                                  file_path=path, as_media=bool(params.get("as_media", False)))
                    result_meta["file_replaced"] = True
                else:
                    await client.edit_message(target_chat_id, message_id, text, no_preview=no_preview)
                result_meta["edited_message_id"] = message_id
            elif action_kind == "forward_message":
                assert isinstance(source_chat_id, int) and isinstance(message_id, int)
                mid = await client.forward_message(
                    source_chat_id,
                    message_id,
                    target_chat_id,
                    target_topic_id=topic_id,
                )
                result_meta["message_id"] = mid
            elif action_kind == "click_button":
                assert isinstance(message_id, int)
                btn_text = str(params["button_text"]) if params.get("button_text") is not None else None
                btn_idx = int(params["button_index"]) if isinstance(params.get("button_index"), int) else None
                result_meta["button_response"] = await client.click_button(
                    target_chat_id,
                    message_id,
                    text=btn_text,
                    index=btn_idx,
                )
            elif action_kind == "mark_reactions_read":
                kinds = list(params["kinds"]) if isinstance(params.get("kinds"), list) else None
                await client.mark_reactions_read(target_chat_id, topic_id=topic_id, kinds=kinds)
                result_meta["marked_read"] = True
            elif action_kind == "delete_messages":
                assert isinstance(delete_ids, list)
                # Only the account's own messages: someone else's words are not ours to take back.
                found = await client.iter_messages(target_chat_id, ids=delete_ids, limit=len(delete_ids))
                # In private chats and basic groups message ids run across the whole account: an id from another
                # chat would delete there. Every id must be found in this very chat (С140).
                present = {m.id for m in found if m is not None}
                not_found = [i for i in delete_ids if i not in present]
                not_own = [m.id for m in found if m is not None and m.sender_id != rec.telegram_user_id]
                # Every answer names each id: deleted / not found in this chat / not the account's own.
                if not_found or not_own:
                    details = {"deleted_ids": [], "not_found_ids": not_found, "not_own_ids": not_own}
                    if not_found:
                        raise ServiceError("message_not_in_chat",
                                           "Some messages are not in this chat; nothing was deleted.", details=details)
                    raise ServiceError("not_own_message",
                                       "Only the account's own messages can be deleted; nothing was deleted.",
                                       details=details)
                count = await client.delete_messages(target_chat_id, delete_ids)
                left: set[int] = set()
                if count != len(delete_ids):
                    # Telegram took fewer than asked: look again which of them are still there.
                    again = await client.iter_messages(target_chat_id, ids=delete_ids, limit=len(delete_ids))
                    left = {m.id for m in again if m is not None}
                result_meta["deleted"] = len(delete_ids) - len(left)
                result_meta["deleted_ids"] = [i for i in delete_ids if i not in left]
                result_meta["not_found_ids"] = []
                result_meta["not_own_ids"] = []
                if left:
                    result_meta["not_deleted_ids"] = [i for i in delete_ids if i in left]
        except SessionRevokedError as exc:
            raise ServiceError(
                "session_revoked",
                "Telegram session is revoked.",
                details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode, "can_setup": mode == "personal" or caller.is_admin},
            ) from exc
        finally:
            await client.disconnect()

        self.audit.record(
            actor_user_id=uid,
            mode=mode,
            connection_id=rec.connection_id,
            action=f"write:{action_kind}",
            chat_id=target_chat_id,
            topic_id=topic_id,
            outcome="ok",
        )
        return {
            "sent": True,
            "mode": mode,
            "action_kind": action_kind,
            "chat_id": target_chat_id,
            **result_meta,
        }

    async def prepare_digest(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        """Collect permitted messages with source links so the employee's agent itself writes the digest."""
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        chat_id = params.get("chat_id")
        topic_id = params.get("topic_id")
        since_iso = params.get("since")
        until_iso = params.get("until")
        limit = max(1, min(int(params.get("limit", 150)), 200))

        if chat_id is not None:
            data = await self.reader.dump_messages(caller, {
                "mode": mode,
                "chat_id": chat_id,
                "topic_id": topic_id,
                "since": since_iso,
                "until": until_iso,
                "limit": limit,
            })
            chats = [{
                "chat_id": chat_id,
                "chat_title": data["chat_title"],
                "messages": data["messages"],
            }]
        else:
            listed = await self.reader.list_chats(caller, {"mode": mode})
            chats = []
            for item in listed["chats"]:
                if not item["read"]:
                    continue
                data = await self.reader.dump_messages(caller, {
                    "mode": mode,
                    "chat_id": item["chat_id"],
                    "since": since_iso,
                    "until": until_iso,
                    "limit": limit,
                })
                chats.append({
                    "chat_id": item["chat_id"],
                    "chat_title": item["title"],
                    "messages": data["messages"],
                })

        self.audit.record(
            actor_user_id=uid,
            mode=mode,
            action="prepare_digest",
            chat_id=chat_id if isinstance(chat_id, int) else None,
            outcome="ok",
        )
        return {
            "mode": mode,
            "since": since_iso,
            "until": until_iso,
            "topic_id": topic_id,
            "chats": chats,
            "total_messages": sum(len(c["messages"]) for c in chats),
        }
