"""Completeness of an installation (С134, update-architecture §13): what it must have, what is still to be asked,
what is missing before installing and what did not come up after.

    setup.py completeness [--workspace FOLDER] [--json]          what is expected and what stands (read only)
    setup.py questions [--workspace FOLDER] [--json]             the choice lines nobody answered yet
    setup.py answer NAME yes|no|later [--until YYYY-MM-DD --why TEXT] [--workspace FOLDER]

The expected set of an installation is its required lines, the chosen ones and their dependencies, minus the lines
that wait «later». The installer checks the preconditions of that set before any change and, at the end, every line of
it: a line that did not come up is a loud refusal with the reason and who fixes it, never a silent skip.
"""
import datetime
import json
import os
import pwd
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import codex_requirements
import work_tools
import tools

PACKAGE = Path(__file__).resolve().parent
CATALOG = PACKAGE / "preconditions.yml"
ANSWERS = Path("local") / "modules.yml"   # an assistant has no description: its answers live in the workspace
INCOMPLETE = 3                            # exit code of the installer when the installation is not complete
# Preconditions a person or the server must meet before the installer may start; the others (a login, a key the
# agent asks for) are states the installer reports at the end, after putting everything else.
BEFORE = ("root", "node-version", "python-venv", "user-manager", "cgroup2", "egress", "tg-app-keys", "openai-key",
          "python-pdf", "https-address")
EGRESS_HOSTS = ("https://api.telegram.org", "https://api.openai.com", "https://github.com", "https://registry.npmjs.org")
WHO = {"installer": "установщик", "platform": "платформа", "server-admin": "администратор сервера",
       "organization-admin": "администратор организации", "owner": "владелец установки"}


def catalog(path=CATALOG):
    return (tools.load_yaml(path).get("preconditions") or {}) if Path(path).is_file() else {}


def full_list():
    return tools.load(tools.REGISTRY, described=True)


def local_answers(root):
    """Answers kept in the workspace (an assistant): {"modules": {...}} or {}."""
    path = Path(root) / ANSWERS
    if not path.is_file():
        return {}
    data = tools.load_yaml(path)
    return {"modules": data.get("modules") or {}} if isinstance(data, dict) else {}


def expected(registry, kind, organization=None, employee=None, today=None):
    """{name: (state, note)} for every line of this kind: expected, later, no, unanswered (expected by default, its
    question still open), or off (a choice the default leaves out and nobody answered) — and the problems."""
    decisions, problems = tools.select(registry, kind, organization, employee, today)
    answers, _ = tools.module_answers(registry, organization, employee, today)
    result = {}
    for name, tool in registry.items():
        if kind not in (tool.get("installs") or []):
            continue
        on, level, reason = decisions[name]
        answered = name in answers or level != "platform"
        if on:
            state = "expected"
        elif reason.startswith("later until"):
            state = "later"
        elif level != "platform":
            state = "no"
        elif tool.get("class") == "dependency":
            state = "not-needed"
        else:
            state = "off"
        if tool.get("class") == "choice" and not answered and (on or tool.get("ask") is not False):
            state = "unanswered" if on else "unanswered-off"
        result[name] = (state, reason)
    return result, problems


def questions(registry, states):
    """The open questions, in the order of the list: [{name, question, recommended}]."""
    return [{"name": name, "question": registry[name].get("question", ""),
             "recommended": "yes" if registry[name].get("recommended") else "no"}
            for name, (state, _) in states.items() if state in ("unanswered", "unanswered-off")]


def write_answer(path, name, answer, until=None, why=None, today=None, by=None):
    """Put one answer into the modules: section of a YAML file (employee.yml or local/modules.yml), keeping the rest
    of the file as written: a new line under modules:, or the section at the end."""
    today = today or datetime.date.today()
    if answer not in ("yes", "no", "later"):
        raise ValueError("answer is yes, no or later")
    if answer == "later" and not (until and why):
        raise ValueError("later needs --until and --why")
    entry = {"answer": answer, "at": today.isoformat()}
    if answer == "later":
        entry.update(until=str(until), why=str(why))
    elif why:
        entry["why"] = str(why)
    if by:
        entry["by"] = str(by)
    value = "{" + ", ".join(f"{k}: {json.dumps(v, ensure_ascii=False) if k in ('why', 'answer', 'by') else v}"
                           for k, v in entry.items()) + "}"
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"modules:\s*(#.*)?$", line)), None)
    if start is None:
        lines += ([""] if lines and lines[-1].strip() else []) + ["modules:", f"  {name}: {value}"]
    else:
        end = start + 1
        while end < len(lines) and (not lines[end].strip() or lines[end].startswith((" ", "\t", "#"))):
            end += 1
        mine = [i for i in range(start + 1, end) if re.match(rf"\s+{re.escape(name)}:", lines[i])]
        if mine:
            lines[mine[0]] = f"  {name}: {value}"
        else:
            last = max([i for i in range(start + 1, end) if lines[i].strip()] or [start])
            lines.insert(last + 1, f"  {name}: {value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --- what stands: one probe per line, the same the update executor uses ------------------------------------------

BACKUPS = Path("/var/lib/vallis-backup")


def profile(root, data_dir, account=None):
    """The installation as the update executor sees it, for the account running the installer."""
    account = account or pwd.getpwuid(os.getuid()).pw_name
    home = Path(pwd.getpwnam(account).pw_dir)
    # the proxy of the installer's shell reaches the probes too (a server where Telegram and OpenAI are closed)
    # and so does the address of this BB (an employee's BB listens on its own port: BB_SERVER_URL, BB_HOST_DAEMON_PORT)
    proxies = {k: v for k, v in os.environ.items()
               if k.upper() in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY") or k.startswith("BB_")}
    # the probes run with the account's own PATH: name this BB's command by its full path (BB_CLI in a BB shell, else
    # the bb found now) — an assistant's bb lives in the BB data folder, not on the account's PATH
    cli = os.environ.get("BB_CLI") or shutil.which("bb") or "bb"
    # where the backup scripts mark the last good copy (scripts/backup): a copy put by hand is taken as it is
    stamp = BACKUPS / account / "last-ok"
    return {"account": account, "backupStamp": str(stamp), "dataDir": str(data_dir or ""), "workspace": str(root),
            "runtimeDir": str(home / "runtime"), "bbCommand": [cli], "bbEnv": proxies,
            # a person's own machine has no runtime folder of ours: Node and the agents are where this account has them (nvm)
            **({} if (home / "runtime").is_dir() or account != pwd.getpwuid(os.getuid()).pw_name else {"path": os.environ.get("PATH", "")})}


def facts_of(profile_, registry):
    from updates import observe
    runner = observe.Runner(profile_)
    return observe.Facts(profile_, runner, registry), runner


class Stale(str):
    """What stands and does not do its work now: the reason in words."""


UNCHECKED = "unchecked"   # a line this account cannot see (a container without access to docker): not counted absent


def _sees_docker():
    return os.geteuid() == 0 or os.access("/var/run/docker.sock", os.R_OK | os.W_OK)


def standing(registry, states, facts):
    """{name: fact, None (absent) or UNCHECKED} for the expected lines."""
    found = {}
    for name, (state, _) in states.items():
        if state not in ("expected", "unanswered"):
            continue
        tool = registry[name]
        probe = str(tool.get("probe", ""))
        if probe.startswith("container:") and not _sees_docker():
            found[name] = UNCHECKED
            continue
        try:
            fact, note = facts.probe(name, tool)
            # a plugin stands when BB runs it: one that is disabled or failed to start is not there for the agents
            found[name] = None if probe == "bb-plugin" and ("disabled" in note or "not running" in note) else fact
            old = re.match(r"age (\d+) h", note) if tool["kind"] == "backup" else None
            if old and int(old[1]) > tool["max_age_hours"]:
                found[name] = Stale(f"последней копии {old[1]} ч, должна быть не старше {tool['max_age_hours']} ч")
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
            found[name] = None
        if found[name] is None and tool.get("scope") == "server" and os.geteuid() != 0 and _closed(tool):
            found[name] = UNCHECKED   # a root-only folder of the server (the BB isolation rules): seen from root only
    return found


def _closed(tool):
    """The folder of a server line is closed to this account."""
    where = str(tool.get("where", "")).split(",")[0].strip()
    folder = Path(where).parent if any(c in where for c in "*?[") or Path(where).suffix else Path(where)
    return where.startswith("/") and folder.exists() and not os.access(folder, os.R_OK | os.X_OK)


# --- preconditions --------------------------------------------------------------------------------------------

def _run(runner, *args, timeout=20):
    return runner.run(*args, timeout=timeout)


def _version(text):
    return tuple(int(x) for x in re.findall(r"\d+", str(text))[:3])


def check_precondition(name, rows, registry, runner, context):
    """One precondition for the lines that need it and are not standing yet: None (met) or what is wrong."""
    if name == "root":
        server = [r for r in rows if registry[r].get("scope") == "server"]
        if not server:
            return None
        return ("служба сервера не стоит: " + ", ".join(server) + " — ставит администратор сервера от root: "
                "sudo deploy/server-setup.sh <учётка> <порт> (см. docs/install.md, «Server services»)")
    if name == "node-version":
        need = max((str(registry[r].get("node_min")) for r in rows if registry[r].get("node_min")),
                   key=_version, default=None)
        if not need:
            return None
        done = _run(runner, "node", "--version")
        have = done.stdout.strip().lstrip("v") if done.returncode == 0 else ""
        if have and _version(have) >= _version(need):
            return None
        return (f"Node {have or 'не найден'}, нужен не ниже {need} — поставьте закреплённый Node платформы "
                "(deploy/server-setup.sh от root)")
    if name == "python-venv":
        done = _run(runner, "python3", "-c", "import ensurepip, venv")
        return None if done.returncode == 0 else "нет пакета python3-venv: sudo apt install python3-venv"
    if name == "user-manager":
        done = subprocess.run(["loginctl", "show-user", context["account"], "-p", "Linger", "--value"], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if done.stdout.strip() == "yes":
            return None
        return ("нет пользовательского systemd у учётки: sudo python3 setup.py tools prepare-browser-user "
                f"--account {context['account']}")
    if name == "cgroup2":
        done = subprocess.run(["stat", "-fc", "%T", "/sys/fs/cgroup"], text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
        return None if done.stdout.strip() == "cgroup2fs" else "на сервере нет cgroup v2"
    if name == "egress":
        closed = []
        for url in EGRESS_HOSTS:
            done = _run(runner, "curl", "-sS", "-o", "/dev/null", "-m", "10", "-w", "%{http_code}", url, timeout=15)
            if done.returncode != 0 or not done.stdout.strip() or done.stdout.strip() == "000":
                closed.append(url.split("//", 1)[1])
        return None if not closed else ("нет выхода к " + ", ".join(closed) +
                                        " — прокси сервера (/etc/vallis-proxy/<имя>.env, docs/egress.md)")
    if name == "agentmail-key":
        # the line's own setting: the key is somewhere the agent finds it and the service accepts it (С134)
        account = tools.Account()
        for row in rows:
            setting = registry[row].get("setting") or {}
            env, file = setting.get("env"), setting.get("file")
            stored = False
            if env and account.which("vallis-secret"):
                listed = account.run("vallis-secret", "list", "--json", timeout=30)
                try:
                    stored = any(r["name"] == env for r in json.loads(listed.stdout)["secrets"])
                except (ValueError, KeyError, TypeError):
                    stored = False
            if not (stored or (env and os.environ.get(env)) or (file and (account.home / file.removeprefix("~/")).is_file())):
                return f"нет ключа {env or file}: " + context["catalog"].get(name, {}).get("what", name)
            said = tools.probe_setting(setting, account, stored) if setting.get("probe_url") else None
            if said:
                return said[1]
        return None
    if name in ("tg-app-keys", "openai-key", "https-address", "python-pdf"):
        # needed by lines of the server or of «My Telegram»: they are put by root with the keys; a line that does not
        # stand is already listed under root, the key is named here so the administrator brings both at once
        return None if not rows else f"нужно для {', '.join(rows)}: " + context["catalog"].get(name, {}).get("what", name)
    return None


def preflight(registry, states, standing_, runner, context, stage=BEFORE):
    """[(line, precondition, problem, who)] for the expected lines that are not standing yet."""
    cat = context["catalog"]
    waiting = {}
    for name, (state, _) in states.items():
        if state not in ("expected", "unanswered") or standing_.get(name):
            continue
        for item in registry[name].get("preconditions") or []:
            if item in stage:
                waiting.setdefault(item, []).append(name)
    problems = []
    for item in stage:
        rows = waiting.get(item)
        if not rows:
            continue
        wrong = check_precondition(item, rows, registry, runner, context)
        if wrong:
            problems.append((", ".join(rows), item, wrong, WHO.get(cat.get(item, {}).get("who"), "")))
    return problems


# --- the result -----------------------------------------------------------------------------------------------

def result(registry, states, standing_, tool_rows=None):
    """{complete, expected, missing: [{name, state, why}], later: [...], no: [...], questions: [...]}."""
    tool_rows = {r["id"]: r for r in (tool_rows or []) if "id" in r}
    missing, later, no, unchecked = [], [], [], []
    count = 0
    for name, (state, note) in states.items():
        if state in ("expected", "unanswered"):
            count += 1
            row = tool_rows.get(name)
            if standing_.get(name) == UNCHECKED:
                unchecked.append(name)
            elif row and row.get("state") not in (None, "installed"):
                missing.append({"name": name, "state": row["state"], "broken": bool(standing_.get(name)) or row["state"] == "error",
                                "why": " → ".join(x for x in (row.get("reason"), row.get("action")) if x)})
            elif isinstance(standing_.get(name), Stale):
                missing.append({"name": name, "state": "stale", "broken": True, "why": str(standing_[name])})
            elif not standing_.get(name) and not (row and row.get("state") == "installed"):   # its own check has just passed
                missing.append({"name": name, "state": "absent", "broken": False, "why": "не стоит"})
        elif state == "later":
            later.append({"name": name, "why": note})
        elif state == "no":
            no.append({"name": name, "why": note})
    asked = questions(registry, states)
    return {"complete": not missing and not asked, "expected": count, "missing": missing, "later": later, "no": no,
            "questions": asked, "unchecked": unchecked}


def render(report):
    lines = []
    total, missing = report["expected"], report["missing"]
    if missing:
        # С134: «стоит» — строка есть; «работает» — её проверка прошла (ключ принят, программа отвечает, плагин запущен)
        absent = [row for row in missing if not row["broken"]]
        lines.append(f"УСТАНОВКА НЕПОЛНАЯ: работает {total - len(missing)} из {total}"
                     + (f", не стоит {len(absent)}" if absent else "")
                     + (f", стоит, но не работает {len(missing) - len(absent)}" if len(missing) > len(absent) else ""))
        lines.append(f"  {'строка':<24} {'стоит':<6} {'работает':<9} почему")
        for row in missing:
            stands = "да" if row["broken"] else "нет"
            lines.append(f"  {row['name']:<24} {stands:<6} {'нет':<9} {row['why']}")
    else:
        lines.append(f"Установка полная: {total} из {total}, все работают")
    if report.get("unchecked"):
        lines.append("  не проверено этой учёткой (видно от root, setup.py completeness): " + ", ".join(report["unchecked"]))
    for row in report["later"]:
        lines.append(f"  позже: {row['name']} — {row['why'].removeprefix('later until ')}")
    for row in report["no"]:
        if "решение владельца" in row["why"]:   # a required line that is not there by the owner's word is always said
            what = "копии нет" if row["name"] == "backup" else "не стоит"
            lines.append(f"  {row['name']}: {what}, {row['why'].removeprefix('answered no in modules: ')}")
    if report["questions"]:
        lines.append("Нет ответа (setup.py questions; ответ — setup.py answer или modules: в описании): "
                     + ", ".join(q["name"] for q in report["questions"]))
    return "\n".join(lines)


def render_refusal(problems):
    lines = [f"УСТАНОВКА НЕ НАЧАТА: не выполнены предусловия ({len(problems)})"]
    for rows, item, wrong, who in problems:
        lines.append(f"  {rows}: {item} — {wrong}" + (f" [{who}]" if who else ""))
    lines.append("Выполните или запишите в modules: «later» с until и why (обязательная строка — не дольше 7 дней).")
    return "\n".join(lines)


# --- a new assistant (С188): what it cannot answer without holds its installation, the rest is a list at the end ----

def without_a_key(asked, registry, home=None, which=shutil.which):
    """The questions of a new assistant: what needs a key of a paid service is not advised to someone without that key,
    and the second agent is not offered to a person who already has it."""
    home = home or Path.home()

    def has(setting):
        return bool(os.environ.get(setting["env"])) or bool(setting.get("file")) and (home / setting["file"].removeprefix("~/")).is_file()
    return [dict(q, recommended="no") if (registry[q["name"]].get("setting") or {}).get("env") and not has(registry[q["name"]]["setting"])
            else q for q in asked if not (q["name"] == "claude-code" and which("claude"))]


def terminal_node(problems, need, which=shutil.which):
    """Node that the person at the terminal has and the agents do not see: say where it is and how to show it to them."""
    path = which("node")
    if not path:
        return problems
    try:
        have = subprocess.run([path, "--version"], text=True, capture_output=True, timeout=20).stdout.strip().lstrip("v")
    except (OSError, subprocess.SubprocessError):
        return problems
    if not have or _version(have) < _version(need):
        return problems
    said = f"Node {have} есть ({path}), но служба BB его не видит. Покажите: mkdir -p ~/.local/bin && ln -s {path} ~/.local/bin/node"
    if "/.nvm/" in path or "/fnm" in path or "/.volta/" in path:
        said += " (после смены версии Node повторите)"
    return [(rows, item, said if item == "node-version" else wrong, who) for rows, item, wrong, who in problems]


def core_missing(report, registry):
    return [row["name"] for row in report["missing"] if registry[row["name"]].get("core")]


AGENTS = {"codex": ("Codex", ("codex", "login", "status"), "codex login"),
          "claude-code": ("Claude Code", ("claude", "auth", "status"), "claude auth login")}


def signed_in(command, which=None):
    """The agent's own word: True, False, or None when it cannot be asked. What it prints (an address, a plan) is not kept."""
    program = (which or tools.Account().which)(command[0]) or shutil.which(command[0])
    if not program:
        return None
    try:
        code = subprocess.run([program, *command[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=30).returncode
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: True, 1: False}.get(code)


def agent_at_work(bb, project_id, owner_thread=None):
    """The agent an assistant works on: that of its owner's conversation, else of the last one begun in the project, which BB
    repeats. A project where nothing was begun gets Codex from BB, whoever is signed in. "" – BB did not say."""
    try:
        if owner_thread:
            said = bb("thread", "show", owner_thread)
            return said.get("thread", said).get("providerId") or ""
        rows = bb("thread", "list", "--project", project_id, "--limit", "50") if project_id else []
        rows = rows if isinstance(rows, list) else rows.get("threads", [])
        return max(rows, key=lambda t: t.get("createdAt") or 0).get("providerId") or "" if rows else "codex"
    except Exception:   # the caller says that it is not known
        return ""


def agent_for_a_new_one(providers, wanted, signed=signed_in):
    """(why a new assistant cannot start, what to say when that is not known, the agent to start it on when it is not the one BB
    takes by itself). wanted: the agent it is told to work on or works on already; "" – nothing was begun yet."""
    providers = providers if isinstance(providers, list) else providers.get("providers", [])
    ids = [p["id"] for p in providers if p.get("id") in AGENTS and p.get("available")]
    here = [AGENTS[i] for i in ids]
    if wanted and wanted not in AGENTS:
        return "", f"Вход в агента {wanted} не проверен: бот не ответит, пока вы не войдёте в свой аккаунт.", ""
    if wanted and wanted in ids:
        name, command, login = AGENTS[wanted]
        answer = signed(command)
        if answer is None:
            return "", f"Вход в {name} не проверен: бот не ответит, пока вы не войдёте в свой аккаунт.", ""
        other = next((i for i in ids if i != wanted and signed(AGENTS[i][1])), None) if not answer else None
        return ("" if answer else f"помощник работает на {name}, а вход там не выполнен: {login}. Войдите и повторите установку"
                + (f" или добавьте к команде --provider {other}: в {AGENTS[other][0]} вы уже вошли" if other else "")), "", ""
    if wanted:
        return f"в BB нет {AGENTS[wanted][0]}. Откройте BB → Settings → Providers, поставьте его и войдите в свой аккаунт", "", ""
    if not here:
        return ("в BB нет ни Codex, ни Claude Code. Откройте BB → Settings → Providers, поставьте один из них, войдите в свой "
                "аккаунт и повторите команду"), "", ""
    answers = [(name, signed(command), login) for name, command, login in here]
    if any(answer for _, answer, _ in answers):
        first = next(i for i in sorted(ids, key=lambda i: i != "codex") if signed(AGENTS[i][1]))
        return "", "", "" if first == "codex" else first
    unknown = [name for name, answer, _ in answers if answer is None]
    if unknown:
        return "", f"Вход в {' и '.join(unknown)} не проверен: бот не ответит, пока вы не войдёте в свой аккаунт.", ""
    return ("вход не выполнен: " + "; ".join(f"{name} – {login}" for name, _, login in answers) +
            ". Войдите в свой аккаунт в BB → Settings → Providers или этой командой в терминале и повторите установку"), "", ""


def _server_how(name, account):
    """How a person puts one line of the server on their own machine: this account stays, no other is made."""
    if name == "bb-isolation":
        return "нужна, если на этом сервере есть чужие учётные записи: docs/install.md, раздел «BB port isolation»"
    more = {"speech": "", "pdf": "", "decide": " --openai-key-from <файл с ключом OpenAI>",
            "telegram-bot-api": " --telegram-app <файл с TELEGRAM_API_ID и TELEGRAM_API_HASH>"}
    if name not in more:
        return "ставит администратор сервера: docs/install.md, раздел «Server services»"
    return f"sudo python3 setup.py server-modules --account {account}{more[name]}"


# What one person's own assistant has no use for: they serve a server with several of them, or its local Bot API.
NOT_FOR_ONE = ("docker", "updates-executor")
# What setup does not put by itself. «Repeat the command» would change nothing.
BY_HAND = {
    "codex-cli": "npm install -g @openai/codex, потом codex login (нужен, если помощник работает на Codex или рисует картинки)",
    "image-gen": "рисует Codex, а входа в нём нет: поставьте codex-cli из этого списка и войдите (codex login)",
    "gh": "sudo apt install gh, потом gh auth login (нужен, если помощник будет работать с GitHub)",
    "backup": "готовой команды в этой версии нет. Копируйте сами: остановите BB и сохраните папку данных BB (~/.bb) и папку помощника. В копии ключи и токен бота: храните её как пароль",
}


def for_one(report):
    """The report of a new assistant without what it has no use for. An account nobody signed in to is not a fault of the part."""
    left = [dict(row, broken=row["broken"] and row["state"] != "needs_login")
            for row in report["missing"] if row["name"] not in NOT_FOR_ONE]
    return dict(report, missing=left, expected=report["expected"] - len(report["missing"]) + len(left))


def faulty(report, registry):
    """What holds a new assistant: a part it does not answer without, or one that stands and does not work."""
    return [row for row in report["missing"] if row["broken"] or registry[row["name"]].get("core")]


def optional_lines(report, registry, problems, account):
    """What a new assistant may still get, each with what it gives and what puts it there."""
    import plain_ru
    why = {name: (item, wrong if item != "root" else _server_how(name, account))
           for rows, item, wrong, _ in reversed(problems) for name in rows.split(", ")}
    bad = [row["name"] for row in faulty(report, registry)]
    lines = []
    for title, rows in (("Не работает", [r for r in report["missing"] if r["name"] in bad]),
                        ("Чего пока нет", [r for r in report["missing"] if r["name"] not in bad])):
        if not rows:
            continue
        lines.append(f"{title} ({len(rows)})" + (". Бот отвечает и без этого:" if title != "Не работает" else ":"))
        for row in rows:
            item, how = why.get(row["name"], ("", ""))
            if row["state"] == "error" and item != "python-venv":   # what really happened, not what might have
                how = row["why"]
            if row["state"] == "needs_login":
                how = BY_HAND.get(row["name"]) or how
            how = how or (row["why"] if row["why"] != "не стоит" else "") or BY_HAND.get(row["name"])
            lines += [f"  {row['name']} – {plain_ru.what(registry[row['name']])}",
                      f"    {'причина' if row['state'] == 'error' and item != 'python-venv' else 'как поставить'}: {how or 'повторите установку той же командой'}"]
    return lines


def render_new(report, registry, problems, paired, account, unsure="", left=""):
    """The end of a new assistant's installation, for a person who sees it for the first time. left: the step that remains."""
    lines = optional_lines(report, registry, problems, account)
    lines.append("")
    lines.append("УСТАНОВКА ЗАКОНЧЕНА. Бот привязан: напишите ему в личку." if paired else
                 "ГОТОВ К ШАГУ 3 README: создайте бота и привяжите его к себе. Потом повторите эту же команду.")
    lines += [unsure] if unsure else []
    lines += [left] if left and paired else []
    lines.append("Пока бот отвечает только вам и только в личке. Открыть его другим людям можно будет в следующей версии.")
    return "\n".join(lines)


# --- the server's part (root): the services one server shares, put in one pass ----------------------------------

def _ok(*args):
    try:
        return subprocess.run(list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _decide_consumers():
    try:
        text = Path("/etc/bb-decide/decide.env").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r"^DECIDE_OPENAI_CONSUMERS=(.*)$", text, re.M)
    return [c for c in (found.group(1) if found else "").split(",") if c]


def server_steps(account, openai_key=None, telegram_app=None):
    """[(line, standing, command or None, what is missing)] in the order they are put. A command runs only for a line
    that does not stand; a line without the key it needs gets no command and says which key."""
    deploy = PACKAGE / "deploy"
    steps = []
    steps.append(("user-manager", _ok("loginctl", "show-user", account, "-p", "Linger", "--value")
                  and subprocess.run(["loginctl", "show-user", account, "-p", "Linger", "--value"], text=True,
                                     stdout=subprocess.PIPE).stdout.strip() == "yes",
                  ["python3", str(PACKAGE / "setup.py"), "tools", "prepare-browser-user", "--account", account], ""))
    steps.append(("pdf", _ok("/usr/local/bin/vallis-pdf", "--check"), ["bash", str(deploy / "pdf" / "install.sh")], ""))
    steps.append(("speech", Path("/usr/local/bin/voice-to-text").exists(),
                  ["bash", str(deploy / "speech" / "install.sh")], ""))
    consumers = _decide_consumers()
    if consumers is None:
        command = (["bash", str(deploy / "decide" / "install.sh"), "--openai-key-from", str(openai_key),
                    "--openai-consumers", account] if openai_key else None)
        steps.append(("decide", False, command, "" if openai_key else
                      "нет ключа OpenAI: --openai-key-from <файл|-> (ключ службы decide другого сервера организации)"))
    else:
        steps.append(("decide", account in consumers,
                      ["bash", str(deploy / "decide" / "install.sh"), "add-consumer", account], ""))
    running = _ok("docker", "inspect", "-f", "{{.State.Running}}", "vallis-telegram-api") and subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", "vallis-telegram-api"], text=True,
        stdout=subprocess.PIPE).stdout.strip() == "true"
    steps.append(("telegram-bot-api", running,
                  ["bash", str(deploy / "telegram-local.sh"), "install", "--credentials", str(telegram_app)]
                  if telegram_app else None,
                  "" if telegram_app else "нет ключей приложения Telegram: --telegram-app <файл с TELEGRAM_API_ID и "
                                          "TELEGRAM_API_HASH> (приложение организации)"))
    return steps


GUEST_LISTS = Path("/etc/vallis-guest-guard")


def put_guest_tools(uid, source, folder=None):
    """The organisation's working tools into the guard's list for this account; the rest of the list stays. True: changed."""
    folder = Path(folder or GUEST_LISTS)
    # Checked by the same rule as the guard's organisation_tools: a list it cannot read stops commands in guest conversations.
    said = work_tools.read(source)
    fresh_list = {"workTools": {kind: names for kind, names in work_tools.flat(said).items() if names}}
    # Left out, it stays as it was: a conversation that stops being a guest one would get everything. {} takes it away.
    if "guestThreads" in said:
        fresh_list["guestThreads"] = said["guestThreads"]
    path = folder / f"{uid}.json"
    if path.is_symlink():
        raise ValueError(f"{path} — ссылка: исправьте сами")
    try:
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        old = None
    if not isinstance(old, dict):   # it may also name the keys guests use: not ours to drop
        raise ValueError(f"{path} не разбирается: уберите его и повторите; guestSecrets, если были, впишите заново")
    if work_tools.misspelled(old):
        raise ValueError(f"{path}: незнакомые поля {', '.join(work_tools.misspelled(old))}: исправьте их и повторите")
    def right(p):   # as the guard wants it: the administrator's own and nobody else's to write
        return p.stat().st_uid == os.geteuid() and not p.stat().st_mode & 0o022
    if {**old, **fresh_list} == old and right(path) and right(folder):
        return False
    folder.mkdir(mode=0o755, exist_ok=True)
    folder.chmod(0o755)
    handle, fresh = tempfile.mkstemp(dir=folder, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(json.dumps({**old, **fresh_list}, ensure_ascii=False, indent=2) + "\n")
        os.chmod(fresh, 0o644)
        os.replace(fresh, path)
    except BaseException:
        os.unlink(fresh)
        raise
    return True


def server_modules(argv):
    """setup.py server-modules --account USER [--openai-key-from FILE|-] [--telegram-app FILE] [--guest-tools FILE] [--dry-run]: as root,
    put the shared services every installation of this server must have (С134); a loud refusal lists what is left."""
    import argparse
    parser = argparse.ArgumentParser(prog="setup.py server-modules")
    parser.add_argument("--account", required=True)
    parser.add_argument("--openai-key-from")
    parser.add_argument("--telegram-app", type=Path)
    parser.add_argument("--guest-tools", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if os.geteuid() != 0 and not args.dry_run:
        raise SystemExit("Run as root: the services of the server are shared by its installations.")
    account = pwd.getpwnam(args.account)
    left, planned = [], 0
    if args.guest_tools and args.dry_run:
        print(f"guest-tools: поставлю список из {args.guest_tools}")
        planned += 1
    elif args.guest_tools:
        try:
            print("guest-tools: " + ("поставлено" if put_guest_tools(account.pw_uid, args.guest_tools) else "стоит"))
        except (OSError, ValueError) as error:
            left.append(("guest-tools", str(error)))
    if codex_requirements.stands() is True:
        print("codex-hooks: стоит")
    elif args.dry_run:
        print(f"codex-hooks: поставлю: [features] hooks = true в {codex_requirements.PATH}")
        planned += 1
    else:
        try:
            codex_requirements.put()
            print(f"codex-hooks: поставлено ({codex_requirements.PATH})")
        except (OSError, ValueError) as error:
            left.append(("codex-hooks", str(error)))
    for line, stands, command, missing in server_steps(args.account, args.openai_key_from, args.telegram_app):
        if stands:
            print(f"{line}: стоит")
            continue
        if command is None:
            left.append((line, missing))
            continue
        if args.dry_run:
            print(f"{line}: поставлю: {' '.join(command)}")
            planned += 1
            continue
        print(f"{line}: ставлю", flush=True)
        done = subprocess.run(command)
        if done.returncode:
            left.append((line, f"установщик строки вышел с кодом {done.returncode}"))
    if left:
        print(f"СЛУЖБЫ СЕРВЕРА НЕ ПОЛНЫЕ ({len(left)}):")
        for line, why in left:
            print(f"  {line}: {why}")
        print("Выполните и повторите, или запишите строке в modules: описания «later» с until и why (до 7 дней).")
        return INCOMPLETE
    if planned:
        print(f"Пробный запуск: поставил бы {planned}, ничего не изменено.")
        return 0
    print("Службы сервера для " + args.account + ": все стоят.")
    return 0


# --- commands -------------------------------------------------------------------------------------------------

def tool_rows(root):
    """The state of every installable line (`tools status`: plugin running, key accepted, program answers its check),
    or None when this BB cannot be asked here. С134: the completeness counts a line as standing only when it works."""
    root = Path(root).expanduser().resolve()
    try:
        bb = tools.bb_command(["bb"])
        kind, name, description, employee, problems = tools.describe_folder(root)
        if kind is None:
            config = bb("plugin", "config", "telegram-projects")
            kind = config.get("values", config).get("installKind") or "assistant"
        return tools.workspace_status(tools.load(), root, bb, kind, name, description, employee)["tools"]
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError, SystemExit):
        return None


def describe(root):
    """(kind, organization, employee, answers file) of an installation folder."""
    root = Path(root).expanduser().resolve()
    kind, name, organization_, employee, _ = tools.describe_folder(root)
    if kind is None:
        kind, organization_, employee = "assistant", {}, local_answers(root)
        return kind, organization_, employee, root / ANSWERS
    return kind, organization_, employee, root / "employee.yml"


def main(argv):
    import argparse
    parser = argparse.ArgumentParser(prog="setup.py completeness|questions|answer")
    parser.add_argument("command", choices=("completeness", "questions", "answer"))
    parser.add_argument("name", nargs="?")
    parser.add_argument("answer", nargs="?", choices=("yes", "no", "later"))
    parser.add_argument("--until")
    parser.add_argument("--why")
    parser.add_argument("--by", choices=("owner",), help="whose decision a «no» to a required module is")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    registry = full_list()
    kind, organization_, employee, answers_file = describe(args.workspace)
    if args.command == "answer":
        if not args.name or not args.answer:
            raise SystemExit("setup.py answer NAME yes|no|later [--until YYYY-MM-DD --why TEXT]")
        if args.name not in registry:
            raise SystemExit(f"{args.name} is not in the platform list (tools.yml)")
        try:
            path = write_answer(answers_file, args.name, args.answer, args.until, args.why, by=args.by)
        except ValueError as error:
            raise SystemExit(str(error)) from None
        _, problems = tools.module_answers(registry, organization_, describe(args.workspace)[2])
        blocking = [p for p in problems if not isinstance(p, tools.Notice)]
        print(f"{args.name}: {args.answer} — записано в {path}" + ("; в репозиторий организации — коммитом"
                                                                  if path.name == "employee.yml" else ""))
        if blocking:
            raise SystemExit("; ".join(blocking))
        return 0
    states, problems = expected(registry, kind, organization_, employee)
    if args.command == "questions":
        asked = questions(registry, states)
        if args.json:
            print(json.dumps({"kind": kind, "questions": asked}, ensure_ascii=False))
        else:
            for q in asked:
                print(f"{q['name']}: {q['question']} (рекомендуется: {'да' if q['recommended'] == 'yes' else 'нет'})")
            if not asked:
                print("Все вопросы отвечены.")
        return 0
    data_dir = None
    try:
        data_dir = tools.bb_data_dir(tools.bb_command(["bb"]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, SystemExit):
        pass
    facts, _ = facts_of(profile(args.workspace.expanduser().resolve(), data_dir), registry)
    rows = tool_rows(args.workspace)
    report = result(registry, states, standing(registry, states, facts), rows)
    if rows is None:
        report["problems"] = ["состояние инструментов не прочитано (BB этой установки не ответил): "
                              "проверено только наличие, не работа"]
    report["problems"] = report.get("problems", []) + [str(p) for p in problems]
    import first_install
    alone = kind == "assistant" and first_install.says_first(first_install.read(args.workspace.expanduser().resolve()))
    if alone:   # what its bot does not answer without is one thing, what may be added is another
        report = for_one(report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif alone:
        bad = faulty(report, registry)
        print("Установка не работает полностью, см. «Не работает»." if bad else "Всё нужное стоит и работает.")
        before = preflight(registry, states, standing(registry, states, facts), facts.runner,
                           {"account": facts.runner.profile["account"], "catalog": catalog()}) if report["missing"] else []
        print("\n".join(optional_lines(report, registry, before, pwd.getpwuid(os.getuid()).pw_name)))
        for line in report["problems"]:
            print(f"  ! {line}")
        return INCOMPLETE if bad else 0
    else:
        print(render(report))
    return 0 if report["complete"] else INCOMPLETE
