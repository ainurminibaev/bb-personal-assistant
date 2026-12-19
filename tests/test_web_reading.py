"""Tests for the public-page browser installer and its bounded CLI; no network or BB."""
import io
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import tools
import web_reading

CLI = runpy.run_path(str(ROOT / "deploy/web-reading/vallis-web"))


class WebReadingTest(unittest.TestCase):
    def test_selected_for_both_installation_roles(self):
        registry = tools.load()
        for kind in ("assistant", "employee"):
            self.assertTrue(tools.select(registry, kind)[0]["web-reading-browsers"][0])
        self.assertFalse(tools.select(registry, "employee", {"tools": {"exclude": ["web-reading-browsers"]}})
                         [0]["web-reading-browsers"][0])

    def test_cap_and_unit_shared_by_all_engines(self):
        with patch.dict(CLI["scoped"].__globals__, {"manager": lambda: (["systemd-run", "--user"], {})}), \
             patch("os.getuid", return_value=1234), patch("subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            for name in CLI["ENGINES"]:
                CLI["scoped"](Path("/managed"), name, "https://example.net")
                cmd = run.call_args.args[0]
                self.assertIn("--unit=vallis-web-1234.service", cmd)
                self.assertIn("--property=MemoryMax=1610612736", cmd)
                self.assertIn("--property=MemorySwapMax=0", cmd)
                self.assertIn("--property=KillMode=control-group", cmd)
                self.assertIn("--property=RuntimeMaxSec=110s", cmd)

    def test_root_uses_unprivileged_service(self):
        with patch.dict(CLI["scoped"].__globals__, {"manager": lambda: (["systemd-run"], {})}), \
             patch("os.getuid", return_value=0), patch("subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            CLI["scoped"](Path("/root/bundle"), "obscura", "https://example.net")
            args = run.call_args.args[0]
            self.assertIn("--property=DynamicUser=yes", args)
            self.assertIn("--property=ProtectHome=yes", args)
            self.assertIn("--property=BindReadOnlyPaths=/root/bundle:/run/vallis-web-bundle", args)

    def test_only_http_without_credentials_and_obvious_private_addresses(self):
        for bad in ("file:///etc/hosts", "http://localhost", "http://some.local", "http://127.0.0.1/",
                    "http://[::1]/", "https://user:pass@example.org/"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                CLI["validate_url"](bad)
        self.assertEqual(CLI["validate_url"]("https://example.org/a"), "https://example.org/a")

    def test_ordinary_obscura_waits_without_stealth(self):
        command = CLI["obscura_command"](Path("/bundle"), "obscura", "https://example.net")
        self.assertEqual(command[-2:], ["--wait", "20"])
        self.assertNotIn("--stealth", command)

    def test_dns_lookup_retries_once_on_name_failure(self):
        with patch("subprocess.run", side_effect=[SimpleNamespace(returncode=2),
                                                   SimpleNamespace(returncode=0)]) as run, \
             patch("time.sleep"):
            CLI["check_obscura_dns"]("https://example.net", {})
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/getent", "ahosts", "--", "example.net"])
        self.assertEqual(run.call_args.kwargs["timeout"], 4)

    def test_dns_lookup_stops_after_two_timeouts(self):
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("getent", 4)) as run, \
             patch("time.sleep"), self.assertRaisesRegex(ValueError, "browser not started"):
            CLI["check_obscura_dns"]("https://example.net", {})
        self.assertEqual(run.call_count, 2)

    def test_archive_uses_only_regular_engine(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            release = base / "release"
            release.mkdir()

            def download(url, sha, dest):
                self.assertIn("/v0.2.9/", url)
                self.assertEqual(len(sha), 64)
                with tarfile.open(dest, "w:gz") as archive:
                    payload = b"test-browser"
                    member = tarfile.TarInfo("upstream/obscura")
                    member.size = len(payload)
                    archive.addfile(member, io.BytesIO(payload))
                    member = tarfile.TarInfo("../../unexpected")
                    archive.addfile(member)

            spec = tools.load()["web-reading-browsers"]["web_reading"]
            web_reading._obscura(base, release, spec, download)
            self.assertEqual(sorted(p.name for p in release.iterdir()), list(web_reading.ENGINES))
            self.assertTrue(os.access(release / "obscura", os.X_OK))
            self.assertFalse((base.parent / "unexpected").exists())

    def test_failed_install_keeps_existing_release(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            account = SimpleNamespace(home=home, other=False)
            root = home / ".local/share/vallis/web-reading"
            (root / "old").mkdir(parents=True)
            (root / "current").symlink_to("old")
            tool = tools.load()["web-reading-browsers"]
            with patch("web_reading.runpy.run_path", return_value={"manager": lambda: None}), \
                 patch("web_reading.subprocess.run", return_value=SimpleNamespace(returncode=1, stderr="test failure")):
                error = web_reading.install(tool, account, ROOT, home / "bin", lambda: [], None)
            self.assertIn("test failure", error)
            self.assertEqual((root / "current").readlink(), Path("old"))
            self.assertFalse(list(root.glob(".install-*")))
            self.assertFalse((home / "bin/vallis-web").exists())

    def test_admin_stops_if_user_config_has_units(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            config = home / ".config/systemd/user"
            config.mkdir(parents=True)
            (config / "already-there.service").touch()
            account = SimpleNamespace(home=home, uid=1234, name="agent")
            with patch("os.getuid", return_value=0), patch("subprocess.run") as run, self.assertRaisesRegex(ValueError, "already-there"):
                web_reading.prepare_user_manager(account)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
