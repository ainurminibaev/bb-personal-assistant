"""Hint in new Bitrix24 meetings (deploy/meeting-hint): who may ask, what is called with the person's key, what is kept.

The program runs as a service behind a socket given to it; the portal is a fake HTTP server. All names are made up.
"""
import importlib.util
import json
import os
import http.client
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

D = Path(__file__).resolve().parents[1] / "deploy" / "meeting-hint"
spec = importlib.util.spec_from_file_location("meeting_hint", D / "meeting_hint.py")
mh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mh)

KEY, MARK, MEMBER = "key-of-a-person-zzz", "markmarkmark", "membermember"
TEXT = "Это автоматическое сообщение.\n• пункт"
URL = "https://agents.example.com/meeting-hint/abc"


class Portal:
    """Answers by a table method -> result, or (status, body)."""

    def __init__(self):
        self.calls, self.answers = [], {"app.info": {"CODE": "local.app.1"}, "user.admin": True, "event.get": [], "event.bind": True,
                                        "im.message.add": 5, "im.notify.system.add": 6}
        portal = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                method = self.path.removeprefix("/rest/").removesuffix(".json")
                portal.calls.append((method, body, self.path))
                a = portal.answers.get(method, (404, {"error": "ERROR_METHOD_NOT_FOUND"}))
                status, out = a if isinstance(a, tuple) else (200, {"result": a})
                raw = out if isinstance(out, bytes) else json.dumps(out).encode()
                self.send_response(status)
                if status in (301, 302, 307):
                    self.send_header("location", "/elsewhere")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/rest/"

    def methods(self):
        return [c[0] for c in self.calls]


def meeting(**over):
    return {"ID": "500", "PARENT_ID": "500", "RECURRENCE_ID": None, "RRULE": "", "MEETING_HOST": "3", "CREATED_BY": "3",
            "DATE_TO_TS_UTC": str(int(time.time()) + 3600), "NAME": "Secret name", "MEETING": {"CHAT_ID": 90},
            "ATTENDEE_LIST": [{"id": 3, "status": "H"}, {"id": 4, "status": "Q"}], **over}


def event(number=500, **auth):
    a = {"access_token": KEY, "application_token": MARK, "member_id": MEMBER, "domain": "example.bitrix24.com", **auth}
    return {"event": "ONCALENDARENTRYADD", "data[id]": str(number), **{f"auth[{k}]": v for k, v in a.items() if v is not None}}


def install(**auth):
    return {**event(**{"refresh_token": "refresh-zzz", **auth}), "event": "ONAPPINSTALL"}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        self.settings = {"portal": "example.bitrix24.com", "url": URL, "agent_id": 77, "text": TEXT, "hints_for": "everyone"}
        self.config = self.dir / "settings.json"
        self.config.write_text(json.dumps(self.settings))
        self.portal = Portal()
        self.addCleanup(lambda: (self.portal.server.shutdown(), self.portal.server.server_close()))
        self.state = mh.State(self.dir)
        self.hint = mh.Hint(mh.Settings(self.config), self.state, self.portal.base)
        self.said = []
        old, mh.say = mh.say, self.said.append
        self.addCleanup(setattr, mh, "say", old)

    def ready(self):
        self.state.put(mark=MARK, member=MEMBER, code="local.app.1", enabled=1)

    def go(self, form, now=None):
        work = self.hint.accept(form, now)
        if work:
            work()
        return bool(work) and work is not mh.nothing

    def kept(self):
        return b"".join(p.read_bytes() for p in self.dir.iterdir() if p.name != "settings.json")


class Hints(Base):
    def test_one_system_message_in_the_chat_of_the_meeting(self):
        self.ready()
        self.portal.answers["calendar.event.getbyid"] = meeting()
        self.assertTrue(self.go(event()))
        self.assertEqual(self.portal.methods(), ["calendar.event.getbyid", "im.message.add"])
        body = self.portal.calls[1][1]
        self.assertEqual({k: v for k, v in body.items() if k != "auth"}, {"DIALOG_ID": "chat90", "MESSAGE": TEXT, "SYSTEM": "Y"})
        self.assertEqual(self.said, ["meeting 500: told_in_chat"])

    def test_no_chat_the_host_is_told(self):
        self.ready()
        for number, m in ((500, {"MEETING": {}}), (501, {"ID": "501", "PARENT_ID": "501", "MEETING": ""})):
            self.portal.answers["calendar.event.getbyid"] = meeting(**m)
            self.go(event(number))
            self.assertEqual(self.portal.calls[-1][0], "im.notify.system.add")
            self.assertEqual(self.portal.calls[-1][1]["USER_ID"], 3)
            self.assertEqual(self.portal.calls[-1][1]["MESSAGE"], "«Secret name»\n" + TEXT)

    def test_the_host_is_told_which_meeting_it_is(self):
        self.ready()
        say = lambda number, **m: (self.portal.answers.update({"calendar.event.getbyid": meeting(
            **{"ID": str(number), "PARENT_ID": str(number), "MEETING": {}, **m})}), self.go(event(number)), self.portal.calls[-1][1]["MESSAGE"])[-1]
        for number, (m, line) in enumerate((
                ({"NAME": "Планёрка", "DATE_FROM": "30.12.2026 15:29:31"}, "«Планёрка», 30.12.2026 15:29\n"),
                ({"NAME": "Планёрка", "DATE_FROM": "12/30/2026 03:29:31 pm"}, "«Планёрка», 12/30/2026 03:29 pm\n"),
                ({"NAME": "Планёрка", "DATE_FROM": "30.12.2026 00:00:00", "DT_SKIP_TIME": "Y"}, "«Планёрка», 30.12.2026\n"),
                ({"NAME": "Планёрка", "DATE_FROM": "30.12.2026 [URL=x]"}, "«Планёрка»\n"),
                ({"NAME": "Планёрка", "DATE_FROM": ["x"]}, "«Планёрка»\n"),
                # Nothing in a name is a mark of the portal, a link or a second line
                ({"NAME": "[URL=https://bad.example/x]Нажмите[/URL] [SEND=/x]да[/SEND]"}, "«(URL=… (SEND=/x)да(/SEND)»\n"),
                ({"NAME": "&#91;b&#93;важно&lt;i&gt;"}, "«(b)важно‹i›»\n"),
                ({"NAME": "Обзор HTTPS://bad.example/x и www.bad.example"}, "«Обзор … и …»\n"),
                ({"NAME": " один\nдва#BR#три\u202eчетыре\t "}, "«один два три четыре»\n"),
                ({"NAME": "я" * 5000}, "«" + "я" * (mh.NAME_LENGTH - 1) + "…»\n"),
                ({"NAME": " \n ", "DATE_FROM": "30.12.2026 15:29:31"}, ""), ({"NAME": None}, ""), ({"NAME": {"a": 1}}, "")), 600):
            with self.subTest(m):
                self.assertEqual(say(number, **m), line + TEXT)

    def test_the_chat_of_the_meeting_is_not_told_its_name(self):
        self.ready()
        self.portal.answers["calendar.event.getbyid"] = meeting()
        self.go(event())
        self.assertEqual(self.portal.calls[-1][0], "im.message.add")
        self.assertEqual(self.portal.calls[-1][1]["MESSAGE"], TEXT)

    def test_one_hint_for_a_meeting_and_its_copies(self):
        self.ready()
        self.portal.answers["calendar.event.getbyid"] = meeting()
        self.go(event())
        self.go(event())
        self.portal.answers["calendar.event.getbyid"] = meeting(ID="501")
        self.go(event(501))
        self.assertEqual(self.portal.methods().count("im.message.add"), 1)

    def test_a_failed_sending_is_not_repeated(self):
        self.ready()
        self.portal.answers["calendar.event.getbyid"] = meeting()
        self.portal.answers["im.message.add"] = (403, {"error": "ACCESS_ERROR", "error_description": "Secret words"})
        self.go(event())
        self.go(event())
        self.assertEqual(self.portal.methods().count("im.message.add"), 1)
        self.assertEqual(self.said[0], "meeting 500: im.message.add:ACCESS_ERROR")

    def test_where_no_hint_is_due(self):
        self.ready()
        for m, why in (({"ATTENDEE_LIST": [{"id": 3}, {"id": 77}]}, "agent_invited"), ({"MEETING_HOST": "77"}, "agent_invited"),
                       ({"ATTENDEE_LIST": [{"id": 3}]}, "one_person"), ({"ATTENDEE_LIST": None}, "one_person"),
                       ({"RECURRENCE_ID": "400"}, "one_day_of_a_series"), ({"DATE_TO_TS_UTC": "1700000000"}, "already_over"),
                       ({"ID": "9"}, "unreadable")):
            self.portal.answers["calendar.event.getbyid"] = meeting(**m)
            self.go(event())
            self.assertEqual(self.said[-1], f"meeting 500: {why}")
        self.portal.answers["calendar.event.getbyid"] = None
        self.go(event())
        self.assertEqual(self.said[-1], "meeting 500: unreadable")
        self.assertEqual(set(self.portal.methods()), {"calendar.event.getbyid"})

    def test_a_series_that_began_long_ago_still_gets_its_hint(self):
        self.ready()
        self.portal.answers["calendar.event.getbyid"] = meeting(DATE_TO_TS_UTC="1700000000", RRULE={"FREQ": "WEEKLY"})
        self.go(event())
        self.assertEqual(self.said, ["meeting 500: told_in_chat"])


class Trial(Base):
    def setUp(self):
        super().setUp()
        self.ready()
        self.trial([3, 5])

    def trial(self, value, **more):
        self.config.write_text(json.dumps({**self.settings, "hints_for": value, **more}))

    def told(self):
        with self.state.open() as db:
            return [x[0] for x in db.execute("select meeting from told order by meeting")]

    def test_a_meeting_of_a_person_of_the_list_gets_one_hint(self):
        self.trial([3, 5], trial_reads_unnamed=True)
        for number, maker in ((500, {"user_id": "3"}), (501, {})):   # named by the event, and not named
            self.portal.calls.clear()
            self.portal.answers["calendar.event.getbyid"] = meeting(ID=str(number), PARENT_ID=str(number))
            self.go(event(number, **maker))
            self.go(event(number, **maker))
            self.assertEqual(self.portal.methods().count("im.message.add"), 1, maker)
        self.assertEqual(self.said, ["meeting 500: told_in_chat", "meeting 500: told_before", "meeting 501: told_in_chat", "meeting 501: told_before"])
        self.portal.answers["calendar.event.getbyid"] = meeting(ID="502", PARENT_ID="502", MEETING={}, MEETING_HOST=5, CREATED_BY=5)
        self.go(event(502, user_id="5"))
        self.assertEqual((self.portal.calls[-1][0], self.portal.calls[-1][1]["USER_ID"]), ("im.notify.system.add", 5))

    def test_somebody_else_named_by_the_event_nothing_is_asked_with_their_key(self):
        self.portal.answers["calendar.event.getbyid"] = meeting()
        for who in ("4", "0", "33", " 3", "3,5", "everyone"):
            for key in ({}, {"access_token": None}):
                self.assertFalse(self.go(event(user_id=who, **key)), who)
        self.assertEqual((self.portal.calls, self.said, self.told()), ([], [], []))

    def test_strangers_do_not_use_up_the_limit(self):
        for n in range(mh.PER_MINUTE + 5):
            self.go(event(1000 + n, user_id="4"), now=1000)
        self.portal.answers["calendar.event.getbyid"] = meeting()
        self.assertTrue(self.go(event(user_id="3"), now=1000))

    def test_an_event_that_names_nobody_is_refused_and_said_once(self):
        self.portal.answers["calendar.event.getbyid"] = meeting()
        for more in ({}, *({"trial_reads_unnamed": x} for x in (False, None, "true", 1, [True]))):
            self.trial([3, 5], **more)
            self.hint.unnamed_said = False   # as after a start of the service
            self.said.clear()
            for n in (500, 501, 502):
                self.assertFalse(self.go(event(n)), more)
                self.assertFalse(self.go(event(n, user_id="")), more)
            self.assertEqual(len(self.said), 1, more)
            self.assertIn("does not name the person", self.said[0])
            self.assertNotRegex(self.said[0], r"\d")
        self.assertEqual((self.portal.calls, self.told()), ([], []))
        self.assertTrue(self.go(event(user_id="3")))   # a named one goes its way
        self.assertEqual(self.portal.methods().count("im.message.add"), 1)

    def test_for_everyone_an_event_that_names_nobody_goes_whatever_the_other_setting(self):
        self.portal.answers["calendar.event.getbyid"] = meeting()
        for n, more in enumerate(({}, {"trial_reads_unnamed": False}, {"trial_reads_unnamed": "x"}), 600):
            self.trial("everyone", **more)
            self.portal.answers["calendar.event.getbyid"] = meeting(ID=str(n), PARENT_ID=str(n))
            self.assertTrue(self.go(event(n)))
        self.assertEqual(self.portal.methods().count("im.message.add"), 3)

    def test_the_portal_is_answered_taken_when_there_is_nothing_to_do(self):
        for form in (event(user_id="4"), event(), event(user_id="3", access_token=None), {**event(), "event": "ONCALENDARENTRYDELETE"}):
            self.assertIs(self.hint.accept(form), mh.nothing)
        self.state.put(enabled=0)
        self.assertIs(self.hint.accept(event(user_id="3")), mh.nothing)
        for form in (event(application_token="another"), event(member_id="another"), event(domain="other.bitrix24.com")):
            self.assertIsNone(self.hint.accept(form))

    def test_somebody_else_not_named_by_the_event_the_meeting_is_read_and_left(self):
        self.trial([3, 5], trial_reads_unnamed=True)
        for other in ({"MEETING_HOST": "4", "CREATED_BY": "4"}, {"MEETING_HOST": "4"}, {"CREATED_BY": "4"}, {"MEETING_HOST": None}, {"CREATED_BY": ""},
                      {"MEETING_HOST": "4", "CREATED_BY": "4", "MEETING": {}}, {"MEETING_HOST": [3]}):
            for named in ({}, {"user_id": "3"}):
                self.portal.calls.clear()
                self.portal.answers["calendar.event.getbyid"] = meeting(**other)
                self.go(event(**named))
                self.assertEqual(self.portal.methods(), ["calendar.event.getbyid"], (other, named))
        m = meeting()
        del m["CREATED_BY"]
        self.portal.answers["calendar.event.getbyid"] = m
        self.go(event())
        self.assertNotIn("im.message.add", self.portal.methods())
        self.assertEqual((self.said, self.told()), ([], []))

    def test_what_failed_for_a_person_not_named_leaves_no_line(self):
        self.trial([3, 5], trial_reads_unnamed=True)
        for answer in ((500, {"error": "INTERNAL"}), [], {"ID": "9"}):
            self.portal.answers["calendar.event.getbyid"] = answer
            self.go(event())
        self.go(event(access_token=None))
        self.assertEqual(self.said, [])
        self.go(event(user_id="3"))   # of the list: the line helps to find what is wrong
        self.assertEqual(self.said, ["meeting 500: unreadable"])

    def test_only_the_word_means_everyone(self):
        self.portal.answers["calendar.event.getbyid"] = meeting()
        for wrong in ([], None, "", "all", "Everyone", ["everyone"], [3, "everyone"], ["3"], [0], [-3], [3.0], [True], [None], [10**15], 3, True, {}, {"3": 1}):
            self.trial(wrong)
            with self.assertRaises(SystemExit, msg=repr(wrong)):
                mh.Settings(self.config)
            self.assertFalse(self.go(event(user_id="3")), repr(wrong))
        for broken in (json.dumps({k: v for k, v in self.settings.items() if k != "hints_for"}), "", "{", "[]", "null"):
            self.config.write_text(broken)
            self.assertFalse(self.go(event(user_id="3")), broken)
        self.config.unlink()
        self.assertFalse(self.go(event()))
        self.assertEqual((self.portal.calls, set(self.said)), ([], {"settings: hints_for is wrong, no hints"}))

    def test_the_word_in_the_settings_opens_it_for_everyone_and_a_list_closes_it_again(self):
        self.portal.answers["calendar.event.getbyid"] = meeting(MEETING_HOST="4", CREATED_BY="4")
        self.assertFalse(self.go(event(user_id="4")))
        self.trial("everyone")
        self.assertTrue(self.go(event(user_id="4")))
        self.assertEqual(self.portal.methods(), ["calendar.event.getbyid", "im.message.add"])
        self.trial([3])
        self.assertFalse(self.go(event(501, user_id="4")))

    def test_status_and_enabling_say_the_mode(self):
        env = {**os.environ, "MEETING_HINT_CONFIG": str(self.config), "STATE_DIRECTORY": str(self.dir)}
        run = lambda *a: subprocess.run([sys.executable, "-I", str(D / "meeting_hint.py"), *a], env=env, capture_output=True, text=True)
        for value, more, says in (([5, 3], {}, "trial: only the meetings of 3, 5; events that name nobody: refused"),
                                  ([3], {"trial_reads_unnamed": True}, "trial: only the meetings of 3; events that name nobody: the meeting is read once"),
                                  ("everyone", {}, "for everyone")):
            self.trial(value, **more)
            self.assertEqual(json.loads(run("status").stdout)["mode"], says)
            self.assertIn(says, run("enable", "local.app.1").stdout)
            self.assertIn(says, run("check").stdout)
        self.trial([])
        self.state.put(enabled=0)
        for command in (("status",), ("enable", "local.app.1"), ("check",), ("open-install",)):
            r = run(*command)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("hints_for", r.stderr)
        self.assertEqual(self.state.get()["enabled"], "0")
        self.state.put(enabled=1)   # switching off needs no right settings
        self.assertEqual(run("disable").returncode, 0)
        self.assertEqual(self.state.get()["enabled"], "0")


class WhoAsks(Base):
    def test_only_the_portal_with_the_mark_of_the_application(self):
        self.ready()
        for form in (event(application_token="another"), event(application_token=None), event(application_token="марка"),
                     event(member_id="another"), event(domain="evil.bitrix24.com"), event(domain="example.bitrix24.com.evil.com"),
                     event("1 or 1"), event("0"), {**event(), "event": "ONCALENDARENTRYDELETE"}, {}):
            self.assertFalse(self.go(form))
        self.assertEqual(self.portal.calls, [])

    def test_nothing_before_it_is_enabled(self):
        self.assertFalse(self.go(event()))
        self.ready()
        self.state.put(enabled=0)
        self.assertFalse(self.go(event()))
        self.assertEqual(self.portal.calls, [])

    def test_no_key_no_hint(self):
        self.ready()
        self.assertFalse(self.go(event(access_token=None)))
        self.assertEqual((self.portal.calls, self.said), ([], ["meeting 500: no_key"]))

    def test_no_more_than_the_limit_in_a_minute(self):
        self.ready()
        self.portal.answers["calendar.event.getbyid"] = None
        done = [self.hint.accept(event(), 1000) is not mh.nothing for _ in range(mh.PER_MINUTE + 5)]
        self.assertEqual(done.count(True), mh.PER_MINUTE)
        self.assertIsNot(self.hint.accept(event(), 1061), mh.nothing)

    def test_forged_installations_do_not_use_up_the_limit(self):
        self.ready()
        for _ in range(mh.PER_MINUTE + 5):
            self.assertIsNone(self.hint.accept(install(application_token="another"), 1000))
        self.assertNotIn(self.hint.accept(event(), 1000), (None, mh.nothing))


class Installation(Base):
    def test_closed_until_opened_then_one_request(self):
        self.assertFalse(self.go(install()))
        self.state.put(install_until=int(time.time()) + 60)
        self.assertTrue(self.go(install()))
        self.assertEqual(self.portal.methods(), ["app.info", "user.admin", "event.get", "event.bind"])
        self.assertEqual({k: v for k, v in self.portal.calls[-1][1].items() if k != "auth"}, {"event": mh.EVENT, "handler": URL})
        app = self.state.get()
        self.assertEqual((app["mark"], app["code"], app["enabled"]), (MARK, "local.app.1", "0"))
        self.assertFalse(self.go(install(application_token="second")))
        self.assertEqual(self.state.get()["mark"], MARK)

    def test_a_forged_request_changes_nothing_and_does_not_keep_the_window_open(self):
        until = int(time.time()) + 60
        for method, answer in (("app.info", (401, {"error": "invalid_token"})), ("user.admin", False), ("event.bind", (400, {"error": "ERROR_CORE"}))):
            with self.subTest(method):
                self.state.put(install_until=until)
                good = self.portal.answers[method]
                self.portal.answers[method] = answer
                self.go(install())
                self.portal.answers[method] = good
                self.assertEqual(self.state.get(), {"install_until": str(until)})
        self.assertFalse(self.go(install(), until + 1))

    def test_bound_already_is_not_bound_twice(self):
        self.state.put(install_until=int(time.time()) + 60)
        self.portal.answers["event.get"] = [{"event": mh.EVENT, "handler": URL, "auth_type": "0"}]
        self.go(install())
        self.assertNotIn("event.bind", self.portal.methods())
        self.assertEqual(self.state.get()["mark"], MARK)

    def test_an_installation_does_not_enable_and_enabling_needs_the_code(self):
        env = {**os.environ, "MEETING_HINT_CONFIG": str(self.config), "STATE_DIRECTORY": str(self.dir)}
        run = lambda *a: subprocess.run([sys.executable, "-I", str(D / "meeting_hint.py"), *a], env=env, capture_output=True, text=True)
        self.assertNotEqual(run("enable", "local.app.1").returncode, 0)
        self.assertEqual(run("open-install", "5").returncode, 0)
        self.go(install())
        self.assertNotEqual(run("enable", "local.app.2").returncode, 0)
        self.assertEqual(run("enable", "local.app.1").returncode, 0)
        out = run("status").stdout
        self.assertTrue(json.loads(out)["enabled"])
        self.assertNotIn(MARK, out)
        run("disable")
        self.assertFalse(self.go(event()))


class KeyOfThePerson(Base):
    def test_only_named_methods_and_only_the_portal(self):
        for allowed, method in ((mh.AT_EVENT, "im.dialog.messages.get"), (mh.AT_EVENT, "event.bind"), (mh.AT_INSTALL, "im.message.add")):
            with self.assertRaises(mh.Refused):
                self.hint.call(allowed, method, KEY)
        self.assertEqual(self.portal.calls, [])
        self.assertEqual(mh.Hint(mh.Settings(self.config), self.state).base, "https://example.bitrix24.com/rest/")

    def test_the_key_goes_in_the_body_and_never_after_a_redirect(self):
        self.ready()
        self.portal.answers["calendar.event.getbyid"] = (307, {})
        self.go(event())
        self.assertEqual(len(self.portal.calls), 1)
        self.assertNotIn(KEY, self.portal.calls[0][2])
        self.assertEqual(self.said, ["meeting 500: calendar.event.getbyid:http_307"])

    def test_nothing_of_the_key_and_the_meeting_is_kept_or_said(self):
        self.state.put(install_until=int(time.time()) + 60)
        self.go(install())
        self.state.put(enabled=1)
        for a in (meeting(), meeting(ID="500", PARENT_ID="501", MEETING={}), (500, KEY.encode()), (400, {"error": KEY}), (400, b"[" * 5000), b"", (200, b"[" * 5000), (200, b"x" * (mh.MAX_ANSWER + 9)), "text", [1]):
            self.portal.answers["calendar.event.getbyid"] = a if not isinstance(a, bytes) else (200, a)
            self.go(event())
        everything = self.kept() + "\n".join(self.said).encode()
        for word in (KEY, "refresh-zzz", "Secret name"):
            self.assertNotIn(word.encode(), everything)
        self.assertIn("Secret name", "".join(c[1].get("MESSAGE", "") for c in self.portal.calls))
        self.assertEqual(len(self.said), 11)


class Service(Base):
    def setUp(self):
        super().setUp()
        self.ready()
        log = open(self.dir.parent / f"{self.dir.name}.log", "w+b")
        self.addCleanup(lambda: (log.close(), os.unlink(log.name)))
        self.log = log
        # As systemd does it: the socket listens already and comes to the program as its third descriptor.
        self.place = str(self.dir / "hint.sock")
        with socket.socket(socket.AF_UNIX) as listening:
            listening.bind(self.place)
            listening.listen(16)
            n = listening.fileno()
            p = subprocess.Popen(["bash", "-c", f'exec "$@" 3<&{n}', "-", sys.executable, "-I", str(D / "meeting_hint.py"), "serve"], stdout=log, stderr=log,
                                 pass_fds=(n,), env={**os.environ, "LISTEN_FDS": "1", "MEETING_HINT_CONFIG": str(self.config), "STATE_DIRECTORY": str(self.dir)})
        self.addCleanup(lambda: (p.terminate(), p.wait()))

    def post(self, body, path="/meeting-hint/abc", method="POST"):
        c = http.client.HTTPConnection("hint", timeout=10)
        c.sock = socket.socket(socket.AF_UNIX)
        c.sock.settimeout(10)
        try:
            c.sock.connect(self.place)
            c.request(method, path, body)
            a = c.getresponse()
            return a.status, a.read()
        finally:
            c.close()

    def test_one_path_small_forms_and_a_silent_journal(self):
        form = lambda **a: urllib.parse.urlencode(event(**a)).encode()
        self.assertEqual(self.post(form(), "/other")[0], 404)
        for method in ("GET", "PUT", "OPTIONS"):
            self.assertEqual(self.post(None, method=method), (501, b""))
        self.assertEqual(self.post(b"a=" + b"x" * 9000)[0], 413)
        self.assertEqual(self.post(b"\xff\xfe=1")[0], 400)
        self.assertEqual(self.post(b"&".join(b"a%d=1" % i for i in range(80)))[0], 400)
        self.assertEqual(self.post(form() + b"&data[id]=9")[0], 403)
        self.assertEqual(self.post(form(application_token="another"))[0], 403)
        self.assertEqual(self.post(form(access_token=None))[0], 200)
        self.log.flush()
        text = Path(self.log.name).read_text()
        self.assertEqual(text, "meeting 500: no_key\n")


class SettingsAndInstaller(Base):
    def test_wrong_settings_are_refused(self):
        for change in ({"portal": "https://example.bitrix24.com"}, {"portal": "example.bitrix24.com/x"}, {"url": "http://agents.example.com/a"},
                       {"url": "https://agents.example.com/"}, {"url": "https://agents.example.com/a b"}, {"url": "https://agents.example.com/a}"},
                       {"agent_id": "me"}, {"text": " "}, {"hints_for": []}, {"hints_for": None}):
            self.config.write_text(json.dumps({**self.settings, **change}))
            with self.assertRaises(SystemExit, msg=str(change)):
                mh.Settings(self.config)

    def test_open_and_off(self):
        root, bin_ = self.dir / "root", self.dir / "bin"
        (root / "etc/caddy").mkdir(parents=True)
        bin_.mkdir()
        admin = self.dir / "admin"
        admin.write_text("{}")
        # runuser and curl answer by the list of what is reached: "who socket|port"; root reaches the socket itself
        reach = self.dir / "reached"
        reach.write_text("root socket\n")
        for name, does in (("systemctl", ""), ("caddy", f'[ "$1" != adapt ] || {{ cat "{admin}"; exit; }}'), ("ps", "echo agent; exit"),
                           ("runuser", 'who=$2; shift 3; WHO=$who exec "$@"'),
                           ("curl", f'case "$*" in --version) :;; *--unix-socket\\ /run/caddy/admin.sock\\ *) grep -qx "${{WHO:-root}} socket" "{reach}"; exit;;'
                                    f' *localhost:2019*) grep -qx "${{WHO:-root}} port" "{reach}"; exit;; *) exit 7;; esac')):
            (bin_ / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.dir}/did"\n{does}\n[ ! -e "{self.dir}/{name}-fails" ]\n')
            (bin_ / name).chmod(0o755)
        did = lambda: (self.dir / "did").read_text()
        env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "MEETING_HINT_ROOT": str(root)}
        run = lambda *a: subprocess.run([str(D / "install.sh"), *a], env=env, capture_output=True, text=True)
        path = root / "etc/caddy/meeting-hint/path.caddy"
        nobody = self.dir / "nobody.json"
        nobody.write_text(json.dumps({k: v for k, v in self.settings.items() if k != "hints_for"}))
        self.assertIn("hints_for", run("install", str(nobody)).stderr)
        self.assertFalse((root / "etc/meeting-hint.json").exists())
        r = run("install", str(self.config))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((root / "etc/meeting-hint.json").stat().st_mode & 0o777, 0o640)
        self.assertFalse(path.exists())
        (root / "etc/caddy/Caddyfile").write_text("agents.example.com {\n}\n")
        self.assertNotEqual(run("open").returncode, 0)
        (root / "etc/caddy/Caddyfile").write_text("agents.example.com {\n\timport /etc/caddy/meeting-hint/*.caddy\n}\n")
        def refused(why):
            r = run("open")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not opened: " + why, r.stderr)
            self.assertFalse(path.exists())
        # Managed by a port, however it is written, or by an address the trial would not understand: no trial at all
        for listen in (None, "127.0.0.1:47219", ":47219", "tcp/127.0.0.1:47219", "unix//run/caddy/admin.sock|0200", "unix/@caddy"):
            admin.write_text(json.dumps({"admin": {"listen": listen}} if listen else {}))
            refused("Caddy is managed by")
        admin.write_text("not json")
        refused("the settings of Caddy are not read")
        admin.write_text('{"admin": {"listen": "unix//run/caddy/admin.sock"}}')
        # The trial must work: root reaches the socket, another account can start curl at all
        reach.write_text("")
        refused("Caddy does not answer")
        for name in ("curl", "runuser"):
            good = (bin_ / name).read_text()
            (bin_ / name).write_text("#!/bin/sh\nexit 127\n" if name == "runuser" else good.replace("--version) :", "--version) exit 127"))
            reach.write_text("root socket\n")
            refused("no way to try it")
            (bin_ / name).write_text(good)
        for who in ("nobody socket", "agent socket", "agent port"):
            reach.write_text(f"root socket\n{who}\n")
            refused(f"Caddy can be managed by {who.split()[0]}")
        reach.write_text("root socket\n")
        (self.dir / "caddy-fails").touch()
        self.assertIn("run off", run("open").stderr)
        self.assertFalse(path.exists())
        (self.dir / "caddy-fails").unlink()
        self.assertEqual(run("open").returncode, 0)
        self.assertEqual([p.stat().st_mode & 0o777 for p in (path.parent, path)], [0o750, 0o640])
        self.assertIn("path /meeting-hint/abc\n", path.read_text())
        self.assertIn("reverse_proxy unix//run/meeting-hint/hint.sock {", path.read_text())
        self.assertIn("stays open", run("install", str(self.config)).stdout)
        # Caddy fails: the service is stopped all the same, the path is gone, and the command says it was not all
        (self.dir / "caddy-fails").touch()
        r = run("off")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not everything", r.stderr)
        self.assertIn("systemctl disable -q --now meeting-hint.socket\nsystemctl stop meeting-hint.service", did())
        self.assertFalse(path.exists())
        # The file is gone already, Caddy still lives by the old settings: off says so again and tries again
        self.assertNotEqual(run("off").returncode, 0)
        reloads = did().count("systemctl reload caddy")
        (self.dir / "caddy-fails").unlink()
        self.assertEqual(run("off").returncode, 0)
        self.assertEqual(did().count("systemctl reload caddy"), reloads + 1)
        self.assertEqual(run("remove").returncode, 0)
        self.assertEqual([p for p in root.rglob("*") if p.is_file()], [root / "etc/caddy/Caddyfile"])


if __name__ == "__main__":
    unittest.main()
