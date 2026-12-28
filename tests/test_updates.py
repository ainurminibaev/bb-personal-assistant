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
        for name in ("setup.py", "tools.py", "preconditions.yml"):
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
            "rollback": "none", "approval": "admin", "class": "required", "preconditions": ["root"]}})
        self.assertEqual(components.static_check(self.root, with_line), [])

    def test_a_plugin_folder_without_line_is_refused(self):
        (self.root / "plugins" / "new-plugin").mkdir()
        (self.root / "plugins" / "new-plugin" / "package.json").write_text("{}")
        self.assertIn(components.missing_line("плагин new-plugin", "plugins/new-plugin"),
                      components.static_check(self.root, REGISTRY))


class Completeness(unittest.TestCase):
    """С134 §13: a line says whether it is required, chosen or a dependency, and what it needs before installing."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "deploy").mkdir()
        shutil.copy(ROOT / "deploy" / "server-setup.sh", self.root / "deploy" / "server-setup.sh")
        shutil.copy(ROOT / "preconditions.yml", self.root / "preconditions.yml")

    def problems(self, registry):
        return components.completeness_check(registry, self.root)

    def test_every_line_has_a_class_and_the_list_is_consistent(self):
        for name, tool in REGISTRY.items():
            self.assertIn(tool.get("class"), components.CLASSES, name)
        self.assertEqual(self.problems(REGISTRY), [])
        self.assertEqual(REGISTRY["telegram-bot-api"]["class"], "required")  # owner, 20.12: always
        self.assertEqual(REGISTRY["decide"]["class"], "required")  # quick reactions — decision 20.12
        self.assertEqual(REGISTRY["agent-mail"]["class"], "choice")

    def test_a_line_without_class_or_question_is_refused(self):
        bare = dict(REGISTRY["agent-mail"])
        del bare["class"]
        self.assertTrue(any("class" in p for p in components.check_line("agent-mail", bare)))
        chosen = dict(REGISTRY["agent-mail"])
        del chosen["question"]
        self.assertTrue(any("вопрос опросника" in p for p in components.check_line("agent-mail", chosen)))
        off = dict(REGISTRY["decide"], default=False)
        self.assertTrue(any("обязательная строка" in p for p in components.check_line("decide", off)))

    def test_unknown_and_unused_preconditions_are_refused(self):
        registry = dict(REGISTRY, decide=dict(REGISTRY["decide"], preconditions=["root", "openai-token"]))
        found = self.problems(registry)
        self.assertIn("tools.yml decide: предусловие openai-token не описано в preconditions.yml", found)
        self.assertTrue(any(p.startswith("preconditions.yml openai-key: ни одна строка") for p in found))

    def test_node_below_what_a_line_needs_is_refused(self):
        # The case of 20.12: context-mode 2.2.1 needs Node 24.15.0, the platform pinned 24.11.1.
        old = dict(REGISTRY, node=dict(REGISTRY["node"], version="24.11.1"))
        setup = self.root / "deploy" / "server-setup.sh"
        setup.write_text(setup.read_text().replace(REGISTRY["node"]["version"], "24.11.1"))
        found = self.problems(old)
        self.assertTrue(any(p.startswith("tools.yml context-mode: нужен Node не ниже 24.15.0, а платформа закрепляет "
                                         "24.11.1") for p in found), found)
        self.assertEqual(self.problems(REGISTRY)[:1], ["tools.yml node: version " + REGISTRY["node"]["version"]
                                                       + ", а deploy/server-setup.sh ставит 24.11.1 — закреплённая "
                                                       "версия должна быть одна"])

    def test_an_npm_line_names_its_node(self):
        bare = dict(REGISTRY["context-mode"])
        del bare["node_min"]
        self.assertTrue(any("node_min" in p for p in components.check_line("context-mode", bare)))


class Questionnaire(unittest.TestCase):
    """С134 §13.4: answers yes / no / later in modules: decide what an installation gets."""
    import datetime
    TODAY = datetime.date(2026, 12, 20)

    def select(self, modules, organization=None, tools_section=None):
        employee = {"modules": modules}
        if tools_section:
            employee["tools"] = tools_section
        return tools.select(REGISTRY, "employee", organization or {}, employee, today=self.TODAY)

    def test_answers_decide_choice_lines(self):
        decisions, problems = self.select({"agent-mail": False, "google-connect": "yes"})
        self.assertEqual([p for p in problems if not isinstance(p, tools.Notice)], [])
        self.assertFalse(decisions["agent-mail"][0])
        self.assertTrue(decisions["google-connect"][0])
        self.assertTrue(decisions["google-sheets"][0])  # a dependency follows the line that needs it
        decisions, _ = self.select({})
        self.assertFalse(decisions["google-sheets"][0])

    def test_required_cannot_be_no_and_waits_seven_days_at_most(self):
        import datetime
        _, problems = self.select({"telegram-bot-api": "no"})
        self.assertIn("employee.yml modules.telegram-bot-api: a required module cannot be «no»; write later with "
                      "until and why", problems)
        later = {"answer": "later", "at": datetime.date(2026, 12, 20), "until": datetime.date(2026, 12, 27),
                 "why": "ждём ключи приложения Telegram"}
        decisions, problems = self.select({"telegram-bot-api": later})
        self.assertEqual([p for p in problems if not isinstance(p, tools.Notice)], [])
        self.assertEqual(decisions["telegram-bot-api"],
                         (False, "employee", "later until 2026-12-27: ждём ключи приложения Telegram"))
        _, problems = self.select({"telegram-bot-api": dict(later, until=datetime.date(2027, 1, 5))})
        self.assertIn("employee.yml modules.telegram-bot-api: a required module waits 7 days at most", problems)
        _, problems = self.select({"telegram-bot-api": dict(later, why="")})
        self.assertTrue(any("later needs until" in p for p in problems))

    def test_a_passed_later_is_asked_again(self):
        import datetime
        later = {"answer": "later", "until": datetime.date(2026, 12, 1), "why": "аккаунт после праздников"}
        decisions, problems = self.select({"google-workspace": later})
        self.assertTrue(any(isinstance(p, tools.Notice) and "asked again" in p for p in problems))
        self.assertEqual(decisions["google-workspace"][1], "platform")

    def test_the_employee_answer_wins_and_unknown_is_refused(self):
        decisions, _ = self.select({"agent-mail": "yes"}, organization={"modules": {"agent-mail": "no"}})
        self.assertEqual(decisions["agent-mail"][:2], (True, "employee"))
        _, problems = self.select({"no-such-module": "yes"})
        self.assertIn("employee.yml modules.no-such-module: no-such-module is not in the platform list (tools.yml)",
                      problems)

    def test_an_old_exclusion_of_a_required_line_is_said_aloud(self):
        decisions, problems = self.select({}, tools_section={"exclude": ["pdf"]})
        self.assertFalse(decisions["pdf"][0])
        self.assertTrue(any(isinstance(p, tools.Notice) and "pdf is a required module" in p for p in problems))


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


class LocalFile(unittest.TestCase):
    def test_the_team_file_and_the_machine_file_are_read_together(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            profile = {"workspace": str(folder)}
            self.assertEqual(observe.local_of(profile), {})
            (folder / "components-local.yml").write_text("local: [{name: board, why: team}, {name: cli, why: team}]\n")
            (folder / "local").mkdir()
            (folder / "local" / "components-local.yml").write_text("local: [{name: cli, why: this machine}]\n")
            self.assertEqual(observe.local_of(profile), {"board": "team", "cli": "this machine"})
            (folder / "own.yml").write_text("local: [{name: other, why: named}]\n")
            self.assertEqual(observe.local_of({**profile, "local": str(folder / "own.yml")}), {"other": "named"})


class ServerChoices(unittest.TestCase):
    def test_an_optional_module_the_server_does_not_have_is_no_discrepancy(self):
        line = {"scope": "server", "kind": "service", "class": "choice"}
        registry = {"way-out": {**line, "recommended": False}, "speech": {**line, "recommended": True},
                    "isolation": {"scope": "server", "kind": "service", "class": "required"}}
        with patch.object(observe.Facts, "probe", return_value=(None, "")), \
                patch.object(observe, "_units", return_value=[]), \
                patch.object(observe, "_containers", return_value=[]), \
                patch.object(observe, "release_value", return_value=None), \
                patch.object(observe.components, "classify", return_value=[]):
            report = observe.server_report({"server": "s", "organization": "org"}, registry, 0)
        self.assertEqual({r["id"]: r["state"] for r in report["components"]},
                         {"way-out": "excluded", "speech": "absent", "isolation": "absent"})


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

    def test_a_removed_installation_leaves_nothing_in_the_summary(self):
        found = [{"category": "plugins", "name": "extra", "state": "unlisted"}]
        for name in ("stays", "leaves"):
            key = self.store.register("org", name, name, "main")
            self.store.put(self.store.who(key), self.report(name, outside=found))
        self.store.remove("org", "leaves")
        data = summary.build(*self.store.fleet("org"), self.clock[0])
        self.assertEqual([r["name"] for r in data["installations"]], ["stays"])
        self.assertEqual(data["outside"], {"plugins: extra": ["stays"]})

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
        self.assertTrue(lines[0].startswith("Обновления: 300 установок, совпадают с выпуском: "))
        two = {"counts": {"on-release": 1, "differs": 1}, "total": 2, "rings": {"canary": {"release": 5}}, "outside": [], "servers": []}
        self.assertEqual(summary.line(two), "Обновления: 2 установки, совпадают с выпуском: 1 — отличаются от выпуска: 1 (canary: выпуск 5)")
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

    def test_one_mail_key_at_two_installations_is_seen(self):
        """С134 (21.12): every installation has its own mail organization — one key at two is an exception."""
        now = 1_800_000_000
        installs = [{"id": f"i{n}", "name": name, "organization": "org", "ring": "main"}
                    for n, name in enumerate(("первый", "второй", "третий"))]
        reports = {}
        for n, mark in enumerate(("aaaa", "aaaa", "bbbb")):
            reports[f"i{n}"] = {"installation": {
                "kind": "installation", "installation": f"i{n}", "release": 1, "ready": {"ok": True, "codes": []},
                "outside": [], "components": [{"id": "codex-cli", "state": "match"}], "received": now - 60,
                "keys": {"agent-mail": mark}}}
        data = summary.build(installs, reports, [], now)
        rows = {r["name"]: r for r in data["installations"]}
        self.assertEqual(rows["первый"]["state"], "not-ready")
        self.assertEqual(rows["первый"]["reason"], "agent-mail: общий ключ с org/второй")
        self.assertEqual(rows["второй"]["reason"], "agent-mail: общий ключ с org/первый")
        self.assertEqual(rows["третий"]["state"], "on-release")
        self.assertIn("общий ключ", summary.text(data))

    def test_the_report_carries_a_mark_of_the_own_key_not_the_key(self):
        runner = type("R", (), {})()
        runner.home = Path(tempfile.mkdtemp())
        runner.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, "secret-value\n", "")
        registry = {"agent-mail": {"setting": {"env": "AGENTMAIL_API_KEY", "own": True}},
                    "other": {"setting": {"env": "OTHER_KEY"}}}
        marks = observe.key_fingerprints(registry, {"agent-mail": True, "other": True}, runner)
        self.assertEqual(list(marks), ["agent-mail"])
        self.assertEqual(len(marks["agent-mail"]), 16)
        self.assertNotIn("secret", marks["agent-mail"])
        runner.run = lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "no such key")
        (runner.home / ".secrets").mkdir()
        (runner.home / ".secrets" / "agentmail.key").write_text("AGENTMAIL_API_KEY=secret-value\n")
        registry["agent-mail"]["setting"]["file"] = "~/.secrets/agentmail.key"
        self.assertEqual(observe.key_fingerprints(registry, {"agent-mail": True}, runner), marks)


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


class FirstEmployee(unittest.TestCase):
    """What the first observation on a working server showed (19.12): a copy per BB service, a cache folder among the
    programs, unit templates kept outside deploy/."""

    def test_a_copy_per_service_is_one_fact(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        for uid in ("991", "999"):
            (folder / f"{uid}-activate").write_text("rules\n")
        fact, note = observe.platform_file(folder / "*-activate")
        self.assertEqual((fact, note), (observe._sha(folder / "991-activate"), "2 copies"))
        (folder / "999-activate").write_text("older rules\n")
        self.assertEqual(observe.platform_file(folder / "*-activate")[0], "разные")
        self.assertEqual(observe.platform_file(folder / "none-*")[0], None)

    def test_an_account_command_is_found_where_the_agents_find_it(self):
        import getpass
        import os
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        (folder / "node" / "bin").mkdir(parents=True)
        (folder / "node" / "bin" / "vallis-secret").write_text((ROOT / "deploy" / "vallis-secret").read_text())
        profile = {"account": getpass.getuser(), "runtimeDir": str(folder)}
        facts = observe.Facts.__new__(observe.Facts)
        facts.profile, facts.runner, facts.plugins = profile, observe.Runner(profile), {}
        tool = tools.load(described=True)["secrets-store"]
        fact, _ = facts.probe("secrets-store", tool)
        self.assertEqual(fact, observe.release_value("secrets-store", tool))
        # A copy of an earlier release left in ~/.local/bin works for nobody: it is named, the line still matches.
        left = folder / "home" / ".local" / "bin" / "vallis-secret"
        left.parent.mkdir(parents=True)
        left.write_text("old\n")
        facts.runner.home = folder / "home"
        fact, note = facts.probe("secrets-store", tool)
        self.assertEqual((fact, note), (observe.release_value("secrets-store", tool), f"unused copy: {left}"))
        # Where ~/.local/bin is what the agents use, that copy is the line.
        facts.runner.path = f"{left.parent}:{facts.runner.path}"
        left.chmod(0o755)
        self.assertEqual(facts.probe("secrets-store", tool)[0], observe._sha(left))

    def test_the_newest_cli_of_a_versioned_bb(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        for version in ("0.9.0", "0.52.0", "0.51.0"):
            (folder / version).mkdir()
            (folder / version / "bb").write_text("")
        self.assertEqual(observe.newest(str(folder / "*" / "bb")), str(folder / "0.52.0" / "bb"))
        self.assertEqual(observe.newest("bb"), "bb")

    def test_unit_templates_need_a_line(self):
        self.assertEqual(components.UNIT.findall("vallis-tg@.service, bb-agents.service; vallis-tg@worker.socket"),
                         ["vallis-tg@.service", "bb-agents.service"])


class BusyServer(unittest.TestCase):
    """While someone else installs on the server, the observer skips its pass and does not take their lock."""

    def test_skips_while_a_lock_is_held_and_leaves_it_free(self):
        import fcntl
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        lock = folder / "release.lock"
        lock.write_text("")
        (folder / "server.json").write_text(json.dumps({"server": "s1", "organization": "org", "showcase": str(folder),
                                                       "rootKey": str(folder / "none"), "state": str(folder / "state"),
                                                       "busyLocks": [str(lock)]}))
        self.assertFalse(observe.held(lock))
        with open(lock) as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            self.assertTrue(observe.held(lock))
            self.assertEqual(observe.run(folder, send=lambda r: None), [])
            self.assertFalse((folder / "state" / "last").exists())
        self.assertFalse(observe.held(lock))
        self.assertTrue(observe.run(folder, send=lambda r: None))     # free again: the server report is made


class Command(unittest.TestCase):
    def test_release_check_command(self):
        done = subprocess.run([sys.executable, "-m", "updates", "check"], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("release check: passed", done.stdout)

    def test_summary_as_at_a_later_time(self):
        """The stand checks «нет отчёта» without waiting 26 hours: the summary reads the mailbox as at a given time."""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        store = mailbox.Store(folder / "m.db", clock=lambda: 1_800_000_000)
        key = store.register("org", "one", "one", "main")
        store.put(store.who(key), Mailbox.report(None, "one"))
        run = lambda *extra: subprocess.run([sys.executable, "-m", "updates", "summary", "--db", str(folder / "m.db"),
                                             "--organization", "org", *extra], cwd=ROOT, text=True, capture_output=True)
        later = run("--now", str(1_800_000_000 + 27 * 3600), "--json")
        self.assertEqual(later.returncode, 0, later.stderr)
        row = json.loads(later.stdout)["installations"][0]
        self.assertEqual((row["state"], row["reason"]), ("no-report", "27 ч без отчёта"))
        now = json.loads(run("--now", str(1_800_000_000 + 3600), "--json").stdout)["installations"][0]
        self.assertNotEqual(now["state"], "no-report")
        refused = subprocess.run([sys.executable, "-m", "updates", "summary", "--url", "http://127.0.0.1:9", "--now", "1"],
                                 cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(refused.returncode, 2)


if __name__ == "__main__":
    unittest.main()


FAKE_BB = r'''#!/usr/bin/env python3
import json, sys
args = [a for a in sys.argv[1:] if a != "--json"]
if args[:2] == ["plugin", "list"]:
    print(json.dumps({"plugins": [
        {"id": "telegram-projects", "version": "0.9.92", "enabled": True, "source": "git:https://example.invalid/bridge.git@semver:^0.9.1"},
        {"id": "personal-assistant", "version": "0.4.26", "enabled": True, "source": "path:/srv/platform"},
        {"id": "vallis-browser", "version": "0.1.0", "enabled": True, "source": "path:/tmp/vallis-browser"},
        {"id": "codex-hook-trust", "version": "0.1.0", "enabled": True, "source": "git:https://example.invalid/x.git@^0.1.0"},
        {"id": "browser-automation", "version": "0.1.1", "enabled": True, "source": "builtin:browser-automation"}]}))
elif args[:2] == ["updates", "status"]:
    print(json.dumps({"app": {"currentVersion": "0.52.0"}}))
else:
    sys.exit(2)
'''


@unittest.skipUnless(HAS_SSH_KEYGEN, "ssh-keygen is needed for signatures")
class ExecutorPass(unittest.TestCase):
    """One pass of the executor over a stand-in installation: facts, comparison with the ring's release, outside the
    list, readiness, the server report, the queue — and the summary built from what the mailbox received."""

    def test_one_pass(self):
        import getpass
        import os
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        showcase, etc, state = folder / "showcase", folder / "etc", folder / "state"
        root_public = ch.keygen(folder / "root", "root")
        (folder / "root.pub.line").write_text(root_public)
        ch.keygen(folder / "center", "center")
        ch.publish_keys(showcase, folder / "root", {"c1": (folder / "center.pub").read_text()}, 1)
        ch.publish_release(showcase, folder / "center", {
            "format": 1, "number": 0, "created": 1, "platform": "0.4.26", "class": "fix", "data": "none",
            "components": {"personal-assistant": {"version": "0.4.26"}, "telegram-projects": {"version": "0.9.93"},
                           "codex-cli": {"version": "0.177.3"}}, "order": ["codex-cli"]})
        now = 1_800_000_000
        ch.publish_channel(showcase, folder / "center", ch.make_channel("canary", 1, 0, now=now))
        runtime = folder / "runtime"
        (runtime / "node" / "bin").mkdir(parents=True)
        codex = runtime / "node" / "bin" / "codex"
        codex.write_text("#!/bin/sh\necho codex-cli 0.177.3\n")
        codex.chmod(0o755)
        fake = folder / "fake-bb"
        fake.write_text(FAKE_BB)
        fake.chmod(0o755)
        workspace = folder / "employees" / "kit"
        workspace.mkdir(parents=True)
        (folder / "organization.yml").write_text("name: Test\nemployees: [kit]\n")
        (workspace / "employee.yml").write_text("bot: kit_bot\nmood: calm\n")
        (workspace / "local").mkdir()
        (workspace / "local" / "components-local.yml").write_text(
            "local:\n  - name: codex-hook-trust\n    why: поставлен руками, решение владельца ждёт\n")
        etc.mkdir()
        (etc / "server.json").write_text(json.dumps({"server": "s1", "organization": "org", "showcase": str(showcase),
                                                    "rootKey": str(folder / "root.pub.line"), "state": str(state)}))
        (etc / "kit.json").write_text(json.dumps({
            "format": 1, "id": "i-kit", "name": "kit", "organization": "org", "role": "employee", "ring": "canary",
            "mode": "observe", "account": getpass.getuser(), "workspace": str(workspace), "runtimeDir": str(runtime),
            "bbCommand": [sys.executable, str(fake)]}))
        (etc / "off.json").write_text(json.dumps({
            "id": "i-off", "name": "off", "organization": "org", "role": "employee", "ring": "main", "mode": "off",
            "account": getpass.getuser()}))
        sent = []
        reports = observe.run(etc, now=now + 30, send=sent.append)
        self.assertEqual([r["kind"] for r in reports], ["installation", "server"])
        kit = reports[0]
        rows = {r["id"]: r for r in kit["components"]}
        self.assertEqual(rows["personal-assistant"]["state"], "match")
        self.assertIn("source is a folder", rows["personal-assistant"]["note"])
        self.assertEqual(rows["telegram-projects"]["state"], "diverged")
        self.assertEqual((rows["codex-cli"]["state"], rows["codex-cli"]["fact"]), ("match", "0.177.3"))
        self.assertEqual((rows["bb-app"]["state"], rows["bb-app"]["fact"]), ("not-in-release", "0.52.0"))
        self.assertEqual(rows["thread-cleanup"]["state"], "absent")
        self.assertNotIn("claude-code", rows)                       # not for an employee
        outside = {(o["name"], o["state"]) for o in kit["outside"]}
        self.assertIn(("vallis-browser", "unlisted"), outside)
        self.assertIn(("codex-hook-trust", "local"), outside)
        self.assertNotIn("browser-automation", {o["name"] for o in kit["outside"]})
        self.assertEqual(kit["release"], 0)
        self.assertIn("no-backup", kit["ready"]["codes"])
        self.assertEqual(kit["config"]["ok"], True)
        self.assertEqual(kit["form"]["employee.yml"], ["bot", "mood"])
        self.assertEqual([r["kind"] for r in sent], ["installation", "server"])
        self.assertEqual(list((state / "outbox").glob("*.json")), [])
        self.assertEqual(json.loads((state / "state.json").read_text())["generations"], {"canary": 1})
        verify = subprocess.run([sys.executable, "-m", "updates", "verify", "--report", str(state / "last" / "i-kit.json")],
                                cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(verify.returncode, 1)
        self.assertIn("plugins: vallis-browser", verify.stdout)
        self.assertIn("строка thread-cleanup есть в tools.yml, на установке её нет", verify.stdout)
        # the mailbox takes them; the summary shows the installation with its differences
        store = mailbox.Store(folder / "m.db", clock=lambda: now + 60)
        key = store.register("org", "i-kit", "kit", "canary", "s1")
        store.put(store.who(key), kit)
        server_key = store.add_key("server", "org", "s1")
        store.put(store.who(server_key), reports[1])
        data = summary.build(*store.fleet("org"), now + 60)
        self.assertEqual(data["installations"][0]["state"], "not-ready")
        self.assertIn("plugins: vallis-browser", data["outside"])
        self.assertIn("kit", summary.text(data))
        # an older channel generation afterwards: the executor rejects it and reports why
        ch.publish_channel(showcase, folder / "center", ch.make_channel("canary", 0, 0, now=now))
        again = observe.run(etc, now=now + 90, send=sent.append)
        self.assertEqual(again[0]["ready"]["codes"][0], "channel-generation")
        self.assertIsNone(again[0]["release"])
