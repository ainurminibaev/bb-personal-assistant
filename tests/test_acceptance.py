"""С114: acceptance checks without a person — each 25.11 case gives «не прошло — что сделать»; a shared model login is the
owner's decision, not a failure; the summary refuses the launch while anything failed."""
import json
import subprocess
import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import acceptance as a  # noqa: E402

MEM_OK = "MemTotal: 32000000 kB\nMemAvailable: 20000000 kB\nSwapTotal: 8000000 kB\n"


class Checks(unittest.TestCase):
    def test_role_values(self):
        """С177: the rules come to every conversation — a value of a key has no place there; the row never repeats it."""
        with tempfile.TemporaryDirectory() as d:
            clone, root = Path(d), Path(d) / "employees" / "bot"
            (root / "local").mkdir(parents=True), (clone / "shared").mkdir()
            self.assertEqual(a.check_role_values(root, clone)["state"], a.OK)
            for file, name in ((root / "AGENTS.md", "AGENTS.md роли, строка 2"), (clone / "shared/AGENTS.md", "shared/AGENTS.md, строка 2"),
                               (root / "local/agents-custom.md", "local/agents-custom.md, строка 2")):
                file.write_text("# Правила\nпароль — Qwerty12345\n")
                said = a.check_role_values(root, clone)
                self.assertEqual(said["state"], a.FAIL)
                self.assertIn(name, said["text"])
                self.assertNotIn("Qwerty12345", said["text"] + said["action"])
                file.write_text("# Правила\nКлюч в хранилище: vallis-secret get crm-key\n")
            said = a.check_role_values(root, clone)
            self.assertEqual((said["state"], "не найдено" in said["text"]), (a.OK, True))
            (root / "AGENTS.md").unlink(), (root / "AGENTS.md").mkdir()
            self.assertEqual(a.check_role_values(root, clone)["state"], a.FAIL)

    def test_colleagues(self):
        """С74: the organization's other agents are written down at the bridge."""
        org = {"bots": {"one": 9000000001, "two": 9000000002}}
        with tempfile.TemporaryDirectory() as d:
            def state(bots, org=org):
                return a.check_colleagues({"agentBots": bots}, org, "one", {}, Path(d))["state"]
            self.assertEqual([state(""), state("9000000003"), state("9000000003, 9000000002"), state(None, {})], [a.FAIL, a.FAIL, a.OK, a.OK])

    def test_limit_wait(self):
        """С158: an employee's BB keeps the repeats for as long as the limit is closed."""
        import setup
        def world(wait, own=None, bridge="0.9.119", status="running"):
            store, calls = {"provider-retry": {} if wait is None else {"maximumWait": wait}, "personal-assistant": own or {}}, []
            def bb(*args):
                calls.append(args)
                if args == ("plugin", "list"):
                    return {"plugins": [{"id": "telegram-projects", "version": bridge, "status": status}] if bridge else []}
                if "set" in args:
                    store[args[2]][args[4]] = args[5]
                return {"values": store[args[2]]}
            return bb, calls
        bb, calls = world("6 hours")
        self.assertEqual(a.check_limit_wait(bb)["state"], a.FAIL)
        self.assertIn("6 hours", setup.configure_limit_wait(bb))
        self.assertEqual(a.check_limit_wait(bb)["state"], a.OK)
        done = len(calls); setup.configure_limit_wait(bb)
        self.assertFalse([c for c in calls[done:] if "set" in c], "set already: only read")
        for old, status in (("0.9.118", "running"), ("0.9.111", "running"), ("", "running"), ("0.9.119", "error")):
            bb, calls = world("6 hours", bridge=old, status=status)
            self.assertEqual(a.check_bridge_pair(bb)["state"], a.FAIL)
            self.assertIn("not carried on", setup.configure_limit_wait(bb))
            self.assertFalse([c for c in calls if "set" in c], "an older bridge would lose the answer")
            self.assertIn("поставить мост", a.check_limit_wait(bb)["action"])
        self.assertEqual(a.check_bridge_pair(world("6 hours", bridge="0.10.0")[0])["state"], a.OK)
        # The bridge of the release before: long limits are waited for, but it is not the pair of this one.
        before = world("6 hours", bridge="0.9.126")[0]
        self.assertEqual(setup.limit_wait_refusal(before), "")
        self.assertEqual(a.check_bridge_pair(before)["state"], a.FAIL)
        self.assertIn("0.9.133", a.check_bridge_pair(before)["action"])
        self.assertEqual(a.check_bridge_pair(world("6 hours", bridge="0.9.133")[0])["state"], a.OK)
        # The bridge goes back: first BB's own wait.
        bb, calls = world("No limit", bridge="0.9.118")
        self.assertIn("limit-wait --off", a.check_limit_wait(bb)["action"])
        setup.limit_wait_off(bb); setup.limit_wait_off(bb)
        self.assertEqual([c[-1] for c in calls if "set" in c], ["6 hours"])
        self.assertEqual(a.check_limit_wait(world("No limit", {"limitReturn": False})[0])["state"], a.OWNER)
        self.assertIn("no automatic retry", setup.configure_limit_wait(world(None)[0]))
        def broken(*_):
            raise OSError
        self.assertEqual(a.check_limit_wait(broken)["state"], a.FAIL)

    def test_owner_chat(self):
        self.assertEqual(a.check_owner_chat({}, "p")["state"], a.FAIL)
        self.assertEqual(a.check_owner_chat({"owner": 1, "chatBindings": [{"topicId": 0, "projectId": "x"}]}, "p")["state"], a.FAIL)
        self.assertEqual(a.check_owner_chat({"owner": 1, "chatBindings": [{"topicId": 0, "projectId": "p"}]}, "p")["state"], a.OK)

    def test_files_empty_host_is_the_25_11_case(self):
        r = a.check_files({"telegramInboxRoot": "/in", "telegramFileHostId": ""}, "h")
        self.assertEqual(r["state"], a.FAIL)
        self.assertIn("не принимаются", r["text"])
        self.assertEqual(a.check_files({"telegramInboxRoot": "/in", "telegramFileHostId": "h"}, "h")["state"], a.OK)

    def test_access_curator_missing(self):
        org = {"people": {"Владелец": {"telegram": 1}, "Куратор": {"telegram": 2}}}
        r = a.check_access(org, 1, {3})
        self.assertEqual(r["state"], a.OWNER)   # an update does not open access: the owner decides
        self.assertIn("Куратор", r["text"])
        self.assertNotIn("установщик", r["action"])
        self.assertEqual(a.check_access(org, 1, {2})["state"], a.OK)
        self.assertEqual(a.check_access({}, 1, set())["state"], a.FAIL)

    def test_shared_login_is_owners_decision(self):
        self.assertEqual(a.check_login(None, {})["state"], a.FAIL)
        r = a.check_login("abcd1234", {"первый": "abcd1234", "третий": "ffff0000"})
        self.assertEqual(r["state"], a.OWNER)
        self.assertIn("первый", r["text"])
        self.assertEqual(a.check_login("abcd1234", {"третий": "ffff0000"})["state"], a.OK)
        self.assertEqual(a.check_login("abcd1234", None)["state"], a.UNCHECKED)

    def test_login_by_a_key_is_a_login(self):
        with tempfile.TemporaryDirectory() as d:
            auth = Path(d) / ".codex" / "auth.json"
            auth.parent.mkdir()
            auth.write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "made-up-key-of-a-test"}))
            first = a.login_fingerprint(Path(d))
            self.assertRegex(first, "^[0-9a-f]{8}$")
            auth.write_text(json.dumps({"OPENAI_API_KEY": "another-made-up-key"}))
            self.assertNotEqual(a.login_fingerprint(Path(d)), first)
            auth.write_text(json.dumps({"OPENAI_API_KEY": None}))
            self.assertIsNone(a.login_fingerprint(Path(d)))

    def test_login_of_an_assistant_without_an_organization(self):
        codex, claude = ("Codex", "codex login"), ("Claude Code", "claude auth login")
        states = [a.check_login(own, others, (name, signed, login))["state"] for own, others, (name, login), signed in (
            ("abcd1234", None, codex, True),
            ("abcd1234", None, codex, False),     # the file is there, the agent says it is not signed in
            ("abcd1234", None, codex, None),      # the agent cannot be asked: the file
            (None, None, codex, None),
            (None, None, codex, False),           # signed in to Claude Code alone, and it works on Codex
            (None, None, claude, True),
            ("abcd1234", None, claude, None),     # Codex's file says nothing of Claude Code
            ("abcd1234", None, ("", ""), None),   # BB did not say which agent, one that stood before: the file, as it was
            ("abcd1234", {"первый": "abcd1234"}, codex, True))]
        self.assertEqual(states, [a.OK, a.FAIL, a.OK, a.UNCHECKED, a.FAIL, a.OK, a.UNCHECKED, a.OK, a.OWNER])
        self.assertIn("claude auth login", a.check_login(None, None, ("Claude Code", False, "claude auth login"))["action"])

    def test_login_when_the_agent_is_of_another_kind(self):
        """Such an agent cannot be asked; the file of Codex is told for what it is, and an update is not taken for a worse one."""
        import update_copy
        router = ("some-router", None, "")
        row = a.check_login("abcd1234", None, router)
        self.assertEqual((row["state"], row["text"]), (a.OK, "вход в Codex есть; сам some-router не проверен"))
        self.assertEqual(update_copy.worse([["model_login", a.OK, ""]], [["model_login", row["state"], ""]], ()), [])
        self.assertEqual(a.check_login(None, None, router)["state"], a.UNCHECKED)
        self.assertEqual(a.check_login("abcd1234", {"первый": "abcd1234"}, router)["state"], a.OWNER)
        self.assertEqual(a.check_login("abcd1234", None, ("", None, ""), new=True)["state"], a.UNCHECKED)

    def test_checks_given_up_on_purpose_are_named_for_an_assistant_without_an_organization(self):
        self.assertEqual(set(a.dropped("/x/assistant")), {"access", "idle"})
        self.assertEqual(a.dropped("/x/employees/one"), {})

    def test_composition_of_a_new_assistant(self):
        def row(core=(), questions=(), **one):
            report = {"expected": 3, "missing": [dict({"name": "pdf", "state": "absent", "broken": False, "why": ""}, **one)],
                      "questions": [{"name": q} for q in questions], "later": []}
            return a.check_composition(report, set(core))
        self.assertEqual(row()["state"], a.OK)
        self.assertIn("pdf", row()["text"])
        self.assertEqual(row(core=["pdf"])["state"], a.FAIL)   # it does not answer without this one
        for state in ("stale", "error"):   # it stands and does not work: nothing to «add»
            r = row(state=state, broken=True, why="ключ не принят")
            self.assertEqual(r["state"], a.FAIL)
            self.assertIn("ключ не принят", r["text"])
        self.assertEqual(row(questions=["pdf"])["state"], a.OK)
        r = row(questions=["speech"])   # it stands, and nobody said whether it is wanted
        self.assertEqual(r["state"], a.OWNER)
        self.assertIn("speech", r["text"])
        self.assertTrue(a.core_lines())

    def test_what_stands_and_does_not_work_is_broken(self):
        import completeness
        states = {name: ("expected", "") for name in ("a", "b", "c", "d")}
        rows = [{"id": "a", "state": "needs_setup"}, {"id": "b", "state": "needs_setup"}, {"id": "c", "state": "error"}]
        found = completeness.result({}, states, {"a": True, "b": False, "c": False, "d": completeness.Stale("молчит")}, rows)
        self.assertEqual({m["name"]: m["broken"] for m in found["missing"]}, {"a": True, "b": False, "c": True, "d": True})

    def test_who_is_a_new_assistant(self):
        import first_install
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(a.new_one(Path(d)))
            first_install.write(Path(d), True, "0.4.76")
            self.assertTrue(a.new_one(Path(d)))
        with tempfile.TemporaryDirectory() as d:
            first_install.write(Path(d), False, "0.4.76")
            self.assertFalse(a.new_one(Path(d)))

    def test_prints_exchange(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            self.assertEqual(a.exchange_prints("второй", "aaaa1111", folder), {})
            import pwd, os as _os
            me = pwd.getpwuid(_os.getuid()).pw_name
            (folder / me).write_text("aaaa1111\n")             # a file owned by the account of that name counts
            (folder / "чужой").write_text("bbbb2222\n")        # a file named after another account but not its own — no
            self.assertEqual(a.exchange_prints("второй", "aaaa1111", folder), {me: "aaaa1111"})
            self.assertEqual(oct((folder / "второй").stat().st_mode)[-3:], "644")
            self.assertEqual((folder / "второй").read_text(), "aaaa1111")
        self.assertIsNone(a.exchange_prints("x", "y", Path("/nonexistent/prints")))

    def test_daily_check_of_all_cases(self):
        with tempfile.TemporaryDirectory() as folder:
            stored = Path(folder) / "script.sh"
            stored.write_text("bb personal-assistant case check --daily")
            daily = {"id": "auto_1", "enabled": True, "trigger": {"triggerType": "schedule", "cron": "0 10 * * *"},
                     "execution": {"mode": "script", "storedScriptPath": str(stored)}}
            on = {"overdueWaits": True}
            self.assertEqual(a.check_daily_cases([daily], on, "thr_owner")["state"], a.OK)
            self.assertEqual(a.check_daily_cases([daily], {}, "thr_owner")["state"], a.OWNER)
            for cron in ("30 9 * * 1-5", "0 10 * * 1-6", "0 10 * * 0-6", "0 10 * * MON-FRI", "0 10 * * 1,2,3,4,5"):
                self.assertEqual(a.check_daily_cases([{**daily, "trigger": {"cron": cron}}], on, "thr_owner")["state"], a.OK)
            for other in ([], [{**daily, "enabled": False}], [{**daily, "trigger": {"cron": "0 10 * * 1"}}], [{**daily, "trigger": {"cron": "0 10 1 * *"}}],
                          [{**daily, "execution": {"mode": "script", "storedScriptPath": folder + "/gone"}}], [{**daily, "trigger": {"triggerType": "once", "runAt": 1}}]):
                self.assertEqual(a.check_daily_cases(other, on, "thr_owner")["state"], a.FAIL)
            # The former way: a turn of the agent every day. It works, the owner is told what to do about it.
            turn = {**daily, "id": "auto_2", "execution": {"mode": "agent", "targetThreadId": "thr_owner", "prompt": "bb personal-assistant case check --all"}}
            for both in ([turn], [turn, daily]):
                row = a.check_daily_cases(both, on, "thr_owner")
                self.assertEqual(row["state"], a.OWNER); self.assertIn("auto_2", row["text"])
            self.assertEqual("setup.py" in a.check_daily_cases([turn, daily], on, "thr_owner")["text"], False)
            daily = turn

            import setup
            calls = []
            def bb(*args):
                calls.append(args)
                return listed if args[:2] == ("automation", "list") else {"values": {"timeZone": "Asia/Omsk"}}
            listed = []
            self.assertIn("every day at 10:00", setup.configure_daily_cases("proj_1", bb))
            made = calls[-1]
            self.assertEqual(made[:4], ("automation", "create", "--project", "proj_1"))
            self.assertIn("Asia/Omsk", made); self.assertIn("bb personal-assistant case check --daily", made); self.assertNotIn("--prompt", made)
            quiet = {"id": "auto_1", "enabled": False, "execution": {"mode": "script", "storedScriptPath": str(stored)}}
            for listed, said in (([{**quiet, "enabled": True}], "set."), ([quiet], "paused"), ([turn], "replace it")):
                del calls[:]
                self.assertIn(said, setup.configure_daily_cases("proj_1", bb)); self.assertEqual(len(calls), 1, "nothing is created")

        # `/new` moved the owner's conversation; the plugin's setting still names the old one.
        def bb(*args):
            return [daily] if args[0] == "automation" else {"values": {"overdueWaits": True, "threadId": "thr_old"}}
        status = {"chatBindings": [{"topicId": 7, "threadId": "thr_topic"}, {"topicId": 0, "threadId": "thr_owner"}]}
        self.assertIn("auto_2", a.daily_cases_row(bb, "p", status)["text"])
        self.assertEqual(a.daily_cases_row(bb, "p", {"chatBindings": [{"topicId": 0, "threadId": "thr_new"}]})["state"], a.FAIL)
        self.assertEqual(a.owner_thread_of({}, {"threadId": "thr_old"}), "thr_old")

        def broken(*args):
            raise RuntimeError("automations are off")
        self.assertIn("проверить не удалось", a.daily_cases_row(broken, "p", status)["text"])

    def test_the_rules_about_schedules_reach_the_agent(self):
        root = Path(a.__file__).parent
        skill = (root / ".bb/skills/task-tracking/SKILL.md").read_text()
        rules = (root / "server.ts").read_text()

        def bb_of(text, body, scope="plugin"):
            def bb(*args):
                if args[:3] == ("plugin", "rpc", "call"):
                    self.assertEqual(json.loads(Path(args[args.index("--input-file") + 1]).read_text()), {"projectId": "p"})
                    return {"text": text}
                return [{"id": "s1", "name": "task-tracking", "scope": scope}] if args[1] == "list" else {"content": body}
            return bb
        for check in (a.check_cost_rule, a.check_own_runs_rule):
            self.assertEqual(check(bb_of(rules, skill), "p")["state"], a.OK)
            for bb in (bb_of("", skill), bb_of(rules, "old"), bb_of(rules, skill, "user"), lambda *args: None):
                self.assertEqual(check(bb, "p")["state"], a.FAIL)

    def test_resources_idle_configured(self):
        self.assertEqual(a.check_resources(MEM_OK)["state"], a.OK)
        self.assertEqual(a.check_resources(MEM_OK.replace("SwapTotal: 8000000", "SwapTotal: 0"))["state"], a.FAIL)
        self.assertEqual(a.check_resources(MEM_OK.replace("20000000", "1000000"))["state"], a.FAIL)
        self.assertEqual(a.check_idle({"generalSettings": {"idleProviderSessionTimeoutMinutes": 30}})["state"], a.FAIL)
        self.assertEqual(a.check_idle({"generalSettings": {"idleProviderSessionTimeoutMinutes": 10}})["state"], a.OK)
        bad = "personal-assistant@0.4.11  running  (agent configure failed: x)"
        self.assertEqual(a.check_configured(bad)["state"], a.FAIL)
        self.assertEqual(a.check_configured("personal-assistant@0.4.11  running")["state"], a.OK)

    def test_login_fingerprint_never_the_value(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / ".codex").mkdir()
            (Path(home) / ".codex" / "auth.json").write_text('{"tokens": {"account_id": "acct-secret-123"}}')
            fp = a.login_fingerprint(home)
            self.assertEqual(len(fp), 8)
            self.assertNotIn("acct", fp)

    def test_summary_refuses_launch_on_failure(self):
        rows = [a._row("x", a.OK, "ok"), a._row("y", a.OWNER, "общий вход"), a._row("z", a.FAIL, "плохо", "сделать")]
        self.assertIn("не прошло 1 из 3", a.summary(rows))
        self.assertIn("— сделать", a.render(rows))
        self.assertEqual(a.summary(rows[:2]), "Приёмка: всё прошло.")


    def test_bot_privacy_off_on_and_unknown(self):
        class R:
            def __init__(self, rc=0, out="", err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        def privacy(out, rc=0):
            return a.check_bot_privacy(a.bot_rights_answer(lambda *args, **kw: R(rc, out, "boom")))
        self.assertEqual(privacy('{"ok": true, "privacyMode": false, "groups": []}')["state"], a.OK)
        on = privacy('{"ok": true, "privacyMode": true, "groups": []}')
        self.assertEqual(on["state"], a.FAIL)                      # loud: the bot does not see the group
        self.assertIn("Group Privacy", on["action"])
        self.assertEqual(privacy('{"ok": true, "groups": []}')["state"], a.UNCHECKED)
        self.assertEqual(privacy("", rc=1)["state"], a.UNCHECKED)   # the bridge did not answer — said, not passed

    def test_group_rights_all_ok_and_empty(self):
        class R:
            def __init__(self, rc=0, out="", err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        ok_json = '{"ok": true, "bot": "b_bot", "privacyMode": false, "groups": [{"chatId": -1001, "title": "Отдел", "ok": true, "missing": [], "hint": ""}]}'
        r_ok = a.check_group_rights(lambda *args, **kw: R(0, ok_json))
        self.assertEqual(r_ok["state"], a.OK)
        self.assertIn("1", r_ok["text"])

        empty_json = '{"ok": true, "bot": "b_bot", "privacyMode": false, "groups": []}'
        r_empty = a.check_group_rights(lambda *args, **kw: R(0, empty_json))
        self.assertEqual(r_empty["state"], a.OK)

    def test_group_rights_missing_returns_c77_path(self):
        class R:
            def __init__(self, rc=0, out="", err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        hint = "В группе «Разработка» не хватает прав: Удаление сообщений. Откройте группу → название группы сверху → «Изменить» → «Администраторы» → @b_bot → включите: Удаление сообщений."
        bad_json = json.dumps({"ok": False, "bot": "b_bot", "groups": [
            {"chatId": -1001, "title": "Разработка", "ok": False, "missing": ["can_delete_messages"], "hint": hint},
            {"chatId": -1002, "title": "Общий", "ok": True, "missing": [], "hint": ""},
        ]}, ensure_ascii=False)
        r = a.check_group_rights(lambda *args, **kw: R(0, bad_json))
        self.assertEqual(r["state"], a.FAIL)
        self.assertIn("Разработка", r["text"])
        self.assertIn("Откройте группу → название группы сверху", r["action"])
        self.assertIn(hint, a.render([r]))

    def test_groups_the_bot_is_no_longer_in_need_no_rights(self):
        left = {"title": "Прежняя", "chatId": -1, "status": "left", "ok": False, "missing": ["administrator"], "hint": "h1"}
        moved = {"title": "группа", "chatId": -2, "status": "unknown", "error": "telegram_400", "ok": False, "hint": "h2"}
        live = {"title": "Рабочая", "chatId": -3, "status": "member", "ok": False, "missing": ["administrator"], "hint": "h3"}
        silent = {"title": "Молчит", "chatId": -4, "status": "unknown", "error": "timeout", "ok": False, "hint": "h4"}
        row = lambda *g: a.check_group_rights(answer=({"ok": False, "groups": list(g)}, None))
        self.assertEqual(row(left, moved)["state"], a.OK)
        r = row(left, moved, live, silent)
        self.assertEqual((r["state"], r["action"]), (a.FAIL, "h3 h4"))
        self.assertNotIn("Прежняя", r["text"])

    def test_group_rights_errors_and_old_bridge(self):
        class R:
            def __init__(self, rc=0, out="", err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        r_old = a.check_group_rights(lambda *args, **kw: R(2, "", "Usage: bb telegram-projects ..."))
        self.assertEqual(r_old["state"], a.UNCHECKED)

        r_err = a.check_group_rights(lambda *args, **kw: R(1, "", "bot_token_missing"))
        self.assertEqual(r_err["state"], a.FAIL)
        self.assertIn("bot_token_missing", r_err["text"])

    def test_group_rights_hardening_timeout_bad_json_and_ok_false(self):
        class R:
            def __init__(self, rc=0, out="", err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        def raise_timeout(*args, **kw):
            raise subprocess.TimeoutExpired(cmd="bb", timeout=60)

        self.assertEqual(a.check_group_rights(raise_timeout)["state"], a.FAIL)
        # exitCode 1 with "not found" must be FAIL, not UNCHECKED
        self.assertEqual(a.check_group_rights(lambda *args, **kw: R(1, "", "chat not found"))["state"], a.FAIL)
        # top-level ok:false with empty groups must be FAIL
        self.assertEqual(a.check_group_rights(lambda *args, **kw: R(0, '{"ok": false, "groups": []}'))["state"], a.FAIL)
        # non-dict group entry must be FAIL
        self.assertEqual(a.check_group_rights(lambda *args, **kw: R(0, '{"ok": true, "groups": ["bad"]}'))["state"], a.FAIL)

if __name__ == "__main__":
    unittest.main()
