"""Update center, сдача 2 («вижу»): the list, the release check, signed channels, the mailbox and the summary.

Acceptance of update-architecture §9 that code can prove without a server: a module without a line is refused with a
clear reason and seen in the summary with it; a channel with a smaller generation, expired or wrongly signed is rejected;
a clock 10 minutes off gives «не готова: часы»; no report for more than 26 hours by the mailbox's time and a listed
installation that never reported are both seen; 300 reports give a summary by exceptions that stays readable.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import tools  # noqa: E402
from updates import __main__ as cli  # noqa: E402
from updates import channel as ch  # noqa: E402
from updates import components, mailbox, observe, summary  # noqa: E402

REGISTRY = components.load()
HAS_SSH_KEYGEN = shutil.which("ssh-keygen") is not None


class TheList(unittest.TestCase):
    def test_installer_does_not_see_described_lines(self):
        installer = tools.load()
        self.assertTrue(set(installer) < set(REGISTRY))
        for name in ("bb-app", "codex-cli", "node", "backup", "telegram-bot-api", "organization-description"):
            self.assertIn(name, REGISTRY)
            self.assertNotIn(name, installer)
        self.assertTrue(all(t["kind"] in tools.TOOL_KINDS for t in installer.values()))

    def test_every_line_has_its_update_fields(self):
        for name, tool in REGISTRY.items():
            self.assertEqual(components.check_line(name, tool), [], name)

    def test_platform_release_check_passes(self):
        self.assertEqual(components.static_check(), [])

    def test_folder_source_and_missing_fields_are_refused(self):
        bad = dict(REGISTRY["image-gen"], source="path:/tmp/image-gen")
        self.assertTrue(any("из папки" in p for p in components.check_line("image-gen", bad)))
        bare = {"what": "x", "kind": "cli", "installs": ["employee"]}
        found = " ".join(components.check_line("x", bare))
        for field in ("scope", "latest", "update", "rollback", "approval"):
            self.assertIn(field, found)


class ModuleWithoutLine(unittest.TestCase):
    """Acceptance: a test module without a line — the release check refuses with a clear reason; with a line — passes."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(ROOT / "deploy", self.root / "deploy", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "plugins", self.root / "plugins",
                        ignore=shutil.ignore_patterns("node_modules", "__pycache__"))
        for name in ("setup.py", "tools.py"):
            shutil.copy(ROOT / name, self.root / name)
        module = self.root / "deploy" / "test-module"
        module.mkdir()
        (module / "install.sh").write_text("#!/bin/sh\ninstall -m 755 vallis-test /usr/local/bin/vallis-test\n")
        (module / "install.sh").chmod(0o755)

    def test_refused_without_line_then_passes_with_it(self):
        problems = components.static_check(self.root, REGISTRY)
        self.assertIn("найдено «сценарий установки deploy/test-module/install.sh» в deploy/, строки в tools.yml нет: "
                      "добавьте строку или отметьте как личное в components-local.yml", problems)
        self.assertTrue(any("/usr/local/bin/vallis-test" in p for p in problems))
        with_line = dict(REGISTRY, **{"test-module": {
            "what": "тестовый модуль", "kind": "service", "installs": ["employee"], "scope": "server",
            "where": "/usr/local/bin/vallis-test", "latest": "platform", "probe": "service",
            "check_commands": ["/usr/local/bin/vallis-test"], "update": "script:deploy/test-module/install.sh",
            "rollback": "none", "approval": "admin"}})
        self.assertEqual(components.static_check(self.root, with_line), [])

    def test_a_plugin_folder_without_line_is_refused(self):
        (self.root / "plugins" / "new-plugin").mkdir()
        (self.root / "plugins" / "new-plugin" / "package.json").write_text("{}")
        self.assertIn(components.missing_line("плагин new-plugin", "plugins/new-plugin"),
                      components.static_check(self.root, REGISTRY))


class Inventory(unittest.TestCase):
    def test_found_things_are_listed_local_or_unlisted(self):
        found = {"plugins": ["telegram-projects", "codex-hook-trust", "vallis-browser"],
                 "units": ["bb-decide.socket", "vallis-updates.timer"], "containers": ["vallis-telegram-api-prev"],
                 "programs": ["codex", "vallis-secret"]}
        rows = {r["name"]: r["state"] for r in components.classify(found, REGISTRY, {"codex-hook-trust": "личное"})}
        self.assertEqual(rows["telegram-projects"], "listed")
        self.assertEqual(rows["codex-hook-trust"], "local")
        self.assertEqual(rows["vallis-browser"], "unlisted")
        self.assertEqual(rows["bb-decide.socket"], "listed")
        self.assertEqual(rows["vallis-updates.timer"], "listed")
        self.assertEqual(rows["vallis-telegram-api-prev"], "listed")
        self.assertEqual(rows["codex"], "listed")
        self.assertEqual(rows["vallis-secret"], "listed")

    def test_compare_states(self):
        tool = {"kind": "plugin"}
        self.assertEqual(observe.compare("0.4.26", "0.4.26", {}, tool), ("match", None))
        self.assertEqual(observe.compare(None, "0.4.26", {}, tool), ("absent", None))
        self.assertEqual(observe.compare("0.4.24", "0.4.26", {3: "0.4.24", 5: "0.4.26"}, tool), ("behind", 2))
        self.assertEqual(observe.compare("0.4.30", "0.4.26", {5: "0.4.26"}, tool), ("diverged", None))
        self.assertEqual(observe.compare("1.2", None, {}, tool), ("not-in-release", None))
        self.assertEqual(observe.compare("2.43", None, {}, {"pinned": False}), ("unpinned", None))


class Settings(unittest.TestCase):
    """С131: an unknown descriptive field warns; the installer checks the settings without changes and the forms of
    the fleet statically, without BB."""

    def test_unknown_field_warns_not_refuses(self):
        blocking, warnings = tools.check_form({"employee.yml": ["bot", "model", "favourite_colour"],
                                               "passport.yml": ["name", "duties"]})
        self.assertEqual(blocking, [])
        self.assertEqual(warnings, ["employee.yml favourite_colour: unknown field, not used"])

    def test_check_config_reads_an_employee_without_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            clone = Path(folder)
            (clone / "employees" / "kit").mkdir(parents=True)
            (clone / "organization.yml").write_text("name: Test\nemployees: [kit]\n")
            (clone / "employees" / "kit" / "employee.yml").write_text("bot: kit_bot\nmood: calm\n")
            (clone / "employees" / "kit" / "AGENTS.md").write_text("role\n")
            before = sorted(p.name for p in clone.rglob("*"))
            with patch("sys.stdout") as out:
                code = tools.main(["check-config", "--workspace", str(clone / "employees" / "kit"), "--json"])
            answer = json.loads("".join(c.args[0] for c in out.write.call_args_list))
            self.assertEqual(code, 0)
            self.assertEqual(answer["warnings"], ["employee.yml mood: unknown field, not used"])
            self.assertEqual(sorted(p.name for p in clone.rglob("*")), before)
            self.assertEqual(tools.settings_form(clone / "employees" / "kit")["employee.yml"], ["bot", "mood"])


@unittest.skipUnless(HAS_SSH_KEYGEN, "ssh-keygen is needed for signatures")
class SignedChannel(unittest.TestCase):
    """Acceptance: a channel with a smaller generation, expired or wrongly signed is rejected; clock 10 min off."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        cls.root_key, cls.center_key, cls.other_key = (cls.folder / n for n in ("root", "center", "other"))
        cls.root_public = ch.keygen(cls.root_key, "root")
        ch.keygen(cls.center_key, "center-1")
        ch.keygen(cls.other_key, "intruder")
        cls.showcase = cls.folder / "showcase"
        ch.publish_keys(cls.showcase, cls.root_key, {"center-1": Path(f"{cls.center_key}.pub").read_text()}, 1)
        release = cli.zero_release({"platform": "0.4.26", "components": [
            {"id": "personal-assistant", "kind": "plugin", "fact": "0.4.26", "state": "not-in-release"},
            {"id": "codex-cli", "kind": "agent-cli", "fact": "0.177.3", "state": "not-in-release"},
            {"id": "backup", "kind": "backup", "fact": "2026-12-19T03:00Z", "state": "not-in-release"},
            {"id": "base-packages", "kind": "apt", "fact": "git=1:2.43", "state": "unpinned"}]}, now=1_000_000)
        ch.publish_release(cls.showcase, cls.center_key, release)
        cls.now = 1_800_000_000

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder)

    def publish(self, generation, now=None, ttl=ch.CHANNEL_TTL, key=None, ring="stand"):
        channel = ch.make_channel(ring, generation, 0, now=self.now if now is None else now, ttl=ttl)
        ch.publish_channel(self.showcase, key or self.center_key, channel)

    def read(self, seen=0, now=None):
        return ch.read_channel(str(self.showcase), "stand", self.root_public, seen, self.now if now is None else now)

    def test_zero_release_keeps_versions_only(self):
        release = json.loads((self.showcase / "releases" / "0.json").read_text())
        self.assertEqual(set(release["components"]), {"personal-assistant", "codex-cli"})
        self.assertEqual(release["order"][0], "codex-cli")

    def test_good_channel_is_accepted(self):
        self.publish(5)
        channel, keys = self.read(seen=4)
        self.assertEqual((channel["generation"], channel["release"]), (5, 0))
        self.assertEqual(ch.read_release(str(self.showcase), 0, keys)["components"]["codex-cli"]["version"], "0.177.3")

    def test_smaller_generation_is_rejected(self):
        self.publish(3)
        with self.assertRaises(ch.Rejected) as caught:
            self.read(seen=4)
        self.assertEqual(caught.exception.code, "generation")

    def test_expired_is_rejected(self):
        self.publish(6, now=self.now - ch.CHANNEL_TTL - 1)
        with self.assertRaises(ch.Rejected) as caught:
            self.read()
        self.assertEqual(caught.exception.code, "expired")

    def test_wrong_signature_is_rejected(self):
        self.publish(7, key=self.other_key)
        with self.assertRaises(ch.Rejected) as caught:
            self.read()
        self.assertEqual(caught.exception.code, "signature")

    def test_tampered_channel_is_rejected(self):
        self.publish(8)
        path = self.showcase / "channels" / "stand.json"
        path.write_text(path.read_text().replace('"stop":false', '"stop":true'))
        with self.assertRaises(ch.Rejected) as caught:
            self.read()
        self.assertEqual(caught.exception.code, "signature")

    def test_center_key_not_signed_by_root_is_rejected(self):
        ch.publish_keys(self.showcase, self.other_key, {"center-1": Path(f"{self.center_key}.pub").read_text()}, 2)
        try:
            self.publish(9)
            with self.assertRaises(ch.Rejected) as caught:
                self.read()
            self.assertEqual(caught.exception.code, "signature")
        finally:
            ch.publish_keys(self.showcase, self.root_key, {"center-1": Path(f"{self.center_key}.pub").read_text()}, 1)

    def test_clock_ten_minutes_off_is_not_ready(self):
        self.publish(10)
        real = ch.fetch

        def with_date(base, relative, timeout=20):
            body, _ = real(base, relative, timeout)
            return body, self.now                       # the showcase's Date header says the true time
        server = {"showcase": str(self.showcase), "rootKey": str(self.folder / "root.pub"), "state": str(self.folder / "st")}
        with patch.object(ch, "fetch", with_date):
            ok = observe.read_ring(server, "stand", {}, self.now + 60)
            off = observe.read_ring(server, "stand", {}, self.now + 600)
        self.assertIsNone(ok[3])
        self.assertEqual(off[3], "clock")
        report = observe.installation_report(PROFILE, {"server": "s1"}, {}, off, self.now + 600, facts=FakeFacts())
        self.assertEqual(report["ready"], {"ok": False, "codes": ["clock"]})
        install = {"id": "i1", "name": "kit", "organization": "org", "ring": "stand"}
        state = summary.state_of(install, {"i1": {"installation": dict(report, received=self.now)}}, self.now + 60)
        self.assertEqual(state, ("not-ready", "часы"))

    def test_schema_refuses_free_text(self):
        with self.assertRaises(ch.Rejected):
            ch.check_release({"format": 1, "number": 1, "created": 1, "platform": "0.4.28", "class": "fix",
                              "data": "none", "components": {"x": {"version": "сотрудник Пример"}}})


PROFILE = {"id": "i1", "name": "kit", "organization": "org", "role": "employee", "ring": "stand", "mode": "observe",
           "account": "nobody"}


class FakeFacts:
    errors, plugins = [], {}

    class runner:
        home = runtime = Path("/nonexistent")

    def platform_version(self):
        return "0.4.26"

    def probe(self, name, tool):
        return "0.4.26", ""


class Mailbox(unittest.TestCase):
    """Acceptance: no report for more than 26 h by the mailbox's time, and a listed installation that never reported."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.clock = [1_800_000_000]
        self.store = mailbox.Store(Path(self.folder) / "m.db", clock=lambda: self.clock[0])

    def report(self, installation, release=0, state="match", outside=()):
        return {"format": 1, "kind": "installation", "installation": installation, "name": installation,
                "organization": "org", "ring": "main", "release": release, "ready": {"ok": True, "codes": []},
                "components": [{"id": "codex-cli", "state": state, "fact": "0.177.3", "release": "0.179.0"}],
                "outside": list(outside), "at": 0}

    def test_states_by_time_of_receipt(self):
        keys = {i: self.store.register("org", i, i, "main") for i in ("fresh", "old", "silent", "gone")}
        self.store.put(self.store.who(keys["old"]), self.report("old"))
        self.clock[0] += 27 * 3600
        self.store.put(self.store.who(keys["fresh"]), self.report("fresh", state="behind"))
        self.store.remove("org", "gone")
        data = summary.build(*self.store.fleet("org"), self.clock[0])
        states = {r["name"]: (r["state"], r["reason"]) for r in data["installations"]}
        self.assertEqual(states["old"], ("no-report", "27 ч без отчёта"))
        self.assertEqual(states["silent"], ("no-report", "ни разу не отчиталась"))
        self.assertEqual(states["fresh"], ("differs", "отстаёт 1"))
        self.assertNotIn("gone", states)

    def test_an_installation_writes_only_its_own_cell(self):
        own = self.store.register("org", "a", "a", "main")
        self.store.register("org", "b", "b", "main")
        with self.assertRaises(PermissionError):
            self.store.put(self.store.who(own), self.report("b"))
        self.store.remove("org", "a")
        self.assertIsNone(self.store.who(own))

    def test_http_round_trip_and_rights(self):
        installer = self.store.add_key("installer", "org")
        admin = self.store.add_key("admin", "org")
        other_admin = self.store.add_key("admin", "other")
        server = mailbox.ThreadingHTTPServer(("127.0.0.1", 0), mailbox.handler(self.store))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        key = mailbox.request(url, installer, "/v1/installations", {"id": "kit", "name": "kit", "ring": "canary"})["key"]
        mailbox.client(url, key)(self.report("kit", outside=[{"category": "plugins", "name": "vallis-browser",
                                                               "state": "unlisted"}]))
        data = mailbox.request(url, admin, "/v1/summary")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["outside"], {"plugins: vallis-browser": ["kit"]})
        self.assertEqual(mailbox.request(url, other_admin, "/v1/summary")["total"], 0)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            mailbox.request(url, key, "/v1/summary")
        self.assertEqual(caught.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            mailbox.client(url, "wrong")(self.report("kit"))
        self.assertEqual(caught.exception.code, 401)


class Fleet(unittest.TestCase):
    """Acceptance: 300 stand-in reports — the summary goes by exceptions and stays readable."""

    def test_three_hundred_installations(self):
        now = 1_800_000_000
        installs, reports = [], {}
        for n in range(300):
            install = {"id": f"i{n}", "name": f"сотрудник-{n}", "organization": f"орг-{n % 7}", "ring": "main"}
            installs.append(install)
            if n % 50 == 7:
                continue                                    # 6 never reported
            report = {"kind": "installation", "installation": install["id"], "release": 128,
                      "ready": {"ok": True, "codes": []}, "outside": [],
                      "components": [{"id": "codex-cli", "state": "match"}], "received": now - 3600}
            if n % 40 == 3:
                report["received"] = now - 30 * 3600         # 8 silent for 30 h
            if n % 25 == 5:
                report["components"] = [{"id": "codex-cli", "state": "behind"}]
            if n % 60 == 11:
                report["ready"] = {"ok": False, "codes": ["stale-backup"]}
            if n % 30 == 1:
                report["outside"] = [{"category": "plugins", "name": "codex-hook-trust", "state": "unlisted"}]
            reports[install["id"]] = {"installation": report}
        servers = [{"server": "сервер-4", "organization": "орг-1", "received": now,
                    "components": [{"id": "pdf", "state": "behind", "fact": "a1", "release": "b2"}], "outside": []}]
        data = summary.build(installs, reports, servers, now)
        text = summary.text(data)
        lines = text.splitlines()
        self.assertEqual(data["total"], 300)
        self.assertEqual(sum(data["counts"].values()), 300)
        self.assertLess(len(lines), 60)
        self.assertTrue(lines[0].startswith("Обновления: 300 установок, на выпуске"))
        self.assertIn("нет отчёта (14) — действует: администратор организации", text)
        self.assertIn("ни разу не отчиталась", text)
        self.assertIn("… и ещё", text)
        self.assertIn("plugins: codex-hook-trust — 10 установок", text)
        self.assertIn("сервер-4   pdf отстаёт (a1 → b2)", text)
        self.assertNotIn("сотрудник-0 ", text)              # on the release: not listed one by one
        one = {"name": "kit", "organization": "org", "ring": "main", "release": 128, "platform": "0.4.28",
               "ready": {"codes": []}, "outside": [{"category": "plugins", "name": "x", "state": "unlisted"}],
               "components": [{"id": "codex-cli", "state": "behind", "fact": "0.177.3", "release": "0.179.0"}]}
        detail = summary.detail(one)
        self.assertIn("codex-cli", detail)
        self.assertIn("отстаёт  ←", detail)
        self.assertIn("plugins: x — вне списка", detail)


class Queue(unittest.TestCase):
    def test_reports_wait_and_go_with_growing_pause(self):
        with tempfile.TemporaryDirectory() as folder:
            observe.enqueue(folder, {"kind": "installation", "installation": "a"})
            observe.enqueue(folder, {"kind": "server", "server": "s"})
            sent = []

            def down(report):
                raise OSError("unreachable")
            self.assertEqual(observe.flush(folder, down, now=100), 0)
            self.assertEqual(observe.flush(folder, sent.append, now=120), 0)     # still waiting
            self.assertEqual(observe.flush(folder, down, now=161), 0)
            backoff = json.loads((Path(folder) / "backoff.json").read_text())
            self.assertEqual(backoff["delay"], 240)
            self.assertEqual(observe.flush(folder, sent.append, now=10_000), 2)
            self.assertEqual([r["kind"] for r in sent], ["installation", "server"])


class Command(unittest.TestCase):
    def test_release_check_command(self):
        done = subprocess.run([sys.executable, "-m", "updates", "check"], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("release check: passed", done.stdout)


if __name__ == "__main__":
    unittest.main()
