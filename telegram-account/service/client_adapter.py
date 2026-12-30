"""Abstract Telegram client protocol and lazy Telethon adapter for production use."""
from __future__ import annotations

import math
import time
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
    kind: str = ""  # photo | voice | video_note | video | audio | sticker | document
    duration: int | None = None


@dataclass(frozen=True)
class TgReaction:
    """One person's reaction under a message, as Telegram names it in `recent_reactions`."""
    by_id: int
    sign: str
    date_iso: str
    own: bool = False   # put by the connected account itself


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
    reply_to_id: int | None = None
    reactions: list[str] = field(default_factory=list)
    reacted: list[TgReaction] = field(default_factory=list)   # who put them; Telegram may name only the latest ones
    grouped_id: int | None = None
    quote_text: str | None = None       # the part of the original message the sender selected to reply to
    quote_other_chat: bool = False      # that original message is in another chat


@dataclass(frozen=True)
class TgQrLoginHandle:
    url: str
    expires_at: float  # Telegram token expiry, Unix seconds
    wait: Callable[[float], Awaitable[TgUser]]


# How many messages of a private chat or a topic are looked through for the account's own ones: ten requests to Telegram.
OWN_LOOK_THROUGH = 1000


class History(list):
    """Messages of a chat, new to old. `complete` is False when own messages were sought and older ones were left unseen:
    then a missing message does not mean that there is none."""

    complete = True


class PasswordNeededError(Exception):
    """Raised when Telegram account requires a 2FA cloud password."""


class SessionRevokedError(Exception):
    """Raised when Telegram reports the session is no longer valid."""


class InvalidPasswordError(Exception):
    """Raised when Telegram rejects the supplied 2FA password."""


class FloodWait(Exception):
    """Telegram asked this account to wait (FLOOD_WAIT); nothing is sent to Telegram until it passes."""

    def __init__(self, seconds: int):
        super().__init__(f"Telegram asked to wait {seconds} s before the next request (FLOOD_WAIT).")
        self.seconds = max(1, int(seconds))


class FloodGuard:
    """One account's FLOOD_WAITs: remembered, logged once, and the limited request does not go out until it passes.

    Telethon would otherwise sleep through short waits silently and retry; here every wait is logged and the
    request fails at once, so nothing repeats while Telegram asked to wait (С29: subscriptions must never push
    the owner's account towards limits). Telegram limits one kind of request (for example the unread-mentions
    count of the hourly reactions pass); other requests of the account go on, as they did before the service.
    A wait without a named request stops every request of the account.
    """

    ALL = ""

    def __init__(self, clock: Callable[[], float] = time.time, on_wait: Callable[..., None] | None = None):
        self.until: dict[str, float] = {}
        self.clock = clock
        self.on_wait = on_wait

    def remaining(self, what: str | None = None) -> int:
        """Seconds left for this kind of request (any wait of the account when what is None)."""
        now = self.clock()
        if what is None:
            ends = list(self.until.values())
        else:
            ends = [self.until.get(what, 0.0), self.until.get(self.ALL, 0.0)]
        return max([0] + [math.ceil(end - now) for end in ends])

    def check(self, what: str | None = None) -> None:
        left = self.remaining(what) if what is not None else self.remaining(self.ALL)
        if left > 0:
            raise FloodWait(left)

    def hit(self, seconds: int, what: str | None = None) -> FloodWait:
        """what: the request Telegram limited (its type name); the journal says which one, and only it waits."""
        seconds = max(1, int(seconds))
        key = what or self.ALL
        self.until[key] = max(self.until.get(key, 0.0), self.clock() + seconds)
        if self.on_wait is not None:
            self.on_wait(seconds) if what is None else self.on_wait(seconds, what)
        return FloodWait(seconds)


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
        after_id: int | None = None,
        from_me: bool = False,
        before_id: int | None = None,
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
        no_preview: bool = False,
        album: list[Path] | None = None,
    ) -> int: ...
    async def edit_message(
        self,
        chat_id: int,
        message_id: int,
        new_text: str,
        *,
        no_preview: bool = False,
        file_path: Path | None = None,
        as_media: bool = False,
    ) -> bool: ...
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
    async def chat_people(self, chat_id: int, limit: int = 20) -> tuple[int, list[tuple[int, bool]]]: ...
    async def mark_reactions_read(self, chat_id: int, *, topic_id: int | None = None, kinds: list[str] | None = None) -> bool: ...
    async def delete_messages(self, chat_id: int, message_ids: list[int]) -> int: ...
    def on_new_message(self, callback: Callable[[TgMessage], None]) -> None: ...
    def on_reactions(self, callback: Callable[[int, int, list[str], list[TgReaction]], None]) -> None: ...


ClientFactory = Callable[[str], TelegramClientProtocol]
ENTITY_TTL = 3600.0  # seconds a chat's entity is reused before Telegram is asked again
DIALOGS_FRESH = 600.0  # one full dialog list per account serves search, unknown chats and the reactions pass
SHORT_WAIT = 60  # a FLOOD_WAIT up to this long is waited out and the request goes once more (Telethon's own default)


@dataclass
class DialogList:
    """The account's whole dialog list: Telegram limits GetDialogs hard, so it is loaded once and shared."""

    at: float
    dialogs: list[TgDialog]
    entities: dict[int, Any]
    raw: list[Any]


class _Account:
    """What outlives one connection of an account: its FLOOD_WAITs and its dialog list."""

    def __init__(self) -> None:
        self.guard = FloodGuard()
        self.dialogs: DialogList | None = None
        self.loading: Any = None  # asyncio.Lock, made inside the running loop


_ACCOUNTS: dict[str, _Account] = {}


def _account(session_string: str) -> _Account:
    import hashlib

    key = hashlib.sha256(session_string.encode()).hexdigest()[:24]
    return _ACCOUNTS.setdefault(key, _Account())


class TelethonAdapter:
    """Production adapter wrapping telethon.TelegramClient (imported lazily)."""

    def __init__(self, api_id: int, api_hash: str, session_string: str = "", *, on_flood: Callable[[int], None] | None = None):
        from telethon.sessions import StringSession  # type: ignore[import-not-found]

        self._account = _account(session_string)
        self.flood_guard = self._account.guard
        if on_flood is not None:
            self.flood_guard.on_wait = on_flood
        self._client = _guarded_client_class()(
            StringSession(session_string),
            api_id,
            api_hash,
            device_model="Vallis Telegram Integration",
            flood_sleep_threshold=0,
        )
        self._client.flood_guard = self.flood_guard
        self._entities: dict[int, tuple[float, Any]] = {}

    def raw_client(self) -> Any:
        """The Telethon client itself, for account-wide maintenance kept inside the service (reactions_cleanup)."""
        return self._client

    async def _entity(self, chat_id: int) -> Any:
        """The chat's entity, asked of Telegram once per ENTITY_TTL: every read used to cost a second request (С29)."""
        cached = self._entities.get(chat_id)
        if cached and time.monotonic() - cached[0] < ENTITY_TTL:
            return cached[1]
        try:
            entity = await self._client.get_entity(chat_id)
        except ValueError:
            # A session without its entity cache (a fresh start, a moved-in session) knows a chat only by id;
            # Telegram needs its access hash. The account's shared dialog list has it (loaded at most every
            # DIALOGS_FRESH; an older list is used while Telegram asks to wait).
            listed = await self.dialog_list()
            entity = listed.entities.get(int(chat_id))
            if entity is None:
                raise
        self._entities[chat_id] = (time.monotonic(), entity)
        return entity

    async def dialog_list(self, max_age: float = DIALOGS_FRESH) -> DialogList:
        """The account's whole dialog list, shared by every caller; on FLOOD_WAIT the previous one is returned."""
        import asyncio

        acc = self._account
        cached = acc.dialogs
        if cached is not None and time.monotonic() - cached.at < max_age:
            return cached
        if acc.loading is None:
            acc.loading = asyncio.Lock()
        async with acc.loading:
            cached = acc.dialogs
            if cached is not None and time.monotonic() - cached.at < max_age:
                return cached
            token = _NO_WAIT.set(cached is not None)  # with an older list in hand, no waiting for a new one
            try:
                raw = [d async for d in self._client.iter_dialogs(limit=None)]
            except FloodWait:
                if cached is not None:
                    return cached
                raise
            finally:
                _NO_WAIT.reset(token)
            listed = DialogList(at=time.monotonic(), dialogs=[_dialog_of(d) for d in raw],
                                entities={int(d.id): d.entity for d in raw}, raw=raw)
            acc.dialogs = listed
            return listed

    async def resolve_entity(self, chat_id: int) -> Any:
        """A chat's entity by its id, the way every action finds it (raw_call names chats only by id)."""
        return await self._entity(chat_id)

    def on_new_message(self, callback: Callable[[TgMessage], None]) -> None:
        """New messages of every chat, incoming and outgoing, as Telegram pushes them over this one connection."""
        from telethon import events  # type: ignore[import-not-found]

        async def handler(event: Any) -> None:
            msg = event.message
            callback(_to_tg_message(msg, int(event.chat_id), None, _topic_of(msg)))

        self._client.add_event_handler(handler, events.NewMessage())

    def on_reactions(self, callback: Callable[[int, int, list[str], list[TgReaction]], None]) -> None:
        """Reactions under a message changed: (chat, message, signs with counts, who put them), over the same connection."""
        from telethon import events, types, utils  # type: ignore[import-not-found]

        async def handler(update: Any) -> None:
            # A group sends the reactions by themselves, a private chat — the whole message as if it were edited.
            edited = getattr(update, "message", None)
            source, peer, mid = (update, update.peer, update.msg_id) if edited is None else (edited, edited.peer_id, edited.id)
            signs, who = _reactions_of(source), _reacted_of(source)
            if signs and not who:
                return   # only counted, nobody named: what is known stays
            callback(int(utils.get_peer_id(peer)), int(mid), signs, who)

        self._client.add_event_handler(handler, events.Raw([types.UpdateMessageReactions, types.UpdateEditMessage]))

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
        dialogs = (await self.dialog_list()).dialogs
        return dialogs if limit is None else dialogs[:limit]

    async def resolve_username(self, username: str) -> TgDialog | None:
        """A public @username that is not among the dialogs yet (a bot written to for the first time)."""
        try:
            entity = await self._client.get_entity(username)
        except (ValueError, TypeError):
            return None
        from telethon import utils  # type: ignore[import-not-found]

        chat_id = int(utils.get_peer_id(entity))
        self._entities[chat_id] = (time.monotonic(), entity)
        ctype = ("bot" if getattr(entity, "bot", False) else "private") if hasattr(entity, "first_name") else (
            "channel" if getattr(entity, "broadcast", False) else "supergroup")
        title = getattr(entity, "title", None) or " ".join(
            filter(None, [getattr(entity, "first_name", ""), getattr(entity, "last_name", "")])) or username
        return TgDialog(id=chat_id, title=str(title), chat_type=ctype, username=getattr(entity, "username", "") or "")

    async def list_topics(self, chat_id: int, limit: int = 100) -> list[TgTopic]:
        from .reactions_cleanup import topics_request

        entity = await self._entity(chat_id)
        resp = await self._client(topics_request(
            "GetForumTopicsRequest", entity, offset_date=0, offset_id=0, offset_topic=0, limit=limit,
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
        after_id: int | None = None,
        from_me: bool = False,
        before_id: int | None = None,
    ) -> list[TgMessage]:
        import datetime as dt

        entity = await self._entity(chat_id)
        kwargs: dict[str, Any] = {"limit": limit}
        if topic_id is not None:
            kwargs["reply_to"] = topic_id
        if search:
            kwargs["search"] = search
        if ids is not None:
            kwargs["ids"] = ids
        if after_id:
            kwargs["min_id"] = after_id
        if before_id:
            kwargs["offset_id"] = before_id
        # Telegram filters by sender only in a whole group or channel. In a private chat and in a topic the library takes
        # `limit` messages of everybody and drops the others' afterwards: with the other person's message last, "my last
        # one" came back empty. There the messages are looked through here, and `limit` counts the account's own ones.
        look_through = from_me and ids is None and (chat_id > 0 or topic_id is not None)
        if look_through:
            kwargs["limit"] = OWN_LOOK_THROUGH
        elif from_me:
            kwargs["from_user"] = "me"
        since_dt = dt.datetime.fromisoformat(since_iso) if since_iso else None
        until_dt = dt.datetime.fromisoformat(until_iso) if until_iso else None
        if until_dt:
            kwargs["offset_date"] = until_dt
        out = History()
        seen = 0
        async for msg in self._client.iter_messages(entity, **kwargs):
            seen += 1
            if msg is None:
                continue
            if since_dt and msg.date and msg.date < since_dt:
                break
            if look_through and not getattr(msg, "out", False):
                continue
            out.append(_to_tg_message(msg, chat_id, entity, topic_id))
            if look_through and len(out) >= limit:
                break
        else:
            # The look-through ended at its own bound, not at the start of the chat or of the period.
            out.complete = not (look_through and seen >= OWN_LOOK_THROUGH)
        return out

    async def download_media(self, chat_id: int, message_id: int, dest_path: Path, max_size_bytes: int) -> Path:
        entity = await self._entity(chat_id)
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
        no_preview: bool = False,
        album: list[Path] | None = None,
    ) -> int:
        entity = await self._entity(chat_id)
        kwargs: dict[str, Any] = {}
        if topic_id is not None:
            kwargs["reply_to"] = topic_id
        if album:
            # One grouped message (photo album); the caption goes under the first item.
            sent = await self._client.send_file(entity, [str(f) for f in album], caption=text or None, **kwargs)
            first = sent[0] if isinstance(sent, list) else sent
            return int(first.id)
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
            sent = await self._client.send_message(entity, text, link_preview=not no_preview, **kwargs)
        return int(sent.id)

    async def delete_messages(self, chat_id: int, message_ids: list[int]) -> int:
        entity = await self._entity(chat_id)
        affected = await self._client.delete_messages(entity, list(message_ids), revoke=True)
        return sum(int(getattr(a, "pts_count", 0) or 0) for a in (affected or []))

    async def edit_message(
        self,
        chat_id: int,
        message_id: int,
        new_text: str,
        *,
        no_preview: bool = False,
        file_path: Path | None = None,
        as_media: bool = False,
    ) -> bool:
        from telethon import errors  # type: ignore[import-not-found]

        from .models import ServiceError

        entity = await self._entity(chat_id)
        extra: dict[str, Any] = {}
        if file_path is not None:
            extra = {"file": str(file_path), "force_document": not as_media}
        if not new_text:
            # Preview or file only: Telegram applies them together with the text, so the current text goes again with
            # its own formatting: a markdown copy would lose what markdown cannot say (custom emoji, underline).
            current = await self._client.get_messages(entity, ids=message_id)
            if current is None:
                raise ServiceError("message_not_found", "There is no such message in this chat.")
            new_text = current.message or ""
            extra["formatting_entities"] = [await self._sendable_entity(e) for e in current.entities or []]
        try:
            await self._client.edit_message(entity, message_id, new_text, link_preview=not no_preview, **extra)
        except errors.MessageNotModifiedError:
            raise ServiceError("not_modified", "The message already looks like this; nothing was changed.") from None
        except (errors.ServerError, errors.FloodError, errors.TimedOutError, errors.UnauthorizedError, errors.AuthKeyError):
            raise       # Telegram is down, asks to wait or closed the session: the service has its own answers to these
        except errors.RPCError as exc:
            # Too late to edit, a caption too long, another kind of file in an album: the agent must be able to say why.
            why = str(exc).split(" (caused by")[0]
            raise ServiceError("telegram_rejected",
                               f"Telegram refused the edit, nothing was changed: {why} ({type(exc).__name__}).") from exc
        return True

    async def _sendable_entity(self, entity: Any) -> Any:
        """A mention of a person without a username is read with the user's id but must be sent with the user himself."""
        if type(entity).__name__ != "MessageEntityMentionName":
            return entity
        from telethon import errors, types, utils  # type: ignore[import-not-found]

        from .models import ServiceError

        try:
            user = utils.get_input_user(await self._client.get_input_entity(entity.user_id))
        except (ValueError, TypeError, errors.BadRequestError) as exc:
            raise ServiceError("mention_unresolved", "The current text mentions a person this account cannot address now; "
                               "nothing was changed. Give the text anew.") from exc
        return types.InputMessageEntityMentionName(entity.offset, entity.length, user)

    async def forward_message(
        self,
        source_chat_id: int,
        message_id: int,
        target_chat_id: int,
        *,
        target_topic_id: int | None = None,
        idempotency_key: int | None = None,
    ) -> int:
        src = await self._entity(source_chat_id)
        dst = await self._entity(target_chat_id)
        kwargs: dict[str, Any] = {}
        if target_topic_id is not None:
            kwargs["reply_to"] = target_topic_id
        sent = await self._client.forward_messages(dst, message_id, src, **kwargs)
        msg = sent[0] if isinstance(sent, list) else sent
        return int(msg.id)

    async def click_button(self, chat_id: int, message_id: int, *, text: str | None = None, index: int | None = None) -> str:
        entity = await self._entity(chat_id)
        msg = await self._client.get_messages(entity, ids=message_id)
        if text is not None:
            res = await msg.click(text=text)
        elif index is not None:
            res = await msg.click(index)
        else:
            res = await msg.click(0)
        return str(getattr(res, "message", "") or "ok")

    async def chat_people(self, chat_id: int, limit: int = 20) -> tuple[int, list[tuple[int, bool]]]:
        """Who is in a group: the total and the first `limit` members as (id, is_bot) — one request."""
        entity = await self._entity(chat_id)
        users = await self._client.get_participants(entity, limit=limit)
        total = getattr(users, "total", None)
        return (int(total) if isinstance(total, int) else len(users)), [(int(u.id), bool(getattr(u, "bot", False))) for u in users]

    async def get_unread_reactions(self, chat_id: int, *, topic_id: int | None = None) -> dict[str, int]:
        from telethon import functions  # type: ignore[import-not-found]

        entity = await self._entity(chat_id)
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

        entity = await self._entity(chat_id)
        selected = set(kinds or ["reactions", "mentions"])
        if "reactions" in selected:
            await self._client(functions.messages.ReadReactionsRequest(peer=entity, top_msg_id=topic_id))
        if "mentions" in selected:
            await self._client(functions.messages.ReadMentionsRequest(peer=entity, top_msg_id=topic_id))
        return True


def _topic_of(msg: Any) -> int | None:
    """The forum topic of a message, when it is in one."""
    reply = getattr(msg, "reply_to", None)
    if reply is None or not getattr(reply, "forum_topic", False):
        return None
    top = getattr(reply, "reply_to_top_id", None) or getattr(reply, "reply_to_msg_id", None)
    return int(top) if top else None


def _to_tg_message(msg: Any, chat_id: int, entity: Any, topic_id: int | None) -> TgMessage:
    att = None
    if getattr(msg, "file", None):
        kind = ("photo" if getattr(msg, "photo", None) else "voice" if getattr(msg, "voice", None)
                else "video_note" if getattr(msg, "video_note", None) else "sticker" if getattr(msg, "sticker", None)
                else "video" if getattr(msg, "video", None) else "audio" if getattr(msg, "audio", None) else "document")
        duration = getattr(msg.file, "duration", None)
        att = TgAttachment(
            filename=str(getattr(msg.file, "name", None) or f"file_{msg.id}"),
            size_bytes=int(getattr(msg.file, "size", 0) or 0),
            mime_type=str(getattr(msg.file, "mime_type", None) or "application/octet-stream"),
            kind=kind,
            duration=int(duration) if isinstance(duration, (int, float)) else None,
        )
    username = getattr(entity, "username", None) if entity is not None else None
    internal_id = getattr(entity, "id", None) if entity is not None else None
    if internal_id is None:
        internal_id = int(str(abs(chat_id))[3:]) if str(abs(chat_id)).startswith("100") else abs(chat_id)
    url = f"https://t.me/{username}/{msg.id}" if username else f"https://t.me/c/{internal_id}/{msg.id}"
    return TgMessage(
        id=int(msg.id),
        chat_id=chat_id,
        date_iso=msg.date.isoformat() if msg.date else "",
        sender_id=int(msg.sender_id) if getattr(msg, "sender_id", None) else None,
        sender_name=str(getattr(getattr(msg, "sender", None), "first_name", "") or ""),
        text=str(getattr(msg, "raw_text", "") or ""),
        topic_id=topic_id,
        attachment=att,
        url=url,
        buttons=_buttons_of(msg),
        reply_to_id=_reply_of(msg, topic_id),
        reactions=_reactions_of(msg),
        reacted=_reacted_of(msg),
        grouped_id=int(msg.grouped_id) if getattr(msg, "grouped_id", None) else None,
        quote_text=_quote_of(msg),
        quote_other_chat=_replies_elsewhere(msg, chat_id),
    )


def _reactions_of(msg: Any) -> list[str]:
    """Reactions under a message as emoji with counts ("👍×2"); custom emoji show as "?"."""
    results = getattr(getattr(msg, "reactions", None), "results", None) or []
    out = []
    for r in results:
        emoji = getattr(getattr(r, "reaction", None), "emoticon", None) or "?"
        count = int(getattr(r, "count", 1) or 1)
        out.append(emoji if count == 1 else f"{emoji}×{count}")
    return out


def _reacted_of(msg: Any) -> list[TgReaction]:
    """Who reacted, with what and when. Read from what came with the message: no request of its own."""
    out = []
    for r in getattr(getattr(msg, "reactions", None), "recent_reactions", None) or []:
        by = getattr(getattr(r, "peer_id", None), "user_id", None)
        if by is None:
            continue   # a channel or an anonymous administrator: nobody to name
        date = getattr(r, "date", None)
        out.append(TgReaction(by_id=int(by), sign=getattr(getattr(r, "reaction", None), "emoticon", None) or "?",
                              date_iso=date.isoformat() if date else "", own=bool(getattr(r, "my", False))))
    return out


def _buttons_of(msg: Any) -> list[str]:
    """Inline button labels in reading order (a bot's menu); click_button takes their index or text."""
    labels: list[str] = []
    for row in getattr(msg, "buttons", None) or []:
        for button in row:
            text = getattr(button, "text", None)
            if text:
                labels.append(str(text))
    return labels


def _reply_of(msg: Any, topic_id: int | None) -> int | None:
    reply = getattr(msg, "reply_to", None)
    target = getattr(reply, "reply_to_msg_id", None) if reply is not None else None
    if not target or (topic_id is not None and int(target) == topic_id and not getattr(reply, "reply_to_top_id", None)):
        return None  # a plain message in a forum topic points at the topic, not at a message
    return int(target)


def _quote_of(msg: Any) -> str | None:
    """С148: the selected fragment of the original message. Telegram shows it to everyone who sees this message."""
    quote = getattr(getattr(msg, "reply_to", None), "quote_text", None)
    return quote if isinstance(quote, str) and quote.strip() else None


def _replies_elsewhere(msg: Any, chat_id: int) -> bool:
    """A reply to a message of another chat: Telegram names its peer, or only its origin when the chat is closed to us."""
    reply = getattr(msg, "reply_to", None)
    peer = getattr(reply, "reply_to_peer_id", None)
    if peer is None:
        return getattr(reply, "reply_from", None) is not None
    for kind, marked in (("channel_id", lambda i: -(10**12 + i)), ("chat_id", lambda i: -i), ("user_id", lambda i: i)):
        value = getattr(peer, kind, None)
        if value is not None:
            return marked(int(value)) != chat_id
    return True


def _dialog_of(dialog: Any) -> TgDialog:
    entity = dialog.entity
    if getattr(entity, "forum", False):
        ctype = "forum"
    elif getattr(entity, "broadcast", False):
        ctype = "channel"
    elif getattr(entity, "megagroup", False):
        ctype = "supergroup"
    elif getattr(dialog, "is_group", False):
        ctype = "group"
    elif getattr(entity, "bot", False):
        ctype = "bot"
    else:
        ctype = "private"
    msg_date = getattr(dialog, "date", None)
    if msg_date is None:
        msg = getattr(dialog, "message", None)
        msg_date = getattr(msg, "date", None) if msg is not None else None
    return TgDialog(id=int(dialog.id), title=str(dialog.name or dialog.id), chat_type=ctype,
                    username=getattr(entity, "username", "") or "",
                    last_message_at=msg_date.isoformat() if msg_date is not None else "")


import contextvars  # noqa: E402

_NO_WAIT: contextvars.ContextVar[bool] = contextvars.ContextVar("vallis_tg_no_wait", default=False)

_GUARDED_CLIENT: Any = None


def _guarded_client_class() -> Any:
    """telethon.TelegramClient whose every request goes through the account's FloodGuard (built lazily)."""
    global _GUARDED_CLIENT
    if _GUARDED_CLIENT is None:
        from telethon import TelegramClient, errors  # type: ignore[import-not-found]

        class GuardedTelegramClient(TelegramClient):  # type: ignore[misc, valid-type]
            flood_guard: FloodGuard

            async def _call(self, sender: Any, request: Any, ordered: bool = False, flood_sleep_threshold: Any = None) -> Any:
                import asyncio

                what = type(request).__name__
                waited = False
                while True:
                    left = self.flood_guard.remaining(what)
                    if left > 0:
                        # A short wait is waited out once, as Telethon itself did; a long one fails at once.
                        if waited or left > SHORT_WAIT or _NO_WAIT.get():
                            raise FloodWait(left)
                        waited = True
                        await asyncio.sleep(left)
                        continue
                    try:
                        return await super()._call(sender, request, ordered=ordered, flood_sleep_threshold=0)
                    except (errors.FloodWaitError, errors.FloodPremiumWaitError) as exc:
                        err = self.flood_guard.hit(int(getattr(exc, "seconds", 60) or 60), what)
                        if waited or err.seconds > SHORT_WAIT or _NO_WAIT.get():
                            raise err from exc

        _GUARDED_CLIENT = GuardedTelegramClient
    return _GUARDED_CLIENT
