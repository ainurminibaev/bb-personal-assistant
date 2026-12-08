"""Authenticated AES-256-GCM per-connection encrypted storage."""
from __future__ import annotations

import base64
import json
import os
import secrets
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .credential_files import has_safe_credential_permissions
from .models import ConnectionRecord, IntegrationMode, ServiceError, connection_id_for

ENVELOPE_VERSION = 1
NONCE_BYTES = 12
KEY_BYTES = 32


def generate_key_file(key_path: Path) -> bytes:
    """Create a 256-bit random key file with strict 0600 permissions."""
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(KEY_BYTES)
    encoded = base64.b64encode(key).decode("ascii") + "\n"
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encoded.encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(key_path, 0o600)
    return key


def load_key_file(key_path: Path) -> bytes:
    """Load and validate 256-bit encryption key, rejecting unsafe file permissions."""
    if not key_path.is_file():
        raise ServiceError("key_missing", "Encryption key file is missing.")
    key_path = key_path.resolve(strict=True)
    if not has_safe_credential_permissions(key_path):
        raise ServiceError("unsafe_key_permissions", "Encryption key must not be readable by group or others.")
    raw = key_path.read_text(encoding="ascii").strip()
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise ServiceError("invalid_key", "Encryption key is not valid base64.") from exc
    if len(key) != KEY_BYTES:
        raise ServiceError("invalid_key", f"Encryption key must be {KEY_BYTES} bytes.")
    return key


def _aad_for(connection_id: str, mode: str, owner_user_id: int) -> bytes:
    return f"vallis-tg:v{ENVELOPE_VERSION}:{connection_id}:{mode}:{owner_user_id}".encode("utf-8")


class EncryptedConnectionStore:
    """Stores one AES-256-GCM encrypted file per connection in a 0700 state directory."""

    def __init__(self, state_dir: Path, key_path: Path):
        self.state_dir = Path(state_dir)
        self.key_path = Path(key_path)
        self._ensure_state_dir()

    def _ensure_state_dir(self) -> None:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.state_dir.stat().st_mode & 0o077:
            raise ServiceError("unsafe_state_dir", "State directory must have permissions 0700.")

    def _file_for(self, connection_id: str) -> Path:
        if not connection_id or "/" in connection_id or "\\" in connection_id or ".." in connection_id:
            raise ServiceError("invalid_connection_id", "Unsafe connection identifier.")
        return self.state_dir / f"{connection_id}.enc"

    def _cipher(self) -> AESGCM:
        return AESGCM(load_key_file(self.key_path))

    def save(self, record: ConnectionRecord) -> Path:
        self._ensure_state_dir()
        aesgcm = self._cipher()
        nonce = secrets.token_bytes(NONCE_BYTES)
        aad = _aad_for(record.connection_id, record.mode, record.owner_user_id)
        plaintext = json.dumps(record.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ciphertext = aesgcm.encrypt(nonce, plaintext, aad)
        envelope = {
            "v": ENVELOPE_VERSION,
            "connection_id": record.connection_id,
            "mode": record.mode,
            "owner_user_id": record.owner_user_id,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ct": base64.b64encode(ciphertext).decode("ascii"),
        }
        target = self._file_for(record.connection_id)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.state_dir, prefix=".tmp-", delete=False, encoding="utf-8") as fh:
                tmp_path = fh.name
                os.chmod(tmp_path, 0o600)
                json.dump(envelope, fh, separators=(",", ":"))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target)
            os.chmod(target, 0o600)
            tmp_path = None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
        return target

    def load(self, mode: IntegrationMode, owner_user_id: int = 0) -> ConnectionRecord | None:
        cid = connection_id_for(mode, owner_user_id)
        return self.load_by_id(cid, expected_mode=mode, expected_owner=owner_user_id if mode == "personal" else None)

    def load_by_id(
        self,
        connection_id: str,
        *,
        expected_mode: IntegrationMode | None = None,
        expected_owner: int | None = None,
    ) -> ConnectionRecord | None:
        self._ensure_state_dir()
        path = self._file_for(connection_id)
        if not path.is_file():
            return None
        if path.stat().st_mode & 0o077:
            raise ServiceError("unsafe_connection_file", "Connection file must have permissions 0600.")
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ServiceError("corrupt_connection", "Connection file is corrupt.") from exc
        if envelope.get("v") != ENVELOPE_VERSION:
            raise ServiceError("unsupported_envelope", "Unsupported encrypted connection version.")
        env_cid = str(envelope.get("connection_id") or "")
        env_mode = str(envelope.get("mode") or "")
        env_owner = int(envelope.get("owner_user_id") or 0)
        if env_cid != connection_id:
            raise ServiceError("integrity_error", "Connection filename does not match envelope.")
        if expected_mode is not None and env_mode != expected_mode:
            raise ServiceError("integrity_error", "Connection mode mismatch.")
        if expected_owner is not None and env_owner != expected_owner:
            raise ServiceError("integrity_error", "Connection owner mismatch.")

        aesgcm = self._cipher()
        try:
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ct = base64.b64decode(envelope["ct"], validate=True)
            aad = _aad_for(env_cid, env_mode, env_owner)
            plaintext = aesgcm.decrypt(nonce, ct, aad)
        except InvalidTag as exc:
            raise ServiceError("decrypt_failed", "Failed to decrypt connection: invalid key or tampered file.") from exc
        except Exception as exc:
            raise ServiceError("corrupt_connection", "Invalid encrypted payload.") from exc

        data = json.loads(plaintext.decode("utf-8"))
        rec = ConnectionRecord.from_dict(data)
        if rec.connection_id != connection_id or rec.mode != env_mode or rec.owner_user_id != env_owner:
            raise ServiceError("integrity_error", "Decrypted metadata does not match envelope.")
        return rec

    def delete(self, connection_id: str) -> bool:
        path = self._file_for(connection_id)
        if not path.exists():
            return False
        path.unlink()
        return True

    def list_ids(self) -> list[str]:
        self._ensure_state_dir()
        return sorted(p.stem for p in self.state_dir.glob("*.enc") if p.is_file())
