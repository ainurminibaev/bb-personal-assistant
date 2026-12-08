"""Stage 1 tests: AES-256-GCM storage, app credentials, audit log, Unix socket SO_PEERCRED, and tools.yml."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "telegram-account"))
sys.path.insert(0, str(ROOT / "tests"))

import tools  # noqa: E402
from fake_tg_client import FakeTelegramBackend  # noqa: E402
from service.app_credentials import load_app_credentials  # noqa: E402
from service.audit import AuditLogger  # noqa: E402
from service.client_adapter import TgUser  # noqa: E402
from service.crypto_store import EncryptedConnectionStore, generate_key_file, load_key_file  # noqa: E402
from service.models import ChatPermissions, ConnectionRecord, ServiceError  # noqa: E402
from service.unix_server import TelegramIntegrationDispatcher, UnixSocketServer  # noqa: E402


def caller_dict(uid: int, *, chat_kind: str = "person", is_owner: bool = False, is_admin: bool = False) -> dict:
    return {
        "threadId": f"thr_{uid}",
        "rootThreadId": f"thr_{uid}",
        "chatKind": chat_kind,
        "chatId": uid if chat_kind != "group" else -100111222333,
        "topicId": 0,
        "telegramUserId": uid,
        "isOwner": is_owner,
        "isAdmin": is_admin,
        "hasBotAccess": True,
    }


async def send_unix_request(sock_path: Path, payload: dict) -> dict:
    reader, writer = await asyncio.open_unix_connection(str(sock_path))
    try:
        writer.write((json.dumps(payload) + "\n").encode("utf-8"))
        await writer.drain()
        line = await reader.readline()
        return json.loads(line.decode("utf-8"))
    finally:
        writer.close()
        await writer.wait_closed()


class Stage1StorageAndSocketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state_dir = self.base / "state"
        self.key_path = self.base / "telegram.key"
        self.audit_path = self.base / "audit.jsonl"
        generate_key_file(self.key_path)
        self.store = EncryptedConnectionStore(self.state_dir, self.key_path)
        self.audit = AuditLogger(self.audit_path)
        self.backend = FakeTelegramBackend()

    def test_encrypted_storage_persists_across_restart_and_hides_session_at_rest(self) -> None:
        secret_session = "demo_secret_string_session_xyz_987654321"
        rec = ConnectionRecord(
            connection_id="personal-10001",
            mode="personal",
            owner_user_id=10001,
            telegram_user_id=10001,
            session_string=secret_session,
            permissions={"-100222333": ChatPermissions(read=True, write=False, download=False, title="Demo Team")},
            version=1,
            created_at=1_700_000_000,
            updated_at=1_700_000_000,
        )
        saved_path = self.store.save(rec)
        self.assertEqual(saved_path.stat().st_mode & 0o777, 0o600)

        # Raw disk content must not contain plaintext session or chat title.
        raw_bytes = saved_path.read_bytes()
        self.assertNotIn(secret_session.encode("utf-8"), raw_bytes)
        self.assertNotIn(b"Demo Team", raw_bytes)

        # Fresh store instance (simulating service restart) decrypts cleanly.
        restarted_store = EncryptedConnectionStore(self.state_dir, self.key_path)
        loaded = restarted_store.load("personal", 10001)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.session_string, secret_session)
        self.assertTrue(loaded.get_chat_permissions(-100222333).read)
        self.assertFalse(loaded.get_chat_permissions(-100222333).write)

    def test_wrong_key_tampering_and_file_swap_fail_decryption(self) -> None:
        rec = ConnectionRecord(
            connection_id="personal-10001",
            mode="personal",
            owner_user_id=10001,
            telegram_user_id=10001,
            session_string="demo_session_10001",
        )
        path = self.store.save(rec)

        # Wrong key fails AES-GCM authentication tag.
        other_key = self.base / "other.key"
        generate_key_file(other_key)
        wrong_store = EncryptedConnectionStore(self.state_dir, other_key)
        with self.assertRaises(ServiceError) as ctx:
            wrong_store.load("personal", 10001)
        self.assertEqual(ctx.exception.code, "decrypt_failed")

        # Swapping file to another user fails AAD / metadata check.
        swapped = self.state_dir / "personal-20002.enc"
        swapped.write_bytes(path.read_bytes())
        os.chmod(swapped, 0o600)
        with self.assertRaises(ServiceError) as ctx2:
            self.store.load("personal", 20002)
        self.assertEqual(ctx2.exception.code, "integrity_error")

        # Unsafe key permissions are rejected.
        os.chmod(self.key_path, 0o644)
        with self.assertRaises(ServiceError) as ctx3:
            self.store.load("personal", 10001)
        self.assertEqual(ctx3.exception.code, "unsafe_key_permissions")

    def test_app_credentials_loaded_only_from_protected_file(self) -> None:
        creds_file = self.base / "telegram-app.env"
        fake_hash = "a" * 32
        creds_file.write_text(f"TELEGRAM_API_ID=123456\nTELEGRAM_API_HASH={fake_hash}\n", encoding="utf-8")
        os.chmod(creds_file, 0o644)
        with self.assertRaises(ServiceError) as ctx:
            load_app_credentials(creds_file)
        self.assertEqual(ctx.exception.code, "unsafe_creds_permissions")

        os.chmod(creds_file, 0o600)
        creds = load_app_credentials(creds_file)
        self.assertEqual(creds.api_id, 123456)
        self.assertEqual(creds.api_hash, fake_hash)

    def test_app_credentials_accept_systemd_loadcredential_modes(self) -> None:
        creds_dir = self.base / "credentials"
        creds_dir.mkdir()
        creds_file = creds_dir / "telegram-app.env"
        fake_hash = "a" * 32
        creds_file.write_text(f"TELEGRAM_API_ID=123456\nTELEGRAM_API_HASH={fake_hash}\n", encoding="utf-8")
        self.addCleanup(creds_dir.chmod, 0o700)
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(creds_dir)}):
            for dir_mode, file_mode in [(0o500, 0o440), (0o700, 0o400), (0o550, 0o440)]:
                with self.subTest(dir_mode=oct(dir_mode), file_mode=oct(file_mode)):
                    creds_file.chmod(file_mode)
                    creds_dir.chmod(dir_mode)
                    creds = load_app_credentials()
                    self.assertEqual(creds.api_id, 123456)
                    self.assertEqual(creds.api_hash, fake_hash)

    def test_group_readable_app_credentials_outside_systemd_directory_are_rejected(self) -> None:
        creds_dir = self.base / "credentials"
        creds_dir.mkdir(mode=0o700)
        similar_dir = self.base / "credentials-other"
        similar_dir.mkdir()
        outside = similar_dir / "telegram-app.env"
        outside.write_text("TELEGRAM_API_ID=123456\nTELEGRAM_API_HASH=" + "a" * 32 + "\n", encoding="utf-8")
        outside.chmod(0o440)
        (creds_dir / "telegram-app.env").symlink_to(outside)
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(creds_dir)}):
            for path in (outside, creds_dir / ".." / similar_dir.name / outside.name, None):
                with self.subTest(path=path), self.assertRaises(ServiceError) as ctx:
                    load_app_credentials(path)
                self.assertEqual(ctx.exception.code, "unsafe_creds_permissions")

    def test_app_credentials_reject_world_access_and_group_write_inside_systemd_directory(self) -> None:
        creds_dir = self.base / "credentials"
        creds_dir.mkdir(mode=0o700)
        creds_file = creds_dir / "telegram-app.env"
        creds_file.write_text("TELEGRAM_API_ID=123456\nTELEGRAM_API_HASH=" + "a" * 32 + "\n", encoding="utf-8")
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(creds_dir)}):
            for mode in (0o444, 0o460):
                creds_file.chmod(mode)
                with self.subTest(mode=oct(mode)), self.assertRaises(ServiceError) as ctx:
                    load_app_credentials()
                self.assertEqual(ctx.exception.code, "unsafe_creds_permissions")

    def test_encryption_key_accepts_systemd_loadcredential_modes(self) -> None:
        creds_dir = self.base / "credentials"
        creds_dir.mkdir(mode=0o700)
        key_file = creds_dir / "telegram.key"
        expected = generate_key_file(key_file)
        key_file.chmod(0o440)
        creds_dir.chmod(0o550)
        self.addCleanup(creds_dir.chmod, 0o700)
        alias = self.base / "credentials-alias"
        alias.symlink_to(creds_dir, target_is_directory=True)
        for directory in (creds_dir, alias):
            with self.subTest(directory=directory), patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(directory)}):
                self.assertEqual(load_key_file(directory / key_file.name), expected)

    def test_encryption_key_rejects_unsafe_modes_in_systemd_directory(self) -> None:
        creds_dir = self.base / "credentials"
        key_file = creds_dir / "telegram.key"
        generate_key_file(key_file)
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(creds_dir)}):
            for mode in (0o444, 0o460, 0o450):
                key_file.chmod(mode)
                with self.subTest(mode=oct(mode)), self.assertRaises(ServiceError) as ctx:
                    load_key_file(key_file)
                self.assertEqual(ctx.exception.code, "unsafe_key_permissions")

    def test_encryption_key_rejects_group_read_outside_systemd_directory(self) -> None:
        creds_dir = self.base / "credentials"
        creds_dir.mkdir(mode=0o700)
        outside = self.base / "credentials-other" / "telegram.key"
        generate_key_file(outside)
        outside.chmod(0o440)
        symlink = creds_dir / outside.name
        symlink.symlink_to(outside)
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(creds_dir)}):
            for path in (outside, creds_dir / ".." / outside.parent.name / outside.name, symlink):
                with self.subTest(path=path), self.assertRaises(ServiceError) as ctx:
                    load_key_file(path)
                self.assertEqual(ctx.exception.code, "unsafe_key_permissions")

    def test_encryption_key_without_absolute_systemd_directory_stays_strict(self) -> None:
        self.key_path.chmod(0o440)
        for directory in ("", os.path.relpath(self.base)):
            with self.subTest(directory=directory), patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": directory}):
                with self.assertRaises(ServiceError) as ctx:
                    load_key_file(self.key_path)
                self.assertEqual(ctx.exception.code, "unsafe_key_permissions")

    def test_unix_socket_so_peercred_and_anti_spoofing(self) -> None:
        self.backend.add_account("demo_sess_10001", TgUser(id=10001, first_name="Alice"))
        self.store.save(ConnectionRecord(
            connection_id="personal-10001",
            mode="personal",
            owner_user_id=10001,
            telegram_user_id=10001,
            session_string="demo_sess_10001",
            permissions={"-10010": ChatPermissions(read=True, title="Private Notes")},
        ))
        dispatcher = TelegramIntegrationDispatcher(
            store=self.store,
            audit=self.audit,
            client_factory=self.backend.factory,
        )
        sock_path = self.base / "tg.sock"

        async def scenario() -> None:
            server = UnixSocketServer(sock_path, allowed_uids={os.getuid()}, dispatcher=dispatcher)
            await server.start()
            try:
                self.assertEqual(sock_path.stat().st_mode & 0o777, 0o600)

                # Health check passes for allowed UID.
                health = await send_unix_request(sock_path, {"action": "health"})
                self.assertTrue(health["ok"])
                self.assertEqual(health["result"]["status"], "ok")

                # User 20002 tries to spoof user_id=10001 in params -> ignored; gets only own empty state.
                spoof = await send_unix_request(sock_path, {
                    "action": "status",
                    "caller": caller_dict(20002),
                    "params": {"user_id": 10001, "owner_id": 10001, "telegramUserId": 10001, "mode": "personal"},
                })
                self.assertTrue(spoof["ok"])
                self.assertEqual(spoof["result"]["actor_user_id"], 20002)
                self.assertEqual(spoof["result"]["connections"]["personal"]["state"], "not_connected")

                # Unauthorized peer UID is rejected at socket layer.
                with patch("service.unix_server.get_peer_uid", return_value=os.getuid() + 999):
                    denied = await send_unix_request(sock_path, {"action": "health"})
                    self.assertFalse(denied["ok"])
                    self.assertEqual(denied["error"]["code"], "unauthorized_uid")
            finally:
                await server.stop()

        asyncio.run(scenario())

        # Audit log contains metadata only, never session strings or chat titles.
        audit_text = self.audit_path.read_text(encoding="utf-8")
        self.assertIn("unauthorized_uid", audit_text)
        self.assertNotIn("demo_sess_10001", audit_text)
        self.assertNotIn("Private Notes", audit_text)

    def test_systemd_listener_preserves_its_inode_mode_and_peer_check(self) -> None:
        path = self.base / "activated.sock"
        dispatcher = TelegramIntegrationDispatcher(store=self.store, audit=self.audit, client_factory=self.backend.factory)

        async def scenario() -> None:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(path))
                listener.listen()
                path.chmod(0o660)
                original = path.stat()
                # Emulate systemd-owned fd without touching another process or a live unit.
                fd = os.dup(listener.fileno())
                try:
                    with patch.dict(os.environ, {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "1"}), \
                         patch("service.unix_server.SYSTEMD_FIRST_FD", fd, create=True):
                        server = UnixSocketServer(path, {os.getuid()}, dispatcher)
                        await server.start()
                        try:
                            active = path.stat()
                            self.assertEqual(active.st_ino, original.st_ino)
                            self.assertEqual(active.st_mode, original.st_mode)
                            self.assertEqual((active.st_uid, active.st_gid), (original.st_uid, original.st_gid))
                            self.assertTrue((await send_unix_request(path, {"action": "health"}))["ok"])
                            with patch("service.unix_server.get_peer_uid", return_value=os.getuid() + 1):
                                denial = await send_unix_request(path, {"action": "health"})
                            self.assertEqual(denial["error"]["code"], "unauthorized_uid")
                        finally:
                            await server.stop()
                        self.assertEqual(path.stat().st_ino, original.st_ino)
                finally:
                    # Old code ignores the inherited descriptor. Close it in either case.
                    import contextlib
                    with contextlib.suppress(OSError):
                        os.close(fd)
        asyncio.run(scenario())

    def test_tools_yml_registers_telegram_integration_service(self) -> None:
        reg = tools.load(tools.REGISTRY)
        self.assertIn("telegram-integration", reg)
        entry = reg["telegram-integration"]
        self.assertEqual(entry["kind"], "service")
        self.assertEqual(entry["installs"], ["assistant", "employee"])
        self.assertTrue(all(tools.select(reg, kind)[0]["telegram-integration"][0]
                            for kind in ("assistant", "employee")))


if __name__ == "__main__":
    unittest.main()
