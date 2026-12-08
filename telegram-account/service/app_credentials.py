"""Load Telegram application credentials (api_id/api_hash) from system credentials outside git."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .credential_files import has_safe_credential_permissions
from .models import ServiceError


@dataclass(frozen=True)
class TelegramAppCredentials:
    api_id: int
    api_hash: str


def _parse_env_lines(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        values[key] = val
    return values


def resolve_credentials_path(explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        return Path(explicit_path)
    creds_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if creds_dir:
        candidate = Path(creds_dir) / "telegram-app.env"
        if candidate.is_file():
            return candidate
    env_path = os.environ.get("VALLIS_TG_APP_CREDS")
    if env_path:
        return Path(env_path)
    return Path("/etc/vallis-integrations/telegram-app.env")


def load_app_credentials(creds_path: Path | None = None) -> TelegramAppCredentials:
    path = resolve_credentials_path(creds_path)
    if not path.is_file():
        raise ServiceError("app_creds_missing", "Telegram application credentials file is not configured.")
    path = path.resolve(strict=True)
    if not has_safe_credential_permissions(path):
        raise ServiceError("unsafe_creds_permissions", "Application credentials file must not be world/group readable.")
    data = _parse_env_lines(path.read_text(encoding="utf-8"))
    raw_id = data.get("TELEGRAM_API_ID") or data.get("API_ID") or ""
    raw_hash = (data.get("TELEGRAM_API_HASH") or data.get("API_HASH") or "").strip()
    if not raw_id.isascii() or not raw_id.isdecimal() or int(raw_id) <= 0:
        raise ServiceError("invalid_app_creds", "Invalid TELEGRAM_API_ID in credentials file.")
    if len(raw_hash) != 32 or any(ch not in "0123456789abcdefABCDEF" for ch in raw_hash):
        raise ServiceError("invalid_app_creds", "Invalid TELEGRAM_API_HASH in credentials file.")
    return TelegramAppCredentials(api_id=int(raw_id), api_hash=raw_hash)
