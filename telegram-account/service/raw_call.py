"""raw_call: any Telegram (MTProto) method by name over the owner's own connection, inside the service.

The owner asked for it (20.12): the agent may run a Telegram command the ordinary actions don't cover, through the
same connection, the session never leaving the service. The rules:

- only the owner's personal connection, only its trusted callers (the owner's private chat, the installation);
- the connection must be open to every chat (the installation's own session): a method may answer about chats it
  does not name, so per-chat rights cannot be kept for it; methods that only read then go freely, unless some chat
  was closed for reading;
- a method that changes something needs `write` on every chat it names, and names at least one: an account-wide
  change has no place to grant it (as execute_write refuses account-wide actions); each one goes into the journal;
- dangerous methods are refused whatever the rights: sign-in and sign-out, sessions and authorizations, account
  deletion, password, phone and e-mail changes, key and token export, takeout, push devices, money;
- chats are given by their numeric id (or "me"), never as ready-made input peers, so every chat is checked;
- the answer is JSON: binary fields are replaced by their length (files go through download_media);
- FLOOD_WAIT works as everywhere else (the account's guard in client_adapter).
"""
from __future__ import annotations

import datetime as _dt
import inspect
import json
import re
from typing import Any

from .models import ServiceError

MAX_RESULT_BYTES = 512 * 1024
MAX_DEPTH = 6

READ_VERBS = ("Get", "Search", "Resolve", "Check", "Fetch", "Is", "Can")
# Named like reads but change something (press a button, publish the location, count a view).
CHANGING_READS = frozenset({
    "messages.GetBotCallbackAnswer",
    "contacts.GetLocated",
    "messages.GetMessagesViews",
    "messages.GetAttachMenuBot",
})
DENIED_NAMESPACES = frozenset({
    "functions",  # wrappers (InvokeWithLayer, InitConnection, InvokeWithTakeout…) can carry any other request
    "auth",       # sign-in, sign-out, authorization export and import, reset of authorizations
    "upload",     # binary file parts: files go through download_media and the attachment path
    "wallet",     # secret phrase
})
DENIED_WORDS = ("Password", "Passkey", "SecureValue", "Takeout", "Authorization", "LoginToken", "BotToken")
ALLOWED_DESPITE_WORDS = frozenset({"account.GetAuthorizations", "account.GetWebAuthorizations"})
DENIED_METHODS = frozenset({
    "account.DeleteAccount",
    "account.SetAccountTTL",
    "account.ChangePhone",
    "account.SendChangePhoneCode",
    "account.SendConfirmPhoneCode",
    "account.ConfirmPhone",
    "account.SendVerifyPhoneCode",
    "account.VerifyPhone",
    "account.SendVerifyEmailCode",
    "account.VerifyEmail",
    "account.InvalidateSignInCodes",
    "account.RegisterDevice",
    "account.UnregisterDevice",
    "account.ResetWebAuthorization",
    "account.ResetWebAuthorizations",
})
MONEY_WORDS = ("Paid", "Star", "Gift", "Invoice", "Payment", "Ton")
MONEY_PARAMS = ("allow_paid_stars", "send_paid_messages_stars", "stars")

_PEER_ANNOTATION = re.compile(r"\bTypeInput(Peer|User|Channel|DialogPeer|NotifyPeer)\b")
# Ready-made empty peers carry no chat: allowed as filler (offset_peer of a listing and the like).
_EMPTY_PEERS = frozenset({"InputPeerEmpty", "InputUserEmpty", "InputChannelEmpty"})


def _telethon():
    from telethon import functions, types, utils  # type: ignore[import-not-found]
    from telethon.tl.tlobject import TLObject, TLRequest  # type: ignore[import-not-found]

    return functions, types, utils, TLObject, TLRequest


def method_class(name: str) -> tuple[str, Any]:
    """`messages.GetHistory` (also with `functions.` in front or `Request` at the end) → its canonical name and class."""
    functions, _types, _utils, _obj, TLRequest = _telethon()
    raw = str(name or "").strip()
    if raw.startswith("functions."):
        raw = raw[len("functions."):]
    if raw.endswith("Request"):
        raw = raw[: -len("Request")]
    if not re.fullmatch(r"(?:[a-z]+\.)?[A-Z][A-Za-z0-9]*", raw):
        raise ServiceError("unknown_method", "method is <namespace>.<Method>, for example messages.GetHistory.")
    ns, _, short = raw.rpartition(".")
    home = getattr(functions, ns, None) if ns else functions
    cls = getattr(home, short + "Request", None) if home is not None else None
    if not (inspect.isclass(cls) and issubclass(cls, TLRequest)):
        raise ServiceError("unknown_method", f"Telegram has no method {raw}.")
    return (raw if ns else f"functions.{short}"), cls


def classify(name: str) -> str:
    """'read' or 'change'; dangerous methods raise ServiceError(raw_call_forbidden)."""
    ns, _, short = name.rpartition(".")
    forbidden = (
        ns in DENIED_NAMESPACES
        or name in DENIED_METHODS
        or (any(w in short for w in DENIED_WORDS) and name not in ALLOWED_DESPITE_WORDS)
    )
    if forbidden:
        raise ServiceError("raw_call_forbidden",
                           f"{name} is not allowed through raw_call (sessions, account, keys and passwords stay with the owner).")
    verb = re.match(r"[A-Z][a-z]*", short)
    if verb and verb.group(0) in READ_VERBS and name not in CHANGING_READS:
        return "read"
    if ns == "payments" or any(w in short for w in MONEY_WORDS):
        raise ServiceError("raw_call_forbidden", f"{name} spends or moves money; only the owner does that.")
    return "change"


class _Builder:
    """Turns JSON params into the request, resolving every chat by id and remembering it as a place."""

    def __init__(self, adapter: Any):
        self.adapter = adapter
        self.places: list[int] = []
        self.functions, self.types, self.utils, self.TLObject, self.TLRequest = _telethon()

    async def build(self, cls: Any, params: dict[str, Any], depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            raise ServiceError("invalid_params", "params are nested too deep.")
        if not isinstance(params, dict):
            raise ServiceError("invalid_params", f"{cls.__name__}: expected an object of parameters.")
        sig = inspect.signature(cls.__init__)
        # A type with no fields of its own (ChannelParticipantsRecent…) shows only the generic *args/**kwargs.
        accepted = {p.name: p for p in sig.parameters.values() if p.name != "self"
                    and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)}
        unknown = sorted(set(params) - set(accepted) - {"_"})
        if unknown:
            raise ServiceError("invalid_params", f"{cls.__name__} has no parameter {', '.join(unknown)}; "
                                                 f"it takes: {', '.join(accepted) or 'nothing'}.")
        for key, value in params.items():
            if key in MONEY_PARAMS and value not in (None, 0, False):
                raise ServiceError("raw_call_forbidden", "Paid messages spend money; only the owner does that.")
        kwargs: dict[str, Any] = {}
        for pname, param in accepted.items():
            if pname not in params:
                if param.default is inspect.Parameter.empty:
                    missing = [n for n, p in accepted.items() if p.default is inspect.Parameter.empty and n not in params]
                    raise ServiceError("invalid_params", f"{cls.__name__} needs {', '.join(missing)}.")
                continue
            kwargs[pname] = await self.value(str(param.annotation), pname, params[pname], depth)
        if "chat_id" in kwargs and type(kwargs["chat_id"]) is int:
            # Basic groups are named by a bare chat_id in some methods; their chat is -chat_id.
            self.places.append(-abs(kwargs["chat_id"]))
        try:
            return cls(**kwargs)
        except (TypeError, ValueError) as exc:
            raise ServiceError("invalid_params", f"{cls.__name__}: {exc}") from exc

    async def value(self, annotation: str, pname: str, value: Any, depth: int) -> Any:
        peer = _PEER_ANNOTATION.search(annotation)
        if peer is not None:
            if isinstance(value, list) and annotation.count("List"):
                return [await self.peer(peer.group(1), pname, v) for v in value]
            return await self.peer(peer.group(1), pname, value)
        if isinstance(value, list):
            return [await self.value(annotation, pname, v, depth) for v in value]
        if isinstance(value, dict):
            return await self.nested(value, depth + 1)
        if "datetime" in annotation and isinstance(value, str):
            try:
                return _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ServiceError("invalid_params", f"{pname}: expected an ISO date.") from exc
        if "bytes" in annotation and value is not None:
            raise ServiceError("invalid_params", f"{pname} is binary; raw_call takes no binary input.")
        if value is None:
            return value
        expected = next((t for t in ("bool", "int", "float", "str") if re.search(rf"\b{t}\b", annotation)), None)
        ok = {"bool": lambda v: type(v) is bool, "int": lambda v: type(v) is int,
              "float": lambda v: type(v) in (int, float), "str": lambda v: isinstance(v, str)}
        if expected is not None and not ok[expected](value):
            raise ServiceError("invalid_params", f"{pname}: expected {expected}.")
        if isinstance(value, (bool, int, float, str)):
            return value
        raise ServiceError("invalid_params", f"{pname}: unsupported value.")

    async def nested(self, value: dict[str, Any], depth: int) -> Any:
        tname = value.get("_")
        if not isinstance(tname, str) or not re.fullmatch(r"(?:types\.)?(?:[a-z]+\.)?[A-Z][A-Za-z0-9]*", tname):
            raise ServiceError("invalid_params", 'A nested object names its Telegram type in "_", e.g. {"_": "InputMessagesFilterPhotos"}.')
        path = tname.removeprefix("types.").split(".")
        cls: Any = self.types
        for part in path:
            cls = getattr(cls, part, None)
        if not (inspect.isclass(cls) and issubclass(cls, self.TLObject)) or issubclass(cls, self.TLRequest):
            raise ServiceError("invalid_params", f"Telegram has no type {tname}.")
        if self._is_peer_object(path[-1]):
            raise ServiceError("invalid_params", "Name a chat by its numeric id (or \"me\"), not by a ready-made input peer.")
        return await self.build(cls, value, depth)

    @staticmethod
    def _is_peer_object(short: str) -> bool:
        if short in _EMPTY_PEERS:
            return False
        return bool(re.fullmatch(r"Input(Peer|User|Channel)[A-Za-z]*|InputDialogPeer[A-Za-z]*|InputNotify[A-Za-z]*", short)) \
            and not short.startswith("InputPeerNotifySettings")

    async def peer(self, kind: str, pname: str, value: Any) -> Any:
        utils, types = self.utils, self.types
        if value == "me":
            entity: Any = types.InputPeerSelf()
            me = await self.adapter.get_me()
            if me is None:
                raise ServiceError("session_revoked", "Telegram session is revoked.")
            chat = int(me.id)
        elif type(value) is int:
            try:
                entity = await self.adapter.resolve_entity(value)
            except ValueError as exc:
                raise ServiceError("chat_not_found", f"{pname}: chat {value} is unknown to this account.") from exc
            chat = int(utils.get_peer_id(entity))
        elif isinstance(value, dict) and value.get("_") in _EMPTY_PEERS:
            return getattr(types, value["_"])()
        else:
            raise ServiceError("invalid_params", f"{pname}: a chat is named by its numeric id or \"me\".")
        self.places.append(chat)
        try:
            if kind == "Peer":
                return utils.get_input_peer(entity)
            if kind == "User":
                return utils.get_input_user(entity)
            if kind == "Channel":
                return utils.get_input_channel(entity)
            if kind == "DialogPeer":
                return utils.get_input_dialog(entity)
            return types.InputNotifyPeer(peer=utils.get_input_peer(entity))
        except TypeError as exc:
            raise ServiceError("invalid_params", f"{pname}: chat {value} is not a {kind.lower()}.") from exc


def to_json(obj: Any) -> Any:
    """The answer as plain JSON: binary fields become their length, dates ISO text."""
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        obj = obj.to_dict()
    if isinstance(obj, dict):
        return {str(k): to_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_json(v) for v in obj]
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return {"_binary_bytes": len(bytes(obj))}
    if isinstance(obj, (_dt.datetime, _dt.date)):
        return obj.isoformat()
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    return str(type(obj).__name__)


async def run(adapter: Any, rec: Any, method: str, params: dict[str, Any]) -> tuple[str, str, list[int], Any]:
    """Check, build and send one request. Returns (method, kind, places, JSON answer)."""
    name, cls = method_class(method)
    kind = classify(name)
    builder = _Builder(adapter)
    request = await builder.build(cls, params or {})
    places = sorted(set(builder.places))
    need = "read" if kind == "read" else "write"
    if not rec.all_chats:
        # A Telegram method may answer about chats it does not name (a dialog list from an offset chat, a global
        # search): per-chat rights cannot be kept for it, so it needs a connection open to every chat.
        raise ServiceError("raw_call_needs_all_chats",
                           "raw_call needs the owner's connection open to every chat (the installation's own session).")
    if kind == "read" and any(not p.allows("read") for p in rec.permissions.values()):
        raise ServiceError("raw_call_read_closed_chats",
                           "Some chats are closed for reading; raw_call reads only on a connection with none closed.")
    if kind == "change" and not places:
        if name == "messages.DeleteMessages":
            # In private chats and basic groups the method names no chat (С140); the checked way has one.
            raise ServiceError("raw_call_no_place",
                               "messages.DeleteMessages names no chat. Delete own messages with tg_account_delete "
                               "(chat_id + message_ids): the service checks they are in that chat and are the account's own.")
        raise ServiceError("raw_call_no_place",
                           f"{name} changes the account without naming a chat; there is no right to allow it.")
    for chat in places:
        if not rec.get_chat_permissions(chat).allows(need):
            raise ServiceError(
                "chat_write_denied" if need == "write" else "chat_read_denied",
                f"{need.capitalize()} permission is not enabled for chat {chat}.",
                details={"needs_setup": True, "setup_reason": "missing_permission", "missing_permission": need,
                         "mode": "personal", "can_setup": True},
            )
    from telethon.errors import RPCError  # type: ignore[import-not-found]

    try:
        answer = await adapter.raw_client()(request)
    except RPCError as exc:
        if type(exc).__name__ in ("AuthKeyUnregisteredError", "SessionRevokedError", "UserDeactivatedError",
                                  "UserDeactivatedBanError", "AuthKeyDuplicatedError"):
            raise ServiceError("session_revoked", "Telegram session is revoked.",
                               details={"needs_setup": True, "setup_reason": "not_connected", "mode": "personal"}) from exc
        raise ServiceError("telegram_rejected", f"Telegram refused {name}: {exc.message} ({type(exc).__name__}).") from exc
    result = to_json(answer)
    if len(json.dumps(result, ensure_ascii=False)) > MAX_RESULT_BYTES:
        raise ServiceError("result_too_large", f"The answer of {name} is over {MAX_RESULT_BYTES // 1024} KB; narrow the request (limit, ids).")
    return name, kind, places, result
