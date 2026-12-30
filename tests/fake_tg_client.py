"""In-memory deterministic fake Telegram client for unit/integration tests (no live Telegram)."""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from service.client_adapter import (
    FloodWait,
    InvalidPasswordError,
    PasswordNeededError,
    SessionRevokedError,
    TgAttachment,
    TgDialog,
    TgMessage,
    TgQrLoginHandle,
    TgReaction,
    TgTopic,
    TgUser,
)


class FakeTelegramBackend:
    """Shared in-memory state representing fake Telegram accounts, dialogs, messages, and sent actions."""

    def __init__(self) -> None:
        self.sessions: dict[str, TgUser] = {}
        self.revoked_sessions: set[str] = set()
        self.dialogs: dict[int, list[TgDialog]] = {}             # account_user_id -> dialogs
        self.topics: dict[int, list[TgTopic]] = {}               # chat_id -> topics
        self.messages: dict[int, list[TgMessage]] = {}           # chat_id -> messages
        self.media_bytes: dict[tuple[int, int], bytes] = {}      # (chat_id, msg_id) -> bytes
        self.unread_reactions: dict[tuple[int, int | None], dict[str, int]] = {}
        self.sent_actions: list[dict[str, Any]] = []
        self.logged_out_sessions: list[str] = []
        self.qr_outcome: dict[str, Any] = {}                     # configured next QR outcome
        self._next_msg_id = 9000
        # С29: one connection per account, events, FLOOD_WAIT.
        self.connects = 0                                        # real connects made by all clients
        self.requests: list[str] = []                            # every call that would reach Telegram
        self.flood_next: int | None = None                       # the next request gets FLOOD_WAIT of this many s
        self.listeners: list[tuple[str, Any]] = []               # (session, callback) of on_new_message
        self.reaction_listeners: list[tuple[str, Any]] = []      # (session, callback) of on_reactions
        self.people: dict[int, list[tuple[int, bool]]] = {}      # group chat_id -> members (id, is_bot)

    def push(self, session_string: str, msg: TgMessage) -> None:
        """A new message arrives in the account's chat: stored, and pushed to that account's connected clients."""
        self.add_message(msg)
        for session, callback in self.listeners:
            if session == session_string:
                callback(msg)

    def react(self, session_string: str, chat_id: int, message_id: int, who: list[TgReaction], event: bool = True) -> None:
        """The reactions under a message are now these; event=False — Telegram's push was lost."""
        rows = self.messages[chat_id]
        i = next(i for i, m in enumerate(rows) if m.id == message_id)
        rows[i] = replace(rows[i], reactions=[r.sign for r in who], reacted=list(who))
        for session, callback in self.reaction_listeners if event else []:
            if session == session_string:
                callback(chat_id, message_id, [r.sign for r in who], list(who))

    def request(self, name: str) -> None:
        if self.flood_next is not None:
            seconds, self.flood_next = self.flood_next, None
            raise FloodWait(seconds)
        self.requests.append(name)

    def add_account(self, session_string: str, user: TgUser, dialogs: list[TgDialog] | None = None) -> None:
        self.sessions[session_string] = user
        self.dialogs.setdefault(user.id, list(dialogs or []))

    def add_message(self, msg: TgMessage, media: bytes | None = None) -> None:
        self.messages.setdefault(msg.chat_id, []).append(msg)
        if media is not None:
            self.media_bytes[(msg.chat_id, msg.id)] = media

    def next_msg_id(self) -> int:
        self._next_msg_id += 1
        return self._next_msg_id

    def factory(self, session_string: str) -> "FakeTelegramClient":
        return FakeTelegramClient(self, session_string)


class FakeTelegramClient:
    """Implements TelegramClientProtocol against FakeTelegramBackend."""

    def __init__(self, backend: FakeTelegramBackend, session_string: str = ""):
        self.backend = backend
        self.session_string = session_string
        self.connected = False
        self._pending_2fa_user: TgUser | None = None
        self._expected_2fa_password: str | None = None

    def raw_client(self) -> "FakeTelegramClient":
        return self

    async def connect(self) -> None:
        self.connected = True
        self.backend.connects += 1
        if self.session_string in self.backend.revoked_sessions:
            raise SessionRevokedError("Session revoked.")

    async def disconnect(self) -> None:
        self.connected = False

    def on_new_message(self, callback: Any) -> None:
        self.backend.listeners.append((self.session_string, callback))

    def on_reactions(self, callback: Any) -> None:
        self.backend.reaction_listeners.append((self.session_string, callback))

    async def chat_people(self, chat_id: int, limit: int = 20) -> tuple[int, list[tuple[int, bool]]]:
        self.backend.request(f"chat_people:{chat_id}")
        members = self.backend.people.get(chat_id, [])
        return len(members), members[:limit]

    async def get_me(self) -> TgUser | None:
        self.backend.request("get_me")
        if self.session_string in self.backend.revoked_sessions:
            raise SessionRevokedError("Session revoked.")
        return self.backend.sessions.get(self.session_string)

    async def log_out(self) -> bool:
        if self.session_string:
            self.backend.logged_out_sessions.append(self.session_string)
            self.backend.revoked_sessions.add(self.session_string)
            self.backend.sessions.pop(self.session_string, None)
        return True

    def export_session(self) -> str:
        return self.session_string

    async def qr_login(self) -> TgQrLoginHandle:
        outcome = self.backend.qr_outcome
        qr_url = str(outcome.get("qr_url", "tg://login?token=fake-qr-token-demo"))

        async def _wait(timeout: float) -> TgUser:
            await asyncio.sleep(0)
            if outcome.get("timeout"):
                raise asyncio.TimeoutError("QR timed out")
            if outcome.get("require_2fa"):
                self._pending_2fa_user = outcome["user"]
                self._expected_2fa_password = outcome["password"]
                raise PasswordNeededError("2FA required")
            user: TgUser = outcome["user"]
            new_sess = str(outcome.get("session_string", f"fake_session_user_{user.id}"))
            self.session_string = new_sess
            self.backend.sessions[new_sess] = user
            return user

        return TgQrLoginHandle(url=qr_url, expires_at=time.time() + 30, wait=_wait)

    async def sign_in_password(self, password: str) -> TgUser:
        if self._pending_2fa_user is None or password != self._expected_2fa_password:
            raise InvalidPasswordError("Wrong 2FA password.")
        user = self._pending_2fa_user
        new_sess = str(self.backend.qr_outcome.get("session_string", f"fake_session_2fa_{user.id}"))
        self.session_string = new_sess
        self.backend.sessions[new_sess] = user
        self._pending_2fa_user = None
        return user

    async def list_dialogs(self, limit: int | None = 200) -> list[TgDialog]:
        me = await self.get_me()
        if me is None:
            raise SessionRevokedError("Not authorized.")
        dialogs = list(self.backend.dialogs.get(me.id, []))
        return dialogs if limit is None else dialogs[:limit]

    async def list_topics(self, chat_id: int, limit: int = 100) -> list[TgTopic]:
        return list(self.backend.topics.get(chat_id, []))[:limit]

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
        self.backend.request(f"iter_messages:{chat_id}")
        msgs = list(self.backend.messages.get(chat_id, []))
        if after_id:
            msgs = [m for m in msgs if m.id > after_id]
        if before_id:
            msgs = sorted((m for m in msgs if m.id < before_id), key=lambda m: -m.id)
        if from_me:
            me = self.backend.sessions.get(self.session_string)
            msgs = [m for m in msgs if me is not None and m.sender_id == me.id]
        if topic_id is not None:
            msgs = [m for m in msgs if m.topic_id == topic_id]
        if ids is not None:
            id_set = set(ids)
            msgs = [m for m in msgs if m.id in id_set]
        if search:
            q = search.lower()
            msgs = [m for m in msgs if q in m.text.lower()]
        if since_iso:
            msgs = [m for m in msgs if m.date_iso >= since_iso]
        if until_iso:
            msgs = [m for m in msgs if m.date_iso <= until_iso]
        return msgs[:limit]

    async def download_media(self, chat_id: int, message_id: int, dest_path: Path, max_size_bytes: int) -> Path:
        data = self.backend.media_bytes.get((chat_id, message_id))
        if data is None:
            raise FileNotFoundError("No attachment on message.")
        if len(data) > max_size_bytes:
            raise ValueError(f"Attachment size {len(data)} exceeds limit {max_size_bytes}.")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(data)
        return dest_path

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
        mid = self.backend.next_msg_id()
        self.backend.sent_actions.append({
            "kind": "send_message",
            "chat_id": chat_id,
            "topic_id": topic_id,
            "text": text,
            "file_path": str(file_path) if file_path else None,
            "album": [Path(f).read_bytes() for f in album] if album else None,
            "no_preview": no_preview,
            "voice": voice,
            "as_media": as_media,
            "idempotency_key": idempotency_key,
            "message_id": mid,
        })
        return mid

    async def edit_message(self, chat_id: int, message_id: int, new_text: str, *, no_preview: bool = False,
                           file_path: Path | None = None, as_media: bool = False) -> bool:
        self.backend.sent_actions.append({
            "kind": "edit_message",
            "chat_id": chat_id,
            "message_id": message_id,
            "new_text": new_text,
            "no_preview": no_preview,
            **({"file": (file_path.name, file_path.read_bytes()), "as_media": as_media} if file_path else {}),
        })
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
        mid = self.backend.next_msg_id()
        self.backend.sent_actions.append({
            "kind": "forward_message",
            "source_chat_id": source_chat_id,
            "message_id": message_id,
            "target_chat_id": target_chat_id,
            "target_topic_id": target_topic_id,
            "idempotency_key": idempotency_key,
            "new_message_id": mid,
        })
        return mid

    async def click_button(self, chat_id: int, message_id: int, *, text: str | None = None, index: int | None = None) -> str:
        self.backend.sent_actions.append({
            "kind": "click_button",
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "index": index,
        })
        return f"clicked:{text or index or 0}"

    async def get_unread_reactions(self, chat_id: int, *, topic_id: int | None = None) -> dict[str, int]:
        return dict(self.backend.unread_reactions.get((chat_id, topic_id), {"unread_reactions": 0, "unread_mentions": 0}))

    async def mark_reactions_read(self, chat_id: int, *, topic_id: int | None = None, kinds: list[str] | None = None) -> bool:
        self.backend.sent_actions.append({
            "kind": "mark_reactions_read",
            "chat_id": chat_id,
            "topic_id": topic_id,
            "kinds": list(kinds or ["reactions", "mentions"]),
        })
        self.backend.unread_reactions[(chat_id, topic_id)] = {"unread_reactions": 0, "unread_mentions": 0}
        return True

    async def delete_messages(self, chat_id: int, message_ids: list[int]) -> int:
        self.backend.request(f"delete_messages:{chat_id}")
        before = len(self.backend.messages.get(chat_id, []))
        self.backend.messages[chat_id] = [m for m in self.backend.messages.get(chat_id, []) if m.id not in set(message_ids)]
        self.backend.sent_actions.append({"kind": "delete_messages", "chat_id": chat_id, "message_ids": list(message_ids)})
        return before - len(self.backend.messages[chat_id])
