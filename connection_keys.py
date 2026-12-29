"""The key files of the tool catalog's sources lie in one closed folder of the account, not in the agent's working folder.

  python3 setup.py connection-keys --root <the agent's folder> [--dry-run]   # moves the envFile of its sources there
  python3 setup.py connection-keys --root <the agent's folder> --back        # puts them back as they were

Run as the agent's account. Needs Tool Catalog 0.4.3: an older one does not read a key outside the project. Values are not
printed. The list of sources is changed in its place: commit it to the organisation's repository."""
import argparse
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import homes

LIST = ".bb/tool-sources.json"
FOLDER = ".config/vallis/keys"
RECORD = ".moved.json"
CATALOG = (0, 4, 3)


def _catalog_refusal(run):
    try:
        done = run(["bb", "plugin", "list", "--json"], capture_output=True, text=True, timeout=60)
        said = json.loads(done.stdout)
        rows = said.get("plugins", []) if isinstance(said, dict) else said
        version = next(str(r.get("version")) for r in rows if r.get("id") == "tool-catalog")
        found = tuple(map(int, re.match(r"(\d+)\.(\d+)\.(\d+)", version).groups()))
    except (OSError, ValueError, AttributeError, StopIteration, subprocess.SubprocessError):
        return "не удалось узнать версию каталога инструментов"
    return None if found >= CATALOG else f"каталог инструментов {version}: нужен 0.4.3 или новее, прежний не прочтёт ключ вне рабочей папки"


def _put(path, data, mode):
    handle, fresh = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(fresh, mode)
        os.replace(fresh, path)
    except BaseException:
        os.unlink(fresh)
        raise


def _sources(data):
    group = next((data[k] for k in ("mcpServers", "sources", "servers") if isinstance(data.get(k), dict)), {})
    return {name: row for name, row in group.items() if isinstance(row, dict)}


def _renamed(text, old, new):
    """The list with another envFile and nothing else touched, its layout included."""
    changed = re.sub(r'("envFile"\s*:\s*)' + re.escape(json.dumps(old, ensure_ascii=False)), lambda m: m[1] + json.dumps(new, ensure_ascii=False), text)
    if changed == text:
        raise ValueError(f"в {LIST} путь записан необычно: поправьте envFile сами")
    return changed


def keys_folder(home):
    folder = Path(home) / FOLDER
    for one in (folder.parent, folder):
        one.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("папка ключей ~/.config/vallis/keys — ссылка или чужая: исправьте сами")
    folder.chmod(0o700)
    return folder


def _record(home):
    at = Path(home) / FOLDER / RECORD
    return at, json.loads(at.read_text(encoding="utf-8")) if at.exists() else {}


def _list_of(root):
    listed = root / LIST
    if listed.resolve() != listed:
        raise ValueError(f"{LIST} — ссылка: перенесите ключи там, где лежит сам список, ничего не менял")
    return listed, listed.read_text(encoding="utf-8")


def _free_name(folder, name, data, busy):
    """The connection's name in Latin; a number after it where another key has the name already."""
    word, i = re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-") or "source", 1
    while True:
        file = f"{word}{'' if i == 1 else f'-{i}'}.env"
        there = folder / file
        if file not in busy and not there.is_symlink() and (not there.exists() or there.is_file() and there.read_bytes() == data):
            return file
        i += 1


def move(root, home, dry=False):
    """[(source, what was done)]. Everything is looked at first; then the copies, the list, and only then the old files go.
    Broken off in the middle, the same command finishes it."""
    root = Path(root).resolve()
    listed, text = _list_of(root)
    folder, said, keys = Path(home) / FOLDER, [], {}   # keys: the old file → its new name, its value, how the list writes it
    record_at, record = _record(home)
    before, left = record.get(str(root), {}), []
    others = {file for place, files in record.items() if place != str(root) for file in files}   # another folder's keys, even with the same value
    for file, was in before.items():
        old, new = root / was["was"], folder / file
        if json.dumps(f"~/{FOLDER}/{file}") in text and (old.exists() or old.is_symlink()):
            if old.is_symlink() or not new.is_file() or old.read_bytes() != new.read_bytes():
                raise ValueError(f"подключение {file.removesuffix('.env')}: на прежнем месте другой файл, уберите его сами, ничего не менял")
            left.append(old)
            said.append((file.removesuffix(".env"), "уже перенесён, прежний файл " + ("будет убран" if dry else "убран")))
    for name, row in _sources(json.loads(text)).items():
        named = row.get("envFile")
        if not isinstance(named, str) or named.startswith(("~", "$")):
            continue
        old = Path(os.path.normpath(root / named))
        if not old.is_relative_to(root):
            continue
        if old.is_symlink() or not old.is_file():
            raise ValueError(f"подключение {name}: файл ключа — ссылка или его нет, ничего не менял")
        if old not in keys:
            data = old.read_bytes()
            keys[old] = (_free_name(folder, name, data, others | {one[0] for one in keys.values()}), data, [])
        file, _, spelled = keys[old]
        if named not in spelled:
            spelled.append(named)
            text = _renamed(text, named, f"~/{FOLDER}/{file}")
        said.append((name, "будет перенесён" if dry else "перенесён"))
    if dry:
        return said
    if keys:
        keys_folder(home)
        for old, (file, data, spelled) in keys.items():
            _put(folder / file, data, 0o600)
            before[file] = {"was": spelled[0], "mode": stat.S_IMODE(old.stat().st_mode)}
        record[str(root)] = before
        _put(record_at, json.dumps(record, ensure_ascii=False, indent=2).encode(), 0o600)
        _put(listed, text.encode("utf-8"), stat.S_IMODE(listed.stat().st_mode))
    for old in (*left, *keys):
        old.unlink()
    return said


def back(root, home):
    root = Path(root).resolve()
    listed, text = _list_of(root)
    folder, said, data = Path(home) / FOLDER, [], {}
    record_at, record = _record(home)
    moved = record.pop(str(root), {})
    for file, was in moved.items():
        old, new = root / was["was"], folder / file
        data[file] = new.read_bytes() if new.exists() else None
        if (old.exists() or old.is_symlink()) and data[file] is not None and (old.is_symlink() or old.read_bytes() != data[file]):
            raise ValueError(f"{was['was']}: на прежнем месте уже что-то лежит, ничего не менял")
        if json.dumps(f"~/{FOLDER}/{file}") in text:
            if data[file] is None:
                raise ValueError(f"{file}: в папке ключей его нет, ничего не менял")
            text = _renamed(text, f"~/{FOLDER}/{file}", was["was"])
        said.append((file.removesuffix(".env"), "возвращён"))
    for file, was in moved.items():
        if data[file] is not None:
            _put(root / was["was"], data[file], was["mode"])
    if moved:
        _put(listed, text.encode("utf-8"), stat.S_IMODE(listed.stat().st_mode))
        for file in moved:
            (folder / file).unlink(missing_ok=True)
        _put(record_at, json.dumps(record, ensure_ascii=False, indent=2).encode(), 0o600)
    return said


def main(argv, run=subprocess.run, home=None):
    parser = argparse.ArgumentParser(prog="setup.py connection-keys")
    parser.add_argument("--root", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--back", action="store_true")
    args = parser.parse_args(argv)
    home = homes.account_home(home)
    if not args.back and not args.dry_run and (refusal := _catalog_refusal(run)):
        print(f"Ничего не менял: {refusal}", file=sys.stderr)
        return 1
    try:
        said = back(args.root, home) if args.back else move(args.root, home, args.dry_run)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Не сделано: {error}", file=sys.stderr)
        return 1
    print("\n".join(f"{name}: ключ {what}" for name, what in said) or "Переносить нечего: ключей подключений в рабочей папке нет")
    if said and not args.dry_run:
        print(f"Дальше: bb tools refresh, один вызов каждого подключения на чтение, {LIST} — в репозиторий организации")
    return 0
