"""Move an installation's existing Telegram session into the service, and give it back (rollback).

An installation that already talks to Telegram through its own scripts has a Telethon session file. Signing in
again would add a device and need the owner; instead the session moves in place, on the same server:

    import:    the file is read (read-only), stored encrypted as the owner's personal connection, and the file
               itself is renamed aside with mode 000 — not copied anywhere. From then on the service is the only
               client of that session; the installation's scripts call the service.
    give back: the stored connection is deleted without logging out, and the file gets its name and mode back.

A session has one client at a time. Import refuses while any process holds the file open, and the installer stops
the service before giving the session back. Nothing secret is printed: only ids and paths.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from .app_credentials import load_app_credentials
from .crypto_store import EncryptedConnectionStore
from .models import ConnectionRecord, ServiceError, connection_id_for

MOVED_SUFFIX = ".moved-to-vallis-tg"


def _holders(path: Path) -> list[int]:
    """PIDs with the file (or its SQLite journal) open: another client of the same session."""
    targets = {str(path), str(path) + "-journal", str(path) + "-wal"}
    found = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal() or int(proc.name) == os.getpid():
            continue
        try:
            for fd in (proc / "fd").iterdir():
                try:
                    if os.readlink(fd) in targets:
                        found.append(int(proc.name))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return found


def read_session_file(path: Path) -> str:
    """A Telethon SQLite session as a StringSession, opened read-only (the file is not changed)."""
    from telethon.crypto import AuthKey  # type: ignore[import-not-found]
    from telethon.sessions import StringSession  # type: ignore[import-not-found]

    uri = f"file:{path}?mode=ro"
    with sqlite3.connect(uri, uri=True) as db:
        rows = db.execute("SELECT dc_id, server_address, port, auth_key FROM sessions").fetchall()
    rows = [r for r in rows if r[3]]
    if len(rows) != 1:
        raise ServiceError("invalid_session_file", "Expected one signed-in session in the file.")
    dc_id, address, port, key = rows[0]
    session = StringSession()
    session.set_dc(int(dc_id), str(address), int(port))
    session.auth_key = AuthKey(data=bytes(key))
    return session.save()


async def _whoami(api_id: int, api_hash: str, session_string: str) -> int:
    from telethon import TelegramClient  # type: ignore[import-not-found]
    from telethon.sessions import StringSession  # type: ignore[import-not-found]

    client = TelegramClient(StringSession(session_string), api_id, api_hash, flood_sleep_threshold=0)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise ServiceError("session_not_signed_in", "The session file is not signed in to Telegram.")
        me = await client.get_me()
        return int(me.id)
    finally:
        await client.disconnect()


def import_session(
    *, session_file: Path, store: EncryptedConnectionStore, app_env: Path, record_path: Path,
    all_chats: bool, owner_user_id: int | None = None, owner: tuple[int, int] | None = None,
    whoami: Any = None, now: float | None = None,
) -> dict[str, Any]:
    if record_path.exists():
        raise ServiceError("already_imported", "A session was already moved in; give it back first.")
    original = Path(session_file).resolve(strict=True)
    if not original.is_file() or original.is_symlink():
        raise ServiceError("invalid_session_file", "The session path is not a regular file.")
    holders = _holders(original)
    if holders:
        raise ServiceError("session_in_use", f"Processes still hold the session open: {holders}. Stop them first.")
    session_string = read_session_file(original)
    creds = load_app_credentials(app_env)
    telegram_id = (whoami or (lambda s: asyncio.run(_whoami(creds.api_id, creds.api_hash, s))))(session_string)
    owner_id = owner_user_id or telegram_id
    cid = connection_id_for("personal", owner_id)
    if store.load("personal", owner_id) is not None:
        raise ServiceError("already_connected", "This owner already has a personal connection in the service.")
    stamp = int(now if now is not None else time.time())
    store.save(ConnectionRecord(
        connection_id=cid, mode="personal", owner_user_id=owner_id, telegram_user_id=telegram_id,
        session_string=session_string, all_chats=all_chats, imported=True, created_at=stamp, updated_at=stamp,
    ))
    stored = store.state_dir / f"{cid}.enc"
    if owner is not None:
        os.chown(stored, *owner)
    moved = original.with_name(original.name + f"{MOVED_SUFFIX}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(stamp))}")
    mode = original.stat().st_mode & 0o777
    os.rename(original, moved)
    os.chmod(moved, 0)
    journal = Path(str(original) + "-journal")
    if journal.exists():
        os.rename(journal, Path(str(moved) + "-journal"))
    record = {"connection_id": cid, "owner_user_id": owner_id, "telegram_user_id": telegram_id,
              "original": str(original), "moved_to": str(moved), "mode": mode, "all_chats": all_chats,
              "imported_at": stamp}
    record_path.write_text(json.dumps(record, sort_keys=True) + "\n")
    os.chmod(record_path, 0o600)
    return record


def give_back(*, store: EncryptedConnectionStore, record_path: Path) -> dict[str, Any]:
    """Rollback: the service forgets the session (no log-out) and the file returns under its own name."""
    record = json.loads(record_path.read_text())
    original, moved = Path(record["original"]), Path(record["moved_to"])
    if original.exists():
        raise ServiceError("original_exists", "The session file exists again at its old place; nothing was overwritten.")
    if not moved.is_file():
        raise ServiceError("moved_file_missing", "The moved-aside session file is missing; it cannot be given back.")
    rec = store.load_by_id(record["connection_id"])
    if rec is not None and not rec.imported:
        raise ServiceError("not_imported", "The stored connection was not moved in; it is left as it is.")
    store.delete(record["connection_id"])
    os.rename(moved, original)
    os.chmod(original, int(record.get("mode", 0o600)) or 0o600)
    journal = Path(str(moved) + "-journal")
    if journal.exists():
        os.rename(journal, Path(str(original) + "-journal"))
    record_path.unlink()
    return {"connection_id": record["connection_id"], "restored": str(original)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m service.import_session", description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--record", required=True, type=Path, help="where the move is written down for the rollback")
    parser.add_argument("--session-file", type=Path)
    parser.add_argument("--app-env", type=Path)
    parser.add_argument("--all-chats", action="store_true", help="open every chat of the account to the installation")
    parser.add_argument("--owner-user-id", type=int)
    parser.add_argument("--chown", help="UID:GID for the stored connection (the service account)")
    parser.add_argument("--give-back", action="store_true")
    args = parser.parse_args(argv)
    store = EncryptedConnectionStore(args.state_dir, args.key)
    try:
        if args.give_back:
            result = give_back(store=store, record_path=args.record)
        else:
            if args.session_file is None or args.app_env is None:
                parser.error("--session-file and --app-env are required to import")
            owner = tuple(int(x) for x in args.chown.split(":")) if args.chown else None
            result = import_session(session_file=args.session_file, store=store, app_env=args.app_env,
                                    record_path=args.record, all_chats=args.all_chats,
                                    owner_user_id=args.owner_user_id, owner=owner)  # type: ignore[arg-type]
    except ServiceError as err:
        print(f"{err.code}: {err}", file=sys.stderr)
        return 1
    # Paths stay in the record file only: an old layout names the session file by the phone number.
    shown = {k: result[k] for k in ("connection_id", "all_chats") if k in result}
    shown["given_back" if args.give_back else "moved_in"] = True
    print(json.dumps(shown, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
