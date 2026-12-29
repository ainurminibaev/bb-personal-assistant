"""The home folder the installer writes to. A test never gets the real one of the account that runs it, and an installation in a
temporary folder leaves the account's settings alone."""
import os
import pwd
import sys
from pathlib import Path

TEMPORARY = ("/tmp", "/var/tmp", "/dev/shm")


def _checked(folder, name):
    if ("unittest" in sys.modules or os.environ.get("VALLIS_TESTS")) and folder.resolve() == (
            Path(pwd.getpwuid(os.getuid()).pw_dir) / name).resolve():
        raise RuntimeError(f"A test must not touch {folder}: give the installer a home folder of its own.")
    return folder


def account_home(home=None):
    return _checked(Path(home or Path.home()), "")


def codex_home(home=None):
    return _checked(Path(os.environ.get("CODEX_HOME") or account_home(home) / ".codex").expanduser(), ".codex")


def temporary(folder):
    """Inside a folder for temporary files, not such a folder itself."""
    places = {Path(one).resolve() for one in (*TEMPORARY, os.environ.get("TMPDIR")) if one}
    return not places.isdisjoint(Path(folder).expanduser().resolve().parents)


def spare_account(root, home=None):
    """An installation in a temporary folder (a trial, a test) goes away, and what it wrote into lasting settings would stop every
    agent that reads them: they would name a file that is gone."""
    home = Path(home or Path.home())
    lasting = [str(folder) for folder in (home, os.environ.get("CODEX_HOME") or home / ".codex") if not temporary(folder)]
    if temporary(root) and lasting:
        raise SystemExit(f"{root} is a temporary folder: an installation there does not change lasting settings ({', '.join(lasting)}). "
                         "For a trial give it folders of its own: HOME and CODEX_HOME.")
