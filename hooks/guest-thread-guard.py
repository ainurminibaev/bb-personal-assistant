#!/usr/bin/env python3
"""Guest thread guard: a PreToolUse hook for Codex and Claude Code.

A thread that talks to a group or to a person other than the owner is a guest thread. It keeps
every skill, MCP server, project file and command of the assistant or employee, but it does not
manage BB itself: it cannot list, read or steer other threads and cannot open the BB data
directory. The conversation archive is read through the bridge's own reading tool.
The My Telegram service is reached through the plugin, not directly from guest commands.

A thread is a guest when it, or one of its ancestors, is bound by the Telegram bridge to a group
topic or a person's private chat. Topics the owner uses alone stay with the owner.

The hook checks commands, not intentions. It is paired with a rule in the agent instructions
and with scenario checks; it is a boundary of ordinary use, not a wall.

Exit 0 allows the call. Exit 2 blocks it; the reason on stderr goes back to the agent.
"""
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time

CACHE_SECONDS = 60
ASSISTANT_REASON = ("This is a guest conversation of a personal assistant: no command line and no files outside "
                    "this conversation's folder. The owner can allow it; tell the person it is not available here.")
SUBTHREADS_REASON = ("This conversation already has {n} subthreads working at once — the limit that keeps the server "
                     "responsive. Wait until one finishes (`bb thread wait <id>`), then start the next; tell the person it is queued.")
SPAWN_REASON = ("In this guest conversation a subthread starts only as its own child, in this conversation's project, on this "
                "machine: `bb thread spawn --parent-self --project {project} --prompt …` (no --host, --environment or other "
                "places). Its result comes back to this thread. Run it again in this form.")
BLOCK_REASON = ("This is a guest conversation: BB only within its own thread, subthreads and schedules; no other conversations. "
                "Start a subthread with `bb thread spawn --parent-self --prompt …` (its result comes back to this thread). "
                "Earlier messages: `bb telegram-projects search-history`. Tell the person what is not available here.")
SECRETS_REASON = ("Credentials are used only through vallis-secret (run, file, list); the store folder and the age key "
                  "are not read directly, and values are never printed. See the secrets-store skill.")
GUEST_SECRETS_REASON = ("This is a guest conversation: credentials are not used or shown here, only `vallis-secret list`. "
                        "Tell the person this is not available here.")
SECRET_PATHS = re.compile(r"(vallis/age\.key|vallis/secrets(?:[/\s'\"]|$)|vallis/admin\.key|\bSOPS_AGE_KEY(?:_FILE)?\b)")
SECRET_TOOL = re.compile(r"(?:^|[\s;&|(/`'\"])vallis-secret\s+([a-z-]+)")


def secrets_problem(commands, paths, guest):
    """Everyone: no direct reading of the store or the age key. A guest turn: vallis-secret list only."""
    for command in commands:
        uses = SECRET_TOOL.findall(command)
        if guest and any(u != "list" for u in uses):
            return GUEST_SECRETS_REASON
        bare = SECRET_TOOL.sub(" ", command) if uses else command
        if SECRET_PATHS.search(bare):
            return SECRETS_REASON
    if any(SECRET_PATHS.search(p) for p in paths):
        return SECRETS_REASON
    return None


BROWSER_REASON = ("The browser profile (cookies, sign-ins) is used only through vallis-browser; its folder is not read "
                  "or copied directly. See the persistent-browser skill.")
GUEST_BROWSER_REASON = ("This is a guest conversation: the agent's own browser and its sign-ins are not used here. "
                        "Tell the person this is not available here; for a public page use the web-reading tools.")
BROWSER_PATHS = re.compile(r"(vallis/browser(?:[/\s'\"]|$)|/var/lib/(?:private/)?vallis-browser|session-cookies\.json)")
BROWSER_TOOL = re.compile(r"(?:^|[\s;&|(/`'\"])vallis-browser(?:\s|$)")


def browser_problem(commands, paths, guest):
    """Everyone: the profile only through vallis-browser. A guest turn: no own browser at all (С133)."""
    for command in commands:
        if guest and BROWSER_TOOL.search(command):
            return GUEST_BROWSER_REASON
        if BROWSER_PATHS.search(command):
            return BROWSER_REASON
    if any(BROWSER_PATHS.search(p) for p in paths):
        return BROWSER_REASON
    return None


COMMITMENTS_REASON = ("This is a guest conversation: commitments work only through vallis-commitments for this conversation's "
                      "readable chat (collect, add, close, update, reopen, list, render, remind, post --chat, mine, guide); "
                      "raw files, global settings (chats, set, recipients), and --owner/--for digests stay in the owner's conversation.")
COMMITMENTS_RAW = re.compile(r"((?:vallis|local)/commitments(?:[/\s'\"]|$)|\bVALLIS_COMMITMENTS_|\bVALLIS_PDF\b)")
GUEST_COMMITMENTS_SUBCMDS = {"collect", "add", "close", "update", "reopen", "list", "render", "post", "remind", "mine", "guide"}


COMMITMENTS_PLACE_REASON = ("The list of commitments lives in one place of the installation "
                            "(the platform's plugin keeps it): no variable or other home moves it, or the other "
                            "conversations would not see it. Run vallis-commitments as it is; if it cannot write "
                            "its folder, tell the owner.")
COMMITMENTS_MOVED = re.compile(r"\bVALLIS_COMMITMENTS_|\b(?:HOME|BB_CLI|BB_THREAD_ID|BB_SERVER_URL)=\S*[^;&|]*\b(?:vallis-commitments|personal-assistant\s+commitments)\b")


def commitments_place_problem(commands):
    """Everyone, the owner's conversation too: the command runs with the installation's own folder and bridge."""
    return COMMITMENTS_PLACE_REASON if any(COMMITMENTS_MOVED.search(c) for c in commands) else None


def _commitments_invocations(command):
    """Yield the subcommand+args list for every vallis-commitments or `bb personal-assistant commitments` call."""
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        words = command.split()
    segments, cur = [], []
    for w in words:
        if w in (";", "&&", "||", "|"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(w)
    if cur:
        segments.append(cur)
    for seg in segments:
        for i, word in enumerate(seg):
            base = os.path.basename(word.strip("\"'"))
            if base == "vallis-commitments":
                yield seg[i + 1:]
                break
            if (base == "bb" or word in ("$BB_CLI", "${BB_CLI}") or word == os.environ.get("BB_CLI")) and seg[i + 1:i + 3] == ["personal-assistant", "commitments"]:
                yield seg[i + 3:]
                break


def _commitments_args_allowed(args):
    """Guest conversations may run chat-scoped commitments commands; the tool itself enforces readable(chat) via the bridge."""
    if not args or "--help" in args or "-h" in args:
        return True
    sub = args[0]
    if sub not in GUEST_COMMITMENTS_SUBCMDS:
        return False
    rest = args[1:]
    if "--owner" in rest:
        return False
    if sub in ("render", "post") and any(a == "--for" or a.startswith("--for=") for a in rest):
        return False
    if sub == "post" and not any(a == "--chat" or a.startswith("--chat=") for a in rest):
        return False
    return True


def commitments_problem(commands, paths, guest):
    """A guest conversation may use chat-scoped vallis-commitments commands (bridge enforces chat readability),
    never raw ledger/digest files, env overrides, global config (chats/set/recipients), or --owner/--for digests."""
    if not guest:
        return None
    for command in commands:
        if COMMITMENTS_RAW.search(command):
            return COMMITMENTS_REASON
        for cargs in _commitments_invocations(command):
            if not _commitments_args_allowed(cargs):
                return COMMITMENTS_REASON
    if any(COMMITMENTS_RAW.search(path) for path in paths):
        return COMMITMENTS_REASON
    return None
PRIVATE_REASON = ("This conversation works in its own folder: the owner's private folder (its notes, files and results) "
                  "is not available here, and nothing from it is sent to this chat. Tell the person it is not available here.")


def guard_settings():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guest-thread-guard.json")
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


TELEGRAM_REASON = ("This is a guest conversation: direct access to the My Telegram service, its socket, files, "
                   "or service commands is not available here. Use the My Telegram plugin tools (tg_account_*).")
TELEGRAM_CLIENT_DIR = "/etc/vallis-integrations-clients"
TELEGRAM_SOCKET = "/run/vallis-integrations/telegram.sock"
TELEGRAM_ROOTS = (
    "/etc/vallis-integrations", "/var/lib/vallis-integrations/telegram",
    "/var/lib/vallis-integrations/telegram-instances", "/opt/vallis-integrations/telegram-releases",
    "/run/credentials/vallis-tg.service", TELEGRAM_CLIENT_DIR,
)
# The health-only vallis-tg-status executable is not a match. Service unit names are.
TELEGRAM_COMMAND = re.compile(
    r"(?<![\w.-])(?:vallis-tg(?:@[a-z0-9-]*)?(?:\.service|\.socket)?|service\.main)(?![\w.-])"
    r"|\bVALLIS_TG_(?:SOCKET|STATE|DOWNLOADS|KEY_FILE|APP_CREDS)\b"
)
TELEGRAM_CREDENTIALS = re.compile(r"^/run/credentials/vallis-tg@[a-z0-9-]+\.service(?:/|$)")
TELEGRAM_SOURCE = re.compile(r"/(?:telegram-account/service|deploy/telegram-integration/install\.py)(?:/|$)")
TELEGRAM_PATH_SEPARATORS = re.compile(r"""[\s'"`=:,;|&<>()\[\]{}*?]+""")


def telegram_client_settings():
    # Hooks run as the BB UID even when provider launch does not preserve the BB environment.
    try:
        with open(os.path.join(TELEGRAM_CLIENT_DIR, f"{os.getuid()}.json")) as f:
            record = json.load(f)
            return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def telegram_problem(commands, paths, cwd, settings):
    """Check literal references, including paths in inline code and in arguments such as UNIX-CONNECT:/path."""
    def absolute(value):
        return isinstance(value, str) and os.path.isabs(value) and "\0" not in value

    def path_forms(path):
        # Check both spellings: /var/run, relative paths and symlinks should not hide a protected path.
        return {os.path.normpath(path), os.path.realpath(path)}

    binding = telegram_client_settings()
    protected = set(TELEGRAM_ROOTS)
    for socket in (TELEGRAM_SOCKET, binding.get("socketPath"), settings.get("telegramSocket"),
                   os.environ.get("VALLIS_TG_SOCKET")):
        if absolute(socket):
            forms = path_forms(socket)
            # A custom socket should live in a dedicated directory. Do not ban the filesystem root.
            protected.update(forms | {os.path.dirname(p) for p in forms})
    for extra in (binding.get("protectedPaths"), settings.get("telegramProtectedPaths")):
        if isinstance(extra, list):
            protected.update(p for p in extra if absolute(p))
    roots = {form for path in protected for form in path_forms(path)} - {"/", "//"}

    def reaches(raw):
        if not raw or "\0" in raw:
            return False
        return any(TELEGRAM_SOURCE.search(path) or TELEGRAM_CREDENTIALS.match(path)
                   or any(_inside(path, root) for root in roots)
                   for path in path_forms(os.path.join(cwd, os.path.expanduser(raw))))

    if reaches(cwd) or any(reaches(path) for path in paths):
        return TELEGRAM_REASON
    for command in commands:
        if TELEGRAM_COMMAND.search(command) or any(reaches(word) for word in TELEGRAM_PATH_SEPARATORS.split(command)):
            return TELEGRAM_REASON
        # Keep whole shell arguments too, e.g. a quoted socket path with spaces.
        try:
            words = shlex.split(command, posix=True)
        except ValueError:
            continue
        for word in words:
            value = re.split(r"[=:]", word, maxsplit=1)[-1]
            if TELEGRAM_COMMAND.search(word) or reaches(word) or (value != word and reaches(value)):
                return TELEGRAM_REASON
    return None


def private_problem(commands, paths, cwd, settings):
    """С76: a conversation in its own folder never reaches into the owner's folder, except the rule files named
    by setup.py (privateAllow). A conversation still inside the owner's folder (not moved yet) is not judged here."""
    root = settings.get("privateRoot")
    if not root:
        return None
    root = os.path.realpath(root)
    cwd = os.path.realpath(cwd or os.getcwd())
    if _inside(cwd, root):
        return None
    allowed = [os.path.realpath(a) for a in settings.get("privateAllow") or []]

    def reaches(raw):
        raw = raw.strip("'\"")
        if not raw or ("/" not in raw and not raw.startswith("~") and raw not in (".", "..")):
            return False
        full = os.path.realpath(os.path.join(cwd, os.path.expanduser(raw)))
        return _inside(full, root) and not any(_inside(full, a) for a in allowed)

    for path in paths:
        if reaches(path):
            return PRIVATE_REASON
    for command in commands:
        if root in command and not any(a in command for a in allowed):
            return PRIVATE_REASON
        try:
            words = shlex.split(command, posix=True)
        except ValueError:
            words = command.split()
        for word in words:
            for part in re.split(r"[=:,]", word):
                if reaches(part):
                    return PRIVATE_REASON
    return None


def data_dir_setting():
    """The BB data directory, written next to the hook by setup.py. Agents start hooks without BB variables."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guest-thread-guard.json")
    try:
        with open(path) as f:
            return json.load(f).get("dataDir") or ""
    except (OSError, ValueError):
        return ""


def open_ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5) if os.path.exists(path) else None


def calling_thread(event, bb):
    """The BB thread of this tool call: BB_THREAD_ID when the agent has it, else the agent session ID
    (Codex and Claude Code pass it to hooks) looked up in BB's own record of provider sessions."""
    thread = os.environ.get("BB_THREAD_ID")
    if thread:
        return thread
    session = event.get("session_id") or event.get("thread_id") or event.get("conversation_id")
    if not session or not bb:
        return None
    row = bb.execute("select thread_id from events where provider_thread_id=? limit 1", (str(session),)).fetchone()
    return row[0] if row else None


def cache_path(key):
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return os.path.join(base, f"bb-guest-guard-{os.getuid()}-{re.sub(r'[^A-Za-z0-9_.-]', '_', key)[:80]}.json")


def is_guest(event):
    """(guest?, data dir, calling thread, BB db). Unknown threads count as guests (only BB control closes then)."""
    data_dir = data_dir_setting()
    bb = open_ro(os.path.join(data_dir, "bb.db")) if data_dir else None
    # The thread always comes from BB's own record, never from the cache a guest could rewrite.
    thread = calling_thread(event, bb)
    if not thread or not bb:
        return True, data_dir, thread, bb
    path = cache_path(thread)
    try:
        with open(path) as f:
            cached = json.load(f)
        # Only "guest" is cached: claiming to be a guest gains nothing.
        if cached.get("guest") is True and time.time() - cached["at"] < CACHE_SECONDS:
            return True, data_dir, thread, bb
    except (OSError, ValueError, KeyError):
        pass
    guest = guest_thread(thread, data_dir)
    if guest:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"at": time.time(), "guest": True}, f)
    return guest, data_dir, thread, bb


def assistant_guest_closed(data_dir):
    """A personal assistant runs with the owner's own files: by default its guest conversations get no command
    line and no files outside the conversation's folder. The owner may open it ("assistantGuestShell": true)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guest-thread-guard.json")
    try:
        with open(path) as f:
            if json.load(f).get("assistantGuestShell") is True:
                return False
    except (OSError, ValueError):
        pass
    bridge = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db")) if data_dir else None
    row = bridge.execute("select value from state where key='rights:install-kind'").fetchone() if bridge else None
    return not row or json.loads(row[0]) != "employee"


def bound_as_guest(con, thread):
    row = con.execute("select value from state where key=?", ("group:thread:" + thread,)).fetchone()
    if not row:
        return False
    scope = json.loads(row[0])
    policy = con.execute("select value from state where key=?", (scope,)).fetchone()
    if not policy:
        return False
    value = json.loads(policy[0])
    if value.get("ownerTopic") or value.get("ownerSharedProject"):
        return False
    if value.get("privateChat"):
        return True
    # One rule with the bridge: a group with shared memory has only the owner in it. The bridge switches
    # the memory to "separate" as soon as anyone else appears there.
    return group_memory(con, value.get("chatId")) != "shared"


def group_memory(con, chat):
    for (raw,) in con.execute("select value from state where key like ?", (f"rights:%:group:{chat}",)):
        memory = json.loads(raw).get("memory")
        if memory:
            return memory
    kind = con.execute("select value from state where key='rights:install-kind'").fetchone()
    return "separate" if kind and json.loads(kind[0]) == "employee" else "shared"


WORK_TOOLS_REASON = ("Working tools are switched off for this group: the tool catalog and browser are unavailable. "
                     "Images, reactions, messages and the group's commitments are still available.")


# С136: the chat's data access, chosen by the owner in the bridge. «chat» — only this chat's context for everyone;
# «insiders» — data only in a turn where everyone writing has access (the bridge knows who wrote).
DATA_CHAT_REASON = ("This chat's data access is «Есть внешние: только этот чат»: the tool catalog, browser and knowledge base "
                    "are unavailable here for everyone, the owner too. Answer from this chat's context; offer to ask in a private chat. "
                    "Images, reactions, messages and the chat's commitments are still available.")
DATA_INSIDERS_REASON = ("This chat's data access is «Есть внешние: своим — всё»: data (catalog, browser, knowledge base) only when "
                        "everyone writing in this turn has access to you. Answer in the general view or offer to ask in a private chat.")


def working_tools_enabled(thread, data_dir, bb):
    return group_data_access(thread, data_dir, bb)[0]


def group_data_access(thread, data_dir, bb):
    """(working tools on, the chat's data access or None, whether the thread is the group's own conversation).
    Use live group settings for both the group thread and children; no guest-cache delay."""
    if not thread or not bb or not data_dir:
        return False, None, False
    con = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db"))
    if not con:
        return True, None, False  # Not a Telegram installation.

    def get(key):
        row = con.execute("select value from state where key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    seen = set()
    try:
        while thread and thread not in seen and len(seen) < 16:
            seen.add(thread)
            binding = get("group:thread:" + thread)
            policy = get(binding) if isinstance(binding, str) else None
            if isinstance(policy, dict):
                chat = policy.get("chatId")
                if type(chat) is int and chat < 0 and not policy.get("privateChat"):
                    bot = policy.get("botId") or get("bot:id")
                    settings = (get(f"rights:{bot}:group:{chat}") if type(bot) is int else None) or {}
                    data = settings.get("data") if settings.get("data") in ("internal", "insiders", "chat") else None
                    own = len(seen) == 1 and policy.get("threadId") == thread
                    if data == "chat":
                        return False, data, own
                    if data:
                        return True, data, own
                    value = settings.get("workingTools")
                    return (value if type(value) is bool else settings.get("who", "access") == "access"), None, own
            row = bb.execute("select parent_thread_id from threads where id=?", (thread,)).fetchone()
            thread = row[0] if row else None
        return thread is None, None, False
    finally:
        con.close()


def insiders_turn(thread):
    """The bridge says whether everyone writing in this conversation's current turn has access."""
    try:
        check = subprocess.run([os.environ.get("BB_CLI") or "bb", "telegram-projects", "check-data-access"],
                               capture_output=True, timeout=5, env={**os.environ, "BB_THREAD_ID": thread})
        return check.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def catalog_tool(tool):
    # BB aggregates agent tools under its MCP namespace; the catalog also has its own server on some clients.
    parts = tool.lower().split("__")
    name = parts[-1]
    if name.startswith(("tool_", "catalog_")):
        return True
    if parts[0] != "mcp" or len(parts) < 3:
        return False
    server = parts[1].replace("-", "_")
    # The unified search/get entries do not carry the family prefix in BB's shared namespace.
    return server in {"tool_catalog", "bb_tool_catalog"} or (server in {"bb", "bb_bridge"} and name in {"search", "get", "machine_status"})


def knowledge_tool(tool):
    """The owner's knowledge base (kb_*): closed by the chat's data access, not by the working tools switch."""
    parts = tool.lower().split("__")
    return len(parts) >= 3 and parts[0] == "mcp" and parts[1].replace("-", "_") in {"bb", "bb_bridge"} and parts[-1].startswith("kb_")


def working_tools_call(commands, event):
    if catalog_tool(str(event.get("tool_name") or "")):
        return True
    return any(args[:1] == ["tools"] or (args[:1] == ["browser-automation"] and "--help" not in args and "-h" not in args)
               for command in commands for args in (*bb_calls(command), *embedded_bb_calls(command)))


def unwrap_shell(words):
    """Codex runs commands as [bash, -lc, SCRIPT]: the guard checks SCRIPT itself."""
    if len(words) == 3 and os.path.basename(str(words[0])) in ("bash", "sh", "zsh") and words[1] in ("-c", "-lc"):
        return str(words[2])
    return None


def commands_of(tool_input):
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if isinstance(command, list):
        return [unwrap_shell(command) or shlex.join(map(str, command))]
    if isinstance(command, str):
        try:
            inner = unwrap_shell(shlex.split(command, posix=True))
        except ValueError:
            inner = None
        return [inner or command]
    return []


def paths_of(tool_input):
    if not isinstance(tool_input, dict):
        return []
    return [str(tool_input[k]) for k in ("file_path", "path", "notebook_path", "pattern") if k in tool_input]


def bb_calls(command):
    """Yields the full argument lists of every bb invocation in a shell command line."""
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        words = command.split()
    for i, word in enumerate(words):
        name = os.path.basename(word.strip("\"'"))
        if name == "bb" or word in ("$BB_CLI", "${BB_CLI}") or word == os.environ.get("BB_CLI"):
            rest = []
            for w in words[i + 1:]:
                if w in (";", "&&", "||", "|"):
                    break
                rest.append(w)
            yield rest


# bb called from code (python subprocess, node child_process, os.system): the shell parser does not see it.
EMBEDDED_BB = re.compile(r"""(?<![\w/.-])bb["']?\s*[,\s]\s*["']?([a-z][\w-]*)["']?(?:\s*[,\s]\s*["']?([a-z][\w-]*)["']?)?""")


SHELL_BB = re.compile(r"(?m)(^|[;&|(]\s*)(?:\S*/)?bb(?:\s[^;&|\n]*)?")


def embedded_bb_calls(command):
    """Yields [subcommand, action] for bb named inside code; shell-level calls are checked in full elsewhere.
    An over-wide match only refuses."""
    for m in EMBEDDED_BB.finditer(SHELL_BB.sub(r"\1", command)):
        yield [w for w in m.groups() if w]


def flag(args, name):
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


BARE_FLAGS = ("--json", "--parent-self", "--disabled", "--yes", "--clear-service-tier")


def positionals(args):
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a.startswith("--"):
            skip = "=" not in a and a not in BARE_FLAGS
            continue
        out.append(a)
    return out


class Scope:
    """The guest conversation's own reach: itself and its descendants, its project."""
    def __init__(self, thread, bb, data_dir):
        self.thread, self.bb, self.data_dir = thread, bb, data_dir
        self.authorized_schedule_edits = set()
        self.authorized_schedule_stops = set()   # may pause it, and nothing more
        row = bb.execute("select project_id from threads where id=?", (thread,)).fetchone() if bb and thread else None
        self.project = row[0] if row else None

    def owns(self, other):
        current, seen = other, set()
        while self.bb and current and current not in seen and len(seen) < 16:
            if current == self.thread:
                return True
            seen.add(current)
            row = self.bb.execute("select parent_thread_id from threads where id=?", (current,)).fetchone()
            current = row[0] if row else None
        return False

    def schedules(self):
        """Pending schedules of this conversation: on and with a next run; a one-off that already ran is not one."""
        con = open_ro(os.path.join(self.data_dir, "plugins", "automations", "data.db")) if self.data_dir else None
        rows = con.execute("select target_thread_id from automations where enabled=1 and next_run_at is not null"
                           ).fetchall() if con else []
        return sum(1 for (t,) in rows if t and self.owns(t))

    def recent_schedules(self, seconds=60):
        """Schedules of this conversation created within the last minute."""
        con = open_ro(os.path.join(self.data_dir, "plugins", "automations", "data.db")) if self.data_dir else None
        since = int((time.time() - seconds) * 1000)
        rows = con.execute("select target_thread_id from automations where created_at >= ?", (since,)).fetchall() if con else []
        return sum(1 for (t,) in rows if t and self.owns(t))

    def running_children(self):
        rows = self.bb.execute("select id from threads where parent_thread_id=? and status='active'", (self.thread,)).fetchall() if self.bb else []
        return len(rows)

    def owns_automation(self, automation):
        con = open_ro(os.path.join(self.data_dir, "plugins", "automations", "data.db")) if self.data_dir else None
        row = con.execute("select target_thread_id from automations where id=?", (automation,)).fetchone() if con else None
        return bool(row and row[0] and self.owns(row[0]))


# A guest uses BB within its own reach: its thread and subthreads, schedules that run in them, its project.
OWN_THREAD = {"wait", "output", "show", "get", "log", "messages", "stop", "tell", "read", "unread", "context", "history", "queue", "update"}
ELSEWHERE = ("--environment", "--new-environment", "--new-machine", "--machine", "--host", "--environment-provider")
RUN_ELSEWHERE = ("--script", "--script-file", "--environment", "--new-environment", "--host", "--working-directory",
                 "--interpreter", "--env-json", "--base-branch")


def limit(name, default):
    """Per-conversation limits, set next to the hook in guest-thread-guard.json."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guest-thread-guard.json")
    try:
        with open(path) as f:
            value = json.load(f).get(name)
        if isinstance(value, bool):
            return int(value)
        return value if isinstance(value, int) and value >= 0 else default
    except (OSError, ValueError):
        return default


BROWSER_REASON = ("This conversation can use an isolated headless browser only: "
                  "bb browser-automation open --backend local --headless --machine <host-id>. "
                  "Use that session in this thread. Desktop browsers are not available here.")


def browser_sessions(scope):
    if not scope.thread:
        return None
    try:
        call = subprocess.run([os.environ.get("BB_CLI") or "bb", "browser-automation", "list", "--thread", scope.thread, "--json"],
                              capture_output=True, text=True, timeout=5,
                              env={**os.environ, "BB_THREAD_ID": scope.thread})
        if call.returncode != 0:
            return None
        data = json.loads(call.stdout)
        if isinstance(data, dict) and data.get("ok") is True:
            data = data.get("data")
        return data if isinstance(data, list) and all(isinstance(s, dict) for s in data) else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def browser_allowed(args, scope):
    action = args[0] if args else ""
    if action not in {"open", "list", "run", "pages", "screenshot", "preview", "stop", "close"}:
        return False
    values = {"--thread", "--machine", "--backend"} if action == "open" else {"--thread"}
    switches = {"--json", "--headless"} if action == "open" else {"--json"}
    if action == "run":
        # The CLI resolves --script-file on the explicitly named host, not necessarily this workspace.
        values |= {"--script", "--timeout", "--timeout-ms"}
    elif action == "screenshot":
        values.add("--page")
    elif action == "preview":
        values |= {"--after-sequence", "--size"}
    opts, positional = {}, []
    it = iter(args[1:])
    for arg in it:
        if not arg.startswith("-"):
            positional.append(arg)
            continue
        key, eq, value = arg.partition("=")
        if key in opts:
            return False
        if key in switches and not eq:
            opts[key] = True
        elif key in values:
            val = value if eq else next(it, "")
            if not val or (not eq and val.startswith("--") and key != "--script"):
                return False
            opts[key] = val
        else:
            return False
    if "--thread" in opts and opts["--thread"] != scope.thread:
        return False
    if action == "open":
        return not positional and opts.get("--backend") == "local" and opts.get("--headless") is True and bool(opts.get("--machine"))
    sessions = browser_sessions(scope)
    if sessions is None:
        return False
    if action == "list":
        return not positional and all(s.get("backend") == "local" and s.get("threadId") == scope.thread for s in sessions)
    return len(positional) == 1 and any(s.get("id") == positional[0] and s.get("backend") == "local"
                                        and s.get("threadId") == scope.thread for s in sessions)


def guest_bb_allowed(args, scope):
    head = args[:2]
    # Help only describes commands; it changes nothing.
    if "--help" in args or "-h" in args or args[:1] == ["help"]:
        return True
    # Agent's own capabilities in guest conversations (owner principle 07.12):
    # open everything the agent can do (images, reactions, schedules, chat messages, commitments for readable chats,
    # tool catalog, isolated headless browser, transcription); keep closed only OTHER people's data, owner's private
    # data/secrets/Chrome/Mac/KB, and installation/BB management.
    if args[:1] == ["status"] or head in (
        ["voice", "transcribe"],
        ["telegram-projects", "search-history"], ["telegram-projects", "send"], ["telegram-projects", "topic"],
        ["telegram-projects", "delete"], ["telegram-projects", "edit"],   # С80, С82: bridge checks whose message it is
        ["telegram-projects", "react"],                                   # reactions: bridge checks chat rights
        ["telegram-projects", "bind-schedule"],                           # Д4: bridge binds to verified turn author
        ["telegram-projects", "intro"],      # С136: the introduction into this chat only, by its data access value
        ["telegram-projects", "ask-outcome"],  # С137: the outcome under the owner's own answered question
        ["skill", "list"], ["skill", "show"],
        ["image-gen", "generate"], ["image-gen", "edit"], ["image-gen", "status"],
        ["image-gen", "services"], ["image-gen", "retry"], ["image-gen", "cancel"],
        ["tools", "search"], ["tools", "get"], ["tools", "describe"], ["tools", "call"], ["tools", "run"], ["tools", "machines"],
    ):
        return True
    if args[:1] == ["browser-automation"]:
        allowed = browser_allowed(args[1:], scope)
        if not allowed:
            scope.reason = BROWSER_REASON
        return allowed
    if args[:1] == ["local-transcribe"]:
        return True
    if len(head) == 2 and head[0] == "thread":
        if head[1] in ("spawn", "create"):
            if scope.running_children() >= limit("maxRunningSubthreads", 3):
                scope.reason = SUBTHREADS_REASON.format(n=limit("maxRunningSubthreads", 3))
                return False
            parent = "--parent-self" in args or scope.owns(flag(args, "--parent-thread") or "")
            project = flag(args, "--project")
            elsewhere = any(f in args or flag(args, f) for f in ELSEWHERE)
            if parent and not elsewhere and (project is None or project == scope.project):
                return True
            scope.reason = SPAWN_REASON.format(project=scope.project or "<this conversation's project>")
            return False
        if head[1] == "update" and (flag(args, "--parent-thread") or "--clear-parent-thread" in args):
            # A guest may rename its own threads, never move them out of its conversation.
            return scope.owns(flag(args, "--parent-thread") or "") and "--clear-parent-thread" not in args and \
                all(scope.owns(t) for t in positionals(args[2:]) if t.startswith("thr_"))
        if head[1] in OWN_THREAD:
            targets = [a for a in positionals(args[2:]) if a.startswith("thr_")]
            named = flag(args, "--thread")
            if named:
                targets.append(named)
            # Without a thread ID the command acts on the calling thread itself.
            if not targets and not positionals(args[2:]):
                return True
            return bool(targets) and all(scope.owns(t) for t in targets)
        return False
    if head == ["personal-assistant", "tools"]:
        # С43: a guest sees what it can apply here — only the guest view, no installation details.
        return args[2:] == ["--guest"]
    if head == ["personal-assistant", "team"]:
        # С94: who does what — the guest view, without accounts and connections; pause and resume stay the owner's.
        return args[2:] == ["--guest"]
    if head == ["personal-assistant", "case"]:
        # С65: a guest keeps the cases of its own chat; the command itself refuses another chat's case, and --all.
        return "--all" not in args
    if head == ["personal-assistant", "commitments"]:
        # Д5: chat-scoped commitments; commitments_problem enforces subcommand/flag rules and the tool enforces readable(chat).
        return _commitments_args_allowed(args[2:])
    if head == ["personal-assistant", "trace"]:
        # Mycelium step 1: a guest appends a trace of its own place and finds what its place may see; the command decides.
        return True
    if head == ["thread-cleanup", "task"]:
        # A guest marks only its own task sub-threads open or closed.
        targets = [a for a in positionals(args[2:]) if a.startswith("thr_")]
        return "--self" in args or (bool(targets) and all(scope.owns(t) for t in targets))
    if head[:1] == ["thread-cleanup"]:
        return False
    if len(head) == 2 and head[0] == "automation":
        # A schedule that spawns a new thread on each run would start outside the guest conversation.
        if any(f in args or flag(args, f) for f in RUN_ELSEWHERE):
            return False
        project = flag(args, "--project")
        # С141: --project only says where a schedule is stored. One that followed its conversation from another project
        # stays stored there, so commands on named schedules are decided by ownership below; new ones stay at home.
        if project is not None and project != scope.project and head[1] in ("create", "list"):
            return False
        target = flag(args, "--target-thread")
        # The bridge delivers a schedule's result back to the topic or chat where it was set; "guestSchedules": false turns them off.
        if head[1] in ("create", "resume", "run") and limit("guestSchedules", 1) != 1:
            return False
        # No cap on schedules (owner, 23.11: "why limit?"); a burst only tells the owner once, see schedule_alert.
        if head[1] in ("create", "list"):
            return bool(target) and scope.owns(target)
        ids = positionals(args[2:])
        # For a bound edit the author controls the schedule, not the existing target. Forcing a run
        # still acts in the target conversation, and choosing a new target still requires reach there.
        edits = scope.authorized_schedule_edits if head[1] in {"update", "delete", "pause", "resume"} else set()
        if head[1] == "pause":
            edits = edits | scope.authorized_schedule_stops
        return (bool(ids) and all(a in edits or scope.owns_automation(a) for a in ids)
                and (target is None or scope.owns(target)))
    return False


SCHEDULE_EDIT_REASON = ("Only the person who requested this bound schedule or the owner can change or delete it. "
                        "Their current Telegram request could not be verified.")
# The bridge's own words for a schedule whose place the owner named: they say whom to ask.
OWNER_PLACE = "schedule_place_by_owner: "
SCHEDULE_MUTATIONS = {"update", "delete", "pause", "resume", "run"}
SCHEDULE_ID = re.compile(r"auto_[a-zA-Z0-9_-]{1,120}")


def schedule_mutations(commands):
    return [args for command in commands for args in (*bb_calls(command), *embedded_bb_calls(command))
            if args[:1] == ["automation"] and len(args) > 1 and args[1] in SCHEDULE_MUTATIONS
            and args[2:] not in (["--help"], ["-h"])]


def bound_schedule_problem(commands, mutations, scope):
    # The binding follows the automation ID, regardless of the caller or current target thread.
    if not scope.data_dir:
        return None
    bridge = open_ro(os.path.join(scope.data_dir, "plugins", "telegram-projects", "data.db"))
    if not bridge:
        return None
    try:
        for args in mutations:
            # С147: a participant may stop a schedule made at their request even when the owner named its place. A pause can
            # be undone, so only it asks for the narrower right, and that right is remembered apart from the right to edit.
            stop = args[1] == "pause"
            granted = scope.authorized_schedule_stops if stop else scope.authorized_schedule_edits
            ids = positionals(args[2:])
            if not ids or any(not SCHEDULE_ID.fullmatch(a) for a in ids):
                return SCHEDULE_EDIT_REASON
            for automation in ids:
                if automation in granted or automation in scope.authorized_schedule_edits:
                    continue
                bound = bridge.execute("select 1 from state where key glob ? limit 1",
                                       ("schedule:req:*:" + automation,)).fetchone()
                if not bound:
                    continue
                if not scope.thread or any(overrides_identity(command) for command in commands):
                    return SCHEDULE_EDIT_REASON
                check = subprocess.run([os.environ.get("BB_CLI") or "bb", "telegram-projects", "check-schedule-edit", automation,
                                        *(["--stop"] if stop else [])],
                                       capture_output=True, text=True, timeout=5, env={**os.environ, "BB_THREAD_ID": scope.thread})
                if check.returncode != 0:
                    said = (check.stderr or "").strip()
                    return (said.startswith(OWNER_PLACE) and said[len(OWNER_PLACE):].strip()) or SCHEDULE_EDIT_REASON
                granted.add(automation)
        return None
    finally:
        bridge.close()


ALERTS = "guest-thread-guard-alerts.jsonl"


def schedule_alert(scope):
    """A guest sets a schedule: it always goes through. Past the thresholds (pending on one conversation, or new
    within a minute; settings warnSchedules and warnSchedulesPerMinute) one line is added next to the hook; the
    platform plugin tells the owner once. The next line for this conversation comes only after it fell below."""
    try:
        pending, recent = scope.schedules() + 1, scope.recent_schedules() + 1
        over = pending > limit("warnSchedules", 50) or recent > limit("warnSchedulesPerMinute", 10)
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ALERTS)
        last = None
        if os.path.exists(path):
            with open(path) as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if entry.get("conversation") == scope.thread:
                        last = entry.get("state")
        state = "over" if over else "below"
        if (state == "over" and last != "over") or (state == "below" and last == "over"):
            with open(path, "a") as f:
                f.write(json.dumps({"at": int(time.time() * 1000), "conversation": scope.thread, "state": state,
                                    "pending": pending, "perMinute": recent}) + "\n")
    except Exception:
        pass  # the warning never stands in the way of the schedule


def overrides_identity(command):
    """BB tools learn the calling conversation from BB_THREAD_ID; a guest may not pose as another thread."""
    return bool(re.search(r"\bBB_(THREAD|PROJECT|ENVIRONMENT)_ID\b\s*=|\benv\b[^|;&]*\s-u\s*BB_|\bunset\s+BB_", command))


READERS = {"cat", "head", "tail", "sed", "rg", "grep", "ls", "wc"}


def reads_skills_only(text, data_dir):
    """BB skills are instructions for every agent: a guest may read them, nothing else in the data folder."""
    try:
        words = shlex.split(text, posix=True)
    except ValueError:
        return text, False
    if not words or os.path.basename(words[0]) not in READERS or ".." in text or any(
            w.startswith(("-i", "--in-place")) or ">" in w or w in ("|", ";", "&&", "||", "&") or "$(" in w or "`" in w
            for w in words[1:]):
        return text, False
    skills = re.compile(re.escape(data_dir.rstrip("/")) + r"/runtime/global-skills/[0-9a-f]{16,}/skills/[\w.-]+(?:/[\w.*-]+)*/?")
    return skills.sub("", text), True


def touches_data_dir(text, data_dir):
    if data_dir and data_dir.rstrip("/") in text:
        rest, reader = reads_skills_only(text, data_dir)
        if not reader or data_dir.rstrip("/") in rest:
            return True
        text = rest
    return bool(re.search(r"(^|[/\s'\"])(\.bb-[\w.-]+|bb\.db|thread-storage)([/\s'\"]|$)", text))


def guest_thread(thread, data_dir):
    """The same definition for other platform code: is this BB thread a guest conversation?"""
    bb = open_ro(os.path.join(data_dir, "bb.db"))
    bridge = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db"))
    current, seen = thread, set()
    while bb and current and current not in seen and len(seen) < 8:
        seen.add(current)
        if bridge and bound_as_guest(bridge, current):
            return True
        row = bb.execute("select parent_thread_id from threads where id=?", (current,)).fetchone()
        current = row[0] if row else None
    return not bb


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--working-tools":
        _, _, thread, data_dir = sys.argv
        bb = open_ro(os.path.join(data_dir, "bb.db"))
        try:
            print("allowed" if working_tools_enabled(thread, data_dir, bb) else "denied")
        finally:
            if bb:
                bb.close()
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "--thread":
        print("guest" if guest_thread(sys.argv[2], sys.argv[3]) else "owner")
        return 0
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    tool_input = event.get("tool_input") or {}
    commands, paths = commands_of(tool_input), paths_of(tool_input)
    work_tools = working_tools_call(commands, event)
    knowledge = knowledge_tool(str(event.get("tool_name") or ""))
    if not commands and not paths and not work_tools and not knowledge:
        return 0
    try:
        guest, data_dir, thread, bb = is_guest(event)
    except Exception:
        guest, data_dir, thread, bb = True, data_dir_setting(), None, None
    if work_tools or knowledge:
        try:
            enabled, data, own = group_data_access(thread, data_dir, bb)
        except (OSError, sqlite3.Error, ValueError, AttributeError):
            enabled, data, own = False, None, False
        if data == "chat" or (work_tools and not enabled):
            print(DATA_CHAT_REASON if data == "chat" else WORK_TOOLS_REASON, file=sys.stderr)
            return 2
        # A subthread is the agent's own work: its result comes back through the group's conversation, where the rule holds.
        if data == "insiders" and own and not insiders_turn(thread):
            print(DATA_INSIDERS_REASON, file=sys.stderr)
            return 2
    problem = (secrets_problem(commands, paths, guest) or browser_problem(commands, paths, guest)
               or commitments_place_problem(commands)
               or commitments_problem(commands, paths, guest))
    if not problem and guest:
        settings = guard_settings()
        cwd = event.get("cwd") or os.getcwd()
        workdir = tool_input.get("workdir") if isinstance(tool_input, dict) else None
        command_cwd = os.path.join(cwd, workdir) if isinstance(workdir, str) and workdir else cwd
        problem = (telegram_problem(commands, paths, command_cwd, settings)
                   or private_problem(commands, paths, cwd, settings))
    if problem:
        print(problem, file=sys.stderr)
        return 2
    try:
        scope = Scope(thread, bb, data_dir)
    except (sqlite3.Error, ValueError, AttributeError):
        scope = Scope(thread, None, data_dir)
    mutations = schedule_mutations(commands)
    if mutations:
        try:
            problem = bound_schedule_problem(commands, mutations, scope)
        except (OSError, sqlite3.Error, ValueError, AttributeError, subprocess.TimeoutExpired):
            problem = SCHEDULE_EDIT_REASON
        if problem:
            print(problem, file=sys.stderr)
            return 2
    if not guest:
        return 0
    if assistant_guest_closed(data_dir):
        cwd = os.path.realpath(event.get("cwd") or os.getcwd())
        outside = [p for p in paths if os.path.isabs(p) and not os.path.realpath(p).startswith(cwd + os.sep)]
        if commands or outside:
            print(ASSISTANT_REASON, file=sys.stderr)
            return 2
    scope.reason = None
    for command in commands:
        if (any(not guest_bb_allowed(args, scope) for args in bb_calls(command))
                or any(not guest_bb_allowed(args, scope) for args in embedded_bb_calls(command))
                or touches_data_dir(command, data_dir)
                or overrides_identity(command)):
            print(scope.reason or BLOCK_REASON, file=sys.stderr)
            return 2
    for command in commands:
        for args in [*bb_calls(command), *embedded_bb_calls(command)]:
            if args[:2] == ["automation", "create"]:
                schedule_alert(scope)
    for path in paths:
        if touches_data_dir(path, data_dir):
            print(BLOCK_REASON, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
