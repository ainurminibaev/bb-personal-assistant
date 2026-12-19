"""Core domain models and access-control invariants for the Telegram integration service."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

IntegrationMode = Literal["personal", "shared"]
ChatKind = Literal["owner", "person", "group"]

SPOOFABLE_PARAM_KEYS = frozenset({
    "caller",
    "telegram_user_id",
    "telegramUserId",
    "user_id",
    "userId",
    "owner_id",
    "ownerId",
    "owner_user_id",
    "ownerUserId",
    "actor_id",
    "actorId",
    "is_admin",
    "isAdmin",
    "is_owner",
    "isOwner",
    "has_bot_access",
    "hasBotAccess",
})


class ServiceError(Exception):
    """Structured error returned over the Unix socket protocol."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details) if details else {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        out.update(self.details)
        return out


@dataclass(frozen=True)
class TrustedCaller:
    """Caller identity resolved by BB plugin from telegram-projects RPC (never from LLM args)."""

    thread_id: str
    root_thread_id: str
    chat_kind: ChatKind
    chat_id: int
    topic_id: int
    telegram_user_id: int | None
    is_owner: bool
    is_admin: bool
    has_bot_access: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrustedCaller":
        if not isinstance(data, dict):
            raise ServiceError("invalid_caller", "Caller envelope is required.")
        chat_kind = data.get("chatKind") or data.get("chat_kind")
        if chat_kind not in ("owner", "person", "group"):
            raise ServiceError("invalid_caller", "Unsupported conversation kind.")
        raw_uid = data.get("telegramUserId") if "telegramUserId" in data else data.get("telegram_user_id")
        if raw_uid is not None and (not isinstance(raw_uid, int) or isinstance(raw_uid, bool) or raw_uid <= 0):
            raise ServiceError("invalid_caller", "Invalid telegramUserId.")
        return cls(
            thread_id=str(data.get("threadId") or data.get("thread_id") or ""),
            root_thread_id=str(data.get("rootThreadId") or data.get("root_thread_id") or ""),
            chat_kind=chat_kind,
            chat_id=int(data.get("chatId") if "chatId" in data else data.get("chat_id", 0)),
            topic_id=int(data.get("topicId") if "topicId" in data else data.get("topic_id", 0)),
            telegram_user_id=raw_uid,
            is_owner=bool(data.get("isOwner") if "isOwner" in data else data.get("is_owner", False)),
            is_admin=bool(data.get("isAdmin") if "isAdmin" in data else data.get("is_admin", False)),
            has_bot_access=bool(data.get("hasBotAccess") if "hasBotAccess" in data else data.get("has_bot_access", False)),
        )

    def require_user(self) -> int:
        if self.telegram_user_id is None or self.telegram_user_id <= 0:
            raise ServiceError("caller_unknown", "Cannot identify Telegram caller for this conversation.")
        if not self.has_bot_access:
            raise ServiceError("access_denied", "Caller does not have access to this bot.")
        return self.telegram_user_id


def sanitize_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """Strip any identity-spoofing keys that an LLM might inject into tool arguments."""
    if not isinstance(params, dict):
        return {}
    return {k: v for k, v in params.items() if k not in SPOOFABLE_PARAM_KEYS}


@dataclass
class ChatPermissions:
    """Per-chat permission flags. Default-deny: everything is closed unless explicitly enabled."""

    read: bool = False
    write: bool = False
    download: bool = False
    title: str = ""
    chat_type: str = ""
    def allows(self, flag: Literal["read", "write", "download"]) -> bool:
        return bool(getattr(self, flag, False))

    def to_dict(self) -> dict[str, Any]:
        return {
            "read": bool(self.read),
            "write": bool(self.write),
            "download": bool(self.download),
            "title": self.title,
            "chat_type": self.chat_type,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChatPermissions":
        return cls(
            read=bool(data.get("read", False)),
            write=bool(data.get("write", False)),
            download=bool(data.get("download", False)),
            title=str(data.get("title", "")),
            chat_type=str(data.get("chat_type", "")),
        )


@dataclass
class ConnectionRecord:
    """Single encrypted Telegram connection (personal:<user_id> or shared)."""

    connection_id: str
    mode: IntegrationMode
    owner_user_id: int
    telegram_user_id: int
    session_string: str
    permissions: dict[str, ChatPermissions] = field(default_factory=dict)
    version: int = 1
    created_at: int = 0
    updated_at: int = 0
    # An installation that moved its existing session in (import_session) may open every chat of the account:
    # a chat without its own entry is then readable, writable and downloadable. Wizard connections stay default-deny.
    all_chats: bool = False
    # The session came from the installation, not from a sign-in here: disconnecting forgets it without logging out,
    # so a rollback can give the same session back to its previous owner.
    imported: bool = False

    def get_chat_permissions(self, chat_id: int) -> ChatPermissions:
        explicit = self.permissions.get(str(chat_id))
        if explicit is not None:
            return explicit
        if self.all_chats:
            return ChatPermissions(read=True, write=True, download=True)
        return ChatPermissions()

    def to_dict(self) -> dict[str, Any]:
        return {
            "connection_id": self.connection_id,
            "mode": self.mode,
            "owner_user_id": self.owner_user_id,
            "telegram_user_id": self.telegram_user_id,
            "session_string": self.session_string,
            "permissions": {cid: perms.to_dict() for cid, perms in self.permissions.items()},
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "all_chats": bool(self.all_chats),
            "imported": bool(self.imported),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConnectionRecord":
        perms_raw = data.get("permissions") or {}
        perms = {str(cid): ChatPermissions.from_dict(v) for cid, v in perms_raw.items() if isinstance(v, dict)}
        return cls(
            connection_id=str(data["connection_id"]),
            mode=data["mode"],
            owner_user_id=int(data["owner_user_id"]),
            telegram_user_id=int(data["telegram_user_id"]),
            session_string=str(data["session_string"]),
            permissions=perms,
            version=int(data.get("version", 1)),
            created_at=int(data.get("created_at", 0)),
            updated_at=int(data.get("updated_at", 0)),
            all_chats=bool(data.get("all_chats", False)),
            imported=bool(data.get("imported", False)),
        )


def connection_id_for(mode: IntegrationMode, owner_user_id: int) -> str:
    if mode == "shared":
        return "shared"
    if mode == "personal":
        if owner_user_id <= 0:
            raise ServiceError("invalid_owner", "Personal connection requires a positive user ID.")
        return f"personal-{owner_user_id}"
    raise ServiceError("invalid_mode", f"Unsupported mode: {mode}")
