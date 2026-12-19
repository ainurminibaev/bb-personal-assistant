"""One Telegram connection per account for the whole service (С29).

Every operation used to open its own connection and close it. With subscriptions to answers that would mean a new
connection to the owner's account every few seconds — a way to Telegram's limits. Now operations of one account
share one client: `connect()` takes a lease on it (connecting only if nobody holds it), `disconnect()` returns the
lease (disconnecting only when nobody holds it and the subscription hub has not pinned it). The same client keeps
the account's FloodGuard, so a FLOOD_WAIT stops that kind of request in every operation of the account.

New logins (the setup wizard) never go through here: their session string is empty and changes on sign-in.

With `linger`, a connection nobody holds stays open that many seconds more: an installation whose own scripts read
and send one call after another (a moved-in session) then keeps one connection instead of one per call.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Callable

from .client_adapter import TelegramClientProtocol


@dataclass
class _Entry:
    client: TelegramClientProtocol
    users: int = 0
    pinned: int = 0
    connected: bool = False
    retired: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    idle: asyncio.Task | None = None


class SharedClients:
    def __init__(self, factory: Callable[[str], TelegramClientProtocol], linger: float = 0.0):
        self._factory = factory
        self._linger = max(0.0, float(linger))
        self._entries: dict[str, _Entry] = {}
        self.connects = 0  # how many real connections were opened (for tests and status)

    def factory(self, session_string: str) -> TelegramClientProtocol:
        if not session_string:
            return self._factory(session_string)
        return _Lease(self, session_string)  # type: ignore[return-value]

    def _entry(self, session: str) -> _Entry:
        entry = self._entries.get(session)
        if entry is None or entry.retired:
            entry = _Entry(client=self._factory(session))
            self._entries[session] = entry
        return entry

    def client(self, session: str) -> TelegramClientProtocol:
        return self._entry(session).client

    async def acquire(self, session: str) -> _Entry:
        entry = self._entry(session)
        async with entry.lock:
            if entry.idle is not None:
                entry.idle.cancel()
                entry.idle = None
            if not entry.connected:
                await entry.client.connect()
                entry.connected = True
                self.connects += 1
            entry.users += 1
        return entry

    async def release(self, entry: _Entry) -> None:
        async with entry.lock:
            entry.users = max(0, entry.users - 1)
            if entry.connected and entry.users == 0 and (entry.pinned == 0 or entry.retired):
                if self._linger and not entry.retired:
                    if entry.idle is None:
                        entry.idle = asyncio.create_task(self._close_later(entry))
                    return
                entry.connected = False
                await entry.client.disconnect()

    async def _close_later(self, entry: _Entry) -> None:
        await asyncio.sleep(self._linger)
        async with entry.lock:
            entry.idle = None
            if entry.connected and entry.users == 0 and (entry.pinned == 0 or entry.retired):
                entry.connected = False
                await entry.client.disconnect()

    async def close_all(self) -> None:
        """On shutdown: every connection goes, lingering or not."""
        for entry in list(self._entries.values()):
            async with entry.lock:
                if entry.idle is not None:
                    entry.idle.cancel()
                    entry.idle = None
                if entry.connected:
                    entry.connected = False
                    await entry.client.disconnect()

    def pin(self, session: str) -> None:
        self._entry(session).pinned += 1

    async def unpin(self, session: str) -> None:
        entry = self._entries.get(session)
        if entry is None:
            return
        entry.pinned = max(0, entry.pinned - 1)
        async with entry.lock:
            if entry.connected and entry.users == 0 and entry.pinned == 0:
                if self._linger:
                    if entry.idle is None:
                        entry.idle = asyncio.create_task(self._close_later(entry))
                    return
                entry.connected = False
                await entry.client.disconnect()

    def retire(self, session: str) -> None:
        """After log-out: the next lease makes a fresh client; the old one disconnects when its last lease ends."""
        entry = self._entries.pop(session, None)
        if entry is not None:
            entry.retired = True

    def is_connected(self, session: str) -> bool:
        entry = self._entries.get(session)
        return bool(entry and entry.connected and not entry.retired)


class _Lease:
    """What an operation gets from client_factory: the account's shared client behind connect/disconnect."""

    def __init__(self, pool: SharedClients, session: str):
        self._pool = pool
        self._session = session
        self._entry: _Entry | None = None

    async def connect(self) -> None:
        if self._entry is None:
            self._entry = await self._pool.acquire(self._session)

    async def disconnect(self) -> None:
        if self._entry is not None:
            entry, self._entry = self._entry, None
            await self._pool.release(entry)

    async def log_out(self) -> bool:
        client = self._entry.client if self._entry else self._pool.client(self._session)
        result = await client.log_out()
        self._pool.retire(self._session)
        return bool(result)

    def __getattr__(self, name: str) -> Any:
        client = self._entry.client if self._entry is not None else self._pool.client(self._session)
        return getattr(client, name)
