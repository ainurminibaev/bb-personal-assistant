"""The agent's own browser (С133): service limits, profile places, sign-ins only from the store.
Without a browser and without network; the live check with a browser runs on the test stand."""
import asyncio
import base64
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


REAL = {name: G[name] for name in ("conversation", "owner_turn", "own_processes")}
G["own_processes"] = lambda proc="/proc": False   # the tests themselves may run in a sandbox


class Home:
    """A temporary home for the CLI's own folder."""

    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)

    def __enter__(self):
        self.patch = patch.dict(G, {"home": lambda: self.path, "conversation": lambda: "t", "owner_turn": lambda: True})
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
            CLI["client"](["fill", "4", "--secret", "SITE_PASSWORD", "--site", "Example.org", "--tab", "t1", "--bind"])
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[:4], ["/usr/local/bin/vallis-secret", "run", "SITE_PASSWORD", "--"])
            self.assertIn("_fill-env", cmd)
            self.assertIn("example.org", cmd)
            self.assertEqual(cmd[cmd.index("--env") + 1], "SITE_PASSWORD")

    def test_a_password_goes_only_to_the_site_it_is_kept_for(self):
        Fail, went = CLI["Fail"], []
        with Home() as home, patch.dict(G, {"with_store": lambda names, inner: went.append((names[0], inner)) or 0}):
            fill = lambda name, site, *more: CLI["client"](["fill", "4", "--secret", name, "--site", site, *more])
            with self.assertRaises(Fail):
                fill("SITE_PASSWORD", "example.org")
            fill("SITE_PASSWORD", "example.org", "--bind")       # the first time: said to be for this site
            fill("SITE_PASSWORD", "example.org")
            for other in ("evil.example", "www.example.org", "example.org.evil.example"):
                with self.subTest(other=other), self.assertRaises(Fail):
                    fill("SITE_PASSWORD", other)
            with self.assertRaises(Fail):                         # nor by the sign-in form of another site
                CLI["client"](["login", "https://evil.example/", "--user", "u", "--password-secret", "SITE_PASSWORD"])
            CLI["client"](["login", "https://example.org/in", "--user", "u", "--password-secret", "SITE_PASSWORD"])
            CLI["remember"]("two.example", "https://two.example/", "TWO_PASSWORD", user_secret="TWO_LOGIN")
            fill("TWO_PASSWORD", "two.example")                   # a remembered sign-in is enough
            self.assertNotIn("--open-field", went[-1][1])
            fill("TWO_LOGIN", "two.example")                      # the login name goes to an ordinary field
            self.assertIn("--open-field", went[-1][1])
            self.assertEqual(stat.S_IMODE((home / ".local/share/vallis/browser/secret-sites.json").stat().st_mode), 0o600)
            (home / ".local/share/vallis/browser/secret-sites.json").write_text("{torn")
            with self.assertRaises(Fail):
                fill("SITE_PASSWORD", "example.org", "--bind")

    def test_a_new_password_is_made_once_and_only_under_a_new_name(self):
        Fail, calls = CLI["Fail"], []

        def run(cmd, **more):
            calls.append(cmd)
            if cmd[1] == "put":
                kept.append(cmd[2])
            return SimpleNamespace(returncode=0, stdout="".join(f"{name}  own  вход\n" for name in kept), stderr="")
        kept = ["OLD_PASSWORD"]
        with Home(), patch("shutil.which", return_value="/s"), patch("subprocess.run", run):
            fill = lambda name, site: CLI["client"](["fill", "4", "--new-password", name, "--site", site])
            fill("NEW_PASSWORD", "example.org")
            fill("NEW_PASSWORD", "example.org")                   # the second field of the form
            self.assertEqual(sum(c[1] == "put" for c in calls), 1)
            for name, site in (("OLD_PASSWORD", "example.org"), ("NEW_PASSWORD", "evil.example")):
                with self.subTest(name=name), self.assertRaises(Fail):
                    fill(name, site)
            self.assertEqual(sum(c[1] == "put" for c in calls), 1)
            kept.remove("NEW_PASSWORD")                           # taken out of the store: made again, for the same site only
            with self.assertRaises(Fail):
                fill("NEW_PASSWORD", "evil.example")
            fill("NEW_PASSWORD", "example.org")
            self.assertEqual(sum(c[1] == "put" for c in calls), 2)

    def test_typed_only_over_https_into_a_password_field(self):
        done = []

        class Field:
            kind = "password"

            async def evaluate(self, js): return self.kind
            async def fill(self, value): done.append(value)
        with tempfile.TemporaryDirectory() as state:
            b, field = CLI["Browser"](Path(state)), Field()
            frame = SimpleNamespace(url="https://example.org/in")

            async def page(tab, create=True): return frame
            async def nothing(*a): return {}
            b.page, b.settle, b.snapshot, b.locate = page, nothing, nothing, lambda tab, ref: (frame, field)
            ask = lambda **more: asyncio.run(b.handle({"op": "fill", "site": "example.org", "value": "s3cret-value", **more}))
            ask()
            self.assertEqual(done, ["s3cret-value"])
            for url, kind in (("http://example.org/in", "password"), ("https://evil.example/", "password"), ("https://example.org/in", "text")):
                frame.url, field.kind = url, kind
                with self.subTest(url=url, kind=kind), self.assertRaises(CLI["Fail"]):
                    ask()
            ask(shown=True)
            self.assertEqual(len(done), 2)
            with self.assertRaises(CLI["Fail"]):
                asyncio.run(b.handle({"op": "press", "key": "Control+V"}))

    def test_no_picture_of_a_shown_password(self):
        with tempfile.TemporaryDirectory() as state:
            b, texts = CLI["Browser"](Path(state)), ["Вход"]

            async def evaluate(js): return texts

            async def screenshot(**more): return b"png"
            frame = SimpleNamespace(is_detached=lambda: False, evaluate=evaluate)
            shown = SimpleNamespace(url="https://example.org/", frames=[frame], screenshot=screenshot)

            async def page(tab, create=True): return shown
            b.page = page
            b.secrets.add("s3cret-value")
            asyncio.run(b.handle({"op": "screenshot"}))
            texts.append("s3cret-value")
            with self.assertRaises(CLI["Fail"]):
                asyncio.run(b.handle({"op": "screenshot"}))
            b.secrets.add("p@ss word+1")
            for text in ("https://e.org/?p=p%40ss+word%2B1", "https://e.org/?p=p%40ss%20word%2B1", "… p@ss wor"):
                self.assertNotIn("ss", b.redact(text))

    def test_every_connection_goes_to_a_public_address(self):
        """The router resolves the name itself; the browser of the page never gets anywhere else."""
        public, names = CLI["public"], {}
        for bad in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "0.0.0.0", "100.64.0.1", "224.0.0.1", "::1", "fe80::1%eth0", "fd00::1", "::ffff:127.0.0.1",
                    "2002:7f00:1::", "64:ff9b::7f00:1"):
            self.assertFalse(public(bad), bad)
        for good in ("93.184.216.34", "2606:2800:220:1::1", "64:ff9b::5db8:d822"):
            self.assertTrue(public(good), good)

        async def scenario():
            went = []

            async def site(reader, writer):
                went.append(await reader.readuntil(b"\r\n\r\n"))
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                await writer.drain()
                writer.close()
            server = await asyncio.start_server(site, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            browser = SimpleNamespace(exit=None, routes={}, allowed=set())
            router = CLI["Router"](browser)
            await router.start()
            loop = asyncio.get_running_loop()

            async def resolve(host, port, **more):
                return [(2, 1, 6, "", (a, port)) for a in names[host]]

            async def get(host, method="GET"):
                r, w = await asyncio.open_connection("127.0.0.1", router.port)
                target = f"{host}:{port}" if method == "CONNECT" else f"http://{host}:{port}/x"
                w.write(f"{method} {target} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
                await w.drain()
                answer = await asyncio.wait_for(r.read(12), 10)
                w.close()
                return answer
            names.update({"inside.example": ["127.0.0.1"], "127.0.0.1": ["127.0.0.1"], "both.example": ["10.0.0.1", "::1"]})
            with patch.object(loop, "getaddrinfo", resolve):
                for host in names:
                    for method in ("GET", "CONNECT"):
                        self.assertIn(b"502", await get(host, method), (host, method))
                    self.assertEqual(router.failures[host][1], "private")
                browser.exit, browser.routes = {"proxy": f"socks5://127.0.0.1:{port}"}, {"inside.example": "2999-01-01", "localhost": "2999-01-01"}
                for host in ("inside.example", "localhost"):      # nor is the exit asked for it
                    self.assertIn(b"502", await get(host))
                self.assertEqual(went, [])
                browser.exit, browser.allowed = None, {f"127.0.0.1:{port}"}    # the stand's own site
                self.assertIn(b"200", await get("127.0.0.1"))
                self.assertIn(b"502", await get("inside.example"))
                # this server by its own address that counts as public: only the ports it serves to everybody
                browser.allowed = set()
                with patch.dict(G, {"public": lambda a: True}):
                    self.assertIn(b"502", await get("inside.example"))
            self.assertEqual(len(went), 1)
            server.close()
            router.server.close()
        asyncio.run(scenario())

    def test_the_browser_starts_only_behind_the_router(self):
        with tempfile.TemporaryDirectory() as state:
            b, started = CLI["Browser"](Path(state)), []

            async def launch(profile, **more):
                started.append(more["args"])
                return SimpleNamespace(set_default_timeout=lambda t: None, pages=[])
            b.pw = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))

            async def scenario():
                await b.launch()
                self.assertIn(f"--proxy-server=http://127.0.0.1:{b.router.port}", started[0])
                self.assertIn("--proxy-bypass-list=<-loopback>", started[0])
                b.router.server.close()

                async def broken(): raise OSError("no port")
                b.router.start = broken
                with self.assertRaises(OSError):
                    await b.launch()
            asyncio.run(scenario())
            self.assertEqual(len(started), 1)

    def test_no_store_no_password(self):
        with Home(), patch("shutil.which", return_value=None), self.assertRaises(CLI["Fail"]):
            CLI["client"](["fill", "4", "--secret", "SITE_PASSWORD", "--site", "example.org", "--bind"])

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
        with patch.dict(G, {"conversation": lambda: "thr_abc"}):
            self.assertEqual(CLI["tab_name"](SimpleNamespace(cmd="open", tab=None)), "thr_abc")
        with patch.dict(G, {"agent_env": lambda: None}), self.assertRaisesRegex(CLI["Fail"], "no conversation is seen"):
            CLI["tab_name"](SimpleNamespace(cmd="open", tab="x"))

    def test_a_tab_stays_with_its_conversation(self):
        with patch.dict(G, {"conversation": lambda: "thr_a"}):
            name = lambda cmd, tab=None: CLI["tab_name"](SimpleNamespace(cmd=cmd, tab=tab))
            self.assertEqual([name("open"), name("open", "board"), name("open", "thr_b")], ["thr_a", "thr_a:board", "thr_a:thr_b"])
            self.assertEqual([name("_fill-env", "thr_a"), name("_fill-env", "thr_a:board")], ["thr_a", "thr_a:board"])
            for other in ("thr_b", "thr_ab", None):
                with self.assertRaises(CLI["Fail"]):
                    name("_fill-env", other)

    def test_outside_a_conversation_nothing_opens(self):
        with Home(), patch.dict(G, {"conversation": REAL["conversation"], "owner_turn": REAL["owner_turn"], "agent_env": lambda: None,
                                    "call": lambda *a, **k: self.fail("not asked"), "with_store": lambda *a: self.fail("nothing typed")}):
            for args in (["status"], ["open", "https://a.example/"], ["fill", "3", "--secret", "A", "--site", "a.example", "--bind"], ["mail"], ["close"]):
                with self.subTest(args=args), self.assertRaisesRegex(CLI["Fail"], "no conversation is seen"):
                    CLI["client"](args)

    def test_the_work_check_needs_no_conversation(self):
        asked = []
        with Home(), patch.dict(G, {"conversation": REAL["conversation"], "agent_env": lambda: None,
                                    "call": lambda req, start=True: asked.append(req) or {}}):
            self.assertEqual(CLI["client"](["--work-check"]), 0)
        self.assertEqual([(r["op"], r["tab"], r["url"]) for r in asked], [("open", "status-check", "https://example.com")])

    def proc(self, rows, port=4242, keeper=10):
        """A /proc with these processes: {pid: (parent, words, environment)}; `keeper` answers on BB's port."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for pid, (parent, words, env) in rows.items():
            one = Path(folder.name) / str(pid)
            (one / "fd").mkdir(parents=True)
            (one / "stat").write_text(f"{pid} (a) b) S {parent} 1 1 0")
            (one / "cmdline").write_bytes(b"\0".join(w.encode() for w in words) + b"\0")
            (one / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()))
            os.symlink("socket:[77]" if pid == keeper else "socket:[78]", one / "fd" / "3")
        net = Path(folder.name) / "net"
        net.mkdir()
        line = "   0: 0100007F:%04X 00000000:0000 %s 00000000:00000000 00:00000000 00000000  1000        0 %d 1 0\n"
        (net / "tcp").write_text("  sl  local_address\n" + line % (port, "0A", 77) + line % (port, "01", 78))
        return folder.name

    SCRIPT = "/srv/bb/plugins/automations/scripts/auto_aaaaaaaaaaa/script.sh"
    RUN = {"BB_AUTOMATION_ID": "auto_aaaaaaaaaaa", "BB_AUTOMATION_RUN_ID": "run_1", "BB_SERVER_URL": "http://127.0.0.1:4242", "PATH": "/x"}

    def started(self, script=None, env=None, parent=10, **more):
        rows = {10: (1, ["node", "index.js"], {}), 20: (parent, script or ["/usr/bin/bash", self.SCRIPT], self.RUN if env is None else env),
                30: (20, ["python3", "move.py"], {}), **more.pop("rows", {})}
        return CLI["program"](self.proc(rows, **more), 30)

    def test_a_scheduled_program_is_known_by_the_bb_above_it(self):
        self.assertEqual(self.started()[:2], ("auto_aaaaaaaaaaa", "run_1"))
        self.assertIsNone(self.started(parent=1))
        self.assertIsNone(self.started(keeper=99))
        self.assertIsNone(self.started(port=4243))
        self.assertIsNone(self.started(script=["bash", "/tmp/move.sh"]))
        self.assertIsNone(self.started(script=["bash", "-c", self.SCRIPT]))
        self.assertIsNone(self.started(env={**self.RUN, "BB_AUTOMATION_ID": "auto_bbbbbbbbbbb"}))
        self.assertIsNone(self.started(env={k: v for k, v in self.RUN.items() if k != "BB_AUTOMATION_RUN_ID"}))
        self.assertIsNone(self.started(env={k: v for k, v in self.RUN.items() if k != "BB_SERVER_URL"}))

    def as_program(self, code, stdout="", stderr="", seen=None):
        def run(words, **k):
            (seen if seen is not None else []).append((words, k["env"]))
            return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)
        G["TOLD"].clear()
        self.addCleanup(G["TOLD"].clear)
        for one in (patch.dict(G, {"conversation": REAL["conversation"], "owner_turn": REAL["owner_turn"], "agent_env": lambda: None, "own_processes": lambda: False,
                                   "program": lambda: ("auto_aaaaaaaaaaa", "run_1", {**self.RUN, "BB_THREAD_ID": "thr_other"})}),
                    patch("shutil.which", return_value="/x/bb"), patch("subprocess.run", run)):
            one.start()
            self.addCleanup(one.stop)

    def test_a_program_works_in_the_conversation_that_made_it(self):
        seen = []
        self.as_program(0, '{"thread":"thr_maker","kind":"guest"}\n', seen=seen)
        name = lambda cmd="open", tab=None: CLI["tab_name"](SimpleNamespace(cmd=cmd, tab=tab))
        self.assertEqual([name(), name(tab="board"), name(tab="thr_other")], ["thr_maker:auto_aaaaaaaaaaa", "thr_maker:board", "thr_maker:thr_other"])
        with self.assertRaises(CLI["Fail"]):
            name("_fill-env", "thr_other")
        self.assertFalse(REAL["owner_turn"]())
        self.assertEqual([w for w, _ in seen], [["/x/bb", "personal-assistant", "program-conversation", "--automation", "auto_aaaaaaaaaaa", "--run", "run_1"]])
        self.assertNotIn("BB_THREAD_ID", seen[0][1])                          # the platform is not told a conversation by the program

    def test_the_owners_program_has_the_owners_rights(self):
        self.as_program(0, '{"thread":"thr_o","kind":"owner"}')
        self.assertTrue(REAL["owner_turn"]())

    def test_a_refused_program_opens_nothing_and_says_what_to_do(self):
        self.as_program(1, stderr="no_access: Whoever made this program's schedule has no working tools in that conversation now.")
        with Home(), patch.dict(G, {"conversation": REAL["conversation"], "call": lambda *a, **k: self.fail("nothing is opened")}), \
                self.assertRaisesRegex(CLI["Fail"], "no_access: Whoever"):
            CLI["client"](["open", "https://a.example/"])

    def test_an_answer_that_is_not_understood_opens_nothing(self):
        for said in ("", "guest", "[]", '{"thread":"thr_a"}'):
            self.as_program(0, said)
            with self.subTest(said=said), self.assertRaisesRegex(CLI["Fail"], "not understood"):
                REAL["conversation"]()

    def test_in_a_sandbox_the_refusal_names_it(self):
        with tempfile.TemporaryDirectory() as proc:
            os.mkdir(f"{proc}/1")
            for name, own in (("systemd", False), ("init", False), ("bwrap", True)):
                Path(f"{proc}/1/comm").write_text(name + "\n")
                self.assertEqual(REAL["own_processes"](proc), own)
        with patch.dict(G, {"agent_env": lambda: None, "own_processes": lambda: True}), self.assertRaisesRegex(CLI["Fail"], "sandbox"):
            REAL["conversation"]()

    def test_what_only_the_owner_may(self):
        def nothing(*a, **k):
            self.fail("nothing is done")
        env = {"BB_THREAD_ID": "thr_a", "BB_CLI": "bb", "PATH": "/x"}
        with Home(), patch.dict(G, {"conversation": REAL["conversation"], "owner_turn": REAL["owner_turn"], "agent_env": lambda: env, "with_store": nothing, "call": nothing}), \
                patch("shutil.which", return_value="/x/bb"):
            for said, code in (("guest", 0), ("", 1)):       # no answer is not the owner
                with patch("subprocess.run", return_value=SimpleNamespace(returncode=code, stdout=said)):
                    for args in (["status"], ["reset", "--yes"], ["forget", "--site", "a.example"], ["fill", "3", "--secret", "A", "--site", "a.example", "--bind"],
                                 ["remember", "--site", "a.example", "--url", "https://a.example/", "--user", "u", "--password-secret", "A"],
                                 ["fill", "3", "--secret", "A", "--site", "a.example", "--open-field"], ["login", "https://a.example/", "--user", "u", "--password-secret", "A", "--bind"],
                                 ["login", "https://a.example/", "--user-secret", "B", "--password-secret", "A"]):
                        with self.subTest(args=args), self.assertRaisesRegex(CLI["Fail"], "owner's own conversation"):
                            CLI["client"](args)
            asked = []
            with patch("subprocess.run", side_effect=lambda cmd, **k: asked.append((cmd[0], k["env"]["BB_THREAD_ID"])) or SimpleNamespace(returncode=0, stdout="owner\n")):
                self.assertTrue(CLI["owner_turn"]())
            self.assertEqual(asked, [("/x/bb", "thr_a")])

    def test_a_password_is_never_the_login(self):
        with Home(), patch.dict(G, {"with_store": lambda *a: self.fail("nothing typed")}):
            CLI["remember"]("a.example", "https://a.example/in", "A_PASS", "me")
            for args in (["login", "--site", "a.example", "--user-secret", "A_PASS"], ["login", "https://a.example/in", "--user-secret", "A_PASS", "--password-secret", "A_PASS"],
                         ["remember", "--site", "a.example", "--url", "https://a.example/in", "--user-secret", "A_PASS", "--password-secret", "B_PASS"]):
                with self.subTest(args=args), self.assertRaisesRegex(CLI["Fail"], "is a password"):
                    CLI["client"](args)
        with tempfile.TemporaryDirectory() as state:
            b = CLI["Browser"](Path(state))
            with self.assertRaisesRegex(CLI["Fail"], "the password itself"):
                asyncio.run(b.login("t", "a.example", None, "s3cret-value", "s3cret-value"))
            self.assertIn("s3cret-value", b.secrets)

    def test_a_guest_does_not_change_a_kept_sign_in(self):
        with Home(), patch.dict(G, {"owner_turn": lambda: False, "login_via_store": lambda *a, **k: 0}):
            CLI["bind"]("A_PASS", "a.example")
            CLI["client"](["login", "https://a.example/in", "--user", "first", "--password-secret", "A_PASS"])     # a new account is remembered
            CLI["client"](["login", "https://a.example/other", "--user", "second", "--password-secret", "A_PASS"])
            self.assertEqual((CLI["recipes"]()["a.example"]["user"], CLI["recipes"]()["a.example"]["url"]), ("first", "https://a.example/in"))

    def test_a_picture_goes_only_into_a_picture(self):
        png = "iVBORw0KGgo="
        with Home() as home, patch.dict(G, {"call": lambda *a, **k: {"png": png}}):
            other, mine, link = home / "a.png", home / "b.png", home / "c.png"
            other.write_text("not a picture")
            link.symlink_to(home / "d")
            for bad in (home / ".bashrc", other, link):
                with self.subTest(bad=bad), self.assertRaises((CLI["Fail"], OSError)):
                    CLI["client"](["screenshot", str(bad)])
            self.assertEqual(other.read_text(), "not a picture")
            for _ in range(2):
                CLI["client"](["screenshot", str(mine)])
            self.assertEqual(mine.read_bytes(), base64.b64decode(png))

    def test_a_silent_address_does_not_hold_the_next_one(self):
        async def scenario():
            async def resolve(host, port, **more):
                return [(2, 1, 6, "", (a, port)) for a in (*(f"2606:2800:220:1::{n}" for n in range(1, 9)), "93.184.216.34")]

            async def connect(address, port):
                if ":" in address:
                    await asyncio.sleep(60)
                return address, SimpleNamespace(get_extra_info=lambda what: (what,), close=lambda: None)
            with patch.object(asyncio.get_running_loop(), "getaddrinfo", resolve), patch("asyncio.open_connection", connect):
                reader, _ = await asyncio.wait_for(CLI["connect_public"]("a.example", 443), 5)
                self.assertEqual(reader, "93.184.216.34")
        asyncio.run(scenario())

    def test_what_a_letter_gives_away_is_hidden_only_in_its_tab(self):
        with tempfile.TemporaryDirectory() as state:
            b = CLI["Browser"](Path(state))

            class Page:
                url = "https://app.example/reset?token=RESETTOKEN12345"

                def is_detached(self): return False
                async def evaluate(self, js, args):
                    link = {"n": 1, "tag": "a", "type": "", "name": "", "label": "", "text": "Войти", "value": "", "href": "https://app.example/in?token=MAGIC98765", "checked": None}
                    return {"elements": [link, {**link, "href": "/in?token=MAGIC98765"}], "text": "код 482913, RESETTOKEN12345", "password": False}
                async def title(self): return "x"
            page = Page()
            page.frames = [page]
            b.letters["t"], b.by_letter = {"482913"}, {"t"}
            here, there = asyncio.run(b.snapshot("t", page)), asyncio.run(b.snapshot("other", page))
            self.assertEqual((here["url"], here["text"]), ("https://app.example/…", ""))
            self.assertEqual(here["elements"], ['[1] a "Войти" → app.example', '[1] a "Войти" → this site'])
            self.assertIn("482913", there["text"])

            async def current(tab, create=True): return page
            b.page = current
            with self.assertRaisesRegex(CLI["Fail"], "no picture"):
                asyncio.run(b.handle({"op": "screenshot", "tab": "t"}))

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
            self.assertEqual(CLI["client"](["click", "--text", "Рассказать о себе"]), 0)
            self.assertEqual(CLI["client"](["click", "3"]), 0)
            for bad in (["click"], ["click", "3", "--text", "x"]):
                with self.assertRaises(CLI["Fail"]):
                    CLI["client"](bad)
        self.assertEqual(sent, [{"op": "click_text", "tab": "t", "text": "Рассказать о себе", "exact": False},
                                {"op": "click", "tab": "t", "ref": "3"}])

    def test_snapshot_lists_what_only_a_script_makes_clickable(self):
        js = CLI["SNAPSHOT_JS"]
        for part in ("[onclick]", "cursor === 'pointer'", "tag: 'clickable'", "CLICK_SCAN"):
            self.assertIn(part, js)

    def test_status_without_a_browser_starts_nothing(self):
        with Home(), patch.dict(G, {"call": lambda req, start=True: None if not start else self.fail("started")}):
            self.assertEqual(CLI["client"](["status"]), 0)


if __name__ == "__main__":
    unittest.main()
