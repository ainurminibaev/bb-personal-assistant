"""Tests never reach the settings of the account that runs them."""
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PACKAGE))
import homes  # noqa: E402
import setup  # noqa: E402

REAL = pwd.getpwuid(os.getuid()).pw_dir


class Homes(unittest.TestCase):
    def test_this_run_has_a_home_of_its_own(self):
        self.assertNotEqual(Path.home().resolve(), Path(REAL).resolve())
        self.assertEqual(homes.codex_home(), Path.home() / ".codex")

    def test_the_installer_refuses_the_real_home(self):
        with tempfile.TemporaryDirectory() as folder:
            real = Path(folder) / "account"   # stands for the real one: a broken refusal must not cost the settings of this account
            real.mkdir()
            with patch.object(homes.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(real))):
                for env in ({"HOME": str(real)}, {"CODEX_HOME": str(real / ".codex")}):
                    with self.subTest(env), patch.dict(os.environ, env), self.assertRaisesRegex(RuntimeError, "A test must not touch"):
                        setup.install_guest_guard(PACKAGE, Path(folder) / "work", "/data/bb", user_level=True)
                with patch.dict(os.environ, {"HOME": str(real)}):
                    for write in (lambda: setup.apply_egress({"country": "x"}), setup.configure_codex_apps, setup.configure_codex_vallis,
                                  lambda: setup.guard_account_off(Path(folder))):
                        self.assertRaisesRegex(RuntimeError, "A test must not touch", write)
                    with patch.dict(sys.modules), patch.dict(os.environ):   # the real work of the installer is not a test
                        del sys.modules["unittest"], os.environ["VALLIS_TESTS"]
                        self.assertEqual(homes.account_home(), real)
            self.assertEqual(list(real.iterdir()), [])

    def test_an_installation_in_a_temporary_folder_leaves_lasting_settings_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            tmp, home, codex, work = (Path(folder) / name for name in ("tmp", "account", "codex", "tmp/work"))
            for one in (tmp, home, codex, home / ".codex"):
                one.mkdir()
            own, own_codex = tmp / "home", tmp / "codex"

            def put(root, **env):
                with patch.dict(os.environ, {k: str(v) for k, v in env.items()}):
                    setup.install_guest_guard(PACKAGE, root, "/data/bb", user_level=True)

            with patch.object(homes, "TEMPORARY", (str(tmp),)), patch.dict(os.environ):
                os.environ.pop("TMPDIR", None)
                for env in ({"HOME": home}, {"HOME": home, "CODEX_HOME": own_codex},                 # the second is how it happened
                            {"HOME": own, "CODEX_HOME": home / ".codex"}, {"HOME": own, "CODEX_HOME": codex}):
                    with self.subTest(env), self.assertRaisesRegex(SystemExit, "temporary folder"):
                        put(work, **env)
                    with patch.dict(os.environ, {k: str(v) for k, v in env.items()}), patch.object(
                            sys, "argv", ["setup.py", "--workspace", str(work), "--machine", "m"]):
                        self.assertRaisesRegex(SystemExit, "temporary folder", setup.main)
                self.assertFalse(work.exists())
                self.assertEqual([*home.rglob("*.json"), *codex.iterdir()], [])
                put(work, HOME=own, CODEX_HOME=own_codex)          # both its own
                put(work, HOME=own)
                self.assertIn("guest-thread-guard.py", (own_codex / "hooks.json").read_text())
                # A real installation: a lasting folder, wherever its own temporary files lie.
                put(Path(folder) / "lasting", HOME=home, TMPDIR=home / "tmp")
                put(Path(folder) / "itself", HOME=home, TMPDIR=Path(folder) / "itself")
                for config in (".claude/settings.json", ".codex/hooks.json"):
                    self.assertIn("guest-thread-guard.py", (home / config).read_text())

    def test_a_refusal_holds_in_a_program_started_by_a_test(self):
        done = subprocess.run([sys.executable, "-B", "-c", "import homes; homes.account_home()"], cwd=PACKAGE, capture_output=True, text=True,
                              env={**os.environ, "HOME": REAL})
        self.assertIn("A test must not touch", done.stderr)

    def test_a_run_that_changed_the_settings_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            line = ("import os,pwd; from types import SimpleNamespace as N; pwd.getpwuid=lambda uid: N(pw_dir=os.environ['STANDS']); import tests; "
                    "f=tests.REAL/'.claude'/'settings.json'; f.parent.mkdir(parents=True); f.write_text('{}') if os.environ.get('SPOIL') else None")
            env = {k: v for k, v in os.environ.items() if k != "VALLIS_TESTS"}
            for spoil, code in (("", 0), ("1", 1)):
                done = subprocess.run([sys.executable, "-B", "-c", line], cwd=PACKAGE, capture_output=True, text=True,
                                      env={**env, "STANDS": os.path.join(folder, "home" + spoil), "SPOIL": spoil})
                self.assertEqual(done.returncode, code, done.stderr)
            self.assertIn(".claude/settings.json", done.stderr)


if __name__ == "__main__":
    unittest.main()
