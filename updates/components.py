"""The list of components (tools.yml, С134): its update fields, the static release check and the inventory check.

Every component the platform puts on a server has a line in tools.yml. This module reads the whole list (the lines the
installer installs and the described-only ones), checks the update fields of every line, finds in the platform's own
files everything that installs something without a line (the release check, layer 2 of update-architecture §8) and
compares what really stands on a server with the list (layer 3 on the stand, layer 4 in every report).
"""
import os
import re
import stat
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent

SCOPES = ("account", "server")
UPDATES = ("bb-app", "bb-updates", "bb-plugin", "installer", "platform", "manual")
ROLLBACKS = ("plugin-reinstall", "symlink", "keep-prev", "snapshot", "none")
APPROVALS = ("auto", "owner-button", "admin")
LATEST = re.compile(r"(npm:\S+|git-tags:\S+|github-release:[\w.-]+/[\w.-]+|pypi:\S+|docker:\S+|bb-updates:\S+"
                    r"|bb-plugin|apt|platform|none)$")
PROBES = re.compile(r"(bb-plugin|bb-app|npm|cli|skill|hook|service|mcp|platform|platform-file:\S+|command:.+"
                    r"|container:[\w.-]+(?:,[\w.-]+)*|apt:[\w.,+-]+|backup:\S+|git:\S+)$")
DEFAULT_PROBE = {"plugin": "bb-plugin", "npm": "npm", "cli": "cli", "skill": "skill", "hook": "hook",
                 "service": "service", "mcp": "mcp", "bb": "bb-app"}
# Install scripts of the platform: each must be the `update` of some line (a new script without a line is refused).
INSTALL_SCRIPTS = ("deploy/**/install.sh", "deploy/**/install.py", "deploy/server-setup.sh", "deploy/telegram-local.sh",
                   "deploy/bb-isolation.sh", "deploy/agents/install-agent.sh")
UNIT = re.compile(r"\b((?:bb|vallis)-[a-z0-9-]+@?\.(?:service|socket|timer|path))(?![\w-])")
PLACED = re.compile(r"(/usr/local/bin/[A-Za-z0-9_.-]+|/opt/[A-Za-z0-9_.-]+)")
HOW_TO_FIX = "добавьте строку или отметьте как личное в components-local.yml"
# С134, update-architecture §13: every line is required, chosen once per installation, or a dependency of others.
CLASSES = ("required", "choice", "dependency")
PRECONDITIONS = PACKAGE / "preconditions.yml"
WHO = ("installer", "platform", "server-admin", "organization-admin", "owner")
VERSION = re.compile(r"\d+(\.\d+){0,2}$")
NODE_PIN = re.compile(r"^NODE_VERSION=\$\{NODE_VERSION:-([0-9.]+)\}", re.M)


def load(path=None):
    """The whole list: {id: line}, including the described-only lines."""
    import sys
    if str(PACKAGE) not in sys.path:
        sys.path.insert(0, str(PACKAGE))
    import tools
    return tools.load(path or tools.REGISTRY, described=True)


def probe_of(tool):
    return tool.get("probe") or DEFAULT_PROBE.get(tool.get("kind"), "")


def missing_line(what, where):
    return f"найдено «{what}» в {where}, строки в tools.yml нет: {HOW_TO_FIX}"


def check_line(name, tool, root=PACKAGE):
    """Problems of one line's update fields (empty list: the line is complete)."""
    problems = []
    def bad(field, text):
        problems.append(f"tools.yml {name}: {field} {text}")
    if tool.get("scope") not in SCOPES:
        bad("scope", f"должно быть одно из {', '.join(SCOPES)}")
    latest = str(tool.get("latest", ""))
    if latest.startswith("path:"):
        bad("latest", "— источник-папка для компонента платформы запрещён")
    elif not LATEST.match(latest):
        bad("latest", "не задано или не из перечня (npm:, git-tags:, github-release:, pypi:, docker:, bb-updates:, "
                      "bb-plugin, apt, platform, none)")
    if not PROBES.match(probe_of(tool)):
        bad("probe", "не задано или не из перечня — как проверить, что стоит")
    update = str(tool.get("update", ""))
    if not (update in UPDATES or update.startswith("script:")):
        bad("update", f"должно быть одно из {', '.join(UPDATES)} или script:<путь>")
    elif update.startswith("script:"):
        script = update.removeprefix("script:").split()[0]
        if not (Path(root) / script).exists():
            bad("update", f"сценарий {script} не найден в платформе")
    if tool.get("rollback") not in ROLLBACKS:
        bad("rollback", f"должно быть одно из {', '.join(ROLLBACKS)}")
    if tool.get("approval") not in APPROVALS:
        bad("approval", f"должно быть одно из {', '.join(APPROVALS)}")
    if "pinned" in tool and not isinstance(tool["pinned"], bool):
        bad("pinned", "— true или false")
    source = str(tool.get("source", ""))
    if source.startswith("path:"):
        bad("source", "— плагин платформы из папки не видит новых версий; нужен git-источник с меткой")
    if tool.get("pinned", True) is not False:
        if tool.get("kind") == "plugin" and not (source.startswith("builtin:") or "@" in source):
            bad("source", "— нет закрепления версии (@semver:…)")
        ref = source.rsplit("@", 1)[1] if source.startswith("git:") and "@" in source.split("://", 1)[-1] else ""
        if ref and not re.match(r"(semver:|[\^~<>=*]|\d)", ref):
            bad("source", "— точная метка: BB такой плагин потом не обновляет (проба 0.2-4); нужен диапазон, "
                          "для одной версии — @semver:X.Y.Z")
        if tool.get("kind") in ("npm", "container") and not tool.get("version"):
            bad("version", "— закреплённая строка без версии")
    if tool.get("kind") == "backup" and not isinstance(tool.get("max_age_hours"), (int, float)):
        bad("max_age_hours", "— для резервной копии нужна свежесть в часах")
    problems += check_class(name, tool)
    return problems


def check_class(name, tool):
    """Problems of the completeness fields (С134): class, its question or dependants, preconditions, node_min."""
    problems = []
    def bad(field, text):
        problems.append(f"tools.yml {name}: {field} {text}")
    kind = tool.get("class")
    if kind not in CLASSES:
        bad("class", f"должно быть одно из {', '.join(CLASSES)} — обязательный, по выбору или зависимость")
    if kind == "choice":
        if not str(tool.get("question") or "").strip():
            bad("question", "— у строки по выбору нужен вопрос опросника")
        if not isinstance(tool.get("recommended"), bool):
            bad("recommended", "— у строки по выбору нужен рекомендованный ответ: true или false")
        if tool.get("core"):
            bad("class", "— основа установки (core) не может быть по выбору")
    elif "question" in tool or "recommended" in tool:
        bad("question", "— вопрос и рекомендация только у строки по выбору")
    if kind == "dependency":
        needed = tool.get("needed_by")
        if not (isinstance(needed, list) and needed):
            bad("needed_by", "— у зависимости нужен список строк, которым она нужна")
    elif "needed_by" in tool:
        bad("needed_by", "— только у зависимости")
    if kind == "required" and tool.get("default", True) is False:
        bad("default", "— обязательная строка не может быть выключена по умолчанию")
    pre = tool.get("preconditions", [])
    if not (isinstance(pre, list) and all(isinstance(p, str) for p in pre)):
        bad("preconditions", "— список имён из preconditions.yml")
    if "node_min" in tool and not VERSION.match(str(tool["node_min"])):
        bad("node_min", "— версия вида 24.15.0")
    if tool.get("kind") == "npm" and "node_min" not in tool:
        bad("node_min", "— у пакета npm нужна наименьшая версия Node (engines пакета закреплённой версии)")
    if tool.get("node_min") and "node-version" not in (pre if isinstance(pre, list) else []):
        bad("preconditions", "— строка с node_min называет предусловие node-version")
    return problems


def _version(text):
    return tuple(int(x) for x in str(text).split("."))


def load_preconditions(path=None):
    """The catalog of preconditions: {name: {what, check, who, default_from, states}}; no file — empty."""
    import yaml
    path = Path(path or PRECONDITIONS)
    if not path.is_file():
        return {}
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("preconditions") or {}


def completeness_check(registry, root=PACKAGE, catalog=None):
    """The release check of С134 across lines: known preconditions, dependants, the pinned Node against node_min."""
    root = Path(root)
    catalog = load_preconditions(root / "preconditions.yml") if catalog is None else catalog
    problems = []
    for name, entry in catalog.items():
        if not isinstance(entry, dict):
            problems.append(f"preconditions.yml {name}: нужны what, check и who")
            continue
        for field in ("what", "check", "who"):
            if not str(entry.get(field) or "").strip():
                problems.append(f"preconditions.yml {name}: нет {field}")
        if entry.get("who") and entry["who"] not in WHO:
            problems.append(f"preconditions.yml {name}: who должно быть одно из {', '.join(WHO)}")
    used = set()
    for name, tool in registry.items():
        pre = tool.get("preconditions") or []
        for item in pre if isinstance(pre, list) else []:
            used.add(item)
            if item not in catalog:
                problems.append(f"tools.yml {name}: предусловие {item} не описано в preconditions.yml")
        for other in tool.get("needed_by") or [] if isinstance(tool.get("needed_by"), list) else []:
            if other not in registry:
                problems.append(f"tools.yml {name}: needed_by {other} — такой строки нет")
            elif registry[other].get("class") == "required" and tool.get("class") == "dependency":
                problems.append(f"tools.yml {name}: нужна обязательной строке {other} — значит, сама обязательная")
    for name in sorted(set(catalog) - used):
        problems.append(f"preconditions.yml {name}: ни одна строка его не называет — уберите или назовите в строке")
    node = registry.get("node") or {}
    pinned = str(node.get("version") or "")
    if not VERSION.match(pinned):
        problems.append("tools.yml node: version — закреплённая версия Node (как NODE_VERSION в deploy/server-setup.sh)")
        return problems
    setup = root / "deploy" / "server-setup.sh"
    found = NODE_PIN.search(setup.read_text(encoding="utf-8")) if setup.is_file() else None
    if found and found.group(1) != pinned:
        problems.append(f"tools.yml node: version {pinned}, а deploy/server-setup.sh ставит {found.group(1)} — "
                        "закреплённая версия должна быть одна")
    for name, tool in registry.items():
        need = str(tool.get("node_min") or "")
        if VERSION.match(need) and _version(pinned) < _version(need):
            problems.append(f"tools.yml {name}: нужен Node не ниже {need}, а платформа закрепляет {pinned} — "
                            "поднимите version строки node и NODE_VERSION в deploy/server-setup.sh")
    return problems


def _named_files(registry):
    """Platform files named by lines: their path, update script and probe file."""
    named = set()
    for tool in registry.values():
        for value in (tool.get("path"), str(tool.get("update", "")).removeprefix("script:").split(" ")[0],
                      probe_of(tool).removeprefix("platform-file:") if probe_of(tool).startswith("platform-file:") else None):
            if value:
                named.add(str(value).rstrip("/"))
    return named


def _line_text(tool):
    """Everything a line says about where it stands: names of units, programs, folders, containers."""
    parts = []
    for key in ("where", "check_units", "check_commands", "units", "names", "path", "probe", "install", "check_run",
                "state_file", "requires", "download", "package", "plugin_id"):
        value = tool.get(key)
        if isinstance(value, dict):
            value = list(value) + [v for v in value.values() if not isinstance(v, dict)]
        parts += [str(v) for v in (value if isinstance(value, list) else [value])] if value else []
    return " ".join(parts)


def static_check(root=PACKAGE, registry=None):
    """The release check of the platform: [problem, ...]; empty — the release may go out.

    Refused: a line without its update fields; a plugin folder of the platform without a line; an install script, an
    executable of deploy/, a service unit or a program placed in /usr/local/bin or /opt that no line names."""
    root = Path(root)
    registry = load() if registry is None else registry
    problems = []
    for name, tool in registry.items():
        problems += check_line(name, tool, root)
    problems += completeness_check(registry, root)
    named = _named_files(registry)
    subdirs = {str(t.get("subdirectory", "")).rstrip("/") for t in registry.values()}
    for folder in sorted((root / "plugins").glob("*/")):
        if (folder / "package.json").is_file() and f"plugins/{folder.name}" not in subdirs:
            problems.append(missing_line(f"плагин {folder.name}", f"plugins/{folder.name}"))
    scripts = set()
    for pattern in INSTALL_SCRIPTS:
        scripts |= {p for p in root.glob(pattern) if p.is_file()}
    script_dirs = set()
    for script in sorted(scripts):
        relative = str(script.relative_to(root))
        if relative not in named:
            problems.append(missing_line(f"сценарий установки {relative}", "deploy/"))
        else:
            script_dirs.add(script.parent)
    for path in sorted((root / "deploy").rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or not path.stat().st_mode & stat.S_IXUSR:
            continue
        relative = str(path.relative_to(root))
        covered = relative in named or any(d != root / "deploy" and d in path.parents for d in script_dirs)
        if not covered:
            problems.append(missing_line(f"программа {relative}", "deploy/"))
    text = " ".join(_line_text(t) for t in registry.values())
    sources = [p for p in (root / "deploy").rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    sources += [root / "setup.py", root / "tools.py"]
    # unit files kept anywhere in the package (outside tests) are installed by some script: their names need a line
    sources += [p for pattern in ("*.service", "*.socket", "*.timer", "*.path") for p in root.rglob(pattern)
                if "tests" not in p.relative_to(root).parts and ".git" not in p.parts]
    seen = set()
    for source in sources:
        try:
            content = source.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        own = [source.name] if source.suffix in (".service", ".socket", ".timer", ".path") and UNIT.fullmatch(source.name) else []
        for found in own + UNIT.findall(content) + PLACED.findall(content):
            if found in seen:
                continue
            seen.add(found)
            short = found.rsplit("/", 1)[-1]
            if found not in text and not re.search(rf"(^|[\s/,\[]){re.escape(short)}($|[\s,\]/])", text):
                problems.append(missing_line(found, str(source.relative_to(root))))
    return problems


# --- what stands on a server and whether the list knows it (layer 3 on the stand, layer 4 in reports) ---------

def known_names(registry):
    """Names the list knows, by category: plugins, units, programs, folders, containers, mcp."""
    names = {"plugins": set(), "units": set(), "programs": set(), "folders": set(), "containers": set(), "mcp": set()}
    for name, tool in registry.items():
        kind = tool.get("kind")
        if kind == "plugin":
            names["plugins"].add(tool.get("plugin_id", name))
        if kind == "mcp":
            names["mcp"].add(name)
        probe = probe_of(tool)
        if probe.startswith("container:"):
            for container in probe.removeprefix("container:").split(","):
                names["containers"] |= {container, f"{container}-prev"}
        if probe.startswith("command:"):
            names["programs"].add(probe.removeprefix("command:").split()[0])
        for key in ("names",):
            for value in tool.get(key) or []:
                for category in names:
                    names[category].add(str(value))
        text = _line_text(tool)
        names["units"] |= set(UNIT.findall(text)) | {u for u in re.findall(r"[\w@.-]+\.(?:service|socket|timer)", text)}
        for token in re.split(r"[\s,]+", text):
            token = token.strip("[]'\"")
            if "/" in token:
                base = token.rstrip("/").rsplit("/", 1)[-1]
                if base and "*" not in base and "<" not in base:
                    names["programs"].add(base)
                    names["folders"].add(base)
            elif token and re.fullmatch(r"[\w.-]+", token):
                names["programs"].add(token)
        if tool.get("package"):
            names["programs"].add(str(tool["package"]))
        if kind in ("cli",) and tool.get("path"):
            names["programs"].add(Path(str(tool["path"])).name)
    return names


def load_local(path):
    """components-local.yml of an installation (or of a server): what is personal or someone else's, and why."""
    if not path or not Path(path).is_file():
        return {}
    import yaml
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    local = {}
    for entry in data.get("local") or []:
        if isinstance(entry, dict) and entry.get("name"):
            local[str(entry["name"])] = str(entry.get("why", ""))
    return local


def classify(found, registry, local=None):
    """found: {category: [name, ...]} — returns [{"category", "name", "state"}] where state is
    listed (a line knows it), local (components-local.yml) or unlisted (the release check refuses)."""
    names, local = known_names(registry), local or {}
    rows = []
    for category, items in sorted(found.items()):
        for item in sorted(set(items)):
            if item in names.get(category, set()):
                state = "listed"
            elif item in local:
                state = "local"
            else:
                state = "unlisted"
            rows.append({"category": category, "name": item, "state": state, "why": local.get(item, "")})
    return rows


def absent(found, registry, decisions):
    """Lines selected for the installation whose plugin is not there (the line exists, the installation lacks it)."""
    have = set(found.get("plugins", []))
    rows = []
    for name, tool in registry.items():
        if tool.get("kind") == "plugin" and decisions.get(name) and tool.get("plugin_id", name) not in have:
            rows.append(name)
    return rows


def platform_space(account_name):
    """Unit patterns of the platform's space on a working server (the stand looks wider)."""
    return ["vallis*", "bb-*", f"{account_name}-*"] if account_name else ["vallis*", "bb-*"]


if __name__ == "__main__":
    import sys
    found = static_check()
    for line in found:
        print(line)
    sys.exit(1 if found else 0)
