import base64, contextlib, hashlib, importlib.machinery, importlib.util, io, json, tempfile, unittest, urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "deploy" / "google" / "google-connect"
loader = importlib.machinery.SourceFileLoader("google_connect", str(PATH))
spec = importlib.util.spec_from_loader("google_connect", loader)
gc = importlib.util.module_from_spec(spec); loader.exec_module(gc)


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
        self.assertIn('[mcp_servers.google-workspace]', block)
        self.assertIn('"run", "GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "--"', block)
        self.assertIn("workspace-mcp==2.5.0", block)
        self.assertIn("mcp-google-sheets==0.6.3", block)
        self.assertNotIn("GOOGLE_OAUTH_CLIENT_SECRET =", block)   # never a value in the settings file

    def login(self, answer=None, scope=None, state=None, email="agent@example.com", catalog=True, down=False,
              extra="&code=c0de", old_state=None):
        """link, then finish with the address of the localhost page; returns (outcome, requests to Google, home)."""
        home = Path(tempfile.mkdtemp()); self.addCleanup(__import__("shutil").rmtree, home)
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


if __name__ == "__main__":
    unittest.main()
