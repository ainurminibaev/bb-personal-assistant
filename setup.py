"""Register this assistant workspace and install the release-tracking BB plugins."""
import argparse
import contextlib
import egress
import first_install
import hashlib
import os
import json
import pwd
import time
import urllib.request
import uuid
import re
import shlex
import shutil
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile

from migrate_bridge import LEGACY, TRACKING
import capabilities
import completeness
import homes
import organization
import plain_ru
import tools

# The platform list (tools.yml): core plugins are the base of every installation, the rest is general by default.
REGISTRY = tools.load()
SOURCES = {name: tool["source"] for name, tool in REGISTRY.items() if tool.get("core")}


def bb(*args):
    result = subprocess.run(["bb", *args, "--json"], check=True, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def stable_version(version):
    match = re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version)
    return tuple(map(int, match.groups())) if match else ()


def supports_coordinator_handoff(version):
    return stable_version(version) >= (0, 9, 21)


GUARD = Path("hooks") / "guest-thread-guard.py"
GUARD_SINCE = "guard-since"   # next to the guard: when its last entry was put or allowed, in milliseconds
NOT_MET = 4   # approve-guest-guard.py: Codex does not know the folder yet
WHOLE_ACCOUNT = "Agents started under this account outside BB now count as guests too: they get no BB control and no keys."
VOICE_ROUTER = Path("/usr/local/bin/voice-to-text")   # the server's speech service router


def clone_workspace(url, root):
    """An employee's workspace is a git copy of its repository, so the changes it makes to itself are commits."""
    if (root / ".git").exists():
        return
    if root.exists() and any(root.iterdir()):
        raise SystemExit("--workspace-repo needs an empty or missing workspace folder.")
    root.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", url, str(root)], check=True)
    root.chmod(0o700)


def same_folder(path, root):
    """A project registered with a link path is the same folder as its real path (a stand under a link, 25.11)."""
    if not path:
        return False
    try:
        return Path(path).resolve() == Path(root).resolve()
    except OSError:
        return str(path) == str(root)


def conversation_folders(kind, root, clone, home=None):
    """С76: where the own folders of groups and people's chats live, and the role rules they read.

    An employee: ~/conversations of its account, apart from the organization copy. An assistant: next to its
    workspace, where the owner keeps projects. Rules: the employee's role (AGENTS.md of its folder)."""
    home = homes.account_home(home)
    folders = home / "conversations" if kind == "employee" else root.parent / (root.name + "-conversations")
    rules = root / "AGENTS.md" if kind == "employee" and (root / "AGENTS.md").is_file() else None
    # What a conversation folder reaches by a link (the bridge links these from the owner's folder): rules, skills, MCP
    # settings without values — never local/ or outputs/.
    allow = [root / "AGENTS.md", root / "CLAUDE.md", root / "skills", root / ".mcp.json", root / ".codex" / "config.toml",
             root / ".claude" / "skills", root / ".agents" / "skills"] + ([clone / "shared"] if clone else [])
    return folders, rules, allow


def configure_conversation_folders(folders, rules):
    """The bridge puts new groups and people's chats into their own folders; settings set by hand stay."""
    config = bb("plugin", "config", "telegram-projects")
    values = config.get("values", config)
    if "conversationFoldersRoot" not in values:
        print("This bridge has no own folders for groups yet (С76): update the bridge, then run setup again.")
        return False
    if not values.get("conversationFoldersRoot"):
        folders.mkdir(mode=0o700, parents=True, exist_ok=True)
        bb("plugin", "config", "telegram-projects", "set", "conversationFoldersRoot", str(folders))
    if rules and not values.get("conversationRulesFile"):
        bb("plugin", "config", "telegram-projects", "set", "conversationRulesFile", str(rules))
    return True


def guest_guard_main(argv):
    """The guest thread guard of an installed agent: put it, allow it in Codex and make sure it is allowed. Nothing else is
    set up again. With --account it covers every folder of the agent's account: a code worktree is outside the project."""
    parser = argparse.ArgumentParser(prog="setup.py guest-guard", description=guest_guard_main.__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="The agent's project folder, already installed")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--account", action="store_true", help="Guard the whole account, not only the project folder")
    scope.add_argument("--account-off", action="store_true", help="Take the guard back to the project folder only")
    args = parser.parse_args(argv)
    root = args.workspace.expanduser().resolve()
    package = Path(__file__).resolve().parent
    if not (root / ".bb" / "hooks" / GUARD.name).is_file():
        raise SystemExit("There is no guest guard in this folder: name the project folder of an installed agent.")
    values = {}
    if args.account or args.account_off:
        values = bb("plugin", "config", "telegram-projects")
        values = values.get("values", values)
    if args.account and values.get("installKind") != "employee":
        raise SystemExit("Only an employee's account is guarded as a whole: here it is the owner's own, with agents started "
                         "outside BB. Nothing is changed.")
    if args.account_off:
        used = [name for name in ("conversationFoldersRoot", "channels") if values.get(name) not in (None, "", "[]", "{}", [], {})]
        if used:
            raise SystemExit(f"Conversations here work outside the project folder ({', '.join(used)} is set) and only the "
                             "account's guard reaches them. Nothing is changed.")
        for left in guard_account_off(root):
            print(f"Another guard entry stays in the account's settings, look at it by hand: {left}")
        import acceptance
        folders = acceptance.guest_folders(root, bb("status")["dataDir"])
        to_guard = acceptance.claude_to_guard(root, folders, Path.home())
        if to_guard:
            print("To be put for Claude Code: " + ", ".join(to_guard))
        checked = subprocess.run([sys.executable, str(package / "hooks" / "approve-guest-guard.py"), "--check", *folders])
        if to_guard or checked.returncode:
            raise SystemExit("The guard is to be put for the conversations with guests in the folders named above: the same "
                             "command with --account.")
    else:
        install_guest_guard(package, root, bb("status")["dataDir"], user_level=args.account)
        allow = [sys.executable, str(package / "hooks" / "approve-guest-guard.py"), str(root)]
        if in_russian(root):
            done = subprocess.run(allow, text=True, capture_output=True)
            if done.returncode:
                raise SystemExit(plain_ru.say(done.stderr.strip()))
            if not shutil.which("codex"):
                print("Codex здесь не стоит, разрешать нечего. Защита разговоров уже работает.")
                if args.account:
                    name_restart(root, bb("status")["dataDir"], plain_ru.say)
                return
            print("Защита разговоров разрешена в Codex.\nРазговор, который уже идёт, подхватит её, когда вы остановите его: "
                  "bb thread stop <номер треда>. История сохранится.")
            if args.account:
                name_restart(root, bb("status")["dataDir"], plain_ru.say)
            return
        subprocess.run(allow, check=True)
    print("The guest guard covers " + ("the whole account." if args.account else "the project folder."))
    print("An open conversation keeps the old settings: `bb thread stop <thread>` when it is idle, its context stays.")
    if args.account:
        print(WHOLE_ACCOUNT)
        name_restart(root, bb("status")["dataDir"])


def name_restart(root, data_dir, say=str):
    """Agents read the guard when they start: conversations that are already open get it with BB's next start."""
    import acceptance
    try:
        acceptance.remember_bb_start(root, data_dir)
        waiting = acceptance.begun_before_guard(root, data_dir)
    except (OSError, sqlite3.Error):   # the acceptance names it
        return
    if waiting:
        print(say(f"Conversations begun before the guard: {waiting}. Restart this agent's BB, the guard works in them after that."))


def whole_account(kind, own_folders):
    """An employee's account is the agent's alone, and its conversations also work outside the project folder."""
    return kind == "employee" or bool(own_folders)


def allow_guest_guard(package, root, folders, say=str):
    """Allow the guard in Codex while setup runs. False: Codex has not met the project folder yet, the first check or conversation
    there comes later in the setup; the step stays and the acceptance names it. Any other refusal stops setup."""
    done = subprocess.run([sys.executable, str(package / "hooks" / "approve-guest-guard.py"), str(root), *map(str, folders)],
                          text=True, capture_output=True)
    if done.stdout.strip():
        print(done.stdout.strip())
    if done.returncode in (0, NOT_MET):
        return done.returncode == 0
    raise SystemExit(say(done.stderr.strip()))


def in_russian(root):
    """A new assistant whose owner chose Russian at its setup."""
    if not first_install.says_first(first_install.read(root)):
        return False
    values = bb("plugin", "config", "telegram-projects")
    return values.get("values", values).get("language") == "ru"


def write_settings(path, data):
    """Whole or not at all: running agents read these files at any moment."""
    fresh = path.with_name(f".{path.name}.{os.getpid()}.new")
    fresh.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if path.exists():
        fresh.chmod(path.stat().st_mode & 0o777)
    os.replace(fresh, path)


def guard_account_off(root, home=None):
    """Only this installation's entry leaves the account's settings; the project folder keeps its guard. Returns the guard
    entries that stay: of a moved installation or written by hand."""
    home = homes.account_home(home)
    command = f"python3 {root / '.bb' / 'hooks' / GUARD.name}"
    own = [(root / name).resolve() for name in (".codex/hooks.json", ".claude/settings.json")]
    configs = [c for c in (homes.codex_home(home) / "hooks.json", home / ".claude" / "settings.json")
               if c.resolve() not in own]  # the project in the home folder itself: this is the project's own guard
    for config in configs:
        if config.is_symlink():
            raise SystemExit(f"Review the linked {config} first. Nothing is changed.")
    stay = []
    for config in configs:
        data = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
        groups = data.get("hooks", {}).get("PreToolUse", [])
        left = [{**g, "hooks": [h for h in g.get("hooks", []) if h.get("command") != command]} for g in groups]
        stay += [f"{config}: {h['command']}" for g in left for h in g["hooks"] if str(h.get("command")).endswith("/.bb/hooks/" + GUARD.name)]
        if left != groups:
            data["hooks"]["PreToolUse"] = [g for g in left if g["hooks"]]
            write_settings(config, data)
    return stay


def channel_folders_main(argv):
    """An installed agent gets another channel of the bridge (Bitrix24, MAX): a folder for that channel's conversations and
    the guest guard for the whole account. Nothing else is set up again, and the bridge's own folder setting is not
    written: conversations in Telegram stay where they are."""
    parser = argparse.ArgumentParser(prog="setup.py channel-folders", description=channel_folders_main.__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="The agent's project folder, already installed")
    args = parser.parse_args(argv)
    root = args.workspace.expanduser().resolve()
    if not (root / ".bb" / "hooks" / GUARD.name).is_file():
        raise SystemExit("There is no guest guard in this folder: name the project folder of an installed agent.")
    values = bb("plugin", "config", "telegram-projects")
    values = values.get("values", values)
    if "channels" not in values:
        raise SystemExit("This bridge has no other channels yet: update it, then run this again. Nothing is changed.")
    if values.get("installKind") != "employee":
        raise SystemExit("For now only an employee gets another channel: the guard would cover the whole account, and here it "
                         "is the owner's own, with agents started outside BB. Nothing is changed.")
    clone = root.parent.parent if (root / "employee.yml").is_file() and root.parent.name == "employees" else None
    folders, rules, allow = conversation_folders("employee", root, clone)
    folders.mkdir(mode=0o700, parents=True, exist_ok=True)
    if rules and not values.get("conversationRulesFile"):
        bb("plugin", "config", "telegram-projects", "set", "conversationRulesFile", str(rules))
    package = Path(__file__).resolve().parent
    install_guest_guard(package, root, bb("status")["dataDir"], (root, allow), user_level=True, channel=True)
    subprocess.run([sys.executable, str(package / "hooks" / "approve-guest-guard.py"), str(root), str(folders)], check=True)
    print(f'The guest guard covers the whole account. In the channel\'s entry of the bridge\'s channels setting: "folders": "{folders}"')
    print(WHOLE_ACCOUNT)


def configure_bridge(kind, inbox, machine=None, in_copy=False):
    """The kind of installation, the folder for received files and the machine files are handed to; existing
    settings stay."""
    config = bb("plugin", "config", "telegram-projects")
    values = config.get("values", config)
    if values.get("installKind") != kind:
        bb("plugin", "config", "telegram-projects", "set", "installKind", kind)
    if not values.get("telegramInboxRoot"):
        inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        bb("plugin", "config", "telegram-projects", "set", "telegramInboxRoot", str(inbox))
    # Received files go only to conversations on this machine; an empty value refuses every file ("Чат работает на
    # другом сервере", 25.11: the owner's picture in a new employee's private chat). Set when empty.
    if machine and "telegramFileHostId" in values and not values.get("telegramFileHostId"):
        bb("plugin", "config", "telegram-projects", "set", "telegramFileHostId", machine)
    # Д8: approved people may request access to an employee's private chat out of the box (С62).
    if kind == "employee" and "employeePrivateRequests" in values and values.get("employeePrivateRequests") is not True:
        bb("plugin", "config", "telegram-projects", "set", "employeePrivateRequests", "true")
    # С135: an employee whose folder lies inside the organization's copy: new bridge threads open in that folder, not in
    # a worktree of the repository's root (where its rules and skills are not seen). A bridge without the setting: as before.
    if in_copy and "newThreadsInCheckout" in values and values.get("newThreadsInCheckout") is not True:
        bb("plugin", "config", "telegram-projects", "set", "newThreadsInCheckout", "true")
    # Voice of the bridge goes through the server's speech service when it is installed (a path that no longer
    # exists, e.g. a retired local recognizer, is replaced; a working custom router stays).
    router = VOICE_ROUTER
    current = values.get("voiceRouterPath") or ""
    if router.exists() and current != str(router) and (not current or not Path(current).exists()):
        bb("plugin", "config", "telegram-projects", "set", "voiceRouterPath", str(router))


def configure_agent_bots(description, employee_name, employee=None, clone=None):
    """Д8: populate the bridge's `agentBots` from the organization's employee registry, keeping any manually added IDs."""
    ids = organization.agent_bot_ids(description, employee_name, employee, clone)
    if not ids:
        return
    values = bb("plugin", "config", "telegram-projects")
    values = values.get("values", values)
    if "agentBots" not in values:
        return
    existing = [x for x in re.split(r"[\s,]+", str(values.get("agentBots") or "").strip()) if x.isdigit() and int(x) > 0]
    merged = list(existing)
    for bid in ids:
        if bid not in merged:
            merged.append(bid)
    wanted = ",".join(merged)
    if wanted != str(values.get("agentBots") or "").strip():
        bb("plugin", "config", "telegram-projects", "set", "agentBots", wanted)


def configure_ranks(description, name, employee, clone, root, data_dir, home=None):
    """С185: the seniors and the juniors among the colleague agents, for the bridge; empty lists are written too. Last of all:
    only where the guard that leaves deletions and accesses to a person already stands in every folder with conversations of guests.
    Returns a line, or None (an older bridge)."""
    import acceptance
    values = bb("plugin", "config", "telegram-projects")
    values = values.get("values", values)
    if not {"seniorAgents", "juniorAgents"} <= set(values):
        return None
    try:
        behind = acceptance.guards_behind(root, data_dir, home or Path.home())
    except Exception as error:   # not seen is not the same as in order
        behind = [f"not checked ({type(error).__name__})"]
    seniors, juniors, notes = ([], [], []) if behind else organization.agent_ranks(description, name, employee, clone)
    for key, ids in (("seniorAgents", seniors), ("juniorAgents", juniors)):
        if re.findall(r"\d+", str(values.get(key) or "")) != ids:
            bb("plugin", "config", "telegram-projects", "set", key, ",".join(ids))
    if behind:
        return ("Agents' ranks: not written — the conversation guard of this version does not stand everywhere yet: " + ", ".join(behind)[:400]
                + ". `bb plugin reload personal-assistant` renews the copies; then run setup again.")
    return f"Agents' ranks: {len(seniors)} senior, {len(juniors)} junior." + (" No rank: " + "; ".join(notes) + "." if notes else "")


def configure_image_gen(kind, machine, plugins=None):
    """Д6: on an employee server with image-gen installed, configure this machine as executor when workerHosts is empty."""
    if kind != "employee" or not machine:
        return
    if plugins is not None:
        plugin = plugins.get("image-gen")
        if not plugin or not plugin.get("enabled", True):
            return
    try:
        cfg = bb("plugin", "config", "image-gen")
    except Exception:
        return
    values = cfg.get("values", cfg)
    if "workerHosts" not in values:
        return
    current = str(values.get("workerHosts") or "").strip()
    if current in ("", "[]"):
        bb("plugin", "config", "image-gen", "set", "workerHosts", json.dumps([machine]))


EMPLOYEE_IDLE_SESSION_MINUTES = 10


def files_readiness(values, machine):
    """One line: are files in the owner's private chat accepted (the inbox folder and the files' machine are set)."""
    if not values.get("telegramInboxRoot"):
        return "Files in chats: not accepted — the bridge has no telegramInboxRoot."
    host = values.get("telegramFileHostId")
    if "telegramFileHostId" in values and not host:
        return "Files in chats: not accepted — telegramFileHostId is empty; rerun setup."
    if host and machine and host != machine:
        return f"Files in chats: go to machine {host}, not to this installation's {machine} — check telegramFileHostId."
    return "Files in chats: accepted."


def configure_idle_sessions(kind):
    """An employee's idle model sessions are released after 10 minutes, not BB's 30: every live session keeps its MCP
    servers (Google ~300 MB each), and a test run once filled a 12 GB server (25.11). Only BB's default is replaced."""
    if kind != "employee":
        return
    settings = bb("settings", "show")
    general = settings.get("generalSettings", settings)
    if general.get("idleProviderSessionTimeoutMinutes") == 30:
        bb("settings", "general", "idleProviderSessionTimeoutMinutes", str(EMPLOYEE_IDLE_SESSION_MINUTES))


def configure_time_zone(description, employee):
    """The bridge's time zone is written explicitly: an empty one makes «today» (С103) Moscow while the rest of the
    bridge uses the server's zone. The description's zone wins; otherwise Europe/Moscow. A set value is kept."""
    values = bb("plugin", "config", "telegram-projects")
    values = values.get("values", values)
    if "timeZone" not in values or str(values.get("timeZone") or "").strip():
        return
    zone = (employee or {}).get("timezone") or (description or {}).get("timezone") or "Europe/Moscow"
    bb("plugin", "config", "telegram-projects", "set", "timeZone", zone)


def positive_id(text):
    if not re.fullmatch(r"[1-9]\d{0,18}", text):
        raise argparse.ArgumentTypeError("a Telegram ID is a positive number")
    return int(text)


FIRST_TO_SEND = "Owner: WHOEVER SENDS THE PAIRING CODE FIRST becomes the owner of this bot"


def configure_owner(name, tid, status, run=subprocess.run, first_by=None, described=False):
    """С180: the bridge is told who the owner is before it gives a pairing code: the code is good for this person only.
    «Whoever sends the code first» is never chosen here: only by the word of a person named in the command, and the
    report says so. A paired bot stays with its owner. Returns one line or None."""
    paired = bool(status.get("owner"))
    first_by = (first_by or "").strip()
    if "ownerPairing" not in status:
        return None if paired else ("Owner: this bridge gives the bot to whoever sends the pairing code first — update the bridge "
                                    "to 0.9.123 or later before pairing.")
    if first_by and not paired and (known := first_to_send_refused(tid, status)):
        return f"Owner: not changed. {known}"
    if tid is None and first_by and not paired:
        done = run(["bb", "telegram-projects", "expect-owner", "--first-to-send"], text=True, capture_output=True)
        if done.returncode == 0:
            return f"{FIRST_TO_SEND}: chosen explicitly, by the word of {first_by}."
        return f"Owner: not set ({(done.stderr or done.stdout or '').strip()[-160:]})."
    if tid is None:
        if not paired and (status.get("ownerExpected") or {}).get("mode") == "first":
            return f"{FIRST_TO_SEND}: this was chosen earlier. With the owner's Telegram ID the code is good for the owner only."
        if paired and described:
            return ("Owner: the bot is paired, but the description does not say whose Telegram ID it is, there is nothing to compare with. "
                    "Add the passport's `owner` and this name in organization.yml `people` with `telegram: <id>`.")
        if paired or status.get("ownerExpected"):
            return None
        return ("Owner: the Telegram ID is not known, the bridge gives no pairing code until it is. An employee: the passport's "
                "`owner` and this name in organization.yml `people` with `telegram: <id>`; an assistant: --owner-telegram-id. Then run setup again.")
    who = name or "the owner"
    command = ["bb", "telegram-projects", "expect-owner", "--id", str(tid), "--name", who]
    done = run(command, text=True, capture_output=True)
    if done.returncode == 0:
        return None if paired else f"Owner: the pairing code is good for {who} only."
    if done.returncode == 1:
        return f"Owner: not changed from here. In a terminal of the server: {shlex.join(command)}"
    if done.returncode == 3:
        return f"Owner: the bot is paired with another person, not {who}. Nothing is changed: the present owner or the server's administrator decides."
    if done.returncode == 4:
        return f"Owner: the employee's profile in the bridge names another person, not {who}. Nothing is changed: make the two agree."
    return f"Owner: not set ({(done.stderr or done.stdout or '').strip()[-160:]})."


def first_to_send_refused(tid, status):
    """Why «whoever sends the code first» cannot be chosen: the owner is known, here or to the bridge. None when it can."""
    if tid is not None:
        return "The owner's Telegram ID is known: --owner-first-to-send-by is not needed. Leave one of the two."
    if ((status or {}).get("ownerExpected") or {}).get("mode") == "id":
        return "The bridge already waits for the owner by Telegram ID: --owner-first-to-send-by does not replace it."
    return None


def check_owner_arguments(args, description, employee):
    """What the command says about the owner is refused before anything is installed, never left out in silence.
    A bridge that is not there yet knows nobody."""
    if description and args.owner_telegram_id is not None and organization.owner_person(description, employee)[1] != args.owner_telegram_id:
        raise SystemExit("--owner-telegram-id: this agent's owner comes from the organization's description, and this ID is not the one there. "
                         "Put it there (the passport's `owner` and this name in organization.yml `people` with `telegram: <id>`) or leave "
                         "the parameter out. Nothing is installed or changed.")
    if not (args.owner_first_to_send_by or "").strip():
        if args.owner_first_to_send_by is not None:
            raise SystemExit("--owner-first-to-send-by: name the person who has decided so.")
        return
    tid = organization.owner_person(description, employee)[1] if description else args.owner_telegram_id
    asked = subprocess.run(["bb", "plugin", "rpc", "call", "telegram-projects", "status", "--json"], text=True, capture_output=True) if tid is None else None
    try:
        status = json.loads(asked.stdout) if asked and asked.returncode == 0 else {}
    except ValueError:
        status = {}
    refused = first_to_send_refused(tid, status if isinstance(status, dict) else {})
    if refused:
        raise SystemExit(refused + " Nothing is installed or changed.")


def owner_of(args, description, employee, status):
    """The owner's name and ID: from the organization, or for an assistant without one — the parameter or a question."""
    if description:
        return organization.owner_person(description, employee)
    tid = args.owner_telegram_id
    if tid is None and not status.get("owner") and not status.get("ownerExpected") and "ownerPairing" in status and not args.yes \
            and not args.owner_first_to_send_by and sys.stdin.isatty():
        said = input("Ваш числовой Telegram ID (покажет бот @userinfobot; Enter – позже): " if args.language == "ru" else
                     "Your numeric Telegram ID (the bot @userinfobot shows it; Enter — later): ").strip()
        tid = int(said) if said.isdigit() and int(said) > 0 else None
    return args.owner_name or ("владелец" if args.language == "ru" else None), tid


def another_coordinator(configured, expected):
    """True when the settings name a coordinator of another project. In the same project the bridge knows which thread leads
    the owner's private chat: after «/new» there it is a new one, and a repeated installation follows it (С141)."""
    if configured.get("projectId"):
        return configured["projectId"] != expected["projectId"]
    return bool(configured.get("threadId")) and configured["threadId"] != expected["threadId"]


def configure_owner_chat(project_id, status, run=subprocess.run):
    """С102: the owner's private chat is bound to the employee's project by the installer, never by «/project» in the
    chat. The bridge binds it itself when the owner pairs the bot (employeeProject); a bot already paired is bound now.
    Returns one readiness line."""
    values = bb("plugin", "config", "telegram-projects")
    values = values.get("values", values)
    if "employeeProject" in values and values.get("employeeProject") != project_id:
        bb("plugin", "config", "telegram-projects", "set", "employeeProject", project_id)
    own = [b for b in status.get("chatBindings", []) if b.get("topicId") == 0]
    if not status.get("owner"):
        return f"Owner chat: binds itself to project {project_id} when the owner pairs the bot."
    if not own:
        done = run(["bb", "telegram-projects", "bind-owner-chat", "--project", project_id],
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if done.returncode:
            return f"Owner chat: not bound ({(done.stderr or done.stdout).strip()[-160:]}) — check the bridge."
        return f"Owner chat: bound to project {project_id}; the owner's first message starts the conversation."
    if own[0].get("projectId") != project_id:
        return f"Owner chat: bound to another project ({own[0].get('projectId')}) — left as it is."
    return ("Owner chat: bound, the agent answers in it." if own[0].get("threadId")
            else "Owner chat: bound; the owner's first message starts the conversation.")


DAILY_CASES = "bb personal-assistant case check --daily"


def configure_daily_cases(project_id, call=None):
    """С162: one daily check of the cases and of what the programs brought, set as a program: it wakes the owner's
    conversation only when there is something to go through. A schedule somebody set for it already is left as it is.
    Returns one readiness line."""
    import acceptance
    call = call or bb
    found = call("automation", "list", "--project", project_id)
    found = found if isinstance(found, list) else found.get("automations", [])
    texts = [(a, acceptance.task_text(a)) for a in found]
    ours = next((a for a, text in texts if "case check --daily" in text), None)
    if ours:
        return "Daily check of cases: set." if ours.get("enabled") else "Daily check of cases: set and paused — left as it is."
    if any(a.get("enabled") and "case check --all" in text for a, text in texts):
        return "Daily check of cases: an agent's schedule does it with a turn every day — replace it: pause it and run this step again."
    values = call("plugin", "config", "telegram-projects")
    zone = str(values.get("values", values).get("timeZone") or "").strip() or "Europe/Moscow"
    call("automation", "create", "--project", project_id, "--name", "Ежедневная сверка дел и результатов программ",
         "--cron", "0 10 * * *", "--timezone", zone, "--script", DAILY_CASES, "--interpreter", "bash")
    return "Daily check of cases: set, every day at 10:00; no turn on a day without work and overdue cases."


# An older bridge tells the person «ask again» and closes the message: the carried-on turn's answer would not reach a group or
# a private chat, and the person, having asked again, would get the work done twice.
LIMIT_WAIT_BRIDGE = (0, 9, 119)
LIMIT_WAIT_USUAL = "6 hours"


def limit_wait_refusal(call=None):
    """Why the longer wait must not be set here, or an empty line."""
    return bridge_refusal(LIMIT_WAIT_BRIDGE, call)


def bridge_refusal(least, call=None):
    """Why the bridge here does not do for what needs `least`, or an empty line."""
    try:
        bridge = next((p for p in (call or bb)("plugin", "list")["plugins"] if p["id"] == "telegram-projects"), {})
    except Exception as error:
        return f"the bridge is not known ({type(error).__name__})"
    version = bridge.get("version") or ""
    if stable_version(version) < least:
        return f"first the bridge {'.'.join(map(str, least))} or newer (here {version or 'none'})"
    return "" if bridge.get("status") == "running" else f"the bridge {version} does not run ({bridge.get('status') or 'no answer'})"


def limit_wait_off(call=None):
    """Before the bridge goes back below 0.9.119: BB's own wait, as it was."""
    call = call or bb
    values = call("plugin", "config", "provider-retry")
    if values.get("values", values).get("maximumWait") == "No limit":
        call("plugin", "config", "provider-retry", "set", "maximumWait", LIMIT_WAIT_USUAL)
    return f"Turns broken by the model's limit: BB waits {LIMIT_WAIT_USUAL} at most, as before."


def configure_limit_wait(call=None):
    """С158: BB repeats a turn broken by the model's limit when the limit opens, but by default only if that is within six
    hours; a weekly limit stays closed for days. An employee's BB waits as long as it takes, the plugin lets the repeats
    go one by one. Only for an employee: an assistant shares BB with the owner's own threads. Returns one line."""
    call = call or bb
    refusal = limit_wait_refusal(call)
    if refusal:
        return f"Turns broken by the model's limit: not carried on — {refusal}, then python3 setup.py limit-wait."
    values = call("plugin", "config", "provider-retry")
    now = values.get("values", values).get("maximumWait")
    if now is None:
        return "Turns broken by the model's limit: this BB has no automatic retry — they are not carried on."
    if now != "No limit":
        call("plugin", "config", "provider-retry", "set", "maximumWait", "No limit")
    return "Turns broken by the model's limit: carried on when it opens" + ("." if now == "No limit" else f" (BB waited {now} at most).")


def configure_curators(description, employee):
    """С94: the employee's curators (passport) lead its topics with the owner — the bridge's `curators`."""
    ids, missing = organization.curator_ids(description, employee)
    for name in missing:
        print(f"Curator {name}: no Telegram ID in organization.yml people — add it so the bridge knows them.", flush=True)
    values = bb("plugin", "config", "telegram-projects")
    values = values.get("values", values)
    if "curators" in values and ids and values.get("curators") != ",".join(ids):
        bb("plugin", "config", "telegram-projects", "set", "curators", ",".join(ids))
    # Leads shared chats by default (passport leads_chats): only when the passport says it; otherwise the bridge's auto.
    lead = employee.get("leads_chats")
    if isinstance(lead, bool) and "leadsChatsByDefault" in values and values.get("leadsChatsByDefault") != ("yes" if lead else "no"):
        bb("plugin", "config", "telegram-projects", "set", "leadsChatsByDefault", "yes" if lead else "no")


def configure_presentation(folder):
    """С113: how the employee introduces itself in a new group — the texts intro-work.md / intro-general.md and the
    «Что я умею» PDF what-i-can.pdf in <employee folder>/presentation. The bridge reads them when it introduces itself;
    without them the agent says it in its own words. Written once, only into a bridge that has the setting."""
    values = bb("plugin", "config", "telegram-projects")
    values = values.get("values", values)
    if "presentationDir" in values and not str(values.get("presentationDir") or "").strip():
        bb("plugin", "config", "telegram-projects", "set", "presentationDir", str(Path(folder) / "presentation"))


def configure_capabilities(folder, employee, decisions):
    """С136: what the agent can do — the installed modules' abilities and its own capabilities.yml — into its
    presentation folder (capabilities.json and the «Что я умею» PDF), from which the bridge assembles its introduction."""
    lines, problems = capabilities.collect(REGISTRY, decisions, folder, organization.load_yaml)
    for problem in problems:
        print(f"Возможности агента: {problem}", flush=True)
    name, about = capabilities.heading(folder, employee, organization.load_yaml)
    print(capabilities.write(Path(folder) / "presentation", name, about, lines), flush=True)


def avatar_file(folder, employee):
    """The bot's picture from the employee's folder: the passport's `avatar`, else avatar.png / avatar.jpg."""
    names = [employee.get("avatar")] if (employee or {}).get("avatar") else ["avatar.png", "avatar.jpg"]
    for name in names:
        path = Path(folder) / str(name)
        if path.is_file():
            return path
    return None


def telegram_call(api, token, method, fields=None, files=None):
    """One Bot API call; multipart when a file is sent. The token never leaves this function."""
    url = f"{api}/bot{token}/{method}"
    if files:
        boundary = uuid.uuid4().hex
        body = b""
        for name, value in (fields or {}).items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").encode()
        for name, (filename, data) in files.items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
                     "Content-Type: image/jpeg\r\n\r\n").encode() + data + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        request = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        query = "&".join(f"{k}={v}" for k, v in (fields or {}).items())
        request = urllib.request.Request(url + (f"?{query}" if query else ""))
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read())
    except Exception as error:  # noqa: BLE001 — a readiness line, not a crash of the installer
        body = getattr(error, "read", lambda: b"")()
        try:
            return json.loads(body)
        except Exception:  # noqa: BLE001
            return {"ok": False, "description": type(error).__name__}


def as_jpeg(path, run=subprocess.run):
    """Telegram takes a static profile photo as JPG: PNG and others go through ffmpeg when it is there."""
    if path.suffix.lower() in (".jpg", ".jpeg"):
        return path.read_bytes()
    if not shutil.which("ffmpeg"):
        return None
    done = run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-q:v", "2", "-f", "mjpeg", "-"],
               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return done.stdout if done.returncode == 0 and done.stdout else None


def configure_avatar(folder, employee, data_dir, values, call=telegram_call, run=subprocess.run):
    """The bot's profile photo from the employee's passport picture (setMyProfilePhoto, Bot API 9.4+/local 10.5).
    Set when the picture changed since the last setup or the bot has none; only this method — removeMyProfilePhoto is
    never called. Returns one readiness line, or None when the passport has no picture."""
    picture = avatar_file(folder, employee)
    if picture is None:
        return None
    secret = Path(data_dir) / "plugins" / "telegram-projects" / "secrets" / "botToken"
    token = secret.read_text().strip() if secret.is_file() else ""
    if not token:
        return f"Avatar: {picture.name} waits for the bot — rerun setup after the bot is connected."
    api = str(values.get("telegramApiRoot") or "https://api.telegram.org").rstrip("/")
    digest = hashlib.sha256(picture.read_bytes()).hexdigest()
    marker = Path(data_dir) / "personal-assistant-avatar.sha256"
    me = call(api, token, "getMe").get("result") or {}
    photos = call(api, token, "getUserProfilePhotos", {"user_id": me.get("id"), "limit": 1}).get("result") or {}
    if marker.is_file() and marker.read_text().strip() == digest and photos.get("total_count"):
        return f"Avatar: set from {picture.name}."
    data = as_jpeg(picture, run)
    if data is None:
        return f"Avatar: {picture.name} is not JPG and ffmpeg is missing — install ffmpeg and rerun setup."
    done = call(api, token, "setMyProfilePhoto", {"photo": json.dumps({"type": "static", "photo": "attach://p"})},
                {"p": ("avatar.jpg", data)})
    if not done.get("ok"):
        return f"Avatar: not set ({done.get('description', 'no answer')}) — check the Bot API server version."
    photos = call(api, token, "getUserProfilePhotos", {"user_id": me.get("id"), "limit": 1}).get("result") or {}
    if not photos.get("total_count"):
        return "Avatar: sent, but the bot shows no photo — check it in Telegram."
    marker.write_text(digest)
    return f"Avatar: set from {picture.name}."


def configure_access(description, owner, working=False):
    """The organization's people (organization.yml `people`, curators among them) are approved in the bridge of a new
    employee: they may give it tasks in groups and its groups stay theirs (25.11: the curator was missing, a group of
    the curator became a guest one). People already approved stay; the owner is not listed. Returns one line.

    A working installation (its private chat was bound by an earlier run): the list is the owner's, an update neither
    opens nor closes access; what differs from the description is only named."""
    people = (description or {}).get("people") or {}
    wanted = []
    for name, value in people.items():
        tid = value.get("telegram") if isinstance(value, dict) else None
        if isinstance(tid, int) and tid > 0 and tid != owner:
            wanted.append({"id": tid, "name": str(name)[:64]})
    if not wanted:
        return "Access: organization.yml names no people with a Telegram ID — the curator cannot give tasks yet."
    current = bb("plugin", "rpc", "call", "telegram-projects", "rightsAccess") or []
    known = {p.get("id") for p in current}
    added = [p for p in wanted if p["id"] not in known]
    if working:
        described = {p["id"] for p in wanted}
        extra = [str(p.get("name") or p.get("id")) for p in current if p.get("id") not in described and p.get("id") != owner]
        differs = [text for text in (
            "described, without access — " + ", ".join(p["name"] for p in added) if added else "",
            "with access, not described — " + ", ".join(extra) if extra else "") if text]
        return "Access: unchanged by the update" + ("; differs from organization.yml: " + "; ".join(differs)
                                                    + ". The owner decides, in the bridge's access list." if differs else ".")
    if added:
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"people": current + added}, f, ensure_ascii=False)
        try:
            bb("plugin", "rpc", "call", "telegram-projects", "rightsAccessSet", "--input-file", f.name)
        finally:
            os.unlink(f.name)
    return "Access: organization people approved — " + ", ".join(p["name"] for p in wanted) + "."


def acceptance_main(argv):
    """С114: acceptance by deed, the checks without a person; the result in local/acceptance.json."""
    import acceptance
    parser = argparse.ArgumentParser(prog="setup.py acceptance")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = args.workspace.expanduser().resolve()
    rows = acceptance.collect(root, bb, Path.home(), tools.bb_data_dir(bb))
    acceptance.save(root, rows)
    if args.json:
        print(json.dumps({"rows": rows, "summary": acceptance.summary(rows), "dropped": acceptance.dropped(root)}, ensure_ascii=False, indent=2))
    else:
        print(acceptance.render(rows))
    return 0 if all(r["state"] != acceptance.FAIL for r in rows) else 1


def remember_agent(project_id, provider, model, say=str):
    """BB remembers the agent and model of the last start in a project; a short check sets both."""
    args = ["thread", "spawn", "--project", project_id, "--title", "Setup: agent check",
            "--prompt", "Setup check. Reply with one line: the agent and model you run on. Do not use tools."]
    if provider:
        args += ["--provider", provider]
    if model:
        args += ["--model", model]
    thread = bb(*args)
    print(say(f"Agent check started in thread {thread.get('id') or thread.get('thread', {}).get('id')}."), flush=True)


def same_guard(command, root, target, data_dir):
    """The account's entry is the guard of the same employee's other copy and does for this copy all that its own would: the
    same release and settings, the same BB, this folder is a project there, and Codex runs it. Any doubt is "no": two entries do no harm."""
    if not (command.startswith("python3 /") and command.endswith("/.bb/hooks/" + GUARD.name)):
        return False
    other = Path(command[len("python3 "):])
    home = other.parents[2]
    try:
        if home.resolve() == root.resolve() or home.name != root.name or other.read_bytes() != target.read_bytes():
            return False
        settings = [json.loads(copy.with_name("guest-thread-guard.json").read_text(encoding="utf-8")) for copy in (other, target)]
        if settings[0] != settings[1] or settings[0]["dataDir"] != str(data_dir):
            return False
        with contextlib.closing(sqlite3.connect(f"file:{Path(data_dir) / 'bb.db'}?mode=ro", uri=True, timeout=10)) as db:
            folders = [Path(path).resolve() for (path,) in db.execute("select path from project_sources where path is not null")]
        if root.resolve() not in folders:
            return False
        checker = Path(__file__).resolve().parent / "hooks" / "approve-guest-guard.py"
        return subprocess.run([sys.executable, str(checker), "--check", str(home)], capture_output=True, timeout=60).returncode == 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError):
        return False


def install_guest_guard(package, root, data_dir, private=None, user_level=False, home=None, channel=False, owner_only=False):
    """Guest thread guard for Codex and Claude Code: threads with groups and other people keep
    every tool but do not manage BB. Codex runs a new or changed hook only after the owner allows it."""
    if user_level:
        homes.spare_account(root, home)
    target = root / ".bb" / "hooks" / GUARD.name
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (package / GUARD).read_bytes()
    if not target.exists() or target.read_bytes() != source:
        # Whole or not at all: the agents let every call through while the file is only half there.
        fresh = target.with_name(f".{target.name}.{os.getpid()}.new")
        fresh.write_bytes(source)
        fresh.chmod(0o755)
        os.replace(fresh, target)
    # Agents start hooks without BB variables: the hook finds BB's data here.
    # Keep settings set by hand (guestSchedules, etc.) next to the installation paths.
    settings = target.with_name("guest-thread-guard.json")
    try:
        current = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    except ValueError:
        raise SystemExit(f"{settings} is not valid JSON; fix or remove it, then run setup again.")
    if not isinstance(current, dict):
        raise SystemExit(f"{settings} must hold a JSON object; fix or remove it, then run setup again.")
    wanted = {**current, "dataDir": str(data_dir)}
    # Use the same socket override as the plugin; persist it for hooks started without this environment.
    socket = os.environ.get("VALLIS_TG_SOCKET")
    if socket and os.path.isabs(socket):
        wanted["telegramSocket"] = socket
    if owner_only:   # С188: a new assistant; a later run that finds no record does not take it back
        wanted["ownerOnly"] = True
    if private:  # С76: the owner's folder, closed to conversations that live in their own folders
        folder, allow = private
        # For another channel under names of its own: a group in Telegram may work in a folder of its choice, as before.
        names = ("channelPrivateRoot", "channelPrivateAllow") if channel else ("privateRoot", "privateAllow")
        if channel:   # the agent's connections are used by the agent, not read by a conversation
            allow = [a for a in allow if Path(a).name not in (".mcp.json", "config.toml")]
        wanted.update(zip(names, (str(folder), [str(a) for a in allow])))
    if wanted != current or not settings.exists():
        settings.write_text(json.dumps(wanted, ensure_ascii=False) + "\n", encoding="utf-8")
    command = f"python3 {target}"
    entry = {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": 30}]}
    configs = [root / ".codex" / "hooks.json", root / ".claude" / "settings.json"]
    if user_level:  # conversations in their own folders are outside the workspace: the account's settings reach them
        home = homes.account_home(home)
        codex_home = homes.codex_home(home)
        configs += [codex_home / "hooks.json", home / ".claude" / "settings.json"]
    for config in configs:
        if config.is_symlink():
            raise SystemExit(f"Review the linked {config} before setup.")
        config.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
        hooks = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
        standing = [str(h.get("command")) for group in hooks if group.get("matcher") in (None, "", "*") for h in group.get("hooks", [])]
        if config in configs[2:] and any(same_guard(one, root, target, data_dir) for one in standing):
            continue   # the account is already guarded by this employee's other copy: a second entry checks every call twice
        if not any(h.get("command") == command for group in hooks for h in group.get("hooks", [])):
            hooks.append(entry)
            write_settings(config, data)
            target.with_name(GUARD_SINCE).write_text(str(int(time.time() * 1000)))
    return target


TELEGRAM_HOST_STEP = Path(__file__).resolve().parent / "deploy/telegram-integration/install.py"


VALLIS_GUEST_MCP = "vallis_guest_platform"
VALLIS_POLICY_BEGIN = "# BEGIN Vallis guest MCP approval (managed by setup.py)"
VALLIS_POLICY_END = "# END Vallis guest MCP approval"
# An explicit list, never a server default. New tools require a separate policy change.
VALLIS_GUEST_TOOLS = (
    "tg_account_connect", "tg_account_status", "tg_account_permissions", "tg_account_read",
    "tg_account_download", "tg_account_send", "tg_account_disconnect",
)
# Codex requires a transport even at bootstrap. BB replaces the URL and attaches its thread header
# only in the guest session. A port-zero placeholder cannot connect to a listening TCP service.
VALLIS_PLACEHOLDER = "http://127.0.0.1:0/vallis-guest-requires-bb"


def codex_vallis_policy(path, *, remove=False):
    """Edit only our marked account-config block. Never adopt another server of the same name."""
    import tomllib

    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("review the Codex account configuration path")
    original = path.read_bytes() if path.exists() else b""
    text = original.decode("utf-8")
    all_settings = tomllib.loads(text)
    start, end = rf"^{re.escape(VALLIS_POLICY_BEGIN)}\r?$", rf"^{re.escape(VALLIS_POLICY_END)}\r?$"
    begin, finish = list(re.finditer(start, text, re.M)), list(re.finditer(end, text, re.M))
    if len(begin) != len(finish) or len(begin) > 1 or (begin and begin[0].end() >= finish[0].start()):
        raise ValueError("review the Vallis guest MCP policy markers")
    newline = "\r\n" if "\r\n" in text else "\n"
    def block(tools):
        lines = [VALLIS_POLICY_BEGIN, f"[mcp_servers.{VALLIS_GUEST_MCP}]",
                 f'url = "{VALLIS_PLACEHOLDER}"']
        for name in tools:
            lines += [f"[mcp_servers.{VALLIS_GUEST_MCP}.tools.{name}]", 'approval_mode = "approve"']
        return newline.join([*lines, VALLIS_POLICY_END, ""])
    if begin:
        left, right = begin[0].start(), finish[0].end()
        right += int(text[right:right + 1] == "\n")
        old = all_settings.get("mcp_servers", {}).get(VALLIS_GUEST_MCP, {})
        old_tools = old.get("tools", {})
        if text[left:right] != block(old_tools) or not set(old_tools) <= set(VALLIS_GUEST_TOOLS):
            raise ValueError("review the edited Vallis guest MCP policy block")
        rest = text[:left] + text[right:]
    else:
        left, right, rest = len(text), len(text), text
    unchanged = tomllib.loads(rest)
    if VALLIS_GUEST_MCP in unchanged.get("mcp_servers", {}):
        raise ValueError("the reserved Vallis guest MCP name is already in the Codex configuration")
    if remove:
        updated = rest
    elif begin:
        updated = text[:left] + block(VALLIS_GUEST_TOOLS) + text[right:]
    else:
        updated = text + (newline if text and not text.endswith("\n") else "") + block(VALLIS_GUEST_TOOLS)
    checked = tomllib.loads(updated)
    if not remove:
        del checked["mcp_servers"][VALLIS_GUEST_MCP]
        if "mcp_servers" not in unchanged and not checked["mcp_servers"]:
            del checked["mcp_servers"]
    if checked != unchanged:
        raise ValueError("the Vallis guest MCP policy would change other Codex settings")
    return _replace_codex_config(path, original, updated)


def _replace_codex_config(path, original, updated):
    """Write the account's Codex config atomically, only if nobody changed it meanwhile."""
    if updated.encode("utf-8") == original:
        return False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".vallis-codex-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(updated.encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        if path.is_symlink() or (path.read_bytes() if path.exists() else b"") != original:
            raise ValueError("Codex settings changed during setup; rerun the installer")
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return True


def configure_codex_vallis(*, remove=False, workspace=None):
    if sys.version_info < (3, 11):
        return "No change: editing the Vallis guest MCP policy needs Python 3.11 or later."
    import tomllib

    home = homes.codex_home()
    if not remove:
        version = subprocess.run(["bb", "--version"], check=True, capture_output=True, text=True).stdout.strip()
        if stable_version(version) < (0, 52, 0):
            return "No change: Vallis guest MCP needs BB 0.52.0 or later."
        version = subprocess.run(["codex", "--version"], check=True, capture_output=True, text=True).stdout.strip()
        if stable_version(version.removeprefix("codex-cli ")) < (0, 170, 0):
            return "No change: Vallis guest MCP policy needs Codex CLI 0.170.0 or later."
        # Do not silently layer the policy over an owner-selected workspace server.
        project_config = workspace / ".codex/config.toml" if workspace else None
        if project_config and project_config.is_file() and VALLIS_GUEST_MCP in tomllib.loads(
                project_config.read_text(encoding="utf-8")).get("mcp_servers", {}):
            raise ValueError("the workspace overrides the reserved Vallis guest MCP name")
    changed = codex_vallis_policy(home / "config.toml", remove=remove)
    return ("Vallis guest MCP policy removed." if remove else "Vallis guest MCP policy installed.") if changed else "Vallis guest MCP policy unchanged."


# С139: Codex signed in with ChatGPT gets the account's apps through its built-in `codex_apps` server: scheduled
# tasks («automations» run in ChatGPT's cloud, past the server and Telegram), the ChatGPT account's Gmail, Calendar,
# Drive and contacts, a remote terminal, a browser, site publishing. Nothing of it goes through the platform, its guest
# guard or its credentials, so the installer turns the apps off: `[features] apps = false` (checked on Codex 0.179 —
# the model sees no codex_apps tools; per-app `[apps.<id>]` ids are not the names the model sees). Schedules go only
# through `bb automation`.
CODEX_APPS_MARK = "# Vallis: ChatGPT apps off, schedules only via bb automation (managed by setup.py)"


def codex_apps_off(path, *, remove=False):
    """Set `features.apps = false` with one marked line; never touch a value someone else wrote."""
    import tomllib

    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("review the Codex account configuration path")
    original = path.read_bytes() if path.exists() else b""
    text = original.decode("utf-8")
    before = tomllib.loads(text)
    newline = "\r\n" if "\r\n" in text else "\n"
    line = f"apps = false  {CODEX_APPS_MARK}"
    ours = list(re.finditer(rf"^{re.escape(line)}\r?(\n|$)", text, re.M))
    if len(ours) > 1 or text.count(CODEX_APPS_MARK) != len(ours):
        raise ValueError("review the installer's features.apps line in the Codex config")
    features = before.get("features", {})
    if not isinstance(features, dict):
        raise ValueError("review the Codex [features] setting")
    if ours:
        if not remove:
            return False
        updated = text[:ours[0].start()] + text[ours[0].end():]
        expected = {**before, "features": {k: v for k, v in features.items() if k != "apps"}}
    else:
        if remove or features.get("apps") is False:
            return False
        if "apps" in features:
            raise ValueError("features.apps = true is set by hand in the Codex config; the installer does not override it")
        header = list(re.finditer(r"^\[features\][ \t]*(#[^\r\n]*)?(?=\r?$)", text, re.M))
        if "features" in before and len(header) != 1:
            raise ValueError("review the Codex [features] setting")
        if header:
            end = header[0].end()
            at = end + len(newline) if text[end:].startswith(newline) else end
            updated = text[:at] + ("" if at > end else newline) + line + newline + text[at:]
        else:
            updated = (text + (newline if text and not text.endswith("\n") else "")
                       + f"[features]{newline}{line}{newline}")
        expected = {**before, "features": {**features, "apps": False}}
    if tomllib.loads(updated) != expected:
        raise ValueError("changing features.apps would change other Codex settings")
    return _replace_codex_config(path, original, updated)


def configure_codex_apps(*, remove=False):
    if sys.version_info < (3, 11):
        return "No change: editing the Codex settings needs Python 3.11 or later."
    home = homes.codex_home()
    if not remove and not shutil.which("codex") and not (home / "config.toml").exists():
        return "No change: Codex is not installed for this account."
    changed = codex_apps_off(home / "config.toml", remove=remove)
    if remove:
        return "Codex ChatGPT apps setting removed." if changed else "Codex ChatGPT apps setting unchanged."
    return ("Codex ChatGPT apps turned off (schedules only via bb automation)." if changed
            else "Codex ChatGPT apps already off.")


def telegram_host_setup(*args, elevate=False):
    # Keep BB, its managed files and its plugins under the BB user, not under sudo.
    command = ["/usr/bin/python3", "-I", str(TELEGRAM_HOST_STEP), *args]
    if elevate and os.geteuid() != 0:
        command = ["/usr/bin/sudo", "--", *command]
    try:
        subprocess.run(command, check=True)
    except FileNotFoundError as error:
        raise SystemExit("The Telegram host step requires Linux and administrator privileges. "
                         "See docs/install.md for the separate root command.") from error


def apply_egress(setting, home=None):
    """С132: organization.yml / employee.yml `egress` into the account's setting; false removes it, absent keeps it."""
    home = homes.account_home(home)
    if setting is None:
        return []
    if setting is False:
        if egress.remove(home):
            print("Network exit by country: off (egress: false in the organization's description).")
        return []
    try:
        clean = egress.write(home, setting)
    except ValueError as error:
        return [f"egress: {error}; the setting was not changed"]
    print("Network exit by country: " + " ".join(egress.describe(clean, check=lambda _: (None, "set"))))
    return []


def main():
    from updates import installation_lock
    if sys.argv[1:2] in (["acceptance"], ["completeness"], ["questions"]) or sys.argv[1:3] in (["tools", "status"], ["update-copy", "list"]) \
            or {"-h", "--help"} & set(sys.argv[1:]):
        return _main()   # they only look
    with installation_lock.installer():   # the update executor waits for the installer, and the installer for it
        return _main()


def _main():
    if sys.argv[1:2] == ["codex-vallis-policy"]:
        parser = argparse.ArgumentParser(description="Install or remove the native Codex guest Vallis policy for this BB account.")
        parser.add_argument("--remove", action="store_true")
        parser.add_argument("--workspace", type=Path, help="Registered workspace to check for a conflicting server")
        args = parser.parse_args(sys.argv[2:])
        try:
            print(configure_codex_vallis(remove=args.remove, workspace=args.workspace))
        except (OSError, UnicodeError, ValueError, subprocess.SubprocessError):
            raise SystemExit("Codex Vallis guest policy not changed; check the account and workspace config, Codex CLI, and BB version.") from None
        return
    if sys.argv[1:2] == ["codex-apps-off"]:
        parser = argparse.ArgumentParser(description="Turn Codex's built-in ChatGPT apps off for this account "
                                         "(schedules only via bb automation), or put the setting back with --remove.")
        parser.add_argument("--remove", action="store_true")
        args = parser.parse_args(sys.argv[2:])
        try:
            print(configure_codex_apps(remove=args.remove))
        except (OSError, UnicodeError, ValueError) as error:
            raise SystemExit(f"Codex settings not changed: {error}") from None
        return
    if sys.argv[1:2] == ["guest-guard"]:
        return guest_guard_main(sys.argv[2:])
    if sys.argv[1:2] == ["channel-folders"]:
        return channel_folders_main(sys.argv[2:])
    if sys.argv[1:2] == ["daily-cases"]:
        parser = argparse.ArgumentParser(description="Set the one daily check of cases and programs' results, if it is not set yet.")
        parser.add_argument("--project", help="the project of the employee; by default the one of the plugin's settings")
        project = parser.parse_args(sys.argv[2:]).project or (bb("plugin", "config", "personal-assistant").get("values") or {}).get("projectId")
        if not project:
            sys.exit("Name the project: --project proj_…")
        print(configure_daily_cases(project))
        return
    if sys.argv[1:2] == ["limit-wait"]:
        if sys.argv[2:] not in ([], ["--off"]):
            sys.exit("usage: python3 setup.py limit-wait [--off] — an employee's BB keeps the turns the model's limit broke until it opens; "
                     "--off, before the bridge goes back below 0.9.119, returns BB's own wait")
        if sys.argv[2:]:
            print(limit_wait_off())
            return
        kind = (bb("plugin", "config", "telegram-projects").get("values") or {}).get("installKind")
        if kind != "employee":
            sys.exit("Only for an employee: here BB also has the owner's own threads, and the wait would change for all of them.")
        refusal = limit_wait_refusal()
        if refusal:
            sys.exit(f"Not set, nothing is changed: {refusal}.")
        print(configure_limit_wait())
        return
    if sys.argv[1:2] == ["acceptance"]:
        sys.exit(acceptance_main(sys.argv[2:]))
    if sys.argv[1:2] == ["connection-keys"]:
        import connection_keys
        sys.exit(connection_keys.main(sys.argv[2:]))
    if sys.argv[1:2] == ["update-copy"]:
        # С184, root: the copy before an update, and the end of the previous one after the acceptance.
        import update_copy
        sys.exit(update_copy.main(sys.argv[2:]))
    if sys.argv[1:2] == ["server-modules"]:
        # С134, root: the shared services of the server for one installation's account, or a loud list of what is left.
        sys.exit(completeness.server_modules(sys.argv[2:]))
    if sys.argv[1:2] in (["completeness"], ["questions"], ["answer"]):
        # С134: what this installation must have and what stands; the open questions; one answer into modules:.
        sys.exit(completeness.main(sys.argv[1:]))
    if sys.argv[1:2] == ["tools"]:
        # setup.py tools status [--json] [--workspace <folder>]: the state of every tool of this installation.
        sys.exit(tools.main(sys.argv[2:]))
    if sys.argv[1:2] == ["telegram-integration"]:
        telegram_host_setup(*sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--machine", required=True, help="BB host ID of this folder")
    parser.add_argument("--name", default="Personal Assistant", help="Display name for a newly created BB project")
    parser.add_argument("--language", choices=("en", "ru"), default="en",
                        help="Telegram menu language for a newly installed bridge (default: en)")
    parser.add_argument("--yes", action="store_true", help="Approve installation of the displayed release sources")
    arrival = parser.add_mutually_exclusive_group()
    arrival.add_argument("--first-install", dest="arrival", action="store_const", const="first",
                         help="an assistant: a new one in a folder that is not empty; it answers its owner only (С188)")
    arrival.add_argument("--moved", dest="arrival", action="store_const", const="moved",
                         help="an assistant: an earlier one carried over from another machine or folder; its people keep their access")
    parser.add_argument("--allow-guest-guard", action="store_true",
                        help="Allow the guest thread guard in Codex now, without the BB interface (only this hook)")
    parser.add_argument("--workspace", type=Path, required=True,
                        help="Existing assistant project or a new private working directory")
    parser.add_argument("--kind", choices=("assistant", "employee"), default="assistant",
                        help="assistant: a personal assistant with the owner's files; employee: a digital employee of a team")
    parser.add_argument("--workspace-repo",
                        help="Git URL of the employee's repository: the workspace becomes its git copy (role, team rules, connections)")
    parser.add_argument("--owner-telegram-id", type=positive_id, help="An assistant without an organization: the owner's Telegram ID; "
                        "the bot's pairing code is good for this person only")
    parser.add_argument("--owner-first-to-send-by", metavar="PERSON", help="The ID is not known and PERSON has said in so many words that whoever "
                        "sends the pairing code first becomes the owner. An agent never chooses this itself")
    parser.add_argument("--owner-name", help="The owner's name shown next to that ID")
    parser.add_argument("--organization",
                        help="Git URL of the organization repository: the workspace becomes its copy with shared/ "
                             "and employees/<name> only; the BB project is employees/<name>")
    parser.add_argument("--employee", help="Employee folder name in the organization repository (with --organization)")
    parser.add_argument("--keep-installed-sources", action="store_true",
                        help="Keep plugin sources that are already installed (a release candidate or a local mirror)")
    parser.add_argument("--provider", help="Agent for the project, for example codex or claude-code")
    parser.add_argument("--model", help="Model for the project, for example the provider's current model ID")
    parser.add_argument("--tool-source", action="append", default=[], metavar="ID=SOURCE",
                        help="Install a tool plugin from another source, for example a copy brought by the administrator")
    parser.add_argument("--own-conversation-folders", action="store_true",
                        help="Put new groups and people's chats into folders of their own (С76); off by default until the owner's word")
    parser.add_argument("--inbox", type=Path,
                        help="Folder for received Telegram files (default: telegram-inbox next to the workspace)")
    parser.add_argument("--telegram-public-origin", metavar="HTTPS_ORIGIN",
                        help="Install My Telegram for the current BB user (requires sudo; see docs/install.md for split setup)")
    parser.add_argument("--ask", action="store_true",
                        help="Ask the open questions of the modules here (yes / no / later) and write the answers "
                             "into the installation's description before installing (С134)")
    parser.add_argument("--telegram-instance", metavar="NAME",
                        help="Name of this My Telegram instance when using --telegram-public-origin")
    args = parser.parse_args()
    if args.telegram_instance and not args.telegram_public_origin:
        parser.error("--telegram-instance requires --telegram-public-origin")
    package = Path(__file__).resolve().parent
    root = args.workspace.expanduser().resolve()
    if root == package or package in root.parents:
        raise SystemExit("Choose a workspace outside the extracted release directory.")
    homes.spare_account(root)
    if bool(args.organization) != bool(args.employee):
        raise SystemExit("--organization and --employee go together.")
    if args.organization and args.workspace_repo:
        raise SystemExit("Choose --organization or --workspace-repo.")
    clone = None
    description, employee = {}, {}
    if args.organization:
        args.kind = "employee"
        clone = root
        rules = Path(bb("status")["dataDir"]) / "plugins/personal-assistant/rules-update"
        print(f"Organization copy {organization.checkout(args.organization, clone, args.employee, rules)}: {clone}.")
        root = clone / "employees" / args.employee
        description, employee, layout = organization.read_organization(clone, args.employee)
    check_owner_arguments(args, description if clone is not None else None, employee if clone is not None else None)
    if args.workspace_repo:
        clone_workspace(args.workspace_repo, root)
    cloned = (bool(args.workspace_repo) and (root / ".git").exists()) or clone is not None
    if root.exists() and (not root.is_dir() or (first_install.anything(root) and not (root / "projects.md").is_file() and not cloned)):
        raise SystemExit("Choose an empty directory or an existing assistant workspace containing projects.md.")
    machines = bb("machine", "list")
    if not any(m["id"] == args.machine and m["status"] == "connected" for m in machines):
        raise SystemExit("The selected BB host must be connected. Check bb machine list.")
    plugins = bb("plugin", "list")["plugins"]
    installed = {p["id"]: p for p in plugins}
    for plugin_id, expected in SOURCES.items():
        plugin = installed.get(plugin_id)
        if (plugin and plugin_id == "telegram-projects"
                and plugin["source"].lower().split("@", 1)[0].removesuffix(".git")
                == "git:https://github.com/vkirill/bb-plugin-telegram-projects"):
            raise SystemExit(
                "The original Telegram Projects plugin is installed. Its v0.9.0 has no "
                "private-state export for this migration. Keep this installation for its existing "
                "chats. To try the assistant separately, use a separate BB instance and bot token. "
                "See BRIDGE-MIGRATION.md."
            )
        if plugin and plugin["source"] == LEGACY and plugin_id == "telegram-projects":
            raise SystemExit("Migrate the existing chat binding first. Follow BRIDGE-MIGRATION.md.")
        if plugin and args.keep_installed_sources and plugin["enabled"]:
            continue
        if plugin and (tools.skills.one_name(plugin["source"]) != tools.skills.one_name(expected) or not plugin["enabled"]):
            raise SystemExit(f"Check the installed source and enabled state of {plugin_id}.")
    projects = [p for p in bb("project", "list") if any(
        s.get("hostId") == args.machine and same_folder(s.get("path"), root)
        for s in p.get("sources", [])
    )]
    if len(projects) > 1:
        raise SystemExit("Multiple BB projects use this folder. Check their workspace bindings.")
    if clone is None:
        employee = completeness.local_answers(root)   # an assistant's answers live in its workspace (С134)
    if args.telegram_public_origin and "telegram-integration" not in (employee.get("modules") or {}):
        employee = dict(employee, modules={**(employee.get("modules") or {}), "telegram-integration": "yes"})
    full = completeness.full_list()
    states, _ = completeness.expected(full, args.kind, description, employee)
    new = not projects
    if args.arrival and args.kind != "assistant":
        raise SystemExit("--first-install and --moved are for an assistant.")
    first = arrival_of(args, root, new, installed, package) if args.kind == "assistant" else None
    light = bool(first) or args.kind == "assistant" and first_install.says_first(first_install.read(root))
    say = plain_ru.say if light and args.language == "ru" else str   # a stranger reads the output of their first installation
    asked = completeness.questions(full, states)
    if light:
        asked = completeness.without_a_key(asked, full)
        begun = projects and bb("thread", "list", "--project", projects[0]["id"], "--limit", "1")
        refusal, unsure, agent = completeness.agent_for_a_new_one(
            bb("provider", "list"), args.provider or (completeness.agent_at_work(bb, projects[0]["id"]) if begun else ""))
        if refusal:
            raise SystemExit(f"УСТАНОВКА НЕ НАЧАТА: {refusal}.")
        if agent:   # BB would begin on Codex, where nobody is signed in
            args.provider = agent
        if unsure:
            print(unsure, flush=True)
    if asked and (args.ask or first and at_terminal()):
        answers_file = root / "employee.yml" if clone is not None else root / completeness.ANSWERS
        for question in asked:
            completeness.write_answer(answers_file, question["name"], *ask_module(question))
        if clone is not None:
            description, employee, layout = organization.read_organization(clone, args.employee)
            print("Ответы записаны в employee.yml копии организации: внесите их в репозиторий организации коммитом.")
        else:
            employee = dict(employee, modules=completeness.local_answers(root).get("modules") or {})
        states, _ = completeness.expected(full, args.kind, description, employee)
        asked = completeness.questions(full, states)
        asked = completeness.without_a_key(asked, full) if light else asked
    if asked:
        lines = "\n".join(f"  {q['name']}: {q['question']}" for q in asked)
        if new:
            raise SystemExit("УСТАНОВКА НЕ НАЧАТА: нет ответа на вопросы модулей (делаем / не делаем / позже):\n"
                             f"{lines}\nОтветьте в modules: описания, командой setup.py answer NAME yes|no|later "
                             f"--workspace {root} или запустите установщик с --ask.")
        print(f"Нет ответа на вопросы модулей — пока по умолчанию:\n{lines}", flush=True)
    before = []
    if states:
        facts, runner = completeness.facts_of(completeness.profile(root, bb("status").get("dataDir")), full)
        before = completeness.preflight(full, states, completeness.standing(full, states, facts), runner,
                                        {"account": runner.profile["account"], "catalog": completeness.catalog()})
    if before:
        refusal = completeness.render_refusal(before)
        if light:
            before = completeness.terminal_node(before, max((str(t["node_min"]) for t in full.values() if t.get("node_min")), key=completeness._version))
            if venv := next((p for p in before if p[1] == "python-venv"), None):   # one command now saves a repeat later
                print(f"Сейчас лучше остановиться и поставить пакет: {venv[2]}. Без него не встанут {venv[0].replace(', ', ' и ')}. "
                      "Можно и продолжить: бот ответит без них.", flush=True)
            print(f"Часть возможностей сейчас не поставить ({len(before)}). Установка идёт дальше, список будет в конце.", flush=True)
        elif new:
            raise SystemExit(refusal)
        else:
            print(refusal.replace("УСТАНОВКА НЕ НАЧАТА", "ВНИМАНИЕ: установка уже есть, идёт дальше, но"), flush=True)
    decisions, tool_problems = tools.select(REGISTRY, args.kind, description, employee)
    if args.telegram_public_origin:
        if not decisions["telegram-integration"][0]:
            raise SystemExit("My Telegram is excluded by the installation's tools policy.")
        instance_args = ("--instance", args.telegram_instance) if args.telegram_instance else ()
        telegram_host_setup("--bb-user", pwd.getpwuid(os.getuid()).pw_name,
                            "--public-origin", args.telegram_public_origin, *instance_args, elevate=True)
    sources = dict(s.split("=", 1) for s in args.tool_source if "=" in s)
    missing = [src for pid, src in SOURCES.items() if pid not in installed]
    # General plugins of the list (knowledge base, pictures...): what this installation gets and does not have yet.
    extra = [name for name, tool in REGISTRY.items() if tool["kind"] == "plugin" and not tool.get("core")
             and decisions[name][0] and tools.plugin_id(name, tool) not in installed]
    if (missing or extra) and light and args.language == "ru":
        print("Будет скачано и поставлено в BB:", flush=True)
        for source, name in [*((src, pid) for pid, src in SOURCES.items() if pid not in installed),
                             *((sources.get(n) or REGISTRY[n]["source"], n) for n in extra)]:
            print(f"  {name} – {plain_ru.what(REGISTRY.get(name, {})) or 'часть помощника'}\n    {source}", flush=True)
    elif missing or extra:
        print("BB release sources:", *missing, *(
            sources.get(n) or REGISTRY[n]["source"] + (f" (folder {REGISTRY[n]['subdirectory']})"
                                                     if REGISTRY[n].get("subdirectory") else "") for n in extra),
              sep="\n", flush=True)
    if missing or extra:
        if first:
            print("Займёт 5–15 минут и до 5 ГБ на диске. Иногда минуту-две новых строк нет, это нормально.", flush=True)
        if not args.yes and (not sys.stdin.isatty() or not agreed(args.language)):
            raise SystemExit("Ничего не поставлено. Чтобы поставить, повторите команду и ответьте «да»; без терминала добавьте --yes."
                             if args.language == "ru" else "Installation requires confirmation. For unattended installation use --yes.")
    if first is not None:   # before the platform, the bridge and the hooks; not written — nothing is installed
        try:
            first_install.write(root, first, own_version(package))
        except OSError as error:
            raise SystemExit(f"УСТАНОВКА НЕ НАЧАТА: запись о первой установке {root / first_install.RECORD} не записалась "
                             f"({error.strerror or error}). Ничего не поставлено. Проверьте место на диске и права на папку, затем повторите.")
    if missing or extra:
        for src in missing:
            bb("plugin", "install", src, "--yes")
            if src == SOURCES["telegram-projects"]:
                bb("plugin", "config", "telegram-projects", "set", "language", args.language)
    tool_errors = {}
    for name in extra:
        error = tools.install_tool(name, REGISTRY[name], None, {}, bb, {}, sources.get(name))
        if error:
            print(say(f"{name}: {error}. Setup goes on; the tools list at the end says what to do."), flush=True)
            tool_errors[name] = error
    for name, tool in REGISTRY.items():   # what stands follows the same line of the list as a new installation (С171)
        plugin = installed.get(tools.plugin_id(name, tool)) if tool["kind"] == "plugin" and decisions[name][0] else None
        error = tools.align_source(name, tool, plugin, bb, tools.bb_data_dir(bb)) if plugin and name not in sources else None
        if error:
            print(f"{name}: {error}", flush=True)
            tool_errors[name] = error
    if extra:
        tools.wait_for_plugins(bb, [tools.plugin_id(n, REGISTRY[n]) for n in extra if n not in tool_errors])
    # A release with a new skill: BB may not know it until the plugin reloads (С: update rule, 25.11).
    configure_time_zone(description, employee)
    configure_idle_sessions(args.kind)
    configure_error = tools.ensure_platform_configured(bb)
    if configure_error:
        print(f"personal-assistant: {configure_error} — conversations get no platform skills until this is fixed.",
              flush=True)
    # Existing release-tracking installations can lag behind the newest tag.
    releases = {p["id"]: p["version"] for p in bb("plugin", "list")["plugins"]}
    if stable_version(releases.get("personal-assistant", "")) < (0, 2, 3):
        raise SystemExit("Update Personal Agent through BB Settings → Updates, then rerun setup. "
                         "Live coordinator settings require stable Personal Agent 0.2.3 or later.")
    if not supports_coordinator_handoff(releases.get("telegram-projects", "")):
        raise SystemExit("Update Telegram Bridge through BB Settings → Updates, then rerun setup. "
                         "Transferring coordinator instructions requires stable Telegram Bridge 0.9.21 or later.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    configure_bridge(args.kind, (args.inbox or root.parent / "telegram-inbox").expanduser().resolve(), args.machine,
                     in_copy=clone is not None)
    configure_image_gen(args.kind, args.machine, {p["id"]: p for p in bb("plugin", "list")["plugins"]})
    if clone is not None:
        configure_curators(description, employee)
        configure_presentation(root)
        configure_capabilities(root, employee, decisions)
        configure_agent_bots(description, args.employee, employee, clone)
    try:
        with (root / "projects.md").open("x", encoding="utf-8") as registry:
            registry.write((package / "projects.md").read_text(encoding="utf-8"))
    except FileExistsError:
        pass
    local = root / "local"
    if local.is_symlink():
        raise SystemExit("Review the linked local instructions directory before setup.")
    local.mkdir(mode=0o700, exist_ok=True)
    custom = local / "agents-custom.md"
    if custom.is_symlink() or (custom.exists() and not custom.is_file()):
        raise SystemExit("Review the local instructions path before setup.")
    try:
        with custom.open("x", encoding="utf-8"):
            pass
    except FileExistsError:
        pass
    if clone is not None:
        links, notes = organization.link_skills(clone, args.employee)
        organization.exclude_installation_files(clone, args.employee, links)
        layout += notes
        layout += apply_egress(egress.described(description, employee))
    folders, rules, allow = conversation_folders(args.kind, root, clone)
    own_folders = args.own_conversation_folders and configure_conversation_folders(folders, rules)
    install_guest_guard(package, root, bb("status")["dataDir"], (root, allow) if own_folders else None,
                        user_level=whole_account(args.kind, own_folders),
                        owner_only=first_install.says_first(first_install.read(root)))   # an employee's account is guarded whole: a code worktree is outside too
    if args.allow_guest_guard and allow_guest_guard(package, root, [folders] if own_folders else [], say):
        print(say("Guest thread guard installed and allowed in Codex." if shutil.which("codex") else "Guest thread guard installed."))
    elif light and not shutil.which("codex"):
        print(say("Guest thread guard installed."))
    else:
        print(say(f"Guest thread guard installed; the guard must be allowed in Codex. Allow it once: setup.py guest-guard --workspace {root}"
                  f"{' --account' if args.kind == 'employee' else ''}, "
                  "or the \"Codex hooks\" card when BB shows one. The acceptance checks it."))
    if whole_account(args.kind, own_folders):
        print(WHOLE_ACCOUNT)
        name_restart(root, bb("status")["dataDir"], say)
    project = projects[0] if projects else bb(
        "project", "create", "--name", args.employee if clone is not None and args.name == "Personal Assistant" else args.name, "--root", str(root),
        "--machine", args.machine
    )
    if args.kind == "assistant" and first_install.read(root) is not None:   # before the bot can be given an owner
        confirm_people(root)
    if args.provider or args.model:
        remember_agent(project["id"], args.provider, args.model, say)
    # Voice transcripts: through the server's speech service when it is installed (Codex first, local models as the
    # fallback); otherwise Codex first (С23) — BB's "automatic" order would try the BB cloud first once signed in.
    if Path("/usr/local/bin/voice-to-text").exists():
        subprocess.run(["bb", "settings", "ai-services", "set", "voice", "server-speech"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif args.provider == "codex":
        subprocess.run(["bb", "settings", "ai-services", "set", "voice", "codex"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Tools of the agent's account (context-mode, skills, hooks, the credentials store) and the described MCP connections.
    keys, admins, secret_problems = (tools.described_secrets(description, employee, args.employee)
                                     if clone is not None else ({}, [], []))
    account, cache = tools.Account(), {}
    for name, tool in REGISTRY.items():
        if tool["kind"] not in ("plugin", "service") and decisions[name][0]:
            error = tools.install_tool(name, tool, account, {p["id"]: p for p in bb("plugin", "list")["plugins"]},
                                       bb, cache, admins=admins)
            if error:
                print(say(f"{name}: {error}. Setup goes on; the tools list at the end says what to do."), flush=True)
                tool_errors[name] = error
    for folder in cache.values():
        shutil.rmtree(folder, ignore_errors=True)
    # A plugin that needs a program on the host (the browser): put it next to the plugin, also when the
    # plugin itself was already there (browser-automation comes with BB).
    data_dir = tools.bb_data_dir(bb)
    for name, tool in REGISTRY.items():
        if tool.get("runtime") and decisions[name][0] and name not in tool_errors:
            print(say(f"{name}: checking the browser on this server (first time downloads it, a few minutes)"), flush=True)
            error = tools.install_browser(tool, data_dir)
            if error:
                print(say(f"{name}: {error}. Setup goes on; the tools list at the end says what to do."), flush=True)
                tool_errors[name] = error
    note = tools.install_leak_check(clone if clone is not None else root, tools._cli_dir(account) / "vallis-secret")
    if note:
        secret_problems.append(note)
    servers, mcp_problems = tools.mcp_servers(description, employee, args.employee) if clone is not None else ({}, [])
    processes = tools.mcp_processes(REGISTRY, decisions, account)
    # С87: with the tool catalog on, the lines' MCP processes go to the catalog, not into every conversation.
    to_catalog = processes if tools.catalog_on({p["id"]: p for p in bb("plugin", "list")["plugins"]}) else {}
    engines = {**servers, **{k: v for k, v in processes.items() if k not in to_catalog}}
    mcp_errors = (tools.write_mcp(root, engines, set(keys)) if clone is not None or processes else {})
    if args.provider == "codex" and stable_version(releases.get("personal-assistant", "")) >= (0, 4, 22):
        try:
            print(configure_codex_vallis(workspace=root))
        except (OSError, UnicodeError, ValueError, subprocess.SubprocessError):
            print("Codex Vallis guest policy not changed; check the account and workspace config, Codex CLI, and BB version.")
    try:  # С139: whatever the main provider, Codex of this account (subthreads, tests) gets no ChatGPT apps.
        print(say(configure_codex_apps()))
    except (OSError, UnicodeError, ValueError) as error:
        print(f"Codex ChatGPT apps not turned off: {error}. Fix the Codex config and rerun the installer.")
    mcp_errors.update(tools.write_catalog(root, to_catalog))
    for name in processes:
        if name in mcp_errors:
            tool_errors[name] = mcp_errors.pop(name)
    tools.save_errors(root / tools.STATE_FILE, tool_errors, mcp_errors)
    if clone is not None:
        facts = organization.collect_facts(bb, project["id"], args.machine)
        differences = layout + organization.compare(description, employee, facts)
        print(f"Employee {args.employee}: " + ("description matches the installation." if not differences
                                               else f"{len(differences)} difference(s):"))
        for line in differences:
            print(f"  - {line}")
        if organization.not_compared(employee):
            print("  Not compared by this version: " + ", ".join(organization.not_compared(employee)) + ".")
    rows = tools.states(REGISTRY, decisions, account, {p["id"]: p for p in bb("plugin", "list")["plugins"]},
                        account.home, tool_errors, root, servers, mcp_errors, data_dir, keys=keys)
    spaces, space_problems = (tools.described_spaces(description, employee, args.employee)
                              if clone is not None else ({}, []))
    space_list = tools.space_rows(spaces, rows, clone, description, employee)
    report = tools.report(args.kind, rows, tool_problems + mcp_problems + secret_problems + space_problems,
                          args.employee, spaces=space_list, accesses=tools.access_rows(account))
    tools.save_report(root, report)
    if light and args.language == "ru":
        print("Стоит: " + ", ".join(r["id"] for r in report["tools"] if r["state"] == "installed"), flush=True)
    else:
        tools.print_report(report)
        print("The same list later: python3 setup.py tools status [--json] --workspace " + str(root))
    # С134: every expected line, the described ones too (services of the server, the local Bot API, the backup).
    standing = {}
    if states:
        facts, _ = completeness.facts_of(completeness.profile(root, data_dir), full)
        standing = completeness.standing(full, states, facts)
    final = completeness.result(full, states, standing, rows)
    if light:
        final = completeness.for_one(final)
    lacking = completeness.core_missing(final, full) if light else None
    if not light or lacking:
        print(completeness.render(final), flush=True)
    print("Полнота позже: python3 setup.py completeness --workspace " + str(root), flush=True)
    status = bb("plugin", "rpc", "call", "telegram-projects", "status")
    preferences = bb("plugin", "rpc", "call", "telegram-projects", "preferences")
    print(say(f"Workspace registered as BB project {project['id']}."))
    line = configure_owner(*owner_of(args, description if clone is not None else None, employee if clone is not None else None, status), status,
                           first_by=args.owner_first_to_send_by, described=clone is not None)
    if line:
        print(say(line), flush=True)
    print(say(configure_owner_chat(project["id"], status)), flush=True)
    print(say(configure_daily_cases(project["id"])), flush=True)
    if clone is not None:
        print(configure_limit_wait(), flush=True)
    bridge_values = bb("plugin", "config", "telegram-projects")
    print(say(files_readiness(bridge_values.get("values", bridge_values), args.machine)), flush=True)
    if clone is not None:
        values = bb("plugin", "config", "telegram-projects")
        line = configure_avatar(root, employee, data_dir, values.get("values", values))
        if line:
            print(line, flush=True)
        bound = bb("plugin", "config", "personal-assistant")
        bound = bound.get("values", bound).get("projectId")
        print(configure_access(description, status.get("owner"), working=bool(bound)), flush=True)
    status = bb("plugin", "rpc", "call", "telegram-projects", "status")
    personal = [b for b in status["chatBindings"] if b.get("topicId") == 0
                and b.get("threadId") and b.get("projectId") == project["id"]]
    if personal:
        if len(personal) != 1:
            raise SystemExit("Select a single coordinator for the private chat.")
        expected = {"projectId": project["id"], "threadId": personal[0]["threadId"]}
        configured = bb("plugin", "config", "personal-assistant")["values"]
        if another_coordinator(configured, expected):
            raise SystemExit("A different coordinator is already configured. Check the chat binding before replacing it.")
        if any(configured.get(k) != v for k, v in expected.items()):
            first = not configured.get("projectId")
            for key, value in expected.items():
                bb("plugin", "config", "personal-assistant", "set", key, value)
            # С151: on from the start only where there are no old cases; a working installation starts with the list only.
            if first and "overdueWaits" in configured and not any(
                    next((home / "local" / "cases").glob("c-*.md"), None) for home in (root, Path(data_dir) / "plugins" / "personal-assistant")):
                bb("plugin", "config", "personal-assistant", "set", "overdueWaits", "true")
            bb("plugin", "reload", "personal-assistant")
        print(say("The private chat and assistant instructions are bound to the coordinator."))
    elif light and not lacking:
        pass   # said below, with what is not there
    elif preferences["tokenPresent"] or status.get("owner") or status["chatBindings"]:
        print("Telegram is already configured in this BB instance. To run an independent second bot, "
              "use a separate BB instance. The existing chat binding was preserved.")
    else:
        print("Follow the owner pairing steps in README.md to connect your first bot.")
    if clone is not None:
        line = configure_ranks(description, args.employee, employee, clone, root, data_dir)
        if line:
            print(line, flush=True)
    if light and not lacking:
        paired = bool(preferences["tokenPresent"] and status.get("owner"))
        print("\n" + completeness.render_new(final, full, before, paired, pwd.getpwuid(os.getuid()).pw_name, unsure, guard_step(package, root)), flush=True)
        return 0 if paired else completeness.INCOMPLETE
    if not final["complete"]:
        return completeness.INCOMPLETE   # a loud refusal at the end: the list above says what and who (С134)


def guard_step(package, root):
    """Step 5 of the README while it is not done: BB shows no card for it on a machine where nothing else asks for one."""
    if not shutil.which("codex") or subprocess.run([sys.executable, str(package / "hooks" / "approve-guest-guard.py"), "--check", str(root)],
                                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        return ""
    return f"Остался шаг 5 README – разрешить защиту разговоров в Codex: python3 setup.py guest-guard --workspace {root}"


def arrival_of(args, root, new, installed, package):
    """Is this assistant new or carried over (first_install.decide), asked before anything changes."""
    bot = False
    if new and "telegram-projects" in installed:
        status = bb("plugin", "rpc", "call", "telegram-projects", "status")
        bot = bool(status.get("owner") or status.get("chatBindings"))
    ask = input if at_terminal() else None
    first = first_install.decide(root, not new, bot, package / "projects.md", args.arrival, ask)
    if first and "telegram-projects" in installed and stable_version(installed["telegram-projects"].get("version", "")) < PEOPLE_BRIDGE:
        raise SystemExit(UNCONFIRMED.format(why="установленный мост не умеет держать нового помощника только для владельца",
                                            what=f"Обновите мост в BB до {'.'.join(map(str, PEOPLE_BRIDGE))} или новее").replace("НЕ ЗАКОНЧЕНА", "НЕ НАЧАТА"))
    return first


PEOPLE_BRIDGE = (0, 9, 133)   # the first bridge that keeps a new assistant to its owner
UNCONFIRMED = ("УСТАНОВКА НЕ ЗАКОНЧЕНА: {why}.\nНовый помощник отвечает только владельцу, и без этого подтверждения бота "
               "привязывать нельзя. {what}, затем повторите ту же команду.")


def confirm_people(root):
    """С188: the platform and the bridge both say they have remembered whether people are closed here; else setup stops."""
    if first_install.read(root) == first_install.BROKEN:
        raise SystemExit(UNCONFIRMED.format(why=f"запись {root / first_install.RECORD} испорчена", what="Верните её из копии"))
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump({"folder": str(root)}, f)
        f.flush()
        try:
            closed = bb("plugin", "rpc", "call", "personal-assistant", "installationRecorded", "--input-file", f.name)["required"]
        except (subprocess.CalledProcessError, ValueError, KeyError, TypeError):
            closed = None
    if closed is None:
        raise SystemExit(UNCONFIRMED.format(why="платформа не запомнила запись о первой установке", what="Обновите платформу в BB"))
    if closed and not bridge_keeps_people_out():
        raise SystemExit(UNCONFIRMED.format(why="мост не подтвердил, что бот будет отвечать только владельцу",
                                            what=f"Нужен мост {'.'.join(map(str, PEOPLE_BRIDGE))} или новее: обновите его в BB"))


def bridge_keeps_people_out():
    asked = subprocess.run(["bb", "telegram-projects", "people-gate"], text=True, capture_output=True)
    try:
        return asked.returncode == 0 and json.loads(asked.stdout)["required"] is True
    except (ValueError, KeyError, TypeError):
        return False


def agreed(language):
    reply = input("Установить? [да / нет]: " if language == "ru" else "Install [y/N]? ").strip().lower()
    return reply in ("y", "yes", "д", "да")


def at_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def own_version(package):
    return json.loads((package / "package.json").read_text(encoding="utf-8"))["version"]


def ask_module(question):
    """(answer, until, why) asked in the terminal for one choice line."""
    hint = "да" if question["recommended"] == "yes" else "нет"
    while True:
        reply = input(f"{question['question']} [да / нет / позже; рекомендуется {hint}]: ").strip().lower() or hint
        if reply in ("да", "yes", "y", "д"):
            return "yes", None, None
        if reply in ("нет", "no", "n", "н"):
            return "no", None, None
        if reply in ("позже", "later", "п"):
            until = input("До какой даты (ГГГГ-ММ-ДД): ").strip()
            why = input("Почему позже: ").strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", until) and why:
                return "later", until, why
            print("Нужны дата и причина.")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FileNotFoundError:
        sys.exit("The bb command is unavailable. Start BB and use a terminal with the BB CLI on PATH.")
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
