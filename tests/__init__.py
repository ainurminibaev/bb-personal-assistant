"""Every run of the tests gets a home folder of its own, and the settings of the account that runs it stay as they were.

Run from the project's folder: python3 -m unittest tests.<name>"""
import atexit
import hashlib
import os
import pwd
import shutil
import sys
import tempfile
from pathlib import Path

REAL = Path(pwd.getpwuid(os.getuid()).pw_dir)
SETTINGS = (".claude/settings.json", ".claude/settings.local.json", ".codex/hooks.json", ".codex/config.toml", ".config/vallis/egress.json")


def prints(home=REAL):
    return {name: hashlib.sha256((home / name).read_bytes()).hexdigest() if (home / name).is_file() else None for name in SETTINGS}


def changed(before, home=REAL):
    after = prints(home)
    return [name for name in SETTINGS if after[name] != before[name]]


def _finish(own, before, pid):
    if os.getpid() != pid:   # a copy of the process made by a test
        return
    shutil.rmtree(own, ignore_errors=True)
    if wrong := changed(before):
        print(f"FAILED: the settings of the account changed during the tests: {', '.join(wrong)} in {REAL}", file=sys.stderr, flush=True)
        sys.stdout.flush()
        os._exit(1)


if not os.environ.get("VALLIS_TESTS"):
    _own = tempfile.mkdtemp(prefix="vallis-tests-home-")
    os.environ.update(HOME=_own, VALLIS_TESTS="1")
    for _name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):   # then both are in the home folder above
        os.environ.pop(_name, None)
    atexit.register(_finish, _own, prints(), os.getpid())
