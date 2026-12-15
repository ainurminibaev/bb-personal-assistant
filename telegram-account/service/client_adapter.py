"""Abstract Telegram client protocol and lazy Telethon adapter for production use."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol


@dataclass(frozen=True)
class TgUser:
    id: int
    first_name: str = ""
    last_name: str = ""
    username: str = ""


@dataclass(frozen=True)
class TgDialog:
    id: int
    title: str
    chat_type: str  # "private" | "group" | "supergroup" | "channel" | "forum" | "bot"
    username: str = ""
    last_message_at: str = ""


@dataclass(frozen=True)
class TgTopic:
    id: int
    title: str


@dataclass(frozen=True)
class TgAttachment:
    filename: str
    size_bytes: int
    mime_type: str = "application/octet-stream"


@dataclass(frozen=True)
class TgMessage:
    id: int
    chat_id: int
    date_iso: str
    sender_id: int | None
    sender_name: str
    text: str
    topic_id: int | None = None
    attachment: TgAttachment | None = None
    url: str = ""
    buttons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TgQrLoginHandle:
    url: str
    expires_at: float  # Telegram token expiry, Unix seconds
    wait: Callable[[float], Awaitable[TgUser]]


class PasswordNeededError(Exception):
    """Raised when Telegram account requires a 2FA cloud password."""


class SessionRevokedError(Exception):
    """Raised when Telegram reports the session is no longer valid."""


class InvalidPasswordError(Exception):
    """Raised when Telegram rejects the supplied 2FA password."""


class TelegramClientProtocol(Protocol):
    """Minimal async MTProto interface implemented by TelethonAdapter and FakeTelegramClient."""

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def get_me(self) -> TgUser | None: ...
    async def log_out(self) -> bool: ...
    def export_session(self) -> str: ...
    async def qr_login(self) -> TgQrLoginHandle: ...
    async def sign_in_password(self, password: str) -> TgUser: ...
    async def list_dialogs(self, limit: int | None = 200) -> list[TgDialog]: ...
    async def list_topics(self, chat_id: int, limit: int = 100) -> list[TgTopic]: ...
    async def iter_messages(
        self,
        chat_id: int,
        *,
        limit: int = 50,
        topic_id: int | None = None,
        search: str | None = None,
        since_iso: str | None = None,
        until_iso: str | None = None,
        ids: list[int] | None = None,
    ) -> list[TgMessage]: ...
    async def download_media(self, chat_id: int, message_id: int, dest_path: Path, max_size_bytes: int) -> Path: ...
    async def send_message(
        self,
        chat_id: int,
        *,
        text: str = "",
        topic_id: int | None = None,
        file_path: Path | None = None,
        voice: bool = False,
        as_media: bool = False,
        idempotency_key: int | None = None,
    ) -> int: ...
    async def edit_message(self, chat_id: int, message_id: int, new_text: str, *, no_preview: bool = False) -> bool: ...
    async def forward_message(
        self,
        source_chat_id: int,
        message_id: int,
        target_chat_id: int,
        *,
        target_topic_id: int | None = None,
        idempotency_key: int | None = None,
    ) -> int: ...
    async def click_button(self, chat_id: int, message_id: int, *, text: str | None = None, index: int | None = None) -> str: ...
    async def get_unread_reactions(self, chat_id: int, *, topic_id: int | None = None) -> dict[str, int]: ...
    async def mark_reactions_read(self, chat_id: int, *, topic_id: int | None = None, kinds: list[str] | None = None) -> bool: ...


ClientFactory = Callable[[str], TelegramClientProtocol]


class TelethonAdapter:
    """Production adapter wrapping telethon.TelegramClient (imported lazily)."""

    def __init__(self, api_id: int, api_hash: str, session_string: str = ""):
        from telethon import TelegramClient  # type: ignore[import-not-found]
        from telethon.sessions import StringSession  # type: ignore[import-not-found]

        self._client = TelegramClient(
            StringSession(session_string),
            api_id,
            api_hash,
            device_model="Vallis Telegram Integration",
        )

    async def connect(self) -> None:
        await self._client.connect()

    async def disconnect(self) -> None:
        await self._client.disconnect()

    async def get_me(self) -> TgUser | None:
        from telethon.errors import AuthKeyUnregisteredError, SessionRevokedError as TelethonRevoked  # type: ignore[import-not-found]

        try:
            me = await self._client.get_me()
        except (AuthKeyUnregisteredError, TelethonRevoked) as exc:
            raise SessionRevokedError("Session revoked by Telegram.") from exc
        if me is None:
            return None
        return TgUser(
            id=int(me.id),
            first_name=getattr(me, "first_name", "") or "",
            last_name=getattr(me, "last_name", "") or "",
            username=getattr(me, "username", "") or "",
        )

    async def log_out(self) -> bool:
        return bool(await self._client.log_out())

    def export_session(self) -> str:
        return str(self._client.session.save())

    async def qr_login(self) -> TgQrLoginHandle:
        from telethon.errors import SessionPasswordNeededError  # type: ignore[import-not-found]

        qr = await self._client.qr_login()

        async def _wait(timeout: float) -> TgUser:
            try:
                user = await qr.wait(timeout=timeout)
            except SessionPasswordNeededError as exc:
                raise PasswordNeededError("2FA password required.") from exc
            return TgUser(
                id=int(user.id),
                first_name=getattr(user, "first_name", "") or "",
                last_name=getattr(user, "last_name", "") or "",
                username=getattr(user, "username", "") or "",
            )

        return TgQrLoginHandle(url=qr.url, expires_at=qr.expires.timestamp(), wait=_wait)

    async def sign_in_password(self, password: str) -> TgUser:
        from telethon.errors import PasswordHashInvalidError  # type: ignore[import-not-found]

        try:
            user = await self._client.sign_in(password=password)
        except PasswordHashInvalidError as exc:
            raise InvalidPasswordError("Invalid 2FA password.") from exc
        return TgUser(
            id=int(user.id),
            first_name=getattr(user, "first_name", "") or "",
            last_name=getattr(user, "last_name", "") or "",
            username=getattr(user, "username", "") or "",
        )

    async def list_dialogs(self, limit: int | None = 200) -> list[TgDialog]:
        result: list[TgDialog] = []
        async for dialog in self._client.iter_dialogs(limit=limit):
            entity = dialog.entity
            if getattr(entity, "forum", False):
                ctype = "forum"
            elif getattr(entity, "broadcast", False):
                ctype = "channel"
            elif getattr(entity, "megagroup", False):
                ctype = "supergroup"
            elif dialog.is_group:
                ctype = "group"
            elif getattr(entity, "bot", False):
                ctype = "bot"
            else:
                ctype = "private"
            msg_date = getattr(dialog, "date", None)
            if msg_date is None:
                msg = getattr(dialog, "message", None)
                msg_date = getattr(msg, "date", None) if msg is not None else None
            last_iso = msg_date.isoformat() if msg_date is not None else ""
            result.append(TgDialog(
                id=int(dialog.id),
                title=str(dialog.name or dialog.id),
                chat_type=ctype,
                username=getattr(entity, "username", "") or "",
                last_message_at=last_iso,
            ))
        return result

    async def list_topics(self, chat_id: int, limit: int = 100) -> list[TgTopic]:
        from telethon import functions  # type: ignore[import-not-found]

        entity = await self._client.get_entity(chat_id)
        resp = await self._client(functions.channels.GetForumTopicsRequest(
            channel=entity, offset_date=0, offset_id=0, offset_topic=0, limit=limit,
        ))
        return [TgTopic(id=int(t.id), title=str(t.title)) for t in getattr(resp, "topics", [])]

    async def iter_messages(
        self,
        chat_id: int,
        *,
        limit: int = 50,
        topic_id: int | None = None,
        search: str | None = None,
        since_iso: str | None = None,
        until_iso: str | None = None,
        ids: list[int] | None = None,
    ) -> list[TgMessage]:
        import datetime as dt

        entity = await self._client.get_entity(chat_id)
        kwargs: dict[str, Any] = {"limit": limit}
        if topic_id is not None:
            kwargs["reply_to"] = topic_id
        if search:
            kwargs["search"] = search
        if ids is not None:
            kwargs["ids"] = ids
        since_dt = dt.datetime.fromisoformat(since_iso) if since_iso else None
        until_dt = dt.datetime.fromisoformat(until_iso) if until_iso else None
        if until_dt:
            kwargs["offset_date"] = until_dt
        out: list[TgMessage] = []
        async for msg in self._client.iter_messages(entity, **kwargs):
            if msg is None:
                continue
            if since_dt and msg.date and msg.date < since_dt:
                break
            att = None
            if getattr(msg, "file", None):
                att = TgAttachment(
                    filename=str(getattr(msg.file, "name", None) or f"file_{msg.id}"),
                    size_bytes=int(getattr(msg.file, "size", 0) or 0),
                    mime_type=str(getattr(msg.file, "mime_type", None) or "application/octet-stream"),
                )
            username = getattr(entity, "username", None)
            internal_id = getattr(entity, "id", abs(chat_id))
            url = f"https://t.me/{username}/{msg.id}" if username else f"https://t.me/c/{internal_id}/{msg.id}"
            out.append(TgMessage(
                id=int(msg.id),
                chat_id=chat_id,
                date_iso=msg.date.isoformat() if msg.date else "",
                sender_id=int(msg.sender_id) if getattr(msg, "sender_id", None) else None,
                sender_name=str(getattr(getattr(msg, "sender", None), "first_name", "") or ""),
                text=str(getattr(msg, "raw_text", "") or ""),
                topic_id=topic_id,
                attachment=att,
                url=url,
            ))
        return out

    async def download_media(self, chat_id: int, message_id: int, dest_path: Path, max_size_bytes: int) -> Path:
        entity = await self._client.get_entity(chat_id)
        msg = await self._client.get_messages(entity, ids=message_id)
        if not msg or not getattr(msg, "file", None):
            raise FileNotFoundError("Message has no downloadable attachment.")
        size = int(getattr(msg.file, "size", 0) or 0)
        if size > max_size_bytes:
            raise ValueError(f"Attachment size {size} exceeds limit {max_size_bytes}.")
        saved = await self._client.download_media(msg, file=str(dest_path))
        return Path(saved)

    async def send_message(
        self,
        chat_id: int,
        *,
        text: str = "",
        topic_id: int | None = None,
        file_path: Path | None = None,
        voice: bool = False,
        as_media: bool = False,
        idempotency_key: int | None = None,
    ) -> int:
        entity = await self._client.get_entity(chat_id)
        kwargs: dict[str, Any] = {}
        if topic_id is not None:
            kwargs["reply_to"] = topic_id
        if file_path is not None:
            sent = await self._client.send_file(
                entity,
                str(file_path),
                caption=text or None,
                voice_note=voice,
                force_document=not (as_media or voice),
                **kwargs,
            )
        else:
            sent = await self._client.send_message(entity, text, **kwargs)
        return int(sent.id)

    async def edit_message(self, chat_id: int, message_id: int, new_text: str, *, no_preview: bool = False) -> bool:
        entity = await self._client.get_entity(chat_id)
        await self._client.edit_message(entity, message_id, new_text, link_preview=not no_preview)
        return True

    async def forward_message(
        self,
        source_chat_id: int,
        message_id: int,
        target_chat_id: int,
        *,
        target_topic_id: int | None = None,
        idempotency_key: int | None = None,
    ) -> int:
        src = await self._client.get_entity(source_chat_id)
        dst = await self._client.get_entity(target_chat_id)
        kwargs: dict[str, Any] = {}
        if target_topic_id is not None:
            kwargs["reply_to"] = target_topic_id
        sent = await self._client.forward_messages(dst, message_id, src, **kwargs)
        msg = sent[0] if isinstance(sent, list) else sent
        return int(msg.id)

    async def click_button(self, chat_id: int, message_id: int, *, text: str | None = None, index: int | None = None) -> str:
        entity = await self._client.get_entity(chat_id)
        msg = await self._client.get_messages(entity, ids=message_id)
        if text is not None:
            res = await msg.click(text=text)
        elif index is not None:
            res = await msg.click(index)
        else:
            res = await msg.click(0)
        return str(getattr(res, "message", "") or "ok")

    async def get_unread_reactions(self, chat_id: int, *, topic_id: int | None = None) -> dict[str, int]:
        from telethon import functions  # type: ignore[import-not-found]

        entity = await self._client.get_entity(chat_id)
        reactions = await self._client(functions.messages.GetUnreadReactionsRequest(
            peer=entity, offset_id=0, add_offset=0, limit=100, max_id=0, min_id=0,
            top_msg_id=topic_id,
        ))
        mentions = await self._client(functions.messages.GetUnreadMentionsRequest(
            peer=entity, offset_id=0, add_offset=0, limit=100, max_id=0, min_id=0,
            top_msg_id=topic_id,
        ))
        return {
            "unread_reactions": len(getattr(reactions, "messages", [])),
            "unread_mentions": len(getattr(mentions, "messages", [])),
        }

    async def mark_reactions_read(self, chat_id: int, *, topic_id: int | None = None, kinds: list[str] | None = None) -> bool:
        from telethon import functions  # type: ignore[import-not-found]

        entity = await self._client.get_entity(chat_id)
        selected = set(kinds or ["reactions", "mentions"])
        if "reactions" in selected:
            await self._client(functions.messages.ReadReactionsRequest(peer=entity, top_msg_id=topic_id))
        if "mentions" in selected:
            await self._client(functions.messages.ReadMentionsRequest(peer=entity, top_msg_id=topic_id))
        return True
