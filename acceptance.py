"""Acceptance by deed (С114): the checks of an employee's installation that need no person and no model.

    setup.py acceptance [--workspace FOLDER] [--json]

One line per check: «прошло», or «не прошло — что сделать», or «решение владельца» (a known state the owner chose).
The result is saved to local/acceptance.json next to the tools report; the short daily check and the readiness check
after an update (С107) read the same list. Checks with a person (a picture in the private chat, «send the code»,
a mention in a test group) come in the next version.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import codex_requirements
import organization
import rule_values
import work_tools

OK, FAIL, OWNER, UNCHECKED = "прошло", "не прошло", "решение владельца", "не проверено"
# Fingerprints of the model logins of the server's employees (only 8 hex of a hash, never a value): a folder the
# administrator makes once (root, mode 1777); each acceptance writes its own print and reads the others.
PRINTS = Path("/var/lib/vallis-agents/login-prints")


def _row(check, state, text, action=""):
    return {"id": check, "state": state, "text": text, "action": action}


GUARD = Path(__file__).resolve().parent / "hooks" / "guest-thread-guard.py"


ANY_FOLDER = "/"   # outside every project: what is in force there is the account's own


def package_guard():
    """The guard of this release: it says who is a guest; the installed copy is compared with it."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("release_guest_guard", GUARD)
    guard = importlib.util.module_from_spec(spec)
    quiet, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(guard)
    finally:
        sys.dont_write_bytecode = quiet
    return guard


def guest_folders(root, data_dir):
    """The project folder and the folders of conversations with guests: their own folders, code worktrees. Archived ones
    too while the folder stands: the bridge brings such a conversation back with the next message."""
    import sqlite3
    guard = package_guard()
    bb = sqlite3.connect(f"file:{data_dir}/bb.db?mode=ro", uri=True)
    try:
        rows = bb.execute("select t.id, e.path from threads t join environments e on e.id = t.environment_id "
                          "where e.path is not null order by t.archived_at is not null").fetchall()
    finally:
        bb.close()
    folders = {str(root)}
    for thread, folder in rows:
        if folder not in folders and os.path.isdir(folder) and guard.guest_thread(thread, str(data_dir)):
            folders.add(folder)
    return [str(root), *sorted(folders - {str(root)})]


def guards_behind(root, data_dir, home):
    """Every copy of the guard that conversations with guests start, compared with this release: those of the project folder, of the
    conversations' own folders, and those the agents' settings there and of the account name. Returns the ones that are not it."""
    copies = {Path(root) / ".bb" / "hooks" / GUARD.name}
    folders = [Path(folder) for folder in guest_folders(root, data_dir)]
    codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    settings = [codex_home / "hooks.json"]
    for folder in (*folders, home):
        settings += [folder / ".codex" / "hooks.json", folder / ".claude" / "settings.json", folder / ".claude" / "settings.local.json"]
        own = folder / ".bb" / "hooks" / GUARD.name
        copies |= {own} if own.exists() else set()
    for file in settings:
        if file.is_file():
            copies |= {Path(one) for one in re.findall(r"python3 (/[^\"'\\]*?/\.bb/hooks/" + re.escape(GUARD.name) + ")", file.read_text(encoding="utf-8"))}
    return sorted(str(one) for one in copies if not one.is_file() or one.read_bytes() != GUARD.read_bytes())


def bb_start(bb, data_dir):
    """This machine's present start of BB: its name and the first time it is seen. BB forgets old connections, so a long start looks younger."""
    host = (Path(data_dir) / "host-id").read_text().strip()
    return bb.execute("select instance_id, min(created_at) from host_daemon_sessions where instance_id = (select instance_id from "
                      "host_daemon_sessions where host_id = ? order by created_at desc limit 1)", (host,)).fetchone()


def remember_bb_start(root, data_dir):
    """Right after the guard is put or allowed: the start of BB that is older than it, by name, next to the time. An earlier release reads the time only."""
    import sqlite3
    since = Path(root) / ".bb" / "hooks" / "guard-since"
    if not since.is_file():
        return
    bb = sqlite3.connect(f"file:{data_dir}/bb.db?mode=ro", uri=True)
    try:
        name, seen = bb_start(bb, data_dir)
    finally:
        bb.close()
    if seen is not None and seen <= int(since.read_text()):
        since.with_name("guard-bb").write_text(f"{since.read_text().strip()} {name}")


def begun_before_guard(root, data_dir):
    """How many conversations with guests began before the guard was put or allowed, while BB has not been started since:
    an agent that is already running keeps the hooks it started with."""
    import sqlite3
    try:
        since = int((Path(root) / ".bb" / "hooks" / "guard-since").read_text())
    except FileNotFoundError:   # put by an earlier release
        return 0
    bb = sqlite3.connect(f"file:{data_dir}/bb.db?mode=ro", uri=True)
    try:
        began = [thread for thread, in bb.execute("select id from threads where created_at < ?", (since,))]
        guard = package_guard() if began else None
        guests = sum(bool(guard.guest_thread(thread, str(data_dir))) for thread in began)
        if not guests:
            return 0
        name, started = bb_start(bb, data_dir)
    finally:
        bb.close()
    try:
        of, before = (Path(root) / ".bb" / "hooks" / "guard-bb").read_text().split()
    except (FileNotFoundError, ValueError):
        of = before = None
    if of == str(since):   # the same guard: BB was started anew if its start has another name
        return 0 if name not in (None, before) else guests
    return 0 if started is not None and started > since else guests


def claude_to_guard(root, folders, home):
    """The folders where the guard is still to be put into Claude Code's settings: the folder's or the account's."""
    own, known = f"python3 {root / '.bb' / 'hooks' / GUARD.name}", {}

    def ours(command):
        """This project's guard, or the same guard of another project folder of the account."""
        if command not in known:
            path = Path(str(command).removeprefix("python3 "))
            known[command] = command == own or (
                str(path).endswith("/.bb/hooks/" + GUARD.name) and path.is_file() and path.read_bytes() == GUARD.read_bytes()
                and read(path.with_suffix(".json")).get("dataDir", "") == read((root / ".bb/hooks" / GUARD.name).with_suffix(".json")).get("dataDir"))
        return known[command]

    def read(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return data if isinstance(data, dict) else {}

    def entry(data):
        return any(group.get("matcher", "*") in ("*", "") and any(ours(h.get("command")) for h in group.get("hooks", []))
                   for group in data.get("hooks", {}).get("PreToolUse", []))

    account, bad = read(home / ".claude" / "settings.json"), []
    for folder in folders:
        layers = [account, *(read(Path(folder) / ".claude" / name) for name in ("settings.json", "settings.local.json"))]
        if any(data.get("disableAllHooks") for data in layers) or not any(entry(data) for data in layers):
            bad.append(folder)
    return bad


def check_guest_guard(root, data_dir, home, run=subprocess.run, employee=False):
    """The guard of this release is in place and allowed for every conversation with guests: Claude Code and Codex.
    An employee's one stands for the whole account: a folder that is made later is covered too."""
    def failed(text, action="setup.py guest-guard --workspace <папка проекта>; для разговоров в других папках ещё --account"):
        return _row("guest_guard", FAIL, text, action)

    installed = root / ".bb" / "hooks" / GUARD.name
    codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    try:
        if not installed.is_file():
            return failed("защиты гостевых разговоров нет")
        if os.stat(data_dir).st_uid != os.getuid():
            return failed("защита гостевых разговоров не проверена: приёмка запущена не от учётки агента",
                          "запустить приёмку под учёткой агента")
        if installed.read_bytes() != GUARD.read_bytes():
            return failed("файл защиты гостевых разговоров не совпадает с этим выпуском")
        folders = guest_folders(root, data_dir)
        if employee:
            folders.append(ANY_FOLDER)
        bad = claude_to_guard(root, folders, home)
        if bad:
            return failed("защиту гостевых разговоров надо поставить для Claude Code, папки: " + ", ".join(bad)[:400])
        codex = shutil.which("codex")
        if not codex and (codex_home / "config.toml").exists():
            return failed(f"защита гостевых разговоров не проверена в Codex: программы нет в PATH, а настройки есть ({codex_home})",
                          "запустить приёмку с PATH агента")
        if codex:
            done = run([sys.executable, str(GUARD.with_name("approve-guest-guard.py")), "--check", *folders],
                       capture_output=True, text=True, timeout=120)
            if done.returncode:
                said = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or ["причина не названа"]
                return failed(f"защиту гостевых разговоров надо разрешить в Codex ({codex_home}): {said[0][:400]}")
        waiting = begun_before_guard(root, data_dir) if employee else 0
        if waiting:
            return failed(f"защита гостевых разговоров ещё не действует в разговорах, начатых до неё: {waiting}",
                          "перезапустить BB этого агента, разговоры сохранятся")
    except Exception as error:  # an unreadable base or a changed one: no guess that all is well
        return failed(f"не удалось проверить защиту гостевых разговоров ({type(error).__name__})", "проверить вручную")
    where = f"Claude Code и Codex ({codex_home})" if codex else "Claude Code, Codex не установлен"
    return _row("guest_guard", OK, f"защита гостевых разговоров стоит и разрешена: {where}, папок {len(folders) - employee}" + (", и для новых папок учётки" if employee else ""))


def check_guest_tools(root, data_dir, run=subprocess.run, lists=Path("/etc/vallis-guest-guard")):
    """The organisation's own working tools, named for the guard by the administrator; no list, no line."""
    try:
        done = run([sys.executable, str(GUARD), "--work-tools-check", *guest_folders(root, data_dir)], capture_output=True, text=True, timeout=60)
        said = json.loads(done.stdout)
        count, wrong = said["count"], said["wrong"]
        source = Path(root) / "guest-tools.json"
        if not wrong and source.is_file():   # lost or changed on the way to this server
            named = work_tools.flat(work_tools.read(source))
            if any(sorted(named.get(kind, [])) != sorted(said["tools"].get(kind, [])) for kind in work_tools.KINDS):
                wrong = [f"на сервере стоит не тот список, что в {source.name}"]
        listed = lists / f"{os.getuid()}.json"
        if listed.exists():   # what the guard skips is a conversation left with the owner's rights
            on_server = json.loads(listed.read_text(encoding="utf-8"))
            if work_tools.misspelled(on_server):
                wrong.append(f"в {listed} незнакомые поля: " + ", ".join(work_tools.misspelled(on_server)))
            if source.is_file() and work_tools.read(source).get("guestThreads", {}) != on_server.get("guestThreads", {}):
                wrong.append(f"гостевые разговоры (guestThreads) на сервере не те, что в {source.name}")
    except Exception as error:
        count, wrong = 0, [f"список не проверен ({type(error).__name__})"]
    if wrong:
        return _row("guest_tools", FAIL, "рабочие инструменты организации в гостевых разговорах: " + "; ".join(wrong)[:600],
                    "администратору сервера: исправить список и повторить sudo python3 setup.py server-modules --account <учётка> --guest-tools <файл>")
    return _row("guest_tools", OK, f"рабочие инструменты организации названы для защиты: {count}") if count else None


def check_connection_keys(root, data_dir, run=subprocess.run):
    """Every connection's key lies outside the working folders and is closed in guest conversations; by names, no paths or values."""
    try:
        done = run([sys.executable, str(GUARD), "--connection-keys-check", *guest_folders(root, data_dir)], capture_output=True, text=True, timeout=60)
        said = json.loads(done.stdout)
        rows, wrong = said["rows"], [*said["wrong"], *(f"{r['name']} — {r['wrong']}" for r in said["rows"] if r["wrong"])]
    except Exception as error:
        return _row("connection_keys", FAIL, f"ключи подключений не проверены ({type(error).__name__})", "проверить вручную: python3 hooks/guest-thread-guard.py --connection-keys-check <папка>")
    if wrong:
        return _row("connection_keys", FAIL, "ключи подключений: " + "; ".join(wrong)[:600],
                    "перенести ключи: python3 setup.py connection-keys --root <папка агента>; значения из списка — в файл ключа")
    return _row("connection_keys", OK, "ключи подключений закрыты: " + ", ".join(f"{r['name']} ({r['place']})" for r in rows)[:400]) if rows else None


def check_unrecorded(root, home, description, employee, **where):
    """С36: whatever gives the organisation's data on this server is written down as a tool; the rest is named here."""
    try:
        source = Path(root) / work_tools.FILE
        data = work_tools.read(source) if source.is_file() else {}
        described = {str(n) for d in (description, employee) for n in ((d or {}).get("mcp") or {})}
        found = work_tools.unrecorded(root, home, data, described, **where)
    except Exception as error:
        return _row("work_tools", FAIL, f"инструменты организации не сверены: {str(error)[:300] or type(error).__name__}",
                    f"исправить {work_tools.FILE} в папке сотрудника")
    if found:
        return _row("work_tools", FAIL, "не записано как инструмент организации: " + ", ".join(found)[:900],
                    f"записать в {work_tools.FILE} папки сотрудника: инструмент — в tools, служебная программа без данных организации — в service")
    return _row("work_tools", OK, "всё, чем агент работает с данными организации, записано: " +
                (", ".join(t["name"] for t in data.get("tools", [])) or "своих инструментов нет"))


def check_codex_hooks(home, path=None):
    """The server keeps Codex hooks on for every account; the administrator's file, put by `setup.py server-modules`."""
    if not shutil.which("codex") and not (Path(os.environ.get("CODEX_HOME") or home / ".codex") / "config.toml").exists():
        return None
    state = codex_requirements.stands(path)
    if state is True:
        return _row("codex_hooks", OK, "хуки Codex включены для всего сервера")
    return _row("codex_hooks", FAIL, f"хуки Codex не закреплены на сервере: {state}",
                "администратору сервера: sudo python3 setup.py server-modules --account <учётка>")


def bridge_values(bb):
    config = bb("plugin", "config", "telegram-projects")
    return config.get("values", config)


def check_owner_chat(status, project_id):
    own = [b for b in status.get("chatBindings", []) if b.get("topicId") == 0]
    if not status.get("owner"):
        return _row("owner_chat", FAIL, "личка владельца не подключена: бот не привязан к владельцу",
                    "владелец открывает ссылку привязки бота (README)")
    if not own or own[0].get("projectId") != project_id:
        return _row("owner_chat", FAIL, "личка владельца не привязана к проекту сотрудника",
                    "повторить установщик: он привязывает личку сам")
    return _row("owner_chat", OK, "личка владельца привязана к проекту агента")


def check_owner(status, description, employee):
    """С180: the bridge's owner is the person of the description. Names only: the numbers stay out of the common output."""
    import organization
    if "ownerPairing" not in status:
        return None   # an older bridge does not tell
    owner, expected = status.get("owner"), status.get("ownerExpected") or {}
    people = (description or {}).get("people") or {}
    name, tid = organization.owner_person(description, employee) if description else (expected.get("name"), expected.get("id"))
    if tid is None:
        if description or not owner:
            return _row("owner", FAIL, "Telegram ID владельца не указан" + (f": {name}" if name else "") + " — "
                        + ("сверить владельца бота не с чем" if owner else "мост не выдаёт код привязки"),
                        "owner в паспорте и этот человек в people файла organization.yml" if description else "установщик с --owner-telegram-id")
        return _row("owner", UNCHECKED, "владелец бота привязан, сверить не с чем: ID владельца не записан", "установщик с --owner-telegram-id")
    who = name or "владелец из описания"
    if not owner:
        if expected.get("id") == tid and status.get("ownerPairing") == "ready":
            return _row("owner", OK, f"код привязки действует только для: {who}")
        return _row("owner", FAIL, f"мост ждёт не того владельца или ещё не знает его, а по описанию это {who}", "повторить установщик")
    if owner == tid:
        return _row("owner", OK, f"владелец бота — {who}, как в описании")
    present = next((n for n, v in people.items() if isinstance(v, dict) and v.get("telegram") == owner), "человек не из описания")
    return _row("owner", FAIL, f"владелец бота — {present}, а в описании — {who}",
                "решает нынешний владелец или администратор сервера: исправить описание или сменить владельца у моста")


def check_files(values, machine):
    if not values.get("telegramInboxRoot"):
        return _row("files", FAIL, "у моста нет папки входящих", "повторить установщик")
    host = values.get("telegramFileHostId")
    if "telegramFileHostId" in values and not host:
        return _row("files", FAIL, "у моста не задана машина для файлов — картинки и файлы не принимаются",
                    "повторить установщик: он задаёт telegramFileHostId")
    if host and machine and host != machine:
        return _row("files", FAIL, f"файлы уходят на другую машину ({host})", "исправить telegramFileHostId")
    return _row("files", OK, "файлы в чатах принимаются")


def check_access(description, owner, approved_ids):
    people = (description or {}).get("people") or {}
    wanted = {name: v.get("telegram") for name, v in people.items()
              if isinstance(v, dict) and isinstance(v.get("telegram"), int) and v.get("telegram") != owner}
    missing = [name for name, tid in wanted.items() if tid not in approved_ids]
    if not wanted:
        return _row("access", FAIL, "в описании организации нет людей с Telegram ID — куратор не сможет поручать",
                    "добавить people в organization.yml")
    if missing:
        # Whom a working installation answers is the owner's decision: an update does not open access.
        return _row("access", OWNER, "в описании организации есть, доступа нет: " + ", ".join(missing),
                    "нужен доступ — открывает владелец в списке доступа моста")
    return _row("access", OK, "люди организации и кураторы одобрены")


def check_org_copy(clone, run=subprocess.run):
    if not clone:
        return None
    fetch = run(["git", "-C", str(clone), "fetch", "-q", "origin"], capture_output=True, text=True)
    head = run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    remote = run(["git", "-C", str(clone), "rev-parse", "@{u}"], capture_output=True, text=True).stdout.strip()
    if fetch.returncode or not head or not remote:
        return _row("org_copy", FAIL, "копию описания организации не удалось сверить", "проверить зеркало описания")
    if head != remote:
        counts = run(["git", "-C", str(clone), "rev-list", "--left-right", "--count", "HEAD...@{u}"],
                     capture_output=True, text=True).stdout.split()
        dirty = run(["git", "-C", str(clone), "status", "--porcelain"], capture_output=True, text=True).stdout.strip()
        behind = counts[1] if len(counts) == 2 else "?"
        more = "; в копии есть свои незакоммиченные правки — сначала их сохранить" if dirty else ""
        return _row("org_copy", FAIL, f"копия описания организации отстала на {behind} коммит(ов){more}",
                    "обновить копию: rules-update run, а если обновление правил не включено — запустить установку ещё раз")
    return _row("org_copy", OK, "копия описания организации совпадает с зеркалом")


def check_role_values(root, clone):
    """С177: what stands in these files comes to conversations by itself. Names the file and the line, never the value."""
    found, unread = [], []
    for file, name in ((root / "AGENTS.md", "AGENTS.md роли"), (root / "local/agents-custom.md", "заметки local/agents-custom.md"),
                       *([(clone / "shared/AGENTS.md", "shared/AGENTS.md")] if clone else [])):
        try:
            found += [f"{name}, строка {n}" for n in rule_values.lines(file.read_text(errors="replace"))]
        except FileNotFoundError:
            continue
        except OSError:
            unread.append(name)
    if unread:
        return _row("role_values", FAIL, "правила не прочитались: " + ", ".join(unread), "проверить файл и права на него")
    if found:
        return _row("role_values", FAIL, "похоже на ключ или пароль в правилах, а их текст приходит в разговоры: " + "; ".join(found)[:500],
                    "значение убрать в хранилище, в правилах оставить название; сам ключ или пароль заменить")
    return _row("role_values", OK, "в правилах роли и организации похожего на ключи и пароли не найдено")


def login_fingerprint(home):
    """A short fingerprint of the model login's account (never the value): the same account → the same print."""
    auth = Path(home) / ".codex" / "auth.json"
    try:
        data = json.loads(auth.read_text())
    except (OSError, ValueError):
        return None
    account = (data.get("tokens") or {}).get("account_id") or data.get("account_id") or data.get("OPENAI_API_KEY")   # by a key: the key is the account
    return hashlib.sha256(str(account).encode()).hexdigest()[:8] if account else None


def agent_login(bb, project_id, owner_thread):
    """(agent, signed in?, how to sign in) of the agent an assistant without an organization works on, by the agent's own word."""
    import completeness
    agent = completeness.agent_at_work(bb, project_id, owner_thread)
    if agent not in completeness.AGENTS:
        return agent, None, ""
    name, command, login = completeness.AGENTS[agent]
    return name, completeness.signed_in(command), login


def check_login(own, others, agent=None, new=False):
    """others: {employee: fingerprint} of the other employees of this server (from the shared prints, when there).
    agent: see agent_login, for an assistant without an organization. The agent's word weighs more than its file.
    An agent of another kind has no word we can ask for: then the file of Codex says what it can, and the row says what it cannot.
    new: an assistant installed by 0.4.76 or later; one BB names no agent for is not taken for a signed in one."""
    if agent is not None and not agent[2]:
        name = agent[0]
        if own and (name or not new) and own not in (others or {}).values():
            return _row("model_login", OK, f"вход в Codex есть; сам {name or 'агент помощника'} не проверен")
        if not own or not name and new:
            return _row("model_login", UNCHECKED, f"вход в модель не проверен: {name or 'агент помощника неизвестен'}", "написать боту: ответил – вход есть")
    elif agent is not None:
        name, signed, login = agent
        if signed is False:
            return _row("model_login", FAIL, f"помощник работает на {name}, а вход там не выполнен: бот не ответит",
                        f"войти: {login}; или сменить агента: команда боту /model, затем /new")
        own = own if name == "Codex" else None   # the file is Codex's own
        if signed is None and not own:
            return _row("model_login", UNCHECKED, f"вход в модель не проверен: {name or 'агент помощника неизвестен'}", "запустить приёмку с PATH агента")
        if not any(fp == own for fp in (others or {}).values()):
            return _row("model_login", OK, f"вход в модель есть: {name}")
    if not own:
        return _row("model_login", FAIL, "нет входа в модель", "войти в Codex под учёткой сотрудника")
    same = sorted(name for name, fp in (others or {}).items() if fp == own)
    if same:
        return _row("model_login", OWNER, "общий вход в модель с: " + ", ".join(same)
                    + " — лимит модели один на всех; решение владельца")
    if others is None:
        return _row("model_login", UNCHECKED, "вход в модель есть; сверить с другими сотрудниками нечем",
                    "администратор сервера создаёт общую папку отпечатков (1777)")
    return _row("model_login", OK, "свой вход в модель")


def exchange_prints(me, own, folder=PRINTS):
    """Write this employee's print (644, its own file), read the others'. A file counts only when its owner is the
    account of the same name — nobody can put a print in another's name. None when the shared folder is not there."""
    import pwd
    if not folder.is_dir():
        return None
    mine = folder / me
    if own:
        try:
            if not mine.exists() or mine.stat().st_uid == os.getuid():
                mine.write_text(own)
                mine.chmod(0o644)
        except OSError:
            pass
    out = {}
    for p in folder.iterdir():
        if p.name == me or not p.is_file():
            continue
        try:
            if pwd.getpwuid(p.stat().st_uid).pw_name != p.name:
                continue
        except KeyError:
            continue
        out[p.name] = p.read_text().strip()[:8]
    return out


def check_resources(meminfo_text):
    info = {}
    for line in meminfo_text.splitlines():
        key, _, rest = line.partition(":")
        if rest.strip():
            info[key] = int(rest.split()[0])
    free_gb = info.get("MemAvailable", 0) / 1024 / 1024
    if not info.get("SwapTotal"):
        return _row("resources", FAIL, "на сервере нет подкачки", "включить подкачку 4–8 ГБ (администратор сервера)")
    if free_gb < 3:
        return _row("resources", FAIL, f"свободной памяти {free_gb:.1f} ГБ — меньше 3", "посмотреть, что держит память")
    return _row("resources", OK, f"подкачка есть, свободно {free_gb:.0f} ГБ памяти")


def check_idle(settings):
    general = settings.get("generalSettings", settings)
    minutes = general.get("idleProviderSessionTimeoutMinutes")
    if isinstance(minutes, int) and minutes > 10:
        return _row("idle", FAIL, f"простаивающие сеансы держатся {minutes} мин", "повторить установщик (ставит 10)")
    return _row("idle", OK, "простаивающие сеансы закрываются за 10 мин")


# Rules every agent must have: the mark in the common rules, the skill with the details and that skill's section.
COST_RULE = ("С61", "task-tracking", "## What a schedule costs")
OWN_RUNS_RULE = ("С162", "task-tracking", "## A program that failed")


def check_cost_rule(bb, project_id):
    """The rule about what a schedule costs, as this agent gets it: in the rules of its turns and in the installed skill."""
    return _check_rule(bb, project_id, "cost_rule", COST_RULE, "о расходе расписаний", "0.4.63")


def check_own_runs_rule(bb, project_id):
    """The rule about answering for what the agent started itself (С162)."""
    return _check_rule(bb, project_id, "own_runs_rule", OWN_RUNS_RULE, "о сбоях своих программ", "0.4.64")


def _check_rule(bb, project_id, key, rule, about, version):
    mark, skill, section = rule
    missing, repair = f"агент не видит правило {about}", f"обновить плагин personal-assistant до {version} или новее"
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump({"projectId": project_id}, f)
            f.flush()
            rules = bb("plugin", "rpc", "call", "personal-assistant", "turnRules", "--input-file", f.name) or {}
        if mark not in rules.get("text", ""):
            return _row(key, FAIL, f"{missing}: его нет в общих правилах", repair)
        listed = bb("skill", "list", "--project", project_id)
        listed = listed if isinstance(listed, list) else listed.get("skills", [])
        ours = [one for one in listed if one.get("name") == skill and one.get("scope") == "plugin"]
        if not any(section in json.dumps(bb("skill", "show", one["id"], "--project", project_id), ensure_ascii=False) for one in ours):
            return _row(key, FAIL, f"{missing}: в навыке {skill} нет нужного раздела", repair)
    except Exception as error:   # the other rows must be reported all the same
        return _row(key, FAIL, f"правило {about} проверить не удалось: {type(error).__name__}",
                    "проверить, что плагин personal-assistant работает: bb plugin list")
    return _row(key, OK, f"правило {about} агент видит")


def _daily(cron):
    """Every day or at least every working day: «0 18 * * *», «30 9 * * 1-5»."""
    fields = str(cron or "").upper().split()
    if len(fields) != 5 or fields[2:4] != ["*", "*"]:
        return False
    days = set()
    for part in re.sub("SUN|MON|TUE|WED|THU|FRI|SAT", lambda d: str("SUNMONTUEWEDTHUFRISAT".index(d[0]) // 3), fields[4]).split(","):
        ends = part.split("-")
        days |= set(range(8)) if part == "*" else set(range(int(ends[0]), int(ends[-1]) + 1)) if all(e.isdigit() for e in ends) else set()
    return set(range(1, 6)) <= days


def owner_thread_of(status, values):
    """The owner's conversation as the bridge has it now (С141): `/new` moves it and leaves the plugin's setting as it was."""
    own = next((b.get("threadId") for b in (status or {}).get("chatBindings", []) if b.get("topicId") == 0), None)
    return own or values.get("threadId")


def task_text(automation):
    """What a schedule does: the prompt of an agent's one, the stored file of a program (the list of BB names only its path)."""
    does = automation.get("execution") or {}
    if does.get("mode") != "script":
        return str(does.get("prompt") or "")
    try:
        return Path(str(does.get("storedScriptPath") or "")).read_text(errors="replace")
    except OSError:
        return ""


def check_daily_cases(automations, values, owner_thread):
    """С151, С162: one daily check walks all the cases and what the programs brought; it is a program and wakes the owner's
    conversation only when there is something to go through."""
    every_day = [a for a in automations if a.get("enabled") and _daily((a.get("trigger") or {}).get("cron"))]
    quiet = [a for a in every_day if "case check --daily" in task_text(a)]
    turns = [a for a in every_day if "case check --all" in str((a.get("execution") or {}).get("prompt"))
             and (not owner_thread or (a.get("execution") or {}).get("targetThreadId") == owner_thread)]
    if not quiet and not turns:
        return _row("daily_cases", FAIL, "нет включённой ежедневной сверки всех дел", "python3 setup.py daily-cases")
    if turns:
        return _row("daily_cases", OWNER, "ежедневная сверка дел включена, но ход агента идёт и в день без работы — поставить прежнее расписание "
                    + ", ".join(str(a.get("id")) for a in turns) + " на паузу" + ("" if quiet else " и выполнить python3 setup.py daily-cases"))
    if not values.get("overdueWaits"):
        return _row("daily_cases", OWNER, "ежедневная сверка дел включена; просроченные ожидания она только перечисляет (настройка overdueWaits выключена)")
    return _row("daily_cases", OK, "ежедневная сверка дел включена, просроченные ожидания разбираются")


def check_configured(plugin_list_text):
    for line in plugin_list_text.splitlines():
        if line.startswith("personal-assistant@") and "configure failed" in line:
            return _row("configured", FAIL, "платформа не настроилась — навыки не выдаются",
                        "bb plugin reload personal-assistant")
    return _row("configured", OK, "платформа настроена")


RIGHTS_WAIT = 180   # the bridge asks Telegram about the groups one by one: a second and more for each


def check_colleagues(values, description, name, employee, clone):
    """С74: a colleague agent the bridge does not know for one is answered as a person: two agents may talk without end."""
    known = re.findall(r"\d+", str(values.get("agentBots") or ""))
    missing = [i for i in organization.agent_bot_ids(description, name, employee, clone) if i not in known]
    if missing:
        return _row("colleagues", FAIL, f"боты других агентов организации не записаны у моста: {len(missing)}; их сообщения он примет за сообщения людей",
                    "выполнить установщик ещё раз: он дополнит список agentBots")
    return _row("colleagues", OK, "боты других агентов организации записаны у моста" if known else "других агентов в описании организации нет")


def check_ranks(values, description, name, employee, clone, root, data_dir, home):
    """С185: who sets tasks to whom among the agents, as the bridge has it. None — an older bridge."""
    if not {"seniorAgents", "juniorAgents"} <= set(values):
        return None
    seniors, juniors, notes = organization.agent_ranks(description, name, employee, clone)
    if [re.findall(r"\d+", str(values.get(key) or "")) for key in ("seniorAgents", "juniorAgents")] != [seniors, juniors]:
        return _row("ranks", FAIL, "старшинство агентов у моста не такое, как в описании организации", "выполнить установщик ещё раз")
    behind = guards_behind(root, data_dir, home) if seniors or juniors else []
    if behind:
        return _row("ranks", FAIL, "старшинство агентов записано, а защита разговоров не этого выпуска: " + ", ".join(behind)[:400],
                    "перезагрузить платформу (bb plugin reload personal-assistant) и выполнить установщик ещё раз")
    return _row("ranks", OK, f"старших агентов {len(seniors)}, младших {len(juniors)}" + ("; старшинства нет – " + "; ".join(notes) if notes else ""))


def bot_rights_answer(run=subprocess.run):
    """`bb telegram-projects check-rights --json` once: (answer, None) or (None, the failed row)."""
    env = {k: v for k, v in os.environ.items() if k != "BB_THREAD_ID"}
    try:
        res = run(["bb", "telegram-projects", "check-rights", "--json"],
                  capture_output=True, text=True, timeout=RIGHTS_WAIT, env=env)
    except subprocess.TimeoutExpired:
        return None, _row("group_rights", FAIL, f"проверка прав бота в группах не ответила за {RIGHTS_WAIT} с",
                    "проверить связь с Telegram и повторить приёмку")
    except OSError as exc:
        return None, _row("group_rights", FAIL, f"не удалось запустить проверку прав бота в группах ({exc})",
                    "проверить наличие bb в PATH и повторить приёмку")
    stdout = (res.stdout or "").strip()
    stderr = (res.stderr or "").strip()
    if res.returncode != 0:
        low = stderr.lower()
        is_old_bridge = (
            res.returncode == 2
            and ("usage:" in low or "unknown command" in low or ("unexpected_argument" in low and "check-rights" in low))
        )
        if is_old_bridge:
            return None, _row("group_rights", UNCHECKED,
                        "мост не поддерживает проверку прав в группах (нужен telegram-projects 0.9.84+)",
                        "обновить telegram-projects до 0.9.84+")
        detail = f" ({stderr.splitlines()[0][:120]})" if stderr else ""
        return None, _row("group_rights", FAIL, f"права бота в группах не удалось проверить{detail}",
                    "проверить подключение бота и повторить приёмку")
    try:
        data = json.loads(stdout) if stdout else {}
    except ValueError:
        return None, _row("group_rights", FAIL, "ответ проверки прав бота в группах не удалось разобрать",
                    "проверить версию и состояние telegram-projects")
    return data, None


def check_group_rights(run=subprocess.run, answer=None):
    """С117 / С114: verify real bot rights in connected groups via `bb telegram-projects check-rights --json`."""
    data, failed = answer or bot_rights_answer(run)
    if failed:
        return failed
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(groups, list) or any(not isinstance(g, dict) for g in groups):
        return _row("group_rights", FAIL, "проверка прав бота в группах вернула неожиданный ответ",
                    "проверить версию и состояние telegram-projects")
    if data.get("ok") is False and not groups:
        return _row("group_rights", FAIL, "проверка прав бота в группах завершилась с ошибкой",
                    "проверить права бота и состояние telegram-projects")
    if not groups:
        return _row("group_rights", OK, "подключённых групп нет — права в группах не требуются")
    # A group the bot is no longer in (left, or turned into a supergroup under another number) needs no rights.
    gone = [g for g in groups if not g.get("ok")
            and (g.get("status") in ("left", "kicked") or g.get("status") == "unknown" and g.get("error") == "telegram_400")]
    bad = [g for g in groups if not g.get("ok") and g not in gone]
    if gone and not bad:
        return _row("group_rights", OK, f"права бота в группах есть; прежних групп, где бота уже нет: {len(gone)}")
    if bad:
        def _label(g):
            title = str(g.get("title") or "").strip()
            if title:
                return f"«{title}»"
            cid = g.get("chatId")
            return f"чат {cid}" if cid is not None else "«группа»"
        titles = ", ".join(_label(g) for g in bad)
        hints = []
        for g in bad:
            h = str(g.get("hint") or "").strip()
            if h:
                hints.append(h)
            else:
                err = str(g.get("error") or "").strip()
                suffix = f" ({err})" if err else ""
                hints.append(f"В {_label(g)} не удалось подтвердить права администратора{suffix}: выдайте права администратора боту.")
        return _row("group_rights", FAIL, f"не хватает прав бота в группах: {titles}", " ".join(hints))
    if data.get("ok") is False:
        return _row("group_rights", FAIL, "проверка прав бота в группах сообщила о проблеме",
                    "проверить права бота в подключённых группах")
    return _row("group_rights", OK, f"права бота в подключённых группах ({len(groups)}) в порядке")


def check_bot_privacy(answer):
    """The bot reads every message of its groups (getMe can_read_all_group_messages) — privacy off at creation."""
    data, failed = answer
    if failed:
        return _row("bot_privacy", UNCHECKED, "приватность бота не проверена: мост не ответил", "повторить приёмку")
    mode = data.get("privacyMode") if isinstance(data, dict) else None
    if mode is False:
        return _row("bot_privacy", OK, "приватность бота в группах выключена — бот видит все сообщения")
    path = "BotFather → /mybots → бот → Bot Settings → Group Privacy → Turn off (или /setprivacy → Disable)"
    if mode is True:
        return _row("bot_privacy", FAIL, "приватность бота в группах включена: без отметки бот не видит сообщений и "
                    "сообщений других ботов", path + "; затем удалить бота из групп и добавить снова")
    return _row("bot_privacy", UNCHECKED, "мост не сообщил приватность бота (getMe ещё не запрашивался)",
                "открыть настройки telegram-projects или перезапустить мост, затем " + path + ", если включена")


def check_avatar(folder, employee, data_dir):
    import setup
    picture = setup.avatar_file(folder, employee or {})
    if picture is None:
        return None
    marker = Path(data_dir) / "personal-assistant-avatar.sha256" if data_dir else None
    if not marker or not marker.is_file():
        return _row("avatar", UNCHECKED, "отметки установщика нет — аватар мог стоять вручную",
                    "повторить установщик: он сверит и запишет отметку")
    if marker.read_text().strip() != hashlib.sha256(picture.read_bytes()).hexdigest():
        return _row("avatar", FAIL, "аватар в паспорте сменился, у бота старый", "повторить установщик")
    return _row("avatar", OK, "аватар из паспорта")


def check_composition(report, core=None):
    """С134: every line the installation must have stands; «later» is the owner's decision with a date.
    core: for a new assistant, the lines it cannot answer without. The rest is what its owner may add, as setup says at its end."""
    if report is None:
        return _row("composition", UNCHECKED, "состав установки не проверен")
    if core is not None:
        import completeness
        report = completeness.for_one(report)
        bad = [m for m in report["missing"] if m["name"] in core or m["broken"]]
        if bad:
            return _row("composition", FAIL, "не стоит или не работает: " + ", ".join(f"{m['name']} ({m['why'] or m['state']})" for m in bad),
                        "устранить названную причину и повторить установку той же командой")
        more = [m["name"] for m in report["missing"]]
        asked = [q["name"] for q in report["questions"] if q["name"] not in more]   # it stands, or its answer is not given yet
        said = "всё, без чего бот не отвечает, стоит" + (f"; можно добавить ({len(more)}): " + ", ".join(more) if more else "")
        if asked:
            return _row("composition", OWNER, said + "; нет ответа, нужно ли: " + ", ".join(asked), "ответить: setup.py questions")
        return _row("composition", OK, said, "как поставить: setup.py completeness" if more else "")
    if report["missing"] or report["questions"]:
        parts = [f"{m['name']} ({m['why'] or m['state']})" for m in report["missing"]]
        parts += [f"{q['name']} (нет ответа)" for q in report["questions"]]
        return _row("composition", FAIL, f"состав неполный: работает {report['expected'] - len(report['missing'])} из "
                    f"{report['expected']}; не стоит или не работает: " + ", ".join(parts),
                    "поставить недостающее или записать «позже» с датой и причиной (setup.py completeness)")
    if report["later"]:
        return _row("composition", OWNER, f"состав полный, кроме отложенного: " + ", ".join(
            f"{r['name']} — {r['why'].removeprefix('later until ')}" for r in report["later"]))
    return _row("composition", OK, f"состав полный: {report['expected']} из {report['expected']}")


def composition(root, data_dir):
    """The completeness report of the installation folder (None when it cannot be read here)."""
    import completeness
    try:
        registry = completeness.full_list()
        kind, organization_, employee, _ = completeness.describe(root)
        states, _ = completeness.expected(registry, kind, organization_, employee)
        facts, _ = completeness.facts_of(completeness.profile(root, data_dir), registry)
        return completeness.result(registry, states, completeness.standing(registry, states, facts),
                                   completeness.tool_rows(root))
    except (OSError, ValueError, KeyError, RuntimeError, SystemExit):
        return None


def summary(rows):
    failed = [r for r in rows if r["state"] == FAIL]
    return ("Приёмка: всё прошло." if not failed
            else f"Приёмка: не прошло {len(failed)} из {len(rows)} — запуск не объявляется.")


def render(rows):
    lines = []
    for r in rows:
        tail = f" — {r['action']}" if r["state"] == FAIL and r["action"] else ""
        lines.append(f"- {r['state']}: {r['text']}{tail}")
    lines.append(summary(rows))
    return "\n".join(lines)


def daily_cases_row(bb, project_id, status):
    try:
        found = bb("automation", "list", "--project", project_id) if project_id else []
        values = (bb("plugin", "config", "personal-assistant") or {}).get("values", {})
        return check_daily_cases(found if isinstance(found, list) else found.get("automations", []), values, owner_thread_of(status, values))
    except Exception as error:   # the other rows must be reported all the same
        return _row("daily_cases", FAIL, f"сверку всех дел проверить не удалось: {type(error).__name__}",
                    "проверить, что расписания BB работают: bb automation list")


PAIR_BRIDGE = (0, 9, 133)   # the bridge this release goes with


def check_bridge_pair(bb):
    """A release goes with its bridge: said first, for with an older one much of what follows does not work."""
    import setup
    refusal, needed = setup.bridge_refusal(PAIR_BRIDGE, bb), ".".join(map(str, PAIR_BRIDGE))
    if not refusal:
        return _row("bridge_pair", OK, f"мост {needed} или новее, работает")
    return _row("bridge_pair", FAIL, f"платформе нужен работающий мост {needed} или новее ({refusal}): без него "
                "агент не знает, ответил ли человек на его вопрос, а просьба молчать об ответе не соблюдается", f"поставить мост {needed}")


def guards_not_closed(root, home=None):
    """Where the guard of a new assistant does not say «the owner only», in Claude Code or Codex: it holds other people out even
    with an older bridge. The project always has it, the account only when setup put it there. Settings with our own guard are
    asked about that one alone: another assistant's beside it lets nobody in."""
    import homes
    own, bad = Path(root) / ".bb" / "hooks" / GUARD.name, []
    account = (homes.account_home(home) / ".claude/settings.json", homes.codex_home(home) / "hooks.json")
    for config in (Path(root) / ".claude/settings.json", Path(root) / ".codex/hooks.json", *account):
        try:
            hooks = json.loads(config.read_text(encoding="utf-8")).get("hooks", {}).get("PreToolUse", []) if config.exists() else []
            said = {str(h.get("command")).removeprefix("python3 ") for group in hooks for h in group.get("hooks", [])}
            guards = [one for one in said if one.endswith(f"/.bb/hooks/{GUARD.name}")]
            guards = [own] if str(own) in guards else guards
            closed = (bool(guards) or config in account) and all(
                json.loads(Path(one).with_suffix(".json").read_text(encoding="utf-8"))["ownerOnly"] is True for one in guards)
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            closed = False
        if not closed:
            bad.append(str(config))
    return bad


def new_one(root):
    """A new assistant that answers its owner only. A record that cannot be read is check_people's red line, not a new one."""
    import first_install
    return first_install.says_first(first_install.read(root))


def core_lines():
    import completeness
    return {name for name, row in completeness.full_list().items() if row.get("core")}


def check_people(root, bb, report=None, keeps=None, home=None):
    """С188: a new assistant works with its owner only, and the platform and the bridge both keep to it. An installation from
    before the record: only said when its people are let in without the isolation of BB."""
    import first_install, setup, tempfile
    record = first_install.read(root)
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        f.write("{}")
        f.flush()
        try:
            gate = bb("plugin", "rpc", "call", "personal-assistant", "peopleGate", "--input-file", f.name)
            required, missing = gate["required"], gate["missing"]
        except Exception as error:   # the other rows must be reported all the same
            return _row("people", UNCHECKED if record is None else FAIL,
                        f"платформа не ответила, закрыты ли другие люди ({type(error).__name__})", "повторить приёмку; не помогло — откат")
    if record == first_install.BROKEN or "record" in missing:
        return _row("people", FAIL, f"запись об установке {first_install.RECORD} пропала, испорчена или изменена" + (": другие люди закрыты" if required else ""),
                    "вернуть запись из копии")
    if required or record and record["first"]:
        if not required:   # setup was stopped before it told the platform
            return _row("people", FAIL, "помощник новый, а платформа этого не помнит: другие люди могут быть открыты", "повторить установку той же командой")
        if not (keeps or setup.bridge_keeps_people_out)():
            return _row("people", FAIL, "помощник новый, а мост не подтвердил, что бот отвечает только владельцу",
                        f"поставить мост {'.'.join(map(str, setup.PEOPLE_BRIDGE))} или новее")
        if bad := guards_not_closed(root, home):
            return _row("people", FAIL, "помощник новый, а защита разговоров не закрыта для других людей или её настройки не читаются: " + ", ".join(bad),
                        "повторить установку той же командой")
        return _row("people", OK, "новый помощник: отвечает только владельцу в личке, другие люди закрыты")
    apart = [one["name"] for part in ("missing", "later", "no") for one in (report or {}).get(part, [])]
    if "bb-isolation" in apart:
        return _row("people", OWNER, "другие люди допущены, а порты BB от других учётных записей сервера не закрыты: так было и до обновления")
    return None


def check_limit_wait(bb):
    """С158: what the model's limit breaks is carried on only while BB keeps the repeats however long it is closed."""
    try:
        values = (bb("plugin", "config", "provider-retry") or {}).get("values", {})
        own = (bb("plugin", "config", "personal-assistant") or {}).get("values", {})
    except Exception as error:   # the other rows must be reported all the same
        return _row("limit_wait", FAIL, f"повтор ходов после лимита проверить не удалось: {type(error).__name__}", "проверить: bb plugin list, строка provider-retry")
    import setup
    if setup.limit_wait_refusal(bb):
        if values.get("maximumWait") == "No limit":
            return _row("limit_wait", FAIL, "BB ждёт лимит без предела, а моста 0.9.119 нет: ответ продолженного хода не дойдёт до людей, а просьбу они повторят",
                        "поставить мост 0.9.119 или вернуть прежнее: python3 setup.py limit-wait --off")
        return _row("limit_wait", FAIL, "ход, сорванный лимитом модели надолго, не продолжится", "поставить мост 0.9.119, потом python3 setup.py limit-wait")
    if values.get("maximumWait") != "No limit":
        return _row("limit_wait", FAIL, f"ход, сорванный лимитом модели надолго, не продолжится: BB ждёт не дольше {values.get('maximumWait') or '—'}", "python3 setup.py limit-wait")
    if own.get("limitReturn") is False:
        return _row("limit_wait", OWNER, "сорванные лимитом ходы вернутся все сразу: очередь выключена настройкой limitReturn", "включить limitReturn")
    return _row("limit_wait", OK, "сорванное лимитом модели продолжается после его возврата, по одному")


def plugin_folders(bb):
    found = bb("plugin", "list")
    return [p.get("rootDir") for p in (found if isinstance(found, list) else found.get("plugins", [])) if p.get("id") in ("telegram-projects", "personal-assistant")]


def check_program_authors(data_dir):
    """С61, С162: who asked for a program made in a conversation with people is written down in the bridge. Without that the
    agent can neither run the program again nor finish it for that person."""
    import sqlite3
    schedules, bridge = (Path(data_dir) / "plugins" / name / "data.db" for name in ("automations", "telegram-projects"))
    if not schedules.is_file():
        return _row("program_authors", OK, "программ по расписанию нет")
    try:
        if not bridge.is_file():
            raise FileNotFoundError("bridge")
        guard = package_guard()
        con = sqlite3.connect(f"file:{schedules}?mode=ro", uri=True)
        try:
            rows = con.execute("select id, name, created_by_thread_id, execution from automations "
                               "where enabled and created_by_thread_id is not null order by created_at").fetchall()
        finally:
            con.close()
        nobody = [f"«{name or 'без названия'}» ({one})" for one, name, thread, execution in rows
                  if json.loads(execution or "{}").get("mode") == "script" and guard.guest_thread(thread, str(data_dir))
                  and not any(guard.set_by(str(data_dir), [one]))]
    except Exception as error:   # the other rows must be reported all the same
        return _row("program_authors", UNCHECKED, f"кто поставил программы по расписанию, прочитать не удалось: {type(error).__name__}",
                    "проверить: bb automation list")
    if nobody:
        return _row("program_authors", OWNER, "программа из разговора без поставившего: " + ", ".join(nobody),
                    "агент не запустит её повторно по просьбе человека. Владелец решает, чья она: bb telegram-projects allow-schedule "
                    "--automation <номер> --project <проект> --by <Telegram ID человека с доступом>")
    return _row("program_authors", OK, "у программ из разговоров с людьми записано, кто их поставил")


def programs_row(bb, folders):
    """С166: a program that worked before the update and fails after it is named at once, not by the people who miss its result."""
    import programs
    since = programs.updated_at(folders)
    if not since:
        return _row("programs", UNCHECKED, "когда поставлена эта версия, не видно: программы до и после обновления не сверены")
    try:
        seen = programs.look(bb, since)
    except Exception as error:   # the other rows must be reported all the same
        return _row("programs", FAIL, f"программы по расписанию сверить не удалось: {type(error).__name__}", "проверить: bb automation list")
    named = lambda *states: ", ".join(f"«{name}» ({schedule})" for state, name, schedule in seen if state in states)
    waiting = named("waiting")
    later = f"; после обновления ещё не запускались: {waiting}" if waiting else ""
    if named("broken", "changed", "unknown"):
        return _row("programs", FAIL, "; ".join(f"{what}: {named(state)}" for state, what in (
            ("broken", "до обновления работали, теперь падают"), ("changed", "падали и раньше, теперь по другой причине"),
            ("unknown", "падают, а запусков до обновления в журнале нет")) if named(state)) + later,
                    "прочитать ошибку: bb automation runs <номер> --project <проект> --limit 3; причина в обновлении — чинить её до следующей установки")
    if waiting:
        return _row("programs", UNCHECKED, f"сломанных обновлением программ не видно{later}", "повторить приёмку после их запуска")
    return _row("programs", OK, "программы по расписанию работают как до обновления" + (
        f"; падали и до него: {named('failing')}" if named("failing") else ""))


def program_browser_row(bb, project_id, owner_thread):
    """С166: a program on a schedule opens the agent's browser — by deed, in BB itself."""
    import programs
    if not programs.has_browser():
        return None
    if not project_id or not owner_thread:
        return _row("program_browser", UNCHECKED, "разговор владельца неизвестен: браузер программы по расписанию не проверен")
    try:
        wrong = programs.browser_by_program(bb, project_id, owner_thread)
    except Exception as error:   # the other rows must be reported all the same
        wrong = type(error).__name__
    if wrong:
        return _row("program_browser", FAIL, f"программа по расписанию не открывает браузер: {wrong}", "vallis-browser --work-check; bb plugin list")
    return _row("program_browser", OK, "программа по расписанию открывает браузер")


def is_employee(clone, values):
    """Installed from an organization's copy, from a repository of its own or from none: the kind setup wrote down."""
    return clone is not None or values.get("installKind") == "employee"


def collect(root, bb, home, data_dir, others=None, run=subprocess.run, meminfo=None):
    """All the checks for an installation folder (employees/<name> inside the organization's copy)."""
    clone = root.parent.parent if root.parent.name == "employees" else None
    description, employee = ({}, {})
    if clone:
        description, employee, _ = organization.read_organization(clone, root.name)
    projects = [p for p in bb("project", "list") if any(Path(s.get("path") or "") == root for s in p.get("sources", []))]
    project = projects[0] if projects else {}
    machine = next((s.get("hostId") for s in project.get("sources", []) if Path(s.get("path") or "") == root), None)
    status = bb("plugin", "rpc", "call", "telegram-projects", "status")
    values = bridge_values(bb)
    approved = {p.get("id") for p in (bb("plugin", "rpc", "call", "telegram-projects", "rightsAccess") or [])}
    listing = run(["bb", "plugin", "list"], capture_output=True, text=True).stdout
    rights = bot_rights_answer(run)
    report = composition(root, data_dir)
    owner_thread = owner_thread_of(status, (bb("plugin", "config", "personal-assistant") or {}).get("values", {}))
    prints = others if others is not None else exchange_prints(root.name, login_fingerprint(home))
    alone = new_one(root)   # its groups are closed: there are no rights and no privacy in them to ask about
    rows = [
        check_bridge_pair(bb),
        check_people(root, bb, report, home=home),
        check_owner_chat(status, project.get("id")),
        *filter(None, [check_owner(status, description, employee)]),
        check_colleagues(values, description, root.name, employee, clone) if clone else None,
        check_ranks(values, description, root.name, employee, clone, root, data_dir, home) if clone else None,
        check_files(values, machine),
        check_access(description, status.get("owner"), approved) if clone else None,
        check_org_copy(clone, run),
        check_guest_guard(root, data_dir, home, run, employee=is_employee(clone, values)),
        check_guest_tools(root, data_dir, run),
        check_connection_keys(root, data_dir, run),
        check_role_values(root, clone),
        check_unrecorded(root, home, description, employee) if clone else None,
        check_codex_hooks(home) if clone else None,
        check_login(login_fingerprint(home), prints, None if clone else agent_login(bb, project.get("id"), owner_thread), new=alone),
        check_resources(meminfo if meminfo is not None else Path("/proc/meminfo").read_text()),
        check_idle(bb("settings", "show")) if clone else None,   # setup shortens the wait for an employee only
        daily_cases_row(bb, project.get("id"), status),
        programs_row(bb, plugin_folders(bb)),
        check_program_authors(data_dir),
        program_browser_row(bb, project.get("id"), owner_thread),
        check_limit_wait(bb) if clone else None,
        check_cost_rule(bb, project.get("id")),
        check_own_runs_rule(bb, project.get("id")),
        check_configured(listing),
        None if alone else check_group_rights(run, rights),
        None if alone else check_bot_privacy(rights),
        check_avatar(root, employee, data_dir),
        check_composition(report, core_lines() if alone else None),
    ]
    return [r for r in rows if r]


def dropped(root):
    """{check: version since which it is not made} for this installation, on purpose: an update must not take it for a lost one."""
    return {} if Path(root).parent.name == "employees" else {"access": "0.4.76", "idle": "0.4.76"}


def save(root, rows):
    path = Path(root) / "local" / "acceptance.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "rows": rows},
                               ensure_ascii=False, indent=2))
    return path
