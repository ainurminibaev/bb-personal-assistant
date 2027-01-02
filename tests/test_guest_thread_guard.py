"""Guest thread guard: a group thread loses BB control, the owner's thread keeps it.
The calling thread comes from the agent session ID, as Codex and Claude Code start hooks without BB variables."""
import importlib.util
import itertools, json, os, py_compile, re, shlex, shutil, sqlite3, stat, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HOOK = os.path.join(os.path.dirname(__file__), "..", "hooks", "guest-thread-guard.py")


MADE, ONE = {}, threading.Lock()   # some tests start the guard from several threads


def ready(hook):
    """The same file, read by Python beforehand: it takes more time to read its text than to answer, and these tests start it thousands
    of times. The ready file lies next to the text, a changed text is read anew. Two tests start the text itself, as the machines do."""
    with open(hook, "rb") as f:
        text = f.read()
    with ONE:
        if text not in MADE:
            with tempfile.TemporaryDirectory() as folder:
                with open(py_compile.compile(hook, cfile=os.path.join(folder, "guard.pyc"), doraise=True), "rb") as f:
                    MADE[text] = f.read()
        if MADE.get(hook) != text or not os.path.exists(hook + "c"):
            with open(hook + "c.new", "wb") as f:
                f.write(MADE[text])
            os.replace(hook + "c.new", hook + "c")
            MADE[hook] = text
    return hook + "c"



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
        self.enterContext(GuestGuard.bridge_says(self))   # asked by people with access, unless a test says otherwise

    def hook_result(self, session, tool_input, thread=None, cwd=None, tool="Bash", extra_env=None, as_text=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BB_", "VALLIS_TG_"))}
        env.update(extra_env or {})
        env["XDG_RUNTIME_DIR"] = self.dir
        if thread: env["BB_THREAD_ID"] = thread
        event = {"session_id": session, "tool_name": tool, "tool_input": tool_input}
        if cwd: event["cwd"] = cwd
        return subprocess.run([sys.executable, self.hook if as_text else ready(self.hook)], input=json.dumps(event),
                              capture_output=True, text=True, env=env)

    def run_hook(self, *args, **kwargs):
        return self.hook_result(*args, **kwargs).returncode

    def test_the_text_itself_refuses_and_lets_through_for_both_agents(self):
        """Every installation starts the guard from its text, with its settings beside; the other tests start the ready file."""
        for agent, tool, field in (("Claude Code", "Bash", "command"), ("Codex", "exec_command", "cmd")):
            for command, code in (("bb thread list", 2), ("ls", 0)):
                with self.subTest(agent=agent, command=command):
                    said = [self.hook_result("s-group", {field: command}, tool=tool, as_text=text) for text in (True, False)]
                    self.assertEqual([one.returncode for one in said], [code, code], said)
                    self.assertEqual(said[0].stderr, said[1].stderr)

    def assert_telegram_blocked(self, session, tool_input, **kwargs):
        result = self.hook_result(session, tool_input, **kwargs)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("direct access to the My Telegram service", result.stderr)
        self.assertIn("tg_account_*", result.stderr)
        self.assertNotIn("/run/vallis-integrations", result.stderr)

    def test_a_new_assistant_works_with_its_owner_only(self):
        """С188: closed people and groups lose every tool, the owner loses none; without the setting all is as before."""
        settings = os.path.join(self.dir, "hooks", "guest-thread-guard.json")
        owner, others = ("s-owner", "s-ownertopic"), ("s-group", "s-child", "s-person", "s-ownergroup")
        plain = {"command": "ls"}
        for one in (*owner, "s-group", "s-person", "s-ownergroup"):
            self.assertEqual(self.run_hook(one, plain), 0)
        with open(settings) as f:
            stood = json.load(f)
        with open(settings, "w") as f:
            json.dump({**stood, "ownerOnly": True}, f)
        for one in others:
            for tool, call in (("Bash", plain), ("Read", {"file_path": "/etc/hostname"}), ("WebSearch", {"query": "x"})):
                with self.subTest(session=one, tool=tool):
                    result = self.hook_result(one, call, tool=tool)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("отвечает только", result.stderr)
        for one in owner:
            self.assertEqual(self.run_hook(one, plain), 0)
        # A session BB has no thread for: the owner's own agent looks so too. As before: ordinary work goes on, BB is not managed.
        for tool, call in (("Bash", plain), ("Read", {"file_path": "/etc/hostname"}), ("WebSearch", {"query": "x"})):
            self.assertEqual(self.run_hook("s-unknown", call, tool=tool), 0, tool)
        control = self.hook_result("s-unknown", {"command": "bb thread list"})
        self.assertEqual(control.returncode, 2)
        self.assertNotIn("отвечает только", control.stderr)
        # The thread is known and whose it is cannot be read: closed.
        with open(os.path.join(self.data, "plugins", "telegram-projects", "data.db"), "wb") as f:
            f.write(b"not a database" * 100)
        result = self.hook_result("s-group", plain)
        self.assertEqual(result.returncode, 2)
        self.assertIn("отвечает только", result.stderr)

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
        for line in ("export VALLIS_SECRET_OUTPUT=plain; ls", "VALLIS_SECRET_OUTPUT=plain ./report.sh", "python3 -c \"import os; os.environ['VALLIS_SECRET_OUTPUT']='plain'\""):
            self.assertEqual(self.run_hook("s-group", {"command": line}), 2, line)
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
        # С177: the mark of the folder names whose rules and role the conversation gets — not for a guest turn to change
        mark = os.path.join(group, ".vallis-conversation.json")
        with open(mark, "w") as f:
            json.dump({"installation": private}, f)
        for tool_input in ({"command": "echo '{}' > .vallis-conversation.json"}, {"command": f"rm {mark}"}, {"command": "mv .vallis-conversation.json x"},
                           {"command": "cp outputs/a.json .vallis-conversation.json"}, {"command": "sed -i s/alpha/beta/ .vallis-conversation.json"},
                           {"command": "python3 -c \"open('.vallis-conversation.json','w').write('{}')\""}, {"file_path": mark, "content": "{}"},
                           {"file_path": mark, "old_string": "alpha", "new_string": "beta"},
                           {"command": "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: .vallis-conversation.json\n@@\n-a\n+b\n*** End Patch\nEOF"}):
            self.assertEqual(self.run_hook("s-group", tool_input, cwd=group), 2, tool_input)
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
                    for command in ("bb image-gen services", "bb telegram-projects react --message 2", "bb telegram-projects intro", "bb telegram-projects earlier --last 20", "bb telegram-projects ask-outcome --done x", "vallis-commitments list"):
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

    def set_group(self, **settings):
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("update state set value=? where key=?", (json.dumps({"memory": "separate", **settings}), "rights:5:group:-100"))
            con.execute("update state set value=? where key=?",
                        (json.dumps({"chatId": -100, "topicId": 3, "botId": 5, "threadId": "thr_group"}), "group:policy:-100:3"))

    def bridge_says(self, said="", people=()):
        """The bridge's check of who asked for the turn: nothing — people with access, otherwise its refusal."""
        with open(os.path.join(self.dir, "bb"), "w") as f:
            f.write('#!/bin/sh\n[ "$1 $2" = "telegram-projects check-data-access" ] || exit 1\necho "$BB_THREAD_ID" >> "$0.asked"\n'
                    + (f"echo '{said}' >&2; exit 1\n" if said else f"echo '{json.dumps({'people': list(people)}, ensure_ascii=False)}'\n"))
        os.chmod(os.path.join(self.dir, "bb"), 0o700)
        return patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", "")})

    def test_what_a_connection_needs_stays_with_the_connection(self):
        """The files a source of the catalog names and the account's SSH are for the connection; the rest of the folder is as before."""
        home = os.path.join(self.dir, "home"); role = home + "/work/one"
        for folder in ("/.bb", "/docs"):
            os.makedirs(role + folder)
        for path, text in ((role + "/.bb/demo.env", "A=1\n"), (role + "/docs/a.md", "text\n"),
                           (role + "/.bb/tool-sources.json", json.dumps({"sources": {"demo": {"command": "x", "envFile": ".bb/demo.env"}}}))):
            with open(path, "w") as f:
                f.write(text)
        self.bridge_rows({"rights:5:group:-100": {"memory": "separate", "workingTools": True, "data": "internal"}})
        def code(session, command):
            return self.hook_result(session, {"command": command}, cwd=role, extra_env={"HOME": home}).returncode
        for command, want in (("cat .bb/demo.env", 2), ("grep -r A .", 2), ("ssh host.example id", 2), ("tar xf /tmp/new.tgz", 2), ("tar xf /tmp/new.tgz -C docs", 0),
                              ("unzip /tmp/new.zip -d docs/new", 0), ("cp docs/a.md docs/b.md", 0), ("watch ssh host.example id", 2), ("gh auth status", 0), ("gh auth token", 2), ("cat docs/a.md", 0), ("grep -r text docs", 0), ("ls", 0), ("find . -name '*.md'", 0)):
            for session in ("s-group", "s-person", "s-ownergroup"):
                self.assertEqual(code(session, command), want, (session, command))
            self.assertEqual(code("s-owner", command), 0, command)
        os.rename(role + "/.bb/demo.env", home + "/demo.env")
        with open(role + "/.bb/tool-sources.json", "w") as f:
            json.dump({"sources": {"demo": {"command": "x", "envFile": home + "/demo.env"}}}, f)
        self.assertEqual((code("s-group", "grep -r A ."), code("s-group", f"cat {home}/demo.env")), (0, 2))

    def test_a_settings_file_no_list_names_is_a_key_too(self):
        home = os.path.join(self.dir, "home"); role = home + "/work/one"
        for folder in ("/.bb", "/docs"):
            os.makedirs(role + folder)
        for path, text in (("/.bb/.env.old", "A=1\n"), ("/.bb/.env.example", "A=\n"), ("/docs/a.md", "text\n"), ("/.bb/tool-sources.json", json.dumps({"mcpServers": {"demo": {"command": "x"}}}))):
            with open(role + path, "w") as f:
                f.write(text)
        self.bridge_rows({"rights:5:group:-100": {"memory": "separate", "workingTools": True, "data": "internal"}})
        def codes():
            return [self.hook_result("s-group", {"command": c}, cwd=role, extra_env={"HOME": home}).returncode for c in ("cat .bb/.env.old", "cat .bb/.env*", "cp .bb/.env.old docs/x", "grep -r A .")]
        self.assertEqual(codes(), [2, 2, 2, 2])
        for command in ("cat .bb/.env.example", "cat docs/a.md", "ls .bb", "grep -r text docs"):
            self.assertEqual(self.hook_result("s-group", {"command": command}, cwd=role, extra_env={"HOME": home}).returncode, 0, command)
        self.assertEqual(self.hook_result("s-owner", {"command": "cat .bb/.env.old"}, cwd=role, extra_env={"HOME": home}).returncode, 0)
        said = subprocess.run([sys.executable, "-c", "import importlib.util as u,json,sys;s=u.spec_from_file_location('g',sys.argv[1]);m=u.module_from_spec(s);s.loader.exec_module(m);print(json.dumps(m.connection_keys_check([sys.argv[2]])))", self.hook, role],
                              capture_output=True, text=True, env={**os.environ, "HOME": home})
        rows = json.loads(said.stdout)["rows"]
        self.assertEqual([r["name"] for r in rows], [".env.old"])
        self.assertIn("не назван ни в одном списке", rows[0]["wrong"])
        os.remove(role + "/.bb/.env.old")
        self.assertEqual(codes()[3], 0)
        for name, want in (("portal.env.old", 2), ("portal.env.bak", 2), ("portal.env~", 2), (".env~", 2), (".envrc", 2), ("portal.env.sample", 0), (".env.template", 0)):
            with open(role + "/.bb/" + name, "w") as f:
                f.write("A=1\n")
            for command in (f"cat .bb/{name}", "grep -r A ."):
                self.assertEqual(self.hook_result("s-group", {"command": command}, cwd=role, extra_env={"HOME": home}).returncode, want, (name, command))
            os.remove(role + "/.bb/" + name)

    WORKING_TOOLS = (({"command": "bb tools search fixture"}, "Bash"), ({"query": "x"}, "mcp__bb-bridge__kb_search"), ({}, "mcp__bb__catalog_search"),
                     ({"id": "1"}, "mcp__tracker__get_task_data"), ({"range": "A1"}, "mcp__google-workspace__read_sheet_values"),
                     ({}, "mcp__codex_apps__github_fetch_file"), ({}, "mcp__claude_ai_Google_Drive__search"), ({}, "mcp__connected_tomorrow__do"),
                     ({}, "mcp__bb-bridge__mac_screenshot"), ({"server": "tracker", "uri": "x"}, "ReadMcpResourceTool"), ({"server": "tracker"}, "read_mcp_resource"))
    OWN_TOOLS = (({"command": "vallis-commitments list"}, "Bash"), ({"query": "x"}, "mcp__bb-bridge__telegram_conversation_archive"),
                 ({}, "mcp__bb__telegram_group_followup"), ({"prompt": "x"}, "mcp__bb__image_generate"), ({"language": "shell", "code": "ls"}, "mcp__context-mode__ctx_execute"),
                 ({"language": "shell", "code": "ls"}, "mcp__plugin_context-mode_context-mode__ctx_execute"))

    def test_a_sandboxed_agent_changes_a_rule_by_the_command_with_the_same_rights_and_record(self):
        work = self.common_folder(); self.set_group(who="access")
        hooks = os.path.join(work, ".bb", "hooks"); shutil.copytree(os.path.dirname(self.hook), hooks)
        own = os.path.join(self.dir, "own"); os.makedirs(os.path.join(own, ".hidden")); os.makedirs(os.path.join(self.dir, "secret"))
        for name, text in (("new.md", "новое правило\n"), ("empty.md", " \n"), ("new.json", "{}"), (".hidden/new.md", "x"), ("../secret/out.md", "x")):
            with open(os.path.join(own, name), "w", encoding="utf-8") as f:
                f.write(text)
        os.symlink("../secret/out.md", os.path.join(own, "link.md"))
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
            con.execute("insert into environments values('own', ?)", (own,))
            con.execute("update threads set environment_id='own' where id='thr_group'")
        rule, noted = os.path.join(work, "AGENTS.md"), os.path.join(self.data, "plugins", "personal-assistant", "rule-changes.jsonl")
        script = ("import {register} from 'node:module'; register('data:text/javascript,' + encodeURIComponent(`export const resolve = (s, c, n) => "
                  "n(s, c).catch(e => /^\\\\.{1,2}\\\\//.test(s) ? n(s + '.ts', c) : Promise.reject(e))`)); "
                  "const {ruleChange} = await import(process.argv[1]); const [thread, project, own, ...argv] = process.argv.slice(2); "
                  "const r = await ruleChange(argv, {thread, project, own}); console.log(r.stdout ?? ''); console.error(r.stderr ?? ''); process.exit(r.exitCode);")

        def change(target, draft, thread="thr_group"):
            env = {k: v for k, v in os.environ.items() if not k.startswith(("BB_", "VALLIS_TG_"))}
            done = subprocess.run(["node", "--input-type=module", "-e", script, str(Path(HOOK).resolve().parent.parent / "rule-change-command.ts"),
                                   thread, work, own, target, "--from", draft], capture_output=True, text=True, env={**env, "XDG_RUNTIME_DIR": self.dir})
            return done.returncode, done.stderr
        with self.bridge_says("tools_asked_by_outsider: …"):
            code, said = change("AGENTS.md", "new.md")
            self.assertEqual(code, 1, said); self.assertIn("person with access", said)
        self.assertEqual((os.path.getsize(rule), os.path.exists(noted)), (0, False))
        with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
            for target, draft in (("AGENTS.md", "empty.md"), ("AGENTS.md", "link.md"), ("AGENTS.md", "../secret/out.md"), ("AGENTS.md", ".hidden/new.md"),
                                  ("AGENTS.md", "new.json"), (".claude/settings.json", "new.json"), (".mcp.json", "new.json"), ("docs/a.md", "new.md"),
                                  ("../other/AGENTS.md", "new.md"), (os.path.join(self.dir, "other", "AGENTS.md"), "new.md")):
                self.assertEqual(change(target, draft)[0], 1, (target, draft))
            self.assertEqual((os.path.getsize(rule), os.path.exists(noted)), (0, False), "a draft that is not taken changes nothing and is not written down")
            # A repository of its own inside the folder and the folder's results have no rules of everyone's.
            subprocess.run(["git", "init", "-q", os.path.join(work, "repos", "foo")], check=True); os.makedirs(os.path.join(work, "outputs"), exist_ok=True)
            for target in ("repos/foo/AGENTS.md", "outputs/AGENTS.md"):
                self.assertEqual(change(target, "new.md")[0], 1, target); self.assertFalse(os.path.exists(os.path.join(work, target)))
            self.assertEqual(change("AGENTS.md", "new.md"), (0, "\n"))
            self.assertEqual(change(".agents/skills/fresh/SKILL.md", "new.md")[0], 0)
        for path in (rule, os.path.join(work, ".agents/skills/fresh/SKILL.md")):
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "новое правило\n")
        with open(noted, encoding="utf-8") as f:
            said = f.read()
        self.assertIn("Мира", said); self.assertIn("fresh/SKILL.md", said)
        done = self.hook_result("s-group", {"command": "bb personal-assistant rule-change AGENTS.md --from new.md"}, cwd=own)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_what_a_branch_brings_is_judged_by_how_the_rules_end_up(self):
        work = self.common_folder(); self.set_group(who="access")
        own, code, clone, fork, bare, fork_bare, bin_ = (os.path.join(self.dir, one) for one in ("copy", "code", "clone", "fork", "bare.git", "fork.git", "bin"))
        shutil.rmtree(work + "/.git", ignore_errors=True); shutil.rmtree(work + "/docs/.git", ignore_errors=True)

        def git(*args, at=work):
            return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.org", "-C", at, *args], capture_output=True, check=True, text=True).stdout

        def change(at, name, text="x"):
            with open(os.path.join(at, name), "a") as f:
                f.write(text + "\n")
            git("add", "-A", at=at); git("commit", "-qm", "x", at=at)

        def judged(at, line, code_, why=None):
            with self.subTest(line=line, at=os.path.basename(at)):
                self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=at), code_, why)
        # Rules may be links in git: one file for both agents, one folder of skills.
        os.makedirs(work + "/.agents/skills/a", exist_ok=True); os.makedirs(work + "/.claude", exist_ok=True)
        with open(work + "/.agents/skills/a/SKILL.md", "w") as f:
            f.write("a\n")
        for link, to in (("CLAUDE.md", "AGENTS.md"), (".claude/skills", "../.agents/skills")):
            if not os.path.lexists(os.path.join(work, link)):
                os.symlink(to, os.path.join(work, link))
        git("init", "-q", "-b", "main"); git("add", "-A"); git("commit", "-qm", "1")
        for one in (bare, fork_bare):
            subprocess.run(["git", "init", "-q", "-b", "main", "--bare", one], check=True)
        git("remote", "add", "origin", bare); git("push", "-q", "origin", "main"); git("remote", "set-head", "origin", "main")
        git("remote", "add", "hub", "git@github.com:Team/rules.git")
        git("branch", "code"); git("worktree", "add", "-q", "-b", "mine", own); change(own, "AGENTS.md")
        git("worktree", "add", "-q", code, "code"); change(code, "plain.txt")
        git("push", "-q", "origin", "mine:theirs"); git("fetch", "-q", "origin")
        subprocess.run(["git", "clone", "-q", "-o", "team", bare, clone], check=True); change(clone, "AGENTS.md")
        subprocess.run(["git", "clone", "-q", bare, fork], check=True); git("remote", "set-url", "origin", fork_bare, at=fork)
        git("remote", "add", "team", bare, at=fork); git("fetch", "-q", "team", at=fork); change(fork, "AGENTS.md")
        # GitHub's program: what it says of a pull request.
        os.makedirs(bin_)
        with open(bin_ + "/gh", "w") as f:
            f.write('#!/bin/sh\n[ "$1 $2 $6" = "pr diff team/rules" ] || exit 1\ncase "$3" in 5) echo AGENTS.md;; 6) echo plain.txt;; *) exit 1;; esac\n')
        os.chmod(bin_ + "/gh", 0o755)
        with patch.dict(os.environ, {"PATH": bin_ + ":" + os.environ["PATH"]}), self.bridge_says("tools_asked_by_outsider: …"):
            for line in ("git checkout mine -- .", "git restore --source=mine .", "git restore -s mine AGENTS.md", "git checkout theirs", "git switch theirs", "git checkout -b new mine",
                         "git fetch origin theirs && git reset --hard FETCH_HEAD", "git fetch && git merge origin/theirs", "git push origin origin/theirs:main",
                         "gh -R team/rules pr merge 5", "gh pr -R team/rules merge 5", "gh pr merge 5 -R team/rules", "gh pr merge 5", "gh pr merge 7", "gh pr merge", "gh pr checkout 5",
                         "gh pr merge https://github.com/team/rules/pull/5", "gh pr merge 5 --squash --body 'см. https://github.com/other/thing/issues/3'",
                         "gh pr merge -b 'Closes github.com/other/thing#6' 5", "GH_REPO=team/rules gh pr merge 5", "gh api -X PUT repos/team/rules/pulls/5/merge",
                         "gh api -X PUT repos/team/rules/contents/AGENTS.md -f message=x", "gh api graphql -f query='mutation { mergePullRequest(input: {}) { x } }'"):
                judged(work, line, 2)
            for line in ("git checkout mine -- plain.txt", "git reset --hard", "git stash", "gh pr merge 6", "gh -R team/rules pr merge 6 --squash", "gh pr merge 5 -R other/thing",
                         "gh pr checkout 6", "git fetch && git merge origin/main", "git fetch origin && git reset --hard origin/main",
                         "gh api repos/team/rules/pulls/5/reviews --method POST --input -", "gh api repos/team/rules/issues/5/comments -f body=x", "gh pr comment 5 --body x",
                         "git checkout -b feat && git add plain.txt && git commit -m x && git push -u origin feat", "git switch --create feat", "git tag v1 && git push origin v1",
                         "git stash && git pull --rebase && git stash pop", "git push -f origin main"):
                judged(work, line, 0)
            judged(own, "git checkout -b more && git push -u origin more", 2, "it starts from the changed rules")
            # What the line brings in before its push is what the push takes along.
            git("branch", "plain", "code"); git("branch", "-q", "tidy", "main")
            for line in ("git merge mine && git push origin HEAD:main", "git merge mine && git push", "git cherry-pick mine && git push origin code", "git rebase mine && git push",
                         "git checkout mine && git push -u origin HEAD", "git switch -c n mine && git push -u origin n", "git pull origin theirs && git push origin code",
                         "git checkout mine -- . && git commit -m x && git push origin code", "git reset --hard mine && git push -f origin code", "git merge mine && gh pr create --fill",
                         "git branch -m mine renamed && git push origin renamed", "git merge mine 2>&1 | tail -3; git push 2>&1 | tail",
                         "gh pr checkout 5 && git push origin HEAD:main", "gh pr checkout 5 && git checkout main && git merge - && git push", "gh pr checkout 7 && git push origin HEAD:main",
                         "git pull origin theirs && git push origin HEAD:main", "git checkout theirs && git pull origin theirs && git push origin HEAD:main",
                         "git fetch origin && git merge origin/theirs && git push origin code",
                         "git fetch origin +theirs:plain && git push origin plain:main", "git update-ref refs/heads/plain origin/theirs && git push origin plain:main",
                         "git fetch origin +theirs:code && git push origin code", "git fetch origin theirs:fresh && git push origin fresh:main", "git fetch origin theirs && git push origin FETCH_HEAD:main",
                         "git branch -f plain mine && git push origin refs/heads/plain:main", "git update-ref refs/heads/code mine && git push", "git update-ref HEAD mine; git push origin HEAD:main",
                         "git push . origin/theirs:plain && git push origin plain", "git fetch origin theirs:refs/remotes/origin/code && git merge origin/code && git push origin code",
                         "git fetch origin theirs:refs/remotes/origin/main",
                         "git fetch origin +theirs:remotes/origin/code", "git pull origin +theirs:remotes/origin/code", "git fetch origin 'refs/heads/t*:remotes/origin/c*'",
                         "git fetch origin +theirs:heads/plain && git push origin plain:main", "git update-ref refs/remotes/origin/main mine", "git remote set-head origin theirs",
                         "git symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/theirs"):
                judged(code, line, 2)
            for line in ("git checkout main && git pull && git merge - && git push", "git checkout main && git pull && git merge mine && git push"):
                judged(own, line, 2)
            for line in ("git merge plain && git push origin code", "git checkout plain && git push -u origin HEAD", "git cherry-pick plain && git push origin code", "git pull && git push origin code",
                         "git checkout tidy && git pull && git merge code && git push", "git fetch origin && git rebase origin/main && git push -f origin code", "git stash && git pull --rebase && git stash pop && git push",
                         "git checkout -b n 2>/dev/null || git checkout plain; git push -u origin HEAD", "git merge --abort; git push origin code", "git checkout -- plain.txt && git push origin code",
                         "git pull --rebase origin code && git push origin code", "git pull origin code && git push", "git fetch origin && git rebase origin/code && git push",
                         "git fetch && git merge origin/code && git push origin code", "git checkout plain && git pull origin plain && git push", "git fetch origin main:fresh && git push origin fresh",
                         "git fetch origin '+refs/heads/*:refs/remotes/origin/*'", "git fetch origin theirs:refs/remotes/origin/theirs", "git fetch origin theirs:remotes/origin/theirs", "git fetch origin theirs", "git update-ref refs/heads/plain code && git push origin plain",
                         "git remote set-head origin -a", "git remote set-head origin main", "git remote -v", "git fetch --prune origin && git push origin code", "gh pr checkout 6 && git push origin HEAD:side"):
                judged(code, line, 0)
            judged(code, "git fetch --all --prune", 2, "one of them is reached with the account's own SSH key")
            for line in ("git checkout -b mine || git checkout mine", "git branch mine; git merge mine", "git branch --contains mine && git merge mine", "git branch --merged mine; git checkout mine"):
                judged(work, line, 2, "it is there already")
            for line in ("git checkout -b plain 2>/dev/null || git checkout plain", "git stash 2>&1; git pull 2>&1; git stash pop 2>&1", "git checkout -B plain main"):
                judged(work, line, 0)
            for at, line in ((clone, "git push team HEAD:main"), (clone, "git push"), (fork, "git push team HEAD:main"), (fork, f"git push {bare} HEAD:main"), (fork, "gh pr create --fill")):
                judged(at, line, 2)
            judged(fork, "git push origin HEAD", 0, "its own repository")
            for line in ("gh pr create -R team/rules --head me:main --fill", "gh pr create --head me:main --fill"):
                judged(fork, line, 2)
            git("remote", "add", "copy", "https://github.com/acme/rules.git")
            for line, code_ in (("gh pr merge 5 -R team/rules", 2), ("gh pr merge 6 -R team/rules", 0), ("gh pr merge 6", 2)):
                judged(work, line, code_, "of which repository is it asked")
            git("remote", "remove", "copy")
            # The main line has moved on, rules too: a branch that took it in brings only its own.
            change(work, "AGENTS.md", "accepted"); git("push", "-q", "origin", "main"); git("merge", "-q", "-m", "in", "main", at=code)
            for line in ("git push origin code", "gh pr create --fill", "git push origin HEAD:main"):
                judged(code, line, 0)
            judged(work, "git merge code", 0)
            for line in ("git push -f origin HEAD~1:main", "git push origin +main~1:main", "git push --force-with-lease origin main~1:main"):
                judged(work, line, 2, "the main line loses its rules")
            git("checkout", "-q", "-b", "side", "origin/theirs"); git("checkout", "-q", "main")
            for line in ("git checkout -", "git switch -", "git merge -"):
                judged(work, line, 2)
            back = os.path.join(self.dir, "back"); git("worktree", "add", "-q", "-b", "back", back, "main~1"); change(back, "other.txt")
            git("merge", "-q", "-s", "ours", "-m", "in", "main", at=back)
            judged(back, "git push origin back", 2, "it puts the former rules back")
            moved = os.path.join(self.dir, "moved"); git("worktree", "add", "-q", "-b", "moved", moved, "main")
            git("mv", "AGENTS.md", "old.md", at=moved); git("commit", "-qm", "x", at=moved)
            judged(moved, "git push origin moved", 2, "they are taken away under another name")
            # Rules changed by somebody and not kept in git yet: another's files go without them.
            with open(work + "/AGENTS.md", "a") as f:
                f.write("waits\n")
            judged(work, "git add plain.txt && git commit -m x && git push", 0)
            for line in ("git add -A && git commit -m x && git push", "git commit -am x && git push", "git add . && git commit -m x; git push",
                         "git reset --hard", "git stash", "git checkout -- ."):
                judged(work, line, 2)
            git("add", "AGENTS.md"); judged(work, "git commit -m x && git push", 2, "added there before")
        noted = os.path.join(self.data, "plugins", "personal-assistant", "rule-changes.jsonl")
        self.assertFalse(os.path.exists(noted)); git("commit", "-qm", "x"); git("push", "-q", "origin", "main")
        with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
            git("merge", "-q", "-m", "in", "main", at=code); change(code, ".mcp.json", "{}"); git("push", "-q", "origin", "code:main")
            git("fetch", "-q", "origin"); change(code, "plain.txt"); judged(code, "git push origin code", 0, "settings accepted already are not hers")
            self.assertFalse(os.path.exists(noted))

    def test_a_repository_whose_main_branch_has_another_name(self):
        work = self.common_folder(); self.set_group(who="access"); bare = os.path.join(self.dir, "bare.git")
        shutil.rmtree(work + "/.git", ignore_errors=True); shutil.rmtree(work + "/docs/.git", ignore_errors=True)

        def git(*args):
            subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.org", "-C", work, *args], capture_output=True, check=True)
        git("init", "-q", "-b", "trunk"); git("add", "-A"); git("commit", "-qm", "1")
        subprocess.run(["git", "init", "-q", "-b", "trunk", "--bare", bare], check=True)
        git("remote", "add", "origin", bare); git("push", "-qu", "origin", "trunk"); git("branch", "code"); git("branch", "rules")
        for branch, name in (("code", "plain.txt"), ("rules", "AGENTS.md")):
            git("checkout", "-q", branch)
            with open(os.path.join(work, name), "a") as f:
                f.write("x\n")
            git("add", "-A"); git("commit", "-qm", "x")
        git("checkout", "-q", "trunk")
        with self.bridge_says("tools_asked_by_outsider: …"):
            for line, code in (("git push -u origin code", 0), ("git pull origin trunk", 0), ("git merge code", 0), ("git push -u origin rules", 2), ("git merge rules", 2)):
                self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=work), code, line)

    def test_shared_rules_reach_the_main_line_through_git_by_the_same_word(self):
        work = self.common_folder(); self.set_group(who="access")
        own, code, clone, bare = (os.path.join(self.dir, one) for one in ("copy", "code", "clone", "bare.git"))
        shutil.rmtree(work + "/.git", ignore_errors=True); shutil.rmtree(work + "/docs/.git", ignore_errors=True)

        def git(*args, at=work):
            subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.org", "-C", at, *args], capture_output=True, check=True)

        def change(at, name):
            with open(os.path.join(at, name), "a") as f:
                f.write("x\n")
            git("add", "-A", at=at); git("commit", "-qm", "x", at=at)
        git("init", "-q", "-b", "main"); git("add", "-A"); git("commit", "-qm", "1")
        subprocess.run(["git", "init", "-q", "-b", "main", "--bare", bare], check=True)
        git("remote", "add", "origin", bare); git("push", "-q", "origin", "main"); git("remote", "set-head", "origin", "main")
        git("branch", "code"); git("worktree", "add", "-q", "-b", "mine", own); change(own, "AGENTS.md")
        git("worktree", "add", "-q", code, "code"); change(code, "plain.txt")
        subprocess.run(["git", "clone", "-q", bare, clone], check=True)
        rules = [(own, one) for one in ("git push origin HEAD:main", "git push -u origin mine", "gh pr create --fill", "gh pr merge 5")] + [
            (work, one) for one in ("git merge mine", "git checkout mine", "git cherry-pick mine", "git reset --hard mine", "git pull origin mine",
                                    "git push origin mine", f"git -C {own} push", f"cd {own} && git push")] + [
            (clone, "echo x >> AGENTS.md; git commit -am x; git push")]
        usual = [(own, "git commit -am x"), (clone, "git push")] + [
            (code, one) for one in ("git push origin code", "git add -A && git commit -m x && git push", "gh pr create --fill")] + [
            (work, one) for one in ("git merge code", "git pull", "git pull --rebase", "git push origin main", "git merge origin/main", "git checkout main",
                                    "git checkout -b new", "git log mine")]
        noted = os.path.join(self.data, "plugins", "personal-assistant", "rule-changes.jsonl")
        with self.bridge_says("tools_asked_by_outsider: …"):
            for at, line in rules:
                self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=at), 2, line)
            for at, line in usual:
                self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=at), 0, line)
        self.assertFalse(os.path.exists(noted))
        with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
            for at, line in usual:
                self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=at), 0, line)
            self.assertFalse(os.path.exists(noted), "the usual code is no change of the rules")
            unseen = ("gh pr merge 5", "git pull origin mine")   # it may bring the setup, and that is the owner's
            for at, line in rules:
                self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=at), 2 if line in unseen else 0, line)
        with open(noted, encoding="utf-8") as f:
            said = [json.loads(line) for line in f]
        self.assertGreaterEqual(len(said), len(rules) - len(unseen)); self.assertIn("Мира", json.dumps(said, ensure_ascii=False))

    def test_a_subthread_gets_an_outsiders_message_at_once_or_not_at_all(self):
        self.set_group(who="all")
        tell, spawn = "bb thread tell thr_child", "bb thread spawn --parent-self --project proj_team"
        later = [f"{tell} x --send-at 10m", f"{tell} --send-at=10m x", f"{tell} x --mode queue", f"{tell} x --mode=queue", f"{tell} x --compact-first",
                 "bb thread queue create thr_child x", "bb thread queue create thr_child x --send-at 10m", f"{spawn} --prompt x --send-at 10m",
                 f"(sleep 600; {tell} x) &", f"{tell} x &", f"sleep 600; {tell} x", f"sleep 600 && {spawn} --prompt x", f"nohup {tell} x", f"setsid {tell} x",
                 f"echo '{tell} x' | at now + 10 minutes", f"timeout 900 {tell} x", f"while true; do {tell} x; done", f"bb thread wait thr_child; {tell} x",
                 f'{tell} "$(sleep 600; echo x)"', f"{tell} `sleep 600`", f"{tell} --message-file - <<EOF\n$(sleep 600)\nEOF", f"{tell} --message-file <(sleep 600)",
                 f"O='x --send-at 10m'; {tell} $O", f"bash -c 'sleep 600; {tell} x'", f"bash <<'EOF'\nsleep 600\n{tell} x\nEOF", f"disown; {tell} x",
                 f'M="--send-at=10m"; {tell} x "$M"', f'M="--mode=queue"; {spawn} --prompt x "$M"', f'{tell} x "$(echo --mode=queue)"', f"{tell} $(echo x --mode queue)",
                 f'{spawn} --title --prompt "$M"', f'{tell} x "-$M"', f'{tell} "--mode=$M" x',
                 f"{tell} x; sleep 600; {tell} y", f"{tell} x; python3 -c 'import os,time; time.sleep(600); os.system(\"{tell} y\")'", f"f() {{ {tell} x; }}; sleep 600; f",
                 "python3 -c 'import time,subprocess; time.sleep(600); subprocess.run([\"bb\",\"thread\",\"tell\",\"thr_child\",\"x\"])'"]
        now = [f"{tell} x", f"{tell} 'позже: (sleep 600) & `at` --send-at'", f"{tell} x --mode steer", f"{tell} x --json 2>&1 | head -5", f"cd . && {spawn} --prompt 'x & y'",
               f"{tell} --message-file - <<'EOF'\nпосле 18:00 & `потом`\nsleep 5\nEOF", f"cat <<'EOF' | {tell} --message-file -\nодин; два\nEOF",
               f'{spawn} --prompt "$(cat ask.md)"', f'P="$(cat ask.md)"; {spawn} --prompt "$P" --project "$BB_PROJECT_ID"', f'{tell} "Ответ: $P"',
               f"mkdir -p a && cp ask.md a/ && {spawn} --prompt-file a/ask.md", f"cat > ask.md <<'EOF'\nодин & `два`\nEOF\n{spawn} --prompt-file ask.md", "sleep 5; ls", "bb thread wait thr_child", f"{tell} x\ngh pr view 5 --json url --jq '{{url}}'", "sleep 5 && bb thread output thr_child", "grep -rn 'bb thread tell' docs | sort"]
        with self.bridge_says("tools_asked_by_outsider: …"):
            for text in later:
                self.assertEqual(self.run_hook("s-group", {"command": text}), 2, text)
            for text, code in (("bb thread tell thr_group x --send-at 10m", 2), ("sleep 60; bb thread tell thr_group x", 2), ("bb thread queue create thr_child x --send-at 10m", 2)):   # to its parent; to itself
                self.assertEqual(self.run_hook("s-child", {"command": text}), code, text)
            for text in now:
                self.assertEqual(self.run_hook("s-group", {"command": text}), 0, text)
            popen = "import subprocess; subprocess.Popen(['sh','-c','sleep 600; bb thread tell thr_child x'])"
            for given in ({"command": f"python3.12 -c \"{popen}\""}, {"command": f"tmux new -d 'sleep 600; {tell} x'"}, {"command": f"awk 'BEGIN{{system(\"sleep 600; {tell} x\")}}'"},
                          {"commands": [{"command": "sleep 600"}, {"command": f"{tell} x"}]}, {"commands": ["ls", f"{spawn} --prompt x"]},
                          {"language": "python", "code": popen}, {"language": "javascript", "code": f"require('child_process').spawn('sh',['-c','sleep 600; {tell} x'],{{detached:true}})"},
                          {"command": f'python3 -c "{popen}"'}, {"command": f"python3 - <<'E'\n{popen}\nE"},
                          {"command": f"{tell} x", "run_in_background": True}, {"language": "shell", "code": f"{tell} x", "background": True}):
                self.assertEqual(self.run_hook("s-group", given), 2, given)
        with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
            for text in (*later[:3], later[5], later[7], later[8], later[10], *now):
                self.assertEqual(self.run_hook("s-group", {"command": text}), 0, text)

    def test_working_tools_serve_whoever_has_access_and_asked(self):
        # С152: the chat's setting switches the tools on; in every group the bridge then says whether people with access asked.
        outsider = "tools_asked_by_outsider: …"
        for said, data, expected, words in (
                ("", "chat", 2, "только этот чат"), ("", "insiders", 0, ""), ("", "internal", 0, ""), ("", None, 0, ""),
                (outsider, "insiders", 2, "someone without access"), (outsider, "internal", 2, "someone without access"), (outsider, None, 2, "someone without access"),
                ("tools_schedule_not_allowed: …", "insiders", 2, "in one line that the scheduled work was not done"),
                ("tools_asker_unknown: …", "internal", 2, "ask in a private chat"), ("unknown command", "internal", 2, "ask in a private chat")):
            with self.subTest(data=data, said=said), self.bridge_says(said):
                self.set_group(who="access", workingTools=data != "chat", **({"data": data} if data else {}))
                for session, tools in (("s-group", self.WORKING_TOOLS), ("s-child", self.WORKING_TOOLS[:4])):
                    for tool_input, tool in tools:
                        result = self.hook_result(session, tool_input, tool=tool)
                        self.assertEqual(result.returncode, expected, (session, tool, result.stderr))
                        self.assertIn(words, result.stderr)
                for tool_input, tool in self.OWN_TOOLS:
                    self.assertEqual(self.run_hook("s-group", tool_input, tool=tool), 0, tool)
                out = subprocess.check_output([sys.executable, self.hook, "--working-tools", "thr_group", self.data], text=True)
                self.assertEqual(out.strip(), "denied" if data == "chat" else "allowed")

    def test_switched_off_tools_close_connections_for_everyone(self):
        with self.bridge_says(""):
            self.set_group(who="access", workingTools=False)
            for tool_input, tool in self.WORKING_TOOLS:
                self.assertEqual(self.run_hook("s-group", tool_input, tool=tool), 0 if "kb_search" in tool else 2, tool)
            self.assertIn("switched off", self.hook_result("s-group", {}, tool="mcp__tracker__get_task_data").stderr)
            for tool_input, tool in self.WORKING_TOOLS[1:]:
                self.assertEqual(self.run_hook("s-owner", tool_input, tool=tool), 0, ("the owner's conversation", tool))

    def test_the_bridge_is_asked_about_the_thread_that_works_and_only_when_needed(self):
        asked = os.path.join(self.dir, "bb.asked")
        with self.bridge_says(""):
            self.set_group(who="access", data="insiders")
            self.run_hook("s-group", {"command": "ls"}); self.run_hook("s-group", {}, tool="mcp__context-mode__ctx_stats")
            self.assertFalse(os.path.exists(asked))
            self.run_hook("s-child", {"command": "bb tools search one; bb tools search two"})
            with open(asked) as f:
                self.assertEqual(f.read().split(), ["thr_child"])

    def test_an_answer_in_this_very_chat_is_waited_for_when_people_with_access_ask(self):
        watch = lambda chat: {"command": f"bb personal-assistant watch add --chat {chat} --mode shared --after 5 --until 24h --title 'Дата'"}
        for settings in ({"workingTools": False}, {"data": "chat"}, {"data": "insiders"}, {"data": "internal"}):
            self.set_group(who="access", **settings)
            with self.subTest(settings=settings), self.bridge_says(""):
                self.assertEqual(self.run_hook("s-group", watch(-100)), 0)
                self.assertEqual(self.run_hook("s-group", watch(-200)), 2, "another chat")
            with self.subTest(settings=settings, outsider=True), self.bridge_says("tools_asked_by_outsider: …"):
                self.assertEqual(self.run_hook("s-group", watch(-100)), 2)

    def common_folder(self):
        """A project folder the group, a private chat and the owner work in."""
        work = os.path.join(self.dir, "work")
        for d in (".claude/skills/demo", ".agents/skills/demo", ".claude/hooks", ".git/hooks", "docs"):
            os.makedirs(os.path.join(work, d))
        for f in ("AGENTS.md", "CLAUDE.md", ".mcp.json", ".claude/settings.json", ".claude/skills/demo/SKILL.md", ".agents/skills/demo/SKILL.md"):
            open(os.path.join(work, f), "w").close()
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
            con.execute("create table environments(id text primary key, path text)")
            con.execute("insert into environments values('e', ?)", (work,))
            con.execute("alter table threads add column environment_id text")
            con.execute("update threads set environment_id='e'")
            other = os.path.join(self.dir, "other")
            os.makedirs(os.path.join(other, ".git")); open(os.path.join(other, "AGENTS.md"), "w").close()
            con.execute("insert into environments values('o', ?)", (other,))
            con.execute("create table project_sources(project_id text, path text)")
            con.executemany("insert into project_sources values(?,?)", [("p-common", work), ("p-other", other), ("p-inside", work + "/docs")])
            if "project_id" not in [row[1] for row in con.execute("pragma table_info(threads)")]:
                con.execute("alter table threads add column project_id text")
            con.execute("update threads set project_id='p-common'")
            con.execute("update threads set environment_id='o' where id='thr_owner'")
        return work

    def test_rules_and_skills_change_when_a_person_with_access_asks(self):
        work, log = self.common_folder(), os.path.join(self.data, "plugins", "personal-assistant", "rule-changes.jsonl")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        rules = [("Bash", {"command": f"echo x >> {f}"}) for f in ("AGENTS.md", ".claude/skills/demo/SKILL.md", ".agents/skills/demo/run.sh")] + [
            ("Edit", {"file_path": work + "/AGENTS.md", "old_string": "a", "new_string": "b"}), ("Write", {"file_path": work + "/.claude/skills/new/SKILL.md", "content": "x"}),
            ("apply_patch", {"command": "*** Begin Patch\n*** Update File: AGENTS.md\n@@\n-a\n+b\n*** End Patch"})]
        settings = [("Bash", {"command": f"echo x > {f}"}) for f in (".mcp.json", ".claude/settings.json", ".claude/hooks/a.py", ".git/hooks/pre-commit", ".codex/config.toml")]
        mira = {"id": 102, "name": "Мира"}
        def tried(session, calls, code, said="", **settings_of_chat):
            self.set_group(who="access", **settings_of_chat)
            for tool, given in calls:
                got = self.hook_result(session, given, tool=tool, cwd=work)
                self.assertEqual(got.returncode, code, (session, tool, given, got.stderr))
                self.assertIn(said, got.stderr)
        with self.bridge_says(people=[mira]):
            for session in ("s-group", "s-child", "s-person"):
                tried(session, rules, 0)
                tried(session, settings, 2)
            with open(log, encoding="utf-8") as f:
                noted = [json.loads(line) for line in f]
            self.assertEqual({one["thread"] for one in noted}, {"thr_group", "thr_child", "thr_person"})
            self.assertEqual({json.dumps(one["asked"], ensure_ascii=False) for one in noted}, {json.dumps([mira], ensure_ascii=False)})
            self.assertIn(os.path.realpath(work + "/AGENTS.md"), {one["file"] for one in noted})
            size = os.path.getsize(log)
            tried("s-group", [("Edit", {"file_path": self.dir + "/other/AGENTS.md", "old_string": "a", "new_string": "b"}),
                              ("Bash", {"command": "echo x >> ../other/AGENTS.md"})], 2, "other projects' rules")
            tried("s-group", [("Bash", {"command": "echo x >> docs/AGENTS.md"})], 2, "other projects' rules")
            with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:   # standing in another project's folder does not make it one's own
                con.execute("insert into environments values('moved', ?)", (self.dir + "/other",))
                con.execute("update threads set environment_id='moved' where id='thr_group'")
            tried("s-group", [("Edit", {"file_path": self.dir + "/other/AGENTS.md", "old_string": "a", "new_string": "b"})], 2, "other projects' rules")
            with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
                con.execute("update threads set environment_id='e' where id='thr_group'")
            tried("s-group", [("Bash", {"command": "rm .claude/skills"}), ("Bash", {"command": "rm -r .claude"})], 2, "when the owner asks")
            tried("s-group", rules, 2, "when a person with access asks", workingTools=False)
            tried("s-group", rules, 2, "when a person with access asks", data="chat")
            os.remove(log); os.mkdir(log)
            tried("s-group", rules[:1], 2, "could not be written down")
            os.rmdir(log); tried("s-group", [("Bash", {"command": "rm .claude/skills/demo/SKILL.md"})], 0)
            size = os.path.getsize(log)
        with self.bridge_says(people=[mira, {"id": 7, "name": "Агент", "agent": True}]):
            tried("s-group", rules, 2, "when a person with access asks", data="internal")
        with self.bridge_says("tools_asked_by_outsider: …"):
            tried("s-group", rules, 2, "when a person with access asks"); tried("s-person", rules, 2, "when a person with access asks")
        with self.bridge_says():   # a bridge that does not name them
            tried("s-group", rules, 2, "when a person with access asks")
        self.assertEqual(os.path.getsize(log), size, "a refusal is not a change")

    def test_the_organisations_rules_above_an_employees_folder(self):
        top = os.path.join(self.common_folder(), "..", "org"); mine = os.path.realpath(top) + "/employees/one"
        for d in (top + "/.git", top + "/shared", mine):
            os.makedirs(d)
        open(top + "/shared/AGENTS.md", "w").close()
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
            con.execute("update environments set path=? where id='e'", (mine,))
            con.execute("update project_sources set path=? where project_id='p-common'", (mine,))
        line = {"command": "echo x >> ../../shared/AGENTS.md"}
        self.set_group(who="access")
        with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
            self.assertEqual(self.run_hook("s-group", line, cwd=mine), 0)
        with self.bridge_says("tools_asked_by_outsider: …"):
            self.assertEqual(self.run_hook("s-group", line, cwd=mine), 2)

    def test_a_chat_with_a_folder_of_its_own_works_by_the_employees_rules(self):
        work, own = self.common_folder(), os.path.join(self.dir, "talk")
        os.makedirs(work + "/.bb/hooks"); os.makedirs(own)
        for name in ("guest-thread-guard.py", "guest-thread-guard.json"):
            shutil.copy(os.path.join(os.path.dirname(self.hook), name), work + "/.bb/hooks/")
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
            con.execute("insert into environments values('talk', ?)", (own,)); con.execute("insert into project_sources values('p-talk', ?)", (own,))
            con.execute("update threads set environment_id='talk', project_id='p-talk' where id='thr_group'")
        self.set_group(who="access"); plain, self.hook = self.hook, work + "/.bb/hooks/guest-thread-guard.py"
        with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
            self.assertEqual(self.run_hook("s-group", {"command": f"echo x >> {work}/AGENTS.md"}, cwd=own), 0)
            self.assertEqual(self.run_hook("s-group", {"command": f"echo x >> {self.dir}/other/AGENTS.md"}, cwd=own), 2)
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:   # nobody but the group works in the employee's folder
            con.execute("update threads set environment_id=null"); con.execute("update threads set environment_id='e', project_id='p-common' where id='thr_group'")
        for said, code in (("tools_asked_by_outsider: …", 2), ("", 0)):
            with self.bridge_says(said, people=[] if said else [{"id": 102, "name": "Мира"}]):
                self.assertEqual(self.run_hook("s-group", {"command": "echo x >> AGENTS.md"}, cwd=work), code)
        self.hook = plain

    def test_the_rules_and_the_notes_of_a_conversations_own_folder(self):
        """С178: its AGENTS.md and local/notes.md act on everyone who writes there later; in a person's chat the notes are that person's."""
        self.common_folder()
        def patch_of(name):
            return {"command": f"apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: {name}\n@@\n-a\n+b\n*** End Patch\nEOF"}
        def tried(call, own):
            return self.run_hook("s-group", call, cwd=own, tool="Bash" if "command" in call else "Write" if "content" in call else "Edit")
        self.set_group(who="access")
        for name, notes in (("group-100", 2), ("person-100", 0)):
            own = os.path.join(self.dir, "conversations", name)
            for one in ("local/notes.md", "AGENTS.md", "docs/notes.md", "new/local/notes.md", "new.md"):
                os.makedirs(os.path.dirname(os.path.join(own, one)), exist_ok=True)
                with open(os.path.join(own, one), "w") as f:
                    f.write("a\n")
            with open(os.path.join(own, ".vallis-conversation.json"), "w") as f:
                json.dump({"installation": os.path.join(self.dir, "employees", "alpha")}, f)
            with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
                con.execute("insert or replace into environments values('talk', ?)", (own,)); con.execute("insert into project_sources values('p-talk', ?)", (own,))
                con.execute("update threads set environment_id='talk', project_id='p-talk' where id='thr_group'")
            full = os.path.join(own, "local/notes.md")
            ordinary = [{"command": line} for line in ("cat local/notes.md", "echo x >> docs/notes.md", "cp new.md local/", "echo x > local/other.md")]
            of_notes = [*({"command": line} for line in (
                "echo x >> local/notes.md", "sed -i s/a/b/ local/notes.md", "mv new.md local/notes.md", "cp new.md local/notes.md", "cp docs/notes.md local/",
                "cp -r new/local .", "cd local && echo x > notes.md", "rm -r local", "mv local old")),
                patch_of("local/notes.md"), {"file_path": full, "content": "x"}, {"file_path": full, "old_string": "a", "new_string": "b"}]
            with self.bridge_says("tools_asked_by_outsider: …"):
                for call in ordinary:
                    self.assertEqual(tried(call, own), 0, (name, call))
                for call in of_notes:
                    self.assertEqual(tried(call, own), notes, (name, call))
                for call in ({"command": "echo x >> AGENTS.md"}, patch_of("AGENTS.md")):
                    self.assertEqual(tried(call, own), 2, (name, call))
            with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
                for call in (*ordinary, *of_notes, {"command": "echo x >> AGENTS.md"}):
                    self.assertEqual(tried(call, own), 0, (name, call))

    def test_a_rules_file_named_by_a_variable_is_that_file(self):
        work = self.common_folder(); os.makedirs(work + "/team")
        def noted():
            path = Path(self.data, "plugins", "personal-assistant", "rule-changes.jsonl")
            return path.read_text().count("\n") if path.exists() else 0
        rules = ("f=AGENTS.md; echo x >> $f", 'f=team/AGENTS.md; echo x >> "$f"', "d=team; echo x >> $d/AGENTS.md", "for f in AGENTS.md b.md; do echo x >> $f; done",
                 "f=team/AGENTS.md\nif [ \"$(tail -1 \"$f\")\" != 'строка' ]; then\n  printf '%s\\n' 'строка' >> \"$f\"\nfi\ntail -1 \"$f\"",
                 "f=$(mktemp); f=AGENTS.md; echo x >> $f", 'n=AGENTS.md; f=team/$n; echo x >> "$f"', 'n=AGENTS; e=.md; f=team/$n$e; echo x >> "$f" # AGENTS.md', 'n=AGENTS; f=team/$n.md; echo x >> "$f" # AGENTS.md', 'f=team/AGENTS.md; sed -i s/a/b/ "$f"')
        plain = ("out=team/$(date +%s).txt; echo x > $out", 'out=team/$(date +%F).md; cat AGENTS.md; echo x > $out', 'out=team/$(date +%F).txt; cat AGENTS.md > "$out"', 'out=team/plan-$n.md; cat AGENTS.md > "$out"', 'f=team/notes.txt; cat AGENTS.md > "$f"', "f=$(mktemp); echo AGENTS.md > $f")
        self.set_group(who="access")
        for line in rules + plain:
            with self.subTest(line=line):
                with self.bridge_says("tools_asked_by_outsider: …"):
                    self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=work), 2 if line in rules else 0)
                before = noted()
                with self.bridge_says(people=[{"id": 102, "name": "Мира"}]):
                    self.assertEqual(self.run_hook("s-group", {"command": line}, cwd=work), 0)
                self.assertEqual(noted() > before, line in rules)

    def test_a_session_nobody_knows_has_no_connections(self):
        for variables in ({}, {"BB_HOST": "x"}):
            with patch.dict(os.environ, variables):
                self.assertEqual(self.run_hook("s-terminal", {"id": "1"}, tool="mcp__tracker__get_task"), 2)

    def test_the_conversations_own_number_is_read_and_not_given(self):
        for line, code in (("bb thread show $BB_THREAD_ID", 0), ("bb thread show \"${BB_THREAD_ID}\"", 0), ("printenv BB_THREAD_ID; bb status", 0),
                           ("export BB_THREAD_ID=thr_owner; bb status", 2), ("for BB_THREAD_ID in thr_owner; do bb status; done", 2),
                           ("export BB_THREAD_\"ID\"=thr_owner; bb status", 2), ('[ "$BB_THREAD_ID" = "$x" ] && bb status', 0),
                           ("sed -n '/BB_THREAD_ID/p' team/a.sh", 0), ("git log -S BB_THREAD_ID --oneline", 0), ("env | grep '^BB_' | sort", 0),
                           ("cat > team/n.md <<'EOF'\nПеременная BB_THREAD_ID — номер треда\nEOF", 0), ("python3 -c 'import os; print(\"BB_THREAD_ID\" in os.environ)'", 0),
                           ("python3 -c 'import os; print(os.environ[\"BB_THREAD_ID\"])'", 0), ("read BB_THREAD_ID < a.txt; bb status", 2), ("env -i bb status", 2),
                           ("python3 -c 'import os; os.environ[\"BB_THREAD_\"\"ID\"]=\"thr_owner\"; os.system(\"bb status\")'", 2)):
            self.assertEqual(self.run_hook("s-group", {"command": line}), code, line)

    def test_a_group_leaves_itself_work_for_later_as_a_schedule(self):
        self.set_group(who="access")
        for said, code in (("", 0), ("tools_asked_by_outsider: …", 2), ("tools_asker_unknown: …", 2)):
            with self.bridge_says(said):
                for line in ("bb thread queue create thr_group 'сверка'", "bb thread queue update thr_group qmsg_1 'другое'", 'bb thread tell "$BB_THREAD_ID" сверка',
                             "(sleep 90; bb thread queue create thr_group 'сверка') &"):
                    done = self.hook_result("s-group", {"command": line})
                    self.assertEqual(done.returncode, 2, line); self.assertIn("bb automation create", done.stderr)
                for line in ("bb thread queue create thr_child 'проверь'", "bb thread queue update thr_child qmsg_1 'проверь'"):
                    self.assertEqual(self.run_hook("s-group", {"command": line}), code, line)
                self.assertEqual(self.run_hook("s-owner", {"command": "bb thread queue create thr_owner 'сверка'"}), 0)
                for line in ("bb thread queue send thr_group qmsg_1", "U=update; bb thread queue $U thr_group qmsg_1 x", "bb thread queue group thr_group qmsg_1"):
                    self.assertEqual(self.run_hook("s-group", {"command": line}), 2, line)
                for line in ("bb thread queue list thr_group", "bb thread queue delete thr_group qmsg_1", "bb thread queue --help", "bb automation create --project proj_team --target-thread thr_group --name x --in 1h --prompt p"):
                    self.assertEqual(self.run_hook("s-group", {"command": line}), 0, line)

    def test_a_chat_kept_to_itself_searches_its_own_correspondence(self):
        own, other = "knowledge-catalog/knowledge-group-100.query", "knowledge-catalog/knowledge-group-200.query"
        self.set_group(who="access", data="chat")
        for name, code in ((own, 0), (other, 2), ("knowledge-catalog/knowledge-team.query", 2), ("knowledge-catalog/knowledge-group-1000.query", 2)):
            with self.subTest(name=name):
                self.assertEqual(self.run_hook("s-group", {"tool": name, "arguments": {"q": "срок"}}, tool="mcp__bb-bridge__tool_call"), code)
                self.assertEqual(self.run_hook("s-group", {"command": f"bb tools call {name} --args '{{\"q\":\"срок\"}}'"}), code)
        self.assertEqual(self.run_hook("s-group", {"command": f"bb tools call {own} --args '{{}}'; bb tools call {other} --args '{{}}'"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "bb tools search срок"}), 2)
        for line in (f"bb tools describe {own}", f"bb tools call {own} --json --args '{{}}'"):
            self.assertEqual(self.run_hook("s-group", {"command": line}), 0, line)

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
            for tail, code in (("--json 2>/dev/null", 0), ("--json >/dev/null 2>&1", 0), ("--json > /dev/null 2>&1", 0), ("--json &>/dev/null; echo $?", 0),
                               ("--json /dev/null", 2), ("--json 2>errors", 2), ("--json > x", 2), ("--json 2> /dev/null auto_owner", 2),
                               ("--json 2>/dev/null auto_owner", 2), ("--name x > auto_owner", 2), ("2>/dev/null --name auto_owner auto_owner", 2)):
                for start in ("update auto_mine --project proj_team --cron '0 * * * *' ", "pause auto_mine ", "delete auto_mine "):
                    with self.subTest(command=start + tail):
                        self.assertEqual(self.run_hook("s-group", {"command": "bb automation " + start + tail}), code)
            self.assertEqual(self.run_hook("s-group", {"command": "bb automation pause 2>/dev/null"}), 2)

    def test_a_script_that_runs_by_schedule_is_managed_by_whoever_asked_for_it(self):
        self.schedule_target("auto_script", None); self.schedule_target("auto_keys", None); self.schedule_target("auto_other", None)
        with sqlite3.connect(os.path.join(self.data, "plugins", "automations", "data.db")) as con:
            con.execute("alter table automations add column execution text"); con.execute("alter table automations add column created_by_thread_id text")
            con.execute("update automations set execution=?", (json.dumps({"mode": "script", "script": "true"}),))
            con.execute("update automations set execution=? where id='auto_keys'", (json.dumps({"mode": "script", "script": "true", "env": {"TOKEN": "x"}}),))
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.executemany("insert into state values(?,?)", [(f"schedule:req:5:script:{one}", "102") for one in ("auto_script", "auto_keys")])
        with open(os.path.join(self.dir, "bb"), "w") as f:
            f.write('#!/bin/sh\n[ "$1 $2" = "telegram-projects check-schedule-edit" ] || exit 1\ncase "$3" in auto_script|auto_keys) [ "$FIXTURE_APPROVED" = yes ];; *) exit 1;; esac\n')
        os.chmod(os.path.join(self.dir, "bb"), 0o700)
        for who in ("yes", "no"):
            with patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", ""), "FIXTURE_APPROVED": who}):
                for lines, code in ((("pause auto_script", "resume auto_script", "delete auto_script", "update auto_script --cron '0 * * * *' --timezone Europe/Moscow", "update auto_script --name x",
                                      "update auto_script --prompt x --target-thread thr_group", "show auto_script", "runs auto_script --limit 5", "runs auto_keys", "run auto_script"), 0 if who == "yes" else 2),
                                    (("update auto_script --prompt x", "update auto_script --prompt x --provider codex --model m", "update auto_script --script 'echo'",
                                      "update auto_script --script-file /tmp/x", "update auto_script --interpreter sh", "update auto_script --env-json '{}'", "run auto_other", "run auto_script auto_other",
                                      "update auto_script --prompt x --target-thread thr_owner", "show auto_keys", "show auto_other", "runs auto_other",
                                      "update auto_other --cron '0 * * * *'", "pause auto_other", "resume auto_other", "delete auto_other"), 2)):
                    for line in lines:
                        for tail in ("", " 2>/dev/null", " --json > /dev/null 2>&1"):
                            with self.subTest(who=who, line=line, tail=tail):
                                self.assertEqual(self.run_hook("s-group", {"command": "bb automation " + line + " --project proj_former" + tail}), code)
                self.assertEqual(self.run_hook("s-group", {"command": "BB_THREAD_ID=thr_owner bb automation show auto_script --project proj_former"}), 2)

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
        # С162: for resume and run the bridge is asked once more — whether this turn is about a failure of the schedule.
        for command, asked in ((update, [""]), ("bb automation delete auto_mine", ["--delete"]), ("bb automation resume auto_mine", ["", "--event resume", "--moved"]),
                               ("bb automation run auto_mine", ["", "--event run"])):
            with self.subTest(command=command):
                self.assertEqual(ask(command), (2, "Ask the owner to change it.", asked))
        # С181: a deletion is told to the bridge as such also after a leave to edit; one that does not know the word is asked as before.
        with open(stub, "w") as f:
            f.write('#!/bin/sh\necho "$*" >> "$FIXTURE_CALLS"\n[ "$FIXTURE_STOP" = old ] && [ "$4" = --delete ] && { echo "Usage: check-schedule-edit" >&2; exit 2; }\nexit 0\n')
        self.assertEqual(ask(update + " && bb automation delete auto_mine"), (0, "", ["", "--delete"]))
        self.assertEqual(ask("bb automation delete auto_mine", stop="old"), (0, "", ["--delete", ""]))
        with open(stub, "w") as f:
            f.write('#!/bin/sh\necho "$*" >> "$FIXTURE_CALLS"\n[ "$4" = --delete ] && { echo "Usage: check-schedule-edit" >&2; exit 2; }\n'
                    '[ "$4" = --stop ] && [ "$FIXTURE_STOP" = yes ] && exit 0\necho "$FIXTURE_SAYS" >&2; exit 1\n')
        self.assertEqual(ask("bb automation delete auto_mine"), (2, "Ask the owner to change it.", ["--delete", ""]), "the right asked for stays the same")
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

    def test_a_run_moves_its_own_schedule_within_what_was_allowed(self):
        # С143: the bridge knows whose run began the turn and until when it may be moved; here the exact command and the time it is asked about.
        now, late = "2026-12-25T17:20:00+03:00", "2027-01-15T09:00:00Z"
        self.schedule_target("auto_far", "thr_person")
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.executemany("insert into state values(?,?)", [(f"schedule:req:5:thr_group:{one}", "102") for one in ("auto_mine", "auto_far", "auto_owner")])
        stub, calls = os.path.join(self.dir, "bb"), os.path.join(self.dir, "calls")
        with open(stub, "w") as f:
            f.write(f"""#!/bin/sh
echo "$*" >> {calls}
case "$*" in
"telegram-projects check-schedule-edit auto_mine --move {now}"|"telegram-projects check-schedule-edit auto_far --move {now}") exit 0;;
"telegram-projects check-schedule-edit auto_mine --moved") [ "$FIXTURE_MOVED" = yes ] && exit 0; echo "schedule_move: Its time is past." >&2; exit 1;;
"telegram-projects check-schedule-edit auto_mine --stop") exit 0;;
*" --move {late}") echo "schedule_move: It may be moved until 28.12. Ask whoever set it." >&2; exit 1;;
esac
echo schedule_edit_requester_required >&2; exit 1
""")
        os.chmod(stub, 0o700)
        update = "bb automation update auto_mine --project proj_team "
        with patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", "")}):
            for session in ("s-group", "s-owner"):
                for line in (update + f"--at {now}", f"bb automation update --at={now} --project proj_team auto_mine --json", update + f"--at '{now}' 2>&1",
                             f"bb automation update auto_far --project proj_team --at {now}"):
                    self.assertEqual(self.run_hook(session, {"command": line}), 0, (session, line))
                for rest in ("--cron '20 17 25 12 *' --timezone Europe/Moscow", "--in 5m", "--at 17:20", "--at 2026-12-25T17:20:00", "--at $T", f"--at {now} --prompt x", f"--at {now} --name x",
                             f"--at {now} --target-thread thr_group", f"--at {now} --script-file ./x.sh", f"--at {now} --at {late}", f"--at {now} auto_owner", f"--at {now} --in 5m", "--prompt x"):
                    result = self.hook_result(session, {"command": update + rest})
                    self.assertEqual(result.returncode, 2, (session, rest))
                    self.assertEqual("with its offset" in result.stderr, rest != "--prompt x", (rest, result.stderr))
                self.assertNotIn("with its offset", self.hook_result(session, {"command": f"bb automation update auto_owner --project proj_team --at {now}"}).stderr)
                for line in (f"bb automation update auto_owner --project proj_team --at {now}", update + f"--at {now}; " + update + "--prompt x",
                             update + f"--at {now}; bb automation delete auto_mine --project proj_team", f"P='proj_team --name x'; bb automation update auto_mine --project $P --at {now}",
                             f"BB_THREAD_ID=thr_owner {update}--at {now}"):
                    self.assertEqual(self.run_hook(session, {"command": line}), 2, (session, line))
                result = self.hook_result(session, {"command": update + f"--at {late}"})
                self.assertEqual((result.returncode, result.stderr.strip()), (2, "It may be moved until 28.12. Ask whoever set it."))
                resume = "bb automation resume auto_mine --project proj_team"   # BB switched it off as its run began
                for moved, line, code, words in (("yes", resume, 0, ""), ("yes", resume + " auto_far", 2, ""), ("yes", "bb automation resume auto_far --project proj_team", 2, ""),
                                                 ("no", resume, 2, "Its time is past."), ("no", update + f"--at {now} && " + resume, 2, "by a separate call"),
                                                 ("yes", resume + "; bb automation run auto_mine --project proj_team", 2, "")):
                    with patch.dict(os.environ, {"FIXTURE_MOVED": moved}):
                        result = self.hook_result(session, {"command": line})
                    self.assertEqual(result.returncode, code, (session, moved, line))
                    self.assertIn(words, result.stderr, line)
        with open(calls) as f:
            self.assertEqual({line.split(" --move ")[1].strip() for line in f if " --move " in line}, {now, late})

    def test_the_bridge_is_asked_once_about_each_command(self):
        # It counts what it allows: a run after a failure, a move. Every question also takes time.
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("insert into state values(?,?)", ("schedule:req:5:thr_group:auto_mine", "102"))
        stub, calls = os.path.join(self.dir, "bb"), os.path.join(self.dir, "calls")
        with open(stub, "w") as f:
            f.write(f'#!/bin/sh\necho "$*" >> {calls}\ncase "$*" in *"--event run"|*--moved|*--move\\ *) exit 0;; esac\necho schedule_edit_requester_required >&2; exit 1\n')
        os.chmod(stub, 0o700)
        run, resume = "bb automation run auto_mine --project proj_team", "bb automation resume auto_mine --project proj_team"
        with patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", "")}):
            for session in ("s-group", "s-owner"):
                for line, asked in ((run, ["", "--event run"]), (run + " >/dev/null 2>&1; echo $?", ["", "--event run"]), (run + "; " + run, ["", "--event run"] * 2), (resume, ["", "--event resume", "--moved"]),
                                    ("bb automation update auto_mine --project $BB_PROJECT_ID --at 2026-12-28T09:00:00Z 2>&1 | tail -3", ["", "--move 2026-12-28T09:00:00Z"])):
                    open(calls, "w").close()
                    self.assertEqual(self.run_hook(session, {"command": line}), 0, (session, line))
                    with open(calls) as f:
                        self.assertEqual([one.split("auto_mine", 1)[1].strip() for one in f if "check-schedule-edit" in one], asked, (session, line))

    def test_a_command_inside_another_is_asked_about_in_the_owner_s_conversation_too(self):
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("insert into state values(?,?)", ("schedule:req:5:thr_group:auto_mine", "102"))
        stub = os.path.join(self.dir, "bb")
        with open(stub, "w") as f:
            f.write('#!/bin/sh\n[ "$FIXTURE_APPROVED" = yes ]\n')
        os.chmod(stub, 0o700)
        change = "bb automation update auto_mine --project proj_team --name x"
        for who, code in (("yes", 0), ("no", 2)):
            with patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", ""), "FIXTURE_APPROVED": who}):
                for line in (change, f"OUT=$({change}); echo $OUT", f"({change})", f"cd . && ({change} | tail -1)"):
                    self.assertEqual(self.run_hook("s-owner", {"command": line}), code, (who, line))
                for line in ("OUT=$(bb automation list --project proj_team); echo $OUT", "R=$(bb automation run $ID --project proj_team --json); echo $R"):
                    self.assertEqual(self.run_hook("s-owner", {"command": line}), 0, line)

    def test_where_the_output_of_a_schedule_command_goes_is_judged_by_itself(self):
        closed = os.path.join(self.data, "thread-storage", "thr_owner", "x.txt")
        for line, code in (("pause auto_mine >/dev/null 2>&1", 0), ("runs auto_mine --limit 3 >runs.txt", 0), ("runs auto_mine --limit 3 > runs.txt 2> errors.txt", 0),
                           (f"runs auto_mine --limit 3 > {closed}", 2), ("pause auto_mine > auto_owner", 2), ("runs auto_mine > --project proj_team", 2), ("pause auto_mine > x auto_owner", 2), ("update auto_mine --name '>n' auto_owner", 2), ("update auto_mine --name '> 100'", 0), (f"runs auto_mine --limit 3 >{closed}", 2), ("pause auto_owner >/dev/null", 2)):
            self.assertEqual(self.run_hook("s-group", {"command": "bb automation " + line}, cwd=self.dir), code, line)

    def test_a_stop_is_told_to_the_bridge_beside_another_change(self):
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("insert into state values(?,?)", ("schedule:req:5:thr_group:auto_mine", "102"))
        stub, calls = os.path.join(self.dir, "bb"), os.path.join(self.dir, "calls")
        with open(stub, "w") as f:
            f.write(f'#!/bin/sh\necho "$*" >> {calls}\n')
        os.chmod(stub, 0o700)
        with patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", "")}):
            self.assertEqual(self.run_hook("s-group", {"command": "bb automation update auto_mine --name x --project proj_team; bb automation pause auto_mine --project proj_team"}), 0)
        with open(calls) as f:
            self.assertIn("telegram-projects check-schedule-edit auto_mine --stop\n", f.readlines())

    def test_leave_to_pause_reaches_a_schedule_of_another_target_only_for_the_pause(self):
        spec = importlib.util.spec_from_file_location("schedule_stop_guard", HOOK)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as bridge:
            bridge.execute("insert into state values(?,?)", ("schedule:req:5:thr_origin:auto_owner", "102"))
        ok = SimpleNamespace(returncode=0, stderr="")
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as db:
            for granted, reach in (("pause", {"pause"}), ("update", {"pause", "update", "delete", "resume", "run"})):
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
                        self.assertEqual(verify.call_args.args[0][2:], ["check-schedule-edit", "auto_owner", *(["--delete"] if verb == "delete" else [])])
                        self.assertEqual(verify.call_args.kwargs["env"]["BB_THREAD_ID"], thread)
                        if allowed:
                            self.assertTrue(guard.guest_bb_allowed(args, scope))
                            self.assertTrue(guard.guest_bb_allowed(["automation", "update", "auto_owner", "--target-thread", "thr_child"], scope))
                            self.assertFalse(guard.guest_bb_allowed(["automation", "update", "auto_owner", "--target-thread", "thr_owner"], scope))
                            self.assertTrue(guard.guest_bb_allowed(["automation", "run", "auto_owner"], scope))
                            self.assertFalse(guard.guest_bb_allowed(["automation", "run", "auto_unknown"], scope))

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
        # The conversation's own thread and project may be written as BB's variables.
        ok('bb automation create --project "$BB_PROJECT_ID" --target-thread "$BB_THREAD_ID" --name "c-1: сверить оплату" --in 1h --prompt "Проверь дату по делу c-1."')
        ok("bb automation create --project ${BB_PROJECT_ID} --target-thread ${BB_THREAD_ID} --name x --in 1h --prompt p")
        no('bb automation create --project "$BB_PROJECT_ID_2" --target-thread "$BB_THREAD_ID" --name x --in 1h --prompt p')
        no('BB_PROJECT_ID=proj_former; bb automation create --project "$BB_PROJECT_ID" --target-thread "$BB_THREAD_ID" --name x --in 1h --prompt p')
        missing = self.hook_result("s-group", {"command": "bb automation create --name x --in 1h --prompt p"})
        self.assertEqual(missing.returncode, 2)
        self.assertIn("--project proj_team --target-thread thr_group", missing.stderr)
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

    def test_the_mark_reads_whole_while_several_guards_write_it(self):
        """Two hooks run for one command: the mark of one is never mixed with the other's."""
        spec = importlib.util.spec_from_file_location("mark_guard", HOOK)
        guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)
        env = {"XDG_RUNTIME_DIR": self.dir, "BB_DATA_DIR": self.data}
        with patch.dict(os.environ, env), patch.object(guard, "CACHE_SECONDS", -1), patch.object(guard, "data_dir_setting", return_value=self.data), \
                patch.object(guard, "calling_thread", return_value="thr_group"), patch.object(guard, "guest_thread", return_value=True), \
                patch.object(guard, "open_ro", return_value=object()), patch.object(guard.time, "time", side_effect=itertools.cycle([1.5, 1700000000.123456, 17.25])):
            path, broken, stop = guard.cache_path("thr_group"), [], threading.Event()
            guard.is_guest({})
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

            def write():
                while not stop.is_set():
                    guard.is_guest({})
            writers = [threading.Thread(target=write) for _ in range(4)]
            for one in writers:
                one.start()
            try:
                for _ in range(4000):
                    with open(path) as f:
                        text = f.read()
                    try:
                        self.assertEqual(set(json.loads(text)), {"at", "guest"})
                    except ValueError:
                        broken.append(text)
            finally:
                stop.set()
                for one in writers:
                    one.join()
            self.assertEqual(broken, [])
            self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("bb-guest-guard-")], [os.path.basename(path)])   # nothing is left behind
            # A link put in its place is replaced, what it points to is not written.
            victim = os.path.join(self.dir, "victim"); open(victim, "w").close()
            os.unlink(path); os.symlink(victim, path); guard.is_guest({})
            self.assertFalse(os.path.islink(path)); self.assertEqual(os.path.getsize(victim), 0)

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

    def test_every_key_the_reading_note_names_is_open_to_the_reading_turn(self):
        spec = importlib.util.spec_from_file_location("guest_guard_note", HOOK)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with open(os.path.join(os.path.dirname(HOOK), "..", ".bb", "skills", "recall-topic", "reader.md"), encoding="utf-8") as f:
            named = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", f.read()))
        reads = guard.RECALL_READS
        self.assertIn("--replies-to", named)
        # `--newest` is of the knowledge search, `--guest` of the list of people, `--json` changes only how it is printed.
        self.assertEqual(named - reads[("bb", "telegram-projects", "search-history")] - {"--newest", "--guest", "--json"}, set())
        self.assertIn("--newest", reads[("vallis-knowledge", "search-all")])

    def test_a_reading_turn_only_looks_and_what_it_saw_stays_with_it(self):
        ask = {"command": "bb personal-assistant recall 'что решили по смете?' --wait 60"}
        log = {"command": "bb thread log thr_child"}
        search = {"command": "vallis-knowledge search-all 'смета' --json"}
        self.assertEqual([self.run_hook("s-group", ask), self.run_hook("s-group", log), self.run_hook("s-child", search)], [0, 0, 2])
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("insert into state values('reader:thread:thr_child', ?)", (json.dumps({"conversation": "thr_group", "owner": False}),))
        for line in ("bb thread log thr_child", "bb thread output thr_child", "bb thread tell thr_child x", "bb thread fork thr_child", "bb thread log --thread=thr_child"):
            self.assertEqual(self.run_hook("s-group", {"command": line}), 2, line)
            self.assertEqual(self.run_hook("s-owner", {"command": line}), 0, line)
        for line in ("bb telegram-projects search-history 'смета & план' --last 20 --json", "bb telegram-projects search-history --around -1001:55 --near 5 2>&1",
                     "bb telegram-projects search-history --replies-to -1001:55 --last 200",
                     "bb telegram-projects search-history --short --chat -1001 --from 2026-12-20", "bb telegram-projects search-history --short --chat -1001 --from 2026-12-20 --to 5123",
                     search["command"], 'bb personal-assistant trace find "смета"', "bb personal-assistant case find смета", "bb personal-assistant team --guest"):
            self.assertEqual(self.run_hook("s-child", {"command": line}), 0, line)
        for line in ("bb telegram-projects search-history x > a", "bb telegram-projects search-history x | tee a", "bb telegram-projects search-history x; ls",
                     "bb telegram-projects search-history x\nls", 'bb telegram-projects search-history "$(cat a)"', "bb telegram-projects search-history --file -1:5",
                     "bb telegram-projects search-history --replies-to -1001:55 --last 200 | tee a", "bb telegram-projects search-history --replies-to -1001:55 --file -1001:5",
                     "bb telegram-projects search-history --short --chat -1001 --from 2026-12-20 | tee a", "bb telegram-projects search-history --short --chat -1001 --to 5123 > a",
                     "bb telegram-projects search-history --short --chat -1001 --file -1001:5",
                     "bb telegram-projects send --text x", "bb thread tell thr_group x", "bb personal-assistant trace add x", "bb personal-assistant case find x --all",
                     "bb personal-assistant team", "echo x > note.md", "ls", "vallis-knowledge sync"):
            self.assertEqual(self.run_hook("s-child", {"command": line}), 2, line)
        for tool, given in (("Write", {"file_path": os.path.join(self.dir, "a.md"), "content": "x"}), ("mcp__bb-bridge__telegram_group_followup", {"text": "x"}),
                            ("apply_patch", {"command": "*** Begin Patch\n*** Add File: a\n+x\n*** End Patch"}), ("Agent", {"prompt": "x"}),
                            ("SendMessage", {"to": "x", "message": "x"}), ("CronCreate", {"cron": "* * * * *", "prompt": "x"}), ("WebSearch", {"query": "x"})):
            self.assertEqual(self.run_hook("s-child", given, tool=tool), 2, tool)
        self.assertEqual(self.run_hook("s-group", {"prompt": "x"}, tool="Agent"), 0)
        # What it reads for says the bridge's record, wherever the turn was started; the owner's own reading turn has the owner's rights.
        for owner, code in ((False, 2), (True, 0)):
            with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
                con.execute("delete from state where key='reader:thread:thr_owner'")
                con.execute("insert into state values('reader:thread:thr_owner', ?)", (json.dumps({"conversation": "thr_x", "owner": owner}),))
            self.assertEqual(self.run_hook("s-owner", {"command": "echo x > a"}), code)
            self.assertEqual(self.run_hook("s-owner", {"command": "bb telegram-projects search-history x"}), 0)

    def test_every_command_of_the_knowledge_layer_is_closed_to_a_guest(self):
        for line in ("vallis-knowledge sources", "vallis-knowledge search-all x", "/usr/local/bin/vallis-knowledge zones", "timeout 5 vallis-knowledge 'zones'",
                     "ls && vallis-knowledge", "vallis-knowledge team"):
            self.assertEqual(self.run_hook("s-group", {"command": line}), 2, line)
            self.assertEqual(self.run_hook("s-owner", {"command": line}), 0, line)
        for line in ("grep vallis-knowledge AGENTS.md", "echo 'vallis-knowledge sources'"):
            self.assertEqual(self.run_hook("s-group", {"command": line}), 0, line)

    def test_the_knowledge_layer_is_asked_through_the_catalog(self):
        self.assertEqual(self.run_hook("s-group", {"command": "ls ~/vallis-knowledge"}), 2)
        self.assertEqual(self.run_hook("s-group", {"command": "bb tools search знания"}), 0)
        self.assertEqual(self.run_hook("s-group", {"command": "echo vallis-knowledge"}), 0)
        self.assertEqual(self.run_hook("s-owner", {"command": "ls ~/vallis-knowledge"}), 0)


if __name__ == "__main__":
    unittest.main()
