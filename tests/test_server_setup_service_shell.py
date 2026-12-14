"""The BB shell probe uses a drop-in; login and isolation remain unchanged."""
from pathlib import Path
from shutil import copyfile, which
import subprocess
import tempfile
import unittest

DEPLOY = Path(__file__).resolve().parents[1] / 'deploy'
SETUP = (DEPLOY / 'server-setup.sh').read_text()
SHELL_DROPIN = DEPLOY / 'bb-service-shell.conf'
DROPIN_NAME = '95-vallis-bb-service-shell.conf'


class ServiceShell(unittest.TestCase):
    def test_installer_scopes_shell_override_to_the_employee_unit(self):
        self.assertEqual(SHELL_DROPIN.read_text(), '[Service]\nEnvironment=SHELL=/bin/bash\n')
        self.assertIn('BB_UNIT=/etc/systemd/system/$USER_NAME-bb.service\n', SETUP)
        install = ('install -o root -g root -m 0644 -- "$DEPLOY_DIR/bb-service-shell.conf" '
                   f'"$BB_UNIT.d/{DROPIN_NAME}"')
        self.assertIn(install, SETUP)
        self.assertLess(SETUP.index(install), SETUP.index('systemctl daemon-reload'))
        self.assertIn('--shell /usr/sbin/nologin "$USER_NAME"', SETUP)
        self.assertIn('ExecStartPre=+/etc/vallis-bb-isolation/$BB_UID-activate activate $BB_UID', SETUP)
        self.assertIn('NoNewPrivileges=yes', SETUP)
        self.assertNotIn('Environment=SHELL=', SETUP)

    @unittest.skipUnless(which('systemd-analyze'), 'needs the systemd unit parser')
    def test_systemd_accepts_dropin_for_an_employee_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp) / 'bb-shell-check.service'
            unit.write_text('[Service]\nUser=nobody\nNoNewPrivileges=yes\nExecStart=/bin/true\n')
            dropins = unit.with_suffix('.service.d')
            dropins.mkdir()
            copyfile(SHELL_DROPIN, dropins / DROPIN_NAME)
            result = subprocess.run(['systemd-analyze', 'verify', str(unit)],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(DROPIN_NAME, result.stderr)


if __name__ == '__main__':
    unittest.main()
