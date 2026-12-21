"""The agent's own browser (С133): service limits, profile places, sign-ins only from the store.
Without a browser and without network; the live check with a browser runs on the test stand (VALLIS_BROWSER_LIVE=1)."""
import json
import os
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import tools

LAUNCHER = ROOT / "deploy/persistent-browser/vallis-browser"
CLI = runpy.run_path(str(LAUNCHER))
G = CLI["client"].__globals__


class Home:
    """A temporary home for the CLI's own folder."""

    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)

    def __enter__(self):
        self.patch = patch.dict(G, {"home": lambda: self.path})
        self.patch.start()
        return self.path

    def __exit__(self, *exc):
        self.patch.stop()
        self.dir.cleanup()


class PersistentBrowserTest(unittest.TestCase):
    def test_selected_for_both_installation_roles_and_needs_the_bundle(self):
        registry = tools.load()
        line = registry["persistent-browser"]
        self.assertEqual(line["kind"], "cli")
        self.assertIn("vallis-web", line["requires"])
        for kind in ("assistant", "employee"):
            self.assertTrue(tools.select(registry, kind)[0]["persistent-browser"][0])

    def test_user_service_has_ceiling_lifetime_and_profile_in_home(self):
        with Home() as home, patch.dict(G, {"manager": lambda: (["systemd-run", "--user"], {})}), \
                patch("os.getuid", return_value=1234):
            cmd, _ = CLI["start_command"](Path("/b"), Path("/l/vallis-browser"))
            self.assertIn("--unit=vallis-browser-1234.service", cmd)
            self.assertIn("--property=MemoryMax=1610612736", cmd)          # the vallis-web ceiling
            self.assertIn("--property=MemorySwapMax=0", cmd)
            self.assertIn("--property=KillMode=control-group", cmd)
            self.assertIn("--property=RuntimeMaxSec=1800s", cmd)
            self.assertIn(f"--setenv=VALLIS_BROWSER_STATE={home / '.local/share/vallis/browser'}", cmd)
            self.assertNotIn("--property=DynamicUser=yes", cmd)
            self.assertEqual(cmd[-4:], ["/b/venv/bin/python", "-I", "/l/vallis-browser", "--daemon"])
            self.assertEqual(stat.S_IMODE((home / ".local/share/vallis/browser").stat().st_mode), 0o700)

    def test_root_never_runs_the_browser_as_root(self):
        with Home(), patch.dict(G, {"manager": lambda: (["systemd-run"], {})}), patch("os.getuid", return_value=0):
            cmd, _ = CLI["start_command"](Path("/root/b"), Path("/usr/local/bin/vallis-browser"))
            for prop in ("DynamicUser=yes", "ProtectHome=yes", "StateDirectory=vallis-browser", "StateDirectoryMode=0700",
                         "BindReadOnlyPaths=/root/b:/run/vallis-browser-bundle"):
                self.assertIn(f"--property={prop}", cmd)
            # systemd checks the program before it mounts the bundle: the system Python starts the service
            self.assertEqual(cmd[-4:], ["/usr/bin/python3", "-I", "/run/vallis-browser-launcher", "--daemon"])
            self.assertIn("--setenv=VALLIS_BROWSER_BUNDLE=/run/vallis-browser-bundle", cmd)
            self.assertEqual(CLI["state_dir"](), Path("/var/lib/vallis-browser"))
            self.assertEqual(CLI["socket_path"](), Path("/run/vallis-browser-0/sock"))

    def test_idle_stop_is_short(self):
        self.assertLessEqual(CLI["IDLE"], 180)
        self.assertLessEqual(CLI["MAX_TABS"], 4)

    def test_public_sites_only_unless_a_local_host_is_allowed(self):
        with Home() as home:
            for bad in ("file:///etc/hosts", "http://localhost/", "http://127.0.0.1:18133/", "https://u:p@example.org/"):
                with self.subTest(bad=bad), self.assertRaises(CLI["Fail"]):
                    CLI["validate_url"](bad)
            (home / ".config/vallis").mkdir(parents=True)
            (home / ".config/vallis/browser-allow-hosts").write_text("# stand site\n127.0.0.1:18133\n")
            self.assertEqual(CLI["validate_url"]("http://127.0.0.1:18133/login"), "http://127.0.0.1:18133/login")
            with self.assertRaises(CLI["Fail"]):
                CLI["validate_url"]("http://127.0.0.1:8080/")       # another port stays closed

    def test_remembered_sign_in_has_names_only_and_a_closed_file(self):
        with Home() as home:
            CLI["remember"]("example.org", "https://example.org/login", "EXAMPLE_PASSWORD", user="agent@example.org")
            path = home / ".local/share/vallis/browser/logins.json"
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            saved = json.loads(path.read_text())["example.org"]
            self.assertEqual(saved["password_secret"], "EXAMPLE_PASSWORD")
            self.assertEqual(set(saved), {"url", "password_secret", "user", "saved"})
            with self.assertRaises(CLI["Fail"]):     # the page must be on the very host (www. is another site)
                CLI["remember"]("example.org", "https://www.example.org/login", "EXAMPLE_PASSWORD", user="a")
            with self.assertRaises(CLI["Fail"]):
                CLI["remember"]("example.org", "https://example.org/login", "not a name", user="a")

    def test_secret_goes_through_the_store_never_through_arguments(self):
        with Home(), patch("shutil.which", return_value="/usr/local/bin/vallis-secret"), \
                patch("subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            CLI["client"](["fill", "4", "--secret", "SITE_PASSWORD", "--site", "Example.org", "--tab", "t1"])
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[:4], ["/usr/local/bin/vallis-secret", "run", "SITE_PASSWORD", "--"])
            self.assertIn("_fill-env", cmd)
            self.assertIn("example.org", cmd)
            self.assertEqual(cmd[cmd.index("--env") + 1], "SITE_PASSWORD")

    def test_no_store_no_password(self):
        with Home(), patch("shutil.which", return_value=None), self.assertRaises(CLI["Fail"]):
            CLI["client"](["fill", "4", "--secret", "SITE_PASSWORD", "--site", "example.org"])

    def test_open_signs_in_again_by_itself_when_the_site_logged_out(self):
        with Home():
            CLI["remember"]("example.org", "https://example.org/login", "EXAMPLE_PASSWORD", user="agent@example.org")
            seen = []
            with patch.dict(G, {"call": lambda req, start=True: {"url": "https://example.org/login", "login_form": "example.org"},
                                "with_store": lambda names, inner: seen.append((names, inner)) or 0}):
                self.assertEqual(CLI["client"](["open", "https://example.org/account", "--tab", "t1"]), 0)
            names, inner = seen[0]
            self.assertEqual(names, ["EXAMPLE_PASSWORD"])
            self.assertEqual(inner[inner.index("--then") + 1], "https://example.org/account")
            self.assertEqual(inner[inner.index("--user") + 1], "agent@example.org")

    def test_open_without_remembered_sign_in_only_tells(self):
        with Home(), patch.dict(G, {"call": lambda req, start=True: {"url": "https://x.org/login", "login_form": "x.org"},
                                    "with_store": lambda *a: self.fail("no store without a remembered sign-in")}):
            self.assertEqual(CLI["client"](["open", "https://x.org/"]), 0)

    def test_tab_is_the_conversation(self):
        with patch.dict(os.environ, {"BB_THREAD_ID": "thr_abc"}):
            self.assertEqual(CLI["tab_name"](SimpleNamespace(tab=None)), "thr_abc")
        self.assertEqual(CLI["tab_name"](SimpleNamespace(tab="x")), "x")

    def test_reset_only_when_asked(self):
        with Home(), self.assertRaises(CLI["Fail"]):
            CLI["client"](["reset"])

    def test_filled_values_never_come_back(self):
        browser = CLI["Browser"](Path("/nonexistent"))
        browser.secrets.add("s3cr3t-Value")
        self.assertEqual(browser.redact({"text": ["a s3cr3t-Value b"], "n": 1}), {"text": ["a ••• b"], "n": 1})

    def test_service_refuses_without_its_memory_ceiling(self):
        with patch.dict(G, {"cgroup_dir": lambda: Path("/sys/fs/cgroup/user.slice")}), self.assertRaises(CLI["Fail"]):
            CLI["daemon"]()

    def test_click_by_text_or_by_ref_never_both(self):
        sent = []
        with Home(), patch.dict(G, {"call": lambda req, start=True: sent.append(req) or {"url": "u"}}):
            self.assertEqual(CLI["client"](["click", "--text", "Рассказать о себе", "--tab", "t"]), 0)
            self.assertEqual(CLI["client"](["click", "3", "--tab", "t"]), 0)
            for bad in (["click"], ["click", "3", "--text", "x"]):
                with self.assertRaises(CLI["Fail"]):
                    CLI["client"](bad + ["--tab", "t"])
        self.assertEqual(sent, [{"op": "click_text", "tab": "t", "text": "Рассказать о себе", "exact": False},
                                {"op": "click", "tab": "t", "ref": "3"}])

    def test_snapshot_lists_what_only_a_script_makes_clickable(self):
        js = CLI["SNAPSHOT_JS"]
        for part in ("[onclick]", "cursor === 'pointer'", "tag: 'clickable'", "CLICK_SCAN"):
            self.assertIn(part, js)

    def test_status_without_a_browser_starts_nothing(self):
        with Home(), patch.dict(G, {"call": lambda req, start=True: None if not start else self.fail("started")}):
            self.assertEqual(CLI["client"](["status"]), 0)


@unittest.skipUnless(os.environ.get("VALLIS_BROWSER_LIVE") == "1", "a real browser: only on the test stand")
class LiveBrowserTest(unittest.TestCase):
    """Run as the stand's account: VALLIS_BROWSER_LIVE=1 python3 -m unittest tests.test_persistent_browser.
    Needs 127.0.0.1:18134 in ~/.config/vallis/browser-allow-hosts; uses its own tab and site, signs out after."""
    PORT = 18134

    def setUp(self):
        self.site = subprocess.Popen([sys.executable, "-I", str(ROOT / "tests/fixtures/login_site.py"), "--port", str(self.PORT)])
        self.addCleanup(self.site.wait, 10)
        self.addCleanup(self.site.terminate)
        self.base = f"http://127.0.0.1:{self.PORT}"
        for _ in range(50):
            try:
                urllib.request.urlopen(self.base + "/login", timeout=1)
                break
            except OSError:
                import time
                time.sleep(0.1)

    def cli(self, *args):
        done = subprocess.run([str(LAUNCHER), *args, "--tab", "live-test"] if args[0] not in ("close", "status") else
                              [str(LAUNCHER), *args], text=True, capture_output=True, timeout=240)
        return done.returncode, done.stdout + done.stderr

    def test_sign_in_survives_closing_and_is_restored_after_the_site_drops_it(self):
        self.addCleanup(self.cli, "close")
        code, out = self.cli("open", self.base + "/register")
        self.assertEqual(code, 0, out)
        refs = {line.split("]")[0].strip(" ["): line for line in out.splitlines() if line.strip().startswith("[")}
        name = next(r for r, l in refs.items() if "name=name" in l)
        email = next(r for r, l in refs.items() if "name=email" in l)
        password = next(r for r, l in refs.items() if "type=password" in l)
        self.cli("type", name, "Live")
        self.cli("type", email, "live@example.org")
        code, out = subprocess.run(["vallis-secret", "put", "LIVE_TEST_PASSWORD", "--generate", "--what", "live test"],
                                   capture_output=True, text=True).returncode, ""
        self.addCleanup(subprocess.run, ["vallis-secret", "remove", "LIVE_TEST_PASSWORD"], capture_output=True)
        code, out = self.cli("fill", password, "--secret", "LIVE_TEST_PASSWORD", "--site", "127.0.0.1")
        self.assertEqual(code, 0, out)
        self.assertNotIn("type=password value=\"", out.replace('value="(filled)"', ""))
        code, out = self.cli("press", "Enter")
        code, out = self.cli("login", self.base + "/login", "--user", "live@example.org", "--password-secret", "LIVE_TEST_PASSWORD")
        self.assertEqual(code, 0, out)
        self.addCleanup(self.cli, "forget", "--site", "127.0.0.1", "--recipe")
        self.assertIn("Личный кабинет", out)
        self.assertEqual(self.cli("close")[0], 0)
        code, out = self.cli("open", self.base + "/account")
        self.assertIn("Вы вошли как live@example.org", out)
        urllib.request.urlopen(urllib.request.Request(self.base + "/admin/logout-all", method="POST"), timeout=5)
        code, out = self.cli("open", self.base + "/account")
        self.assertIn("by itself", out)
        self.assertIn("Вы вошли как live@example.org", out)

    def test_blocks_without_a_button_are_listed_and_pressed_by_text(self):
        self.addCleanup(self.cli, "close")
        code, out = self.cli("open", self.base + "/about")
        self.assertEqual(code, 0, out)
        listed = [l for l in out.splitlines() if " clickable " in l]
        self.assertTrue(any("РАССКАЗАТЬ О СЕБЕ" in l.upper() for l in listed), out)
        self.assertTrue(any("Изменить фото" in l for l in listed), out)
        self.assertTrue(any("Подробнее" in l for l in listed), out)        # inside a pointer block too long to list
        code, out = self.cli("click", "--text", "рассказать о себе")
        self.assertEqual(code, 0, out)
        self.assertIn("Форма «О себе» открыта", out)
        ref = next(l.split("]")[0].strip(" [") for l in out.splitlines() if "Изменить фото" in l and " clickable " in l)
        code, out = self.cli("click", ref)
        self.assertIn("Второй блок открыт", out)
        code, out = self.cli("click", "--text", "нет такого текста")
        self.assertNotEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
