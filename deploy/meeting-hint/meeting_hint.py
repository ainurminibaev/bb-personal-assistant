#!/usr/bin/env python3
"""A hint in new Bitrix24 meetings: "add the assistant to the invited". A local application of the portal, without pages.

The portal tells of a new meeting and gives with it a key of the person who made it, for an hour. The key can do all that
person can within the rights `calendar` and `im`, so: it lives in the memory of one request, only the methods named below are
called, only at the portal named in the settings, and neither the key nor anything of the meeting is written anywhere.

  serve                 answer the portal (the service; started by its socket, listens on no port)
  open-install [min]    take one request of installation within these minutes (15)
  enable <code>         begin to send hints; the code is the application's own, compare it with the portal's form
  disable | status
  check | caddy         read the settings and say if they are right | print the path for Caddy
"""
import contextlib, hmac, http.client, json, os, re, socket, sqlite3, sys, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EVENT = "ONCALENDARENTRYADD"
AT_INSTALL = frozenset({"app.info", "user.admin", "event.get", "event.bind"})
AT_EVENT = frozenset({"calendar.event.getbyid", "im.message.add", "im.notify.system.add"})
MAX_BODY, MAX_ANSWER, PER_MINUTE, AT_ONCE = 8192, 1_000_000, 60, 8
KEEP_DAYS = 400
SOCKET = "/run/meeting-hint/hint.sock"
CODE = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")


class Refused(Exception):
    """Only a short code: these words go to the journal."""


class Settings:
    def __init__(self, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        self.portal, self.url, self.text, self.agent = d["portal"], d["url"], d["text"], str(d["agent_id"])
        if not re.fullmatch(r"(?=.{4,253}\Z)[a-z0-9-]+(\.[a-z0-9-]+)+", self.portal):
            raise SystemExit("portal: only the name, like example.bitrix24.com")
        u = urllib.parse.urlsplit(self.url)
        if u.scheme != "https" or u.query or u.fragment or len(u.path) < 2:
            raise SystemExit("url: https address with a path of its own")
        if not re.fullmatch(r"[1-9]\d{0,14}", self.agent) or not isinstance(self.text, str) or not self.text.strip():
            raise SystemExit("agent_id and text are required")
        if not re.fullmatch(r"/[A-Za-z0-9/_-]{1,200}", u.path):
            raise SystemExit("url: the path is letters, digits, / _ - only")
        self.path = u.path

    def caddy(self):
        return (f"@meeting_hint path {self.path}\nhandle @meeting_hint {{\n\trequest_body {{\n\t\tmax_size 8KB\n\t}}\n"
                f"\treverse_proxy unix/{SOCKET} {{\n\t\tbuffer_requests\n\t\tmax_buffer_size 8KB\n\t}}\n}}")


class State:
    """The mark of the application and the numbers of the meetings already told; nothing else is kept."""

    def __init__(self, folder):
        self.file = os.path.join(folder, "state.db")
        with self.open() as db:
            db.execute("create table if not exists app(key text primary key, value text)")
            db.execute("create table if not exists told(meeting text primary key, at integer)")

    @contextlib.contextmanager
    def open(self):
        with contextlib.closing(sqlite3.connect(self.file, timeout=10)) as db, db:
            yield db

    def get(self):
        with self.open() as db:
            return dict(db.execute("select key,value from app"))

    def put(self, **values):
        with self.open() as db:
            db.executemany("insert or replace into app values(?,?)", [(k, str(v)) for k, v in values.items()])

    def take_window(self, now):
        """One request may use the window. Gives its end, to put back when the request was not the application's; 0 - closed."""
        with self.open() as db:
            db.execute("begin immediate")
            row = db.execute("select cast(value as integer) from app where key='install_until'").fetchone()
            if not row or row[0] <= now:
                return 0
            db.execute("update app set value='0' where key='install_until'")
            return row[0]

    def first(self, meeting, now):
        with self.open() as db:
            db.execute("delete from told where at<?", (int(now) - KEEP_DAYS * 86400,))
            return db.execute("insert or ignore into told values(?,?)", (meeting, int(now))).rowcount == 1


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def say(line):
    print(line, flush=True)


class Hint:
    def __init__(self, settings, state, base=None):
        self.s, self.state = settings, state
        self.base = base or f"https://{settings.portal}/rest/"
        self.web = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Stay)
        self.lock, self.times = threading.Lock(), []

    def call(self, allowed, method, key, **params):
        if method not in allowed:
            raise Refused("method_not_allowed")
        body = json.dumps({**params, "auth": key}).encode()
        request = urllib.request.Request(self.base + method + ".json", data=body, headers={"content-type": "application/json"})
        # "from None": the request, and the key in it, must not stand in a printed chain of errors
        try:
            with self.web.open(request, timeout=10) as r:
                raw = r.read(MAX_ANSWER + 1)
        except urllib.error.HTTPError as e:
            with e:
                raise Refused(f"{method}:{self._code(self._part(e), e.code)}") from None
        except (OSError, ValueError, http.client.HTTPException):
            raise Refused(f"{method}:network") from None
        if len(raw) > MAX_ANSWER:
            raise Refused(f"{method}:too_big")
        try:
            answer = json.loads(raw)
        except (ValueError, RecursionError):
            raise Refused(f"{method}:unreadable") from None
        if not isinstance(answer, dict) or "result" not in answer or "error" in answer:
            raise Refused(f"{method}:{self._code(raw, 200)}")
        return answer["result"]

    @staticmethod
    def _part(e):
        try:
            return e.read(4096)
        except (OSError, http.client.HTTPException):
            return b""

    @staticmethod
    def _code(raw, status):
        try:
            code = json.loads(raw).get("error")
        except (ValueError, AttributeError, RecursionError):
            code = None
        return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z_]{1,40}", code) else f"http_{status}"

    def within(self, now):
        with self.lock:
            self.times = [t for t in self.times if now - t < 60]
            if len(self.times) >= PER_MINUTE:
                return False
            self.times.append(now)
            return True

    def accept(self, form, now=None):
        """Is it the portal, and what is to be done: a function, or None. Nothing is asked of the portal here."""
        now = time.time() if now is None else now
        event, auth = form.get("event", "").upper(), {k[5:-1]: v for k, v in form.items() if re.fullmatch(r"auth\[\w{1,40}\]", k)}
        key, mark, member = auth.get("access_token", ""), auth.get("application_token", ""), auth.get("member_id", "")
        if auth.get("domain", "").lower() != self.s.portal or not mark or not member:
            return None
        if event == "ONAPPINSTALL":
            if not key or not CODE.match(mark) or not CODE.match(member):
                return None
            until = self.state.take_window(now)   # one at a time; not of the events' limit: these come without the mark
            return (lambda: self.install(key, mark, member, until)) if until else None
        app = self.state.get()
        known = hmac.compare_digest(mark.encode(), app.get("mark", "").encode()) & hmac.compare_digest(member.encode(), app.get("member", "").encode())
        meeting = form.get("data[id]", "")
        if not known or app.get("enabled") != "1" or event != EVENT or not re.fullmatch(r"[1-9]\d{0,14}", meeting):
            return None
        if not key:
            say(f"meeting {meeting}: no_key")
            return None
        if not self.within(now):
            say(f"meeting {meeting}: too_many")
            return None
        return lambda: self.hint(key, meeting, now)

    def install(self, key, mark, member, until):
        try:
            code = self.call(AT_INSTALL, "app.info", key).get("CODE")
            if not isinstance(code, str) or not CODE.match(code):
                raise Refused("app.info:no_code")
            # Anybody may bind an event, but only bound by an administrator does it bring the key of the meeting's maker.
            if self.call(AT_INSTALL, "user.admin", key) is not True:
                raise Refused("user.admin:not_admin")
            bound = self.call(AT_INSTALL, "event.get", key)
            if not any(isinstance(b, dict) and str(b.get("event")).upper() == EVENT and b.get("handler") == self.s.url
                       and str(b.get("auth_type") or 0) == "0" for b in (bound if isinstance(bound, list) else [])):
                if self.call(AT_INSTALL, "event.bind", key, event=EVENT, handler=self.s.url) is not True:
                    raise Refused("event.bind:refused")
        except (Refused, AttributeError) as e:
            self.state.put(install_until=until)   # the same end: forged requests must not keep it open
            say(f"install: {e if isinstance(e, Refused) else 'unreadable'}")
            return
        self.state.put(mark=mark, member=member, code=code, enabled=0)
        say("install: done, not enabled yet")

    def hint(self, key, number, now):
        try:
            say(f"meeting {number}: {self._hint(key, number, now)}")
        except Refused as e:
            say(f"meeting {number}: {e}")

    def _hint(self, key, number, now):
        m = self.call(AT_EVENT, "calendar.event.getbyid", key, id=int(number))
        if isinstance(m, list):
            m = m[0] if m else None
        if not isinstance(m, dict) or str(m.get("ID")) != number:
            return "unreadable"
        if m.get("RECURRENCE_ID"):
            return "one_day_of_a_series"
        ends = str(m.get("DATE_TO_TS_UTC") or "")
        if not m.get("RRULE") and re.fullmatch(r"\d{9,11}", ends) and int(ends) < now - 86400:   # the portal shifts this time by its zone
            return "already_over"   # an old calendar is being loaded into the portal
        people, host = m.get("ATTENDEE_LIST"), str(m.get("MEETING_HOST") or "")
        ids = {str(p.get("id")) for p in people if isinstance(p, dict)} if isinstance(people, list) else set()
        if re.fullmatch(r"[1-9]\d{0,14}", host):
            ids.add(host)
        if self.s.agent in ids:
            return "agent_invited"
        if len(ids) < 2:
            return "one_person"
        origin = str(m.get("PARENT_ID") or number)
        # Before the sending: two events at once, or a restart, must not make two hints.
        if not self.state.first(origin if re.fullmatch(r"[1-9]\d{0,14}", origin) else number, now):
            return "told_before"
        meeting = m.get("MEETING")
        chat = str(meeting.get("CHAT_ID") or "") if isinstance(meeting, dict) else ""
        if re.fullmatch(r"[1-9]\d{0,14}", chat):
            self.call(AT_EVENT, "im.message.add", key, DIALOG_ID="chat" + chat, MESSAGE=self.s.text, SYSTEM="Y")
            return "told_in_chat"
        if host not in ids:
            return "no_host"
        sent = self.call(AT_EVENT, "im.notify.system.add", key, USER_ID=int(host), MESSAGE=self.s.text)
        return "told_host" if sent else "host_not_active"


def handler(hint):
    slots = threading.BoundedSemaphore(AT_ONCE)

    class Handler(BaseHTTPRequestHandler):
        timeout, server_version, sys_version = 5, "hint", ""

        def answer(self, status):
            self.send_response(status)
            self.send_header("content-length", "0")
            self.send_header("connection", "close")
            self.end_headers()
            self.wfile.flush()
            self.close_connection = True

        def do_POST(self):
            if self.path != hint.s.path:
                return self.answer(404)
            length = self.headers.get("content-length", "")
            if not re.fullmatch(r"\d{1,6}", length) or int(length) > MAX_BODY or self.headers.get("transfer-encoding"):
                return self.answer(413)
            if not slots.acquire(timeout=10):
                return self.answer(503)
            try:
                raw = self.rfile.read(int(length))
                try:
                    pairs = urllib.parse.parse_qsl(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=60)
                except ValueError:
                    return self.answer(400)
                work = hint.accept(dict(pairs)) if len(dict(pairs)) == len(pairs) else None
                self.answer(200 if work else 403)
                if work:
                    work()
            finally:
                slots.release()

        def log_message(self, *_):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, listening, handler):
        super().__init__(None, handler, bind_and_activate=False)
        self.socket.close()
        self.socket = listening

    def handle_error(self, request, client_address):
        say(f"request: {type(sys.exc_info()[1]).__name__}")   # never the text of an error: a request may stand in it


def main(argv):
    settings = Settings(os.environ.get("MEETING_HINT_CONFIG", "/etc/meeting-hint.json"))
    if argv in (["check"], ["caddy"]):
        return say("the settings are right" if argv == ["check"] else settings.caddy())
    os.umask(0o077)
    state = State(os.environ.get("STATE_DIRECTORY", "/var/lib/meeting-hint"))
    command = argv[0] if argv else ""
    if command == "serve":
        if os.environ.get("LISTEN_FDS") != "1":
            raise SystemExit("started by meeting-hint.socket only")
        Server(socket.socket(fileno=3), handler(Hint(settings, state))).serve_forever()
    elif command == "open-install":
        minutes = int(argv[1]) if len(argv) > 1 else 15
        if not 1 <= minutes <= 60:
            raise SystemExit("minutes: 1 to 60")
        state.put(install_until=int(time.time()) + minutes * 60)
        say(f"one request of installation is taken within {minutes} min")
    elif command == "enable" and len(argv) == 2:
        app = state.get()
        if not app.get("mark"):
            raise SystemExit("the application is not installed yet")
        if argv[1] != app["code"]:
            raise SystemExit("another application was installed: the code is not the one given")
        state.put(enabled=1, install_until=0)
        say("enabled")
    elif command == "disable":
        state.put(enabled=0, install_until=0)
        say("disabled")
    elif command == "status":
        app = state.get()
        with state.open() as db:
            told = db.execute("select count(*) from told").fetchone()[0]
        say(json.dumps({"installed": bool(app.get("mark")), "code": app.get("code"), "enabled": app.get("enabled") == "1",
                        "install_open": int(app.get("install_until", 0)) > time.time(), "meetings_told": told}, ensure_ascii=False))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
