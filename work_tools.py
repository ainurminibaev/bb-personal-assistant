"""С36: the organisation's working tools are written down — guest-tools.json of the employee's folder in the organisation's
repository. Each has a name people understand and says what it is made of:

  {"tools": [{"name": "Склад: остатки и заявки", "what": "остатки, заявки, сроки", "commands": ["stock"],
              "sockets": ["/run/stock/agent.sock"], "connections": ["stock"], "keyFiles": []}],
   "service": ["as-agent"]}

The guard, the agent, the question about a chat's data access and the acceptance all read it. `service` — programs of the
server that give no data of the organisation, or belong to another employee of the server. What is found on the server and written nowhere is named by the acceptance.
`gitRemotes` — repositories git may reach over SSH in guest conversations; every other use of the server's SSH key is closed there.
The flat lists `commands`, `sockets`, `keyFiles` of 0.4.61 still work, without names."""
import json
import os
import re
import stat
import tomllib
from pathlib import Path

FILE = "guest-tools.json"
KINDS = ("commands", "sockets", "keyFiles", "gitRemotes")
FIELDS = {"name", "what", "connections", *KINDS}
SERVER_FIELDS = {"workTools", "guestSecrets", "guestThreads"}   # of the guard's own file on the server

# The platform's own and the usual programs of a server: they give no data of the organisation.
OWN_COMMANDS = re.compile(r"(vallis-.+|bb|bb-.+|voice-to-text|codex|claude|node|npm|npx|corepack|python[\d.]*|pip[\d.]*|uvx?|gh|git"
                          r"|docker.*|restic|rclone|pdf.+|ffmpeg|ffprobe)")
OWN_CONNECTIONS = re.compile(r"(context-mode|vallis.*|bb|bb[-_].+|chrome-devtools|playwright|browser.*|google-workspace|google-sheets)")
SYSTEM_SOCKETS = re.compile(r"/run/(systemd|dbus|user|udev|uuidd|polkit|snapd|docker|containerd|ssh-unix-local|vallis-.+|bb-[^/]+)(/|$)"
                            r"|/run/(bb-.+|rpcbind|multipathd|docker|snapd.*|acpid|lxd.*)\.(sock|socket)$")


def _strings(value):
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def read(path):
    """The list as written, checked; ValueError says in words what is wrong."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("workTools"), dict):   # written as the guard's own file
        if misspelled(data):
            raise ValueError(f"{path}: незнакомые поля: {', '.join(misspelled(data))}")
        data = {**data["workTools"], **{k: v for k, v in data.items() if k == "guestThreads"}}
    if not isinstance(data, dict) or set(data) - {"tools", "service", "guestThreads", *KINDS} \
            or not all(_strings(v) for k, v in data.items() if k not in ("tools", "guestThreads")):
        raise ValueError(f"{path}: нужны tools, service, commands, sockets, keyFiles, guestThreads")
    tools = data.get("tools", [])
    if not isinstance(tools, list):
        raise ValueError(f"{path}: tools — список инструментов")
    for tool in tools:
        if not isinstance(tool, dict) or not str(tool.get("name") or "").strip() or set(tool) - FIELDS \
                or not isinstance(tool.get("name"), str) or not isinstance(tool.get("what", ""), str) \
                or not all(_strings(v) for k, v in tool.items() if k not in ("name", "what")):
            raise ValueError(f"{path}: у инструмента — name, what и списки commands, sockets, connections, keyFiles")
        if re.search(r"://|\n", tool["name"]) or len(tool["name"]) > 100:   # people read it in the owner's question
            raise ValueError(f"{path}: name — короткое название по-человечески, без адресов")
    flat_ = flat(data)
    if any(not re.fullmatch(r"[\w+-][\w.+-]*", n) for n in flat_["commands"]) \
            or any(not re.fullmatch(r"/[^\0\n]*[^\0\n/]", n) for kind in ("sockets", "keyFiles") for n in flat_[kind]) \
            or any(not re.fullmatch(r"[^\s-]\S*", n) for n in flat_["gitRemotes"]):
        raise ValueError(f"{path}: команда — имя без пути, сокет и файл с ключом — полный путь, gitRemotes — адреса репозиториев")
    threads = data.get("guestThreads", {})
    if not isinstance(threads, dict) or not all(re.fullmatch(r"thr_[a-z0-9]+", k) and _strings(v) for k, v in threads.items()):
        raise ValueError(f"{path}: guestThreads — номер треда и список команд и подключений")
    unknown = sorted({n for names in threads.values() for n in names} - set(flat_["commands"])
                     - {f"connection:{n}" for tool in tools for n in tool.get("connections", [])})
    if unknown:
        raise ValueError(f"{path}: команды и подключения из guestThreads не записаны у инструментов: {', '.join(unknown)}")
    return data


def misspelled(data):
    """Fields nobody reads: a misspelled guestThreads would leave its conversations with the owner's rights."""
    return sorted(set(data) - SERVER_FIELDS)


def flat(data):
    """What the guard needs: the names alone, of the flat lists and of every tool."""
    return {kind: list(dict.fromkeys([*data.get(kind, []), *(n for t in data.get("tools", []) for n in t.get(kind, []))]))
            for kind in KINDS}


def _connections(root, home, codex_home):
    found = set()
    for path in (home / ".claude.json", root / ".mcp.json"):
        try:
            found |= set(json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {})
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):   # unread is not empty
            raise ValueError(f"настройка подключений {path.name} не читается")
    for path in (codex_home / "config.toml", root / ".codex" / "config.toml"):
        try:
            servers = tomllib.loads(path.read_text(encoding="utf-8")).get("mcp_servers", {})
            found |= {name for name, s in servers.items() if not isinstance(s, dict) or s.get("enabled") is not False}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            raise ValueError(f"настройка подключений {path.parent.name}/{path.name} не читается")
    return found


def _commands(folders):
    for folder in folders:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            path = Path(folder) / name
            # A link into the platform's own folders of /opt is the platform's program.
            if path.is_file() and os.access(path, os.X_OK) and not re.match(r"/opt/(bb|vallis)-", os.path.realpath(path)):
                yield name


def _sockets(run):
    for base, folders, files in os.walk(run):
        if base.count("/") - str(run).count("/") >= 3:
            folders.clear()
        folders[:] = [f for f in folders if not SYSTEM_SOCKETS.match(_as_run(run, Path(base) / f) + "/")]
        for name in files:
            path = Path(base) / name
            try:
                if stat.S_ISSOCK(path.stat().st_mode) and os.access(path, os.W_OK):
                    yield _as_run(run, path)
            except OSError:
                continue


def _as_run(run, path):
    return "/run/" + str(Path(path).relative_to(run)) if Path(path) != Path(run) else "/run"


def unrecorded(root, home, data, described=(), codex_home=None, bins=("/usr/local/bin",), run="/run"):
    """What this account can use on the server and nobody wrote down, in words: [«команда X», …]."""
    root, home = Path(root), Path(home)
    named, service = flat(data), set(data.get("service", []))
    known = {n for t in data.get("tools", []) for n in t.get("connections", [])} | set(described) | service
    codex_home = Path(codex_home or os.environ.get("CODEX_HOME") or home / ".codex")
    out = [f"подключение {n}" for n in sorted(_connections(root, home, codex_home)) if n not in known and not OWN_CONNECTIONS.fullmatch(n)]
    out += [f"команда {n}" for n in dict.fromkeys(_commands(bins))
            if n not in named["commands"] and n not in service and not OWN_COMMANDS.fullmatch(n)]
    out += [f"локальная служба {p}" for p in sorted(_sockets(run))
            if p not in named["sockets"] and p not in service and not SYSTEM_SOCKETS.match(p)]
    return out
