"""Unread reactions and mentions of an account: count them and clear them without touching read status.

The official API marks them read only per scope — messages.readReactions / messages.readMentions (peer[, top_msg_id]):
a whole chat or one forum topic. So:

    audit      count only, nothing changes
    clear-all  clear every scope (once); peer — only one chat
    auto       clear only the scopes where EVERY unread reaction/mention is older than min_age, sits on a read
               message, and a mention is not on an unplayed voice or round video

A reaction's time is the reaction's own date; a mention's time is its message's date. The chat's read status
(unread_count, read_inbox_max_id, unread_mark) is compared before and after each clearing. The report holds only
aggregated numbers, no names and no texts.

Moved here from the owner's assistant's script (reactions.py) when its session moved into the service: the service
is the session's only client, so the clean-up runs over the service's connection. A FLOOD_WAIT is not slept through
here (the account's FloodGuard stops this kind of request meanwhile); the next scheduled run continues.
"""
from __future__ import annotations

import asyncio
import contextvars
import datetime
from typing import Any

from telethon import errors
from telethon.tl import functions as F, types as T

UTC = datetime.timezone.utc
KINDS = ("reactions", "mentions")
MODES = ("audit", "auto", "clear-all")
CTR = {"reactions": "unread_reactions_count", "mentions": "unread_mentions_count"}
TRANSIENT = (errors.ServerError, errors.TimedOutError)  # RpcCallFailError and other 5xx
RETRIES, RETRY_PAUSE = 3, 20
# A whole-account pass makes many requests; a short FLOOD_WAIT is waited out in full (the account's guard has
# logged it and lets nothing out meanwhile), then the same request goes once more. A long wait, or more waiting
# than the budget per run, ends the run with FLOOD_WAIT as before.
# Gentle on the account: a pause before every request, and the pass stops after TIME_CAP and reports it;
# the next hourly run goes on. The dialog list comes from the account's shared list when the service has one.
PACE, TIME_CAP = 0.3, 600.0
_pace: contextvars.ContextVar[float] = contextvars.ContextVar("cleanup_pace", default=0.0)
FLOOD_PAUSE_MAX, FLOOD_BUDGET = 60, 600  # the owner's hourly pass already spends ~4 min in such waits
_waited: contextvars.ContextVar[list[int]] = contextvars.ContextVar("flood_waited")


def flood_seconds(exc: BaseException) -> int | None:
    if isinstance(exc, errors.FloodWaitError) or type(exc).__name__ == "FloodWait":
        return int(getattr(exc, "seconds", 0) or 0) or None
    return None


def now() -> datetime.datetime:
    return datetime.datetime.now(UTC)


async def retrying(fn):
    """Up to RETRIES attempts on a temporary Telegram error; a short FLOOD_WAIT within the run's budget is
    waited out once per wait; anything else goes up at once."""
    attempt = 0
    while True:
        try:
            return await fn()
        except TRANSIENT:
            attempt += 1
            if attempt >= RETRIES:
                raise
            await asyncio.sleep(RETRY_PAUSE * attempt)
        except Exception as exc:
            seconds = flood_seconds(exc)
            waited = _waited.get(None)
            if seconds is None or waited is None or seconds > FLOOD_PAUSE_MAX or sum(waited) + seconds > FLOOD_BUDGET:
                raise
            waited.append(seconds)
            await asyncio.sleep(seconds + 1)


async def call(c, req):
    pause = _pace.get()
    if pause:
        await asyncio.sleep(pause)
    return await retrying(lambda: c(req))


async def all_dialogs(c):
    return await retrying(lambda: c.get_dialogs(limit=None))


def voice_or_round(m) -> bool:
    """A voice or round video message: playing it is visible to the sender."""
    media = getattr(m, "media", None)
    if media is None:
        return False
    if getattr(media, "voice", False) or getattr(media, "round", False):
        return True
    doc = getattr(media, "document", None)
    return any(getattr(a, "voice", False) or getattr(a, "round_message", False)
               for a in (getattr(doc, "attributes", None) or []))


async def dialog_state(c, input_peer):
    r = await call(c, F.messages.GetPeerDialogsRequest(peers=[T.InputDialogPeer(input_peer)]))
    d = r.dialogs[0]
    return {"unread_count": d.unread_count, "read_inbox_max_id": d.read_inbox_max_id,
            "unread_mark": bool(d.unread_mark), "reactions": d.unread_reactions_count,
            "mentions": d.unread_mentions_count}


def topics_request(name, channel, **kw):
    """Forum topic requests moved from channels.* (peer "channel") to messages.* (peer "peer") in newer layers."""
    if hasattr(F.messages, name):
        return getattr(F.messages, name)(peer=channel, **kw)
    return getattr(F.channels, name)(channel=channel, **kw)


async def topic_state(c, channel, topic_id):
    r = await call(c, topics_request("GetForumTopicsByIDRequest", channel, topics=[topic_id]))
    t = r.topics[0]
    return {"unread_count": t.unread_count, "read_inbox_max_id": t.read_inbox_max_id,
            "unread_mark": False, "reactions": t.unread_reactions_count,
            "mentions": t.unread_mentions_count}


async def topics_of(c, channel):
    out, off_date, off_id, off_topic = [], None, 0, 0
    while True:
        r = await call(c, topics_request(
            "GetForumTopicsRequest", channel, offset_date=off_date, offset_id=off_id, offset_topic=off_topic, limit=100))
        out += [t for t in r.topics if isinstance(t, T.ForumTopic)]
        if not r.topics or len(out) >= r.count:
            return out
        last = r.topics[-1]
        if last.id == off_topic:
            return out
        off_topic, off_id = last.id, last.top_message
        msgs = {m.id: m for m in r.messages}
        off_date = msgs[last.top_message].date if last.top_message in msgs else None


async def unread_messages(c, kind, input_peer, top_msg_id=None):
    """Every message with unread reactions/mentions in the scope (paged)."""
    Req = F.messages.GetUnreadReactionsRequest if kind == "reactions" else F.messages.GetUnreadMentionsRequest
    seen, offset_id = {}, 0
    while True:
        r = await call(c, Req(peer=input_peer, offset_id=offset_id, add_offset=0, limit=100,
                              max_id=0, min_id=0, top_msg_id=top_msg_id))
        msgs = [m for m in getattr(r, "messages", []) if getattr(m, "id", None)]
        new = [m for m in msgs if m.id not in seen]
        for m in new:
            seen[m.id] = m
        if not new or len(msgs) < 100:
            return list(seen.values())
        offset_id = min(m.id for m in msgs)


def judge(kind, messages, read_inbox_max_id, min_age):
    s = {"messages": len(messages), "items": 0, "young": 0, "undated": 0,
         "unread_message": 0, "unverifiable": 0, "media_unread": 0}
    cutoff = now() - min_age
    for m in messages:
        if (not m.out) and m.id > read_inbox_max_id:
            s["unread_message"] += 1
        if kind == "reactions":
            rr = getattr(getattr(m, "reactions", None), "recent_reactions", None) or []
            dates = [x.date for x in rr if x.unread]
            if not dates:
                s["unverifiable"] += 1
        else:
            dates = [m.date]
            # media_unread is set on every unread mention; it means unplayed content only for voice and round video
            if getattr(m, "media_unread", False) and voice_or_round(m):
                s["media_unread"] += 1
        for d in dates:
            s["items"] += 1
            if d is None:
                s["undated"] += 1
            elif d > cutoff:
                s["young"] += 1
    ok = (s["messages"] > 0 and not any(s[k] for k in
          ("young", "undated", "unread_message", "unverifiable", "media_unread")))
    return ok, s


async def read_scope(c, kind, input_peer, top_msg_id=None):
    Req = F.messages.ReadReactionsRequest if kind == "reactions" else F.messages.ReadMentionsRequest
    calls = 0
    while True:
        r = await call(c, Req(peer=input_peer, top_msg_id=top_msg_id))
        calls += 1
        if not getattr(r, "offset", 0) or calls > 50:
            return calls


def kind_of(ent):
    if isinstance(ent, T.User):
        return "bot" if ent.bot else "user"
    if isinstance(ent, T.Chat):
        return "group"
    return "forum" if getattr(ent, "forum", False) else ("channel" if ent.broadcast else "supergroup")


async def totals(c, dialogs=None):
    """Unread counters over the account; from an already loaded dialog list when given (the list is the costly
    request: Telegram answered repeated full loads with FLOOD_WAIT on the stand)."""
    t = {k: 0 for k in KINDS}
    t.update({k + "_dialogs": 0 for k in KINDS})
    for d in dialogs if dialogs is not None else await all_dialogs(c):
        for k in KINDS:
            v = getattr(d.dialog, CTR[k])
            if v:
                t[k] += v
                t[k + "_dialogs"] += 1
    return t


async def cleanup(c, *, mode: str = "audit", kinds: list[str] | None = None, min_age_minutes: int = 60,
                  dry_run: bool = False, peer: int | None = None, verbose: bool = False,
                  dialogs: list[Any] | None = None, pace: float = PACE, time_cap: float = TIME_CAP) -> dict[str, Any]:
    kinds = [k for k in (kinds or list(KINDS)) if k in KINDS]
    waited: list[int] = []
    _waited.set(waited)
    _pace.set(pace)
    import time as _time
    deadline = _time.monotonic() + time_cap
    stopped = False
    report: dict[str, Any] = {"mode": mode, "kinds": kinds, "at": now().isoformat(timespec="seconds"),
                              "min_age_min": min_age_minutes, "dry_run": dry_run, "peer_filter": bool(peer)}
    if dialogs is None:
        dialogs = await all_dialogs(c)
    report["before"] = await totals(c, dialogs)
    min_age = datetime.timedelta(minutes=min_age_minutes)
    items = []
    for d in dialogs:
        if _time.monotonic() > deadline:
            stopped = True
            break
        ent = d.entity
        if peer and ent.id != peer:
            continue
        need = [k for k in kinds if getattr(d.dialog, CTR[k])]
        if not need:
            continue
        ip = await c.get_input_entity(ent)
        forum = getattr(ent, "forum", False)
        tlist = await topics_of(c, ent) if forum else [None]
        for topic in tlist:
            for k in need:
                cnt = getattr(topic, CTR[k]) if topic else getattr(d.dialog, CTR[k])
                if not cnt:
                    continue
                top = topic.id if topic else None
                rim = topic.read_inbox_max_id if topic else d.dialog.read_inbox_max_id
                msgs = await unread_messages(c, k, ip, top)
                ok, st = judge(k, msgs, rim, min_age)
                ok = ok and cnt == len(msgs)
                item = {"kind": k, "chat": kind_of(ent) + ("-topic" if topic else ""),
                        "counter": cnt, **st, "eligible": ok, "action": "none"}
                do = mode == "clear-all" or (mode == "auto" and ok)
                if do and not dry_run:
                    state = (lambda t=topic: topic_state(c, ent, t.id)) if topic else (lambda: dialog_state(c, ip))
                    before = await state()
                    if mode == "auto" and before[k] != cnt:
                        item["action"] = "skipped-changed"
                        items.append(item)
                        continue
                    item["calls"] = await read_scope(c, k, ip, top)
                    after = await state()
                    item["action"] = "cleared"
                    item["message_status_preserved"] = all(
                        before[x] == after[x] for x in ("unread_count", "read_inbox_max_id", "unread_mark"))
                    item["counter_before_after"] = [before[k], after[k]]
                elif do:
                    item["action"] = "would-clear"
                items.append(item)
    # Not a second full dialog list: what was cleared is subtracted from the counters seen before.
    report["after"] = after = dict(report["before"])
    for i in items:
        if i["action"] == "cleared":
            after[i["kind"]] = max(0, after[i["kind"]] - i["counter"])
    report["after_estimated"] = any(i["action"] == "cleared" for i in items)
    report["stopped_early"] = stopped
    report["scopes"] = len(items)
    report["eligible_scopes"] = sum(i["eligible"] for i in items)
    report["cleared_scopes"] = sum(i["action"] == "cleared" for i in items)
    report["cleared_by_kind"] = {k: sum(i["counter"] for i in items if i["kind"] == k and i["action"] == "cleared")
                                 for k in kinds}
    report["status_violations"] = sum(i.get("message_status_preserved") is False for i in items)
    report["flood_waits_s"] = waited
    report["items"] = items if verbose else None
    return report
