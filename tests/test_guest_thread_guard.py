"""Guest thread guard: a group thread loses BB control, the owner's thread keeps it.
The calling thread comes from the agent session ID, as Codex and Claude Code start hooks without BB variables."""
import importlib.util
import json, os, shlex, shutil, sqlite3, subprocess, sys, tempfile, time, unittest
from types import SimpleNamespace
from unittest.mock import patch

HOOK = os.path.join(os.path.dirname(__file__), "..", "hooks", "guest-thread-guard.py")


class GuestGuard(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        data = os.path.join(self.dir, ".bb-data")
        os.makedirs(os.path.join(data, "plugins", "telegram-projects"))
        con = sqlite3.connect(os.path.join(data, "plugins", "telegram-projects", "data.db"))
        con.execute("create table state(key text primary key, value text)")
        rows = {"group:thread:thr_group": "group:policy:-100:3", "group:policy:-100:3": {"chatId": -100, "topicId": 3, "botId": 5},
                "group:thread:thr_ownertopic": "group:policy:-200:4", "group:policy:-200:4": {"chatId": -200, "topicId": 4, "ownerTopic": True},
                "group:thread:thr_ownergroup": "group:policy:-300:0", "group:policy:-300:0": {"chatId": -300, "topicId": 0},
                "group:thread:thr_person": "group:policy:123:0", "group:policy:123:0": {"chatId": 123, "privateChat": True},
                "rights:5:group:-300": {"memory": "shared"}, "rights:5:group:-100": {"memory": "separate"},
                "rights:install-kind": "employee"}
        for k, v in rows.items():
            con.execute("insert into state values(?,?)", (k, json.dumps(v)))
        con.commit(); con.close()
        bb = sqlite3.connect(os.path.join(data, "bb.db"))
        bb.execute("create table events(thread_id text, provider_thread_id text)")
        bb.execute("create table threads(id text primary key, parent_thread_id text, project_id text, status text)")
        for thread, session, parent in [("thr_group", "s-group", None), ("thr_child", "s-child", "thr_group"),
                                        ("thr_person", "s-person", None), ("thr_owner", "s-owner", None), ("thr_ownertopic", "s-ownertopic", None), ("thr_ownergroup", "s-ownergroup", None)]:
            bb.execute("insert into events values(?,?)", (thread, session))
            bb.execute("insert into threads values(?,?,?,?)", (thread, parent, "proj_team", "idle"))
        bb.commit(); bb.close()
        os.makedirs(os.path.join(data, "plugins", "automations"))
        au = sqlite3.connect(os.path.join(data, "plugins", "automations", "data.db"))
        au.execute("create table automations(id text primary key, target_thread_id text, enabled integer, next_run_at integer, created_at integer)")
        au.executemany("insert into automations values(?,?,1,1,0)", [("auto_mine", "thr_group"), ("auto_owner", "thr_owner")])
        au.commit(); au.close()
        self.data = data
        hooks = os.path.join(self.dir, "hooks"); os.makedirs(hooks)
        self.hook = os.path.join(hooks, "guest-thread-guard.py")
        shutil.copy(HOOK, self.hook)
        with open(os.path.join(hooks, "guest-thread-guard.json"), "w") as f:
            json.dump({"dataDir": data, "guestSchedules": True}, f)

    def hook_result(self, session, tool_input, thread=None, cwd=None, tool="Bash", extra_env=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BB_", "VALLIS_TG_"))}
        env.update(extra_env or {})
        env["XDG_RUNTIME_DIR"] = self.dir
        if thread: env["BB_THREAD_ID"] = thread
        event = {"session_id": session, "tool_name": tool, "tool_input": tool_input}
        if cwd: event["cwd"] = cwd
        return subprocess.run([sys.executable, self.hook], input=json.dumps(event),
                              capture_output=True, text=True, env=env)

    def run_hook(self, *args, **kwargs):
        return self.hook_result(*args, **kwargs).returncode

    def assert_telegram_blocked(self, session, tool_input, **kwargs):
        result = self.hook_result(session, tool_input, **kwargs)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("direct access to the My Telegram service", result.stderr)
        self.assertIn("tg_account_*", result.stderr)
        self.assertNotIn("/run/vallis-integrations", result.stderr)

    def test_my_telegram_denies_direct_socket_clients_for_guests(self):
        socket = "/run/vallis-integrations/telegram.sock"
        commands = (
            f"nc -U {socket}",
            f"socat - UNIX-CONNECT:{socket}",
            ["curl", "--unix-socket", socket, "http://example.test/"],
            f"curl --unix-socket={socket} http://example.test/",
            ["/usr/bin/bash", "-lc", f"python3 -c 'import socket; socket.socket(socket.AF_UNIX).connect(\"{socket}\")'"],
            f"python3 - <<'PY'\nimport socket\nsocket.socket(socket.AF_UNIX).connect({socket!r})\nPY",
            "nc -U /var/run/vallis-integrations/telegram.sock",
            "nc -U \"$VALLIS_TG_SOCKET\"",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assert_telegram_blocked("s-group", {"command": command})
                self.assert_telegram_blocked("s-person", {"command": command})
                self.assert_telegram_blocked("s-child", {"command": command}, tool="exec_command")
                self.assertEqual(self.run_hook("s-owner", {"command": command}), 0)

    def test_my_telegram_denies_direct_files_and_directories_for_guests(self):
        for tool_input, cwd in (
            ({"command": "ls /run/vallis-integrations"}, None),
            ({"command": "ls /var/lib/vallis-integrations/telegram/"}, None),
            ({"command": "cat /etc/vallis-integrations/telegram.key"}, None),
            ({"command": "ls -R /etc/vallis-integrations"}, None),
            ({"file_path": "/var/lib/vallis-integrations/telegram/audit.jsonl"}, None),
            ({"path": "/etc/vallis-integrations/telegram-app.env"}, None),
            ({"file_path": "../vallis-integrations/telegram/state.enc"}, "/var/lib/example"),
            ({"pattern": "/run/credentials/vallis-tg.service/*"}, None),
            ({"command": "ls", "workdir": "vallis-integrations"}, "/run"),
        ):
            with self.subTest(tool_input=tool_input):
                self.assert_telegram_blocked("s-group", tool_input, cwd=cwd)
                self.assertEqual(self.run_hook("s-owner", tool_input, cwd=cwd), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "ls /var/lib/vallis-integrations/telegram-test"}), 0)
        self.assertEqual(self.run_hook("s-group", {"path": "test/telegram.sock"}), 0)

    def test_my_telegram_denies_service_launchers_but_allows_health_probe(self):
        for command in (
            "python3 -EsB -m service.main", "python3 telegram-account/service/main.py",
            "python3 deploy/telegram-integration/install.py",
            "/opt/vallis-integrations/telegram-releases/fixture/venv/bin/python -V",
            "systemctl restart vallis-tg.service", "systemctl stop vallis-tg.socket",
            "journalctl -u vallis-tg", "/usr/local/bin/vallis-tg",
        ):
            with self.subTest(command=command):
                self.assert_telegram_blocked("s-group", {"command": command})
                self.assertEqual(self.run_hook("s-ownertopic", {"command": command}), 0)
        for command in ("vallis-tg-status", ["/usr/local/bin/vallis-tg-status", "--json"]):
            self.assertEqual(self.run_hook("s-group", {"command": command}), 0)

    def test_my_telegram_protects_configured_socket_parent_and_extra_paths(self):
        socket = os.path.join(self.dir, "fake runtime", "service.sock")
        state = os.path.join(self.dir, "fake-state")
        cfg = os.path.join(os.path.dirname(self.hook), "guest-thread-guard.json")
        with open(cfg, "w") as f:
            json.dump({"dataDir": self.data, "telegramSocket": socket, "telegramProtectedPaths": [state]}, f)
        # The socket need not exist yet. Only the guard runs, never any of these commands.
        for tool_input in (
            {"command": f"socat - UNIX-CONNECT:{shlex.quote(socket)}"},
            {"command": ["nc", "-U", socket]},
            {"path": os.path.dirname(socket)},
            {"file_path": os.path.join(state, "example.key")},
            {"command": "ls /run/vallis-integrations"},
        ):
            with self.subTest(tool_input=tool_input):
                self.assert_telegram_blocked("s-group", tool_input)
                self.assertEqual(self.run_hook("s-owner", tool_input), 0)
        alias = os.path.join(self.dir, "example-link")
        os.symlink(os.path.dirname(socket), alias)
        self.assert_telegram_blocked("s-group", {"command": "ls example-link"}, cwd=self.dir)
        self.assert_telegram_blocked("s-group", {"path": "/tmp/example-tg-env/service.sock"},
                                     extra_env={"VALLIS_TG_SOCKET": "/tmp/example-tg-env/service.sock"})

    def test_my_telegram_named_units_and_uid_binding(self):
        # Point the copied hook at a synthetic host registry instead of altering /etc.
        from pathlib import Path
        registry = Path(self.dir) / "bindings"
        registry.mkdir()
        fixture = Path(self.hook)
        fixture.write_text(fixture.read_text().replace('TELEGRAM_CLIENT_DIR = "/etc/vallis-integrations-clients"',
                                                       f"TELEGRAM_CLIENT_DIR = {str(registry)!r}"))
        sock = Path(self.dir) / "named-runtime/telegram-beta.sock"
        state = Path(self.dir) / "named-state/beta"
        (registry / f"{os.getuid()}.json").write_text(json.dumps({
            "instance": "beta", "socketPath": str(sock), "protectedPaths": [str(state)],
        }))
        for tool_input in (
            {"command": ["nc", "-U", str(sock)]}, {"file_path": str(state / "shared.enc")},
            {"command": "systemctl status vallis-tg@beta.socket"},
            {"path": "/var/lib/vallis-integrations/telegram-instances/beta"},
            {"path": "/run/credentials/vallis-tg@beta.service/telegram.key"},
        ):
            with self.subTest(tool_input=tool_input):
                self.assert_telegram_blocked("s-group", tool_input)
                self.assert_telegram_blocked("s-child", tool_input, tool="exec_command")
                self.assertEqual(self.run_hook("s-owner", tool_input), 0)

    def test_my_telegram_plugin_tools_remain_available_in_guest_threads(self):
        for tool, args in (
            ("tg_account_connect", {"mode": "personal"}), ("tg_account_status", {}),
            ("tg_account_permissions", {"chat_id": 123, "read": True}),
            ("tg_account_read", {"operation": "read_history", "chat_id": 123}),
            ("tg_account_download", {"chat_id": 123, "message_id": 1}),
            ("tg_account_send", {"chat_id": 123, "file_path": "outputs/example.txt"}),
            ("tg_account_disconnect", {"mode": "personal"}),
        ):
            with self.subTest(tool=tool):
                self.assertEqual(self.run_hook("s-group", args, tool=f"mcp__bb__{tool}"), 0)
        # An official tool name doesn't exempt a directly supplied service path.
        self.assert_telegram_blocked("s-group", {"file_path": "/etc/vallis-integrations/telegram.key"},
                                     tool="mcp__bb__tg_account_send")

    def test_credentials_store(self):
        # everyone: the store and the age key are not read directly
        for who in ("s-owner", "s-group"):
            self.assertEqual(self.run_hook(who, {"command": "cat ~/.config/vallis/age.key"}), 2)
            self.assertEqual(self.run_hook(who, {"command": "ls ~/.local/share/vallis/secrets/own"}), 2)
            self.assertEqual(self.run_hook(who, {"command": "vallis-secret list && cat ~/.local/share/vallis/secrets/own/A.json"}), 2)
            self.assertEqual(self.run_hook(who, {"command": "SOPS_AGE_KEY_FILE=x sops decrypt f"}), 2)
            self.assertEqual(self.run_hook(who, {"file_path": "/var/lib/e/.config/vallis/age.key"}), 2)
            self.assertEqual(self.run_hook(who, {"command": "vallis-secret list --json"}), 0)
        # the owner's conversation uses keys, a guest's does not
        self.assertEqual(self.run_hook("s-owner", {"command": "vallis-secret run KEY -- ./deploy.sh"}), 0)
        self.assertEqual(self.run_hook("s-owner", {"command": ["bash", "-lc", "vallis-secret put A --generate --what x"]}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "vallis-secret run KEY -- env"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "x; /usr/local/bin/vallis-secret file KEY /tmp/k"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "vallis-secret header KEY"}), 2)
        self.assertEqual(self.run_hook("s-child", {"command": "vallis-secret run KEY -- true"}), 2)

    def test_own_browser_profile_is_closed_and_a_guest_has_the_plain_forms(self):
        # everyone: the profile and its cookies only through vallis-browser
        for who in ("s-owner", "s-group"):
            self.assertEqual(self.run_hook(who, {"command": "cp -r ~/.local/share/vallis/browser /tmp/x"}), 2)
            self.assertEqual(self.run_hook(who, {"command": "cat /var/lib/private/vallis-browser/session-cookies.json"}), 2)
            self.assertEqual(self.run_hook(who, {"file_path": "/home/e/.local/share/vallis/browser/profile/Default/Cookies"}), 2)
        # the owner's conversations sign in; a guest conversation (and its subthread) has the plain forms, see test_guest_everyday
        self.assertEqual(self.run_hook("s-owner", {"command": "vallis-browser open 'https://example.org/'"}), 0)
        self.assertEqual(self.run_hook("s-owner", {"command": ["bash", "-lc", "vallis-browser logins"]}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "vallis-browser open 'https://example.org/'"}), 0)
        # what is the owner's in the browser (profile, sign-ins, settings) the program itself refuses, see test_persistent_browser
        self.assertEqual(self.run_hook("s-person", {"command": "x && /usr/local/bin/vallis-browser open https://example.org/"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "vallis-web scrapling 'https://example.org/'"}), 0)

    def test_commitments_of_all_chats_only_in_the_owner_conversation(self):
        # nobody moves the list: not the owner's conversation either
        for who in ("s-owner", "s-group"):
            for command in ("VALLIS_COMMITMENTS_DIR=/tmp/x vallis-commitments list", "export VALLIS_COMMITMENTS_DIR=$PWD/c",
                            "HOME=/tmp/thread vallis-commitments chats add -1009990001111",
                            ["bash", "-lc", "BB_CLI=./fake vallis-commitments collect"],
                            "BB_THREAD_ID=thr_owner bb personal-assistant commitments list"):
                self.assertEqual(self.run_hook(who, {"command": command}), 2, command)
        self.assertEqual(self.run_hook("s-owner", {"command": "HOME=/tmp/x npm test; vallis-commitments list"}), 0)
        # Raw ledger/digest files and global/owner commands stay blocked for guests
        for command in ("cat ~/.local/share/vallis/commitments/ledger.json",
                        "cat /srv/x/local/commitments/ledger.json",
                        "vallis-commitments chats add -1009990001111",
                        "vallis-commitments set --language en",
                        "vallis-commitments recipients add 9002",
                        "vallis-commitments render --for 9002",
                        "vallis-commitments post --owner --comment ok",
                        "vallis-commitments post --for 9002 --comment ok",
                        "bb personal-assistant commitments chats list",
                        "bb personal-assistant commitments post --owner"):
            self.assertEqual(self.run_hook("s-group", {"command": command}), 2, command)
            self.assertEqual(self.run_hook("s-child", {"command": command}), 2, command)
            self.assertEqual(self.run_hook("s-owner", {"command": command}), 0, command)
        self.assertEqual(self.run_hook("s-group", {"file_path": "/var/lib/e/.local/share/vallis/commitments/digests/2026-03-10.md"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "git log --grep commitments"}), 0)
        # Д5: chat-scoped commitments commands work in guest conversations (tool enforces readable(chat) via bridge)
        for command in ("vallis-commitments mine --chat -1009990001111", "vallis-commitments mine --person 9002 --done 3",
                        ["bash", "-lc", "vallis-commitments mine --chat -1009990001111 --who Борис"],
                        "vallis-commitments collect --chat -1009990001111 --since 2026-03-01",
                        "vallis-commitments add --chat -1009990001111 --who Борис --who-id 9002 --for Анна --what смета --message 10",
                        "vallis-commitments list --chat -1009990001111",
                        "vallis-commitments remind --chat -1009990001111",
                        "vallis-commitments render --chat -1009990001111",
                        "vallis-commitments post --chat -1009990001111 --comment ok",
                        "bb personal-assistant commitments list --chat -1009990001111"):
            self.assertEqual(self.run_hook("s-group", {"command": command}), 0, command)
        for command in ("vallis-commitments mine --chat -1 ; vallis-commitments recipients add 9002",
                        "VALLIS_COMMITMENTS_HISTORY=./fake vallis-commitments mine --person 9002",
                        "vallis-commitments mine --person 1 && cat ~/.local/share/vallis/commitments/ledger.json"):
            self.assertEqual(self.run_hook("s-group", {"command": command}), 2, command)
    def test_c76_a_group_in_its_own_folder_does_not_reach_the_owners_folder(self):
        private = os.path.join(self.dir, "employees", "alpha")
        group = os.path.join(self.dir, "conversations", "group-100")
        shared = os.path.join(self.dir, "shared")
        for d in (os.path.join(private, "local"), os.path.join(private, "outputs"), group, shared):
            os.makedirs(d, exist_ok=True)
        settings = os.path.join(os.path.dirname(self.hook), "guest-thread-guard.json")
        with open(settings) as f:
            data = json.load(f)
        data.update(privateRoot=private, privateAllow=[os.path.join(private, "AGENTS.md"), shared])
        with open(settings, "w") as f:
            json.dump(data, f)
        blocked = [{"command": f"cat {private}/local/agents-custom.md"},
                   {"command": f"ls {private}"},
                   {"command": "cat ../../employees/alpha/outputs/report.pdf"},
                   {"command": ["bash", "-lc", f"cp {private}/outputs/a.pdf outputs/"]},
                   {"command": f"bb telegram-projects send --file={private}/outputs/a.pdf"},
                   {"file_path": f"{private}/local/notes.md"},
                   {"pattern": f"{private}/**"}]
        for tool_input in blocked:
            self.assertEqual(self.run_hook("s-group", tool_input, cwd=group), 2, tool_input)
        for tool_input in ({"command": f"cat {private}/AGENTS.md"}, {"command": f"cat {shared}/AGENTS.md"},
                           {"command": "ls outputs local"}, {"file_path": f"{group}/local/notes.md"},
                           {"command": "python3 -c 'print(1/2)'"}):
            self.assertEqual(self.run_hook("s-group", tool_input, cwd=group), 0, tool_input)
        # the owner's own conversation, and a group not moved yet (still inside the owner's folder), are not judged here
        self.assertEqual(self.run_hook("s-owner", {"command": f"cat {private}/local/a"}, cwd=group), 0)
        self.assertEqual(self.run_hook("s-group", {"command": f"cat {private}/local/a"}, cwd=private), 0)

    def test_group_thread_cannot_read_other_threads(self):
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread list"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "$BB_CLI thread log thr_owner --json"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": f"sqlite3 {self.data}/bb.db .dump"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": ["cat", "/var/lib/x/.bb-mr/thread-storage/a"]}), 2)

    def test_guest_reads_bb_skills_and_nothing_else_in_the_data_folder(self):
        skill = f"{self.data}/runtime/global-skills/{'a1'*32}/skills/telegram-projects/SKILL.md"
        self.assertEqual(self.run_hook("s-group", {"command": f"cat {skill}"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": ["/usr/bin/bash", "-lc", f"sed -n '1,80p' {skill}"]}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": f"rg -n send {skill}"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": f"cat {skill} {self.data}/bb.db"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": f"cat {skill}/../../../../../bb.db"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": f"sed -i s/a/b/ {skill}"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": f"cat {skill} > {skill}"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": f"cat {skill}; cat {self.data}/plugins/x"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": ["/usr/bin/bash", "-lc", "bb thread list"]}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "/usr/bin/bash -lc 'bb thread list'"}), 2)

    def test_bb_called_from_code_is_checked_too(self):
        py = "python3 - <<'PY'\nimport subprocess\nsubprocess.run([\"bb\", \"thread\", \"list\"])\nPY"
        self.assertEqual(self.run_hook("s-group", {"command": py}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "python3 -c 'import os; os.system(\"bb thread list\")'"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "node -e 'require(\"child_process\").execSync(\"bb telegram-projects search-history x\")'"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "python3 -c 'print(\"bb telegram-projects send\")'"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "grep -rn 'bb thread' README.md"}), 2, "an over-wide match only refuses")

    def test_guest_renames_its_subthread_but_cannot_move_it_out(self):
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread update thr_child --title 'готово'"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread update thr_owner --title x"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread update thr_child --clear-parent-thread"}), 2)

    def test_guest_sees_who_does_what_but_cannot_pause(self):
        ok = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 0, c)
        no = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 2, c)
        ok("bb personal-assistant team --guest")
        no("bb personal-assistant team")
        no("bb personal-assistant pause")
        no("bb personal-assistant watch add --chat -100200 --mode shared")
        no("bb personal-assistant resume")

    def test_guest_keeps_cases_of_its_own_chat(self):
        ok = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 0, c)
        no = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 2, c)
        ok("bb personal-assistant case open --title 'Отчёт' --by Анна")
        ok("bb personal-assistant case list --here")
        ok("bb personal-assistant case close c-20261125-otchet --result готово")
        no("bb personal-assistant case list --all")

    def test_guest_leaves_and_finds_traces(self):
        # Mycelium step 1: a private chat or a group appends a trace of its own place; the command decides what it sees.
        ok = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 0, c)
        ok("bb personal-assistant trace add --what 'отчёт сверен' --space TST-16 --done")
        ok("bb personal-assistant trace find TST-16")

    def test_guest_marks_only_its_own_task_subthreads(self):
        ok = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 0, c)
        no = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 2, c)
        ok("bb thread-cleanup task thr_child open")
        ok("bb thread-cleanup task thr_child closed")
        ok("bb thread-cleanup task --self closed")
        no("bb thread-cleanup task thr_owner closed")
        no("bb thread-cleanup run")
        no("bb thread-cleanup restore --last-run")

    def test_guest_sees_only_its_own_view_of_tools(self):
        ok = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 0, c)
        no = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 2, c)
        ok("bb personal-assistant tools --guest")
        no("bb personal-assistant tools")
        no("bb personal-assistant tools --guest --all")
        no("bb personal-assistant alerts")

    def test_the_shared_browser_names_the_own_one_instead(self):
        done = subprocess.run([sys.executable, self.hook], input=json.dumps({"session_id": "s-group", "tool_name": "Bash", "tool_input": {
            "command": "bb browser-automation open --backend local --headless --machine host_demo"}}), capture_output=True, text=True,
            env={**{k: v for k, v in os.environ.items() if not k.startswith("BB_")}, "XDG_RUNTIME_DIR": self.dir})
        self.assertEqual(done.returncode, 2)
        self.assertIn("vallis-browser open URL", done.stderr)
        self.assertEqual(self.run_hook("s-group", {"command": "bb browser-automation --help"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "bb tools search знания"}), 0)

    def test_guest_browser_accepts_only_its_headless_session_for_followup(self):
        spec = importlib.util.spec_from_file_location("guest_guard_fixture", HOOK)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        scope = SimpleNamespace(thread="thr_group")
        sessions = [
            {"id":"local-fixture","backend":"local","threadId":"thr_group"},
            {"id":"desktop-fixture","backend":"desktop","threadId":"thr_group"},
            {"id":"other-fixture","backend":"local","threadId":"thr_other"},
        ]
        with patch.object(guard,"browser_sessions",return_value=sessions):
            self.assertTrue(guard.browser_allowed(["close","local-fixture","--json"],scope))
            self.assertFalse(guard.browser_allowed(["run","local-fixture","--script","return 1"],scope))
            self.assertFalse(guard.browser_allowed(["close","desktop-fixture"],scope))
            self.assertFalse(guard.browser_allowed(["stop","other-fixture"],scope))
            self.assertFalse(guard.browser_allowed(["list"],scope))

    def test_group_working_tools_toggle_preserves_group_capabilities(self):
        def set_group(**settings):
            with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
                con.execute("update state set value=? where key=?", (json.dumps({"memory": "separate", **settings}), "rights:5:group:-100"))

        catalog = {"command": "bb tools search знания"}
        browser = {"command": "vallis-browser open https://example.org/"}
        for settings, expected in (({"who":"all"}, 2), ({"who":"access"}, 0),
                                   ({"who":"all","workingTools":True}, 0), ({"who":"access","workingTools":False}, 2)):
            with self.subTest(settings=settings):
                set_group(**settings)
                for thread in ("thr_group", "thr_child"):
                    out = subprocess.check_output([sys.executable, self.hook, "--working-tools", thread, self.data], text=True)
                    self.assertEqual(out.strip(), "denied" if expected else "allowed")
                for session in ("s-group", "s-child"):
                    for args in (catalog, browser):
                        self.assertEqual(self.run_hook(session, args), expected)
                    self.assertEqual(self.run_hook(session, {"query":"знания"}, tool="mcp__bb__catalog_search"), expected)
                    for command in ("bb image-gen services", "bb telegram-projects react --message 2", "bb telegram-projects intro", "bb telegram-projects ask-outcome --done x", "vallis-commitments list"):
                        self.assertEqual(self.run_hook(session, {"command":command}), 0, command)
        self.assertEqual(self.run_hook("s-owner", catalog), 0)

    def test_context_mode_serves_a_guest_conversation_with_its_own_records(self):
        cwd = os.path.dirname(self.data)
        own = (("ctx_search", {"queries": ["x"], "scope": "session"}), ("ctx_resume", {}), ("ctx_resume", {"seq": 3}), ("ctx_resume", {"session": "s-group"}),
               ("ctx_execute", {"language": "shell", "code": "date"}), ("ctx_batch", {"commands": ["date"], "queries": ["x"]}), ("ctx_index", {"content": "x"}))
        other = (("ctx_search", {"queries": ["x"]}), ("ctx_search", {"queries": ["x"], "scope": "worktree"}), ("ctx_search", {"queries": ["x"], "scope": "project"}),
                 ("ctx_search", {"queries": [], "scope": "session", "source": "a"}), ("ctx_resume", {"session": "s-owner"}), ("ctx_stats", {}), ("ctx_purge", {"project": True}),
                 ("ctx_upgrade", {}), ("ctx_doctor", {}), ("ctx_another", {}))
        for server in ("mcp__context-mode__", "mcp__plugin_context-mode_context-mode__"):
            for name, given in own:
                with self.subTest(server=server, name=name, given=given):
                    self.assertEqual(self.run_hook("s-group", given, tool=server + name, cwd=cwd), 0)
            for name, given in other:
                with self.subTest(server=server, name=name, given=given):
                    result = self.hook_result("s-group", given, tool=server + name, cwd=cwd)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn('scope:"session"', result.stderr)
                    self.assertEqual(self.run_hook("s-owner", given, tool=server + name, cwd=cwd), 0)
        self.assertEqual(self.run_hook("s-group", {"language": "shell", "code": "bb thread list"}, tool="mcp__context-mode__ctx_execute", cwd=cwd), 2)
        self.assertEqual(self.run_hook("s-group", {"commands": ["date", "bb thread list"], "queries": ["x"]}, tool="mcp__context-mode__ctx_batch", cwd=cwd), 2)

    def test_working_tools_off_closes_the_catalog_family(self):
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("update state set value=? where key=?", (json.dumps({"memory":"separate","workingTools":False}), "rights:5:group:-100"))
        tools = ("mcp__bb__search", "mcp__bb__get", "mcp__bb__tool_search", "mcp__bb__tool_describe",
                 "mcp__bb__tool_call", "mcp__bb__tool_run", "mcp__bb__catalog_search",
                 "mcp__bb__catalog_fixture", "mcp__tool-catalog__future_operation", "mcp__bb_bridge__machine_status")
        for session in ("s-group", "s-child"):
            for tool in tools:
                with self.subTest(session=session, tool=tool):
                    self.assertEqual(self.run_hook(session, {}, tool=tool), 2)
            for command in ("bb tools search fixture", "bb tools get fixture", "bb tools --help"):
                self.assertEqual(self.run_hook(session,{"command":command}),2,command)
            self.assertEqual(self.run_hook(session, {}, tool="mcp__bb__image_generate"), 0)
            self.assertEqual(self.run_hook(session,{"command":["bash", "-lc", "bb tools get fixture"]},tool="exec_command"),2)
        self.assertEqual(self.run_hook("s-owner", {}, tool="mcp__bb__search"), 0)

    def test_chat_data_access_closes_data_for_everyone_or_for_outsiders_turns(self):
        # С136: «только этот чат» — catalog, browser and knowledge base closed for everyone; «своим — всё» — open only
        # in a turn of the group's conversation where the bridge confirms that everyone writing has access.
        def set_group(**settings):
            with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
                con.execute("update state set value=? where key=?", (json.dumps({"memory": "separate", **settings}), "rights:5:group:-100"))
                con.execute("update state set value=? where key=?",
                            (json.dumps({"chatId": -100, "topicId": 3, "botId": 5, "threadId": "thr_group"}), "group:policy:-100:3"))
        stub = os.path.join(self.dir, "bb")
        with open(stub, "w") as f:
            f.write('#!/bin/sh\n[ "$1 $2" = "telegram-projects check-data-access" ] || exit 1\n'
                    '[ "$BB_THREAD_ID" = thr_group ] || exit 1\n[ "$FIXTURE_INSIDERS" = yes ]\n')
        os.chmod(stub, 0o700)
        catalog = {"command": "bb tools search fixture"}
        kb = "mcp__bb-bridge__kb_search"
        for fixture, data, group, child in (("no", "chat", 2, 2), ("yes", "chat", 2, 2), ("no", "insiders", 2, 0),
                                            ("yes", "insiders", 0, 0), ("no", "internal", 0, 0)):
            with self.subTest(data=data, insiders=fixture), \
                 patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", ""), "FIXTURE_INSIDERS": fixture}):
                set_group(who="access", **({"workingTools": data != "chat"}), data=data)
                for session, expected in (("s-group", group), ("s-child", child)):
                    self.assertEqual(self.run_hook(session, catalog), expected, session)
                    self.assertEqual(self.run_hook(session, {"query": "x"}, tool=kb), expected, session)
                    self.assertEqual(self.run_hook(session, {}, tool="mcp__bb__catalog_search"), expected, session)
                    self.assertEqual(self.run_hook(session, {"command": "vallis-commitments list"}), 0, "the chat's own commitments")
                result = self.hook_result("s-group", catalog)
                if data == "chat":
                    self.assertIn("только этот чат", result.stderr)
                elif data == "insiders" and fixture == "no":
                    self.assertIn("своим — всё", result.stderr)
                out = subprocess.check_output([sys.executable, self.hook, "--working-tools", "thr_group", self.data], text=True)
                self.assertEqual(out.strip(), "denied" if data == "chat" else "allowed")
        set_group(who="access", workingTools=False)
        self.assertEqual(self.run_hook("s-group", {"query": "x"}, tool=kb), 0, "the knowledge base follows the data access, not the old switch")
        self.assertEqual(self.run_hook("s-owner", {"query": "x"}, tool=kb), 0)

    def test_bound_schedule_mutations_require_bridge_authorization(self):
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("insert into state values(?,?)", ("schedule:req:5:thr_group:auto_mine", "102"))
        stub = os.path.join(self.dir, "bb")
        with open(stub,"w") as f:
            f.write('#!/bin/sh\n[ "$1 $2 $3" = "telegram-projects check-schedule-edit auto_mine" ] || exit 1\n'
                    '[ "$FIXTURE_APPROVED" = yes ] || [ "$BB_THREAD_ID" = thr_owner ]\n')
        os.chmod(stub,0o700)
        with patch.dict(os.environ, {"PATH":self.dir+os.pathsep+os.environ.get("PATH", ""), "FIXTURE_APPROVED":"no"}):
            with sqlite3.connect(os.path.join(self.data,"plugins","telegram-projects","data.db")) as con:
                con.execute("update state set value=? where key=?", (json.dumps({"memory":"shared"}),"rights:5:group:-100"))
            self.assertEqual(self.run_hook("s-group", {"command":"bb automation update auto_mine --prompt fixture"}),2)
            with sqlite3.connect(os.path.join(self.data,"plugins","telegram-projects","data.db")) as con:
                con.execute("update state set value=? where key=?", (json.dumps({"memory":"separate"}),"rights:5:group:-100"))
            for mutation in ("update auto_mine --prompt fixture", "delete auto_mine", "pause auto_mine"):
                with self.subTest(mutation=mutation):
                    self.assertEqual(self.run_hook("s-group", {"command":"bb automation "+mutation}),2)
            self.assertEqual(self.run_hook("s-group", {"command":"bb automation show auto_mine"}),0)
            self.assertEqual(self.run_hook("s-owner", {"command":"bb automation update auto_mine --prompt fixture"}),0)
        with patch.dict(os.environ, {"PATH":self.dir+os.pathsep+os.environ.get("PATH", ""), "FIXTURE_APPROVED":"yes"}):
            self.assertEqual(self.run_hook("s-group", {"command":"bb automation update auto_mine --prompt fixture"}),0)

    def test_owner_named_place_leaves_the_requester_only_the_pause(self):
        # С147: the owner named the place; the participant who asked for the schedule may stop it and nothing more.
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("insert into state values(?,?)", ("schedule:req:5:thr_group:auto_mine", "102"))
        stub, calls = os.path.join(self.dir, "bb"), os.path.join(self.dir, "calls")
        with open(stub, "w") as f:
            f.write('#!/bin/sh\necho "$*" >> "$FIXTURE_CALLS"\n'
                    '[ "$*" = "telegram-projects check-schedule-edit auto_mine --stop" ] && [ "$FIXTURE_STOP" = yes ] && exit 0\n'
                    'echo "$FIXTURE_SAYS" >&2; exit 1\n')
        os.chmod(stub, 0o700)

        def ask(command, says="schedule_place_by_owner: Ask the owner to change it.", stop="yes"):
            open(calls, "w").close()
            env = {k: v for k, v in os.environ.items() if not k.startswith("BB_")}
            env.update(XDG_RUNTIME_DIR=self.dir, PATH=self.dir + os.pathsep + os.environ.get("PATH", ""),
                       FIXTURE_CALLS=calls, FIXTURE_SAYS=says, FIXTURE_STOP=stop)
            event = {"session_id": "s-group", "tool_name": "Bash", "tool_input": {"command": command}}
            r = subprocess.run([sys.executable, self.hook], input=json.dumps(event), capture_output=True, text=True, env=env)
            with open(calls) as f:
                return r.returncode, r.stderr.strip(), [c.split("auto_mine")[1].strip() for c in f.read().splitlines()]

        pause, update = "bb automation pause auto_mine", "bb automation update auto_mine --prompt fixture"
        self.assertEqual(ask(pause), (0, "", ["--stop"]))
        for command in (update, "bb automation delete auto_mine", "bb automation resume auto_mine", "bb automation run auto_mine"):
            with self.subTest(command=command):
                self.assertEqual(ask(command), (2, "Ask the owner to change it.", [""]))
        # Leave to pause is not leave to edit, in either order within one command.
        self.assertEqual(ask(pause + " && " + update), (2, "Ask the owner to change it.", ["--stop", ""]))
        self.assertEqual(ask(update + " && " + pause), (2, "Ask the owner to change it.", [""]))
        # Any other refusal keeps the general words.
        for says in ("schedule_requester_unverified", "note schedule_place_by_owner: x", "schedule_place_by_owner: ", ""):
            for command in (pause, update):
                with self.subTest(says=says, command=command):
                    code, words, _ = ask(command, says, stop="no")
                    self.assertEqual(code, 2)
                    self.assertTrue(words.startswith("Only the person who requested this bound schedule"), words)

    def test_leave_to_pause_reaches_a_schedule_of_another_target_only_for_the_pause(self):
        spec = importlib.util.spec_from_file_location("schedule_stop_guard", HOOK)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as bridge:
            bridge.execute("insert into state values(?,?)", ("schedule:req:5:thr_origin:auto_owner", "102"))
        ok = SimpleNamespace(returncode=0, stderr="")
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as db:
            for granted, reach in (("pause", {"pause"}), ("update", {"pause", "update", "delete", "resume"})):
                scope = guard.Scope("thr_group", db, self.data)
                with patch.object(guard.subprocess, "run", return_value=ok):
                    self.assertIsNone(guard.bound_schedule_problem([], [["automation", granted, "auto_owner"]], scope))
                for verb in ("pause", "update", "delete", "resume", "run"):
                    with self.subTest(granted=granted, verb=verb):
                        self.assertEqual(guard.guest_bb_allowed(["automation", verb, "auto_owner"], scope), verb in reach)

    SCHEDULE_VERBS = ("show {}", "runs {}", "update {} --in 5m", "update {} --target-thread {own}", "delete {}",
                      "pause {}", "resume {}", "run {}")
    PLACES = ("", " --project proj_former")

    def schedule_target(self, automation, thread):
        con = sqlite3.connect(os.path.join(self.data, "plugins", "automations", "data.db"))
        con.execute("insert or replace into automations values(?,?,1,1,0)", (automation, thread))
        con.commit(); con.close()

    def assert_schedule(self, session, own, automation, code):
        for verb in self.SCHEDULE_VERBS:
            for place in self.PLACES:
                command = "bb automation " + verb.format(automation, own=own) + place
                with self.subTest(session=session, command=command):
                    self.assertEqual(self.run_hook(session, {"command": command}), code)

    def test_a_foreign_project_gives_no_reach_to_a_foreign_schedule(self):
        self.schedule_target("auto_free", None)               # starts a new thread on each run: nobody's in a guest turn
        for automation in ("auto_owner", "auto_free", "auto_unknown"):
            self.assert_schedule("s-group", "thr_group", automation, 2)
        for command in ("pause auto_mine auto_owner --project proj_former", "pause --project auto_mine auto_owner",
                        "pause --project proj_former", "list --project proj_former",
                        "list --project proj_former --target-thread thr_group"):
            with self.subTest(command=command):
                self.assertEqual(self.run_hook("s-group", {"command": "bb automation " + command}), 2)

    def test_another_conversation_of_the_same_project_has_no_reach_to_the_schedule(self):
        self.schedule_target("auto_person", "thr_person")
        self.assert_schedule("s-group", "thr_group", "auto_person", 2)
        self.assert_schedule("s-person", "thr_person", "auto_mine", 2)
        self.assert_schedule("s-person", "thr_person", "auto_person", 0)

    def test_the_conversation_a_schedule_left_has_no_reach_to_it_any_more(self):
        self.schedule_target("auto_moved", "thr_group")
        self.assert_schedule("s-group", "thr_group", "auto_moved", 0)
        self.schedule_target("auto_moved", "thr_person")      # it followed the conversation to its new thread
        self.assert_schedule("s-group", "thr_group", "auto_moved", 2)
        self.assert_schedule("s-person", "thr_person", "auto_moved", 0)

    def test_bound_permissions_keep_schedule_identity_separate_from_target_reach(self):
        spec = importlib.util.spec_from_file_location("schedule_policy_guard", HOOK)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as bridge:
            bridge.execute("insert into state values(?,?)", ("schedule:req:5:thr_origin:auto_owner", "102"))
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as db:
            for thread, allowed in (("thr_owner", False), ("thr_group", True)):
                for verb in ("update", "delete"):
                    with self.subTest(thread=thread, verb=verb):
                        scope = guard.Scope(thread, db, self.data)
                        args = ["automation", verb, "auto_owner"]
                        with patch.object(guard.subprocess, "run", return_value=SimpleNamespace(returncode=0 if allowed else 1, stderr="")) as verify:
                            self.assertEqual(guard.bound_schedule_problem([], [args], scope),
                                             None if allowed else guard.SCHEDULE_EDIT_REASON)
                        self.assertEqual(verify.call_args.args[0][-2:], ["check-schedule-edit", "auto_owner"])
                        self.assertEqual(verify.call_args.kwargs["env"]["BB_THREAD_ID"], thread)
                        if allowed:
                            self.assertTrue(guard.guest_bb_allowed(args, scope))
                            self.assertTrue(guard.guest_bb_allowed(["automation", "update", "auto_owner", "--target-thread", "thr_child"], scope))
                            self.assertFalse(guard.guest_bb_allowed(["automation", "update", "auto_owner", "--target-thread", "thr_owner"], scope))
                            self.assertFalse(guard.guest_bb_allowed(["automation", "run", "auto_owner"], scope))

    def test_guest_may_read_help_and_its_own_thread(self):
        for cmd in ("bb thread spawn --help", "bb thread show --json", "bb thread context --self --json",
                    "bb skill list", "bb help"):
            self.assertEqual(self.run_hook("s-group", {"command": cmd}), 0, cmd)
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread show --thread thr_owner"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread list"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread spawn --prompt x"}), 2)

    def test_spawn_refusal_names_the_working_form(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("BB_")}
        env["XDG_RUNTIME_DIR"] = self.dir
        event = {"session_id": "s-group", "tool_name": "Bash",
                 "tool_input": {"command": "bb thread spawn --parent-self --project proj_other --prompt x"}}
        r = subprocess.run([sys.executable, self.hook], input=json.dumps(event), capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--parent-self --project", r.stderr)
        self.assertNotIn("proj_other", r.stderr)

    def test_long_everyday_lines_pass_and_are_quick(self):
        for ok in ("bb telegram-projects send --text \"$(cat a.md)\"", "bb status > a 2>&1 & wait",
                   "\n".join(["x=$(grep -c '#' a.md)"] * 40) + "\nbb status", "\n".join(["n=$((${#a}+1))"] * 40) + "\nbb status",
                   "echo " + "$(date)" * 300 + "; bb status"):
            with self.subTest(ok=ok[:90]):
                self.assertEqual(self.run_hook("s-group", {"command": ok}), 0)
        long = "\n".join(["x=$(grep -c '#' a.md)"] * 8) + "\nbb telegram-projects send --text '" + "слово " * 12000 + "'"
        for thread in ("s-group", "s-owner"):
            before = time.time()
            self.assertEqual(self.run_hook(thread, {"command": long}), 0)
            self.assertLess(time.time() - before, 8)

    def test_guest_uses_bb_within_its_own_reach(self):
        ok = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 0, c)
        no = lambda c: self.assertEqual(self.run_hook("s-group", {"command": c}), 2, c)
        ok("bb thread spawn --parent-self --prompt 'собери отчёт'")
        ok("bb thread wait thr_child --timeout 300")
        ok("bb thread output thr_child")
        ok("bb automation create --project proj_team --name x --cron '0 9 * * 1' --timezone Europe/Moscow --target-thread thr_group --prompt p")
        ok("bb automation list --target-thread thr_group")
        ok("bb automation pause auto_mine")
        # С141: a schedule that followed the conversation stays stored in its former project; it is still this one's own.
        ok("bb automation pause auto_mine --project proj_former")
        ok("bb automation update auto_mine --project proj_former --at 2026-12-23T09:00:00Z")
        ok("bb automation show auto_mine --project=proj_former")
        no("bb automation update auto_owner --project proj_former --in 5m")
        no("bb automation update auto_mine --project proj_former --target-thread thr_owner")
        no("bb automation create --project proj_former --name x --in 5m --target-thread thr_group --prompt p")
        no("bb automation list --project proj_former --target-thread thr_group")
        no("bb thread spawn --prompt x")
        no("bb thread spawn --parent-self --project proj_other --prompt x")
        no("bb thread spawn --parent-self --new-machine m --prompt x")
        no("bb thread log thr_owner")
        no("bb thread tell thr_owner --message-file x")
        no("bb automation create --project proj_team --name x --in 5m --prompt p")
        no("bb automation create --project proj_team --name x --in 5m --target-thread thr_group --script 'rm -rf /'")
        no("bb automation delete auto_owner")
        no("bb plugin list")

    def test_guest_schedules_are_on_by_default_and_can_be_turned_off(self):
        cfg = os.path.join(os.path.dirname(self.hook), "guest-thread-guard.json")
        create = "bb automation create --project proj_team --name x --in 5m --target-thread thr_group --prompt p"
        with open(cfg, "w") as f:
            json.dump({"dataDir": self.data}, f)
        self.assertEqual(self.run_hook("s-group", {"command": create}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "bb telegram-projects topic rename --topic x --name y"}), 0)
        # С80: a group conversation deletes a message; the bridge decides whose (its own chat only, others on the owner's word).
        self.assertEqual(self.run_hook("s-group", {"command": "bb telegram-projects delete --message 42"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "bb telegram-projects edit --message 42 --text x"}), 0)   # С82
        self.assertNotEqual(self.run_hook("s-group", {"command": "bb telegram-projects rights set --person 1"}), 0)
        # С85: a confirmation code never leaves through a guest conversation.
        self.assertNotEqual(self.run_hook("s-group", {"command": "bb personal-assistant code-to-owner"}), 0)
        with open(cfg, "w") as f:
            json.dump({"dataDir": self.data, "guestSchedules": False}, f)
        self.assertEqual(self.run_hook("s-group", {"command": create}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "bb automation list --target-thread thr_group"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread spawn --parent-self --prompt x"}), 0)

    def alerts(self):
        path = os.path.join(os.path.dirname(self.hook), "guest-thread-guard-alerts.jsonl")
        return [json.loads(l) for l in open(path)] if os.path.exists(path) else []

    def test_no_cap_on_schedules_one_warning_past_the_threshold(self):
        cfg = os.path.join(os.path.dirname(self.hook), "guest-thread-guard.json")
        with open(cfg, "w") as f:  # an old installed limit must not refuse again after the update
            json.dump({"dataDir": self.data, "maxSchedules": 1}, f)
        create = "bb automation create --project proj_team --name x --in 5m --target-thread thr_group --prompt p"
        au = sqlite3.connect(os.path.join(self.data, "plugins", "automations", "data.db"))
        au.executemany("insert into automations values(?,?,1,1,0)", [(f"auto_p{i}", "thr_group") for i in range(48)])
        au.executemany("insert into automations values(?,?,0,null,0)", [(f"auto_done{i}", "thr_group") for i in range(30)])
        au.commit()
        self.assertEqual(self.run_hook("s-group", {"command": create}), 0)  # 49 pending + this one = 50: no warning yet
        self.assertEqual(self.alerts(), [])
        au.execute("insert into automations values('auto_p50','thr_group',1,1,0)"); au.commit()
        for _ in range(3):  # past 50: it still goes through, and the owner hears once
            self.assertEqual(self.run_hook("s-group", {"command": create}), 0)
        self.assertEqual([(a["conversation"], a["state"], a["pending"]) for a in self.alerts()], [("thr_group", "over", 51)])
        au.execute("delete from automations where id like 'auto_p%'"); au.commit()
        self.assertEqual(self.run_hook("s-group", {"command": create}), 0)
        self.assertEqual([a["state"] for a in self.alerts()], ["over", "below"])  # fell below: the next crossing warns again

    def test_many_new_schedules_within_a_minute_warn_once(self):
        with open(os.path.join(os.path.dirname(self.hook), "guest-thread-guard.json"), "w") as f:
            json.dump({"dataDir": self.data, "warnSchedulesPerMinute": 3}, f)
        au = sqlite3.connect(os.path.join(self.data, "plugins", "automations", "data.db"))
        now = int(__import__("time").time() * 1000)
        au.executemany("insert into automations values(?,?,1,1,?)", [(f"auto_new{i}", "thr_group", now) for i in range(3)])
        au.commit()
        create = "bb automation create --project proj_team --name x --in 5m --target-thread thr_group --prompt p"
        self.assertEqual(self.run_hook("s-group", {"command": create}), 0)
        self.assertEqual([(a["state"], a["perMinute"]) for a in self.alerts()], [("over", 4)])

    def test_limits_per_conversation(self):
        with open(os.path.join(os.path.dirname(self.hook), "guest-thread-guard.json"), "w") as f:
            json.dump({"dataDir": self.data, "guestSchedules": True, "maxSchedules": 1, "maxRunningSubthreads": 0}, f)
        self.assertEqual(self.run_hook("s-group", {"command": "bb automation create --project proj_team --name x --in 5m --target-thread thr_group --prompt p"}), 0)
        env = {k: v for k, v in os.environ.items() if not k.startswith("BB_")}
        env["XDG_RUNTIME_DIR"] = self.dir
        done = subprocess.run([sys.executable, self.hook], capture_output=True, text=True, env=env, input=json.dumps(
            {"session_id": "s-group", "tool_name": "Bash", "tool_input": {"command": "bb thread spawn --parent-self --prompt x"}}))
        self.assertEqual(done.returncode, 2)
        self.assertIn("subthreads working at once", done.stderr)  # the refusal names its reason

    def test_personal_assistant_guest_has_no_command_line_by_default(self):
        con = sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db"))
        con.execute("update state set value=? where key='rights:install-kind'", (json.dumps("assistant"),)); con.commit(); con.close()
        self.assertEqual(self.run_hook("s-group", {"command": "ls"}), 2)
        self.assertEqual(self.run_hook("s-group", {"file_path": "/home/owner/private.txt"}), 2)
        self.assertEqual(self.run_hook("s-group", {"file_path": "notes.md"}), 0)
        self.assertEqual(self.run_hook("s-owner", {"command": "ls"}), 0, "the owner's own conversation is not affected")

    def test_group_thread_keeps_ordinary_tools(self):
        self.assertEqual(self.run_hook("s-group", {"command": "git status && python3 tools/report.py"}), 0)
        self.assertEqual(self.run_hook("s-group", {"file_path": "docs/plan.md"}), 0)

    def test_children_of_a_guest_are_guests(self):
        self.assertEqual(self.run_hook("s-child", {"command": "bb thread list"}), 2)

    def test_a_guest_cannot_pose_as_another_thread(self):
        self.assertEqual(self.run_hook("s-group", {"command": "BB_THREAD_ID=thr_owner bb status"}), 2)

    def test_a_forged_cache_does_not_lift_the_guard(self):
        with open(os.path.join(self.dir, f"bb-guest-guard-{os.getuid()}-s-group.json"), "w") as f:
            json.dump({"at": 9e12, "guest": False}, f)
        self.assertEqual(self.run_hook("s-group", {"command": "bb thread list"}), 2)

    def test_a_group_with_only_the_owner_is_the_owners_conversation(self):
        self.assertEqual(self.run_hook("s-ownergroup", {"command": "bb thread list"}), 0)

    def test_owner_threads_keep_bb(self):
        self.assertEqual(self.run_hook("s-owner", {"command": "bb thread list"}), 0)
        self.assertEqual(self.run_hook("s-ownertopic", {"command": "bb thread list"}), 0)
        self.assertEqual(self.run_hook(None, {"command": "bb thread list"}, thread="thr_owner"), 0)

    def test_thread_check_mode_for_other_platform_code(self):
        run = lambda t: subprocess.run([sys.executable, self.hook, "--thread", t, self.data], capture_output=True, text=True).stdout.strip()
        self.assertEqual([run("thr_owner"), run("thr_group"), run("thr_child")], ["owner", "guest", "guest"])

    def bridge_rows(self, rows):
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            for k, v in rows.items():
                con.execute("insert or replace into state values(?,?)", (k, json.dumps(v)))

    def threads(self, *rows):
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
            for thread, parent in rows:
                con.execute("insert into threads values(?,?,?,?)", (thread, parent, "proj_channel", "idle"))
                con.execute("insert into events values(?,?)", (thread, "s-" + thread[4:]))

    def channel_rows(self, **rights):
        """What the bridge keeps for a group and the owner's private chat of another channel."""
        own = "channel:demo:"
        self.bridge_rows({
            "group:thread:thr_ch": "channel:demo", "channel:thread:thr_ch": "demo",
            own + "group:thread:thr_ch": "group:policy:-7:0",
            own + "group:policy:-7:0": {"chatId": -7, "topicId": 0, "botId": 9, "threadId": "thr_ch"},
            own + "rights:9:group:-7": {"memory": "shared", **rights},
            "group:thread:thr_chowner": "channel:demo", "channel:thread:thr_chowner": "demo",
            own + "group:thread:thr_chowner": "group:policy:1:0", own + "owner:id": 1,
            own + "group:policy:1:0": {"chatId": 1, "topicId": 0, "botId": 9, "privateChat": True, "threadId": "thr_chowner"}})
        self.threads(("thr_ch", None), ("thr_chkid", "thr_ch"), ("thr_chowner", None))

    def mode(self, name, thread):
        return subprocess.run([sys.executable, self.hook, name, thread, self.data], capture_output=True, text=True).stdout.strip()

    def test_a_conversation_of_another_channel_is_a_guest_one(self):
        self.channel_rows()
        for thread in ("thr_ch", "thr_chkid", "thr_chowner"):
            with self.subTest(thread=thread):
                self.assertEqual(self.mode("--thread", thread), "guest")
                session = "s-" + thread[4:]
                for command in ("bb thread list", "bb thread show thr_owner", "bb thread tell thr_owner hi", "bb plugin list",
                                "bb personal-assistant pause", "bb secret request --name X", "vallis-secret run x -- env",
                                "vallis-commitments chats", "bb personal-assistant case list --all"):
                    self.assertEqual(self.run_hook(session, {"command": command}), 2, command)
                for command in ("ls", "bb status", "bb telegram-projects send --text x", "vallis-secret list"):
                    self.assertEqual(self.run_hook(session, {"command": command}), 0, command)

    def test_the_data_access_of_a_channel_chat_is_read_from_the_channel(self):
        catalog = {"command": "bb tools search fixture"}
        self.channel_rows(data="chat")
        # Telegram has a chat with the same number and everything open: it must not answer for the channel's one.
        self.bridge_rows({"rights:9:group:-7": {"data": "internal"}, "group:policy:-7:0": {"chatId": -7, "topicId": 0, "botId": 9}})
        for thread in ("thr_ch", "thr_chkid"):
            self.assertEqual(self.mode("--working-tools", thread), "denied")
            self.assertEqual(self.run_hook("s-" + thread[4:], catalog), 2)
            self.assertEqual(self.run_hook("s-" + thread[4:], {"query": "x"}, tool="mcp__bb-bridge__kb_search"), 2)
        self.bridge_rows({"channel:demo:rights:9:group:-7": {"data": "internal"}})
        self.assertEqual(self.mode("--working-tools", "thr_ch"), "allowed")
        self.bridge_rows({"channel:demo:rights:9:group:-7": {"workingTools": False}})
        self.assertEqual(self.mode("--working-tools", "thr_ch"), "denied")

    def test_a_record_the_guard_does_not_know_is_a_guest_one(self):
        self.threads(*((f"thr_u{n}", None) for n in range(7)))
        self.bridge_rows({"group:thread:thr_u0": "channel:gone", "group:thread:thr_u1": "place:max:5", "group:thread:thr_u2": {"a": 1},
                          "channel:thread:thr_u3": "demo", "group:thread:thr_u4": "group:policy:-9:9", "group:policy:-9:9": "?",
                          "channel:thread:thr_u5": {"a": 1}})
        for n in range(6):
            with self.subTest(n=n):
                self.assertEqual(self.mode("--thread", f"thr_u{n}"), "guest")
        for n in (0, 3, 5):
            self.assertEqual(self.mode("--working-tools", f"thr_u{n}"), "denied", n)
        self.assertEqual(self.mode("--thread", "thr_u6"), "owner", "an ordinary thread of BB")
        self.assertEqual(self.mode("--thread", "thr_nowhere"), "guest", "BB does not know it")
        # As before: a deleted topic of a Telegram group leaves its thread to the owner.
        self.bridge_rows({"group:thread:thr_u6": "group:policy:-100:77"})
        self.assertEqual(self.mode("--thread", "thr_u6"), "owner")

    def test_a_channels_own_record_alone_is_enough(self):
        self.threads(("thr_half", None), ("thr_halfkid", "thr_half"), ("thr_xhalf", None))
        self.bridge_rows({"channel:demo:group:thread:thr_half": "group:policy:-7:0"})
        self.assertEqual([self.mode("--thread", t) for t in ("thr_half", "thr_halfkid", "thr_xhalf")], ["guest", "guest", "owner"])
        self.assertEqual(self.mode("--working-tools", "thr_half"), "denied")

    def test_a_deep_subthread_of_a_guest_is_a_guest(self):
        self.threads(("thr_d0", "thr_group"), *((f"thr_d{n}", f"thr_d{n - 1}") for n in range(1, 40)),
                     ("thr_o0", "thr_owner"), *((f"thr_o{n}", f"thr_o{n - 1}") for n in range(1, 40)),
                     ("thr_loop1", "thr_loop2"), ("thr_loop2", "thr_loop1"))
        self.assertEqual([self.mode("--thread", t) for t in ("thr_d39", "thr_o39", "thr_loop1")], ["guest", "owner", "guest"])

    def test_a_schedule_bound_in_another_channel_needs_the_bridges_word(self):
        self.channel_rows()
        self.bridge_rows({"channel:demo:schedule:req:9:auto_ch": {"by": 5}})
        stub = os.path.join(self.dir, "bb")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(stub, 0o700)
        with patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", "")}):
            for session in ("s-ch", "s-owner"):
                self.assertEqual(self.run_hook(session, {"command": "bb automation delete auto_ch"}), 2, session)
            self.assertEqual(self.run_hook("s-owner", {"command": "bb automation delete auto_owner"}), 0)

    def test_the_guard_says_it_knows_other_channels(self):
        out = subprocess.run([sys.executable, self.hook, "--channels"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "guest"))

    def test_an_unknown_session_does_not_manage_bb(self):
        self.assertEqual(self.run_hook("s-unknown", {"command": "bb thread list"}), 2)
        self.assertEqual(self.run_hook("s-unknown", {"command": "ls"}), 0)


if __name__ == "__main__":
    unittest.main()
