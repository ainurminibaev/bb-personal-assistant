"""The record of an assistant's first installation (С188).

A new assistant works with its owner only. That it is new is written down once, before the platform, the bridge and the hooks
are installed; it is never guessed from files that are not there. No record: an installation that stood before, its people keep
their access. The platform, the bridge and the guard each remember that this assistant was new: a record lost or broken later
lets nobody in. One carried over is not closed by a broken record: acceptance says it has to be put back."""
import json, os, stat, tempfile, time
from pathlib import Path

RECORD = Path("local") / "installation.json"
SCHEMA, LARGEST = 1, 4096
BROKEN = "broken"   # there is something in its place and it is not a record


def read(root):
    """The record of this workspace, BROKEN, or None: nothing there."""
    path = Path(root) / RECORD
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return BROKEN
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > LARGEST:
            return BROKEN
        record = json.loads(os.read(fd, LARGEST + 1))
    except (OSError, ValueError, RecursionError):
        return BROKEN
    finally:
        os.close(fd)
    known = isinstance(record, dict) and record.get("schema") == SCHEMA and isinstance(record.get("first"), bool)
    return record if known else BROKEN


def says_first(record):
    """Only a whole record that says it closes people; a broken one is a fault to repair, not a new assistant."""
    return isinstance(record, dict) and record["first"]


def write(root, first, version, now=None):
    """Put the record down whole or not at all, and never over another one."""
    path = Path(root) / RECORD
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = {"schema": SCHEMA, "first": first, "version": version,
              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))}
    if not first:
        record["moved"] = True   # an assistant from before the record, carried over: its people stay as they were
    fd, fresh = tempfile.mkstemp(dir=path.parent, prefix=".installation.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(json.dumps(record) + "\n")
            file.flush()
            os.fsync(file.fileno())
        os.link(fresh, path)
    finally:
        os.unlink(fresh)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    if read(root) != record:
        raise OSError(f"{path} did not read back as it was written")
    return record


def anything(root):
    """Something in the folder besides what setup itself leaves before the first installation: the answers and this record."""
    return any(path.name != "local" or not path.is_dir() or {p.name for p in path.iterdir()} - {"modules.yml", RECORD.name}
               for path in Path(root).iterdir())


def carried(root, template):
    """What of an earlier assistant is in the folder, in words; [] — nothing: a folder alone does not make it a move."""
    root, found = Path(root), []
    if any((root / "local" / "cases").glob("*.md")):
        found.append("дела")
    try:
        if (root / "projects.md").read_bytes() != Path(template).read_bytes():
            found.append("список проектов")
    except OSError:
        pass
    return found


ASK = ("Помощник ставится впервые или переносится? Впервые — он отвечает только вам, другие люди закрыты. "
       "Перенос — доступ людей останется, каким был. [впервые / перенос]: ")
NOT_ASKED = ("УСТАНОВКА НЕ НАЧАТА: в папке {root} уже что-то есть, а записи о первой установке нет.\n"
             "Скажите прямо: --first-install — помощник новый, отвечает только вам; --moved — перенос прежнего, доступ людей "
             "останется, каким был.")
NOTHING_CARRIED = ("УСТАНОВКА НЕ НАЧАТА: это не похоже на перенос. В папке {root} нет ни дел, ни списка проектов прежнего помощника, "
                   "и в этом BB нет его бота.\nСначала восстановите копию прежнего помощника. Если он новый — --first-install.")
RECORDED = ("УСТАНОВКА НЕ НАЧАТА: в {path} уже записано другое, чем {said}. Запись о первой установке не меняется. "
            "Повторите команду без этого ключа.")
STANDS = "УСТАНОВКА НЕ НАЧАТА: помощник в этом BB уже стоит, --first-install и --moved не нужны. Повторите команду без них."
BOT_TAKEN = ("УСТАНОВКА НЕ НАЧАТА: в этом BB уже есть бот со своим владельцем. Новому помощнику нужен отдельный BB. "
             "Это прежний помощник в другой папке — --moved.")


def decide(root, stands, bot, template, said=None, ask=None):
    """True — first, False — moved: a record has to be written; None — it is there or not needed. Changes nothing.

    stands — BB has a project in this folder; bot — the bridge of this BB already has an owner; said — "first" or "moved" from
    the command line; ask — a question to the person at the terminal, None without one."""
    root = Path(root)
    record = read(root)
    if record is not None:
        if said and (record == BROKEN or record["first"] is not (said == "first")):
            raise SystemExit(RECORDED.format(path=root / RECORD, said="--first-install" if said == "first" else "--moved"))
        return None
    if stands:
        if said:
            raise SystemExit(STANDS)
        return None
    empty = not (root.exists() and anything(root))
    if said is None and empty and not bot:
        return True
    while said is None:
        if ask is None:
            raise SystemExit(NOT_ASKED.format(root=root) if not empty else BOT_TAKEN)
        said = {"впервые": "first", "first": "first", "перенос": "moved", "moved": "moved"}.get(ask(ASK).strip().lower())
    if said == "first":
        if bot:
            raise SystemExit(BOT_TAKEN)
        return True
    if not bot and not carried(root, template):
        raise SystemExit(NOTHING_CARRIED.format(root=root))
    return False
