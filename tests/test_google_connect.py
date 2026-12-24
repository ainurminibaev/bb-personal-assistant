import base64, contextlib, hashlib, http.server, importlib.machinery, importlib.util, io, json, os, shutil, socket, tempfile, threading, time, unittest, urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "deploy" / "google" / "google-connect"
loader = importlib.machinery.SourceFileLoader("google_connect", str(PATH))
spec = importlib.util.spec_from_loader("google_connect", loader)
gc = importlib.util.module_from_spec(spec); loader.exec_module(gc)
START = gc.start_receiver


class GoogleConnect(unittest.TestCase):
    def test_login_in_both_forms(self):
        token = {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": " ".join(gc.SCOPES)}
        ws, sheets = gc.token_files(token, "cid", "csec", now=datetime(2026, 11, 24, 13, 0, tzinfo=timezone.utc))
        self.assertEqual(sorted(ws), ["client_id", "client_secret", "expiry", "refresh_token", "scopes", "token", "token_uri"])
        self.assertEqual(ws["expiry"], "2026-11-24T14:00:00")
        self.assertEqual(sheets["expiry"], "2026-11-24T14:00:00Z")
        self.assertEqual(sheets["universe_domain"], "googleapis.com")
        self.assertEqual(len(ws["scopes"]), 10)

    def test_codex_block_takes_keys_from_the_store(self):
        block = gc.codex_block("/var/lib/agent", "/opt/bin/uvx", "/opt/bin/vallis-secret")
        self.assertIn('VALLIS_SECRET_OUTPUT = "raw"', block)
        self.assertIn('[mcp_servers.google-workspace]', block)
        self.assertIn('"run", "GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "--"', block)
        self.assertIn("workspace-mcp==2.5.0", block)
        self.assertIn("mcp-google-sheets==0.6.3", block)
        self.assertNotIn("GOOGLE_OAUTH_CLIENT_SECRET =", block)   # never a value in the settings file

    def test_a_key_is_taken_whole_in_a_conversation(self):
        with tempfile.TemporaryDirectory() as folder:
            tool = Path(folder) / "vallis-secret"
            tool.write_text('#!/bin/sh\n[ "$VALLIS_SECRET_OUTPUT" = raw ] && echo id-1 || echo "***"\n'); tool.chmod(0o755)
            with patch.dict(os.environ, {"PATH": folder + ":" + os.environ["PATH"], "BB_THREAD_ID": "thr_1"}):
                self.assertEqual(gc.secret("GOOGLE_OAUTH_CLIENT_ID"), "id-1")

    def login(self, answer=None, scope=None, state=None, email="agent@example.com", catalog=True, down=False,
              extra="&code=c0de", old_state=None):
        """link, then finish with the address of the localhost page; returns (outcome, requests to Google, home)."""
        home = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, home)
        sent = []

        def google(request, timeout=0):
            if down:
                raise gc.urllib.error.URLError("timed out")
            sent.append((request.full_url, dict(urllib.parse.parse_qsl((request.data or b"").decode()))))
            if request.full_url.endswith("/token"):
                reply = {"access_token": "at", "refresh_token": "rt", "scope": " ".join(gc.SCOPES if scope is None else scope)}
            else:
                reply = {"email": answer or email, "user": {"emailAddress": answer or email}}
            return io.BytesIO(json.dumps(reply).encode())

        out = io.StringIO()
        if catalog:
            (home / ".bb").mkdir(); (home / ".bb" / "tool-sources.json").write_text('{"mcpServers": {"google-workspace": {}}}')
        with (patch.object(gc, "HOME", home), patch.object(gc, "STATE", home / ".secrets" / "state"),
              patch.object(gc, "secret", lambda name: name.lower()),
              patch.object(gc.urllib.request, "urlopen", google), patch.object(gc.shutil, "which", lambda p: "/opt/bin/" + p),
              patch.object(gc.subprocess, "run"), contextlib.redirect_stdout(out)):
            gc.link(email)
            asked = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(out.getvalue().strip()).query))
            page = home / "page"; page.write_text(f"{gc.REDIRECT}?state={state or asked['state']}{extra}")
            if old_state:
                gc.STATE.write_text(old_state)
            results = []
            for _ in range(2):   # the same address once more
                try:
                    gc.finish(page, home); results.append("ok")
                except SystemExit as error:
                    results.append(str(error))
        return results, asked, sent, home

    def test_the_address_works_once_and_only_with_the_key_of_its_link(self):
        results, asked, sent, home = self.login()
        self.assertEqual(results[0], "ok")
        self.assertIn("state differs", results[1])                       # spent: not even sent to Google again
        exchange = [body for url, body in sent if url.endswith("/token")]
        self.assertEqual(len(exchange), 1)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(exchange[0]["code_verifier"].encode()).digest()).decode().rstrip("=")
        self.assertEqual((asked["code_challenge"], asked["code_challenge_method"]), (challenge, "S256"))
        self.assertNotIn(exchange[0]["code_verifier"], json.dumps(asked))   # the key itself is not in the link
        self.assertTrue((home / ".secrets/google-workspace/agent@example.com.json").is_file())
        self.assertFalse((home / ".codex/config.toml").exists())         # the catalog starts both servers
        catalog = home / ".bb/tool-sources.json"
        self.assertEqual(sorted(json.loads(catalog.read_text())["mcpServers"]), ["google-sheets", "google-workspace"])
        self.assertEqual(catalog.stat().st_mode & 0o777, 0o600)
        *_, home = self.login(catalog=False)
        self.assertIn("mcp_servers.google-workspace", (home / ".codex/config.toml").read_text())

    def test_a_foreign_address_account_or_partial_consent_leaves_nothing(self):
        for case, words in (({"state": "other"}, "state differs"),
                            ({"answer": "someone@example.com"}, "signed in as someone@example.com"),
                            ({"scope": [s for s in gc.SCOPES if not s.endswith("/documents")]}, "ticked: documents")):
            with self.subTest(case=case):
                results, _, sent, home = self.login(**case)
                self.assertIn(words, results[0])
                # A revocation would end the account's other logins to the shared app (another agent's working one).
                self.assertFalse([url for url, _ in sent if "revoke" in url])
                self.assertEqual("myaccount.google.com/connections" in results[0], "answer" in case)
                self.assertNotIn("c0de", results[0])
                for left in (".secrets/google-workspace", ".secrets/google-sheets", ".codex/config.toml"):
                    self.assertFalse((home / left).exists(), left)

    def test_a_cancelled_consent_keeps_the_link_and_no_answer_is_said_in_words(self):
        results, _, sent, home = self.login(extra="&error=access_denied")
        self.assertEqual(len(set(results)), 1)                           # the second try is not «spent»
        self.assertIn("access_denied", results[0])
        self.assertEqual((sent, (home / ".secrets/state").exists()), ([], True))
        results, _, _, home = self.login(down=True)
        self.assertIn("Google did not answer", results[0])
        self.assertFalse((home / ".secrets/google-workspace").exists())

    def test_a_link_of_the_former_version_is_refused_and_an_address_is_optional(self):
        results, *_ = self.login(old_state="plain-state-of-0.4.52")
        self.assertIn("run link again", results[0])
        results, asked, *_ = self.login(email=None, answer="agent@example.com")
        self.assertEqual((results[0], "login_hint" in asked), ("ok", False))


class ReturnPage(unittest.TestCase):
    """The person copies nothing: the receiver behind the agent's own public address."""
    def setUp(self):
        self.home = home = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, home)
        (home / ".bb").mkdir(); (home / ".bb/tool-sources.json").write_text('{"mcpServers": {"google-workspace": {}}}')
        self.settings = {"redirect": "https://platform.example.com/google/return", "label": "acme", "port": 0}
        (home / "return.json").write_text(json.dumps(self.settings))
        self.sent, self.answer, self.scope, self.log_stop = [], "agent@example.com", gc.SCOPES, False
        real, sent = gc.urllib.request.urlopen, self.sent

        def google(request, timeout=0):
            url = request if isinstance(request, str) else request.full_url
            if "127.0.0.1" in url:
                return real(request, timeout=timeout)
            sent.append((url, dict(urllib.parse.parse_qsl((request.data or b"").decode()))))
            return io.BytesIO(json.dumps({"access_token": "at", "refresh_token": "rt", "scope": " ".join(self.scope)} if url.endswith("/token")
                                         else {"email": self.answer, "user": {}}).encode())

        for what in (patch.object(gc, "HOME", home), patch.object(gc, "STATE", home / ".secrets/state"),
                     patch.object(gc, "RESULT", home / ".secrets/result"), patch.object(gc, "RETURN", home / "return.json"),
                     patch.object(gc, "secret", lambda name: name.lower()), patch.object(gc.shutil, "which", lambda p: "/opt/bin/" + p),
                     patch.object(gc.urllib.request, "urlopen", google), patch.object(gc, "start_receiver", lambda page: None),
                     patch.object(gc, "stop_receiver", lambda: self.sent.append("stopped") if self.log_stop else None)):
            what.start(); self.addCleanup(what.stop)

    def link(self, hours=1):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            gc.link("agent@example.com", {"hours": hours, "folder": self.home})
        return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(out.getvalue().strip()).query))

    def serve(self):
        server = gc.receiver(0, self.home)
        thread = threading.Thread(target=server.serve_forever); thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(5), server.server_close()))
        return server, thread, f"http://127.0.0.1:{server.server_address[1]}/google/return"

    def post(self, url, **q):
        with gc.urllib.request.urlopen(gc.urllib.request.Request(url, data=urllib.parse.urlencode(q).encode()), timeout=5) as r:
            return json.load(r)[0]

    def test_the_login_comes_by_itself_once_and_the_receiver_ends(self):
        asked = self.link()
        self.assertEqual(asked["redirect_uri"], self.settings["redirect"])
        self.assertRegex(asked["state"], r"^acme\.[A-Za-z0-9_-]{43}$")     # what relay.nginx lets through
        server, thread, url = self.serve()
        noise = io.StringIO()
        with contextlib.redirect_stderr(noise), contextlib.redirect_stdout(noise):
            self.assertEqual(self.post(url, state="acme." + "x" * 43, code="c0de"), "Ссылка больше не действует")
            self.assertEqual(self.post(url, state=asked["state"], error="access_denied"), "Доступ не выдан")
            self.assertEqual(self.sent, [])                                # neither reached Google nor spent the link
            self.assertEqual(self.post(url, state=asked["state"], code="c0de"), "Готово")
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(noise.getvalue(), "")                            # no request is written anywhere
        self.assertEqual(self.sent[0][1]["redirect_uri"], self.settings["redirect"])
        self.assertIn("done: agent@example.com", gc.status())
        self.assertNotIn("c0de", (self.home / ".secrets/result").read_text())
        self.assertEqual((self.home / ".secrets/result").stat().st_mode & 0o777, 0o600)
        with self.assertRaises(gc.Refused):
            gc.complete({"state": asked["state"], "code": "c0de"}, self.home)

    def test_another_account_missing_permissions_and_an_old_link_are_refused(self):
        for title, change in (("Вход не тем аккаунтом", {"answer": "someone@example.com"}),
                              ("Отмечены не все галочки", {"scope": ["https://www.googleapis.com/auth/drive"]})):
            with self.subTest(title):
                asked = self.link(); _, _, url = self.serve()
                with patch.multiple(self, **change):
                    self.assertEqual(self.post(url, state=asked["state"], code="c0de"), title)
                self.assertTrue(gc.status().startswith("refused: "))
                self.assertFalse((self.home / ".secrets/google-workspace").exists())
        self.sent.clear()
        asked = self.link(hours=1)
        with patch.object(gc.time, "time", lambda now=gc.time.time(): now + 3601):
            with self.assertRaisesRegex(gc.Refused, "expired"):
                gc.complete({"state": asked["state"], "code": "c0de"}, self.home)
        self.assertEqual((self.sent, (self.home / ".secrets/state").exists()), ([], False))

    def test_the_page_is_closed_to_everything_foreign_and_never_repeats_the_address(self):
        self.link(); _, _, url = self.serve()
        with gc.urllib.request.urlopen(url + "", timeout=5) as r:
            body, head = r.read().decode(), r.headers
        self.assertNotRegex(body, r"(?i)src=|href=|https?://")
        self.assertIn("default-src 'none'", head["Content-Security-Policy"])
        self.assertEqual((head["Referrer-Policy"], head["Cache-Control"]), ("no-referrer", "no-store"))
        script = body.split("<script>")[1].split("</script>")[0]
        self.assertIn(base64.b64encode(hashlib.sha256(script.encode()).digest()).decode(), head["Content-Security-Policy"])
        for bad in (url + "?state=a&code=b", url + "/other"):
            with self.assertRaises(gc.urllib.error.HTTPError):
                gc.urllib.request.urlopen(bad, timeout=5)

    def test_a_slow_or_a_crowding_stranger_does_not_keep_the_person_out(self):
        asked = self.link()
        server = gc.receiver(0, self.home, patience=1, room=3)
        thread = threading.Thread(target=server.serve_forever); thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(5), server.server_close()))
        port = server.server_address[1]
        slow = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(6)]
        self.addCleanup(lambda: [c.close() for c in slow])
        until, alive = time.monotonic() + 4, set(slow)
        for c in slow:
            c.sendall(b"POST /google/return HTTP/1.1\r\nContent-Length: 500\r\n\r\n")
        while alive and time.monotonic() < until:       # a byte at a time: one long timeout per read would never end it
            time.sleep(0.2)
            for c in list(alive):
                try:
                    c.sendall(b"x"); c.setblocking(False)
                    if c.recv(1) == b"":
                        alive.discard(c)
                except BlockingIOError:
                    c.setblocking(True)
                except OSError:
                    alive.discard(c)
        self.assertEqual(alive, set())
        self.assertEqual(self.post(f"http://127.0.0.1:{port}/google/return", state=asked["state"], code="c0de"), "Готово")

    def test_the_receiver_ends_even_when_the_person_has_closed_the_page(self):
        asked = self.link()
        server, thread, url = self.serve()
        with patch.object(server.RequestHandlerClass, "reply", side_effect=BrokenPipeError):
            body = urllib.parse.urlencode({"state": asked["state"], "code": "c0de"}).encode()
            with socket.create_connection(server.server_address, timeout=5) as c:
                c.sendall(b"POST /google/return HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % len(body) + body); c.recv(1)
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(gc.status().startswith("done: "))

    def test_a_saved_login_is_not_called_refused_when_the_servers_cannot_be_connected(self):
        asked = self.link(); _, _, url = self.serve()
        with patch.object(gc, "sheets_to_catalog", side_effect=PermissionError):
            self.assertEqual(self.post(url, state=asked["state"], code="c0de"), "Готово")
        self.assertRegex(gc.status(), r"^done: .*NOT connected \(PermissionError\)")

    def test_a_link_for_a_person_names_the_account_and_ends_the_former_receiver_first(self):
        for argv in (["link", "--page"], ["link", "--page", "--email"], ["link", "--email", "--page"], ["link", "--page", "--email", "agent"]):
            with self.subTest(argv), self.assertRaisesRegex(SystemExit, "--email"):
                gc.main(argv)
        self.assertFalse((self.home / ".secrets/state").exists())
        self.log_stop = True
        with patch.object(gc, "private", lambda path, data: self.sent.append(path.name)):
            self.link()
        self.assertEqual(self.sent, ["stopped", "state"])

    def test_waiting_is_said_only_while_the_receiver_answers(self):
        self.link(); server, _, _ = self.serve()
        until = gc.time.strftime("%Y-%m-%dT%H:%MZ", gc.time.gmtime(gc.time.time() + 3600))
        gc.private(gc.RESULT, {"state": "waiting", "until": until})
        self.settings["port"] = server.server_address[1]
        (self.home / "return.json").write_text(json.dumps(self.settings))
        self.assertEqual(gc.status(), f"waiting until {until}")
        with http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler) as other:   # not ours
            with patch.object(http.server.SimpleHTTPRequestHandler, "log_message", lambda *a: None):
                stranger = threading.Thread(target=other.handle_request); stranger.start()
                self.assertFalse(gc.answers(other.server_address[1])); stranger.join(5)
        state = (self.home / ".secrets/state").read_text()
        gc.private(self.home / ".secrets/state", {"state": "acme.another"})      # the port is held by another agent's receiver
        self.assertFalse(gc.answers(server.server_address[1]))
        (self.home / ".secrets/state").write_text(state)
        server.shutdown(); server.server_close()
        self.assertIn("not running", gc.status())

    def test_a_service_that_does_not_answer_is_not_a_link(self):
        ran = []
        with patch.object(gc, "start_receiver", START), patch.object(gc, "answers", lambda port: False), \
                patch.object(gc.time, "sleep", lambda s: None), patch.object(gc.time, "monotonic", iter(range(0, 1000, 5)).__next__), \
                patch.dict(gc.os.environ, {"HTTPS_PROXY": "http://user:pass@192.0.2.1:1"}), \
                patch.object(gc.subprocess, "run", lambda argv, **k: ran.append(argv) or gc.subprocess.CompletedProcess(argv, 0, "", "")):
            with self.assertRaisesRegex(SystemExit, "port taken"):
                self.link()
        self.assertNotIn("user:pass", str(ran))
        self.assertIn("--setenv=HTTPS_PROXY", ran[0])
        self.assertEqual([(self.home / ".secrets" / n).exists() for n in ("state", "result")], [False, False])

    def test_a_restarted_receiver_ends_at_the_term_and_does_not_wait_for_a_spent_link(self):
        gc.receive(self.home)                                             # no link: returns at once
        self.link(hours=1 / 3600)
        started = time.monotonic(); gc.receive(self.home)
        self.assertLess(time.monotonic() - started, 5)

    def test_without_settings_the_administrator_is_named(self):
        (self.home / "return.json").unlink()
        with self.assertRaisesRegex(SystemExit, "administrator"):
            self.link()


if __name__ == "__main__":
    unittest.main()
