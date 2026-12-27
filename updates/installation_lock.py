"""One lock per installation, by the account it runs under: `setup.py` and the executor never change it at the same time (С159).

The file lies in the common folder of locks, belongs to the account, and is taken with flock: whoever holds it goes away with
its process. The account can hold up only its own installation. No such folder (not Linux) — nothing to wait for."""
import contextlib
import fcntl
import os
import stat
import sys
import time
from pathlib import Path

FOLDER = Path("/run/lock")
MARK = "VALLIS_INSTALLATION_LOCK"   # the pid of the installer that holds it: what it starts does not wait for it


class Busy(Exception):
    pass


class NotOurs(OSError):
    """Something else lies in the place of the lock."""


def _open(path, uid):
    for _ in range(5):
        try:
            handle = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as error:
            if not isinstance(error, FileNotFoundError):
                raise NotOurs(f"the lock {path} cannot be opened ({error.strerror})") from None
            with contextlib.suppress(FileExistsError):
                handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600)
                if os.geteuid() != uid:
                    os.fchown(handle, uid, -1)
                os.close(handle)
            continue
        about = os.fstat(handle)
        if stat.S_ISREG(about.st_mode) and about.st_uid == uid:
            return handle
        os.close(handle)
        raise NotOurs(f"the lock {path} is not a file of this account")
    raise NotOurs(f"the lock {path} cannot be opened")


@contextlib.contextmanager
def hold(uid, wait=0, say=None):
    """The lock of the installation of `uid` for the time of the block; Busy when it is not free within `wait` seconds."""
    if not FOLDER.is_dir():
        yield
        return
    path, until = FOLDER / f"vallis-installation-{uid}.lock", time.monotonic() + wait
    handle = _open(path, uid)
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise Busy("an installation or an update of this account is going on") from None
                if say:
                    say = say("waiting: an update of this installation is going on")
                time.sleep(1)
        yield
    finally:
        os.close(handle)


def _held_above():
    try:
        os.kill(int(os.environ.get(MARK, "")), 0)
        return True
    except (ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True


@contextlib.contextmanager
def installer(wait=900):
    """What setup.py runs under. An update takes a minute or two, so it is waited for."""
    if _held_above():
        yield
        return
    try:
        with hold(os.getuid(), wait, lambda text: print(text, file=sys.stderr)):
            before = os.environ.get(MARK)
            os.environ[MARK] = str(os.getpid())
            try:
                yield
            finally:
                os.environ.pop(MARK, None) if before is None else os.environ.__setitem__(MARK, before)
    except Busy as error:
        raise SystemExit(f"{error}; try again later") from None
    except NotOurs as error:
        raise SystemExit(f"{error}: remove it as root and run again") from None
