"""С146: the organization's rules reach the employee's folders by themselves.

Every few minutes a schedule runs `rules_update.py run`: it fetches main of the organization repository, checks the new
version aside and then lets git put it into the working copies: `git merge --ff-only`, and `git reset --keep` on the way
back. Git itself keeps edits and own commits; foreign files it keeps only in a full copy, so they are looked for here.
Silent when there is nothing to say.

Git writes a file anew, so for a fraction of a millisecond it is not there (measured 0.4 ms per update). A run cut off
in the middle leaves a half: the copy is then not touched any more, and the message names the folder and the command.
"""
import argparse
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

import organization

BRANCH = "main"
QUIET_FOR = 3600                # seconds without GitHub, or with a busy folder, before anyone hears of it
QUIET = ("offline", "busy")
CODEX_RULES_LIMIT = 32 * 1024   # project_doc_max_bytes of Codex: what does not fit is cut off silently
KEEP_EVENTS = 50
SECRETS = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{36}|\bgithub_pat_[A-Za-z0-9_]{40}"
                     rb"|\b\d{8,10}:AA[A-Za-z0-9_-]{33}|\bsk-[A-Za-z0-9_-]{32}|\bAKIA[0-9A-Z]{16}\b")
LINKS = re.compile(r"\]\((<[^<>\n]*>|(?:[^()\s]|\([^()\s]*\))+)")
# Examples, not links or marks of the text itself: fences, `code`, comments, lines set off by four spaces (not items of a list).
CODE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[^\n]*$|`[^`\n]+`|<!--.*?-->|^(?: {4}|\t)(?![ \t]*(?:[-*+]|\d+[.)]) )[^\n]*$", re.M | re.S)


class Stop(Exception):
    """The copy is left as it is; kind — why, text — for the coordinator."""
    goal = None   # the version that could not be put in

    def __init__(self, kind, text):
        super().__init__(text)
        self.kind, self.text = kind, text.encode("utf-8", "backslashreplace").decode()


def git(copy, *args, timeout=90, index=None):
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C", **({"GIT_INDEX_FILE": index} if index else {}))
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.quotepath=off", *args], cwd=copy, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=True
                          ).stdout.decode("utf-8", "surrogateescape").strip("\n")


def paths(copy, version):
    """Files and folders of a version, also those a sparse copy does not have on the disk."""
    return set(git(copy, "ls-tree", "-r", "-t", "-z", "--name-only", version).split("\0")) - {""}


def ancestor(copy, older, newer):
    return git(copy, "merge-base", older, newer) == older


# --- the check of a version aside -----------------------------------------------------------------------------------

def lay_out(copy, version, folder):
    """The version as this (sparse) copy will have it, in a folder of its own."""
    folder.mkdir()
    git(copy, f"--git-dir={git(copy, 'rev-parse', '--absolute-git-dir')}", f"--work-tree={folder}",
        "read-tree", "--reset", "-u", version, index=f"{folder}.index")


def secrets_of(folder):
    """{value: file}; the values stay here and are never repeated."""
    return {found: file.relative_to(folder).as_posix() for file in folder.rglob("*")
            if file.is_file() and not file.is_symlink() for found in SECRETS.findall(file.read_bytes())}


def unreadable(error):
    """What the YAML parser stumbled on, without a word of the text: it may be somebody's password."""
    mark = getattr(error, "problem_mark", None)
    return type(error).__name__ + (f" в {mark.name} (строка {mark.line + 1})" if mark else "")


def problems_of(folder, employee, there):
    """What is wrong with a version lying in the folder. there(path) — the file is in the version, though not in this
    sparse copy, or is kept only on this server, outside git."""
    found = set()
    try:
        # Who leads the shared chats is seen only with everybody's passport, and a copy has just its own.
        found |= {str(p).replace(f"{folder}/", "") for p in organization.read_organization(folder, employee)[2]
                  if not isinstance(p, organization.Notice) and "in a shared chat" not in str(p) and "leads shared chats" not in str(p)}
    except SystemExit as error:   # without the temporary folder: the same trouble must read the same on every pass
        found.add(" ".join(str(error).replace(f"{folder}/", "").split())[:200])
    except Exception as error:   # a broken YAML file: any parser error means the description is not readable
        found.add("описание не читается: " + unreadable(error).replace(f"{folder}/", ""))
    rules = [folder / "AGENTS.md", folder / "employees" / employee / "AGENTS.md"]
    for file in rules + [folder / "shared" / "AGENTS.md"]:
        if not file.is_file() or not file.read_bytes().strip():
            found.add(f"{file.relative_to(folder)}: файла правил нет или он пуст")
    for file in sorted(folder.rglob("*")):
        if file.is_symlink():
            goal = os.readlink(file)
            if os.path.isabs(goal) or not Path(os.path.normpath(file.parent / goal)).is_relative_to(folder):
                found.add(f"{file.relative_to(folder)}: ссылка ведёт за пределы репозитория")
        if file.is_symlink() or not file.is_file() or file.suffix not in (".md", ".yml", ".yaml", ".json"):
            continue
        name = file.relative_to(folder).as_posix()
        try:
            text = file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            found.add(f"{name}: не текст в UTF-8")
            continue
        plain = CODE.sub("", text) if file.suffix == ".md" else text
        if re.search(r"^(<{7}|>{7}) ", plain, re.M):
            found.add(f"{name}: остались метки конфликта")
        if file.name == "SKILL.md":
            found |= skill_problems(name, text)
        if file.suffix == ".md":
            for link in LINKS.findall(plain):
                link = unquote(re.split(r"[#?]", link.strip("<>"))[0])
                if not link or re.match(r"[a-z][a-z0-9+.-]*:", link, re.I) or link.startswith("/"):
                    continue
                where = os.path.normpath(file.parent.relative_to(folder) / link)
                if not (folder / where).exists() and not there(where):
                    found.add(f"{name}: ссылка на файл, которого нет, — {link}")
    return found


def skill_problems(name, text):
    head = re.match(r"---\n(.*?)\n---", text, re.S)
    if not head:
        return {f"{name}: нет заголовка навыка"}
    try:
        import yaml
        fields = yaml.safe_load(head.group(1))
    except ImportError:
        return set()
    except Exception as error:
        return {f"{name}: заголовок навыка не читается: {unreadable(error)}"}
    return set() if isinstance(fields, dict) and fields.get("name") else {f"{name}: в заголовке навыка нет name"}


def rules_size(folder, employee):
    return sum(f.stat().st_size for f in (folder / "AGENTS.md", folder / "employees" / employee / "AGENTS.md")
               if f.is_file())


def check(copy, employee, old, new, limit=CODEX_RULES_LIMIT):
    """Stops on what the new version breaks; what was wrong before it is not a reason to keep the old one."""
    was_there, will_be = paths(copy, old), paths(copy, new)

    def local(path):
        return path not in was_there and (copy / path).exists()

    with tempfile.TemporaryDirectory(prefix="vallis-rules-") as place:
        was, will = Path(place) / "old", Path(place) / "new"
        try:
            lay_out(copy, old, was)
            lay_out(copy, new, will)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):   # a copy without all objects asks the server
            raise Stop("offline", "не удалось получить файлы новой версии") from None
        broken = problems_of(will, employee, lambda p: p in will_be or local(p))
        plain = {re.sub(r" \(строка \d+\)", "", p)   # the same trouble a line lower is not a new one
                 for p in problems_of(was, employee, lambda p: p in was_there or local(p))}
        broken = {p for p in broken if re.sub(r" \(строка \d+\)", "", p) not in plain}
        known = secrets_of(was)
        broken |= {f"{file}: похоже на секрет" for value, file in secrets_of(will).items() if value not in known}
        size = rules_size(will, employee)
        if size > limit and size > rules_size(was, employee):
            broken.add(f"правила — {size} байт, Codex прочтёт только {limit}")
    if broken:
        shown = sorted(broken)
        more = f" и ещё {len(shown) - 3}" if len(shown) > 3 else ""
        raise Stop("invalid", "; ".join(shown[:3]) + more)


# --- one copy -------------------------------------------------------------------------------------------------------

def links(copy, employee, row):
    """New skills get their links, as the installer does; until that has worked, every pass tries again."""
    if not row.get("links"):
        return
    try:
        managed, _ = organization.link_skills(copy, employee)
        if (copy / ".git").is_dir():   # a worktree shares the list of its repository
            organization.exclude_installation_files(copy, employee, managed)
    except (SystemExit, OSError) as error:
        raise Stop("links", f"ссылки на навыки не поставлены: {error}") from None
    del row["links"]


def edited(copy):
    rows = git(copy, "status", "--porcelain", "-z", "--untracked-files=no", "--no-renames").split("\0")
    return [row[3:] for row in rows if row]


def names(paths):
    return ", ".join(paths[:5]) + (f" и ещё {len(paths) - 5}" if len(paths) > 5 else "")


def index_lock(copy):
    return copy / git(copy, "rev-parse", "--git-path", "index.lock")


def in_the_way(copy, head, goal):
    """Foreign files where the version brings its own: in a sparse copy git (2.43) overwrites them without a word."""
    ours, found = paths(copy, head), set()
    for path in filter(None, git(copy, "diff", "--name-only", "--no-renames", "--diff-filter=A", "-z", head, goal).split("\0")):
        parts = path.split("/")
        found |= {place for i in range(1, len(parts)) if (place := "/".join(parts[:i])) not in ours
                  and os.path.lexists(copy / place) and ((copy / place).is_symlink() or not (copy / place).is_dir())}
        if path not in ours and os.path.lexists(copy / path):
            found.add(path)
        elif path in ours:   # a folder of the version becomes a file
            found |= set(git(copy, "ls-files", "--others", "-z", "--", path).split("\0")) - {""}
    return sorted(found)


def moved(row):
    step = row.pop("applying")
    row.update(version=step["to"], links=True)
    if step.get("back"):
        row.pop("previous", None)
    else:
        row.update(previous=step["from"], at=step["at"])


def left_half(copy, row):
    """A move that was cut off: finished after all, not begun — or a half, which is only told about."""
    step, lock = row["applying"], index_lock(copy)
    head = git(copy, "rev-parse", "HEAD")
    if not lock.exists():   # git holds it while it writes the files, and moves the branch after them
        if head == step["to"]:
            return moved(row)
        if not edited(copy) and not (head == step["from"] and in_the_way(copy, head, step["to"])):
            del row["applying"]
            return
    there = f"git -C {shlex.quote(str(copy))}"
    raise Stop("broken", f"обновление прервалось посередине, папку не трогаю. Сначала посмотрите, нет ли там чужой работы: "
               f"{there} status; {there} diff {step['to']}; {there} log {step['to']}..HEAD\nПочинка (стирает правки), дальше обновление пойдёт само:\n"
               f"rm -f {shlex.quote(str(lock))} && {there} reset --hard {step['to']}")


def move(copy, row, save, head, goal, *command, back=False):
    """head → goal by git. The row keeps «from — to» meanwhile: that is how a cut-off run is known."""
    if foreign := in_the_way(copy, head, goal):
        raise Stop("in_the_way", f"на месте новых файлов лежат посторонние: {names(foreign)}")
    row["applying"] = {"from": head, "to": goal, "back": back, "at": time.time()}
    save()
    try:
        git(copy, *command, goal)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        said = (error.stderr or b"").decode("utf-8", "replace").lower()
        # Git looks at everything before it writes: with one of these answers it has not begun.
        refused = next((stop for sign, stop in {
            "index.lock": ("busy", "в папке работает другая команда git"),
            "fast-forward": ("busy", "во время обновления в папке появился новый коммит"),
            "middle of a merge": ("busy", "в папке не закончено слияние"),
            "not concluded your merge": ("busy", "в папке не закончено слияние"),
            "untracked": ("in_the_way", "на месте новых файлов лежат посторонние"),
            "local changes": ("edited", "файлы изменили во время обновления"),
            "not uptodate": ("edited", "на месте прежней версии лежат правки"),
            "overwritten by merge": ("edited", "на месте прежней версии лежат правки")}.items() if sign in said), None)
        if not refused:
            left_half(copy, row)
            if git(copy, "rev-parse", "HEAD") == goal:   # killed when everything was done
                return
        row.pop("applying", None)
        raise Stop(*(refused or ("failed", "git не смог обновить папку"))) from None
    moved(row)


def update_copy(copy, employee, row, save=lambda: None, limit=CODEX_RULES_LIMIT):
    """One copy to the newest main. Raises Stop, the copy is then as it was — or, with "broken", a half."""
    if (copy / ".bb" / "hands-off").exists():
        return "hands_off"
    if row.get("applying"):
        left_half(copy, row)
    try:
        git(copy, "fetch", "--quiet", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise Stop("offline", "нет связи с репозиторием организации") from None
    head, goal = git(copy, "rev-parse", "HEAD"), git(copy, "rev-parse", f"refs/remotes/origin/{BRANCH}")
    if ancestor(copy, goal, head):
        links(copy, employee, row)
        return "current"
    try:
        if not ancestor(copy, head, goal):
            raise Stop("own_commits", "в папке свои коммиты, которых нет в main, или историю main переписали")
        if by_hand := edited(copy):
            raise Stop("edited", "в папке изменены файлы: " + names(by_hand))
        check(copy, employee, head, goal, limit)
        move(copy, row, save, head, goal, "merge", "--ff-only", "--quiet")
    except Stop as stop:
        stop.goal = goal
        raise
    links(copy, employee, row)
    return "updated"


# --- the schedule: state, messages, commands ------------------------------------------------------------------------

class State:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file = self.folder / "rules-update.json"
        self.data = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        self.data.setdefault("enabled", False)
        self.data.setdefault("paused", False)
        self.data.setdefault("copies", {})
        self.data.setdefault("events", [])

    def save(self):
        temp = self.file.with_suffix(".new")
        temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, self.file)

    def tell(self, copy, kind, text, now):
        """One line for the coordinator. The reader remembers the last id it has passed on."""
        number = (self.data["events"][-1]["id"] if self.data["events"] else 0) + 1
        self.data["events"] = [*self.data["events"], {"id": number, "at": int(now), "copy": copy, "kind": kind,
                                                      "text": text}][-KEEP_EVENTS:]
        return text


def advice(kind):
    return {"edited": "Сохраните правку в репозиторий или уберите её.",
            "in_the_way": "Уберите или переименуйте эти файлы.",
            "own_commits": "Перенесите коммиты в main.",
            "invalid": "Поправьте в репозитории: следующий коммит проверю заново.",
            "offline": "Проверьте доступ к GitHub с этого сервера.",
            "busy": "Проверьте, не осталась ли в папке незавершённая команда git.",
            "failed": "Нужен разбор на сервере.", "links": "Нужен разбор на сервере."}.get(kind, "")


def run(state, now=None, update=update_copy, say=lambda line: None):
    """One pass over the copies. Says and returns the lines worth saying; usually none."""
    now = time.time() if now is None else now
    if not state.data["enabled"]:
        return []
    said, employee = [], state.data["employee"]

    def tell(name, kind, text):
        said.append(state.tell(name, kind, f"{employee}, {name}: {text}", now))
        state.save()
        say(said[-1])

    for name, row in state.data["copies"].items():
        stop = None
        try:
            if state.data["paused"]:
                if row.get("applying"):   # a half is told about also then
                    left_half(Path(name), row)
                    state.save()
                continue
            result = update(Path(name), employee, row, state.save)
        except Stop as caught:
            stop = caught
        except Exception as error:   # one broken copy must not keep the others on old rules
            stop = Stop("failed", f"обновление не удалось: {type(error).__name__}")
        row["checked"] = int(now)
        if stop is None and result == "hands_off":
            state.save()
            continue
        if stop is None:
            told = row.pop("told", None)
            for key in ("problem", "quiet"):
                row.pop(key, None)
            state.save()
            if told:
                tell(name, "resolved", "правила снова обновляются.")
            continue
        # A reason is told once until the copy is updated again: an edit that grows is the same reason, another broken
        # version is not. A lost connection and a busy folder pass by themselves and are told only if they do not.
        quiet = stop.kind in QUIET
        if not quiet:
            row.pop("quiet", None)
        before = row.get("quiet" if quiet else "problem") or {}
        since = before["since"] if before and (quiet or before["kind"] == stop.kind) else int(now)
        row["quiet" if quiet else "problem"] = {"kind": stop.kind, "text": stop.text, "goal": stop.goal, "since": since}
        reason = "quiet" if quiet else f"{stop.kind} {stop.goal}" if stop.kind == "invalid" else \
            f"broken {row['applying']['to']}" if stop.kind == "broken" else stop.kind
        told = row.setdefault("told", [])
        state.save()
        if reason not in told and (not quiet or now - since >= QUIET_FOR):
            told.append(reason)
            lead = "правила обновлены, но " if stop.kind == "links" else "новые правила не применены — "
            tell(name, stop.kind, stop.text if stop.kind == "broken" else f"{lead}{stop.text}. {advice(stop.kind)}")
    return said


def update_once(copy, employee, folder=None):
    """The installer's update of one copy. If the schedule leads this copy, its memory is used: a cut-off run stays known,
    and after a rollback the version that was taken back does not return with an installation."""
    if folder and (Path(folder) / "rules-update.json").exists():
        with open(Path(folder) / "rules-update.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = State(folder)
            row = state.data["copies"].get(str(Path(copy).resolve()))
            if row is not None:
                try:
                    if state.data["paused"]:
                        if row.get("applying"):
                            left_half(copy, row)
                        return "paused"
                    return update_copy(copy, employee, row, state.save)
                finally:
                    state.save()
    return update_copy(copy, employee, {})


def rollback(state):
    """The urgent way back: the version before the last update, and the updates wait for `resume`."""
    lines, employee = [], state.data.get("employee")
    state.data["paused"] = True   # first: the schedule must not bring the version back in between
    for name, row in state.data["copies"].items():   # an update that was cut off at its very end is the last one too
        try:
            if row.get("applying"):
                left_half(Path(name), row)
        except Exception:
            pass   # told below
    # A copy that did not get the last version is not taken a version further back, also when the command is repeated.
    fresh = max((row for row in state.data["copies"].values() if row.get("at")), key=lambda row: row["at"], default={})
    half = max((row["applying"] for row in state.data["copies"].values() if row.get("applying") and not row["applying"]["back"]),
               key=lambda step: step["at"], default=None)
    last = half["to"] if half and half["at"] > fresh.get("at", 0) else fresh.get("version") if fresh.get("previous") else None
    bad = state.data.get("back_from") or last
    if bad:
        state.data["back_from"] = bad
    state.save()

    def back(copy, row):
        if (copy / ".bb" / "hands-off").exists():
            return "не тронута — в ней метка .bb/hands-off"
        if row.get("applying"):
            left_half(copy, row)
        head, goal = git(copy, "rev-parse", "HEAD"), row.get("previous")
        if not goal:
            return f"возвращать нечего, стоит версия {head[:7]}"
        if head != row["version"]:
            return "не тронута — её текущую версию поставило не обновление"
        if head != bad:
            return "не тронута — последней версии она не получала"
        if git(copy, "diff", "--cached", "--name-only"):
            return "не тронута — в папке есть правки, подготовленные к коммиту"
        changes = git(copy, "diff", "--name-only", "--no-renames", "-z", head, goal).split("\0")
        if gone := sorted(set(git(copy, "ls-files", "--deleted", "-z").split("\0")) & set(changes) - {""}):
            raise Stop("edited", "в папке удалены файлы: " + names(gone))
        move(copy, row, state.save, head, goal, "reset", "--keep", "--quiet", back=True)   # refuses if edits are in the way
        done = f"возвращена версия {goal[:7]} вместо {head[:7]}"
        try:
            links(copy, employee, row)
        except Stop as stop:
            done += f", но {stop.text}"
        return done

    for name, row in state.data["copies"].items():
        try:
            line = back(Path(name), row)
        except Stop as stop:
            line = stop.text if stop.kind == "broken" else f"не тронута — {stop.text}"
        except Exception as error:   # the other copies must get their version back anyway
            line = f"вернуть не удалось: {type(error).__name__}"
        lines.append(f"{name}: {line}")
        state.save()
    return lines + ["Обновление на паузе до команды resume."]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Правила организации: автоматическое обновление рабочих папок")
    parser.add_argument("--state", required=True, help="папка состояния этой установки")
    commands = parser.add_subparsers(dest="command", required=True)
    enable = commands.add_parser("enable", help="включить (один раз)")
    enable.add_argument("--employee", required=True)
    enable.add_argument("--copy", action="append", required=True, help="рабочая папка; можно несколько")
    enable.add_argument("--main-protected", required=True, metavar="КТО И КОГДА",
                        help="кто и когда проверил, что main защищён: любой коммит в нём станет правилом для агентов")
    for name, text in (("run", "один проход (его вызывает расписание)"), ("status", "состояние, JSON"),
                       ("pause", "остановить"), ("resume", "продолжить"),
                       ("rollback", "вернуть прежнюю версию и остановить")):
        commands.add_parser(name, help=text)
    args = parser.parse_args(argv)
    Path(args.state).mkdir(parents=True, exist_ok=True)
    with open(Path(args.state) / "rules-update.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if args.command == "run" else 0))
        except BlockingIOError:
            return 0   # the previous pass is still at work
        state = State(args.state)
        if args.command == "enable":
            if not args.main_protected.strip():
                parser.error("--main-protected: назовите, кто и когда проверил защиту main")
            copies = [str(Path(c).resolve()) for c in args.copy]
            for copy in copies:
                if not (Path(copy) / ".git").exists():
                    parser.error(f"{copy}: это не копия репозитория")
            state.data.update(enabled=True, employee=args.employee, main_protected=args.main_protected.strip(),
                              copies={c: state.data["copies"].get(c, {}) for c in copies})
            state.save()
            print("Включено.")
        elif args.command == "run":
            run(state, say=lambda line: print(line, flush=True))
        elif args.command == "status":
            print(json.dumps(state.data, ensure_ascii=False, indent=1))
        elif args.command == "rollback":
            print("\n".join(rollback(state)))
        else:
            state.data["paused"] = args.command == "pause"
            if args.command == "resume":
                state.data.pop("back_from", None)
            state.save()
            print("Обновление остановлено." if state.data["paused"] else "Обновление продолжается.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
