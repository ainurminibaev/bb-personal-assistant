"""The native Codex guest policy only edits its explicitly owned account block."""
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from setup import (VALLIS_GUEST_MCP, VALLIS_GUEST_TOOLS, VALLIS_PLACEHOLDER, VALLIS_POLICY_BEGIN,
                   codex_vallis_policy, configure_codex_vallis)


class CodexVallisPolicy(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.config = self.home / 'config.toml'

    def test_scoped_idempotent_and_reversible(self):
        original = (b'# keep this comment\r\napproval_policy = "on-request"\r\nsandbox_mode = "workspace-write"\r\n'
                    b'[mcp_servers.vallis]\r\nurl = "http://127.0.0.1:99/owner"\r\n'
                    b'[mcp_servers.other]\r\ncommand = "test"\r\ndefault_tools_approval_mode = "prompt"\r\n')
        self.config.write_bytes(original)
        self.assertTrue(codex_vallis_policy(self.config))
        expected = tomllib.loads(original.decode())
        expected['mcp_servers'][VALLIS_GUEST_MCP] = {
            'url': VALLIS_PLACEHOLDER, 'tools': {name: {'approval_mode': 'approve'} for name in VALLIS_GUEST_TOOLS}}
        self.assertEqual(tomllib.loads(self.config.read_text()), expected)
        self.assertTrue(self.config.read_bytes().startswith(original))
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        mtime = self.config.stat().st_mtime_ns
        self.assertFalse(codex_vallis_policy(self.config))
        self.assertEqual(self.config.stat().st_mtime_ns, mtime)
        self.assertTrue(codex_vallis_policy(self.config, remove=True))
        self.assertEqual(self.config.read_bytes(), original)
        self.assertFalse(codex_vallis_policy(self.config, remove=True))

    def test_does_not_replace_collision_or_corruption(self):
        fixtures = [f'[mcp_servers."{VALLIS_GUEST_MCP}"]\ncommand = "other"\n',
                    f'{VALLIS_POLICY_BEGIN}\n', 'invalid TOML', 'mcp_servers = {other = {command = "test"}}\n']
        for original in fixtures:
            with self.subTest(original=original):
                self.config.write_text(original)
                with self.assertRaises(ValueError):
                    codex_vallis_policy(self.config)
                self.assertEqual(self.config.read_text(), original)

    def test_does_not_touch_modified_block_or_follow_config_link(self):
        codex_vallis_policy(self.config)
        changed = self.config.read_text().replace('approve', 'prompt')
        self.config.write_text(changed)
        with self.assertRaises(ValueError):
            codex_vallis_policy(self.config, remove=True)
        self.assertEqual(self.config.read_text(), changed)
        other = self.home / 'other.toml'
        self.config.rename(other)
        self.config.symlink_to(other)
        with self.assertRaises(ValueError):
            codex_vallis_policy(self.config)
        self.assertEqual(other.read_text(), changed)

    def test_targeted_installer_uses_effective_codex_home_and_checks_versions(self):
        workspace = self.home / 'workspace'
        with patch.dict(os.environ, {'CODEX_HOME': str(self.home)}), patch('setup.subprocess.run') as cli:
            cli.return_value = CompletedProcess([], 0, stdout='0.50.1\n')
            self.assertIn('BB 0.52.0', configure_codex_vallis(workspace=workspace))
            self.assertFalse(self.config.exists())
            cli.side_effect = [CompletedProcess([], 0, stdout=x) for x in ('0.52.0\n', 'codex-cli 0.170.0\n')]
            self.assertIn('installed', configure_codex_vallis(workspace=workspace))
            cli.reset_mock()
            self.assertIn('removed', configure_codex_vallis(remove=True))
            cli.assert_not_called()

    def test_workspace_collision_refuses_account_policy(self):
        workspace = self.home / 'workspace'
        (workspace / '.codex').mkdir(parents=True)
        (workspace / '.codex/config.toml').write_text(f'[mcp_servers.{VALLIS_GUEST_MCP}]\ncommand="other"\n')
        with patch.dict(os.environ, {'CODEX_HOME': str(self.home)}), patch('setup.subprocess.run') as cli:
            cli.side_effect = [CompletedProcess([], 0, stdout=x) for x in ('0.52.0\n', 'codex-cli 0.170.0\n')]
            with self.assertRaisesRegex(ValueError, 'workspace overrides'):
                configure_codex_vallis(workspace=workspace)
            self.assertFalse(self.config.exists())
