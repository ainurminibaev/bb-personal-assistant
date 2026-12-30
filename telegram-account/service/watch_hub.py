"""Subscriptions to answers (С29) on the service side: one connection per account, new messages by events.

The plugin asks `watch_poll` for the chats it watches as often as it likes: the answer comes from memory, nothing
is sent to Telegram. With `wait_seconds` (at most MAX_WAIT) the call is held while those chats have nothing new and
returns as soon as an event brings a message: the thread hears about an answer within seconds, not on a timer. Telegram pushes new messages over the account's one shared connection (Telethon NewMessage
events); the hub keeps them per watched chat. Requests to Telegram happen only:

- once when a chat starts being watched (or the connection was opened again): the last messages, to fill the gap;
- every `reconcile_seconds` per chat (5 minutes by default): the last few messages, in case an event was lost;

and never while Telegram asked to wait (FLOOD_WAIT): the hub logs the wait in the audit log once, answers from
memory and asks Telegram again only after it passes. A chat nobody polled for `idle_seconds` stops being watched;
an account with no watched chats gives its connection back.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from .audit import AuditLogger
from .client_adapter import FloodWait, SessionRevokedError, TgMessage, TgReaction
from .models import ConnectionRecord, IntegrationMode, ServiceError, TrustedCaller
from .operations_read import ReadOperations, _serialize_message, names_in, reactions_on
from .shared_clients import SharedClients

MAX_CHATS = 50
CATCH_UP_LIMIT = 50
RECONCILE_LIMIT = 20
UNKNOWN_SECONDS = 30  # a reaction under a message not held here: the chat is read again, at most this often
MAX_WAIT = 10  # seconds; below the plugin's socket timeout (15 s)


@dataclass
class _Chat:
    chat_id: int
    topic_id: int | None
    title: str
    last_polled: float
    messages: dict[int, TgMessage] = field(default_factory=dict)
    unknown: bool = False            # somebody reacted to a message that is not here
    fetched_at: float | None = None  # last read from Telegram; None — never since the connection opened

    def add(self, m: TgMessage, limit: int) -> None:
        self.messages[m.id] = m
        if len(self.messages) > limit:
            for old in sorted(self.messages)[: len(self.messages) - limit]:
                del self.messages[old]


@dataclass
class _Account:
    connection_id: str
    session: str
    own_id: int
    client: Any
    chats: dict[tuple[int, int | None], _Chat] = field(default_factory=dict)


class WatchHub:
    def __init__(
        self,
        *,
        audit: AuditLogger,
        reader: ReadOperations,
        clients: SharedClients,
        clock: Callable[[], float] = time.time,
        idle_seconds: float = 600,
        reconcile_seconds: float = 300,
        buffer_limit: int = 500,
    ):
        self.audit = audit
        self.reader = reader
        self.clients = clients
        self.clock = clock
        self.idle_seconds = idle_seconds
        self.reconcile_seconds = reconcile_seconds
        self.buffer_limit = buffer_limit
        self._accounts: dict[str, _Account] = {}
        self._blocked: dict[str, float] = {}  # connection_id -> FLOOD_WAIT until (also blocks reconnecting)
        self._listening: set[int] = set()     # shared clients that already deliver events to the hub
        # Held watch_poll calls: (connection, the chats asked about, woken when a message comes to one of them).
        self._waiters: list[tuple[str, set[tuple[int, int | None]], asyncio.Future]] = []

    # ----- the action -----

    async def poll(self, caller: TrustedCaller, params: dict[str, Any]) -> dict[str, Any]:
        uid = caller.require_user()
        mode: IntegrationMode = params.get("mode", "personal")
        wanted = params.get("chats")
        hold = params.get("wait_seconds", 0)
        if not isinstance(hold, (int, float)) or isinstance(hold, bool) or not 0 <= hold <= MAX_WAIT:
            raise ServiceError("invalid_wait", f"wait_seconds: 0..{MAX_WAIT}.")
        if not isinstance(wanted, list) or not wanted or len(wanted) > MAX_CHATS:
            raise ServiceError("invalid_chats", f"chats: a list of 1..{MAX_CHATS} chats to watch.")
        specs: list[tuple[int, int | None, int]] = []
        rec: ConnectionRecord | None = None
        for item in wanted:
            if not isinstance(item, dict):
                raise ServiceError("invalid_chats", "Each chat is an object with chat_id.")
            chat_id, topic_id, after = item.get("chat_id"), item.get("topic_id"), item.get("after", 0)
            if topic_id is not None and (not isinstance(topic_id, int) or isinstance(topic_id, bool) or topic_id <= 0):
                raise ServiceError("invalid_topic_id", "topic_id must be a positive integer.")
            if not isinstance(after, int) or isinstance(after, bool) or after < 0:
                raise ServiceError("invalid_after", "after must be a message id (>= 0).")
            # The same per-chat read right as read_history; the connection is the caller's own.
            rec = self.reader._require_chat_permission(caller, mode, chat_id, "read")
            specs.append((int(chat_id), topic_id, after))
        assert rec is not None

        now = self.clock()
        account = await self._account(rec, uid, mode)
        wait = self._wait_left(rec.connection_id, now)
        for chat_id, topic_id, after in specs:
            key = (chat_id, topic_id)
            chat = account.chats.get(key)
            if chat is None:
                chat = _Chat(chat_id, topic_id, rec.get_chat_permissions(chat_id).title, now)
                account.chats[key] = chat
            chat.last_polled = now
            if wait == 0 and (chat.fetched_at is None or now - chat.fetched_at >= (
                    min(UNKNOWN_SECONDS, self.reconcile_seconds) if chat.unknown else self.reconcile_seconds)):
                wait = await self._fetch(account, chat, uid, mode, now)
        out = self._answer(account, specs)
        if hold and not wait and not any(c["messages"] for c in out):
            await self._hold(account.connection_id, {(c, t) for c, t, _ in specs}, hold)
            out = self._answer(account, specs)
        await self.expire(now)
        return {"mode": mode, "chats": out, **({"flood_wait_seconds": wait} if wait else {})}

    def _answer(self, account: _Account, specs: list[tuple[int, int | None, int]]) -> list[dict[str, Any]]:
        out = []
        for chat_id, topic_id, after in specs:
            chat = account.chats.get((chat_id, topic_id))
            out.append({
                "chat_id": chat_id,
                **({"topic_id": topic_id} if topic_id is not None else {}),
                "chat_title": chat.title if chat else "",
                "messages": [_serialize_message(chat.messages[i], account.own_id) for i in sorted(chat.messages) if i > after]
                if chat else [],
                "reactions": [r for i in sorted(chat.messages) for r in reactions_on(chat.messages[i], account.own_id, names_in(
                    chat.messages.values(), chat_id, chat.title))] if chat else [],
            })
        return out

    async def _hold(self, connection_id: str, keys: set[tuple[int, int | None]], seconds: float) -> None:
        """Wait until an event brings a message to one of these chats, or the time passes."""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        waiter = (connection_id, keys, fut)
        self._waiters.append(waiter)
        try:
            await asyncio.wait_for(asyncio.shield(fut), seconds)
        except asyncio.TimeoutError:
            pass
        finally:
            self._waiters.remove(waiter)

    # ----- connection -----

    async def _account(self, rec: ConnectionRecord, uid: int, mode: str) -> _Account:
        account = self._accounts.get(rec.connection_id)
        if account is not None and account.session == rec.session_string and self.clients.is_connected(account.session):
            return account
        if account is not None:
            await self._close(account)
        left = self._wait_left(rec.connection_id, self.clock())
        if left:
            raise ServiceError("flood_wait", f"Telegram asked to wait {left} s (FLOOD_WAIT).", details={"retry_after": left})
        self.clients.pin(rec.session_string)
        client = self.clients.factory(rec.session_string)
        try:
            await client.connect()
            # One request after connecting: Telegram starts pushing updates to an authorized connection.
            me = await client.get_me()
        except FloodWait as exc:
            await self._abandon(client, rec.session_string)
            self._flood(rec.connection_id, uid, mode, exc.seconds)
            raise ServiceError("flood_wait", str(exc), details={"retry_after": exc.seconds}) from exc
        except SessionRevokedError as exc:
            await self._abandon(client, rec.session_string)
            raise ServiceError("session_revoked", "Telegram session is revoked.",
                               details={"needs_setup": True, "setup_reason": "not_connected", "mode": mode}) from exc
        except BaseException:
            await self._abandon(client, rec.session_string)
            raise
        account = _Account(rec.connection_id, rec.session_string, rec.telegram_user_id, client)
        if me is not None and me.id != rec.telegram_user_id:
            await self._abandon(client, rec.session_string)
            raise ServiceError("session_revoked", "The connected account changed.", details={"needs_setup": True, "mode": mode})
        shared = self.clients.client(rec.session_string)
        if id(shared) not in self._listening:  # the account's shared client outlives a closed watch: one handler
            self._listening.add(id(shared))
            shared.on_new_message(lambda m, cid=rec.connection_id: self._on_message(cid, m))
            shared.on_reactions(lambda chat, mid, signs, who, cid=rec.connection_id: self._on_reactions(cid, chat, mid, signs, who))
        self._accounts[rec.connection_id] = account
        self.audit.record(actor_user_id=uid, mode=mode, connection_id=rec.connection_id, action="watch_connect", outcome="ok")
        return account

    async def _abandon(self, client: Any, session: str) -> None:
        try:
            await client.disconnect()
        finally:
            await self.clients.unpin(session)

    async def _close(self, account: _Account) -> None:
        self._accounts.pop(account.connection_id, None)
        await self._abandon(account.client, account.session)

    def _on_message(self, connection_id: str, m: TgMessage) -> None:
        account = self._accounts.get(connection_id)
        if account is None:
            return
        for (chat_id, topic_id), chat in account.chats.items():
            if chat_id == m.chat_id and (topic_id is None or topic_id == m.topic_id):
                chat.add(m, self.buffer_limit)
                self._wake(connection_id, (chat_id, topic_id))

    def _on_reactions(self, connection_id: str, chat_id: int, message_id: int, signs: list[str], who: list[TgReaction]) -> None:
        """The event names no topic: the chat (topic) that holds the message is its own. One that nobody holds was most likely
        sent through this very connection (Telegram does not push it back): the next look reads the chat again."""
        account = self._accounts.get(connection_id)
        if account is None:
            return
        chats = {key: chat for key, chat in account.chats.items() if key[0] == chat_id}
        if any(not r.own for r in who) and not any(message_id in chat.messages for chat in chats.values()):
            for chat in chats.values():
                chat.unknown = message_id > min(chat.messages, default=0) or chat.unknown
        for key, chat in chats.items():
            if (m := chat.messages.get(message_id)) is not None:
                chat.messages[message_id] = replace(m, reactions=signs, reacted=who)
                if m.sender_id == account.own_id and any(not r.own for r in who):
                    self._wake(connection_id, key)

    def _wake(self, connection_id: str, key: tuple[int, int | None]) -> None:
        for cid, keys, fut in self._waiters:
            if cid == connection_id and key in keys and not fut.done():
                fut.set_result(None)

    async def _fetch(self, account: _Account, chat: _Chat, uid: int, mode: str, now: float) -> int:
        """Read the last messages of one chat from Telegram; returns the FLOOD_WAIT seconds left (0 — none)."""
        try:
            msgs = await account.client.iter_messages(
                chat.chat_id, limit=CATCH_UP_LIMIT if chat.fetched_at is None else RECONCILE_LIMIT, topic_id=chat.topic_id)
        except FloodWait as exc:
            self._flood(account.connection_id, uid, mode, exc.seconds)
            return exc.seconds
        for m in msgs:
            chat.add(m, self.buffer_limit)
        chat.fetched_at, chat.unknown = now, False
        return 0

    def _flood(self, connection_id: str, uid: int, mode: str, seconds: int) -> None:
        until = self.clock() + seconds
        if self._blocked.get(connection_id, 0) < until:
            self._blocked[connection_id] = until
            self.audit.record(actor_user_id=uid, mode=mode, connection_id=connection_id, action="watch",
                              outcome="flood_wait", reason=f"{seconds}s")

    def _wait_left(self, connection_id: str, now: float) -> int:
        until = self._blocked.get(connection_id, 0)
        if until <= now:
            self._blocked.pop(connection_id, None)
            return 0
        return max(1, int(until - now + 0.999))

    # ----- housekeeping -----

    async def expire(self, now: float | None = None) -> None:
        """Forget chats nobody polled lately; give back the connection of an account with none left."""
        now = self.clock() if now is None else now
        for account in list(self._accounts.values()):
            for key, chat in list(account.chats.items()):
                if now - chat.last_polled >= self.idle_seconds:
                    del account.chats[key]
            if not account.chats:
                await self._close(account)

    def status(self) -> dict[str, Any]:
        return {
            "accounts": len(self._accounts),
            "chats": sum(len(a.chats) for a in self._accounts.values()),
            "flood_wait": {cid: self._wait_left(cid, self.clock()) for cid in list(self._blocked)},
        }
