"""The organization's mailbox (update-architecture §7.3): takes reports and start marks, gives the policy, keeps the list
of expected installations. Small: the standard library's HTTP server and SQLite.

Who may do what (one key per party; the mailbox keeps only sha256 of keys):
    installation  its own report and start mark, its own policy
    server        the server's report (one per server; the executor holds it)
    installer     add an installation to the list, remove it, change its key            (organization's admin key)
    admin         the organization's summary, the policy within its limits (сдача 3)
    center        the reports of every organization kept here

The mailbox sets the time of receipt itself: how old a report is counts by this time, not by the server's clock.

    python3 -m updates mailbox serve --db /var/lib/vallis-updates-mailbox/mailbox.db --listen 127.0.0.1:38700
"""
import hashlib
import json
import secrets
import sqlite3
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 512 * 1024
PARTIES = ("installation", "server", "installer", "admin", "center")
SCHEMA = """
create table if not exists keys (hash text primary key, party text not null, organization text, installation text);
create table if not exists installations (id text primary key, organization text not null, name text not null,
    ring text not null, server text, role text, added integer not null, removed integer);
create table if not exists reports (installation text not null, kind text not null, received integer not null,
    body text not null, primary key (installation, kind));
create table if not exists servers (server text primary key, organization text not null, received integer not null,
    body text not null);
create table if not exists policy (installation text primary key, body text not null);
"""


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


class Store:
    def __init__(self, path, clock=time.time):
        self.path, self.clock, self.lock = str(path), clock, threading.Lock()
        with self.db() as db:
            db.executescript(SCHEMA)

    def db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    # keys
    def add_key(self, party, organization=None, installation=None, key=None):
        if party not in PARTIES:
            raise ValueError(party)
        key = key or secrets.token_urlsafe(32)
        with self.lock, self.db() as db:
            db.execute("insert into keys values (?,?,?,?)", (digest(key), party, organization, installation))
        return key

    def who(self, key):
        if not key:
            return None
        with self.db() as db:
            row = db.execute("select * from keys where hash=?", (digest(key),)).fetchone()
        return dict(row) if row else None

    # the list of installations (installer)
    def register(self, organization, installation, name, ring, server=None, role=None):
        with self.lock, self.db() as db:
            db.execute("insert into installations values (?,?,?,?,?,?,?,null) on conflict(id) do update set "
                       "name=excluded.name, ring=excluded.ring, server=excluded.server, role=excluded.role, removed=null",
                       (installation, organization, name, ring, server, role, int(self.clock())))
            db.execute("delete from keys where party='installation' and installation=?", (installation,))
        return self.add_key("installation", organization, installation)

    def remove(self, organization, installation):
        with self.lock, self.db() as db:
            done = db.execute("update installations set removed=? where id=? and organization=?",
                              (int(self.clock()), installation, organization)).rowcount
            db.execute("delete from keys where party='installation' and installation=?", (installation,))
        return bool(done)

    # reports (installation)
    def put(self, caller, report):
        kind = report.get("kind")
        if kind == "server":
            if caller["party"] != "server" or str(report.get("server")) != caller["installation"]:
                raise PermissionError("a server writes only its own report")
            with self.lock, self.db() as db:
                db.execute("insert or replace into servers values (?,?,?,?)",
                           (str(report["server"]), caller["organization"], int(self.clock()), json.dumps(report)))
            return
        if kind not in ("installation", "start"):
            raise ValueError("kind: installation, start or server")
        if caller["party"] != "installation" or report.get("installation") != caller["installation"]:
            raise PermissionError("an installation writes only its own cell")
        with self.lock, self.db() as db:
            listed = db.execute("select removed from installations where id=?", (caller["installation"],)).fetchone()
            if not listed or listed["removed"]:
                raise PermissionError("the installation is not in the list")
            db.execute("insert or replace into reports values (?,?,?,?)",
                       (caller["installation"], kind, int(self.clock()), json.dumps(report)))

    def policy(self, caller):
        with self.db() as db:
            row = db.execute("select body from policy where installation=?", (caller["installation"],)).fetchone()
        return json.loads(row["body"]) if row else {}

    # reading (admin, center)
    def fleet(self, organization=None):
        """(installations, reports, servers) for the summary; organization=None: every organization (center)."""
        with self.db() as db:
            where, args = ("where organization=?", (organization,)) if organization else ("", ())
            installs = [dict(r) for r in db.execute(f"select * from installations {where}", args)]
            ids = {i["id"] for i in installs}
            reports = {}
            for row in db.execute("select * from reports"):
                if row["installation"] in ids:
                    body = json.loads(row["body"])
                    body["received"] = row["received"]
                    reports.setdefault(row["installation"], {})[row["kind"]] = body
            servers = []
            for row in db.execute(f"select * from servers {where}", args):
                body = json.loads(row["body"])
                body["received"] = row["received"]
                servers.append(body)
        return installs, reports, servers


def handler(store):
    class Handler(BaseHTTPRequestHandler):
        server_version = "vallis-updates-mailbox"

        def log_message(self, *args):  # no request log: addresses of installations stay out of journals
            pass

        def _caller(self):
            header = self.headers.get("Authorization", "")
            return store.who(header.removeprefix("Bearer ").strip()) if header.startswith("Bearer ") else None

        def _answer(self, code, data):
            body = (json.dumps(data, ensure_ascii=False) + "\n").encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ValueError("too large")
            return json.loads(self.rfile.read(length) or b"{}")

        def do_GET(self):
            caller = self._caller()
            if self.path == "/v1/time":
                return self._answer(200, {"now": int(store.clock())})
            if not caller:
                return self._answer(401, {"error": "key"})
            if self.path == "/v1/policy" and caller["party"] == "installation":
                return self._answer(200, store.policy(caller))
            if self.path.startswith("/v1/summary") and caller["party"] in ("admin", "center"):
                from . import summary
                organization = caller["organization"] if caller["party"] == "admin" else None
                installs, reports, servers = store.fleet(organization)
                return self._answer(200, summary.build(installs, reports, servers, store.clock()))
            if self.path == "/v1/fleet" and caller["party"] in ("admin", "center"):
                organization = caller["organization"] if caller["party"] == "admin" else None
                installs, reports, servers = store.fleet(organization)
                return self._answer(200, {"installations": installs, "reports": reports, "servers": servers,
                                          "now": int(store.clock())})
            return self._answer(403, {"error": "not allowed"})

        def do_POST(self):
            caller = self._caller()
            if not caller:
                return self._answer(401, {"error": "key"})
            try:
                body = self._body()
                if self.path == "/v1/report":
                    store.put(caller, body)
                    return self._answer(200, {"received": int(store.clock())})
                if self.path == "/v1/installations" and caller["party"] == "installer":
                    key = store.register(caller["organization"], str(body["id"]), str(body["name"]),
                                         str(body["ring"]), body.get("server"), body.get("role"))
                    return self._answer(200, {"key": key})
                if self.path == "/v1/installations/remove" and caller["party"] == "installer":
                    return self._answer(200, {"removed": store.remove(caller["organization"], str(body["id"]))})
            except PermissionError as error:
                return self._answer(403, {"error": str(error)})
            except (ValueError, KeyError, TypeError) as error:
                return self._answer(400, {"error": type(error).__name__})
            return self._answer(403, {"error": "not allowed"})

    return Handler


def serve(db, listen="127.0.0.1:38700"):
    host, port = listen.rsplit(":", 1)
    store = Store(db)
    server = ThreadingHTTPServer((host, int(port)), handler(store))
    server.serve_forever()


def client(url, key, timeout=20):
    """send(report) for the executor's queue; key is a text or a function report -> key."""
    def send(report):
        own = key(report) if callable(key) else key
        request = urllib.request.Request(url.rstrip("/") + "/v1/report", data=json.dumps(report).encode(),
                                         headers={"Authorization": f"Bearer {own}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            if answer.status != 200:
                raise RuntimeError(answer.status)
    return send


def request(url, key, path, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url.rstrip("/") + path, data=data,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as answer:
        return json.loads(answer.read())
