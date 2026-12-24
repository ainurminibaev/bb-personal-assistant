"""Team scenario tests (Д5, Д6, Д8):
- Д5: chat-scoped vallis-commitments (--since, open questions, С93 reminders with quiet hours & cooldown, strict chat isolation)
- Д6: principle-based guest-thread-guard.py (agent capabilities open; other people's data / owner private / BB admin closed) + configure_image_gen
- Д8: employee installer defaults (employeePrivateRequests=true, agentBots from organization.yml, tools status for decide & image-gen)
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import organization  # noqa: E402
import setup  # noqa: E402
import tools  # noqa: E402

COMMITMENTS_TOOL = ROOT / "deploy" / "vallis-commitments"
GUARD_HOOK = ROOT / "hooks" / "guest-thread-guard.py"

CHAT_A = "-1009990011111"
CHAT_B = "-1009990022222"


def _msg(num, date, author, uid, text, chat=CHAT_A):
    return {
        "chat": int(chat),
        "chatTitle": "Группа Альфа" if chat == CHAT_A else "Группа Бета",
        "topic": 0,
        "message": num,
        "date": date,
        "author": author,
        "authorId": uid,
        "text": text,
        "link": f"https://t.me/c/{chat[4:]}/{num}",
    }


class TestD5Commitments(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.history = self.tmp / "history.json"
        messages = [
            _msg(10, "2026-04-01T08:00:00.000Z", "Иван Петров", 9101, "Соберу данные к 2026-04-03", CHAT_A),
            _msg(11, "2026-04-02T09:00:00.000Z", "Ольга Сидорова", 9102, "Кто согласует бюджет?", CHAT_A),
            _msg(12, "2026-04-05T10:00:00.000Z", "Иван Петров", 9101, "Данные готовы", CHAT_A),
            _msg(20, "2026-04-01T11:00:00.000Z", "Пётр Смирнов", 9201, "Секретный план Беты", CHAT_B),
        ]
        self.history.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        bb = self.bin / "bb"
        bb.write_text(f"#!/bin/sh\nexec {sys.executable} {ROOT / 'tests' / 'fake_bb.py'} \"$@\"\n", encoding="utf-8")
        bb.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("BB_", "VALLIS_"))}
        self.env.update(
            HOME=str(self.tmp / "home"),
            PATH=f"{self.bin}:/usr/bin:/bin",
            FAKE_HISTORY=str(self.history),
            FAKE_INSTALLATION=str(self.tmp / "installation"),
            FAKE_SEND_LOG=str(self.tmp / "sent.jsonl"),
        )
        self.run_tool("set", "--timezone", "Europe/Moscow", "--language", "ru")
        # Owner tracks CHAT_B separately; CHAT_A is NOT added yet (approved member initializes it via --since)
        self.run_tool("chats", "add", CHAT_B, "--title", "Группа Бета")
        self.run_tool("add", "--chat", CHAT_B, "--who", "Пётр Смирнов", "--who-id", 9201,
                      "--what", "секретный план Беты", "--message", 20, "--date", "2026-04-01")

    def run_tool(self, *args, ok=True, env=None):
        done = subprocess.run(
            [sys.executable, str(COMMITMENTS_TOOL), *map(str, args)],
            capture_output=True, text=True, env={**self.env, **(env or {})},
        )
        if ok:
            self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def test_guest_aggregate_reports_only_readable_chats(self):
        guest_a = {"FAKE_HISTORY_CALLER": f"group:{CHAT_A}"}
        self.run_tool("chats", "add", CHAT_A, "--title", "Группа Альфа")
        output = self.run_tool("collect", "--date", "2026-04-05", env=guest_a).stdout
        self.assertEqual([r["chat"] for r in json.loads(output)], [CHAT_A])
        self.assertNotIn("Группа Бета", output)
        self.assertNotIn("секретный план Беты", output)
        rendered = json.loads(self.run_tool("render", "--date", "2026-04-05", env=guest_a).stdout)
        self.assertNotIn("Группа Бета", Path(rendered["digest"]).read_text(encoding="utf-8"))

    def test_guest_collect_since_questions_reminders_and_strict_chat_isolation(self):
        guest_a = {"FAKE_HISTORY_CALLER": f"group:{CHAT_A}"}

        # 1. Guest in CHAT_A initializes tracking from 2026-04-01 via --since
        report = json.loads(self.run_tool(
            "collect", "--chat", CHAT_A, "--since", "2026-04-01", "--date", "2026-04-05", env=guest_a
        ).stdout)
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0]["messages"], 3)

        # 2. Guest adds a commitment (with due date) and an open question (no --who-id required for question)
        p_id = json.loads(self.run_tool(
            "add", "--chat", CHAT_A, "--who", "Иван Петров", "--who-id", 9101,
            "--what", "собрать данные", "--due", "2026-04-03", "--message", 10, "--date", "2026-04-01", env=guest_a
        ).stdout)["id"]
        q_id = json.loads(self.run_tool(
            "add", "--chat", CHAT_A, "--who", "Ольга Сидорова", "--kind", "question",
            "--what", "кто согласует бюджет", "--message", 11, "--date", "2026-04-01", env=guest_a
        ).stdout)["id"]

        # 3. Render digest shows Открытые вопросы
        rendered = json.loads(self.run_tool("render", "--chat", CHAT_A, "--date", "2026-04-05", env=guest_a).stdout)
        digest_text = Path(rendered["digest"]).read_text(encoding="utf-8")
        self.assertIn("Открытые вопросы", digest_text)
        self.assertIn("Кто согласует бюджет", digest_text)
        self.assertNotIn("секретный план Беты", digest_text)

        # 4. List without --chat in guest_a returns ONLY CHAT_A items, NEVER CHAT_B (С122)
        visible = json.loads(self.run_tool("list", "--json", env=guest_a).stdout)
        self.assertEqual({i["chat"] for i in visible}, {CHAT_A})
        self.assertEqual({i["id"] for i in visible}, {p_id, q_id})

        # 5. Direct attempts to access CHAT_B from CHAT_A are refused with zero leak
        for cmd in (
            ("collect", "--chat", CHAT_B, "--since", "2026-04-01", "--date", "2026-04-05"),
            ("add", "--chat", CHAT_B, "--who", "X", "--who-id", "9101", "--what", "y", "--message", "1"),
            ("list", "--chat", CHAT_B),
            ("render", "--chat", CHAT_B, "--date", "2026-04-05"),
            ("remind", "--chat", CHAT_B, "--date", "2026-04-05", "--now", "11:00"),
            ("close", "1", "--by", "Иван"),
            ("update", "1", "--what", "взлом", "--by", "Иван"),
        ):
            res = self.run_tool(*cmd, ok=False, env=guest_a)
            self.assertNotEqual(res.returncode, 0, cmd)
            self.assertNotIn("секретный план Беты", res.stdout + res.stderr)

        # 6. С93 reminders: quiet hours suppress reminders; daytime returns overdue + stale question; cooldown prevents spam
        quiet = json.loads(self.run_tool(
            "remind", "--chat", CHAT_A, "--date", "2026-04-05", "--now", "23:15", "--json", env=guest_a
        ).stdout)
        self.assertTrue(quiet["quiet"])
        self.assertEqual(quiet["items"], [])

        day_rem = json.loads(self.run_tool(
            "remind", "--chat", CHAT_A, "--date", "2026-04-05", "--now", "11:00", "--mark", "--json", env=guest_a
        ).stdout)
        self.assertFalse(day_rem["quiet"])
        reasons = {i["id"]: i["reason"] for i in day_rem["items"]}
        self.assertEqual(reasons.get(p_id), "overdue")
        self.assertEqual(reasons.get(q_id), "question")

        # Immediate repeat within 24h cooldown returns empty
        again = json.loads(self.run_tool(
            "remind", "--chat", CHAT_A, "--date", "2026-04-05", "--now", "15:00", "--json", env=guest_a
        ).stdout)
        self.assertEqual(again["items"], [])

        # 7. Closing commitment works in readable chat
        closed = json.loads(self.run_tool("close", str(p_id), "--by", "Иван Петров", "--message", 12, "--date", "2026-04-05", env=guest_a).stdout)
        self.assertEqual(closed["state"], "done")


class TestD6GuestGuardPrinciple(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data_dir = self.tmp / "bb-data"
        (self.data_dir / "plugins" / "telegram-projects").mkdir(parents=True)
        (self.data_dir / "plugins" / "automations").mkdir(parents=True)
        self.hooks = self.tmp / "hooks"
        self.hooks.mkdir()
        self.hook = self.hooks / "guest-thread-guard.py"
        self.hook.write_text(GUARD_HOOK.read_text(encoding="utf-8"), encoding="utf-8")
        self.private_root = self.tmp / "employees" / "alpha"
        self.group_dir = self.tmp / "conversations" / "group-100"
        self.private_root.mkdir(parents=True)
        (self.group_dir / "outputs").mkdir(parents=True)
        (self.hooks / "guest-thread-guard.json").write_text(json.dumps({
            "dataDir": str(self.data_dir),
            "privateRoot": str(self.private_root),
            "privateAllow": [],
        }), encoding="utf-8")

        bb_db = sqlite3.connect(self.data_dir / "bb.db")
        bb_db.execute("create table threads (id text, parent_thread_id text, project_id text, status text)")
        bb_db.execute("create table events (thread_id text, provider_thread_id text)")
        bb_db.executemany("insert into threads values (?, ?, ?, ?)", [
            ("thr_owner", None, "proj_1", "active"),
            ("thr_group", None, "proj_1", "active"),
            ("thr_child", "thr_group", "proj_1", "active"),
            ("thr_other", None, "proj_1", "active"),
        ])
        bb_db.executemany("insert into events values (?, ?)", [
            ("thr_owner", "s-owner"),
            ("thr_group", "s-group"),
            ("thr_child", "s-child"),
        ])
        bb_db.commit()
        bb_db.close()

        tg_db = sqlite3.connect(self.data_dir / "plugins" / "telegram-projects" / "data.db")
        tg_db.execute("create table state (key text primary key, value text)")
        tg_db.executemany("insert into state values (?, ?)", [
            ("rights:install-kind", json.dumps("employee")),
            ("group:thread:thr_group", json.dumps("group:policy:-100100:0")),
            ("group:policy:-100100:0", json.dumps({"chatId": -100100})),
            ("group:thread:thr_owner", json.dumps("group:policy:7777:0")),
            ("group:policy:7777:0", json.dumps({"chatId": 7777, "ownerTopic": True})),
        ])
        tg_db.commit()
        tg_db.close()

        auto_db = sqlite3.connect(self.data_dir / "plugins" / "automations" / "data.db")
        auto_db.execute("create table automations (id text, target_thread_id text, enabled integer, next_run_at integer, created_at integer)")
        auto_db.commit()
        auto_db.close()

    def run_hook(self, session, tool_input, cwd=None):
        payload = {"session_id": session, "cwd": str(cwd or self.group_dir), "tool_input": tool_input}
        env = {k: v for k, v in os.environ.items() if not k.startswith("BB_")}
        # The bridge's answer: a person with access asked for this turn.
        bb = self.tmp / "bb"
        bb.write_text("#!/bin/sh\n[ \"$1 $2\" = 'telegram-projects check-data-access' ] && echo '{\"people\": []}'\n")
        bb.chmod(0o700)
        env["PATH"] = f"{self.tmp}{os.pathsep}{env.get('PATH', '')}"
        res = subprocess.run([sys.executable, str(self.hook)], input=json.dumps(payload), text=True,
                             capture_output=True, env=env)
        return res.returncode

    def test_agent_capabilities_open_while_other_peoples_data_and_admin_stay_closed(self):
        # Opened capabilities (owner principle: images, reactions, schedules, chat tools, catalog, headless browser, transcription, commitments)
        opened = [
            f"bb image-gen generate --prompt 'sunset' --output-dir {self.group_dir / 'outputs'}",
            "bb image-gen status job_123",
            "bb image-gen services",
            "bb telegram-projects react --chat -100100 --message 5 --emoji 👍",
            "bb telegram-projects bind-schedule --automation auto_1",
            "bb tools search знания",
            "bb tools describe some/tool",
            "bb tools call some/tool --args '{}'",
            "bb tools run --code 'return 1'",
            "bb tools machines",
            "vallis-browser open https://example.org/",
            "bb local-transcribe services",
            "vallis-commitments collect --chat -100100 --since 2026-04-01",
            "vallis-commitments remind --chat -100100",
        ]
        for cmd in opened:
            self.assertEqual(self.run_hook("s-group", {"command": cmd}), 0, f"should be open: {cmd}")
            self.assertEqual(self.run_hook("s-child", {"command": cmd}), 0, f"child should be open: {cmd}")

        # Existing group capabilities stay open (backward compatibility)
        existing_ok = [
            "bb telegram-projects send --chat -100100 --text hi",
            "bb telegram-projects search-history --chat -100100 --last 5",
            "bb automation create --target-thread thr_group --prompt 'summary'",
            "bb thread spawn --parent-self --project proj_1 --prompt 'work'",
            "bb personal-assistant tools --guest",
            "bb personal-assistant team --guest",
            "bb personal-assistant case list --here",
            "bb personal-assistant trace find foo",
            "bb voice transcribe audio.ogg",
        ]
        for cmd in existing_ok:
            self.assertEqual(self.run_hook("s-group", {"command": cmd}), 0, f"existing command regressed: {cmd}")

        # Closed boundaries: other people's data, owner's private files/Chrome/Mac/KB/secrets, BB admin
        closed = [
            f"bb image-gen generate --prompt 'x' --output-dir {self.private_root}",
            f"bb image-gen generate --prompt 'x' --output-dir {self.data_dir}",
            "bb browser-relay open https://example.com",
            "bb mac-screenshot --machine mac1",
            "bb terminal run --machine mac1 -- ls",
            "bb kb search secret",
            "bb plugin install foo",
            "bb settings show",
            "bb project list",
            "bb machine list",
            "bb secret list",
            "bb personal-assistant pause",
            "bb personal-assistant resume",
            "bb personal-assistant code-to-owner",
            "bb personal-assistant owner-thread",
            "bb personal-assistant tools",
            "bb personal-assistant team",
            "bb personal-assistant case list --all",
            "bb thread list",
            "bb thread tell thr_other 'hi'",
            "bb automation create --target-thread thr_other --prompt 'hi'",
            "vallis-secret run KEY -- true",
            "vallis-commitments chats add -100100",
            "vallis-commitments recipients add 9101",
            "vallis-commitments post --owner --comment x",
            "vallis-commitments render --for 9101",
        ]
        for cmd in closed:
            self.assertEqual(self.run_hook("s-group", {"command": cmd}), 2, f"must stay closed: {cmd}")


class TestD6D8InstallerAndToolsStatus(unittest.TestCase):
    def test_d8_employee_private_requests_enabled_automatically(self):
        tmp = Path(tempfile.mkdtemp())
        calls = []

        def fake_bb(*args):
            calls.append(args)
            if args == ("plugin", "config", "telegram-projects"):
                return {"values": {
                    "installKind": "employee",
                    "telegramInboxRoot": str(tmp),
                    "telegramFileHostId": "host_emp1",
                    "employeePrivateRequests": False,
                }}
            return {}

        with patch.object(setup, "bb", fake_bb):
            setup.configure_bridge("employee", tmp, "host_emp1")
        sets = [c[4:] for c in calls if c[:4] == ("plugin", "config", "telegram-projects", "set")]
        self.assertIn(("employeePrivateRequests", "true"), sets)

        # Assistant install does NOT turn on employeePrivateRequests
        calls.clear()
        with patch.object(setup, "bb", fake_bb):
            setup.configure_bridge("assistant", tmp, "host_emp1")
        sets = [c[4:] for c in calls if c[:4] == ("plugin", "config", "telegram-projects", "set")]
        self.assertNotIn(("employeePrivateRequests", "true"), sets)

    def test_d8_agent_bots_populated_from_organization_and_excludes_self(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "employees" / "beta").mkdir(parents=True)
        (tmp / "employees" / "beta" / "employee.yml").write_text("bot_id: 900002\nstate: active\n", encoding="utf-8")
        (tmp / "employees" / "retired_emp").mkdir(parents=True)
        (tmp / "employees" / "retired_emp" / "employee.yml").write_text("bot_id: 900099\nstate: retired\n", encoding="utf-8")
        desc = {
            "employees": ["alpha", "beta", "gamma", "retired_emp"],
            "bots": {"alpha": 900001, "gamma": 900003},
        }
        emp = {"bot_id": 900001}
        ids = organization.agent_bot_ids(desc, "alpha", emp, tmp)
        self.assertEqual(ids, ["900003", "900002"])

        calls = []

        def fake_bb(*args):
            calls.append(args)
            if args == ("plugin", "config", "telegram-projects"):
                return {"values": {"agentBots": "900004"}}
            return {}

        with patch.object(setup, "bb", fake_bb):
            setup.configure_agent_bots(desc, "alpha", emp, tmp)
        sets = [c[4:] for c in calls if c[:4] == ("plugin", "config", "telegram-projects", "set")]
        self.assertEqual(sets, [("agentBots", "900004,900003,900002")])

    def test_d6_configure_image_gen_sets_worker_hosts_when_empty(self):
        calls = []

        def fake_bb(*args):
            calls.append(args)
            if args == ("plugin", "config", "image-gen"):
                return {"values": {"workerHosts": "[]"}}
            return {}

        with patch.object(setup, "bb", fake_bb):
            setup.configure_image_gen("employee", "host_emp1", {"image-gen": {"id": "image-gen", "enabled": True}})
        sets = [c[4:] for c in calls if c[:4] == ("plugin", "config", "image-gen", "set")]
        self.assertEqual(sets, [("workerHosts", '["host_emp1"]')])

        # Custom workerHosts is preserved
        calls.clear()

        def custom_bb(*args):
            calls.append(args)
            if args == ("plugin", "config", "image-gen"):
                return {"values": {"workerHosts": '["host_custom"]'}}
            return {}

        with patch.object(setup, "bb", custom_bb):
            setup.configure_image_gen("employee", "host_emp1", {"image-gen": {"id": "image-gen", "enabled": True}})
        self.assertEqual([c for c in calls if "set" in c], [])

    def test_d8_tools_status_reports_decide_and_image_gen_readiness(self):
        tmp = Path(tempfile.mkdtemp())
        home = tmp / "home"
        (home / ".codex").mkdir(parents=True)
        decide_state = tmp / "decide-state.json"
        decide_state.write_text(json.dumps({"state": "needs_login", "reason": "no API key"}), encoding="utf-8")

        reg = tools.load()
        reg_sub = {
            "image-gen": dict(reg["image-gen"]),
            "decide": {**reg["decide"], "state_file": str(decide_state), "check_commands": [], "check_units": []},
        }
        decisions, _ = tools.select(reg_sub, "employee")
        plugins = {"image-gen": {"id": "image-gen", "enabled": True}}

        # Without ~/.codex/auth.json -> image-gen needs_login; decide needs_login from state_file
        rows = {r["id"]: r for r in tools.states(reg_sub, decisions, tools.Account(), plugins, home, {})}
        self.assertEqual(rows["image-gen"]["state"], "needs_login")
        self.assertEqual(rows["decide"]["state"], "needs_login")

        # With ~/.codex/auth.json and decide state=installed -> both installed
        (home / ".codex" / "auth.json").write_text("{}", encoding="utf-8")
        decide_state.write_text(json.dumps({"state": "installed", "reason": "ok"}), encoding="utf-8")
        rows = {r["id"]: r for r in tools.states(reg_sub, decisions, tools.Account(), plugins, home, {})}
        self.assertEqual(rows["image-gen"]["state"], "installed")
        self.assertEqual(rows["decide"]["state"], "installed")


if __name__ == "__main__":
    unittest.main()
