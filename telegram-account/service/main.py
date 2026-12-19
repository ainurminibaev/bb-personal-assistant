"""Entrypoint for the isolated Vallis Telegram integration daemon (vallis-tg)."""
from __future__ import annotations

import asyncio
import os
import pwd
import signal
from pathlib import Path

from .app_credentials import load_app_credentials
from .audit import AuditLogger
from .client_adapter import TelethonAdapter
from .crypto_store import EncryptedConnectionStore, load_key_file
from .operations_read import ReadOperations
from .operations_write import WriteOperations
from .permissions import PermissionManager
from .shared_clients import SharedClients
from .unix_server import TelegramIntegrationDispatcher, UnixSocketServer
from .watch_hub import WatchHub
from .wizard import WizardHttpServer, WizardManager


def _resolve_key_path() -> Path:
    creds_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if creds_dir:
        candidate = Path(creds_dir) / "telegram.key"
        if candidate.is_file():
            return candidate
    return Path(os.environ.get("VALLIS_TG_KEY_FILE", "/etc/vallis-integrations/telegram.key"))


def _resolve_allowed_uids() -> set[int]:
    raw = os.environ.get("VALLIS_TG_ALLOWED_UIDS", "").strip()
    if raw:
        return {int(x.strip()) for x in raw.split(",") if x.strip().isdecimal()}
    bb_user = os.environ.get("VALLIS_TG_CLIENT_USER", "").strip()
    if bb_user:
        return {pwd.getpwnam(bb_user).pw_uid}
    return {os.getuid()}


async def run_service() -> None:
    state_dir = Path(os.environ.get("VALLIS_TG_STATE", "/var/lib/vallis-integrations/telegram"))
    socket_path = Path(os.environ.get("VALLIS_TG_SOCKET", "/run/vallis-integrations/telegram.sock"))
    download_root = Path(os.environ.get("VALLIS_TG_DOWNLOADS", str(state_dir / "downloads")))
    public_origin = os.environ.get("VALLIS_TG_PUBLIC_ORIGIN", "https://localhost")
    wizard_host = os.environ.get("VALLIS_TG_WIZARD_HOST", "127.0.0.1")
    wizard_port = int(os.environ.get("VALLIS_TG_WIZARD_PORT", "18341"))

    creds = load_app_credentials()
    key_path = _resolve_key_path()
    load_key_file(key_path)  # Do not advertise readiness with an invalid key.
    store = EncryptedConnectionStore(state_dir, key_path)
    audit = AuditLogger(state_dir / "audit.jsonl")

    def new_client(session_string: str) -> TelethonAdapter:
        # Every FLOOD_WAIT goes to the audit log once; the account's requests stop until it passes.
        return TelethonAdapter(creds.api_id, creds.api_hash, session_string, on_flood=lambda seconds, what=None: audit.record(
            actor_user_id=None, action="telegram", outcome="flood_wait", reason=f"{seconds}s" + (f" {what}" if what else "")))

    # One connection per account for every operation and for the subscriptions (С29); new logins stay separate.
    clients = SharedClients(new_client, linger=float(os.environ.get("VALLIS_TG_LINGER", "120")))
    client_factory = clients.factory

    # An installation that moved its existing session in runs without the sign-in page (no public origin).
    sign_in = os.environ.get("VALLIS_TG_WIZARD", "on").strip().lower() not in ("off", "0", "no")
    wizard = WizardManager(
        store=store,
        audit=audit,
        client_factory=new_client,
        public_origin=public_origin,
    ) if sign_in else None
    permissions = PermissionManager(store=store, audit=audit, client_factory=client_factory)
    reader = ReadOperations(
        store=store,
        audit=audit,
        client_factory=client_factory,
        download_root=download_root,
    )
    writer = WriteOperations(
        store=store,
        audit=audit,
        client_factory=client_factory,
        reader=reader,
    )
    watch_hub = WatchHub(audit=audit, reader=reader, clients=clients)
    dispatcher = TelegramIntegrationDispatcher(
        store=store,
        audit=audit,
        client_factory=client_factory,
        wizard=wizard,
        permissions=permissions,
        reader=reader,
        writer=writer,
        watch_hub=watch_hub,
    )

    async def housekeeping() -> None:
        # Chats nobody polled for a while stop being watched; an account with none gives its connection back.
        while True:
            await asyncio.sleep(60)
            try:
                await watch_hub.expire()
            except Exception:  # noqa: BLE001 — housekeeping never stops the service
                audit.record(actor_user_id=None, action="watch_expire", outcome="error")

    unix_srv = UnixSocketServer(socket_path, _resolve_allowed_uids(), dispatcher)
    http_srv = WizardHttpServer(wizard, host=wizard_host, port=wizard_port) if wizard is not None else None
    if http_srv is not None:
        await http_srv.start()
    try:
        await unix_srv.start()
        keeper = asyncio.create_task(housekeeping())
        try:
            stop_event = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, stop_event.set)
            await stop_event.wait()
        finally:
            keeper.cancel()
            await unix_srv.stop()
            await clients.close_all()
    finally:
        if http_srv is not None:
            await http_srv.stop()


if __name__ == "__main__":
    asyncio.run(run_service())
