"""reactions_cleanup: choosing scopes, dry-run and the report (moved from the assistant's reactions.py). No Telegram."""
import asyncio
import datetime
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

UTC = datetime.timezone.utc
SECRET = "Секретное Имя Чата"


def _req(name):
    class Req:
        def __init__(self, **kw):
            self.__dict__.update(kw)
    Req.__name__ = name
    return Req


class User:
    def __init__(self, id, bot=False):
        self.id, self.bot, self.title, self.first_name = id, bot, SECRET, SECRET


class Chat:
    pass


class Channel:
    def __init__(self, id, forum=False, broadcast=False):
        self.id, self.forum, self.broadcast, self.title = id, forum, broadcast, SECRET


class ForumTopic:
    pass


class FloodWaitError(Exception):
    seconds = 0


class ServerError(Exception):
    pass


class RpcCallFailError(ServerError):
    pass


class TimedOutError(Exception):
    pass


functions = types.SimpleNamespace(
    # The pinned Telethon (1.46): forum topic requests live in messages.* and take "peer".
    messages=types.SimpleNamespace(**{n: _req(n) for n in (
        "GetPeerDialogsRequest", "GetUnreadReactionsRequest", "GetUnreadMentionsRequest",
        "ReadReactionsRequest", "ReadMentionsRequest", "GetForumTopicsRequest", "GetForumTopicsByIDRequest")}),
    channels=types.SimpleNamespace(),
)
ttypes = types.SimpleNamespace(User=User, Chat=Chat, Channel=Channel, ForumTopic=ForumTopic,
                               InputDialogPeer=_req("InputDialogPeer"))
fakes = {
    "telethon": types.SimpleNamespace(errors=types.SimpleNamespace(
        FloodWaitError=FloodWaitError, ServerError=ServerError, TimedOutError=TimedOutError)),
    "telethon.tl": types.SimpleNamespace(functions=functions, types=ttypes),
}
spec = importlib.util.spec_from_file_location(
    "reactions_cleanup_under_test", Path(__file__).resolve().parents[1] / "telegram-account/service/reactions_cleanup.py")
reactions = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, fakes):
    spec.loader.exec_module(reactions)

OLD = datetime.datetime.now(UTC) - datetime.timedelta(hours=3)
NEW = datetime.datetime.now(UTC) - datetime.timedelta(minutes=5)
HOUR = datetime.timedelta(minutes=60)


def reaction_msg(id, dates, out=False):
    rr = [types.SimpleNamespace(date=d, unread=True) for d in dates]
    return types.SimpleNamespace(id=id, out=out, date=OLD, media_unread=False,
                                 reactions=types.SimpleNamespace(recent_reactions=rr),
                                 message=SECRET)


def mention_msg(id, date=OLD, media_unread=True, media=None):
    # Telegram ставит media_unread на каждое непрочитанное упоминание
    return types.SimpleNamespace(id=id, out=False, date=date, media_unread=media_unread,
                                 media=media, message=SECRET)


def doc_media(**attr):
    return types.SimpleNamespace(document=types.SimpleNamespace(
        attributes=[types.SimpleNamespace(**attr)]))


class TopicRequestTests(unittest.TestCase):
    def test_topic_requests_follow_the_installed_telethon(self):
        req = reactions.topics_request("GetForumTopicsByIDRequest", "forum", topics=[7])
        self.assertIs(type(req), functions.messages.GetForumTopicsByIDRequest)
        self.assertEqual((req.peer, req.topics), ("forum", [7]))
        old = types.SimpleNamespace(GetForumTopicsRequest=_req("GetForumTopicsRequest"))
        with patch.object(reactions.F, "messages", types.SimpleNamespace()), patch.object(reactions.F, "channels", old):
            req = reactions.topics_request("GetForumTopicsRequest", "forum", limit=100)
        self.assertEqual((req.channel, req.limit), ("forum", 100))


class JudgeTests(unittest.TestCase):
    def test_old_reactions_on_read_messages_are_eligible(self):
        ok, s = reactions.judge("reactions", [reaction_msg(5, [OLD]), reaction_msg(6, [OLD, OLD])], 10, HOUR)
        self.assertTrue(ok)
        self.assertEqual((s["messages"], s["items"]), (2, 3))

    def test_one_young_reaction_blocks_whole_scope(self):
        ok, s = reactions.judge("reactions", [reaction_msg(5, [OLD]), reaction_msg(6, [OLD, NEW])], 10, HOUR)
        self.assertFalse(ok)
        self.assertEqual(s["young"], 1)

    def test_reaction_on_unread_incoming_message_blocks(self):
        ok, s = reactions.judge("reactions", [reaction_msg(11, [OLD])], 10, HOUR)
        self.assertFalse(ok)
        self.assertEqual(s["unread_message"], 1)

    def test_own_outgoing_message_above_read_mark_is_not_unread(self):
        ok, _ = reactions.judge("reactions", [reaction_msg(11, [OLD], out=True)], 10, HOUR)
        self.assertTrue(ok)

    def test_reaction_without_unread_date_is_unverifiable(self):
        ok, s = reactions.judge("reactions", [reaction_msg(5, [])], 10, HOUR)
        self.assertFalse(ok)
        self.assertEqual(s["unverifiable"], 1)

    def test_empty_scope_is_not_eligible(self):
        self.assertFalse(reactions.judge("reactions", [], 10, HOUR)[0])

    def test_old_text_mention_on_read_message_is_eligible_despite_media_unread(self):
        ok, s = reactions.judge("mentions", [mention_msg(5), mention_msg(6, media=doc_media(w=1))], 10, HOUR)
        self.assertTrue(ok)
        self.assertEqual(s["media_unread"], 0)

    def test_mention_on_unplayed_voice_or_round_video_blocks(self):
        for media in (doc_media(voice=True), doc_media(round_message=True),
                      types.SimpleNamespace(voice=True), types.SimpleNamespace(round=True)):
            ok, s = reactions.judge("mentions", [mention_msg(5, media=media)], 10, HOUR)
            self.assertFalse(ok)
            self.assertEqual(s["media_unread"], 1)

    def test_played_voice_mention_is_eligible(self):
        ok, _ = reactions.judge("mentions", [mention_msg(5, media_unread=False, media=doc_media(voice=True))], 10, HOUR)
        self.assertTrue(ok)

    def test_young_mention_blocks(self):
        ok, s = reactions.judge("mentions", [mention_msg(5, date=NEW)], 10, HOUR)
        self.assertFalse(ok)
        self.assertEqual(s["young"], 1)


class FakeClient:
    """Два чата: личный с ботом (старая реакция, годится) и форум с темой (свежая)."""

    def __init__(self):
        self.requests = []
        bot = User(987654321, bot=True)
        forum = Channel(876543219, forum=True)
        self.dialogs = [
            types.SimpleNamespace(entity=bot, dialog=types.SimpleNamespace(
                unread_reactions_count=1, unread_mentions_count=0, read_inbox_max_id=50)),
            types.SimpleNamespace(entity=forum, dialog=types.SimpleNamespace(
                unread_reactions_count=1, unread_mentions_count=0, read_inbox_max_id=50)),
        ]
        topic = ForumTopic()
        topic.id, topic.top_message, topic.read_inbox_max_id = 7, 7, 50
        topic.unread_reactions_count, topic.unread_mentions_count = 1, 0
        self.topic = topic

    async def start(self):
        return self


    async def disconnect(self):
        pass

    async def get_input_entity(self, ent):
        return ent

    async def get_dialogs(self, limit=None):
        self.requests.append("GetDialogs")
        return list(self.dialogs)

    async def __call__(self, req):
        name = type(req).__name__
        self.requests.append(name)
        if name == "GetForumTopicsRequest":
            return types.SimpleNamespace(topics=[self.topic], count=1, messages=[])
        if name == "GetUnreadReactionsRequest":
            date = NEW if req.top_msg_id else OLD
            return types.SimpleNamespace(messages=[reaction_msg(10, [date])])
        if name == "GetUnreadMentionsRequest":
            return types.SimpleNamespace(messages=[])
        raise AssertionError("unexpected request " + name)


def run(mode, dry_run, verbose=True, **kw):
    client = FakeClient()
    kw.setdefault("pace", 0)
    report = asyncio.run(reactions.cleanup(client, mode=mode, kinds=["reactions", "mentions"], min_age_minutes=60,
                                           dry_run=dry_run, verbose=verbose, **kw))
    out = json.dumps(report, ensure_ascii=False)
    return (1 if report["status_violations"] else 0), client, out


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []

        async def sleep(sec):
            self.sleeps.append(sec)
        p = patch.object(reactions.asyncio, "sleep", sleep)
        p.start()
        self.addCleanup(p.stop)

    def flaky(self, errors_before_success):
        state = {"n": 0}

        async def fn():
            state["n"] += 1
            if state["n"] <= errors_before_success:
                raise RpcCallFailError("Telegram is having internal issues")
            return "ok"
        return fn, state

    def test_transient_error_is_retried_with_pause(self):
        fn, state = self.flaky(2)
        self.assertEqual(asyncio.run(reactions.retrying(fn)), "ok")
        self.assertEqual(state["n"], 3)
        self.assertEqual(len(self.sleeps), 2)
        self.assertTrue(all(s > 0 for s in self.sleeps))

    def test_gives_up_after_limited_attempts(self):
        fn, state = self.flaky(99)
        with self.assertRaises(RpcCallFailError):
            asyncio.run(reactions.retrying(fn))
        self.assertEqual(state["n"], reactions.RETRIES)

    def test_dialog_list_is_retried(self):
        client = FakeClient()
        fn, _ = self.flaky(1)

        async def get_dialogs(limit=None):
            await fn()
            return client.dialogs
        client.get_dialogs = get_dialogs
        self.assertEqual(len(asyncio.run(reactions.all_dialogs(client))), 2)

    def test_flood_wait_is_not_slept_through(self):
        state = {"n": 0}

        async def fn():
            state["n"] += 1
            raise FloodWaitError("wait")
        with self.assertRaises(FloodWaitError):
            asyncio.run(reactions.retrying(fn))
        self.assertEqual((state["n"], self.sleeps), (1, []))

    def flood_in_run(self, seconds, times):
        class FloodWait(Exception):  # the service's own FLOOD_WAIT (client_adapter.FloodWait)
            def __init__(self, s):
                self.seconds = s
        state = {"n": 0}

        async def fn():
            state["n"] += 1
            if state["n"] <= times:
                raise FloodWait(seconds)
            return "ok"

        async def run_pass():
            reactions._waited.set([])  # what cleanup() sets for one run
            return await reactions.retrying(fn)
        return run_pass, state, FloodWait

    def test_a_short_flood_wait_in_a_run_is_waited_out_once_then_the_request_goes_on(self):
        run_pass, state, _ = self.flood_in_run(28, 1)
        self.assertEqual(asyncio.run(run_pass()), "ok")
        self.assertEqual((state["n"], self.sleeps), (2, [29]))

    def test_a_long_flood_wait_or_too_much_waiting_ends_the_run(self):
        run_pass, state, FloodWait = self.flood_in_run(120, 1)
        with self.assertRaises(FloodWait):
            asyncio.run(run_pass())
        self.assertEqual((state["n"], self.sleeps), (1, []))
        run_pass, state, FloodWait = self.flood_in_run(60, 99)
        with self.assertRaises(FloodWait):
            asyncio.run(run_pass())
        self.assertEqual(sum(self.sleeps) - len(self.sleeps), reactions.FLOOD_BUDGET)

    def test_other_errors_are_not_retried(self):
        state = {"n": 0}

        async def fn():
            state["n"] += 1
            raise ValueError("bad")
        with self.assertRaises(ValueError):
            asyncio.run(reactions.retrying(fn))
        self.assertEqual(state["n"], 1)


class RunTests(unittest.TestCase):
    def test_the_dialog_list_is_loaded_once_even_after_a_clearing(self):
        async def state(*_):
            return {"unread_count": 0, "read_inbox_max_id": 0, "unread_mark": False, "reactions": 1, "mentions": 0}

        async def read(*_):
            return 1
        with patch.object(reactions, "dialog_state", state), patch.object(reactions, "topic_state", state), \
                patch.object(reactions, "read_scope", read):
            for mode, dry in (("audit", False), ("auto", True), ("clear-all", False)):
                _, client, out = run(mode, dry_run=dry)
                self.assertEqual(client.requests.count("GetDialogs"), 1, mode)
            report = json.loads(out)  # clear-all: what was cleared is subtracted, no second list
            self.assertTrue(report["after_estimated"])
            self.assertLess(report["after"]["reactions"], report["before"]["reactions"])

    def test_a_list_from_the_service_is_used_as_is_and_requests_are_paced(self):
        sleeps = []

        async def sleep(sec):
            sleeps.append(sec)
        listed = FakeClient().dialogs
        with patch.object(reactions.asyncio, "sleep", sleep):
            _, client, out = run("audit", dry_run=False, dialogs=listed, pace=0.3)
        self.assertNotIn("GetDialogs", client.requests)
        self.assertTrue(sleeps and all(x == 0.3 for x in sleeps))
        self.assertEqual(len(sleeps), len(client.requests))

    def test_the_pass_stops_at_its_time_cap_and_says_so(self):
        _, client, out = run("audit", dry_run=False, time_cap=-1)
        report = json.loads(out)
        self.assertTrue(report["stopped_early"])
        self.assertEqual(report["scopes"], 0)

    def test_audit_only_reads(self):
        code, client, out = run("audit", dry_run=False)
        self.assertEqual(code, 0)
        self.assertFalse([r for r in client.requests if r.startswith("Read")])
        report = json.loads(out)
        self.assertEqual(report["cleared_scopes"], 0)
        self.assertTrue(all(i["action"] == "none" for i in report["items"]))

    def test_auto_dry_run_calls_nothing_that_changes_state(self):
        code, client, out = run("auto", dry_run=True)
        self.assertEqual(code, 0)
        self.assertFalse([r for r in client.requests
                          if r.startswith("Read") or r in ("GetPeerDialogsRequest", "GetForumTopicsByIDRequest")])
        report = json.loads(out)
        self.assertEqual(report["scopes"], 2)
        self.assertEqual(report["eligible_scopes"], 1)
        self.assertEqual(sorted((i["chat"], i["action"]) for i in report["items"]),
                         [("bot", "would-clear"), ("forum-topic", "none")])

    def test_clear_all_dry_run_marks_every_scope_but_calls_nothing(self):
        _, client, out = run("clear-all", dry_run=True)
        self.assertFalse([r for r in client.requests if r.startswith("Read")])
        self.assertEqual({i["action"] for i in json.loads(out)["items"]}, {"would-clear"})

    def test_output_has_only_aggregates_without_names_or_texts(self):
        for verbose in (True, False):
            _, _, out = run("auto", dry_run=True, verbose=verbose)
            self.assertNotIn(SECRET, out)
            for k in ("987654321", "876543219"):
                self.assertNotIn(k, out)


if __name__ == "__main__":
    unittest.main()
