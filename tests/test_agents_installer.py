"""deploy/agents/install-agent.sh: login units follow login.env, `update` refreshes the server's shared parts only.

The script runs with BB_AGENTS_ROOT pointing at a temporary folder: files go there, systemctl and nft calls are
written to systemctl.log instead of being run."""
import os, subprocess, tempfile, unittest
from pathlib import Path

AGENTS = Path(__file__).resolve().parent.parent / "deploy" / "agents"
SCRIPT = AGENTS / "install-agent.sh"


class AgentsInstaller(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "etc" / "bb-agents").mkdir(parents=True)
        self.units = self.root / "etc" / "systemd" / "system"

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.root)], check=True)

    def run_script(self, *args, ok=True):
        env = {**os.environ, "BB_AGENTS_ROOT": str(self.root)}
        log = self.root / "systemctl.log"
        log.unlink(missing_ok=True)
        done = subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True)
        if ok:
            self.assertEqual(done.returncode, 0, done.stderr)
        return done, (log.read_text() if log.exists() else "")

    def login_env(self, text):
        (self.root / "etc" / "bb-agents" / "login.env").write_text(text)

    def test_update_refreshes_shared_parts_without_agents(self):
        self.login_env("LOGIN_USER=root\nCODEX_SOURCE=/root/.codex/auth.json\n")
        done, log = self.run_script("update")
        lib = self.root / "usr" / "local" / "lib" / "bb-agents"
        for name in ("agent-exec", "runner", "firewall.sh", "codex-proxy.mjs", "login-keeper.sh", "codex-refresh.mjs"):
            self.assertEqual((lib / name).read_bytes(), (AGENTS / name).read_bytes(), name)
        self.assertEqual((lib / "shim" / "codex").read_bytes(), (AGENTS / "dispatch").read_bytes())
        self.assertIn("firewall.sh apply", log)                      # the firewall is applied again
        self.assertEqual(sorted(p.name for p in lib.iterdir()),      # no agent folder, no sudoers rule
                         ["agent-exec", "codex-proxy.mjs", "codex-refresh.mjs", "firewall.sh", "login-keeper.sh",
                          "runner", "shim"])
        self.assertFalse((self.root / "etc" / "sudoers.d").exists())
        service = (self.units / "bb-agents-login.service").read_text()
        self.assertIn("ExecStart=/usr/local/lib/bb-agents/login-keeper.sh publish", service)

    def test_watch_unit_names_the_login_files(self):
        self.login_env("CODEX_SOURCE=/root/.codex/auth.json\nCLAUDE_SOURCE=/root/.claude/.credentials.json\n")
        _, log = self.run_script("update")
        path = (self.units / "bb-agents-login.path").read_text()
        self.assertIn("[Path]\nPathChanged=/root/.codex/auth.json\nPathChanged=/root/.claude/.credentials.json\n"
                      "[Install]", path)
        self.assertIn("enable bb-agents-login.path", log)

    def test_broken_watch_unit_is_rewritten_from_the_settings(self):
        # Written by an earlier installer before login.env named the login file: [Path] without PathChanged.
        self.units.mkdir(parents=True)
        for name in ("service", "timer"):
            (self.units / f"bb-agents-login.{name}").write_text("old\n")
        (self.units / "bb-agents-login.path").write_text(
            "[Unit]\nDescription=x\n[Path]\n[Install]\nWantedBy=multi-user.target\n")
        self.login_env("LOGIN_USER=root\nCODEX_SOURCE=/root/.codex/auth.json\n")
        _, log = self.run_script("update")
        self.assertIn("PathChanged=/root/.codex/auth.json", (self.units / "bb-agents-login.path").read_text())
        for call in ("daemon-reload", "reset-failed bb-agents-login.path", "restart bb-agents-login.path"):
            self.assertIn(call, log)

    def test_without_login_files_there_is_no_watch_unit(self):
        self.units.mkdir(parents=True)
        (self.units / "bb-agents-login.path").write_text("[Unit]\n[Path]\n[Install]\n")
        _, log = self.run_script("update")                           # no login.env at all
        self.assertFalse((self.units / "bb-agents-login.path").exists())
        self.assertIn("disable --now bb-agents-login.path", log)
        self.assertIn("enable --now bb-agents-login.timer", log)     # the timer still publishes the login

    def test_second_run_changes_nothing(self):
        self.login_env("CODEX_SOURCE=/root/.codex/auth.json\n")
        self.run_script("update")
        _, log = self.run_script("update")
        self.assertNotIn("daemon-reload", log)
        self.assertNotIn("restart", log)

    def test_refresh_mode_comes_from_the_settings(self):
        self.login_env("CODEX_SOURCE=/root/.codex/auth.json\nLOGIN_REFRESH=1\n")
        self.run_script("update")
        self.assertIn("login-keeper.sh refresh", (self.units / "bb-agents-login.service").read_text())

    def test_refresh_mode_of_an_earlier_unit_is_kept_without_the_setting(self):
        self.units.mkdir(parents=True)
        (self.units / "bb-agents-login.service").write_text(
            "[Unit]\n[Service]\nType=oneshot\nExecStart=/usr/local/lib/bb-agents/login-keeper.sh refresh\n")
        self.login_env("CODEX_SOURCE=/root/.codex/auth.json\n")
        self.run_script("update")
        self.assertIn("login-keeper.sh refresh", (self.units / "bb-agents-login.service").read_text())
        self.login_env("CODEX_SOURCE=/root/.codex/auth.json\nLOGIN_REFRESH=0\n")   # the setting wins
        self.run_script("update")
        self.assertIn("login-keeper.sh publish", (self.units / "bb-agents-login.service").read_text())

    def test_wrong_calls_are_refused(self):
        done, _ = self.run_script("upgrade", "agent-a", ok=False)
        self.assertEqual(done.returncode, 64)
        done, _ = self.run_script("install", "agent-a", ok=False)        # install needs the agents' BB account
        self.assertEqual(done.returncode, 64)
        self.assertIn("--bb-user", done.stderr)


class Firewall(unittest.TestCase):
    def test_only_new_connections_are_marked(self):
        text = (AGENTS / "firewall.sh").read_text()
        self.assertIn("@marked_uids ct state new meta mark set", text)
        self.assertIn("remove-port)", text)


if __name__ == "__main__":
    unittest.main()
