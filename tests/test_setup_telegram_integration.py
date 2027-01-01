"""Exercise the setup.py host step against a clean filesystem without touching systemd or Telegram."""
import contextlib
import importlib.util
import io
import json
import os
import runpy
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import setup
import tools

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("telegram_host_setup", setup.TELEGRAM_HOST_STEP)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class TelegramSetupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = Path(tmp.name)
        for path in ("etc/systemd/system", "var/lib", "opt", "usr/local/bin"):
            (self.host / path).mkdir(parents=True)
        self.config = self.host / "etc/vallis-integrations"
        self.units = self.host / "etc/systemd/system"
        self.key = self.config / "telegram.key"
        self.app = self.config / "telegram-app.env"
        self.status = self.host / "usr/local/bin/vallis-tg-status"
        self.data = self.host / "var/lib/vallis-integrations/telegram"
        self.calls = []
        self.active = False
        self.bb_user = SimpleNamespace(pw_name="example-bb", pw_uid=50001)
        self.other_bb = SimpleNamespace(pw_name="other-bb", pw_uid=50002)
        self.active_sockets = set()
        self.service_accounts = []
        self.imports = []
        self.refuse_import = False
        self.service_user = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.multiple(installer, HOST=self.host, ROOT_OWNER=(os.getuid(), os.getgid()),
                                                run=self.run_host, systemctl=self.systemctl,
                                                service_account=self.get_service_account))
        self.stack.enter_context(patch.object(installer.os, "geteuid", return_value=0))
        self.root_bb = SimpleNamespace(pw_name="root", pw_uid=0)
        self.stack.enter_context(patch.object(installer.pwd, "getpwnam", side_effect={
            "example-bb": self.bb_user, "other-bb": self.other_bb, "root": self.root_bb,
        }.__getitem__))
        self.stack.enter_context(contextlib.redirect_stdout(self.stdout))
        self.stack.enter_context(contextlib.redirect_stderr(self.stderr))

    def get_service_account(self, name):
        self.service_accounts.append(name)
        return self.service_user

    def systemctl(self, *args):
        self.calls.append(args)
        if args[:2] == ("enable", "--now"):
            self.active_sockets.add(args[2])
            self.active = installer.SOCKET in self.active_sockets

    def run_host(self, *args, **kwargs):
        cmd = tuple(map(str, args))
        self.calls.append(cmd)
        if cmd[:2] == ("/usr/sbin/runuser", "-u"):
            uid = installer.pwd.getpwnam(cmd[2]).pw_uid
            record = json.loads((self.host / installer.CLIENT_DIR / f"{uid}.json").read_text())
            self.assertIn(installer.instance_files(record["instance"])[0], self.active_sockets)
            self.assertEqual(cmd[3:], ("--", str(self.status)))
        elif "service.import_session" in cmd:
            self.imports.append(cmd)
            if self.refuse_import:
                raise subprocess.CalledProcessError(1, cmd)
            record = Path(cmd[cmd.index("--record") + 1])
            if "--give-back" in cmd:
                record.unlink()
            else:
                record.write_text("{}")
                record.chmod(0o600)
        elif cmd[-1].endswith("/telegram-app.env"):
            # Run the actual credential parsers, with only fictitious credentials.
            subprocess.run([sys.executable, *cmd[1:]], check=True, **kwargs)
        elif cmd[1:4] == ("-I", "-m", "venv"):
            venv = Path(cmd[-1])
            (venv / "bin").mkdir(parents=True)
            (venv / "bin/python").symlink_to(sys.executable)
            (venv / "bin/tool").touch(mode=0o700)
            (venv / "pyvenv.cfg").touch()

    def setup(self, host="https://telegram.example.org", *, instance=None, user="example-bb"):
        args = ["--bb-user", user, "--public-origin", host]
        if instance is not None:
            args += ["--instance", instance]
        return installer.main(args)

    def supply_app_credentials(self, app=None):
        app = app or self.app
        app.write_text("TELEGRAM_API_ID=12345\nTELEGRAM_API_HASH=" + "a" * 32 + "\n")
        app.chmod(0o600)

    def named_config(self, name):
        return self.config / "telegram-instances" / name

    def record(self, user):
        return json.loads((self.host / installer.CLIENT_DIR / f"{user.pw_uid}.json").read_text())

    def test_two_instances_and_idempotent_reruns(self):
        a, b = dict(instance="alpha"), dict(instance="beta", user="other-bb", host="https://other.example.org")
        with socket.socket() as unrelated:
            unrelated.bind(("127.0.0.1", 0))
            first = unrelated.getsockname()[1] - 1
            with patch.object(installer, "WIZARD_PORT", first):
                self.assertEqual(self.setup(**a), 1)
                self.assertEqual(self.setup(**b), 1)
        self.assertFalse(self.active_sockets)
        for name in ("alpha", "beta"):
            self.supply_app_credentials(self.named_config(name) / "telegram-app.env")
        for args in (a, b):
            self.assertEqual(self.setup(**args), 0)
        self.assertEqual(set(self.service_accounts), {"vallis-tg-alpha", "vallis-tg-beta"})
        self.assertEqual(self.active_sockets, {"vallis-tg@alpha.socket", "vallis-tg@beta.socket"})
        alpha, beta = (self.record(user) for user in (self.bb_user, self.other_bb))
        self.assertNotEqual(alpha["wizardPort"], beta["wizardPort"])
        self.assertNotIn(first + 1, (alpha["wizardPort"], beta["wizardPort"]))
        self.assertNotEqual(alpha["socketPath"], beta["socketPath"])
        self.assertNotEqual(alpha["publicOrigin"], beta["publicOrigin"])
        for record, user in ((alpha, "example-bb"), (beta, "other-bb")):
            name = record["instance"]
            unit = self.units / f"vallis-tg@{name}.socket.d/10-vallis.conf"
            self.assertIn(f"SocketUser={user}", unit.read_text())
            unit = self.units / f"vallis-tg@{name}.service.d/10-vallis.conf"
            self.assertIn(f"VALLIS_TG_CLIENT_USER={user}", unit.read_text())
            conf = self.named_config(name)
            self.assertIn(f'VALLIS_TG_WIZARD_PORT={record["wizardPort"]}', (conf / "telegram-wizard.env").read_text())
            state = self.host / "var/lib/vallis-integrations/telegram-instances" / name
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
            (state / "shared.enc").write_bytes(name.encode())
            for filename in ("telegram.key", "telegram-app.env"):
                self.assertEqual(stat.S_IMODE((conf / filename).stat().st_mode), 0o600)
        self.assertNotEqual(*(self.named_config(n).joinpath("telegram.key").read_bytes() for n in ("alpha", "beta")))
        self.assertTrue((self.units / "vallis-tg@.service").is_file())
        self.assertFalse((self.units / installer.SERVICE).exists())
        files = [p for p in self.host.rglob("*") if p.is_file()]
        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in files}
        before = snapshot()
        self.calls.clear()
        for args in (b, a):
            self.assertEqual(self.setup(**args), 0)
        self.assertEqual(snapshot(), before)
        self.assertFalse(any({"try-restart", "stop", "pip", "venv"}.intersection(c) for c in self.calls))
        self.assertEqual(self.setup(host="https://new.example.org", **a), 0)
        self.assertIn(("try-restart", "vallis-tg@alpha.service"), self.calls)
        self.assertNotIn(("try-restart", "vallis-tg@beta.service"), self.calls)
        self.assertEqual(self.record(self.other_bb), beta)

    def test_a_moved_in_session_without_sign_in_page_under_root_bb_and_its_rollback(self):
        session = self.host / "srv/assistant/70000000000.session"  # old layouts name the file by the phone number
        session.parent.mkdir(parents=True)
        session.write_bytes(b"sqlite")
        old_env = self.host / "srv/assistant/.env"
        old_env.write_text("TG_API_ID=12345\nTG_API_HASH=" + "b" * 32 + "\n")
        if os.getuid() == 0:  # the test itself runs as root: the service account must still differ from BB
            self.service_user = SimpleNamespace(pw_uid=65534, pw_gid=65534)
        base = ["--bb-user", "root", "--no-sign-in", "--instance", "pa"]
        self.assertEqual(installer.main(base), 1)
        self.assertIn("--allow-root-bb", self.stderr.getvalue())
        self.assertFalse(self.config.exists())
        with self.assertRaises(SystemExit):
            installer.main(["--bb-user", "root", "--allow-root-bb", "--instance", "pa", "--import-session", str(session),
                            "--public-origin", "https://telegram.example.org"])
        move_in = base + ["--allow-root-bb", "--import-session", str(session), "--app-credentials-from", str(old_env),
                          "--all-chats"]
        # A refused move (the file is held, another account...) names no path: the file name can be a phone number.
        self.refuse_import = True
        self.assertEqual(installer.main(move_in), 1)
        self.assertIn("not moved in", self.stderr.getvalue())
        self.assertNotIn("70000000000", self.stderr.getvalue() + self.stdout.getvalue())
        self.refuse_import = False
        self.calls.clear()
        self.imports.clear()
        self.assertEqual(installer.main(move_in), 0, self.stderr.getvalue())
        record = self.record(self.root_bb)
        self.assertIsNone(record["publicOrigin"])
        self.assertIsNone(record["wizardPort"])
        conf = self.named_config("pa")
        self.assertEqual((conf / "telegram-wizard.env").read_text(), "VALLIS_TG_WIZARD=off\n")
        app = (conf / "telegram-app.env").read_text()
        self.assertIn("TELEGRAM_API_ID=12345", app)
        self.assertEqual(stat.S_IMODE((conf / "telegram-app.env").stat().st_mode), 0o600)
        self.assertNotIn("Caddy", self.stdout.getvalue())
        self.assertNotIn("b" * 32, self.stdout.getvalue() + self.stderr.getvalue())
        # The service is stopped before the session moves, and the socket comes up after it.
        stop = self.calls.index(("stop", "vallis-tg@pa.service", "vallis-tg@pa.socket"))
        moved = self.calls.index(self.imports[0])
        start = self.calls.index(("enable", "--now", "vallis-tg@pa.socket"))
        self.assertLess(stop, moved)
        self.assertLess(moved, start)
        self.assertIn("--all-chats", self.imports[0])
        self.assertEqual(self.imports[0][self.imports[0].index("--session-file") + 1], str(session))
        self.assertTrue((self.host / "usr/local/bin/vallis-tg-call").is_file())
        # A second move-in is refused before anything stops.
        self.calls.clear()
        self.assertEqual(installer.main(move_in), 1)
        self.assertIn("already moved", self.stderr.getvalue())
        self.assertFalse(any("stop" in c for c in self.calls))
        # Rollback: socket disabled, service stopped, the session given back, the BB account unbound.
        self.assertEqual(installer.main(base + ["--allow-root-bb", "--give-back-session"]), 0, self.stderr.getvalue())
        self.assertIn(("disable", "--now", "vallis-tg@pa.socket"), self.calls)
        self.assertIn("--give-back", self.imports[-1])
        self.assertFalse((self.host / installer.CLIENT_DIR / "0.json").exists())
        self.assertFalse((conf / "imported-session.json").exists())

    def test_refuses_duplicate_uid_name_and_origin_during_initial_setup(self):
        self.assertEqual(self.setup(instance="alpha"), 1)  # reserves the binding before activation
        for args, reason in (
            (dict(instance="beta"), "already bound"),
            (dict(instance="alpha", user="other-bb", host="https://other.example.org"), "another client"),
            (dict(instance="beta", user="other-bb"), "HTTPS origin"),
        ):
            self.stderr.truncate(0)
            self.stderr.seek(0)
            self.assertEqual(self.setup(**args), 1)
            self.assertIn(reason, self.stderr.getvalue())
        self.assertFalse(self.named_config("beta").exists())
        # Even if the UID record is lost, the managed socket's existing owner still pins the state.
        (self.host / installer.CLIENT_DIR / f"{self.bb_user.pw_uid}.json").unlink()
        self.assertEqual(self.setup(instance="alpha", user="other-bb", host="https://other.example.org"), 1)
        self.assertIn("another client", self.stderr.getvalue())

    def test_legacy_and_named_coexist_without_rewriting_legacy(self):
        self.assertEqual(self.setup(), 1)
        self.supply_app_credentials()
        self.assertEqual(self.setup(), 0)
        legacy = self.units / installer.SOCKET
        before = legacy.read_bytes(), legacy.stat().st_ino, self.key.read_bytes()
        (self.host / installer.CLIENT_DIR / f"{self.bb_user.pw_uid}.json").unlink()  # prior release
        self.assertEqual(self.setup(instance="alpha", host="https://other.example.org"), 1)
        self.assertIn("legacy instance", self.stderr.getvalue())
        self.assertEqual(self.setup(instance="beta", user="other-bb"), 1)
        self.assertIn("legacy Telegram instance", self.stderr.getvalue())
        b = dict(instance="beta", user="other-bb", host="https://other.example.org")
        self.assertEqual(self.setup(**b), 1)
        self.supply_app_credentials(self.named_config("beta") / "telegram-app.env")
        self.assertEqual(self.setup(**b), 0)
        self.assertEqual((legacy.read_bytes(), legacy.stat().st_ino, self.key.read_bytes()), before)
        self.assertEqual(self.active_sockets, {installer.SOCKET, "vallis-tg@beta.socket"})

    def test_rejects_bad_names_before_writing_files(self):
        for name in ("", "../alpha", "Alpha", "a/b", "a.b", "a@b", "a%b", "a\n", "a" * 22):
            with self.subTest(name=name), self.assertRaises(SystemExit) as caught:
                self.setup(instance=name)
            self.assertEqual(caught.exception.code, 2)
        self.assertFalse(self.config.exists())

    def test_clean_pending_credentials_then_install_and_rerun(self):
        self.assertEqual(self.setup(), 1)
        self.assertIn("TELEGRAM_API_ID and TELEGRAM_API_HASH", self.stderr.getvalue())
        self.assertFalse(self.active)
        self.assertEqual(stat.S_IMODE(self.key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.app.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)
        self.assertTrue(os.access(self.status, os.X_OK))
        self.assertIn("reverse_proxy 127.0.0.1:18341", self.stdout.getvalue())
        self.assertIn("VALLIS_TG_CLIENT_USER=example-bb", (self.units / installer.SERVICE).read_text())
        self.assertIn("WorkingDirectory=/", (self.units / installer.SERVICE).read_text())
        self.assertIn("SocketUser=example-bb", (self.units / installer.SOCKET).read_text())
        self.assertIn("SocketMode=0600", (self.units / installer.SOCKET).read_text())
        self.assertIn("LoadCredential=telegram.key:", (self.units / installer.SERVICE).read_text())
        self.assertIn("--require-hashes", next(c for c in self.calls if "pip" in c))
        self.assertFalse(any(c in ("nginx", "certbot", "caddy") for command in self.calls for c in command))
        self.supply_app_credentials()
        self.assertEqual(self.setup(), 0)
        self.assertTrue(self.active)
        (self.data / "personal-50001.enc").write_bytes(b"mock ciphertext")
        expected = {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in (
            self.key, self.app, self.status, self.units / installer.SERVICE, self.units / installer.SOCKET,
            self.config / "telegram-wizard.env", self.data / "personal-50001.enc")}
        self.calls.clear()
        self.assertEqual(self.setup(), 0)
        self.assertEqual(expected, {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in expected})
        self.assertFalse(any("try-restart" in c or "stop" in c or "pip" in c or "venv" in c for c in self.calls))
        self.assertEqual(self.setup("https://next.example.org"), 0)
        self.assertIn(("try-restart", installer.SERVICE), self.calls)
        self.assertIn("VALLIS_TG_PUBLIC_ORIGIN=https://next.example.org", (self.config / "telegram-wizard.env").read_text())

    def test_umask_077_repairs_runtime_without_opening_private_files(self):
        old_mask = os.umask(0o077)
        self.addCleanup(os.umask, old_mask)
        self.assertEqual(self.setup(), 1)
        self.supply_app_credentials()
        release, = (self.host / "opt/vallis-integrations/telegram-releases").iterdir()
        venv = release / "venv"
        private_link_target = self.config / "keep-private"
        private_link_target.touch(mode=0o600)
        (venv / "fixture-link").symlink_to(private_link_target)
        for repair in (False, True):
            if repair:
                for path, mode in ((venv, 0o700), (venv / "bin", 0o700),
                                   (venv / "bin/tool", 0o700), (venv / "pyvenv.cfg", 0o600)):
                    path.chmod(mode)
                self.calls.clear()
                self.assertEqual(self.setup(), 0)
                self.assertFalse(any("pip" in c or "venv" in c for c in self.calls))
            for path, mode in ((venv, 0o755), (venv / "bin", 0o755),
                               (venv / "bin/tool", 0o755), (venv / "pyvenv.cfg", 0o644),
                               (private_link_target, 0o600), (self.key, 0o600), (self.app, 0o600),
                               (self.config, 0o700), (self.data, 0o700)):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode, path)
            self.assertTrue((venv / "bin/python").is_symlink())

    def test_generated_service_delivers_both_credentials_to_loaders(self):
        self.assertEqual(self.setup(), 1)
        self.supply_app_credentials()
        self.assertEqual(self.setup(), 0)
        service = (self.units / installer.SERVICE).read_text().splitlines()
        credentials = dict(line.removeprefix("LoadCredential=").split(":", 1)
                           for line in service if line.startswith("LoadCredential="))
        self.assertEqual(credentials, {
            "telegram.key": "/etc/vallis-integrations/telegram.key",
            "telegram-app.env": "/etc/vallis-integrations/telegram-app.env",
        })
        creds_dir = self.host / "systemd-credentials"
        creds_dir.mkdir(mode=0o700)
        for name, source in credentials.items():
            delivered = creds_dir / name
            delivered.write_bytes((self.host / source.lstrip("/")).read_bytes())
            delivered.chmod(0o440)
        creds_dir.chmod(0o550)
        self.addCleanup(creds_dir.chmod, 0o700)
        subprocess.run([
            sys.executable, "-EsB", "-c",
            "from service.app_credentials import load_app_credentials; "
            "from service.crypto_store import KEY_BYTES, load_key_file; "
            "from service.main import _resolve_key_path; "
            "assert load_app_credentials().api_id == 12345; "
            "assert len(load_key_file(_resolve_key_path())) == KEY_BYTES",
        ], cwd=ROOT / "telegram-account", check=True, env={
            **os.environ,
            "CREDENTIALS_DIRECTORY": str(creds_dir),
            "VALLIS_TG_APP_CREDS": str(self.host / "missing-app-fallback"),
            "VALLIS_TG_KEY_FILE": str(self.host / "missing-key-fallback"),
        })

    def test_refuses_wrong_client_and_lost_key(self):
        self.assertEqual(self.setup(), 1)
        (self.data / "shared.enc").touch()
        self.key.unlink()
        self.assertEqual(self.setup(), 1)
        self.assertIn("restore the original", self.stderr.getvalue())
        self.assertFalse(self.key.exists())
        with patch.object(installer.pwd, "getpwnam", return_value=SimpleNamespace(pw_name="other-bb", pw_uid=50002)):
            self.assertEqual(self.setup(), 1)
        self.assertIn("already belongs to another client", self.stderr.getvalue())

    def test_refuses_app_file_accessible_to_other_users(self):
        self.assertEqual(self.setup(), 1)
        self.supply_app_credentials()
        self.app.chmod(0o644)
        self.assertEqual(self.setup(), 1)
        self.assertIn("mode 0600", self.stderr.getvalue())
        self.assertEqual(stat.S_IMODE(self.app.stat().st_mode), 0o644)
        self.assertFalse(self.active)

    def test_rejects_bad_origins(self):
        for origin in ("http://telegram.example.org", "https://bad.example.org/path", "https://bad.example.org:9",
                       "https://user@telegram.example.org", "https://telegram.example.org#fragment", "https://localhost",
                       "https://telegram.example.org\nVALLIS_TG_WIZARD_HOST=0.0.0.0"):
            with self.subTest(origin=origin), self.assertRaises(SystemExit) as caught:
                self.setup(origin)
            self.assertEqual(caught.exception.code, 2)
        self.assertFalse(self.config.exists())


class TelegramStatusTest(unittest.TestCase):
    def test_setup_tools_status_json_reads_real_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            namespace = runpy.run_path(str(ROOT / "deploy/telegram-integration/vallis-tg-status"))
            probe = namespace["status"]
            probe.__globals__["CLIENT_DIR"] = folder
            sock = str(folder / "tg.sock")
            (folder / f"{os.getuid()}.json").write_text(json.dumps({"instance": "alpha", "socketPath": sock}))
            reg = tools.load()
            row = reg["telegram-integration"]
            reg = {"telegram-integration": row}
            commands = row["check_status"]

            def account_run(account, *args, **kwargs):
                self.assertEqual(list(args), commands)
                result = probe()
                return subprocess.CompletedProcess(args, int(result["state"] != "installed"), json.dumps(result))

            def cli_status():
                output = io.StringIO()
                with (contextlib.redirect_stdout(output), patch.object(sys, "argv", ["setup.py", "tools", "status",
                        "--json", "--workspace", tmp, "--kind", "employee"]), patch.object(tools, "load", return_value=reg),
                        patch.object(tools, "plugin_list", return_value={}), patch.object(tools, "bb_data_dir", return_value=None),
                        patch.object(tools, "access_rows", return_value=[]), patch.object(tools, "describe_folder",
                                return_value=("employee", None, {}, {}, [])),
                        patch.object(tools.Account, "run", account_run),
                        patch.object(tools.Account, "which", return_value=commands[0])):
                    with self.assertRaises(SystemExit) as caught:
                        setup.main()
                self.assertEqual(caught.exception.code, 0)
                return json.loads(output.getvalue())["tools"][0]

            self.assertEqual(cli_status()["state"], "needs_setup")
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(sock)
                server.listen(1)

                def serve():
                    with server.accept()[0] as client, client.makefile("rb") as stream:
                        if json.loads(stream.readline()) == {"action": "health"}:
                            client.sendall(b'{"ok":true,"result":{"service":"vallis-tg","status":"ok"}}\n')

                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                result = cli_status()
                thread.join(2)
            self.assertEqual(result["id"], "telegram-integration")
            self.assertEqual(result["state"], "installed")
            self.assertTrue(result["reason"].startswith("ok"))

    def test_combined_setup_calls_host_phase_for_both_install_kinds(self):
        class HostStepReached(Exception):
            pass

        def fake_bb(*args):
            if args == ("machine", "list"):
                return [{"id": "host_example", "status": "connected"}]
            if args == ("plugin", "list"):
                return {"plugins": []}
            if args == ("project", "list"):
                return []
            if args == ("provider", "list"):   # С188: is there an agent for a new assistant
                return []
            self.fail(f"unexpected BB command before the host phase: {args}")

        for kind, instance_args in (("assistant", ()), ("employee", ("--instance", "alpha"))):
            with tempfile.TemporaryDirectory() as tmp:
                install_args = ["--telegram-instance", instance_args[1]] if instance_args else []
                with (self.subTest(kind=kind), patch.object(sys, "argv", ["setup.py", "--workspace", tmp,
                        "--machine", "host_example", "--kind", kind,
                        "--telegram-public-origin", "https://telegram.example.org", *install_args]), patch.object(setup, "bb", fake_bb),
                        patch.object(setup.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="example-bb")),
                        patch.object(setup.completeness, "full_list", dict),
                        patch.object(setup.completeness, "agent_for_a_new_one", return_value=("", "", "")),
                        patch.object(setup, "telegram_host_setup", side_effect=HostStepReached) as host_step):
                    with self.assertRaises(HostStepReached):
                        setup.main()
                host_step.assert_called_once_with("--bb-user", "example-bb", "--public-origin",
                                                  "https://telegram.example.org", *instance_args, elevate=True)

    def test_host_phase_is_routed_by_setup_py(self):
        args = ["--bb-user", "example-bb", "--public-origin", "https://telegram.example.org"]
        with (patch.object(sys, "argv", ["setup.py", "telegram-integration", *args]),
              patch.object(setup.subprocess, "run") as run):
            setup.main()
        run.assert_called_once_with(["/usr/bin/python3", "-I", str(setup.TELEGRAM_HOST_STEP), *args], check=True)


if __name__ == "__main__":
    unittest.main()
