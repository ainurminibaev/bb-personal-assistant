"""The update executor in observation mode (update-architecture §3, сдача 2): it changes nothing on the installations.

One service per server, outside BB, by a timer, under a lock. For every installation profile of the server it reads the
channel of the installation's ring (signatures, generation, expiry, clock), finds what stands (one probe per line of the
list), compares it with the ring's release, finds what stands outside the list, and writes the installation's report;
one more report for the server. Reports wait in a local queue and go to the organization's mailbox with a growing pause.

    /etc/vallis/updates/server.json        the server: id, organization, showcase, root key, mailbox, local file
    /etc/vallis/updates/<name>.json        one installation profile (written by the installer)
    /var/lib/vallis-updates/               state: seen generation, cached releases, outbox, last reports
"""
import contextlib
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import channel as ch
from . import components, installation_lock

FORMAT = 1
CONFIG_DIR = Path("/etc/vallis/updates")
STATE_DIR = Path("/var/lib/vallis-updates")
MODES = ("off", "observe", "ask", "auto")
ROLES = ("assistant", "employee", "agents", "stand")
VERSION = re.compile(r"\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.-]+)?")
PROFILE_FIELDS = {"format", "id", "name", "organization", "role", "kind", "ring", "timezone", "window", "mode", "account",
                  "workspace", "dataDir", "runtimeDir", "bbCommand", "bbEnv", "backupStamp", "mailboxKeyFile", "local", "alert", "skills"}
# Row states against the release of the ring (update-architecture §6.2) and readiness codes (§6.3): closed lists.
ROW_STATES = ("match", "behind", "ahead", "diverged", "absent", "unpinned", "not-in-release", "unknown", "excluded")
READY_CODES = ("channel-unreachable", "channel-signature", "channel-schema", "channel-generation", "channel-expired",
               "clock", "no-backup", "stale-backup", "config-refused", "low-disk", "low-memory", "no-profile-account")
MIN_DISK_GB, MIN_MEMORY_MB = 5, 1024


# --- profiles ---------------------------------------------------------------------------------------------------

def load_profile(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    problems = [f"{key}: unknown field" for key in sorted(set(data) - PROFILE_FIELDS)]
    for key in ("id", "name", "organization", "role", "ring", "mode", "account"):
        if not data.get(key):
            problems.append(f"{key}: missing")
    if data.get("mode") not in MODES:
        problems.append("mode: off, observe, ask or auto")
    if data.get("skills", "next") not in ("first", "next", "off"):
        problems.append("skills: first, next or off")
    if data.get("role") not in ROLES:
        problems.append(f"role: one of {', '.join(ROLES)}")
    if data.get("ring") not in ch.RINGS:
        problems.append(f"ring: one of {', '.join(ch.RINGS)}")
    if problems:
        raise ValueError(f"{Path(path).name}: " + "; ".join(problems))
    return data


def profiles(config_dir=CONFIG_DIR):
    found, problems = [], []
    for path in sorted(Path(config_dir).glob("*.json")):
        if path.name == "server.json":
            continue
        try:
            found.append(load_profile(path))
        except (OSError, ValueError) as error:
            problems.append(str(error))
    return found, problems


# --- running probes as the installation's account -------------------------------------------------------------

def newest(part):
    """A glob in bbCommand (the CLI of a BB that keeps one folder per app version): the highest version that exists."""
    if not any(c in part for c in "*?["):
        return part
    found = [str(p) for p in Path("/").glob(part.lstrip("/"))]
    key = lambda path: [int(n) if n.isdigit() else n for n in re.split(r"(\d+)", path)]
    return max(found, key=key) if found else part


class Runner:
    """Commands as the installation's account with the PATH its BB service has; never through a shell."""

    def __init__(self, profile, timeout=60):
        self.profile, self.timeout = profile, timeout
        entry = pwd.getpwnam(profile["account"])
        self.home, self.uid = Path(entry.pw_dir), entry.pw_uid
        runtime = Path(profile.get("runtimeDir") or self.home / "runtime")
        self.runtime = runtime
        self.path = os.pathsep.join(str(p) for p in (runtime / "node" / "bin", runtime / "tools" / "node_modules" / ".bin",
                                                     self.home / ".local" / "bin", "/usr/local/bin", "/usr/bin", "/bin",
                                                     *filter(None, str(profile.get("path") or "").split(os.pathsep))))

    def run(self, *args, timeout=None):
        env = {"HOME": str(self.home), "PATH": self.path, "LANG": "C.UTF-8",
               **{str(k): str(v) for k, v in (self.profile.get("bbEnv") or {}).items()}}
        prefix = []
        if os.getuid() != self.uid:
            prefix = ["runuser", "-u", self.profile["account"], "--", "env", "-i", *[f"{k}={v}" for k, v in env.items()]]
            env = None
        try:
            return subprocess.run([*prefix, *args], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=timeout or self.timeout, env=env, cwd="/")
        except (OSError, subprocess.TimeoutExpired) as error:
            return subprocess.CompletedProcess(args, 127, "", type(error).__name__)

    def which(self, program):
        if "/" in program:
            return program if Path(program).exists() else None
        for folder in self.path.split(os.pathsep):
            if (Path(folder) / program).exists():
                return str(Path(folder) / program)
        return None

    def command(self):
        return [newest(part) for part in (self.profile.get("bbCommand") or ["bb"])]

    def bb(self, *args):
        done = self.run(*self.command(), *args, "--json", timeout=60)
        if done.returncode:
            raise RuntimeError(f"bb {' '.join(args)}: exit {done.returncode}")
        return json.loads(done.stdout) if done.stdout.strip() else {}


def expand(where, profile, runner):
    first = str(where).split(",")[0].strip()
    replace = {"<data>": profile.get("dataDir") or "", "<runtime>": str(runner.runtime),
               "<workspace>": profile.get("workspace") or ""}
    for key, value in replace.items():
        first = first.replace(key, value)
    if first.startswith("~/"):
        first = str(runner.home / first[2:])
    return Path(first)


def _version(text):
    found = VERSION.search(text or "")
    return found.group(0) if found else None


def _sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()[:12]


# --- facts: one probe per line --------------------------------------------------------------------------------

class Facts:
    """What stands on the installation, read once per run (bb plugin list, settings files) and per line."""

    def __init__(self, profile, runner, registry, package=components.PACKAGE):
        self.profile, self.runner, self.registry, self.package = profile, runner, registry, Path(package)
        self.errors = []
        try:
            self.plugins = {p["id"]: p for p in runner.bb("plugin", "list").get("plugins", [])}
        except (RuntimeError, ValueError, KeyError, TypeError) as error:
            self.plugins = None
            self.errors.append(f"bb plugin list: {error}")
        self._platform = None

    def platform_version(self):
        plugin = (self.plugins or {}).get("personal-assistant") or {}
        return plugin.get("version")

    def configured(self, program, names):
        """A program the installation runs by its full path from the agents' configs (an older installation keeps its
        own copy off the PATH): the program itself next to any of its names found there, or None."""
        workspace = Path(self.profile.get("workspace") or "/nonexistent")
        for settings in (workspace / ".mcp.json", workspace / ".codex" / "config.toml", workspace / ".bb" / "tool-sources.json"):
            try:
                text = settings.read_text(encoding="utf-8")
            except OSError:
                continue
            for found in re.findall(r"(/[\w./-]+)", text):
                path = Path(found)
                if path.name in names and (path.parent / program).is_file() and os.access(path.parent / program, os.X_OK):
                    return str(path.parent / program)
        return None

    def probe(self, name, tool):
        """(fact, note): fact is the version, hash or commit that stands, None when it is absent."""
        probe = components.probe_of(tool)
        if probe == "bb-plugin":
            if self.plugins is None:
                return "?", "bb plugin list did not answer"
            plugin = self.plugins.get(tool.get("plugin_id", name))
            if not plugin:
                return None, ""
            note = "" if plugin.get("enabled", True) else "disabled"
            if plugin.get("status") and plugin["status"] != "running":
                note = (note + "; " if note else "") + f"not running: {plugin['status']}"
            if str(plugin.get("source", "")).startswith("path:"):
                note = (note + "; " if note else "") + "source is a folder"
            return str(plugin.get("version") or "?"), note
        if probe == "bb-app":
            try:
                status = self.runner.bb("updates", "status")   # probe 0.2-1: the server's version, not `bb --version`
                version = (status.get("app") or {}).get("currentVersion") or \
                    ((status.get("appUpdate") or {}).get("current") or {}).get("version")
                if version:
                    return str(version), ""
            except (RuntimeError, ValueError, AttributeError, TypeError):
                pass
            package = self.runner.runtime / "tools" / "node_modules" / "bb-app" / "package.json"
            try:
                return json.loads(package.read_text())["version"], "from the package"
            except (OSError, ValueError, KeyError):
                done = self.runner.run(*(self.profile.get("bbCommand") or ["bb"]), "--version")
                return _version(done.stdout), "bb --version"
        if probe == "npm":
            program = self.runner.which(tool.get("package", name))
            if not program:
                return None, ""
            return _version(self.runner.run(program, "--version").stdout) or "?", ""
        if probe.startswith("command:"):
            args = probe.removeprefix("command:").split()
            program = self.runner.which(args[0]) or self.configured(args[0], tool.get("names") or [args[0]])
            if not program:
                return None, ""
            done = self.runner.run(program, *args[1:])
            return _version(done.stdout + done.stderr) or "?", ""
        if probe == "cli":
            program = self.runner.which(Path(str(tool["path"])).name)
            if not program:
                return None, ""
            check = list(tool.get("check") or [])
            if check and self.runner.run(program, *check).returncode == 0:
                return str(check[-1]), ""
            return "?", "its own check fails"
        if probe.startswith("platform-file:"):
            installed = expand(tool.get("where", ""), self.profile, self.runner)
            if tool.get("scope") == "account" and (installed.parent.name == "bin" or not installed.is_file()):
                # the installer puts an account's command where its agents find it: ~/.local/bin when that is on the
                # PATH, else the folder of node (tools.user_bin_dir) — look it up the way the agents do. A copy left in
                # the other place does not work for anybody: it is named, not compared
                found, left = self.runner.which(installed.name), installed
                if found and Path(found) != left:
                    fact, note = platform_file(Path(found))
                    unused = f"unused copy: {left}" if left.is_file() and _sha(left) != fact else ""
                    return fact, "; ".join(n for n in (note, unused) if n)
            return platform_file(installed)
        if probe == "platform":
            return self.platform_version(), "comes with the platform plugin"
        if probe == "skill":
            if tool.get("plugin"):
                plugin = (self.plugins or {}).get(tool["plugin"])
                return (str(plugin.get("version")) if plugin else None), f"with the {tool['plugin']} plugin"
            if tool.get("present_with_plugin") and tool["present_with_plugin"] in (self.plugins or {}):
                return str(self.plugins[tool["present_with_plugin"]].get("version")), "through a plugin"
            for folder in (".agents/skills", ".claude/skills"):
                mark = self.runner.home / folder / name / ".vallis-source"
                if mark.is_file():
                    parts = mark.read_text(encoding="utf-8").split()
                    return (parts[1] if len(parts) > 1 else "?"), ""
            return None, ""
        if probe == "hook":
            for settings in (self.runner.home / ".claude" / "settings.json", self.runner.home / ".codex" / "hooks.json"):
                try:
                    if Path(str(tool.get("path", name))).stem in settings.read_text(encoding="utf-8"):
                        return str(tool.get("ref", "?")), "the hook is in the settings; its file is not versioned"
                except OSError:
                    continue
            return None, ""
        if probe == "mcp":
            # the agent's own configs, and the tool catalog's file a server may have been moved to (.bb/tool-sources.json)
            for settings in (Path(self.profile.get("workspace") or "/nonexistent") / ".mcp.json",
                             Path(self.profile.get("workspace") or "/nonexistent") / ".codex" / "config.toml",
                             Path(self.profile.get("workspace") or "/nonexistent") / ".bb" / "tool-sources.json"):
                try:
                    text = settings.read_text(encoding="utf-8")
                except OSError:
                    continue
                if name in text:
                    pinned = re.search(r"[\w-]+==([\w.]+)", text)
                    return (pinned.group(1) if pinned else "?"), ""
            return None, ""
        if probe == "service":
            for command in tool.get("check_commands", []):
                found = self.runner.which(command) or (command if Path(command).is_file() else None)
                if found:
                    return _sha(found), ""
            units = tool.get("check_units") or {}
            units = list(units.values()) if isinstance(units, dict) else list(units)
            for unit in units:
                done = subprocess.run(["systemctl", "show", "-p", "LoadState", "--value", unit], text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                if done.stdout.strip() == "loaded":
                    return "loaded", ""
            return None, ""
        if probe.startswith("container:"):
            # several names: the platform's one first, then the names older installations gave the same container
            for name_ in probe.removeprefix("container:").split(","):
                done = subprocess.run(["docker", "inspect", "-f", "{{.Config.Image}}", name_.strip()], text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) if shutil.which("docker") else None
                if done and not done.returncode:
                    image = done.stdout.strip()
                    return (image.split("@", 1)[1] if "@" in image else image), ""
            return None, ""
        if probe.startswith("apt:"):
            packages = probe.removeprefix("apt:").split(",")
            done = subprocess.run(["dpkg-query", "-W", "-f", "${Package}=${Version} ${Status}\n", *packages], text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) if shutil.which("dpkg-query") else None
            found = [line.split()[0] for line in (done.stdout if done else "").splitlines() if "installed" in line]
            return (",".join(found) or None), ""
        if probe.startswith("backup:"):
            stamp = self.profile.get("backupStamp")
            if not stamp:
                return None, "the profile names no backup"
            paths = sorted(Path("/").glob(stamp.lstrip("/"))) if any(c in stamp for c in "*?[") else [Path(stamp)]
            times = [p.stat().st_mtime for p in paths if p.exists()]
            if not times:
                return None, ""
            return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(max(times))), f"age {int((time.time() - max(times)) / 3600)} h"
        if probe.startswith("git:"):
            # as the installation's account: git refuses a repository of another owner («dubious ownership»)
            folder = expand(probe.removeprefix("git:"), self.profile, self.runner)
            done = self.runner.run("git", "-C", str(folder), "rev-parse", "--short=12", "HEAD")
            return ((done.stdout.strip() if done.returncode == 0 else "") or None), ""
        return "?", f"no probe {probe}"


def platform_file(installed):
    """(fact, note) of a platform file installed as a copy: its hash; a glob (one copy per BB service) — the hash when
    all copies are the same, else «разные»."""
    text = str(installed)
    paths = sorted(Path("/").glob(text.lstrip("/"))) if any(c in text for c in "*?[") else [installed]
    hashes = sorted({_sha(p) for p in paths if p.is_file()})
    if not hashes:
        return None, ""
    if len(hashes) == 1:
        return hashes[0], (f"{len(paths)} copies" if len(paths) > 1 else "")
    return "разные", "copies differ: " + ", ".join(hashes)


def release_value(name, tool, package=components.PACKAGE):
    """What the platform version in the package pins for a line, when the release has no entry (platform files)."""
    probe = components.probe_of(tool)
    if probe.startswith("platform-file:"):
        source = Path(package) / probe.removeprefix("platform-file:")
        return _sha(source) if source.is_file() else None
    return None


def compare(fact, wanted, history, tool):
    """State of one row against the release of the ring (§6.2) and how far behind, in releases."""
    if tool.get("pinned") is False:
        return "unpinned", None
    if fact is None:
        return "absent", None
    if wanted is None:
        return "not-in-release", None
    if fact == "?":
        return "unknown", None
    if fact == wanted:
        return "match", None
    numbers = sorted(history)
    current = max(numbers) if numbers else None
    for number in reversed(numbers):
        if history[number] == fact:
            if current is not None and number < current:
                return "behind", current - number
            if current is not None and number > current:
                return "ahead", None
    return "diverged", None


# --- the cycle ------------------------------------------------------------------------------------------------

def _load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def ntp_synchronized():
    if not shutil.which("timedatectl"):
        return None
    done = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return {"yes": True, "no": False}.get(done.stdout.strip())


def read_ring(server, ring, state, now):
    """(channel, release, history, code): history {number: {component: version}} of the releases this server has seen."""
    seen = state.setdefault("generations", {})
    try:
        channel, keys = ch.read_channel(server["showcase"], ring, Path(server["rootKey"]).read_text(),
                                        seen.get(ring, 0), now=now)
    except ch.Rejected as error:
        return None, None, {}, f"channel-{error.code}" if error.code != "clock" else "clock"
    except OSError:
        return None, None, {}, "channel-signature"
    seen[ring] = channel["generation"]
    cache = Path(server.get("state", STATE_DIR)) / "releases"
    history = {}
    release = None
    for number in range(max(0, channel["release"] - 10), channel["release"] + 1):
        cached = cache / f"{number}.json"
        data = _load_json(cached, None)
        if data is None:
            try:
                data = ch.read_release(server["showcase"], number, keys)
            except ch.Rejected as error:
                if number == channel["release"]:
                    return channel, None, history, f"channel-{error.code}"
                continue
            _save_json(cached, data)
        history[number] = {k: v.get("version") for k, v in data["components"].items()}
        if number == channel["release"]:
            release = data
    return channel, release, history, None


def key_fingerprints(registry, decisions, runner):
    """{line: first 16 hex of sha256 of its key} for the selected lines whose key is the installation's own
    (`setting.own`: the agent's mailbox, С134 21.12). Never the key itself: the center only compares the marks and
    shows two installations with one key."""
    import hashlib
    marks = {}
    for name, tool in registry.items():
        setting = tool.get("setting") or {}
        if not setting.get("own") or not decisions.get(name):
            continue
        env, file, value = setting.get("env"), setting.get("file"), ""
        if env:
            done = runner.run("env", "VALLIS_SECRET_OUTPUT=raw", "vallis-secret", "run", env, "--", "printenv", env, timeout=30)
            value = done.stdout.strip() if done.returncode == 0 else ""
        if not value and file:
            try:
                value = (runner.home / file.removeprefix("~/")).read_text(encoding="utf-8").strip().removeprefix(f"{env}=")
            except OSError:
                value = ""
        if value:
            marks[name] = hashlib.sha256(value.encode()).hexdigest()[:16]
    return marks


def installation_report(profile, server, registry, ring_state, now, local=None, facts=None, form=None, config=None):
    from . import skills
    channel, release, history, channel_code = ring_state
    runner = facts.runner if facts else Runner(profile)
    facts = facts or Facts(profile, runner, registry)
    decisions = selected(registry, profile)
    rows, codes = [], []
    wanted_all = (release or {}).get("components", {})
    for name, tool in registry.items():
        if tool.get("scope") == "server":
            continue
        apart = skills.apart(name, tool, facts.plugins or {}) if tool["kind"] == "plugin" else None
        if not decisions.get(name) and not apart:
            continue
        fact, note = facts.probe(name, tool)
        wanted = (wanted_all.get(name) or {}).get("version") if release else None
        per_release = {n: h.get(name) for n, h in history.items() if h.get(name)}
        state, behind = compare(fact, wanted, per_release, tool)
        row = {"id": name, "kind": tool["kind"], "state": state, "fact": fact, "release": wanted}
        if behind:
            row["behind"] = behind
        if note:
            row["note"] = note
        differs = apart or skills.difference(tool, (facts.plugins or {}).get(tool.get("plugin_id", name)) or {}) \
            if tool["kind"] == "plugin" else None
        if differs:
            row["watch"] = {"alerts": [apart or f"{name}: {differs}, обновления по списку не придут"]}
        rows.append(row)
        if tool["kind"] == "backup":
            if fact is None and refused(profile, registry, name):
                row["note"] = "копии нет, решение владельца"
            elif fact is None:
                codes.append("no-backup")
            elif "age" in note and int(note.split()[1]) > tool.get("max_age_hours", 26):
                codes.append("stale-backup")
    if channel_code:
        codes.insert(0, channel_code)
    if config and not config.get("ok", True):
        codes.append("config-refused")
    found = inventory_account(profile, runner, facts)
    described = described_mcp(profile)
    listed = components.classify(found, registry, {**{n: "MCP из описания организации" for n in described},
                                                   **(local or {})})
    return {
        "format": FORMAT, "kind": "installation", "installation": profile["id"], "name": profile["name"],
        "organization": profile["organization"], "server": server["server"], "ring": profile["ring"],
        "role": profile["role"], "mode": profile["mode"], "at": int(now),
        "platform": facts.platform_version(),
        "channel": {"generation": channel["generation"], "release": channel["release"], "share": channel["share"],
                    "stop": channel["stop"]} if channel else None,
        "release": release["number"] if release else None,
        "ready": {"ok": not codes, "codes": sorted(set(codes), key=READY_CODES.index)},
        "components": rows,
        "outside": [r for r in listed if r["state"] != "listed"],
        "form": form or {}, "config": config or {},
        "errors": facts.errors[:5],
        "keys": key_fingerprints(registry, decisions, runner),
        "attempt": None,
    }


def described_mcp(profile):
    """MCP servers the organization's description gives this employee: they are the organization's, not outside."""
    workspace = Path(profile.get("workspace") or "/nonexistent")
    if workspace.parent.name != "employees" or not (workspace.parent.parent / "organization.yml").is_file():
        return []
    import sys
    if str(components.PACKAGE) not in sys.path:
        sys.path.insert(0, str(components.PACKAGE))
    try:
        import organization as org
        import tools
        description, employee, _ = org.read_organization(workspace.parent.parent, workspace.name)
        return list(tools.mcp_servers(description, employee, workspace.name)[0])
    except (Exception, SystemExit):  # an unreadable description: nothing is taken as described
        return []


def selected(registry, profile):
    """Lines of the list this installation should have: its role (the stand takes the role it plays)."""
    kind = profile.get("kind") or ("employee" if profile["role"] == "stand" else profile["role"])
    decisions = {}
    for name, tool in registry.items():
        default = tool.get("default", True)
        by_default = kind in default if isinstance(default, list) else bool(default)
        decisions[name] = kind in (tool.get("installs") or []) and (by_default or tool.get("core", False))
    return decisions


def inventory_account(profile, runner, facts):
    """What stands in the platform's space of one installation: plugins, programs, MCP servers."""
    found = {"plugins": [], "programs": [], "mcp": []}
    for plugin_id, plugin in (facts.plugins or {}).items():
        if not str(plugin.get("source", "")).startswith("builtin:"):
            found["plugins"].append(plugin_id)
    for folder in (runner.home / ".local" / "bin", runner.runtime / "node" / "bin"):
        if folder.is_dir():
            found["programs"] += [p.name for p in folder.iterdir()
                                  if not p.name.startswith((".", "__")) and not p.is_dir()]
    workspace = Path(profile.get("workspace") or "/nonexistent")
    try:
        found["mcp"] += list((json.loads((workspace / ".mcp.json").read_text()).get("mcpServers") or {}))
    except (OSError, ValueError, AttributeError):
        pass
    try:
        found["mcp"] += re.findall(r"^\[mcp_servers\.\"?([\w-]+)\"?\]", (workspace / ".codex" / "config.toml").read_text(), re.M)
    except OSError:
        pass
    return found


def local_of(profile):
    """What is the team's or personal: components-local.yml next to the description (kept in git with it) and the one
    in local/ (this machine only); a file named in the profile replaces both."""
    if profile.get("local"):
        return components.load_local(profile["local"])
    workspace = Path(profile.get("workspace") or "/nonexistent")
    return {**components.load_local(workspace / "components-local.yml"),
            **components.load_local(workspace / "local" / "components-local.yml")}


def server_report(server, registry, now, local=None):
    rows = []
    for name, tool in registry.items():
        if tool.get("scope") != "server":
            continue
        fake = {"account": "root", "dataDir": "", "workspace": ""}
        facts = Facts.__new__(Facts)
        facts.profile, facts.runner, facts.registry, facts.errors = fake, _RootRunner(), registry, []
        facts.plugins, facts.package = {}, components.PACKAGE
        fact, note = facts.probe(name, tool)
        wanted = tool.get("version") or release_value(name, tool)
        state, _ = compare(fact, wanted, {}, tool)
        chosen = tool.get("class") == "choice" and tool.get("recommended") is False   # asked for, not expected
        if state == "absent" and (tool.get("default") is False or chosen):
            state = "excluded"                     # optional for a server: not having it is no discrepancy
        rows.append({"id": name, "kind": tool["kind"], "state": state, "fact": fact, "release": wanted,
                     **({"note": note} if note else {})})
    usage = shutil.disk_usage("/")
    memory = _memory_mb()
    found = {"units": _units(), "containers": _containers(), "folders": [p.name for p in Path("/opt").glob("*")]
             if server.get("wide") else [p.name for p in Path("/opt").glob("*") if p.name.startswith(("vallis", "bb-"))]}
    listed = components.classify(found, registry, local or {})
    return {"format": FORMAT, "kind": "server", "server": server["server"], "organization": server["organization"],
            "at": int(now), "components": rows, "outside": [r for r in listed if r["state"] != "listed"],
            "disk": {"free_gb": round(usage.free / 2**30, 1)}, "memory": {"available_mb": memory},
            "clock": {"ntp": ntp_synchronized()}}


class _RootRunner:
    home, runtime = Path("/root"), Path("/nonexistent")
    path = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

    def run(self, *args, timeout=60):
        try:
            return subprocess.run(list(args), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            return subprocess.CompletedProcess(args, 127, "", type(error).__name__)

    def which(self, program):
        return program if "/" in program and Path(program).exists() else shutil.which(program, path=self.path)


def _memory_mb():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None


def _units():
    done = subprocess.run(["systemctl", "list-unit-files", "--no-legend", "--plain", "vallis*", "bb-*"], text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) if shutil.which("systemctl") else None
    return [line.split()[0] for line in (done.stdout if done else "").splitlines() if line.strip()]


def _containers():
    if not shutil.which("docker"):
        return []
    done = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL)
    return done.stdout.split()


# --- the queue to the mailbox -----------------------------------------------------------------------------------

def enqueue(state_dir, report):
    outbox = Path(state_dir) / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    key = report.get("installation") or f"server-{report['server']}"
    _save_json(outbox / f"{int(time.time() * 1000)}-{key}.json", report)
    _save_json(Path(state_dir) / "last" / f"{key}.json", report)


def flush(state_dir, send, now=None):
    """Sends the queued reports in order; on a failure waits longer each time (1 min doubling up to 6 h)."""
    now = time.time() if now is None else now
    backoff = _load_json(Path(state_dir) / "backoff.json", {"next": 0, "delay": 60})
    if now < backoff["next"]:
        return 0
    sent = 0
    for path in sorted((Path(state_dir) / "outbox").glob("*.json")):
        try:
            send(json.loads(path.read_text()))
        except Exception:  # the mailbox is unreachable or refuses: keep the queue, wait longer
            backoff = {"next": now + backoff["delay"], "delay": min(backoff["delay"] * 2, 6 * 3600)}
            _save_json(Path(state_dir) / "backoff.json", backoff)
            return sent
        path.unlink()
        sent += 1
    _save_json(Path(state_dir) / "backoff.json", {"next": 0, "delay": 60})
    return sent


def held(path, locks_file="/proc/locks"):
    """Whether someone holds a lock on this file — read from /proc/locks, without taking the lock: an installer
    that tries its own lock with `flock -n` at that moment must not find it busy because of the observer."""
    try:
        inode = os.stat(path).st_ino
        text = Path(locks_file).read_text()
    except OSError:
        return False
    for line in text.splitlines():
        fields = line.split()
        device_inode = next((f for f in fields if f.count(":") == 2), "")
        if device_inode.rsplit(":", 1)[-1] == str(inode):
            return True
    return False


def run(config_dir=CONFIG_DIR, now=None, send=None, registry=None, lock=True):
    """One pass over the server's installations. Returns the reports it queued. While an installation or a release
    holds one of the server's busyLocks, the pass is skipped: the observer does not read half-installed states."""
    server = json.loads((Path(config_dir) / "server.json").read_text(encoding="utf-8"))
    state_dir = Path(server.get("state", STATE_DIR))
    state_dir.mkdir(parents=True, exist_ok=True)
    busy = [path for path in server.get("busyLocks") or [] if held(path)]
    if busy:
        print(f"skipped: busy {', '.join(busy)}", file=sys.stderr)
        return []
    with open(state_dir / "lock", "w") as handle:
        if lock:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return []
        return _pass(server, state_dir, config_dir, now, send, registry)


def _pass(server, state_dir, config_dir, now, send, registry):
    now = time.time() if now is None else now
    registry = registry or components.load()
    state = _load_json(state_dir / "state.json", {})
    found, problems = profiles(config_dir)
    rings, reports = {}, []
    server_local = components.load_local(server.get("local"))
    for profile in found:
        if profile["mode"] == "off":
            continue
        if profile["ring"] not in rings:
            rings[profile["ring"]] = read_ring(server, profile["ring"], state, now)
        local = local_of(profile)
        form, config = settings_check(profile)
        try:
            report = installation_report(profile, server, registry, rings[profile["ring"]], now, local, form=form,
                                         config=config)
        except KeyError:
            report = {"format": FORMAT, "kind": "installation", "installation": profile["id"], "name": profile["name"],
                      "organization": profile["organization"], "server": server["server"], "ring": profile["ring"],
                      "at": int(now), "ready": {"ok": False, "codes": ["no-profile-account"]}, "components": []}
        codes = report["ready"]["codes"]
        if "clock" not in codes and ntp_synchronized() is False:
            codes.append("clock")
        folder = Path(profile.get("dataDir") or "/")
        try:
            if shutil.disk_usage(folder if folder.exists() else "/").free < MIN_DISK_GB * 2**30:
                codes.append("low-disk")
        except OSError:
            pass
        memory = _memory_mb()
        if memory is not None and memory < MIN_MEMORY_MB:
            codes.append("low-memory")
        report["ready"]["codes"] = sorted(set(codes), key=READY_CODES.index)
        report["ready"]["ok"] = not report["ready"]["codes"]
        _context_mode(profile, report, rings[profile["ring"]], now, state, state_dir, server.get("busyLocks") or [])
        _skills(profile, report, registry, now, state, state_dir, server.get("busyLocks") or [])
        enqueue(state_dir, report)
        reports.append(report)
    srv = server_report(server, registry, now, server_local)
    srv["profiles"] = {"count": len(found), "problems": problems}
    enqueue(state_dir, srv)
    reports.append(srv)
    _save_json(state_dir / "state.json", state)
    if send is None and server.get("mailbox"):
        from . import mailbox
        keys = {p["id"]: p.get("mailboxKeyFile") for p in found}

        def key(report):
            path = keys.get(report.get("installation")) if report["kind"] != "server" else server["mailbox"]["keyFile"]
            return Path(path).read_text().strip()
        send = mailbox.client(server["mailbox"]["url"], key)
    if send:
        flush(state_dir, send, now)
    return reports


@contextlib.contextmanager
def _installer_waits(paths, uid):
    """The lock `setup.py` of this installation takes and the server's busyLocks, held by us while something is being changed.
    Yields whether we have them all; a lock that cannot be opened is one we do not have."""
    with contextlib.ExitStack() as taken:
        try:
            taken.enter_context(installation_lock.hold(uid))
            for path in paths:
                handle = open(path, "a")
                taken.callback(handle.close)
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ours = True
        except (OSError, installation_lock.Busy):
            ours = False
        yield ours


def _context_mode(profile, report, ring_state, now, state, state_dir, busy=()):
    """The line the executor also watches closely and, in the mode `auto`, updates itself (updates/apply.py)."""
    from . import apply
    row = next((r for r in report["components"] if r["id"] == apply.NAME), None)
    if row is None:
        return
    runner = Runner(profile)
    release = ring_state[1]
    wanted = ((release or {}).get("components", {}).get(apply.NAME) or {})
    own = state.setdefault("context-mode", {}).setdefault(profile["id"], {})

    def send(text):
        command = profile.get("alert")
        return bool(command) and runner.run(*command, f"{profile['name']}: {text}").returncode == 0
    changes = profile["mode"] == "auto" or journal_of(profile, state_dir).read()
    with _installer_waits(busy, runner.uid) if changes else contextlib.nullcontext(True) as ours:
        if not ours:   # an installation has just begun: this line is left to the next pass
            report["attempt"] = {"component": apply.NAME, "outcome": "deferred", "note": "an installation is going on"}
            return
        seen, attempt = apply.step(apply.Installation(profile, runner), row, wanted, report["ready"]["ok"], now, own,
                                   journal_of(profile, state_dir), send)
    row["watch"] = seen
    report["attempt"] = attempt
    _save_json(state_dir / "state.json", state)   # a version that failed is not tried again, even after a break


def _skills(profile, report, registry, now, state, state_dir, busy=()):
    """The plugins that only carry skills follow their tag (updates/skills.py), whatever the profile's mode."""
    from . import skills
    if "no-profile-account" in report["ready"]["codes"]:
        return
    runner = Runner(profile)
    rows = {r["id"]: r for r in report["components"]}
    lines = {n: registry[n] for n in rows if n in registry}

    def send(text):
        command = profile.get("alert")
        return bool(command) and runner.run(*command, f"{profile['name']}: {text}").returncode == 0
    # A missing backup or an unreachable channel is no reason to wait: the plugin keeps nothing, its tag is read directly.
    ready = not {"low-disk", "low-memory"} & set(report["ready"]["codes"])
    shared = state.setdefault("skills", {})
    try:
        said = skills.step(lambda name: skills.Place(profile, runner, name), lines, profile, ready, now, shared,
                           shared.setdefault("told", {}).setdefault(profile["id"], {}), skills_journal(profile, state_dir),
                           lambda: _installer_waits(busy, runner.uid), send)
    except Exception as error:   # a journal that cannot be read: the pass of the others goes on
        report["errors"] = [*report["errors"], f"skills: {type(error).__name__}"][:5]
        return
    for name, row in said.items():
        if name in rows:
            alerts = row.pop("alerts", [])
            rows[name]["update"] = row
            rows[name].setdefault("watch", {})["alerts"] = [*rows[name].get("watch", {}).get("alerts", []), *alerts]
    _save_json(state_dir / "state.json", state)


def skills_journal(profile, state_dir):
    from . import apply
    return apply.Journal(Path(state_dir) / f"skills-{profile['id']}.json")


def journal_of(profile, state_dir):
    from . import apply
    return apply.Journal(Path(state_dir) / f"context-mode-{profile['id']}.json")


def recover(config_dir=CONFIG_DIR, wait=300):
    """What a break left half-done is brought to a whole state: after the pass (ExecStopPost) and after the start of the
    server. Without a journal does nothing. The lock of the pass is waited for; BB is waited for up to five minutes."""
    from . import apply
    server = json.loads((Path(config_dir) / "server.json").read_text(encoding="utf-8"))
    state_dir = Path(server.get("state", STATE_DIR))
    busy = server.get("busyLocks") or []

    def context_mode(profile, runner, state):
        own = state.setdefault("context-mode", {}).setdefault(profile["id"], {})
        with _installer_waits(busy, runner.uid) as ours:
            if not ours:
                raise RuntimeError("an installation is going on")
            return apply.recover(apply.Installation(profile, runner), journal_of(profile, state_dir), own)

    def skill_plugin(profile, runner, state):
        from . import skills
        journal = skills_journal(profile, state_dir)
        said = skills.finish(lambda name: skills.Place(profile, runner, name),
                             {n: t for n, t in components.load().items() if t["kind"] == "plugin"},
                             state.setdefault("skills", {}), journal, lambda: _installer_waits(busy, runner.uid))
        if journal.read():
            raise RuntimeError(said[2])
        return said and f"{said[0]}: {said[2]}"
    found = profiles(config_dir)[0]
    left = [(p, context_mode) for p in found
            if (journal_of(p, state_dir).read() or {}).get("phase", "watching") != "watching"]
    left += [(p, skill_plugin) for p in found if skills_journal(p, state_dir).read()]
    if not left:
        return {}
    done = {}
    with open(state_dir / "lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        state = _load_json(state_dir / "state.json", {})
        until = time.monotonic() + wait
        for profile, finish in left:
            while True:
                try:
                    done[profile["name"]] = finish(profile, Runner(profile), state)
                    break
                except Exception as error:   # the others are still brought to order
                    if time.monotonic() > until:
                        done[profile["name"]] = f"not yet: {error}"
                        break
                    time.sleep(5)
        _save_json(state_dir / "state.json", state)
    return done


def refused(profile, registry, name):
    """Has the owner refused this line in the installation's description?"""
    workspace = Path(profile.get("workspace") or "/nonexistent")
    if not workspace.is_dir():
        return False
    import sys
    if str(components.PACKAGE) not in sys.path:
        sys.path.insert(0, str(components.PACKAGE))
    import tools
    try:
        _, _, organization, employee, _ = tools.describe_folder(workspace)
        answer = tools.module_answers(registry, organization, employee)[0].get(name)
    except (Exception, SystemExit):   # an unreadable description: the missing copy is said, as without the refusal
        return False
    return bool(answer and answer[0] == "no")


def settings_check(profile):
    """The settings form (names only) and whether this version of the installer accepts the settings unchanged."""
    workspace = profile.get("workspace")
    if not workspace or not Path(workspace).is_dir():
        return {}, {}
    import sys
    if str(components.PACKAGE) not in sys.path:
        sys.path.insert(0, str(components.PACKAGE))
    import tools
    root = Path(workspace)
    try:
        form = tools.settings_form(root)
        blocking, warnings = tools.check_form(form)
    except Exception as error:  # an unreadable description is a refusal by this version, said in the report
        return {}, {"ok": False, "blocking": [type(error).__name__]}
    return form, {"ok": not blocking, "blocking": blocking, "warnings": len(warnings)}

