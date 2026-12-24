"""Codex on an employee's server: hooks stay on for every account of it.

/etc/codex/requirements.toml belongs to the server's administrator. One value is added to it, everything else there stays
as it is; a file that says otherwise, or that cannot be read for sure, is left alone and named.
"""
import os
import re
import tempfile
import tomllib
from pathlib import Path

PATH = Path("/etc/codex/requirements.toml")
LINE = b"hooks = true"
BY_HAND = "добавьте в [features] строку hooks = true сами"


def stands(path=None):
    """True, or the reason why not."""
    path = Path(path or PATH)
    try:
        features = tomllib.loads(path.read_text(encoding="utf-8")).get("features")
    except FileNotFoundError:
        return f"нет файла {path}"
    except (OSError, ValueError) as error:
        return f"{path} не читается ({type(error).__name__})"
    return True if isinstance(features, dict) and features.get("hooks") is True else f"в {path} нет [features] hooks = true"


def parsed(data):
    """TOML as Codex reads it; the bytes themselves are kept by the caller."""
    return tomllib.loads(data.decode("utf-8"))


def added(data):
    """The bytes with the value in them, every other byte as it was; ValueError when that cannot be done for sure."""
    before = parsed(data)
    features = before.get("features", {})
    if not isinstance(features, dict):
        raise ValueError(BY_HAND)
    if "hooks" in features:
        raise ValueError("в файле уже задано другое значение hooks: решает администратор сервера")
    end = b"\r\n" if b"\r\n" in data else b"\n"
    head = re.search(rb"(?m)^[ \t]*\[[ \t]*features[ \t]*\][ \t]*(?:#[^\r\n]*)?(?=\r?$)", data)
    if head:
        new = data[:head.end()] + end + LINE + data[head.end():]
    else:
        gap = (b"" if not data or data.endswith(b"\n") else end) + (end if data.strip() else b"")
        new = data + gap + b"[features]" + end + LINE + end
    try:
        after = parsed(new)
    except ValueError:
        after = None
    if after != {**before, "features": {**features, "hooks": True}}:  # inline or dotted features, a header inside a string
        raise ValueError(BY_HAND)
    return new


def put(path=None):
    """Add the value; True when the file changed. ValueError names what is left to the administrator."""
    path = Path(path or PATH)
    if stands(path) is True:
        return False
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"{path} — ссылка или не файл: {BY_HAND}")
    try:
        old = path.read_bytes() if path.exists() else None
        new = added(old or b"")
    except tomllib.TOMLDecodeError:
        raise ValueError(f"{path} не разбирается: исправьте его и повторите") from None
    except UnicodeDecodeError:
        raise ValueError(f"{path} не в UTF-8: исправьте его и повторите") from None
    if not path.parent.is_dir():
        path.parent.mkdir(parents=True)
        path.parent.chmod(0o755)
    handle, fresh = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(new)
            file.flush()
            os.fsync(file.fileno())   # a power cut must not leave the administrator an empty file
        if old is None:
            os.chmod(fresh, 0o644)
            os.link(fresh, path)  # a file that appeared meanwhile is not replaced
        else:
            was = path.stat()
            os.chmod(fresh, was.st_mode & 0o777)
            os.chown(fresh, was.st_uid, was.st_gid)
            if path.read_bytes() != old:
                raise ValueError(f"{path} изменился во время правки: повторите")
            os.replace(fresh, path)
            fresh = None
    except FileExistsError:
        raise ValueError(f"{path} появился во время правки: повторите") from None
    finally:
        if fresh:
            os.unlink(fresh)
    return True
