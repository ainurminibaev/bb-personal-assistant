"""Read, search, topic, export, media-download, and unread-reaction operations (Stage 3)."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Iterable

from .audit import AuditLogger
from .client_adapter import ClientFactory, SessionRevokedError, TgMessage
from .crypto_store import EncryptedConnectionStore
from .models import ConnectionRecord, IntegrationMode, ServiceError, TrustedCaller

OWN_GROUP_TTL = 600     # seconds a confirmed «only the owner and bots» is trusted
OWN_GROUP_MEMBERS = 20  # members asked for; a bigger group is not the owner's own

DEFAULT_MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024  # 20 MiB
MAX_LIMIT = 200
DIALOGS_TTL = 120.0  # an all-chats connection lists Telegram dialogs at most once in this many seconds
SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9а-яА-ЯёЁ._-]+")


def _safe_filename(name: str, fallback: str) -> str:
    cleaned = SAFE_FILENAME_RE.sub("_", Path(name or "").name).strip("._")
    return (cleaned or fallback)[:120]


def names_in(messages: Iterable[TgMessage], chat_id: int, chat_title: str = "") -> dict[int, str]:
    """Names of the people seen in these messages; the other side of a private chat is the chat itself. Telegram is not asked."""
    names = {m.sender_id: m.sender_name for m in messages if m.sender_id is not None and m.sender_name}
    if chat_id > 0 and chat_title:
        names.setdefault(chat_id, chat_title)
    return names


def reactions_on(m: TgMessage, own_id: int, names: dict[int, str]) -> list[dict[str, Any]]:
    """Reactions of other people under a message of the connected account: what a subscription (С29) takes for «seen»."""
    if m.sender_id != own_id:
        return []
    return [{"message_id": m.id, "by_id": r.by_id, "by": names.get(r.by_id) or names.get(m.chat_id, ""), "sign": r.sign, "date": r.date_iso}
            for r in m.reacted if not r.own and r.by_id != own_id]


def _serialize_message(m: TgMessage, own_id: int | None = None, names: dict[int, str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": m.id,
        "chat_id": m.chat_id,
        "date": m.date_iso,
        "sender_id": m.sender_id,
        "sender_name": m.sender_name,
        "text": m.text,
        "url": m.url,
    }
    if own_id is not None:
        # Written from the connected account itself: a subscription to a person's answer (С29) skips these.
        out["own"] = m.sender_id is not None and m.sender_id == own_id
    if m.topic_id is not None:
        out["topic_id"] = m.topic_id
    if m.reply_to_id is not None:
        out["reply_to_id"] = m.reply_to_id
    if m.quote_text:
        # С148: signed, so that the original author's words are not taken for the sender's answer.
        out["reply_quote"] = {"text": m.quote_text, "whose": "words of the original message being replied to, not of sender_name"}
        if m.quote_other_chat:
            out["reply_quote"]["other_chat"] = True
    if m.buttons:
        out["buttons"] = list(m.buttons)
    if m.reactions:
        out["reactions"] = list(m.reactions)
    if own_id is not None and names is not None and (who := reactions_on(m, own_id, names)):
        out["reacted"] = who
    if m.grouped_id is not None:
        out["grouped_id"] = m.grouped_id
    if m.attachment is not None:
        out["attachment"] = {
            "filename": m.attachment.filename,
            "size_bytes": m.attachment.size_bytes,
            "mime_type": m.attachment.mime_type,
        }
        if m.attachment.kind:
            out["attachment"]["kind"] = m.attachment.kind
        if m.attachment.duration is not None:
            out["attachment"]["duration"] = m.attachment.duration
    return out


class ReadOperations:
    """Enforces default-deny per-chat permissions, caller isolation, and needs_setup refusals."""

    def __init__(
        self,
        *,
        store: EncryptedConnectionStore,
        audit: AuditLogger,
        client_factory: ClientFactory,
        download_root: Path,
        max_download_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    ):
        self.store = store
        self.audit = audit
        self.client_factory = client_factory
        self.download_root = Path(download_root).resolve()
        self.max_download_bytes = max_download_bytes
        self._dialogs: dict[str, tuple[float, list[Any]]] = {}
        self._own_groups: dict[tuple[int, int], tuple[float, bool]] = {}

    async def owners_own_group(self, caller: TrustedCaller) -> bool:
        """The owner's own group (only he and bots: his forum of topics) is his conversation for reading (С29, 21.12).

        Checked with his own account: one request for the members, remembered for OWN_GROUP_TTL (a «no» for a minute).
        A group with anybody else in it stays a group: personal chats are not read there.
        """
        uid = caller.telegram_user_id
        if caller.chat_kind != "group" or not caller.is_owner or not caller.has_bot_access or not uid or caller.chat_id >= 0:
            return False
        key, now = (uid, caller.chat_id), time.monotonic()
        hit = self._own_groups.get(key)
        if hit and now - hit[0] < (OWN_GROUP_TTL if hit[1] else 60):
            return hit[1]
        rec = self.store.load("personal", uid)
        if rec is None or rec.owner_user_id != uid:
            return False
        client = self.client_factory(rec.session_string)
        try:
            await client.connect()
            total, members = await client.chat_people(caller.chat_id, OWN_GROUP_MEMBERS)
        except Exception:
            return False  # not checked (FLOOD_WAIT, no access): the group is not promoted, the usual refusal follows
        finally:
            await client.disconnect()
        own = (total == len(members) and any(i == uid for i, _ in members)
               and all(i == uid or bot for i, bot in members))
        self._own_groups[key] = (now, own)
        if own:
            self.audit.record(actor_user_id=uid, mode="personal", connection_id=rec.connection_id,
                              action="owner_group", chat_id=caller.chat_id, outcome="ok")
        return own

    def _resolve_readable_connection(self, caller: TrustedCaller, mode: IntegrationMode) -> ConnectionRecord:
        uid = caller.require_user()
        if mode == "personal":
            if caller.chat_kind == "group":
                raise ServiceError(
                    "personal_dm_only",
                    "Personal Telegram chats cannot be read inside a group conversation.",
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

    def _require_chat_permission(
        self,
        caller: TrustedCaller,
        mode: IntegrationMode,
        chat_id: int,
        flag: str,
    ) -> ConnectionRecord:
        if not isinstance(chat_id, int) or isinstance(chat_id, bool):
            raise ServiceError("invalid_chat_id", "Valid integer chat_id is required.")
        rec = self._resolve_readable_connection(caller, mode)
        perms = rec.get_chat_permissions(chat_id)
        if flag == "download":
            allowed = perms.allows("read") and perms.allows("download")
            missing = "read" if not perms.allows("read") else "download"
        else:
            allowed = perms.allows(flag)  # type: ignore[arg-type]
            missing = flag
        if not allowed:
            raise ServiceError(
                "chat_access_denied",
                "Access to this chat is not enabled.",
                details={
                    "needs_setup": True,
                    "setup_reason": "missing_permission",
                    "missing_permission": missing,
                    "mode": mode,
                    "can_setup": mode == "personal" or caller.is_admin,
                },
            )
        return rec

    async def list_chats(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        rec = self._resolve_readable_connection(caller, mode)
        query = str(params.get("query") or "").strip().lower()
        if rec.all_chats:
            chats = await self._all_chats(caller, mode, rec, query, params)
            self.audit.record(actor_user_id=uid, mode=mode, connection_id=rec.connection_id, action="list_chats", outcome="ok")
            return {"mode": mode, "chats": chats, "all_chats": True}
        chats = []
        for cid_str, perms in sorted(rec.permissions.items()):
            if not (perms.read or perms.write or perms.download):
                continue
            if query and query not in perms.title.lower():
                continue
            chats.append({
                "chat_id": int(cid_str),
                "title": perms.title,
                "chat_type": perms.chat_type,
                "read": perms.read,
                "write": perms.write,
                "download": perms.download,
            })
        self.audit.record(actor_user_id=uid, mode=mode, connection_id=rec.connection_id, action="list_chats", outcome="ok")
        return {"mode": mode, "chats": chats}

    async def _all_chats(
        self, caller: TrustedCaller, mode: IntegrationMode, rec: ConnectionRecord, query: str, params: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Every dialog of the account (newest first), with the permissions that apply to it."""
        limit = max(1, min(int(params.get("limit", MAX_LIMIT)), 500))
        cached = self._dialogs.get(rec.connection_id)
        if cached and time.monotonic() - cached[0] < DIALOGS_TTL and len(cached[1]) >= limit:
            dialogs = cached[1]
        else:
            client = self.client_factory(rec.session_string)
            try:
                await client.connect()
                dialogs = await client.list_dialogs(limit=max(limit, MAX_LIMIT))
            except SessionRevokedError as exc:
                raise ServiceError(
                    "session_revoked", "Telegram session is revoked.",
                    details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode,
                             "can_setup": mode == "personal" or caller.is_admin},
                ) from exc
            finally:
                await client.disconnect()
            self._dialogs[rec.connection_id] = (time.monotonic(), dialogs)
        chats = []
        for d in dialogs:
            if query and query not in d.title.lower() and query.lstrip("@") != (d.username or "").lower():
                continue
            perms = rec.get_chat_permissions(d.id)
            chats.append({
                "chat_id": d.id,
                "title": d.title,
                "chat_type": d.chat_type,
                "username": d.username,
                "last_message_at": d.last_message_at,
                "read": perms.read,
                "write": perms.write,
                "download": perms.download,
            })
            if len(chats) >= limit:
                break
        name = query.lstrip("@")
        if not chats and re.fullmatch(r"[a-z][a-z0-9_]{3,31}", name):
            # Not among the dialogs: a public @username (a bot written to for the first time) is asked of Telegram.
            client = self.client_factory(rec.session_string)
            try:
                await client.connect()
                resolver = getattr(client, "resolve_username", None)
                found = await resolver(name) if resolver is not None else None
            finally:
                await client.disconnect()
            if found is not None:
                perms = rec.get_chat_permissions(found.id)
                chats.append({"chat_id": found.id, "title": found.title, "chat_type": found.chat_type,
                              "username": found.username, "last_message_at": "", "read": perms.read,
                              "write": perms.write, "download": perms.download})
        return chats

    async def list_topics(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        chat_id = params.get("chat_id")
        rec = self._require_chat_permission(caller, mode, chat_id, "read")
        limit = max(1, min(int(params.get("limit", 100)), 200))
        client = self.client_factory(rec.session_string)
        try:
            await client.connect()
            topics = await client.list_topics(chat_id, limit=limit)
        except SessionRevokedError as exc:
            raise ServiceError(
                "session_revoked",
                "Telegram session is revoked.",
                details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode, "can_setup": mode == "personal" or caller.is_admin},
            ) from exc
        finally:
            await client.disconnect()

        out = [{"id": t.id, "title": t.title} for t in topics]
        self.audit.record(
            actor_user_id=uid, mode=mode, connection_id=rec.connection_id, action="list_topics", chat_id=chat_id, outcome="ok"
        )
        return {"mode": mode, "chat_id": chat_id, "topics": out}

    async def read_history(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        chat_id = params.get("chat_id")
        topic_id = params.get("topic_id")
        rec = self._require_chat_permission(caller, mode, chat_id, "read")
        limit = max(1, min(int(params.get("limit", 50)), MAX_LIMIT))
        since_iso = params.get("since")
        until_iso = params.get("until")
        ids = params.get("ids") if isinstance(params.get("ids"), list) else None
        # Newer than a message (waiting for a reply) and only the account's own (the style of a chat).
        extra: dict[str, Any] = {}
        after_id = params.get("after_id")
        if after_id is not None:
            if type(after_id) is not int or after_id < 0:
                raise ServiceError("invalid_after_id", "after_id must be a non-negative integer.")
            extra["after_id"] = after_id
        before_id = params.get("before_id")
        if before_id is not None:
            if type(before_id) is not int or before_id <= 0:
                raise ServiceError("invalid_before_id", "before_id must be a positive integer.")
            extra["before_id"] = before_id  # older than this message: page back through a long chat
        if params.get("from_me"):
            extra["from_me"] = True

        client = self.client_factory(rec.session_string)
        try:
            await client.connect()
            msgs = await client.iter_messages(
                chat_id,
                limit=limit,
                topic_id=topic_id,
                since_iso=since_iso,
                until_iso=until_iso,
                ids=ids,
                **extra,
            )
        except SessionRevokedError as exc:
            raise ServiceError(
                "session_revoked",
                "Telegram session is revoked.",
                details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode, "can_setup": mode == "personal" or caller.is_admin},
            ) from exc
        finally:
            await client.disconnect()

        self.audit.record(
            actor_user_id=uid, mode=mode, connection_id=rec.connection_id,
            action="read_history", chat_id=chat_id, topic_id=topic_id, outcome="ok",
        )
        title = rec.get_chat_permissions(chat_id).title
        names = names_in(msgs, chat_id, title)
        return {
            "mode": mode,
            "chat_id": chat_id,
            "chat_title": title,
            "messages": [_serialize_message(m, rec.telegram_user_id, names) for m in msgs],
            # Own messages only: False — not all were looked through, an empty list is «не знаю», not «не писал».
            **({"complete": getattr(msgs, "complete", True)} if extra.get("from_me") else {}),
        }

    async def search_messages(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        query = str(params.get("query") or "").strip()
        if not query:
            raise ServiceError("query_required", "Search query is required.")
        limit = max(1, min(int(params.get("limit", 30)), MAX_LIMIT))
        raw_chat_id = params.get("chat_id")
        topic_id = params.get("topic_id")

        if raw_chat_id is not None:
            rec = self._require_chat_permission(caller, mode, raw_chat_id, "read")
            target_chats = [raw_chat_id]
        else:
            rec = self._resolve_readable_connection(caller, mode)
            target_chats = [int(cid) for cid, p in rec.permissions.items() if p.read]
            if not target_chats:
                return {"mode": mode, "query": query, "results": []}

        client = self.client_factory(rec.session_string)
        hits: list[dict[str, Any]] = []
        try:
            await client.connect()
            for cid in target_chats:
                remaining = limit - len(hits)
                if remaining <= 0:
                    break
                msgs = await client.iter_messages(
                    cid,
                    limit=remaining,
                    topic_id=topic_id if raw_chat_id is not None else None,
                    search=query,
                    since_iso=params.get("since"),
                    until_iso=params.get("until"),
                )
                title = rec.get_chat_permissions(cid).title
                for m in msgs:
                    item = _serialize_message(m)
                    item["chat_title"] = title
                    hits.append(item)
        except SessionRevokedError as exc:
            raise ServiceError(
                "session_revoked",
                "Telegram session is revoked.",
                details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode, "can_setup": mode == "personal" or caller.is_admin},
            ) from exc
        finally:
            await client.disconnect()

        self.audit.record(
            actor_user_id=uid, mode=mode, connection_id=rec.connection_id,
            action="search_messages", chat_id=raw_chat_id if isinstance(raw_chat_id, int) else None, outcome="ok",
        )
        return {"mode": mode, "query": query, "results": hits}

    async def dump_messages(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        """Export permitted chat messages over a period/topic."""
        res = await self.read_history(caller, {**params, "limit": min(int(params.get("limit", 200)), MAX_LIMIT)})
        res["exported_count"] = len(res["messages"])
        return res

    async def download_media(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        chat_id = params.get("chat_id")
        message_id = params.get("message_id")
        topic_id = params.get("topic_id")
        if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id <= 0:
            raise ServiceError("invalid_message_id", "Valid positive message_id is required.")

        rec = self._require_chat_permission(caller, mode, chat_id, "download")
        req_max = int(params.get("max_size_bytes", self.max_download_bytes))
        effective_max = max(1, min(req_max, self.max_download_bytes))

        conv_dir_name = _safe_filename(caller.root_thread_id or f"u_{uid}", f"u_{uid}")
        target_dir = (self.download_root / conv_dir_name).resolve()
        if self.download_root not in target_dir.parents and target_dir != self.download_root:
            raise ServiceError("unsafe_path", "Download path escapes sandbox directory.")
        target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        client = self.client_factory(rec.session_string)
        try:
            await client.connect()
            msgs = await client.iter_messages(chat_id, ids=[message_id], limit=1)
            if not msgs or msgs[0].attachment is None:
                raise ServiceError("attachment_not_found", "Message has no downloadable attachment.")
            att = msgs[0].attachment
            if att.size_bytes > effective_max:
                raise ServiceError("file_too_large", f"Attachment size {att.size_bytes} exceeds limit {effective_max}.")
            fname = _safe_filename(att.filename, f"msg_{message_id}.bin")
            dest = (target_dir / f"{message_id}_{fname}").resolve()
            if target_dir not in dest.parents:
                raise ServiceError("unsafe_path", "Filename escapes target directory.")
            saved_path = await client.download_media(chat_id, message_id, dest, effective_max)
        except SessionRevokedError as exc:
            raise ServiceError(
                "session_revoked",
                "Telegram session is revoked.",
                details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode, "can_setup": mode == "personal" or caller.is_admin},
            ) from exc
        except ValueError as exc:
            raise ServiceError("file_too_large", str(exc)) from exc
        except FileNotFoundError as exc:
            raise ServiceError("attachment_not_found", str(exc)) from exc
        finally:
            await client.disconnect()

        self.audit.record(
            actor_user_id=uid, mode=mode, connection_id=rec.connection_id,
            action="download_media", chat_id=chat_id, outcome="ok",
        )
        return {
            "mode": mode,
            "chat_id": chat_id,
            "message_id": message_id,
            "path": str(saved_path),
            "size_bytes": saved_path.stat().st_size if saved_path.exists() else 0,
        }

    async def reactions_check(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        """Count unread reactions & mentions in read-permitted chats (dry-run only)."""
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        raw_chat_id = params.get("chat_id")
        topic_id = params.get("topic_id")

        if raw_chat_id is not None:
            rec = self._require_chat_permission(caller, mode, raw_chat_id, "read")
            target_chats = [raw_chat_id]
        else:
            rec = self._resolve_readable_connection(caller, mode)
            target_chats = [int(cid) for cid, p in rec.permissions.items() if p.read]

        client = self.client_factory(rec.session_string)
        counts: list[dict[str, Any]] = []
        try:
            await client.connect()
            for cid in target_chats:
                stats = await client.get_unread_reactions(cid, topic_id=topic_id if raw_chat_id is not None else None)
                counts.append({
                    "chat_id": cid,
                    "title": rec.get_chat_permissions(cid).title,
                    "unread_reactions": stats.get("unread_reactions", 0),
                    "unread_mentions": stats.get("unread_mentions", 0),
                })
        except SessionRevokedError as exc:
            raise ServiceError(
                "session_revoked",
                "Telegram session is revoked.",
                details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode, "can_setup": mode == "personal" or caller.is_admin},
            ) from exc
        finally:
            await client.disconnect()

        self.audit.record(
            actor_user_id=uid, mode=mode, connection_id=rec.connection_id, action="reactions_check", outcome="ok"
        )
        return {"mode": mode, "dry_run": True, "chats": counts}
