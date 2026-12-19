"""Network exit by country (С132): the setting, the general signs of a refusing site, the retry through the
fallback exit and its mark, and the old behaviour without the setting. No network, no browser, no BB."""
import asyncio
import io
import json
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import egress
import organization
import setup
import tools

WEB = runpy.run_path(str(ROOT / "deploy/web-reading/vallis-web"))
BROWSER = runpy.run_path(str(ROOT / "deploy/persistent-browser/vallis-browser"))
EXIT = {"proxy": "socks5://127.0.0.1:1080", "country": "RU", "name": "office"}
SETTING = {"country": "DE", "exit": EXIT}
BLOCK_PAGE = "It seems there is no connection to the site. Disable the VPN and refresh the page."


class SettingTest(unittest.TestCase):
    def test_valid_setting_and_its_problems(self):
        self.assertEqual(egress.validate(SETTING), (SETTING, []))
        self.assertEqual(egress.validate({"country": "ru"})[0], {"country": "RU"})
        for bad in ({"country": "Germany"}, {"country": "DE", "exit": {**EXIT, "proxy": "socks5://u:p@h:1"}},
                    {"country": "DE", "exit": {**EXIT, "proxy": "ftp://h:1"}},
                    {"country": "RU", "exit": EXIT}, {"country": "DE", "exit": {**EXIT, "name": ""}},
                    {"country": "DE", "extra": 1}):
            self.assertTrue(egress.validate(bad)[1], bad)
        for port in ("99999", "abc", "0"):
            self.assertTrue(egress.validate({"country": "DE", "exit": {**EXIT, "proxy": f"socks5://h:{port}"}})[1])
        self.assertIn("broken", egress.describe([1])[0])

    def test_write_read_remove(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertIsNone(egress.read(home))
            self.assertIn("off", egress.describe(None)[0])
            egress.write(home, SETTING)
            self.assertEqual(egress.read(home), SETTING)
            lines = egress.describe(egress.read(home), check=lambda proxy: (False, "does not answer"))
            self.assertIn("office (RU)", lines[1])
            self.assertIn("does not answer", lines[1])
            with self.assertRaises(ValueError):
                egress.write(home, {"country": "X"})
            self.assertEqual(egress.read(home), SETTING)
            self.assertTrue(egress.remove(home))
            self.assertIsNone(egress.read(home))

    def test_organization_field_employee_wins_and_false_removes(self):
        self.assertIn("egress", organization.EMPLOYEE_FIELDS)
        self.assertEqual(egress.described({"egress": SETTING}, {}), SETTING)
        self.assertEqual(egress.described({"egress": SETTING}, {"egress": False}), False)
        self.assertIsNone(egress.described({}, {}))
        with tempfile.TemporaryDirectory() as home, redirect_stdout(io.StringIO()):
            self.assertEqual(setup.apply_egress(None, Path(home)), [])
            self.assertIsNone(egress.read(home))
            self.assertEqual(setup.apply_egress(SETTING, Path(home)), [])
            self.assertEqual(egress.read(home), SETTING)
            self.assertTrue(setup.apply_egress({"country": "?"}, Path(home)))  # a problem, the setting stays
            self.assertEqual(egress.read(home), SETTING)
            setup.apply_egress(False, Path(home))
            self.assertIsNone(egress.read(home))

    def test_tools_command_sets_keeps_and_removes(self):
        with tempfile.TemporaryDirectory() as home, redirect_stdout(io.StringIO()) as out, \
                patch.object(tools, "Account", lambda name=None: SimpleNamespace(home=Path(home), give=None)), \
                patch.object(egress, "check_exit", lambda proxy, timeout=5: (True, "answers")):
            tools.main(["egress", "--country", "DE", "--exit-proxy", EXIT["proxy"], "--exit-country", "RU",
                        "--exit-name", "office"])
            self.assertEqual(egress.read(home), SETTING)
            tools.main(["egress", "--country", "NL"])  # the exit stays
            self.assertEqual(egress.read(home)["exit"], EXIT)
            tools.main(["egress", "--off"])
            self.assertIsNone(egress.read(home))
        self.assertIn("office (RU)", out.getvalue())


class SignsTest(unittest.TestCase):
    def test_general_signs(self):
        refused = WEB["refused"]
        for status in (403, 429, 451, 498):
            self.assertEqual(refused(status, "anything"), f"HTTP {status}")
        self.assertIn("block page", refused(200, BLOCK_PAGE))
        for page in ("Доступ ограничен: подозрительная активность с вашего IP", "Please complete the CAPTCHA",
                     "Access denied", "Just a moment...", "Похоже, вы робот? Подтвердите, что вы не робот"):
            self.assertTrue(refused(200, page), page)

    def test_ordinary_pages_are_not_refusals(self):
        refused = WEB["refused"]
        self.assertIsNone(refused(200, "Example Domain. This domain is for use in illustrative examples."))
        self.assertIsNone(refused(404, "Not found"))
        self.assertIsNone(refused(None, ""))
        # a long article that mentions a VPN or a captcha is content, not a block page
        self.assertIsNone(refused(200, "How to set up a VPN. " + "Lorem ipsum dolor sit amet. " * 200))

    def test_the_two_tools_share_the_same_signs(self):
        for name in ("BLOCK_STATUS", "BLOCK_PAGE"):
            self.assertEqual(WEB[name], BROWSER[name])
        self.assertEqual(WEB["BLOCK_TEXT"].pattern, BROWSER["BLOCK_TEXT"].pattern)


class WebReadTest(unittest.TestCase):
    """vallis-web read(): the worker runs are replaced; what is run and what is printed is checked."""

    def run_read(self, setting, results, way="auto"):
        calls = []

        def scoped(runtime, engine, url="", proxy="", detect=False, capture=False):
            calls.append((proxy, detect, capture))
            return results.pop(0)

        g = WEB["read"].__globals__
        with patch.dict(g, {"scoped": scoped, "egress_setting": lambda: setting}), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = WEB["read"](Path("/x"), "scrapling", "https://www.example.ru/", way)
        return code, out.getvalue(), calls

    def test_without_the_setting_exactly_as_before(self):
        code, out, calls = self.run_read(None, [0])
        self.assertEqual((code, calls), (0, [("", False, False)]))

    def test_open_site_goes_direct_once(self):
        code, out, calls = self.run_read(SETTING, [(0, "Catalog of goods", None)])
        self.assertEqual(calls, [("", True, True)])
        self.assertEqual(out.strip(), "Catalog of goods")

    def test_refused_site_through_the_exit_with_a_mark(self):
        code, out, calls = self.run_read(SETTING, [(0, BLOCK_PAGE, "HTTP 403"), (0, "Catalog of goods", None)])
        self.assertTrue(all(c[1] for c in calls))
        self.assertEqual([c[0] for c in calls], ["", EXIT["proxy"]])
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("[opened through the fallback exit office (RU)"))
        self.assertIn("HTTP 403", out.splitlines()[0])
        self.assertNotIn("Disable the VPN", out)

    def test_dropped_connection_also_retries(self):
        code, out, calls = self.run_read(SETTING, [(0, "", "a dropped connection (ERR_CONNECTION_RESET)"),
                                                   (0, "Catalog", None)])
        self.assertEqual(len(calls), 2)
        self.assertIn("fallback exit", out)

    def test_other_failures_are_not_refusals(self):
        code, out, calls = self.run_read(SETTING, [(1, "", None)])
        self.assertEqual((code, len(calls), out), (1, 1, ""))
        code, out, calls = self.run_read({"country": "DE"}, [(1, "", None)])
        self.assertNotIn("did not let", out)

    def test_broken_setting_is_refused_plainly(self):
        g = WEB["egress_setting"].__globals__
        with tempfile.TemporaryDirectory() as home, patch.dict(g, {"home": lambda: Path(home)}):
            target = Path(home, ".config/vallis/egress.json")
            target.parent.mkdir(parents=True)
            for bad in ({"country": "DE", "exit": {"country": "RU"}}, {"country": "DE", "exit": "x"},
                        {"country": "DE", "exit": {**EXIT, "proxy": 'socks5://a"b:1'}}, [1]):
                target.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    WEB["egress_setting"]()

    def test_worker_marks_a_dropped_connection(self):
        done = SimpleNamespace(returncode=1, args=["x"], stderr=b"Error: net::ERR_CONNECTION_RESET at https://a.ru/")
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertTrue(WEB["failed"](done, "detect"))
        self.assertTrue(out.getvalue().startswith(WEB["REFUSED"]))
        empty = SimpleNamespace(returncode=1, args=["x"], stderr=b"Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE at u")
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertTrue(WEB["failed"](empty, "detect"))
        self.assertIn("an HTTP error without a page", out.getvalue())
        with redirect_stderr(io.StringIO()), self.assertRaises(Exception):
            WEB["failed"](SimpleNamespace(returncode=1, args=["x"], stderr=b"MemoryError"), "detect")

    def test_refused_both_ways_is_one_honest_line(self):
        code, out, calls = self.run_read(SETTING, [(0, BLOCK_PAGE, "HTTP 403"), (0, BLOCK_PAGE, "HTTP 403")])
        self.assertTrue(out.startswith("[the site did not let the browser in, neither directly"))
        self.assertNotIn("opened through", out)

    def test_exit_down_is_said_honestly(self):
        code, out, calls = self.run_read(SETTING, [(0, BLOCK_PAGE, "HTTP 403"), (1, "", None)])
        self.assertNotEqual(code, 0)
        self.assertIn("could not be opened", out)

    def test_without_an_exit_honest_refusal(self):
        code, out, calls = self.run_read({"country": "DE"}, [(0, BLOCK_PAGE, "HTTP 403")])
        self.assertEqual(len(calls), 1)
        self.assertIn("did not let this server in: HTTP 403; no fallback exit is configured", out)

    def test_ways_by_hand(self):
        code, out, calls = self.run_read(SETTING, [(0, BLOCK_PAGE, "HTTP 403")], way="direct")
        self.assertEqual(len(calls), 1)
        self.assertIn("opened directly, as asked", out)
        code, out, calls = self.run_read(SETTING, [(0, "Catalog", None)], way="exit")
        self.assertEqual(calls, [(EXIT["proxy"], True, True)])
        self.assertIn("as asked", out)
        with self.assertRaises(ValueError):
            self.run_read(None, [], way="exit")

    def test_worker_marks_a_refusal_only_when_asked(self):
        # the worker's argument forms: (engine, url) as before; (engine, url, proxy, detect) with the setting
        self.assertIn("--proxy", [str(a) for a in WEB["obscura_command"](Path("/r"), "obscura", "https://a.ru/",
                                                                         EXIT["proxy"])])
        self.assertNotIn("--proxy", [str(a) for a in WEB["obscura_command"](Path("/r"), "obscura", "https://a.ru/")])


class FakePage:
    def __init__(self, url="about:blank"):
        self.url = url

    def is_closed(self):
        return False


class BrowserRoutesTest(unittest.TestCase):
    """vallis-browser: the site that refused goes through the exit (remembered), other sites stay direct."""

    def make(self, state, answers):
        Browser = BROWSER["Browser"]
        b = Browser(Path(state))
        b.restarts = 0
        gone = []

        async def goto(tab, url):
            status, text, failure = answers.pop(0)
            page = FakePage(url)
            b.last_text = text
            return page, status, failure

        async def snapshot(tab, page, text_limit=0):
            notes = []
            if b.through_exit(page.url):
                notes.append("opened through the fallback exit")
            return {"url": page.url, "text": b.last_text, "notes": notes}

        async def restart():
            b.restarts += 1
            b.proxied = bool(b.exit)
            b.tabs = {}  # a restart closes the pages

        async def page(tab, create=True):
            return b.tabs.setdefault(tab, FakePage("https://reopened.example/"))

        b.goto, b.snapshot, b.restart, b.page = goto, snapshot, restart, page
        return b, gone

    async def open(self, b, setting, url, way="auto"):
        await b.set_egress(setting)
        return await b.open("t", url, way)

    def test_refused_site_then_direct_for_others(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [(403, BLOCK_PAGE, None), (200, "Catalog", None), (200, "Example", None)])
            reply = asyncio.run(self.open(b, SETTING, "https://www.shop.example/t/x"))
            self.assertIn("shop.example", b.routes)
            self.assertEqual(b.restarts, 1)  # once, to go behind the router; remembering a site needs none
            self.assertEqual(reply["notes"], ["opened through the fallback exit", "directly the site answered: HTTP 403"])
            reply = asyncio.run(self.open(b, SETTING, "https://example.com/"))
            self.assertEqual(reply["notes"], [])
            self.assertEqual(json.loads((Path(state) / "exit-sites.json").read_text()).keys(), {"shop.example"})
            again = BROWSER["Browser"](Path(state))
            self.assertIn("shop.example", again.routes)  # remembered for the next start

    def test_no_setting_no_signs_no_routes(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [(403, BLOCK_PAGE, None)])
            reply = asyncio.run(self.open(b, None, "https://www.shop.example/"))
            self.assertEqual((reply["notes"], b.routes, b.restarts), ([], {}, 0))

    def test_without_an_exit_honest_note(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [(403, BLOCK_PAGE, None)])
            reply = asyncio.run(self.open(b, {"country": "DE"}, "https://www.shop.example/"))
            self.assertIn("no fallback exit is configured", reply["notes"][-1])
            self.assertEqual(b.routes, {})

    def test_exit_down_fails_honestly(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [(403, BLOCK_PAGE, None), (None, "", "net::ERR_TUNNEL_CONNECTION_FAILED")])
            with self.assertRaises(BROWSER["Fail"]) as caught:
                asyncio.run(self.open(b, SETTING, "https://www.shop.example/"))
            self.assertIn("could not be opened", str(caught.exception))
            self.assertEqual(b.routes, {})  # the exit did not help: not remembered

    def test_refused_also_through_the_exit_is_not_remembered(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [(403, BLOCK_PAGE, None), (403, BLOCK_PAGE, None)])
            reply = asyncio.run(self.open(b, SETTING, "https://www.shop.example/"))
            self.assertIn("neither directly", reply["notes"][-1])
            self.assertEqual(reply["url"], "https://reopened.example/")  # not the page the restart closed
            self.assertEqual(b.routes, {})

    def test_redirect_to_another_site_still_marked(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [(403, BLOCK_PAGE, None), (200, "Catalog", None)])
            real = b.goto

            async def goto(tab, url):
                page, status, failure = await real(tab, url)
                if "shop" in url and status == 200:
                    page.url = "https://id.example.net/"
                return page, status, failure
            b.goto = goto
            reply = asyncio.run(self.open(b, SETTING, "https://www.shop.example/"))
            self.assertIn("opened through the fallback exit office (RU)", reply["notes"])

    def test_exit_down_on_a_remembered_site(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [(502, "", None)])
            b.routes["shop.example"] = "2999-01-01"

            async def dead():
                return False
            b.exit_alive = dead
            with self.assertRaises(BROWSER["Fail"]) as caught:
                asyncio.run(self.open(b, SETTING, "https://www.shop.example/"))
            self.assertIn("does not answer", str(caught.exception))

    def test_direct_forgets_and_old_routes_expire(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "exit-sites.json").write_text(json.dumps({"shop.example": "2020-01-01", "market.example": "2999-01-01"}))
            b, _ = self.make(state, [(200, "Catalog", None)])
            self.assertEqual(set(b.routes), {"market.example"})
            b.routes["shop.example"] = "2999-01-01"
            asyncio.run(self.open(b, SETTING, "https://www.shop.example/", "direct"))
            self.assertNotIn("shop.example", b.routes)

    def test_no_exit_mark_when_the_browser_runs_direct(self):
        with tempfile.TemporaryDirectory() as state:
            b, _ = self.make(state, [])
            b.egress, b.routes, b.proxied = SETTING, {"shop.example": "2999-01-01"}, False  # a direct fallback start
            self.assertFalse(b.through_exit("https://www.shop.example/"))

    def test_router_sends_only_remembered_sites_through_the_exit(self):
        async def scenario():
            seen = []

            async def site(reader, writer):  # an origin: answers who it is
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
                writer.close()

            async def socks(reader, writer):  # a SOCKS5 exit that records the names it was asked for
                await reader.readexactly(3)
                writer.write(b"\x05\x00")
                head = await reader.readexactly(5)
                name = (await reader.readexactly(head[4])).decode()
                port = int.from_bytes(await reader.readexactly(2), "big")
                seen.append(name)
                up_r, up_w = await asyncio.open_connection("127.0.0.1", port)
                writer.write(b"\x05\x00\x00\x01" + bytes(6))
                await BROWSER["first_done"](BROWSER["pipe"](reader, up_w), BROWSER["pipe"](up_r, writer))
                writer.close()
                up_w.close()

            origin = await asyncio.start_server(site, "127.0.0.1", 0)
            exit_ = await asyncio.start_server(socks, "127.0.0.1", 0)
            oport, xport = origin.sockets[0].getsockname()[1], exit_.sockets[0].getsockname()[1]
            browser = SimpleNamespace(exit={**EXIT, "proxy": f"socks5://127.0.0.1:{xport}"}, routes={})
            router = BROWSER["Router"](browser)
            await router.start()

            async def fetch():
                r, w = await asyncio.open_connection("127.0.0.1", router.port)
                w.write(f"CONNECT 127.0.0.1:{oport} HTTP/1.1\r\n\r\n".encode())
                await w.drain()
                assert (await r.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
                w.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                await w.drain()
                body = await r.read()
                w.close()
                return body

            direct = await fetch()
            browser.routes["127.0.0.1"] = "2999-01-01"
            through = await fetch()
            browser.exit = {**EXIT, "proxy": "socks5://127.0.0.1:9"}  # the exit is down: 502, not a direct leak
            r, w = await asyncio.open_connection("127.0.0.1", router.port)
            w.write(f"CONNECT 127.0.0.1:{oport} HTTP/1.1\r\n\r\n".encode())
            await w.drain()
            down = await r.read()
            w.close()
            verdict = router.failures.get("127.0.0.1")
            browser.exit = {**EXIT, "proxy": f"socks5://127.0.0.1:{xport}"}
            # plain http: one request, the answer tells the browser to close; a name that does not resolve
            r, w = await asyncio.open_connection("127.0.0.1", router.port)
            w.write(f"GET http://127.0.0.1:{oport}/x HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n\r\n"
                    .encode())
            await w.drain()
            plain = await asyncio.wait_for(r.read(), 10)
            w.close()
            browser.routes.clear()
            r, w = await asyncio.open_connection("127.0.0.1", router.port)
            w.write(b"CONNECT no-such-name.invalid:443 HTTP/1.1\r\n\r\n")
            await w.drain()
            await asyncio.wait_for(r.read(), 30)
            w.close()
            for server in (origin, exit_, router.server):
                server.close()
            return direct, through, down, seen, verdict, plain, router.failures.get("no-such-name.invalid")

        direct, through, down, seen, verdict, plain, dns = asyncio.run(asyncio.wait_for(scenario(), 60))
        self.assertEqual(verdict, ("exit", "ConnectionRefusedError"))
        self.assertIn(b"Connection: close", plain)
        self.assertTrue(plain.endswith(b"ok"))
        self.assertEqual(dns, ("direct", "dns"))
        self.assertTrue(direct.endswith(b"ok") and through.endswith(b"ok"))
        self.assertEqual(seen[0], "127.0.0.1")  # only the remembered site went through the exit
        self.assertEqual(len(seen), 2)  # the CONNECT and the plain request of the remembered site, not the direct one
        self.assertTrue(down.startswith(b"HTTP/1.1 502"))

    def test_sites(self):
        site_of = BROWSER["site_of"]
        self.assertEqual(site_of("www.shop.example"), "shop.example")
        self.assertEqual(site_of("news.bbc.co.uk"), "bbc.co.uk")
        self.assertEqual(site_of("m.avito.ru"), "avito.ru")
        self.assertEqual(site_of("foo.github.io"), "foo.github.io")
        self.assertEqual(site_of("1.2.3.4"), "1.2.3.4")


if __name__ == "__main__":
    unittest.main()
