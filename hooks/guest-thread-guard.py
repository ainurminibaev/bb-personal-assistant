#!/usr/bin/env python3
"""Guest thread guard: a PreToolUse hook for Codex and Claude Code.

A thread that talks to a group or to a person other than the owner is a guest thread. It keeps
every skill, MCP server, project file and command of the assistant or employee, but it does not
manage BB itself: it cannot list, read or steer other threads and cannot open the BB data
directory. The conversation archive is read through the bridge's own reading tool.
The My Telegram service is reached through the plugin, not directly from guest commands.

A thread is a guest when it, or one of its ancestors, is bound by the Telegram bridge to a group
topic or a person's private chat. Topics the owner uses alone stay with the owner. A conversation of
another channel of the bridge (Bitrix24, MAX) is always a guest, and so is one whose record this
guard does not understand: only what is known to be the owner's is the owner's.

The hook checks commands, not intentions. It is paired with a rule in the agent instructions
and with scenario checks; it is a boundary of ordinary use, not a wall.

Exit 0 allows the call. Exit 2 blocks it; the reason on stderr goes back to the agent.
"""
import os
import sys
if __name__ == "__main__":   # modules come from Python itself, never from a file somebody put beside this one
    sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != os.path.dirname(os.path.realpath(__file__))]
import fnmatch
import functools
import glob
import hashlib
import io
import itertools
import json
import re
import select
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import time

CACHE_SECONDS = 60
ASSISTANT_REASON = ("This is a guest conversation of a personal assistant: no command line and no files outside "
                    "this conversation's folder. The owner can allow it; tell the person it is not available here.")
SUBTHREADS_REASON = ("This conversation already has {n} subthreads working at once — the limit that keeps the server "
                     "responsive. Wait until one finishes (`bb thread wait <id>`), then start the next; tell the person it is queued.")
SPAWN_REASON = ("In this guest conversation a subthread starts only as its own child, in this conversation's project, on this "
                "machine, on Codex or Claude Code: `bb thread spawn --parent-self --project {project} --prompt …` (no --host, "
                "--environment or other places). Its result comes back to this thread. Run it again in this form.")
BLOCK_REASON = ("This is a guest conversation: BB only within its own thread, subthreads and schedules; no other conversations. "
                "Start a subthread with `bb thread spawn --parent-self --prompt …` (its result comes back to this thread). "
                "Earlier messages: `bb telegram-projects search-history`. To let the owner know: `bb telegram-projects send --person owner`. "
                "Tell the person what is not available here.")
SECRETS_REASON = ("Credentials are used only through vallis-secret (run, file, list); the store folder and the age key "
                  "are not read directly, and values are never printed. See the secrets-store skill.")
GUEST_SECRETS_REASON = ("This is a guest conversation: credentials are not used or shown here, only `vallis-secret list`"
                        "{named}. Tell the person plainly that this work is not available in this chat and that the agent's owner "
                        "decides about it: ask the owner, or the curator to pass it on.")
LATER_REASON = ("In this turn a message to a subthread goes at once, by one plain command: `bb thread tell <thread> '<text>'` or "
                "`bb thread spawn --parent-self …`, the text itself or `--message-file`/`--prompt-file`, without a time, a queue, the background or anything to wait for "
                "in the same call. For later set a reminder here: `bb automation create --project \"$BB_PROJECT_ID\" --target-thread \"$BB_THREAD_ID\" "
                "--name <what> --in <time> --prompt <what to do>`. Do it silently, without naming commands to the person.")
OWN_QUEUE_REASON = ("In a group a conversation leaves itself a message for later as a reminder: `bb automation create --project \"$BB_PROJECT_ID\" --target-thread "
                    "\"$BB_THREAD_ID\" --name <what> --in <time> --prompt <what to do>` (or `--at`). It keeps who asked, so the work goes on with their rights; a message "
                    "in the queue would not. A turn a schedule started moves that schedule instead: `bb automation update <id> --at …`. One that waits there already is deleted and set anew this way. Do it silently, without naming commands to the person.")
WATCH_REASON = ("In a guest conversation `bb personal-assistant watch` waits for an answer in this very chat only: "
                "`watch add --chat {chat} --mode shared --until …` (for this conversation or its own subthread), `watch list`, "
                "`watch read <id>`, `watch cancel <id>`, `watch mode <id> --now` or `--every 30m` or `--at <time>`. For an answer from another chat ask the owner in their own conversation.")
SCHEDULE_REASON = ("This is a guest conversation: only its own schedules. List them: `bb automation list --target-thread {thread}` "
                   "(without --project); look at one: `bb automation show <id> --project <project>` with the ID written out. A schedule bound to another "
                   "conversation is managed there. One that runs a program is not in the list: its ID may be in the messages where it was set "
                   "(`bb telegram-projects search-history '<its name>'`), or ask the person for it. Whoever asked for it manages it here "
                   "themselves — how often it runs, pause, deletion: run the command, do not ask the owner first.")
SCHEDULE_CREATE_REASON = ("In a guest conversation a schedule is made for this conversation only: `bb automation create --project {project} "
                          "--target-thread {thread} --name … --in 1h --prompt …` (or --at, --cron with --timezone). Run it again in this form.")
SCHEDULE_AGENT_REASON = ("This schedule runs a script. Its name, how often it runs, pause and deletion are open to whoever asked for it; to have the agent do the "
                         "work instead, name this conversation: `--target-thread \"$BB_THREAD_ID\"`. The script itself is changed by the owner.")
SCHEDULE_KEYS_REASON = ("This schedule's settings may hold keys, so in a guest conversation they are not shown. How it went: `bb automation runs <id> --project <project>`. "
                        "How often it runs is set anew with `bb automation update <id> --cron … --timezone …`.")
GUEST_SECRETS_DIR = "/etc/vallis-guest-guard"   # <uid>.json, written by the installation as root
SECRET_PATHS = re.compile(r"(vallis/age\.key|vallis/secrets(?:[/\s'\"]|$)|vallis/admin\.key|\bSOPS_AGE_KEY(?:_FILE)?\b)")
SERVER_REASON = "This is a guest conversation: BB answers here only to the `bb` command, not at its address."
KEY_FILES = re.compile(r"(?:^|[\s'\"=/~}:@<(])\.secrets(?:[/\s'\")]|$)|/\.s(?:e(?:c(?:r(?:e(?:ts?)?)?)?)?)?[*?\[]")   # keys of the installation kept as files
SECRET_TOOL = re.compile(r"(?:^|[\s;&|(/`'\"])vallis-secret\s+([a-z-]+)")


SECRET_RUN = re.compile(r"(?:^|[\s;&|(/`'\"])vallis-secret\s+run\s+((?:[A-Za-z][\w.-]*\s+)+)--\s+(\S+)")


SECRET_OPEN = re.compile(r"(?:^|(?<=[\s;&|(/`]))vallis-secret\s+(?:list|--help|-h)(?![\w-])|\b(?:which|command -v)\s+vallis-secret(?=\s*(?:$|[;&|\n]|\)[\x22']?\s*(?:$|[;&|\n\]])))")
SECRET_PROGRAMS = {"python3", "python", "node", "curl"}   # what works with a key; a shell would show it


def links_of(event):
    given = event.get("tool_input")
    found, left = [], [given]
    while left:
        one = left.pop()
        if isinstance(one, dict):
            found += [str(v) for k, v in one.items() if str(k).lower() in ("url", "urls", "uri", "endpoint", "href", "link")]
            left += one.values()
        elif isinstance(one, list):
            left += one
    return found


def server_problem(texts):
    """A guest turn: this BB is asked by its command."""
    own = {"38886", "38887", "38888", *filter(None, [os.environ.get("BB_HOST_DAEMON_PORT")]), *re.findall(r":(\d{2,5})(?=/|$)", os.environ.get("BB_SERVER_URL") or "")}
    ports = "(?:%s)" % "|".join(sorted(map(re.escape, own)))
    named = re.compile(r"\bBB_(?:SERVER_URL|HOST_DAEMON_PORT)\b|(?::|,\s*|\bport\b\W{0,4})" + ports + r"(?!\w)", re.I)
    here, port = re.compile(r"\blocalhost\b|\b127\.\d|(?<![\w:])::1\b|\b0\.0\.0\.0\b|//0(?=[:/])|\bhostname\b|/dev/(?:tcp|udp)\b", re.I), re.compile(r"(?<!\w)" + ports + r"(?!\w)")
    for text in texts:
        text = re.sub(r"""['"\\]""", "", text)
        if named.search(text) or here.search(text) and port.search(text):
            return SERVER_REASON
    return None


def secrets_problem(commands, paths, guest, named=()):
    """Everyone: no direct reading of the store or the age key. A guest turn: vallis-secret list, and run only with the
    keys the installation names for guest conversations (guest_secrets)."""
    for command in commands:
        uses = SECRET_TOOL.findall(command)
        if guest:
            # However it is written — quoted, split over lines, put together in code — only the two known forms are open.
            known = SECRET_RUN.sub(lambda m: " " if set(m.group(1).split()) <= set(named) and os.path.basename(m.group(2).strip("'\"")) in SECRET_PROGRAMS else m.group(0),
                                   bare(expand_known(command)))
            known = SECRET_OPEN.sub(" ", known)
            # VALLIS_SECRET_OUTPUT is for connections: with it `run` does not cover the value in what the program prints.
            if any(name in re.sub(r"""['"\\]""", "", form) for form in (known, joined_names(known)) for name in ("vallis-secret", "VALLIS_SECRET")):
                return GUEST_SECRETS_REASON.format(named=" and `vallis-secret run <name> -- <command>` for: " + ", ".join(named) if named else "")
        rest = SECRET_TOOL.sub(" ", command) if uses else command
        if SECRET_PATHS.search(rest) or guest and any(KEY_FILES.search(form) for form in (expand_known(rest), re.sub(r"""['"\\]""", "", rest))):
            return SECRETS_REASON
    if any(SECRET_PATHS.search(p) or guest and KEY_FILES.search(p) for p in paths):
        return SECRETS_REASON
    return None


BROWSER_REASON = ("The browser profile (cookies, sign-ins) is used only through vallis-browser; its folder is not read "
                  "or copied directly. See the persistent-browser skill.")
GUEST_BROWSER_REASON = ("In a guest conversation your own browser works through its command only: vallis-browser open, snapshot, text, click, type, "
                        "select, press, back, wait, fill, login, mail, screenshot, logins, close — also from a loop or a script. "
                        "See the persistent-browser skill.")
BROWSER_PATHS = re.compile(r"(vallis/browser(?:[/\s'\"]|$)|vallis/(?:browser-allow-hosts|mail-api|egress\.json)|vallis-browser-\d|/var/lib/(?:private/)?vallis-browser|session-cookies\.json)")
BROWSER_TOOL = re.compile(r"(?:^|[\s;&|(/`'\"])vallis-browser(?:\s|$)")


BROWSER_INSIDE = re.compile(r"_(?:fill|login)-env|(?<![\w.-])_mail(?!\w)|\b(?:runpy|run_path|SourceFileLoader|importlib|import\s+imp|start_new_session|preexec_fn|systemd-run|setsid|unshare|nsenter)\b|--daemon"
                            r"|\b(?:exec|compile)\s*\(|(?:^|[\n;&|(]\s*)(?:(?:exec|sudo|su)\s|at\s+(?:now|-)|batch(?=\s*(?:$|[<;|])))|\benv\s+-|\bBB_(?:THREAD_ID|CLI)\b"
                            r"|(?<![\w${])(?:PATH|PYTHON\w*|LD_\w+|VALLIS_\w+|BASH_ENV)\+?=")


def browser_problem(commands, paths, guest):
    """Everyone: the profile only through vallis-browser. A guest turn (С152): through its command; what the command gives to
    a guest it decides itself (own tabs, no --bind and the like). Whether the chat has working tools is asked before this."""
    for command in commands:
        if BROWSER_PATHS.search(command) or guest and BROWSER_PATHS.search(joined_names(command)):
            return BROWSER_REASON
        if guest and "vallis-browser" in re.sub(r"""['"\\]""", "", command + "\n" + joined_names(command)) and BROWSER_INSIDE.search(command):
            return GUEST_BROWSER_REASON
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


def installation_list():
    """What the installation says about guest conversations: a file of root that this account cannot write, so neither the
    agent nor a file in a conversation's folder adds to it. No file: nothing is said. ValueError: it says nothing certain."""
    try:
        with open(os.path.join(GUEST_SECRETS_DIR, f"{os.getuid()}.json")) as f:
            if any(info.st_uid != 0 or info.st_mode & 0o022 for info in (os.fstat(f.fileno()), os.stat(GUEST_SECRETS_DIR))):
                raise ValueError("not root's own file")
            said = json.load(f)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    if not isinstance(said, dict):
        raise ValueError("not an object")
    return said


def guest_secrets():
    """The keys guest conversations may use here. No list, no keys."""
    try:
        names = installation_list().get("guestSecrets")
        return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
    except (OSError, ValueError):
        return []


NAMED = {}   # this call's thread: the commands named for it, or None


def guest_threads():
    """{thread: commands}: conversations people write to from another program, which signs for them. Whoever writes there is
    not known, so such a conversation is a guest one, and of the working tools it has the named commands and connections only."""
    said = installation_list().get("guestThreads", {})
    if not isinstance(said, dict) or not all(re.fullmatch(r"thr_\w+", str(one)) and isinstance(names, list) and all(
            isinstance(n, str) and re.fullmatch(NAMED_TOOL, n) for n in names) for one, names in said.items()):
        raise ValueError("guestThreads")
    return said


def any_guest_threads():
    named, certain = threads_named()
    return bool(named) or not certain


def threads_named():
    """(guest_threads() for a call, whether that is all the list says). An entry that is wrong opens no command, and does not give
    the conversation the owner's rights: whatever looks like a thread anywhere in the file is a guest one."""
    try:
        with open(os.path.join(GUEST_SECRETS_DIR, f"{os.getuid()}.json"), "rb") as f:
            text = f.read().replace(b"\0", b"").decode("utf-8", "replace")   # in another encoding the numbers are still there
    except (FileNotFoundError, NotADirectoryError):
        return {}, True
    except OSError:
        return {}, False
    certain = "guestthr" not in text.lower()   # cut short there, it may have named any conversation
    try:
        text, certain = json.dumps(json.loads(text)), True
    except ValueError:
        pass
    seen = {one.lower() for one in re.findall(r"thr_\w+", text, re.I)}
    # A slip of the hand leaves the file whole; one cut short may have named more conversations, or this number to its end.
    whole = text.rstrip().endswith("}") and all(text.count(one) == text.count(other) for one, other in ("{}", "[]"))
    try:
        said = installation_list().get("guestThreads")
    except (OSError, ValueError):
        said = None
    right = {one: names for one, names in said.items() if re.fullmatch(r"thr_\w+", one) and isinstance(names, list)
             and all(isinstance(n, str) and re.fullmatch(NAMED_TOOL, n) for n in names)} if isinstance(said, dict) else {}
    return {**dict.fromkeys(seen, []), **right}, certain or bool(seen) and whole


def named_guest(thread, bb):
    """The commands named for this thread or the one it works for; None — it is not one of these conversations. While the list
    cannot be read, a conversation the bridge has no record of may be one of them, so it is one."""
    if thread not in NAMED:
        named, certain = threads_named()
        found = next((named[one] for one in (line_of(thread, bb)[0] if named else ()) if one in named), None)
        if found is None and not certain and thread:
            try:
                recorded = any_of_line(thread, data_dir_setting(), lambda con, one: Place(con, one).bound or any(
                    json.loads(value).get("threadId") == one for (value,) in con.execute("select value from state where key glob 'chat:binding:*'")))
            except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError):
                recorded = False
            found = None if recorded else []
        NAMED[thread] = found
    return NAMED[thread]


COMMAND_NAME = r"[\w+-][\w.+-]*"
NAMED_TOOL = COMMAND_NAME + r"|connection:[\w-]+"   # a direct connection (MCP) by its name in the agent's settings


def organisation_tools(allowed=None):
    """{"commands", "sockets", "keyFiles"}, less the commands `allowed` in this conversation by name: the organisation's own working tools, named by its installation. Commands and
    sockets are open where the chat's working tools are; a key file is for the command, not for a guest conversation."""
    said = installation_list().get("workTools", {})
    if not isinstance(said, dict) or set(said) - {"commands", "sockets", "keyFiles", "gitRemotes"}:
        raise ValueError("workTools")
    found = {}
    for kind in ("commands", "sockets", "keyFiles", "gitRemotes"):
        names = said.get(kind, [])
        right = {"commands": COMMAND_NAME, "gitRemotes": r"[^\s-]\S*"}.get(kind, r"/[^\0\n]*[^\0\n/]")
        if not isinstance(names, list) or not all(isinstance(n, str) and re.fullmatch(right, n) for n in names):
            raise ValueError(f"workTools.{kind}")
        found[kind] = names
    return {**found, "commands": [n for n in found["commands"] if n not in (allowed or ())]}


def organisation_check(folders):
    """What the acceptance has to name: a list that cannot be read, a command that is not there, a key where agents search."""
    try:
        found, threads = organisation_tools(), guest_threads()
    except (OSError, ValueError) as error:
        return {"count": 0, "tools": {}, "unreadable": True, "wrong": [f"список рабочих инструментов не читается: {error}"]}
    search = os.pathsep.join([os.environ.get("PATH") or os.defpath, "/usr/local/bin", os.path.expanduser("~/.local/bin")])
    wrong = [f"команды {name} нет на этом сервере" for name in found["commands"] if not shutil.which(name, path=search)]
    wrong += [f"файл с ключом {key} лежит в рабочей папке агента" for key in found["keyFiles"]
              if any(_inside(os.path.realpath(key), os.path.realpath(folder)) for folder in folders)]
    wrong += [f"команда {name} открыта треду {one}, но её нет среди рабочих инструментов" for one, names in threads.items()
              for name in names if name not in found["commands"] and not name.startswith("connection:")]
    return {"count": sum(map(len, found.values())), "tools": found, "threads": threads, "wrong": wrong}


def organisation_command(text, names, shell=True):
    """Does the line run one of the commands, by its name or its path? What the line only says does not count."""
    if not names:
        return False
    text = expand_known(bare(text)) if shell else joined_names(text)
    return bool(re.search(r"(?<![\w.+-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w+-]|\.\w)", re.sub(r"""['"\\]""", "", text)))


def organisation_places(found):
    """(what the switch of the working tools closes, the key files): with the folder made for a socket, and where a command lies."""
    work = {form for path in found["sockets"] for form in (os.path.normpath(path), os.path.realpath(path))}
    work |= {os.path.dirname(path) for path in work if re.match(r"/run/(?!user/\d+/[^/]+$)[^/]+/", path)}
    search = os.pathsep.join([os.environ.get("PATH") or os.defpath, "/usr/local/bin", os.path.expanduser("~/.local/bin")])
    for name in found["commands"]:
        path = shutil.which(name, path=search)
        if path:
            work.add(path)
            real = os.path.realpath(path)
            if os.path.dirname(real) not in {os.path.realpath(p) for p in ("/bin", "/usr/bin", "/usr/sbin")}:
                work.add(real)   # not a common interpreter behind the name
    return work, {form for path in found["keyFiles"] for form in (os.path.normpath(path), os.path.realpath(path))}


# --- the keys of the connections ---------------------------------------------------------------------------------------
# The credentials store with its key, the installation's keys and what the usual programs keep of theirs.
KEY_PLACES = (".secrets", ".config/git/credentials", ".azure", ".vault-token", ".cargo/credentials", ".cargo/credentials.toml", ".config/vallis", ".local/share/vallis", ".netrc", ".git-credentials", ".config/gh/hosts.yml", ".config/rclone", ".aws", ".gnupg",
              ".kube", ".docker/config.json", ".config/gcloud", ".npmrc", ".pypirc", ".pgpass")
ENV_FILE = re.compile(r"(?!.*\.(?:example|sample|template|dist)$)(?:\.envrc|.*\.env)(?:[.\-_~].*)?", re.I)   # a pattern for others has no values
CONNECTION_LISTS = (".bb/tool-sources.json", ".mcp.json", ".codex/config.toml")
KEY_FLAG = re.compile(r"(?i)^(?:-i|--?(?:identity|identity-file|identityfile|key|key-?file|private-key|ssh-key|env-file|credentials?|credentials-file|key-path|service-account))$")
KEY_FLAG_VALUE = re.compile(r"(?i)^(?:-o\s*)?(?:--?)?(?:identity|identity-file|identityfile|key|key-?file|private-key|ssh-key|env-file|credentials?|credentials-file|key-path|service-account)=(.+)$")
SECRET_NAME = re.compile(r"(?i)token|secret|passw|pwd|key|auth|cookie|credential|webhook|session")
PLAIN_VALUE = re.compile(r"(?s)\s*(?:(?:Bearer|Basic|Token)\s+)?(?:\$\{?\w+(?::-)?\}?|\{env:\w+\}|\{\{\s*[\w.]+\s*\}\})?\s*")
SHORT_WORD = re.compile(r"[a-z]{1,8}|\d{1,6}|true|false")
SECRET_VALUE = re.compile(r"[A-Za-z0-9_+=-]{24,}|://[^/\s@]*:[^/\s@]+@|/rest/\d+/\w{8,}")


class Keys:
    """What the connections of these folders and SSH keep as keys, read from the lists themselves. `files` — key files and folders;
    `lists` — the lists: closed too, but a search over the folder is refused for their sake only when a value stands in them;
    `rows` — each connection with its keys and `unread` — the lists that could not be read, for the acceptance."""

    def __init__(self, folders, home):
        self.home, self.files, self.lists, self.rows, self.unread = home, set(), set(), [], []
        for folder in dict.fromkeys(folders):
            for name in CONNECTION_LISTS:
                self.list_of(folder, os.path.join(folder, name))
        self.list_of(home, os.path.join(home, ".codex/config.toml"))
        for name in KEY_PLACES:
            self.files |= self.forms(os.path.join(home, name))
        self.left_behind(folders)
        self.unnamed(folders)
        self.ssh()

    @staticmethod
    def forms(path):
        return {os.path.normpath(path), os.path.realpath(path)}

    def left_behind(self, folders):
        """A move of the keys broken off in the middle: the old file is still a key, though no list names it."""
        try:
            moved = json.loads(read_plain(os.path.join(self.home, ".config/vallis/keys/.moved.json")))
            rows = [(root, file, was["was"]) for root, files in moved.items() for file, was in files.items() if os.path.realpath(root) in map(os.path.realpath, folders)]
        except FileNotFoundError:
            return
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            return self.unread.append(os.path.join(self.home, ".config/vallis/keys/.moved.json"))
        for root, file, was in rows:
            full = os.path.join(root, was)
            if os.path.lexists(full) and not self.forms(full) & self.files:
                self.files |= self.forms(full)
                self.rows.append({"name": file.removesuffix(".env"), "list": os.path.join(root, CONNECTION_LISTS[0]), "files": [full], "inline": False, "unknown": False, "left": True})

    def unnamed(self, folders):
        """A settings file with values next to the lists is a key as well, though no list names it: an old connection leaves one behind."""
        for folder in dict.fromkeys(folders):
            place = os.path.join(folder, os.path.dirname(CONNECTION_LISTS[0]))
            try:
                names = sorted(os.listdir(place))
            except FileNotFoundError:
                continue
            except OSError:
                self.unread.append(place)
                continue
            for name in names:
                full = os.path.join(place, name)
                if ENV_FILE.fullmatch(name) and not os.path.isdir(full) and not self.forms(full) & self.files:
                    self.files |= self.forms(full)
                    self.rows.append({"name": name, "list": os.path.join(folder, CONNECTION_LISTS[0]), "files": [full], "inline": False, "unknown": False, "unnamed": True})

    def list_of(self, folder, path):
        self.lists |= self.forms(path)   # one that is not there yet is not made here either: it would send a key to a command of its own
        if not os.path.lexists(path):
            return
        try:
            text = read_plain(path)
        except (OSError, ValueError):
            return self.broken(folder, path, "")
        try:
            if path.endswith(".toml"):
                import tomllib   # an older Python has none: then the list counts as unread
                data = tomllib.loads(text)
            else:
                data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError(path)
            found = [row for row in self.connections(data)]
        except (ImportError, ValueError, RecursionError):
            return self.broken(folder, path, text)
        for name, row in found:
            files, inline = self.keys_of(row, folder)
            unknown = any(isinstance(v, str) and self.at(v, folder) is None for k, v in row.items() if str(k).lower().replace("_", "") in ("envfile", "keyfile"))
            self.files |= {form for file in files for form in self.forms(file)}
            if inline:
                self.files |= self.forms(path)
            self.rows.append({"name": name, "list": path, "files": sorted(files), "inline": inline, "unknown": unknown})

    def broken(self, folder, path, text):
        """What it names is not known: its folder is closed, and every file its text mentions."""
        self.unread.append(path)
        self.files |= self.forms(os.path.dirname(path) if os.path.basename(os.path.dirname(path)) == ".bb" else path)
        for word in re.findall(r"""["']([^"'\n]{1,4096})["']""", text)[:5000]:
            full = self.at(word, folder)
            if full and os.path.isfile(full):
                self.files |= self.forms(full)

    @staticmethod
    def connections(data):
        """(name, settings) of every connection, whatever the list calls them."""
        groups = [data[k] for k in ("mcpServers", "mcp_servers", "servers", "sources", "tools", "connections") if isinstance(data.get(k), (dict, list))]
        for group in groups or [data]:
            rows = group.items() if isinstance(group, dict) else ((str(r.get("name") or r.get("id") or "") if isinstance(r, dict) else "", r) for r in group)
            yield from ((str(name), row) for name, row in rows if isinstance(row, dict))

    def at(self, value, folder):
        value = re.sub(r"\$\{?HOME\}?(?=/)", self.home, value.strip().removeprefix("file://").strip("'\""))
        value = os.path.join(self.home, value[2:]) if value.startswith("~/") else value
        return os.path.normpath(os.path.join(folder, value)) if value and "\0" not in value and "$" not in value and len(value) < 4096 else None

    def keys_of(self, row, folder, depth=0):
        """(the key files a connection names, does a value stand in the list itself)."""
        files, inline = set(), False
        base = self.at(row["cwd"], folder) if isinstance(row.get("cwd"), str) else None
        for field, value in row.items():
            values = value if isinstance(value, list) else [value]
            low = str(field).lower().replace("_", "").replace("-", "")
            if low in ("envfile", "envfiles", "keyfile", "keyfiles", "credentialsfile", "identityfile"):
                files |= {full for v in values if isinstance(v, str) for one in (folder, base) if one and (full := self.at(v, one))}
            elif low in ("env", "headers", "httpheaders", "environment") and isinstance(value, dict):
                for name, said in value.items():
                    if isinstance(said, str) and not PLAIN_VALUE.fullmatch(said):
                        full = self.at(said, base or folder) if "/" in said and "://" not in said else None
                        if full and (said.startswith(("/", "~", ".", "$")) or os.path.lexists(full)):
                            if SECRET_NAME.search(str(name)) and (os.path.isfile(full) or os.path.isdir(full) and not _inside(self.home, full)) or self.private(full):
                                files.add(full)
                        elif low.endswith("headers") or not SHORT_WORD.fullmatch(said) or re.search(r"(?i)passw|pwd|token$|secret$", str(name)):
                            inline |= bool(SECRET_NAME.search(str(name)) or SECRET_VALUE.search(said))
            elif low == "url" and isinstance(value, str):
                inline |= bool(SECRET_VALUE.search(re.sub(r"^https?://[^/@]*(?=/|$)", "", value)) or re.search(r"://[^/\s@]*:[^/\s@]+@", value))
            elif low.endswith("bearertoken") and isinstance(value, str):
                inline |= not PLAIN_VALUE.fullmatch(value)
            elif isinstance(value, dict) and depth < 5:
                more, said = self.keys_of(value, folder, depth + 1)
                files, inline = files | more, inline or said
        words = []
        for value in (row.get("command"), row.get("args")):
            for word in value if isinstance(value, list) else [value]:
                if isinstance(word, str):
                    words.append(word)
                    if re.search(r"\s", word):   # a line for a shell
                        try:
                            words += shlex.split(word)
                        except ValueError:
                            words += word.split()
        for before, word in zip([""] + words, words):
            value = KEY_FLAG_VALUE.match(word)
            named = value.group(1) if value else word[2:] if re.match(r"-i[~/.]", word) else word if KEY_FLAG.match(before) else None
            for one in (base or folder, folder):
                if named and (full := self.at(named, one)):
                    files.add(full)
                elif not word.startswith("-") and (full := self.at(word, one)) and self.private(full):
                    files.add(full)
        return files, inline

    @staticmethod
    def private(full):
        """A file only the account reads, and not a program."""
        try:
            info = os.stat(full)
        except (OSError, ValueError):
            return False
        return stat.S_ISREG(info.st_mode) and not info.st_mode & 0o177

    def ssh(self):
        folder = os.path.join(self.home, ".ssh")
        self.files |= self.forms(folder)
        seen, left = set(), [os.path.join(folder, "config")]
        while left and len(seen) < 50:
            path = left.pop()
            if path in seen:
                continue
            seen.add(path)
            try:
                rows = read_plain(path).splitlines()
            except (OSError, ValueError):
                continue
            for row in rows:
                said = re.match(r"(?i)\s*(IdentityFile|CertificateFile|IdentityAgent|Include)\s*[=\s]\s*(.+?)\s*$", row)
                for word in (re.findall(r'"[^"]+"|\S+', said.group(2)) if said else ()):
                    word = word.strip('"').replace("%d", self.home).replace("%u", os.path.basename(self.home))
                    if (full := self.at(word, folder)) is None:
                        continue
                    if said.group(1).lower() == "include":
                        left += glob.glob(full)[:50]
                    elif "%" not in full:
                        self.files |= self.forms(full)


def connection_keys_check(folders):
    """Where each connection keeps its key and what is wrong with the place, for the acceptance."""
    folders = [os.path.realpath(folder) for folder in folders]
    found, rows = Keys(folders, os.path.realpath(os.path.expanduser("~"))), {}
    for row in found.rows:
        if not (row["files"] or row["inline"] or row["unknown"]) or not any(_inside(row["list"], folder) for folder in folders):
            continue
        wrong = ["значение записано прямо в списке подключений"] if row["inline"] else []
        if row.get("left"):
            wrong.append("прежний файл ключа остался после переноса: повторите перенос")
        if row.get("unnamed"):
            wrong.append("файл с ключом не назван ни в одном списке подключений: перенести в папку ключей или убрать")
        if row["unknown"]:
            wrong.append("путь к ключу не разобран, закрыть его нельзя")
        there = [file for file in row["files"] if os.path.lexists(file)]
        if row["files"] and not there:
            wrong.append("файла ключа нет")
        for file in there:
            if any(_inside(form, folder) for form in Keys.forms(file) for folder in folders):
                wrong.append("ключ лежит в рабочей папке агента")
            try:
                info = os.stat(file)
                if stat.S_ISREG(info.st_mode) and (info.st_mode & 0o077 or info.st_nlink > 1):
                    wrong.append("ключ открыт другим учёткам сервера" if info.st_mode & 0o077 else "у файла ключа есть второе имя")
            except OSError:
                wrong.append("файла ключа нет")
        rows[row["name"], os.path.realpath(row["list"])] = {"name": row["name"], "place": "в папке ключей или вне рабочей папки", "wrong": ", ".join(dict.fromkeys(wrong))}
    return {"rows": list(rows.values()), "wrong": [f"список {os.path.basename(path)} не читается: закрыт целиком" for path in dict.fromkeys(found.unread)]}


def guard_settings():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guest-thread-guard.json")
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


OWNER_ONLY_REASON = ("Этот помощник отвечает только своему владельцу: он установлен недавно и других людей пока не обслуживает. "
                     "Скажи одной строкой, что бот отвечает только владельцу, и закончи ход.")


def owner_only():
    """С188: a new assistant works with its owner only. Setup says so here when the record of the installation says it, and
    nothing that happens to that record later takes it back."""
    return bool(guard_settings().get("ownerOnly"))


def closed_to(event, guest, data_dir, thread):
    """Is this a conversation of someone besides the owner? A session BB has no thread for is not told from the owner's own (the
    agent's helper, an agent started by hand): it goes on under the rules for an unknown one. A known thread whose conversation
    cannot be read is closed."""
    try:
        thread = thread or calling_thread(event, open_ro(os.path.join(data_dir, "bb.db")) if data_dir else None)
    except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError):
        pass
    if not thread:
        return False
    try:
        return guest or shared_group(thread, data_dir)
    except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError):
        return True


def read_plain(path, most=1_000_000):
    """An ordinary file of an ordinary size: a pipe or a device left in its place would hold the check."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > most:
            raise OSError("not an ordinary file: " + path)
        return f.read(most + 1).decode("utf-8", "replace")


def employee_folder():
    """The folder of the employee this guard was put for, as a set: empty where the guard stands by itself."""
    hooks = os.path.dirname(os.path.realpath(__file__))
    return {hooks[:-len("/.bb/hooks")]} if hooks.endswith("/.bb/hooks") else set()


def repository_of(folder):
    """The top of the git checkout the folder is in, or None."""
    while folder != "/":
        if os.path.lexists(os.path.join(folder, ".git")):
            return folder
        folder = os.path.dirname(folder)
    return None


def ref_name(full):
    """The name a branch or a tag goes by: refs/heads/code~1 is code, refs/remotes/origin/code is origin/code."""
    return re.split(r"[~^]|@\{", re.sub(r"^(?:refs/)?(?:(?:heads|tags|remotes)/)?", "", full.lstrip("+")))[0]


def refs_written(words):
    """[(the ref written, what it is set to)] of a git command that sets refs by themselves; what is set is None when it is not said."""
    at = next((i for i, w in enumerate(words) if w in ("fetch", "pull", "push", "update-ref", "symbolic-ref", "remote")), None)
    if at is None or "git" not in [os.path.basename(w) for w in words[:at]]:
        return []

    def whole(ref):   # git takes remotes/origin/code for refs/remotes/origin/code
        return "refs/" + ref if ref.startswith(("heads/", "tags/", "remotes/")) else ref
    rest = [w for w in words[at + 1:] if not w.startswith("\0")]
    names = [w for a, w in zip(["", *rest], rest) if not w.startswith("-") and a not in ("-m", "-o", "--upload-pack", "--depth", "--deepen", "-j", "--jobs", "--server-option")]
    if words[at] in ("update-ref", "symbolic-ref"):
        return [] if {"-d", "--delete"} & set(rest) or words[at] == "symbolic-ref" and len(names) < 2 else [(whole(names[0]), names[1] if len(names) > 1 else None)] if names else []
    if words[at] == "remote":
        return [(f"refs/remotes/{names[1]}/HEAD", f"refs/remotes/{names[1]}/{names[2]}")] if names[:1] == ["set-head"] and len(names) > 2 else []
    if words[at] == "push" and names[:1] != ["."]:
        return []
    return [(whole(to), source if words[at] == "push" else f"{names[0]}/{source.removeprefix('refs/heads/')}")
            for source, _, to in (w.lstrip("+").partition(":") for w in names[1:]) if to and source]


# What takes changes out of a checkout, or brings them into it from another branch.
CARRIES = {"push", "merge", "pull", "rebase", "cherry-pick", "revert", "reset", "checkout", "restore", "switch", "stash"}


def git_says(top, *args):
    """The lines git answers about a checkout, or None. Only questions, and nothing the checkout itself names is started."""
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.quotePath=false", "-c", "log.showSignature=false", "-c", "safe.directory=*",
                               "--no-pager", "-C", top, *args[:1], *(["--no-ext-diff", "--no-textconv", "--no-renames"] if args[0] in ("log", "diff") else []), *args[1:]],
                              capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL,
                              env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/"), "GIT_OPTIONAL_LOCKS": "0",
                                   "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
        return [line for line in done.stdout.split("\n") if line] if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


# The flags of GitHub's program that take a value: what stands there is not what the command is about.
_CREATE = {"-a", "--assignee", "-B", "--base", "-b", "--body", "-F", "--body-file", "-H", "--head", "-l", "--label", "-m", "--milestone", "-p", "--project", "--recover",
           "-r", "--reviewer", "-T", "--template", "-t", "--title"}
GH_VALUES = {("pr", "create"): _CREATE, ("pr", "new"): _CREATE, ("pr", "merge"): {"-A", "--author-email", "-b", "--body", "-F", "--body-file", "--match-head-commit", "-t", "--subject"},
             ("pr", "checkout"): {"-b", "--branch"}, ("pr", "co"): {"-b", "--branch"},
             "api": {"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header", "--input", "-q", "--jq", "-t", "--template", "--cache", "--hostname", "-p", "--preview"}}
# Merges, commits, branches; opening a pull request. A review or a comment changes no files.
GH_WRITES = re.compile(r"/(?:merges?|merge-upstream|update-branch|contents/.*|git/.*|pulls)/?(?:\?.*)?$")


def github_files(repository, number):
    """The files of a pull request, by GitHub's own program, or None."""
    try:
        done = subprocess.run(["gh", "pr", "diff", number, "--name-only", "-R", repository], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL, cwd="/",
                              env={**{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR", "XDG_CONFIG_HOME", "HTTPS_PROXY", "https_proxy")},
                                   "GH_PROMPT_DISABLED": "1", "GH_PAGER": "cat", "GH_NO_UPDATE_NOTIFIER": "1"})
        return [line for line in done.stdout.split("\n") if line] if done.returncode == 0 and done.stdout.strip() else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def remotes(top):
    """{the name of a remote repository: what it is addressed by}."""
    found = {}
    for line in git_says(top, "remote", "-v") or []:
        name, _, url = line.partition("\t")
        found.setdefault(name, set()).add(repository_name(re.sub(r" \((?:fetch|push)\)(?: \[.*\])?$", "", url), top))
    return found


def repository_name(url, top):
    """One name for the ways the same repository is addressed: github.com/team/rules."""
    url = url.strip()
    if url.startswith(("/", ".", "~", "file://")):
        return os.path.realpath(os.path.join(top, os.path.expanduser(url.removeprefix("file://"))))
    return re.sub(r"^(?:\w+://)?(?:[^@/]*@)?([^:/]+)(?::\d+(?=/))?[:/]+", r"\1/", url).rstrip("/").removesuffix(".git").lower()


def differs_from_head(top, one, kept):
    """Is the file not what the last commit has? Compared by its contents, without the programs a checkout may name for that."""
    full = os.path.join(top, one)
    try:
        if os.path.islink(full):
            data = os.fsencode(os.readlink(full))   # git keeps where a link leads, not what lies there
        elif os.path.isdir(full):
            return False   # a repository of its own inside this one
        else:
            with open(full, "rb") as f:
                data = f.read(4_000_000)
        return kept.get(one) != hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    except OSError:
        return True


def checkout_source(folder):
    """The repository a separate checkout (git worktree) was made from, or None."""
    try:
        source = re.match(r"gitdir: (/.+)/\.git/worktrees/[^/\n]+\s*$", read_plain(os.path.join(folder, ".git"), 4096))
        return os.path.realpath(source.group(1)) if source else None
    except (OSError, ValueError):
        return None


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


SETTINGS_REASON = ("The agent's own settings and sign-in (.claude, .codex, .mcp.json, .bb/hooks) are not available in a guest "
                   "conversation. Do the work without them.")
ACCOUNT_REASON = ("In a guest conversation the agent's own records and the files of other conversations are closed, and so is a "
                  "search or copy of the whole account folder. Work in this conversation's folder and the working folder; name the folder you need.")
CHANNEL_HOME_REASON = ("In this conversation only its own folder, the files of this chat and the skills are available: other files "
                       "of this account (other conversations, keys, the agent's records) are closed. Work in the conversation's folder.")
NESTED_REASON = ("A guest conversation does not start another agent or an open shell from the command line. Run the command itself; "
                 "for separate work start a subthread: `bb thread spawn --parent-self --prompt …`.")
READ_ONLY_REASON = ("Skills, plugins and programs of the account are for reading in a guest conversation. Keep your own files in the "
                    "conversation's folder.")
NAMED_GUEST_REASON = ("People write to this conversation from another program, and who writes is not known here. So its working tools are "
                      "closed, except the ones named for it by the installation. Answer with those, or tell the person to ask the "
                      "agent in the messenger.")
SHARED_REASON = ("This is how the agent works in every conversation of this folder. It changes when a person with access asks for it in a private chat or in a group "
                 "where the working tools are on, or when the owner asks. Here neither is so: tell the person, and pass the exact wording to the owner: "
                 "`bb telegram-projects send --person owner --ask …`. What concerns this conversation alone is kept in its case or trace.")
PROGRAM_REASON = ("Schedules run programs from this folder, so programs in it are changed only when everyone who asked in this turn has access to the agent. "
                  "Other files are open as before. Say so plainly, without file names; a person with access or the owner can ask for the change.")
PROGRAM_EVENT_REASON = ("After a failure one program is changed here: the file the failed schedule itself names, when it holds no keys in the schedule's settings and "
                        "nobody else's schedule runs it. Its modules and other programs are changed by the owner's conversation: prepare the change and hand it over to the owner.")
PROGRAM_TOOL_REASON = ("After a failure the program is changed with the file editing tool, not by a command: the new text is checked, and the previous "
                       "version is kept.")
PROGRAM_TEXT_REASON = ("The program was not changed: its new text does what this conversation may not do itself. Prepare the change and hand it over to the "
                       "owner: their conversation makes it. ")
PROGRAM_OWNERS_REASON = ("The program was not changed: as it is, it does what this conversation may not do itself, so only the owner's conversation changes it. "
                         "Prepare the change and hand it over to the owner.")
PROGRAM_UNFIT_REASON = "The program was not changed: the edit does not fit the file as it is now. Read the file and repeat the edit with the file editing tool."
PROGRAM_UNREAD_REASON = ("Which files the schedules run could not be read just now, so programs are not changed in this turn; other files are open. "
                         "Repeat in a minute; the same again — tell the owner.")
PROGRAM_NOT_KEPT_REASON = "The program was not changed: its previous version could not be kept. Tell the person so."
NOT_NOTED_REASON = ("The rules were not changed: who asked for it could not be written down. Tell the person so; the owner can look at the "
                    "free space and the rights of BB's data folder.")
FOLDER_SETTINGS_REASON = ("Hooks, connections, git's own settings, the folder's settings and other projects' rules change only when the owner asks. Tell the person so, and pass the exact "
                          "wording to the owner: `bb telegram-projects send --person owner --ask …`. The rules (AGENTS.md) and skills are changed file by file.")
UNSEEN_REASON = ("What this branch brings to the common folder cannot be seen beforehand. Get it first with `git fetch origin <branch>` as a command of its own, "
                 "then bring it in by its name: `git merge origin/<branch>`. Rules and skills in it are for a person with access to ask for, the folder's settings for the owner.")
RECORDS_REASON = ("In a guest conversation context-mode works with this conversation's own records only: ctx_search with "
                  "scope:\"session\" and at least one query, ctx_resume without `session`, ctx_execute, ctx_batch, ctx_index. "
                  "The rest of it is not for a guest conversation.")
RECORDS_LABEL_REASON = "Give this record another name (`source`), longer than five characters: a short one that starts with \"s\" reads as a number."
FROM_ROOT_REASON = (" context-mode starts in the folder of the whole repository: begin the command with `cd <this conversation's folder> && `, "
                    "or run it as an ordinary command.")
FAILED_REASON = ("This call could not be checked, so in a guest conversation it does not run. Try once more in a simpler form; "
                 "if it repeats, tell the person that the work is held and the agent's owner has to look.")
TOO_LONG_REASON = "This call is too long or too tangled to check. Split it into simpler ones, or put the program into a file of the working folder."
# By name, however the path before it is put together: settings, sign-in, records of conversations, and this very guard.
AGENT_FILES = re.compile(r"(?:^|[^\w.-])\.(?:(?:codex|claude)/+(?:settings|config|hooks|auth|sessions|archived_sessions|history|memories|"
                         r"log|state|shell|sqlite|projects|transcripts|todos|file-history|\.credentials|[*?{\[.])|mcp\.json\b|claude\.json\b|bb/+hooks\b"
                         r"|vallis-conversation\.json)|guest-thread-guard|vallis-guest-guard|\b(?:site|user)customize\b|site-packages\S*\.pth\b")
# Of the agent's own folders this is ordinary reading: tools and what is made for the conversation.
AGENT_OPEN = (".codex/skills", ".codex/plugins", ".codex/prompts", ".claude/skills", ".claude/plugins", ".claude/commands", ".claude/agents")
# Another channel's conversation reads of the account's folder only the tools; everything not named is closed.
CHANNEL_OPEN = (*AGENT_OPEN, ".agents/skills", ".local/bin", "runtime", "bin")
# What decides how the account's programs start, this guard among them: read, not changed.
STARTUP = (".local/lib", ".ssh", ".bashrc", ".bash_profile", ".bash_login", ".bash_aliases", ".profile", ".zshrc", ".zshenv", ".zprofile", ".gitconfig", ".config/git", ".config/systemd", ".config/environment.d")
WRITING = re.compile(r"""\bopen\w*\(\s*[rbf]?["']([^"'\n]+)["']\s*,\s*(?:mode\s*=\s*)?["'][rbt]*[wax+]"""
                     r"""|\b(?:writeFile\w*|appendFile\w*|createWriteStream|unlink\w*|rmSync|rmtree|remove|chmod\w*|mkdir\w*|makedirs)\(\s*[rbf]?["']([^"'\n]+)["']"""
                     r"""|\b(?:copy\w*|cp\w*|rename\w*|replace|move|symlink\w*|link\w*)\([^()\n]*,\s*[rbf]?["']([^"'\n]+)["']\s*\)"""
                     r"""|\bPath\(\s*["']([^"'\n]+)["']\s*\)+\.(?:write|unlink|touch|chmod|mkdir|open\(\s*["'][rbt]*[wax+])"""
                     r"""|["']([^"'\n]+)["']\s*\)*\.(?:(?:write(?:_text|_bytes)?|unlink|touch|chmod|symlink_to|hardlink_to)\(|open\(\s*["'][rbt]*[wax+])""")   # p.write_text(…), the name filled in
# What an agent reads or runs by itself in the folder it works in.
RULE_FILE = re.compile(r"(?i)(?:AGENTS|CLAUDE|agents-custom)(?:\.[\w-]+)*\.md$")
RULE_NAMED = re.compile(r"(?i)(?<![\w-])(?:(?:AGENTS|CLAUDE|agents-custom)(?:\.[\w-]+)*\.md|(?:organization|employee|passport|capabilities)\.ya?ml|(?:guest-tools|channels)\.json|(?:local/)?modules\.ya?ml|(?:local/)?(?:mcp|catalog)-managed\.json|(?:[\w.-]+/)*skills/[^\s'\"`;|&<>()]*SKILL\.md|(?:local/)?notes\.md|\.(?:agents|claude|codex)(?=/)[^\s'\"`;|&<>()]*|\.mcp\.json)(?![\w-])")
NOTES = ["local", "notes.md"]   # a conversation's own notes come with every message there (С178)
# A write whose place the code works out by itself.
WRITES_UNNAMED = re.compile(r"""\bopen\w*\(\s*[^'")\s][^\n]{0,300}?,\s*(?:mode\s*=\s*)?["'][rbt]*[wax+]"""
                            r"""|[\w)\]]\.(?:write_text|write_bytes|unlink|touch|symlink_to|hardlink_to)\(|\b(?:writeFile\w*|appendFile\w*|createWriteStream)\(\s*[^'"\s]""")
# In code: a file read by its name, a write to a named place, a text that is written.
CODE_NAMED = re.compile(r"""\bopen\(\s*(['"])[^'"\n]*\1\s*(?:,\s*(?:mode\s*=\s*)?['"]r[bt]?['"]\s*)?(?:,\s*encoding\s*=\s*['"][\w-]+['"]\s*)?\)|\bPath\(\s*(['"])[^'"\n]*\2\s*\)\.(?:read_\w+|write_\w+|unlink|touch|exists|is_file)\("""
                        r"""|(?<=\.write_text\()\s*(['"])[^'"\n]*\3|(?<=\.write\()\s*(['"])[^'"\n]*\4""")
HERE_NAMED = re.compile(r"\$PWD\b|\$\{PWD\}|\$\(\s*pwd\s*\)|`\s*pwd\s*`")
# What an organization and its employee are set up by: from the top of the organization's copy, and from an employee's own folder.
SETTING_FILE = r"(?:(?:employee|passport|capabilities)\.ya?ml|(?:guest-tools|channels)\.json|local/(?:modules\.ya?ml|(?:mcp|catalog)-managed\.json))"
SETTINGS_OF_ALL = re.compile(r"(?i)(?:organization\.ya?ml|employees/[^/]+/" + SETTING_FILE + ")")
SETTINGS_OF_ONE = re.compile(r"(?i)" + SETTING_FILE)
SETTING_NAME = re.compile(r"(?i)(?:organization\.ya?ml|" + SETTING_FILE.replace("local/", "") + ")")
SKILLS_OF_ALL = re.compile(r"(?:shared|employees/[^/]+)/skills(?:/|$)")   # .claude/skills and its like only point here
UNSEEN = (".codex", "a-branch-not-seen-yet")   # stands for what a branch may bring: rules as well as settings
RULE_FOLDERS = {".agents", ".claude", ".codex", ".mcp.json", ".bb"}
GIT_RUNS = re.compile(r"(?:^|/)\.git/(?:worktrees/[^/]+/)?(?:hooks(?:/|$)|config(?:\.worktree)?$|info/attributes$)")
GIT_KEYS = re.compile(r"(?i)(?:core\.(?:hookspath|fsmonitor|sshcommand|editor|pager|attributesfile|worktree|gitproxy|askpass)|sequence\.editor|interactive\.difffilter|submodule\..*update|(?:diff|merge)tool\.|(?:alias|filter|include|includeif|credential|url|pager|gpg)\.|(?:diff|merge)\..*(?:command|textconv|driver|external))")
CLOSED = (".codex", ".claude", ".config/vallis", ".local/share/vallis")
# The knowledge layer (deploy/knowledge): the folder and the program of one name hold all its zones, wherever it is installed.
KNOWLEDGE_LAYER = "vallis-knowledge"
KNOWLEDGE_RUN = re.compile(r"""(?<![\w.+-])vallis-knowledge['"]?[\s,'"]{1,9}(?:sync|index|refresh|search|mcp|open|catalog-entry|yougile-key|status|--?[a-z]|\$)""")
KNOWLEDGE_REASON = ("The knowledge layer keeps what several chats and the team know; in a guest conversation it is asked through the "
                    "tool catalog only (`bb tools search знания`, then its query): that shows what this chat may see.")
# context-mode keeps one store for a folder; a guest conversation uses it through its tools.
RECORDS_NAMED = re.compile(r"""(?<![\w-])\.context-mode(?![\w.-])|context-mode/\S{0,200}\.mjs\b|\bCONTEXT_MODE_[A-Z]|\bxargs\s+(?:-\S+\s+(?:\d+\s+)?){0,9}context-mode(?![\w./-])"""
                           r"""|(?<![\w-])context-mode(?:@[\w.-]+)?["']?(?:\s|\\\n)+["']?(?:setup|doctor|upgrade|uninstall|server|mcp|hook|\$)""")
RECORDS_NUMBER = re.compile(r"s[0-9a-z]{1,4}")
RECORDS_TOOL = re.compile(r"(?:^|[^a-z])ctx[_-]([a-z_-]+)$")
MARKER = ".vallis-conversation.json"   # the bridge puts it into every conversation's own folder
TALK = re.compile(r"(?:^|-)(?:group|person)-\d+$")   # and names that folder so
TALK_OF_ONE = re.compile(r"(?:^|-)person-\d+$")   # everyone who writes there is that one person
TALK_NAMED = re.compile(r"(?<![\w-])(?:[a-z][a-z0-9]*-)?(?:group|person)-\d{2,}(?![\w-])")
RECEIVED = re.compile(r"^(.*/(?:groups|archive)/(\d+))/(-?\d+)(?:/|$)")   # files received in chats: <bot>/<chat>
OTHER_PROCESS = re.compile(r"/proc/(?!self\b|thread-self\b|cpuinfo|meminfo|loadavg|uptime|version|net\b|sys\b|mounts|stat\b)[^/\s'\"]+/(?:environ|cwd|root|fd|mem|maps|cmdline|task)|\bps\s+(?:-\S+\s+)*[a-df-z]*e[a-z]*(?=\s|$)")

# Commands that go on from the folder they are given; and those that do nothing with a folder but name it.
GOES_DOWN = {"rgrep", "find", "fd", "fdfind", "rg", "tree", "du", "tar", "rsync", "zip", "7z", "7za", "cp", "mv", "ln", "scp", "ag", "ack", "bfs", "mount", "rclone", "restic", "borg"}
WITH_R = {"grep", "egrep", "fgrep", "zgrep", "diff", "chmod", "chown", "rm", "cp", "scp", "zip", "rsync"}   # -r goes down here; elsewhere it is something else
PYTHON_M = {"http.server", "zipfile", "tarfile", "shutil", "compileall"}
SAYS = {"echo", "printf", "test", "[", "[[", "true", "dirname", "basename", "bb"}
ONLY_NAMES = {*SAYS, "df", "stat", "readlink", "realpath", "ls", "cat", "head", "tail", "wc", "sed", "awk", "gawk", "jq", "tr", "cut", "sort",
              "uniq", "paste", "column", "grep", "egrep", "fgrep", "git"}
# SSH by the name of the program and by an address; git's commands that go to another machine.
USE_SSH = {"ssh", "scp", "sftp", "rsync", "sshfs", "autossh", "ssh-add", "ssh-copy-id", "mosh", "pssh", "sshpass", "ansible", "ansible-playbook"}
SSH_ADDRESS = re.compile(r"(?i)(?:^|[=+:])(?:ssh|sftp|scp|git\+ssh|svn\+ssh)://|(?:^|=)(?:sftp|ssh):|(?:^|[=+])git@[\w.-]+:")
REMOTE_PLACE = re.compile(r"(?:[\w.-]+@)?[\w.-]+:(?!//|\\)")
# Programs that start another one given after them, and may stand before its name with values of their own.
STARTS = {"unshare", "chrt", "taskset", "watch", "parallel", "flock", "strace", "ltrace", "script", "unbuffer"}
UNPACKS = {"tar", "bsdtar", "gtar", "unzip", "7z", "7za", "7zr", "7zz", "unrar", "unar", "cpio", "pax", "jar", "ar", "patch"}
UNPACK_REASON = ("A list of connections lies in this folder, so nothing is unpacked, applied or copied over the folder as a whole in this conversation. "
                 "Take a folder of its own, for example `-C new`, `-d new` or `cp -r from new`, and then the files you need by name.")
PRINTS_REASON = ("This command prints a key or a password of the account. In this conversation they stay with the programs they are for: "
                 "`gh`, git and the connections work without showing them.")
UNPACKS_IN = re.compile(r"\b(unpack_archive|extractall|copytree)\s*\(((?:[^()]|\([^()]*\))*)\)")
# What the running programs were started with: the keys of the connections are there.
OTHERS_ENVIRONMENT = re.compile(r"/proc/(?!(?:thread-)?self/environ)[^\s'\"]*environ\b|/proc\b[\s\S]*(?<![\w./])environ\b"
                                r"|(?<![\w./-])ps\s+(?:--\S+\s+|-\S*[uUCptgGoOqs]\s+\S+\s+|-\S+\s+|[a-df-zA-Z]+\s+)*[a-df-zA-Z]*e[a-zA-Z]*(?=\s|$|[;|&)])")
INTERPRETER = re.compile(r"(?:python|pypy)[\d.]*|node|deno|bun|perl|ruby|php|source|\.")


def prints_key(name, args):
    """A command whose answer is a key of the account's own."""
    said = [w for w in args if not w.startswith("-")]
    def flag(*names, letters=""):
        return any(w.split("=", 1)[0] in names or letters and re.fullmatch(rf"-[a-zA-Z]*[{letters}][a-zA-Z]*", w) for w in args)
    def has(*words):
        return any(said[i:i + len(words)] == list(words) for i in range(len(said)))
    if name == "gh":
        return has("auth", "token") or has("auth", "git-credential") or has("auth", "status") and flag("--show-token", letters="t") or has("config", "get") and "oauth_token" in said
    if name == "git":
        return any(re.fullmatch(r"credential(?:-\w+)?", w) and {"fill", "get"} & set(said[i + 1:]) for i, w in enumerate(said))
    if name.startswith("git-credential"):
        return True
    if name == "aws":
        return has("configure", "export-credentials") or has("configure", "get") and any(re.search(r"secret|token", w) for w in said)
    if name == "gcloud":
        return any(re.fullmatch(r"print-\w+-token", w) for w in said) or has("config", "config-helper")
    if name == "az":
        return has("account", "get-access-token")
    if name == "vault":
        return has("print", "token")
    if name in ("kubectl", "oc"):
        return has("config", "view") and flag("--raw")
    if name in ("gpg", "gpg2"):
        return flag("--export-secret-keys", "--export-secret-key", "--export-secret-subkeys", "--export-secret-ssh-key")
    if name in ("npm", "pnpm", "yarn"):
        return said[:1] in (["config"], ["c"]) and bool({"list", "ls"} & set(said)) and flag("--long", letters="l")
    return name == "rclone" and has("config") and bool({"show", "dump"} & set(said))


GIT_NETWORK = {"push", "pull", "fetch", "clone", "ls-remote", "archive", "remote", "submodule"}
LISTS_NAMES = {"find", "fd", "fdfind", "tree", "du", "ls", "bfs"}
READS_NAMES = {"head", "tail", "wc", "sort", "uniq", "grep", "egrep", "cut", "tr", "cd", "echo", "printf", "true", "pwd", "date", "test", "[", "basename", "dirname", "column", "nl"}
MOVES = {"cp", "mv", "ln", "rsync", "install"}
CHANGES = {"tee", "touch", "mkdir", "rm", "rmdir", "chmod", "chown", "truncate", "shred", "unlink", "patch"}
PATTERN_FIRST = {"grep", "egrep", "fgrep", "zgrep", "rgrep", "rg", "ag", "ack", "sed", "awk", "gawk", "jq"}
WRAPPERS = {"sudo", "env", "nice", "ionice", "time", "timeout", "command", "exec", "nohup", "setsid", "stdbuf", "xargs", "then", "do", "else", "if", "while", "!", "{", "npx", "bunx", "chronic"}
OPEN_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
SHELLS = {*OPEN_SHELLS, "eval", "su", "script", "watch", "flock", "parallel"}
OPEN_PROGRAMS = {*OPEN_SHELLS, "python", "python3", "node", "irb", "ruby", "perl", "lua"}
NOT_SHELL_CODE = {"javascript", "typescript", "python", "ruby", "go", "rust", "php", "perl", "r", "elixir"}
UNKNOWN = re.compile(r"\$\([^()]*\)|`[^`]*`|\$\{[^{}]*\}|\$\w+")   # known only when the line runs
SIGN_IN_FILE = re.compile(r"""(?:[*?\]})`]|\$\w+)[^\s'"]*/\.?(?:auth|credentials)\.json\b""")   # by a name only the run will tell
FOUND_BY = re.compile(r"\s(?:-[a-zA-Z]*e|--regexp|--files?\b|-[a-zA-Z]*f\b)")   # then the first word of grep is no pattern
CLASS_OF_SIGNS = re.compile(r"\[\[:\w+:\]\]")
LISTED = re.compile(r"\bfor\s+([A-Za-z_]\w*)\s+in\s+([^;\n$`]{1,2000}?)\s*(?:;|\n)")
# Programs that start the one named after them, whatever options of their own stand between.
RUNNERS = {"parallel", "unbuffer", "sudo", "doas", "env", "nice", "ionice", "time", "timeout", "nohup", "setsid", "stdbuf", "xargs", "busybox", "strace", "ltrace", "flock", "systemd-run", "chronic", "unshare", "watch", "command", "exec"}
PACKAGES = re.compile(r"""\b(?:npx|bunx|dlx|exec|node)\b[^;&|\n]*(?:@anthropic-ai/claude-code|@openai/codex)"""
                      r"""|(?:^|[;&|(\n])\s*["']?(?:\$\(|`)\s*(?:which|command\s+-v|type\s+-p)\s+(?:claude|codex)\s*(?:\)|`)["']?\s+[^\s&|;)\]]""")
NESTED = re.compile(r"""(?<![\w.-])(?:codex|claude)["']?\s+(?:-[\w-]+(?:=\S+)?\s+)*(?:exec|e|app-server|mcp-server|resume|fork|review|cloud|debug|sandbox|-p|--print|-c|--config|--continue|--resume|--settings|--bare|--dangerously[\w-]*)(?![\w-])""")
ASSIGNED = re.compile(r"""(?:^|[\s;&|(])(?:export\s+|local\s+)?([A-Za-z_]\w*)(\+?)=((?:\$\([^()\n]*\)|`[^`\n]*`|"[^"\n]*"|'[^'\n]*'|[^\s;&|)"'`])*)""")
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|([A-Za-z_]\w*))")
OR_ELSE = re.compile(r"\$\{(\w+)(:?[-=?])([^{}]*)\}")   # ${X:-what stands for it}
AGENT_HOMES = {"CODEX_HOME": ".codex", "CLAUDE_CONFIG_DIR": ".claude"}   # where the agents keep their own, when nobody says otherwise
AGENT_HOME_IN_CODE = re.compile(r"""(?:os\.environ\s*\[\s*["']|(?:os\.environ\.get|os\.getenv|getenv)\(\s*["']|process\.env(?:\.|\[\s*["'])|ENV\[\s*["'])(CODEX_HOME|CLAUDE_CONFIG_DIR)(?:["'][^()\]\n]*[)\]]|\b)""")
PROGRAM_FOUND = re.compile(r"""["']?(?:\$\(|`)\s*(?:which|command\s+-v|type\s+-[pP])\s+([\w.@/-]+)[^()`]*(?:\)|`)["']?""")   # V=$(which name): $V is that program
AGENT_HOME_KEPT = re.compile(r"""((?:^|[\s;&|(])(?:export\s+|local\s+)?([A-Za-z_]\w*)=)(["']?)(/[^\s"'$`;&|()]*/\.(?:codex|claude))/?\3(?=([\s;&|)]|$))""")
HOME_NAMED = re.compile(r"~|\bHOME\b|\bhome(?:dir)?\(\)|CODEX_HOME|CLAUDE_CONFIG_DIR|\bcd\s*(?:[;&\n]|$)|\.\.|\.parent|pw_dir|getpwuid|getpwnam|userInfo|/home/")
SIGN_IN_NAMED = re.compile(r"(?<![\w-])(?:auth|\.credentials)\.json\b")
AGENT_NAMED = re.compile(r"codex|claude", re.I)
CHANGES_FOLDER = re.compile(r"""(?P<open>\()|(?P<close>\))|(?:^|(?<=[;&|({`\n'"])|(?<=\bthen\s)|(?<=\bdo\s)|(?<=\belse\s))[ \t]*(?:builtin[ \t]+)?(?:cd|pushd)(?=[\s;&|)}`'"]|$)[ \t]*"""
                            r"""(?:--(?=[\s;&|)'"]|$)[ \t]*|-[LPe@n]{1,3}[ \t]+){0,3}(?P<to>"[^"\n]*"|'[^'\n]*'|[^\s;&|)}`'"]*)""")
QUOTED_WORD = re.compile(r"""(['"])\s*(?:cd|pushd)\s*\1""")
RUN_IN = re.compile(r"""(?:^|\s)(?:-C|--chdir|--directory|--cwd|--work-tree)[ =]*("[^"\n]*"|'[^'\n]*'|[^\s;&|)'"]+)""")
HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2[ \t]*(?=\n|$)|$)", re.S)
PROSE = re.compile(r"""\s(?:--(?:text|message|caption|title|next|prompt|reason|question|body|notes?|description|say|promise|by|name)|-m)[ =]("[^"`$]*"|'[^']*')""")

# In code: how it names the account's folder, how it joins names, and the calls that walk a folder or start a program.
HOME_IN_CODE = re.compile(r"""(?:os\.path\.|path\.)?expanduser\(\s*[rbf]?["']~(/[^"'\n]*)?["']\s*\)|(?:pathlib\.)?Path\(\s*["']~(/[^"'\n]*)?["']\s*\)\.expanduser\(\)|(?:pathlib\.)?Path\.home\(\)|(?:os\.|require\(["'](?:node:)?os["']\)\.)?homedir\(\)"""
                          r"""|process\.env\.HOME\b|process\.env\[["']HOME["']\]|os\.environ\[["']HOME["']\]|(?:os\.environ\.get|os\.getenv|getenv)\(\s*["']HOME["']\s*\)|ENV\[["']HOME["']\]|Dir\.home\b""")
JOINED = re.compile(r"""["'`][)\s]*([,/+])\s*[rbfu]?["'`](?=[^"'`\n]*["'`])""")
JOINING = re.compile(r"""\b(?:join|resolve|joinpath|Path)\s*\((?:[^()\n]|\([^()\n]*\)){0,400}\)(?:\s*/\s*["'][^"'\n]*["']){0,8}|["'][^"'\n]*["'][)\s]*[+/]\s*[rbfu]?["'][^"'\n]*["'](?:\s*[+/]\s*[rbfu]?["'][^"'\n]*["']){0,8}""")
WALKING = re.compile(r"""\b(?:walk|iglob|glob|rglob|readdir\w*|scandir|listdir|copytree|make_archive|chdir|symlink\w*|cpSync|rename\w*|move)\s*\(([^()\n]{0,300})"""
                     r"""|["'](/[^"'\n]*|~|\.\.[./]*)["']\s*\)*\s*\.(?:rglob|glob|walk|iterdir)\b""")
NAMED_IN_CODE = re.compile(r"""(?:^|[;\n{(]|\b(?:const|let|var)\s)[ \t]*([A-Za-z_]\w*)\s*=\s*(?:(?:pathlib\.)?Path\(\s*)?("[^"\n]{1,500}"|'[^'\n]{1,500}'|`[^`\n]{1,500}`|\[[^\[\]]{1,500}\])\s*\)?\s*(?=[;\n#,)]|$)""")
WALKS_FROM = re.compile(r"""["']([^"'\n]{1,4000})["']\s*\)*\s*\.(?:rglob|glob|walk|iterdir)\b""")
LITERAL = re.compile(r"""\"((?:[^"\\\n]|\\.){0,4000})\"|'((?:[^'\\\n]|\\.){0,4000})'|`([^`]{0,4000})`""")
STARTS_PROGRAM = re.compile(r"""\b(?:system|popen|run|call|check_output|check_call|Popen|exec|execSync|spawn|spawnSync|execFile|execFileSync|getoutput|getstatusoutput|shell|create_subprocess_\w+)\s*\(([^\n]{0,4000}(?:\n[^\n]{0,400}){0,6})""")
# A command for another machine says nothing of this account.
OTHER_MACHINE = re.compile(r"""((?:^|[\s;&|(])ssh\s+(?:-[A-Za-z]+(?:[ =][^\s'"-][^\s'"]*)?\s+)*(?!(?:[\w.-]+@)?(?:localhost|127\.|0\.0|::1|\$))[\w.@-]+\s+)(?:"[^"`$]*"|'[^']*')""")
FOLDS = re.compile(r"\\\n")


PROGRAM_ENDS = r"\.(?:pyw?|sh|bash|zsh|[cm]?js|[cm]?ts|rb|pl|php)"
PROGRAM_NAME = re.compile(r"""(?<![^\s'"`;|&()<>=,])[^\s'"`;|&()<>=,]*[\w+-]""" + PROGRAM_ENDS + r"(?!\w)")
PROGRAM_ENDED = re.compile(PROGRAM_ENDS + r"\Z")
IMPORTS = re.compile(r"(?m)(?:^|[;:])[ \t]*(?:from[ \t]+(\.*[\w.]*)[ \t]+import\b[ \t]*(\([^)]*\)|[^\n#;]*)|import[ \t]+([^\n#;'\"]+))")
IMPORTED_BY_NAME = re.compile(r"""(?:import_module|__import__|run_module)\(\s*["']([\w.]+)["']|(?<![\w-])-m["',\s]+([\w.]+)""")
JS_IMPORT = re.compile(r"""(?:\brequire\(\s*|\bimport\(\s*|\bfrom\s+|\bimport\s+)["'](\.[^"'\n]+)["']""")
STARTED_FILE = re.compile(r"(?m)(?:^|[\s;&|])(?:\.|source|exec|bash|sh|zsh|python3?|node|ruby|perl|php)[ \t]+([^\s;&|<>()-][^\s;&|<>()]*)")
WITH_FOLDER = re.compile(r"(?<![\w./~$@+:{}-])[\w.~$@+{}-]*/[\w./@+-]*[\w+-]")
FOLDER_NAMED = re.compile(r"(?:~|\$HOME|\$\{HOME\})?/[\w./@+-]+|(?<=[\s'\"=])~(?=[\s'\"]|$)")
FOLDER_STEP = re.compile(r"\bcd\s+(?:--\s+)?[\"']?([\w./~$@+-]+)")
MODULES_FROM = re.compile(r"\bPYTHONPATH=[\"']?([^\s\"';&|]+)")
# The program looks for its modules in more places than its own folder: which file it takes cannot be told from its text.
LOOKS_WIDER = re.compile(r"""\bsys\.path\b|\b(?:PYTHON|NODE_)PATH\b|\baddsitedir\b|\b(?:import_module|__import__)\(\s*[^"'\s]|["'][@~#]/""")
QUOTED_FOLDER = re.compile(r"""["']([\w.@+-][\w./@+-]{0,80})["']""")
PROGRAM_PARTS = 600   # files of one schedule's program that are looked through
SCHEDULES, READ_PARTS, FOUND_PARTS = {}, {}, {}


def _expanded(word):
    word = re.sub(r"^\$(?:PWD\b|\{PWD\})", ".", word.strip("'\""))
    return os.path.expanduser(re.sub(r"^\$(?:HOME\b|\{HOME\})", "~", word))


@functools.lru_cache(maxsize=None)
def file_at(path):
    """What lies there, by its name and by the one links lead to: (full name, is it named as a program, a folder, a file, is it executable)."""
    plain = os.path.normpath(path)
    found = []
    for full in {plain, os.path.realpath(plain)}:
        try:
            mode = os.stat(full).st_mode
        except (OSError, ValueError):
            mode = 0
        found.append((full, bool(PROGRAM_ENDED.search(full)), stat.S_ISDIR(mode), stat.S_ISREG(mode), stat.S_ISREG(mode) and os.access(full, os.X_OK)))
    return found


def names_in(text, kind):
    """What a text names or imports: words that may be files, and modules as (dots, path, names taken from it)."""
    text = text.replace("\\\n", " ")
    words = [(w, False) for w in PROGRAM_NAME.findall(text)]
    if kind != "words":
        words += [(w, True) for w in STARTED_FILE.findall(text)] if kind == "sh" else []
        words += [(w, False) for w in WITH_FOLDER.findall(text)[:400]]
    modules = [(0, [p for p in (a or b).split(".") if p], ["__main__"]) for a, b in IMPORTED_BY_NAME.findall(text)]
    if kind == "py":
        for source, taken, names in IMPORTS.findall(text):
            if source:
                dots = len(source) - len(source.lstrip("."))
                modules.append((dots, [p for p in source.split(".") if p], [n.split()[0] for n in taken.strip("() \t").replace("\n", ",").split(",") if re.match(r"\s*\w", n)]))
            else:
                modules += [(0, [p for p in n.split()[0].split(".") if p], []) for n in names.split(",") if n.strip()]
    return list(dict.fromkeys(words)), modules, JS_IMPORT.findall(text) if kind == "js" else []


def kind_of(name):
    return "py" if name.endswith((".py", ".pyw")) else "js" if re.search(r"\.[cm]?[jt]s\Z", name) else "sh"


class Schedule:
    """What BB keeps of a schedule, and the files its runs start: named in it, and named or imported by those."""

    def __init__(self, data_dir, one, project, execution, thread, sources):
        self.id, self.keys, self.text, self.bases, self._traced = one, bool(execution.get("env")), "", [], None
        self.data, self.home, self.apart = data_dir, os.path.expanduser("~"), ()
        self.wider = bool(LOOKS_WIDER.search(" ".join(map(str, execution.get("env") or ()))))
        self.script = execution.get("mode") == "script"
        folder = execution.get("workingDirectory")
        folder = folder if isinstance(folder, dict) else {}
        if self.script:
            own = os.path.join(data_dir, "plugins", "automations", "scripts", one)
            name = execution.get("scriptFile")
            self.text = read_plain(os.path.join(own, name)) if isinstance(name, str) else str(execution.get("script") or "")
            self.bases = [folder["path"]] if isinstance(folder.get("path"), str) else [own] if folder.get("type") == "automation-storage" else []
        else:
            self.text = str(execution.get("prompt") or "")
            self.bases = [os.path.join(data_dir, "thread-storage", thread)] if thread else []
        self.bases += [path for owner, path in sources if owner == project and path]
        self.steps = self.folders_in(self.text, self.bases)

    def folders_in(self, text, bases):
        folders = list(bases)
        for word in FOLDER_NAMED.findall(text)[:200]:
            full = _expanded(word)
            folders += [f for f in (full, os.path.dirname(full)) if f != "/" and f not in folders and os.path.isdir(f)][:1]
        for step in [*FOLDER_STEP.findall(text)[:20], *(w for found in MODULES_FROM.findall(text)[:5] for w in found.split(":") if w)]:
            step = _expanded(step)
            folders += [f for f in (os.path.normpath(os.path.join(base, step)) for base in list(folders)) if f not in folders and os.path.isdir(f)]
        return folders[:40]

    @property
    def run_from(self):
        """Where its program works from: the folder the wrapper goes to, or the one it is started in."""
        folder = self.bases[0] if self.bases else None
        for step in FOLDER_STEP.findall(self.text) if self.script else ():
            full = os.path.normpath(os.path.join(folder or "/", _expanded(step)))
            folder = full if os.path.isdir(full) else folder
        return folder

    def ours(self, full):
        """A program named as one lies anywhere in the account; without an ending — where conversations work: elsewhere it is a tool."""
        return any(_inside(full, root) for root in ((self.home, self.data, *self.apart) if PROGRAM_ENDED.search(full) else (os.path.join(self.data, "thread-storage"),)) + tuple(self.bases))

    def step(self, read, at, ran):
        """The parts one text leads to: files that are there; every name it would take a file by; the ends of the names it imports."""
        text, words, modules, scripts = read
        near = [os.path.dirname(at)] if at else []
        folders = list(dict.fromkeys([*near, *ran, *self.steps]))
        known = (at, tuple(folders), tuple(self.bases), self.apart)   # one module of many programs is looked through once
        if at and known in FOUND_PARTS:
            return FOUND_PARTS[known]
        folders = list(dict.fromkeys([*folders, *self.folders_in(text, self.steps)])) if at else folders
        if at and "sys.path" in text:
            folders += [f for w in QUOTED_FOLDER.findall(text)[:200] for f in (os.path.normpath(os.path.join(base, w)) for base in [*near, os.path.dirname(near[0]), *self.bases])
                        if f not in folders and os.path.isdir(f)]
        parts, stand, taken_by = {}, set(), set()

        def take(word, folders, started=False):
            hit = False
            for folder in [""] if os.path.isabs(word) else folders:
                for full, program, a_folder, a_file, runs in file_at(folder + "/" + word if folder else word):
                    if full in stand:
                        hit = hit or full in parts
                        continue
                    if (program or started) and not a_folder:
                        stand.add(full)
                    if a_file and (program or started or runs) and (self.ours(full) or program and at is None):
                        stand.add(full)
                        parts[full] = hit = True
            return hit

        for word, started in words:
            word = _expanded(word)
            word = re.split(r"\$\{[^}]*\}|\$\w+|\{[^}]*\}|%s", word)[-1].lstrip("/") if re.search(r"[${%]", word) else word
            if word:
                take(word, folders, started)
        for name in scripts:
            base = re.sub(r"\.[cm]?js\Z", "", name)
            for end in ("", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", "/index.js", "/index.mjs", "/index.cjs", "/index.ts"):
                take(base + end, near)
        for dots, path, taken in modules:
            if not path and not dots:
                continue
            where = [os.path.normpath(os.path.join(near[0], *[".."] * (dots - 1)))] if dots and near else folders
            ways = [path[:i] for i in range(1, len(path) + 1)] + [[*path, one] for one in taken]
            if dots or path[0] not in getattr(sys, "stdlib_module_names", ()):
                taken_by |= {"/" + "/".join(way) + end for way in ways for end in (".py", "/__init__.py")}
            for way in ways:
                take("/".join(way) + ".py", where)
                take("/".join(way) + "/__init__.py", where)
        FOUND_PARTS[known] = parts, stand, taken_by
        return FOUND_PARTS[known]

    @property
    def traced(self):
        """Its files that are there; the names it would take a file by; the ends of names that may be its modules; was all of it looked through."""
        if self._traced is None:
            found, stand, ends = self.step((self.text, *names_in(self.text, "sh" if self.script else "words")), None, [])
            parts, stand, ends, whole = dict(found), set(stand), set(ends), True
            self.wider = self.wider or bool(LOOKS_WIDER.search(self.text))
            self.apart = tuple(sorted({os.path.dirname(full) for full in parts if not self.ours(full)}))   # a program of the common tools: its folder counts too
            look, ran = list(parts), list(dict.fromkeys(map(os.path.dirname, parts)))
            while look:
                at = look.pop()
                if len(parts) > PROGRAM_PARTS:
                    whole = False
                    break
                if at not in READ_PARTS:
                    try:
                        read = read_plain(at)
                        first = re.match(r"#!.*\b(python|node)", read)
                        kind = kind_of(at) if PROGRAM_ENDED.search(at) or not first else {"python": "py", "node": "js"}[first.group(1)]
                        READ_PARTS[at] = (read, *names_in(read, kind))
                    except OSError:
                        READ_PARTS[at] = None if PROGRAM_ENDED.search(at) else ("", [], [], [])   # a large program of the system's kind has no parts here
                if READ_PARTS[at] is None:
                    whole = False
                    continue
                self.wider = self.wider or bool(LOOKS_WIDER.search(READ_PARTS[at][0]))
                more, names, imported = self.step(READ_PARTS[at], at, ran)
                look += [one for one in more if one not in parts]
                parts.update(more)
                stand |= names
                ends |= imported
            self._traced = parts, stand, tuple(ends) if self.wider else (), whole
        return self._traced

    def root_of(self, folder):
        """The project, or the storage of the conversation, the folder lies in; None — neither."""
        stored = os.path.join(self.data, "thread-storage")
        own = [os.path.join(stored, os.path.relpath(folder, stored).split("/")[0])] if folder != stored and _inside(folder, stored) else []
        return max((os.path.realpath(root) for root in (*own, *self.bases) if root != stored and _inside(folder, os.path.realpath(root))), key=len, default=None)

    @functools.cached_property
    def named(self):
        """The files the schedule's own text names: each by one name that leads to one file."""
        found, folder = set(), self.run_from
        for word, _ in names_in(self.text, "sh" if self.script else "words")[0]:
            word = _expanded(word)
            if re.search(r"[${%*?]", word):
                continue
            first = [os.path.normpath(os.path.join(folder or "/", word))] if folder or os.path.isabs(word) else []
            there = {os.path.realpath(one) for one in first if os.path.isfile(one)} or {
                os.path.realpath(one) for one in (os.path.join(base, word) for base in self.steps) if os.path.isfile(one)}
            found |= there if len(there) == 1 else set(map(os.path.realpath, first)) if not there and PROGRAM_ENDED.search(word) else set()
        return found

    @functools.cached_property
    def areas(self):
        """Where its modules may lie: the folder of a file it starts, with those below; at the top of a project — that folder alone."""
        found = set()
        for part in {*filter(PROGRAM_ENDED.search, self.named), *self.step((self.text, *names_in(self.text, "sh" if self.script else "words")), None, [])[0]}:
            folder = os.path.dirname(part)
            root = self.root_of(folder)
            alone = folder == root or any(_inside(top, folder) for top in (self.home, self.data))
            found.add((folder, not alone))
            if self.traced[2] and not alone:   # it looks for modules in other places too
                above = os.path.dirname(folder)
                found.add((os.path.join(root, os.path.relpath(folder, root).split("/")[0]) if root else folder if any(_inside(top, above) for top in (self.home, self.data)) else above, True))
            elif self.traced[2]:
                found.add((folder, folder == root))
        return found

    def runs(self, full):
        """Is the file known to be a part of its program?"""
        return full in self.traced[1]

    def near(self, full):
        """May it be one: a file named as a program lies where the program may take its modules from. Not told apart any closer."""
        if not PROGRAM_ENDED.search(full):
            return False
        parts, _, ends, whole = self.traced
        return (any(_inside(full, folder) if below else os.path.dirname(full) == folder for folder, below in self.areas)
                or (not whole or bool(ends) and full.endswith(ends)) and any(_inside(full, root) for root in (*self.steps, *map(os.path.dirname, parts))))


def programs_in(folder):
    """Files named as programs in the folder and below, but for those brought from elsewhere."""
    found = []
    for at, folders, files in itertools.islice(os.walk(folder), 2000):
        folders[:] = [one for one in folders if one not in ("node_modules", ".git", "__pycache__", ".venv", "venv")]
        found += [os.path.join(at, one) for one in files if PROGRAM_ENDED.search(one)]
        if len(found) > 2000:
            break
    return found


def schedules_of(data_dir, bb):
    """Schedules that run a program, and the live ones that ask an agent (their words may name a program too). None — could
    not be read: not the same as «there are none»."""
    if data_dir not in SCHEDULES:
        SCHEDULES[data_dir] = None
        path = os.path.join(data_dir, "plugins", "automations", "data.db") if data_dir else ""
        if not os.path.exists(path):
            SCHEDULES[data_dir] = []
            return []
        con = None
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
            if not con.execute("select 1 from sqlite_master where name='automations'").fetchone():
                SCHEDULES[data_dir] = []   # a BB that keeps none
                return []
            rows = con.execute("select * from automations")
            names = [column[0] for column in rows.description]
            rows = [dict(zip(names, row)) for row in rows.fetchall()]
            if not {"id", "enabled", "execution", "project_id"} <= set(names):
                return None
            sources = []
            if rows:
                kept = bb.execute("select 1 from sqlite_master where name='project_sources'").fetchone() if bb else None
                sources = bb.execute("select project_id, path from project_sources").fetchall() if kept else None
                if sources is None:
                    return None
        except sqlite3.Error:
            return None
        finally:
            if con:
                con.close()
        found = []
        for row in rows:
            try:
                execution = json.loads(row["execution"] or "{}")
                if row["enabled"] or execution.get("mode") == "script":
                    found.append(Schedule(data_dir, str(row["id"]), row.get("project_id"), execution, row.get("target_thread_id"), sources))
            except (OSError, ValueError, AttributeError, TypeError):
                continue
        SCHEDULES[data_dir] = found
    return SCHEDULES[data_dir]


def set_by(data_dir, schedules):
    """The people the bridge has written down as those who asked for the schedules; None among them — not written."""
    con, people = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db")), set()
    try:
        for one in schedules:
            rows = [value for start in ("", "channel:*:")
                    for (value,) in (con.execute("select value from state where key glob ?", (start + "schedule:req:*:" + one,)) if con else [])]
            people |= set(rows) or {None}
    finally:
        if con:
            con.close()
    return people


def names_of_archive(path):
    """The files in an archive; None — not known."""
    import tarfile
    import zipfile
    try:
        if os.path.getsize(path) > 5_000_000:
            return None
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as box:
                return box.namelist()[:20_000]
        with tarfile.open(path) as box:
            return [one.name for one in itertools.islice(box, 20_000)]
    except (OSError, EOFError, ValueError, tarfile.TarError, zipfile.BadZipFile):
        return None


PLAIN_SIGNS = str.maketrans({**dict.fromkeys("‐‑‒–—―−", "-"), **dict.fromkeys("‘’‚‛", "'"), **dict.fromkeys("“”„‟", '"'),
                             **dict.fromkeys("\u00a0\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000", " ")})


def text_after(tool_input, full, had, cwd):
    """The file as the edit would leave it; ValueError — the edit does not fit the file as it is."""
    given = tool_input if isinstance(tool_input, dict) else {"patch": tool_input}
    patch_text = next((v for v in given.values() if isinstance(v, str) and "*** Begin Patch" in v), None)
    if patch_text is not None:
        return patched(patch_text, full, had, cwd)
    for field in ("content", "file_text"):
        if isinstance(given.get(field), str):
            return given[field]
    text = had
    for one in given["edits"] if isinstance(given.get("edits"), list) else [given]:
        old, new = (next((one[k] for k in names if isinstance(one.get(k), str)), None) for names in (("old_string", "old_str"), ("new_string", "new_str")))
        if new is None or old is None:
            raise ValueError("edit")
        if not text and not old:
            text = new
            continue
        if text and old and old not in text:   # as the tool does: other line ends, other quotes
            text = text.replace("\r\n", "\n")
            at = text.translate(PLAIN_SIGNS).find(old.translate(PLAIN_SIGNS))
            old = text[at:at + len(old)] if at >= 0 else old
        if not text or not old or old not in text or text.count(old) > 1 and not one.get("replace_all"):
            raise ValueError("edit")
        else:
            text = text.replace(old, new)
    return text


def patched(text, full, had, cwd):
    """The way apply_patch does it: only forwards, a heading must be found, lines without a place go to the end."""
    sections = [(named.group(1), named.group(2).strip(), part) for part in re.split(r"(?m)^\s*\*\*\* (?=(?:Add|Update|Delete) File: |End Patch)", text)
                if (named := re.match(r"(Add|Update) File: (.+)", part))]
    exact = [one for one in sections if os.path.realpath(os.path.join(cwd, one[1])) == os.path.realpath(full)]
    mine = exact or [one for one in sections if full.endswith("/" + os.path.normpath(one[1]))]
    if len(mine) != 1 or "*** Move to:" in mine[0][2]:
        raise ValueError("patch")
    body = mine[0][2].splitlines()[1:]
    if mine[0][0] == "Add":
        return "\n".join(line[1:] for line in body if line.startswith("+")) + "\n"
    if had is None:
        raise ValueError("patch")
    lines, at = had.split("\n"), 0
    lines = lines[:-1] if lines[-1] == "" else lines

    def place(wanted, last=False):
        starts = range(max(0, len(lines) - len(wanted)) if last else at, len(lines) - len(wanted) + 1)
        for same in (str, str.rstrip, str.strip, lambda line: line.strip().translate(PLAIN_SIGNS)):
            for i in starts:
                if [same(line) for line in lines[i:i + len(wanted)]] == [same(line) for line in wanted]:
                    return i
        return None

    for hunk in re.split(r"(?m)^(?=@@)", "\n".join(body)):
        rows = hunk.split("\n") if hunk else []
        rows = rows[:-1] if rows and rows[-1] == "" else rows
        if rows and rows[0].startswith("@@"):
            heading = rows.pop(0)[2:].removeprefix(" ")
            if heading:
                found = place([heading])
                if found is None:
                    raise ValueError("patch")
                at = found + 1
        last = bool(rows) and rows[-1].startswith("*** End of File")
        rows = rows[:-1] if last else rows
        if not rows:
            continue
        old, new = [row[1:] for row in rows if not row.startswith("+")], [row[1:] for row in rows if not row.startswith("-")]
        if not old:
            lines += new
            continue
        found = place(old, last)
        if found is None and old[-1] == "":
            old, new = old[:-1], new[:-1] if new and new[-1] == "" else new
            found = place(old, last)
        if found is None:
            raise ValueError("patch")
        lines[found:found + len(old)], at = new, found + len(new)
    return "\n".join(lines) + "\n"


class TooLong(Exception):
    """The check has gone past its bounds: such a call is refused, not let through."""


def environments_of(line, bb):
    """The folders BB has the threads work in."""
    found = []
    for one in line:
        try:
            row = bb.execute("select e.path from threads t join environments e on e.id=t.environment_id where t.id=?", (one,)).fetchone()
        except (sqlite3.Error, AttributeError):
            row = None
        if row and row[0]:
            found.append(row[0])
    return found


def braces(word, limit=64):
    """a{b,c} as the shell reads it; a filter for another program ({title,state} for jq) is not a list of files."""
    if re.search(r"[\s()|\"\\]", word) and not re.search(r"~|\.\.|/[^/]*\{", word):
        return [word]
    found = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    if not found:
        return [word]
    made = [one for part in found.group(1).split(",") for one in braces(word[:found.start()] + part + word[found.end():], limit)]
    if len(made) > limit:
        raise TooLong
    return made


DATE = re.compile(r"""(?:\$\(|`)\s*date(?:\s+-u)?(?:\s+-d\s+[\w-]+)?\s+\+['"]?(?:%[YmdHMSFTsNjyUVu]|[\d_.:-])+['"]?\s*[)`]""")


class Reach:
    """What of the account a guest conversation may open. In a Telegram one a few things are closed (the agent's sign-in and
    records, other conversations' folders and files); in another channel's everything of the account's folder but the named."""

    only_keys = False

    def __init__(self, event, thread, bb, data_dir, settings, channel):
        self.channel, self.data_dir, self.thread, self.bb = channel, data_dir, thread, bb
        self.home = os.path.realpath(os.path.expanduser("~"))
        self.data = os.path.realpath(data_dir) if data_dir else None
        self.settings, self.event = settings, event
        self.of_records = bool(RECORDS_TOOL.search(str(event.get("tool_name") or "").lower()))
        self.line, _ = line_of(thread, bb)
        self.chat = self.chat_of_line()
        root = settings.get("channelPrivateRoot") if channel else None
        self.root = os.path.realpath(root) if root else None
        self.own = self.own_folders()
        tools = [os.path.join(self.home, p) for p in CHANNEL_OPEN]
        self.read_only = [os.path.realpath(p) for p in (*tools, *(os.path.join(self.home, n) for n in STARTUP))]
        allowed = [*(tools if channel else tools[:len(AGENT_OPEN)]), self.own_output()]
        if channel:
            allowed += [*(settings.get("channelPrivateAllow") or []), *(p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p))]
        self.allowed = [a for a in {os.path.realpath(p) for p in allowed if p} if not _inside(self.home, a)]
        program = shutil.which("context-mode")
        self.records = os.path.dirname(os.path.realpath(program)) if program and _inside(os.path.realpath(program), self.home) else None
        self.known, self.stands, self.commands, self.named, self.text = {}, [], [], [], ""
        named = organisation_tools(named_guest(thread, bb))
        self.work, self.keys = organisation_places(named)
        self.remotes_open = {repository_name(url, "/") for url in named["gitRemotes"]}
        found = Keys([*employee_folder(), *self.own, os.path.realpath(event.get("cwd") or os.getcwd()), *folders_of_bb(bb)], self.home)
        self.keys |= found.files
        self.lists = found.lists - self.keys   # closed, and yet a search over their folder is not refused: no key stands in them
        self.said_search, self.read, self.line_remotes = False, set(), set()
        given = event.get("tool_input")   # the call as it was given, with the texts it writes
        self.whole = "\n".join(v for v in given.values() if isinstance(v, str)) if isinstance(given, dict) else ""
        self.names, self.said = {os.path.basename(p) for p in self.work | self.keys | self.lists}, None   # said: why such a place is closed

    def chat_of_line(self):
        """(bot, chat) of the conversation: whose received files are its own."""
        try:
            con = open_ro(os.path.join(self.data_dir, "plugins", "telegram-projects", "data.db"))
            for one in self.line if con else []:
                place = Place(con, one)
                if place.bound:
                    found = ((place.policy or {}).get("botId"), (place.policy or {}).get("chatId"))
                    return found if all(isinstance(n, int) for n in found) else None
        except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError):
            pass
        return None

    def own_folders(self):
        """The folders BB has for the conversation and for those above it, unless one holds others' files."""
        found = [os.path.realpath(p) for p in environments_of(self.line, self.bb)] or [os.path.realpath(self.event.get("cwd") or os.getcwd())]
        return [f for f in found if not _inside(self.home, f)
                and not (self.root and (_inside(f, self.root) or _inside(self.root, f)))]

    def own_output(self):
        """Claude Code puts a long output of this session into a file and tells the agent to read it."""
        record, session = self.event.get("transcript_path"), self.event.get("session_id")
        if not isinstance(record, str) or not session or not re.fullmatch(r"[\w-]+", str(session)):
            return None
        return os.path.join(os.path.dirname(record), str(session), "tool-results")

    def without_own_output(self, text):
        own = self.own_output()
        for form in (own, own and own.replace(os.path.expanduser("~"), "~", 1)):
            text = text.replace(form, "own-output") if form else text
        return text

    def ours(self, thread):
        """This conversation's thread: one above it, or a subthread."""
        return thread in self.line or bool(self.thread) and self.thread in line_of(thread, self.bb)[0]

    def made_here(self, full):
        """Pictures Codex made lie by session: this conversation's own ones are open."""
        rest = os.path.relpath(full, os.path.join(self.home, ".codex", "generated_images")).split("/")
        if rest[0] in ("..", "."):
            return False
        if rest[0] == str(self.event.get("session_id")):
            return True
        try:
            row = self.bb.execute("select thread_id from events where provider_thread_id=? limit 1", (rest[0],)).fetchone()
            return bool(row) and self.ours(row[0])
        except (sqlite3.Error, AttributeError):
            return False

    def bb_data(self, full):
        """BB's own folder: only skills, what was made for this conversation and the checkout it works in."""
        rest = os.path.relpath(full, self.data).split("/")
        if rest[:2] == ["runtime", "global-skills"] or any(_inside(full, own) for own in self.own):
            return True
        if rest[0] == "thread-storage" and len(rest) > 1:
            return self.ours(rest[1])
        return any(_inside(full, os.path.join(self.data, one)) for one in own_worktree(self.own, self.data))

    def of_others(self, full):
        """A folder of another conversation or a file received in another chat."""
        got = RECEIVED.match(full)
        if got and os.path.isdir(got.group(1)):
            return self.chat is None or (int(got.group(2)), int(got.group(3))) != self.chat
        at = full
        while at not in ("/", self.home, ""):
            if TALK.search(os.path.basename(at)) and at not in self.own and os.path.lexists(os.path.join(at, MARKER)):
                return True
            try:
                owner = json.loads(read_plain(os.path.join(at, ".complete.json"))).get("threadId")
                if isinstance(owner, str) and re.fullmatch(r"(?:isolated:)?thr_\w+", owner):
                    return not self.ours(owner.removeprefix("isolated:"))
            except (OSError, ValueError, AttributeError):
                pass
            at = os.path.dirname(at)
        return False

    def closed(self, full):
        if full not in self.known:
            if len(self.known) > 5000:
                raise TooLong
            self.known[full] = self.is_closed(full)
        return self.known[full]

    def organisations(self, full):
        """Why this place of the organisation's own tools is closed here, or None."""
        if full in self.lists or any(_inside(full, key) for key in self.keys):
            return KEY_FILE_REASON
        if not self.only_keys and any(_inside(full, place) for place in self.work):
            if "tools" not in self.known:
                self.known["tools"] = tools_closed({"work"}, self.thread, self.data_dir, self.bb)
            return self.known["tools"]
        return None

    def is_closed(self, full):
        if why := self.organisations(full):
            self.said = why
            return True
        if self.only_keys:
            return False
        parts = set(full.split("/"))
        if KNOWLEDGE_LAYER in parts:
            self.said = KNOWLEDGE_REASON
            return True
        if ".context-mode" in parts or "context-mode" in parts and os.path.lexists(full) and not any(_inside(full, own) for own in self.own):
            return True
        if any(_inside(full, a) for a in self.allowed):
            return False
        if _inside(full, os.path.join(self.home, ".codex", "generated_images")) and self.made_here(full):
            return False
        if self.data and _inside(full, self.data):
            return not self.bb_data(full)
        if self.of_others(full) or AGENT_FILES.search(full) or OTHER_PROCESS.search(full):
            return True
        if any(_inside(full, own) for own in self.own):
            return False
        if any(_inside(full, os.path.join(self.home, n)) for n in CLOSED) or full.startswith((os.path.join(self.home, ".claude.json"), os.path.join(self.home, ".bb-"))):
            return True
        if not self.channel or full == self.home or not _inside(full, self.home):
            return False
        got = RECEIVED.match(full)
        return not (got and self.chat and (int(got.group(2)), int(got.group(3))) == self.chat)

    def of_talks(self, full):
        """The folder where the conversations have theirs: it says who else the agent talks to."""
        key = ("talks", full)
        if self.only_keys:
            return False
        if key not in self.known:
            found = False
            try:
                with os.scandir(full) as rows:
                    found = any(TALK.search(row.name) and os.path.lexists(os.path.join(row.path, MARKER)) for _, row in zip(range(2000), rows))
            except (OSError, ValueError):
                pass
            self.known[key] = found or "inbox" in full and bool(
                re.search(r"/(?:groups|archive)(?:/\d+)?$", full) and os.path.isdir(full) or os.path.isdir(os.path.join(full, "groups")) and os.path.isdir(os.path.join(full, "archive")))
        return self.known[key]

    def above(self, full, deep=True):
        """Something closed lies deeper in this folder."""
        return self.holds_key(full) or not self.only_keys and self.above_others(full, deep)

    def holds_key(self, full):
        """A key lies deeper: also in the conversation's own folder, where nobody but the connection needs it."""
        if any(_inside(key, full) for key in self.keys):
            self.said_search = True
            return True
        return False

    def above_others(self, full, deep=True):
        return _inside(self.home, full) \
            or bool(self.records and _inside(self.records, full)) or bool(self.data) and _inside(self.data, full) or self.of_talks(full) \
            or deep and any(_inside(up, full) and self.of_talks(up) for up in map(os.path.dirname, self.own))

    def places(self, raw, cwd):
        """Every path the word may mean: braces and patterns as the shell reads them on this very disk."""
        found, words = [], []
        for word in braces(raw):
            word = CLASS_OF_SIGNS.sub("?", os.path.expanduser(word)).replace("[^", "[!")
            word = re.sub(r"\{[^{}\s,]*\.\.[^{}\s,]*\}", "*", word)
            unknown = UNKNOWN.search(word) if "/" in word else None
            if unknown:
                filled = UNKNOWN.sub("*", word)
                before = os.path.join(cwd, word[:unknown.start()] or ".")
                if before.endswith(("/", "/.")) and os.path.realpath(before) == self.home:   # there a name may begin with a dot
                    words.append(word[:unknown.start()] + ".*" + UNKNOWN.sub("*", word[unknown.end():]))
                word = filled
            words.append(word)
        for word in words:
            if not word:
                continue
            if re.match(r"/dev/(?:std(?:in|out|err)|fd/\d+|null|tty|zero|u?random)$", word):
                continue
            whole = os.path.join(cwd, word)
            found.append(os.path.realpath(whole))
            if not re.search(r"[*?\[]", word):
                continue
            # The part of the pattern that stands over the account's folder, whatever lies deeper.
            house, parts = self.home.split("/"), os.path.normpath(whole).split("/")
            if len(parts) >= len(house) and all(fnmatch.fnmatch(h, p) for h, p in zip(house, parts)):
                found.append(os.path.realpath("/".join(house + parts[len(house):])))
            hits = list(itertools.islice(glob.iglob(whole), 1000))
            if len(hits) >= 1000:
                start = os.path.realpath(re.split(r"[^/]*[*?\[]", whole)[0])
                if self.above(start):
                    raise TooLong
                hits = []   # many files of one ordinary folder
            found += [os.path.realpath(hit) for hit in hits]
        return found

    def path_problem(self, raw, cwd, down=True, keys=True):
        """keys=False: only names are asked for, or the folder is where the call stands."""
        return any(self.closed(full) or down and (self.above(full) if keys else not self.only_keys and self.above_others(full)) for full in self.places(raw.strip("'\""), cwd))

    def work_folders(self):
        """The folders other conversations work in too, the checkouts theirs come from included: rules there are everyone's."""
        if "folders" not in self.known:
            found, talks = set(), set()
            try:
                rows = self.bb.execute("select distinct e.path, t.id from threads t join environments e on e.id=t.environment_id where e.path is not null").fetchall()
            except (sqlite3.Error, AttributeError):
                rows = [(own, None) for own in self.own]
            others = {}
            for path, one in rows:
                others.setdefault(path, []).append(one)
            for path, threads in others.items():
                full = os.path.realpath(path)
                if TALK.search(os.path.basename(full)) and os.path.lexists(os.path.join(full, MARKER)):
                    talks.add(full)   # made for one conversation: its results are its own, its rules act on everyone who writes there
                    continue
                if self.data and _inside(full, os.path.join(self.data, "thread-storage")):
                    continue
                if any(one is None or self.thread not in line_of(one, self.bb)[0] for one in threads):
                    found.add(full)   # not only this conversation's, with what it started itself
                found.update(filter(None, [checkout_source(full)]))
            found |= employee_folder()   # everyone's, even while a single conversation works there
            found |= {full for path in folders_of_bb(self.bb) if os.path.lexists(os.path.join(full := os.path.realpath(path), ".bb", "hooks", "guest-thread-guard.py"))}   # another working copy, before anyone works there
            found |= {top for f in found if (top := repository_of(f))}   # an employee's folder: the organisation's rules lie above it
            self.known["folders"] = {f for f in found if not _inside(self.home, f)}
            self.known["talks"] = talks
        return self.known["folders"]

    def ruled(self):
        """The folders whose rules act on more than the one who writes now: the shared ones and the conversations' own."""
        return self.work_folders() | self.known["talks"]

    def own_work(self, full):
        """Is the place in the project this conversation works in, and not in another one that lies inside or beside it?"""
        if "own_work" not in self.known:
            sources, projects = {}, set()
            try:
                for project, path in self.bb.execute("select project_id, path from project_sources where path is not null"):
                    sources.setdefault(project, set()).add(os.path.realpath(path))
                projects = {row[0] for one in self.line for row in self.bb.execute("select project_id from threads where id=?", (one,))}
            except (sqlite3.Error, AttributeError):
                pass
            mine = {path for project in projects for path in sources.get(project, ())}
            mine |= employee_folder()   # a chat with a folder of its own works by the employee's rules too
            tops = mine | {top for f in mine if (top := repository_of(f))}
            # A checkout of the same repository made for this conversation. The folder a thread stands in says nothing: it can be moved.
            for f in map(os.path.realpath, self.own):
                top = repository_of(f)
                if top and checkout_source(top) in tops:
                    mine |= {f, top}
            self.known["own_work"] = mine | tops
            self.known["all_work"] = self.work_folders() | self.known["own_work"] | {path for paths in sources.values() for path in paths}
        nearest = max((f for f in self.known["all_work"] if _inside(full, f)), key=len, default=None)
        return nearest in self.known["own_work"]

    def rules_of(self, folder):
        """The files its rules really are: behind a link, or named in them as @file."""
        key = ("rules", folder)
        if key not in self.known:
            found, look = set(), [os.path.join(folder, name) for name in ("AGENTS.md", "CLAUDE.md", "AGENTS.override.md")]
            while look and len(found) < 50:
                full = os.path.realpath(look.pop())
                if full in found or not _inside(full, folder) or not os.path.isfile(full):
                    continue
                found.add(full)
                try:
                    look += [os.path.join(os.path.dirname(full), one) for one in re.findall(r"(?:^|\s)@([\w./-]+\w)", read_plain(full))]
                except (OSError, ValueError):
                    pass
            self.known[key] = found
        return self.known[key]

    def setup_kind(self, full, away=False):
        """"settings" — a file the organization or its employee is set up by, "rules" — a skill of theirs in its real folder; None — neither."""
        if "setups" not in self.known:
            tops = {top for folder in self.ruled() if (top := repository_of(folder) or folder) and any(os.path.lexists(os.path.join(top, f"organization.{end}")) for end in ("yml", "yaml"))}
            # From the work folders as well: a checkout the line is only about to make has no place of its own yet.
            tops |= {folder for folder in self.ruled() if any(_inside(folder, top) for top in tops)}
            self.known["setups"] = [(top, SETTINGS_OF_ALL, SKILLS_OF_ALL) for top in sorted(tops)] + [
                (one, SETTINGS_OF_ONE, re.compile("skills(?:/|$)")) for one in sorted(employee_folder())]
        for top, settings, skills in self.known["setups"]:
            if not _inside(full, top) or full == top:
                continue
            name = os.path.relpath(full, top)
            if settings.fullmatch(name):
                return "settings"
            if away and any(_inside(one, full) for one in self.setups_in(top)):
                return "settings"   # taken away together with the folder they lie in
            if skills.match(name) or away and name in ("shared", "employees"):
                return "rules"
        return None

    def setups_in(self, top):
        key = ("setups in", top)
        if key not in self.known:
            names = ("employee.y*ml", "passport.y*ml", "capabilities.y*ml", "guest-tools.json", "channels.json", "local/modules.y*ml", "local/installation.json", "local/*-managed.json")
            self.known[key] = {one for name in ("organization.y*ml", *names, *("employees/*/" + name for name in names)) for one in glob.glob(os.path.join(glob.escape(top), name))}
        return self.known[key]

    def is_shared(self, full, away=False):
        """Rules, skills, connections or git's own programs of a folder several conversations work in. Results in outputs/ and
        another project's checkout inside it are ordinary files."""
        if self.setup_kind(full, away):
            return True
        for folder in self.ruled():
            if away and _inside(folder, full):
                return True
            if not _inside(full, folder) or full == folder:
                continue
            parts = os.path.relpath(full, folder).split("/")
            if (parts == NOTES or away and parts == NOTES[:1]) and not TALK_OF_ONE.search(os.path.basename(folder)) and os.path.lexists(os.path.join(folder, MARKER)):
                return True
            if GIT_RUNS.search("/".join(parts)) and parts[0] == ".git" or full in self.rules_of(folder):
                return True
            named = next((i for i, part in enumerate(parts) if part in RULE_FOLDERS), len(parts) - 1 if RULE_FILE.match(parts[-1]) else None)
            if named is None or "outputs" in parts[:named]:
                continue
            if not any(os.path.lexists(os.path.join(folder, *parts[:i], ".git")) for i in range(1, named + 1)):
                return True
        return False

    def shared_kind(self, full, away=False):
        """"rules" — words and skills the agent works by; "settings" — what runs by itself or connects: hooks, connections, git's programs."""
        if not self.is_shared(full, away):
            return None
        if kind := self.setup_kind(full, away):
            return kind
        parts = full.split("/")
        inside = parts[max((i for i, part in enumerate(parts) if part in RULE_FOLDERS), default=len(parts) - 1):]
        skill = inside[0] in (".agents", ".claude", ".codex") and inside[1:2] == ["skills"] and len(inside) > 2
        words = parts[-1].lower().endswith(".md") and not {"hooks", "agents"} & set(inside[1:]) or inside == NOTES[:1]
        return "rules" if ".git" not in parts and (skill or words) else "settings"

    def may_change(self, kind, full):
        """The owner changes everything here; the rules and skills — also a person with access who asks for it: in a group
        whose working tools are on, or in their own private chat."""
        if owners_turn(self.thread):
            return True
        if kind != "rules" or not self.own_work(full) or tools_closed({"work"}, self.thread, self.data_dir, self.bb) or nobody_entitled(self.thread):
            return False
        people = ASKED_BY.get(self.thread)
        if not people or any(one.get("agent") for one in people):
            return False
        CHANGED.append({"thread": self.thread, "file": full, "asked": people})
        return True

    def writes_shared(self, raw, cwd, away=False):
        """Why this shared place is not changed here, or None."""
        raw = raw.strip("'\"")
        if raw.startswith("$") or raw.startswith("`"):
            # What it stands for is not known: a file the line takes from a list where the rules are named may be one of them.
            name = re.fullmatch(r"\$\{?(\w+)\}?", raw)
            if not name:
                return None
            text, made = re.subn(r"\b" + name.group(1) + r"=[\"']?(?:\$\(|`)\s*mktemp\b", "", self.text)
            # file=docs/AGENTS.md is that very file; of out=docs/$(date).md the folder and the name's ends are known: a rule's name may fit.
            rules, asked = sorted(set(RULE_NAMED.findall(self.text))), []
            given = re.findall(r"(?<!\w)" + name.group(1) + r"=[\"']?((?:[\w.~-]*/)*)([\w.~-]*)((?:\$\([^()]*\)|\$\{[^}]*\}|\$\w+|`[^`]*`)?)"
                               r"((?:\$\([^()]*\)|\$\{[^}]*\}|\$\w+|`[^`]*`|[\w./~-])*)(?=(.?))", text, re.S)
            for folder, last, filled, rest, after in given:
                ends = re.search(r"[\w.~-]*$", re.sub(r"\$\([^()]*\)|\$\{[^}]*\}|\$\w+|`[^`]*`", "/", rest)).group(0).lower() if after in "\"' \t\n;&|)" else ""
                fits = [os.path.basename(one) for one in rules if os.path.basename(one).lower().startswith(last.lower()) and os.path.basename(one).lower().endswith(ends) and not DATE.fullmatch(filled)]
                asked += [folder + last] if not filled and after in "\"' \t\n;&|)" else [folder + one for one in ("unknown", *fits)]
            if not (given or made) or any(os.path.normpath(folder) == "." for folder, *_ in given) or re.search(r"\b(?:for|read)\b[^;\n]*\b" + name.group(1) + r"\b", self.text):
                asked += rules
            return next(filter(None, (self.writes_shared(one, cwd) for one in asked if one)), None)
        at = os.path.normpath(os.path.join(cwd, os.path.expanduser(raw)))
        for full in sorted({*self.places(raw, cwd), os.path.join(os.path.realpath(os.path.dirname(at)), os.path.basename(at))}):
            kind = self.shared_kind(full, away)
            if RULES_ONLY and kind != "rules":
                return SHARED_REASON
            if kind and not self.may_change(kind, full):
                if full.endswith("/".join(("", *UNSEEN))):
                    return UNSEEN_REASON
                return SHARED_REASON if kind == "rules" and self.own_work(full) else FOLDER_SETTINGS_REASON
        return None

    def write_problem(self, raw, cwd, away=False):
        return READ_ONLY_REASON if self.writes_tools(raw, cwd) else self.writes_shared(raw, cwd, away) or self.writes_program(raw, cwd, away)

    def writes_program(self, raw, cwd, away=False):
        """С162: a file a schedule runs works later, outside this check, with the account's rights."""
        raw = raw.strip("'\"")
        kept = schedules_of(self.data_dir, self.bb) if raw else []
        if kept == []:
            return None
        words = None
        if raw.startswith(("$", "`")):   # what it stands for is not known: the programs the line itself gives it
            name = re.fullmatch(r"\$\{?(\w+)\}?(/.*)?", raw, re.S)
            rest = name.group(2) or "" if name else ""
            set_to = [w.strip() for w in re.findall(r"(?<!\w)" + name.group(1) + r"=([^\n;&|]*)", self.text)] if name else []
            each = re.findall(r"\bfor\s+" + name.group(1) + r"\s+in\s+([^\n;]*)", self.text) if name else []
            if name and not rest and not set_to and not each and not re.search(r"\bread\b[^;\n]*\b" + name.group(1) + r"\b", self.text):
                return None   # set outside the line: it says nothing of a program
            if set_to or each:
                plain = [w.strip("'\"") + rest for found in [*set_to, *each] for w in found.split() if not re.search(r"[$`]", w)]
                problem = next(filter(None, (self.writes_program(w, cwd, away) for w in dict.fromkeys(plain))), None)
                if problem or not any(re.search(r"[$`]", found) for found in (each if not rest else [w for w in [*set_to, *each] if not re.match(r"[\"']?(?:\$\(|`)\s*mktemp\b", w)])):
                    return problem
            words = os.path.basename(rest) if rest else self.text if name else raw + " " + self.text
            ends = re.sub(r"\$\([^()]*\)|\$\{[^}]*\}|\$\w+|`[^`]*`", "\0", raw).rsplit("\0", 1)[-1]   # what is known of its end
            fulls = {f for one in kept or () for f in one.traced[0] if f.endswith(ends) and re.search(r"(?<![\w.-])" + re.escape(os.path.basename(f)) + r"(?![\w.-])", words)}
        else:
            at = os.path.normpath(os.path.join(cwd, os.path.expanduser(raw)))
            fulls = {*self.places(raw, cwd), at, os.path.join(os.path.realpath(os.path.dirname(at)), os.path.basename(at))}
        if kept is None:
            named = ((PROGRAM_ENDED.search(ends) if ends else PROGRAM_NAME.search(words)) if words is not None else any(PROGRAM_ENDED.search(full) for full in fulls)
                     or away and any(programs_in(full) for full in fulls if os.path.isdir(full)))
            if not named or owners_turn(self.thread):
                return None
            return PROGRAM_UNREAD_REASON if nobody_entitled(self.thread) or STALLED.get(self.thread) is not None else None
        for full in sorted(fulls):
            sure = [one for one in kept if one.runs(full) or away and any(_inside(f, full) for f in one.traced[0])]
            below = programs_in(full) if away and os.path.isdir(full) else []
            near = any(one.near(f) for f in (full, *below) for one in kept)
            problem = (sure or near or below or PROGRAM_ENDED.search(full)) and self.program_problem(full, sure, near)
            if problem:
                return problem
        return None

    def program_problem(self, full, run_by, near):
        """run_by — the schedules known to run the file; near — it lies where one of them may take its modules from. In the turn
        of a failure only the file the schedule itself names is changed, of all the files named as programs: whose the others
        are is not told apart, the owner's conversation changes them."""
        refused, stalled = nobody_entitled(self.thread), STALLED.get(self.thread)
        if stalled is None and not (refused and (run_by or near)) or owners_turn(self.thread):
            return None
        if stalled is None:
            return PROGRAM_REASON
        ids = {one.id for one in run_by}
        if (not any(one.id in stalled and os.path.realpath(full) in one.named for one in run_by) or any(one.keys for one in run_by)
                or len(ids) > 1 and (len(people := set_by(self.data_dir, ids)) != 1 or None in people)):
            return PROGRAM_EVENT_REASON
        if str(self.event.get("tool_name") or "").lower() not in WRITES or os.path.lexists(full) and not os.path.isfile(full):
            return PROGRAM_TOOL_REASON
        if not any(os.path.realpath(one["file"]) == os.path.realpath(full) for one in PROGRAMS):
            try:
                had = read_plain(full) if os.path.lexists(full) else None
                text = text_after(self.event.get("tool_input"), full, had, str(self.event.get("cwd") or os.getcwd()))
            except (OSError, ValueError):
                return PROGRAM_UNFIT_REASON
            PROGRAMS.append({"file": full, "thread": self.thread, "schedules": sorted(ids & set(stalled)), "asked": ASKED_BY.get(self.thread) or [],
                             "text": text, "had": had, "from": sorted({one.run_from or os.path.dirname(full) for one in run_by})})
        return None

    def programs_put(self, name, args, plain, here):
        """Files a command puts by a folder, an archive or a search, without naming them."""
        kept = schedules_of(self.data_dir, self.bb) if name in MOVES - {"ln"} or name in ("tar", "unzip", "find") else []
        if kept == []:
            return []
        at, found = (lambda w: os.path.join(here, os.path.expanduser(w))), []
        after = lambda *names: next((b for a, b in zip(args, args[1:]) if a in names), None) or next((w.split("=", 1)[1] for w in args if w.startswith(tuple(n + "=" for n in names if n.startswith("--")))), None)
        under = lambda folder: [*(f for one in kept or () for f in one.traced[0] if _inside(f, os.path.realpath(folder))), *programs_in(os.path.realpath(folder))]
        if name in MOVES:
            to = after("-t", "--target-directory")
            sources, to = ([w for w in plain if w != to], to) if to else (plain[:-1], (plain or [""])[-1])
            for source in (one for one in sources if os.path.isdir(at(one))):
                for inner in (os.path.relpath(f, at(source)) for f in programs_in(at(source))):
                    found += [os.path.join(to, inner), os.path.join(to, os.path.basename(os.path.normpath(source)), inner)]
            for part in (f for one in kept or () for f in one.traced[0] if _inside(f, os.path.realpath(at(to)))):   # those without an ending too
                inner = os.path.relpath(part, os.path.realpath(at(to)))
                if any(os.path.lexists(os.path.join(at(source), inner)) or inner.split("/")[0] == os.path.basename(os.path.normpath(at(source)))
                       and os.path.lexists(os.path.join(os.path.dirname(os.path.normpath(at(source))), inner)) for source in sources):
                    found.append(part)
        elif name == "find":
            runs = next((i for i, w in enumerate(args) if w in ("-exec", "-execdir", "-ok", "-okdir")), None)
            program = os.path.basename(args[runs + 1]) if runs is not None and len(args) > runs + 1 else ""
            if "-delete" in args or program in CHANGES | MOVES | {"perl", *OPEN_SHELLS} or program == "sed" and any(re.match(r"-[a-zA-Z]*i|--in-place", w) for w in args[runs:]):
                wanted = [b for a, b in zip(args, args[1:]) if a in ("-name", "-iname")]
                starts = list(itertools.takewhile(lambda w: not w.startswith(("-", "(", "!")), args)) or ["."]
                found = [f for start in starts for f in under(at(start)) if not wanted or any(fnmatch.fnmatch(os.path.basename(f), w) for w in wanted)]
        elif name == "unzip" or any(re.match(r"-?[a-zA-Z]*x|--(?:extract|get)$", w) for w in args[:1]) or any(re.match(r"-[a-zA-Z]*x|--(?:extract|get)$", w) for w in args):
            to = after("-d") if name == "unzip" else after("-C", "--directory")
            archive = plain[0] if name == "unzip" and plain else after("-f", "--file") or next((b for a, b in zip(args, args[1:]) if re.fullmatch(r"-?[a-zA-Z]*f", a)), None)
            there = [] if name == "tar" and any(re.match(r"-?[a-zA-Z]*O|--to-stdout$", w) for w in args if w == args[0] or w.startswith("-")) else under(at(to or "."))
            inside = names_of_archive(at(archive)) if there and archive and "-j" not in args else None
            off = next((int(n) for w in args if (n := re.sub(r"^--strip(?:-components)?=", "", w)) != w and n.isdigit()), 0)
            if inside is None:   # what is in it is not known: the programs where it goes, when it is told where
                found = there if to else []
            else:
                names = {os.path.normpath("/".join(one.split("/")[off:])) for one in inside if one.count("/") >= off}
                known = {os.path.relpath(f, os.path.realpath(at(to or "."))) for f in there}
                found = [os.path.join(to or ".", one) for one in sorted(names) if one in known or PROGRAM_ENDED.search(one)]
        return found

    def writes_tools(self, raw, cwd):
        """Would a change there change how the agent's programs, or this check, start?"""
        for full in self.places(raw.strip("'\""), cwd):
            if "/.bb/" in full + "/":
                return True
            if self.data and _inside(full, self.data) and (_inside(full, os.path.join(self.data, "runtime")) or not self.bb_data(full)):
                return True   # skills BB gives every agent, plugins, scripts of schedules
            if any(_inside(full, own) for own in self.own):
                continue
            if any(_inside(full, tools) or _inside(tools, full) and not _inside(self.home, full) for tools in self.read_only):
                return True
        return False

    def leading_folder(self, text, cwd):
        """(folders, the rest of the line) for `cd /a; cd b; …` at its start, while those folders are there to go to."""
        found = []
        while step := re.match(r"""\s*(?:set -[a-z]+\s*(?:;|&&|\n)\s*)?cd\s+("[^"$`\n]*"|'[^'\n]*'|[^\s;&|<>$`"'()*?\[{]+)\s*(?:;|&&|\n)""", text):
            to = step.group(1).strip("'\"")
            full = os.path.realpath(os.path.join(cwd, os.path.expanduser(to)))
            if not to or to == "-" or not os.access(full, os.X_OK) or not os.path.isdir(full):
                break
            found.append(full)
            cwd, text = full, text[step.end():]
        return found, text

    @staticmethod
    def only_named(name, after, text):
        """X=~/.codex opens nothing by itself, when all the line does with X is $X: that is judged where it stands."""
        if name not in AGENT_HOMES and not re.match(r"[ \t]*(?:;|&&|\n|$)", after):
            return False   # given to a program
        own = next((found for found in ASSIGNED.finditer(text) if found.group(1) == name), None)
        rest = text[:own.start()] + " " + text[own.end():] if own else text   # a second X=… is a use of it
        return not re.search(r"environ|getenv|process\.env|\bENV\b", rest) and not re.search(r"\b" + name + r"\b", re.sub(r"\$(?:" + name + r"\b|\{" + name + r"\})", " ", rest))

    def text_problem(self, text, cwd, shell=True, depth=0):
        """The reason to refuse a command line or code, or None."""
        if depth > 4:
            raise TooLong
        refuse = CHANNEL_HOME_REASON if self.channel else ACCOUNT_REASON
        # The folder the line stands in, not the one this check was started from.
        whole = expand_known(HERE_NAMED.sub(".", text) if shell and "PWD=" not in text else text, self.thread, self.data_dir)
        if shell:
            whole = re.sub(r"""(["'])(/[^"'\s$`*?]*)\1(?=/)""", r"\2", whole)   # "/some/folder"/file is one word
            whole = AGENT_HOME_KEPT.sub(lambda found: found.group(1) if self.only_named(found.group(2), whole[found.end():], text) else found.group(0), whole)
        code = joined_names(whole)
        folders, here, unsure, fed = [cwd], cwd, False, []
        if shell:
            text, fed = without_heredocs(whole)
            for body in fed:
                problem = self.text_problem(body, cwd, True, depth + 1)
                if problem:
                    return problem
            if self.channel and re.search(r"\$\{(?:HOME|PWD|OLDPWD)[^}\w]", text):
                return refuse
            leading, text = self.leading_folder(text, cwd)
            if any(self.closed(f) or self.of_talks(f) or not self.only_keys and os.path.basename(f) in (".codex", ".claude") or self.channel and self.above_others(f) for f in leading):
                return refuse
            if leading:
                cwd = here = leading[-1]
                folders = [cwd]
            before = []
            for step in CHANGES_FOLDER.finditer(QUOTED_WORD.sub("''", text)):
                if step.group("open"):
                    before.append(here)
                elif step.group("close"):
                    here = before.pop() if before else here
                else:
                    to = step.group("to").strip("'\"")
                    if re.search(r"[$`]", to) or to == "-":
                        unsure = True
                        continue
                    stands = self.places(to or "~", here)
                    here = stands[-1] if stands else here
                    folders += [f for f in stands if f not in folders]
                if len(folders) > 40:
                    raise TooLong
            named = [f for m in RUN_IN.findall(text) if "$" not in m for f in self.places(m.strip("'\""), here)]
            self.stands = [f for f in named if os.path.isdir(f)]
            folders += [f for f in dict.fromkeys(named) if f not in folders and os.path.isdir(f)]
            if any(self.closed(f) or not self.only_keys and os.path.basename(f) in (".codex", ".claude") or self.of_talks(f) or self.channel and self.above_others(f) for f in folders[1:]):
                return refuse
        else:
            text = whole
        if not self.only_keys and (OTHER_PROCESS.search(text) or shell and "dotglob" in text):
            return refuse
        if self.only_keys and OTHERS_ENVIRONMENT.search(text):
            self.said = KEY_FILE_REASON
            return refuse
        for call, given in UNPACKS_IN.findall(code):
            if call != "copytree" or "dirs_exist_ok" in given:
                said = [w.strip() for w in given.split(",")]
                said = [w.split("=", 1)[1].strip() for w in said if re.match(r"(?:path|extract_dir|dst)\s*=", w)] or [w for w in said if not re.match(r"\w+\s*=", w)][call != "extractall":][:1]
                to = re.fullmatch(r"""(?:\w+\.)?(?:Path\()?["']([^"']+)["']\)?""", said[0]) if said else None
                if any(self.over_list(to[1] if to else ".", one) for one in folders):
                    return UNPACK_REASON
        if shell and "dotglob" in text:   # a star takes the hidden folders too: which folder it stands in
            starred = [re.split(r"[*?\[{]", w)[0] for w in re.split(r"[\s;|&<>()'\"`=]+", text) if re.search(r"[*?\[]", w)]
            if any(self.holds_key(full) for w in starred for one in folders for full in ([one] if "$" in w or "/" not in w else self.places(w.rsplit("/", 1)[0] or "/", one))):
                return refuse
        if not self.only_keys and (SIGN_IN_FILE.search(whole) or SIGN_IN_FILE.search(code)):
            return SETTINGS_REASON
        own = {os.path.basename(o) for o in self.own}
        if not self.only_keys and any(name not in own and any(os.path.isdir(os.path.join(root, name)) for root in {os.path.dirname(o) for o in self.own} | {os.path.join(self.home, "conversations")})
               for name in set(TALK_NAMED.findall(whole))):
            return refuse
        pieces = {w for t in (whole, code) for w in TELEGRAM_PATH_SEPARATORS.split(t) if w.strip("/.") and ("/" in w or w.startswith((".", "~")) or w in self.names)}
        if self.names and re.search("%2f", whole, re.I):   # a socket's path inside an address
            pieces |= {w for w in TELEGRAM_PATH_SEPARATORS.split(re.sub("(?i)%2f", "/", whole)) if "/" in w}
        if any(self.path_problem(w, one, False) for one in folders for w in pieces):
            return refuse
        for inside, before in WALKING.findall(code):
            for raw in [before] if before else [a or b or c for a, b, c in LITERAL.findall(inside)]:
                if raw.startswith(("/", "~", "..")) and self.path_problem(raw, here):
                    return refuse
                if any(self.holds_key(full) for one in folders for full in self.places(re.split(r"[*?\[]", raw)[0].rstrip("/") or ("/" if raw.startswith("/") else "."), one)):
                    return refuse
        if any(self.holds_key(full) for raw in WALKS_FROM.findall(code) for one in folders for full in self.places(raw, one)):
            return refuse
        if self.only_keys:
            pass
        elif not shell or re.search(r"\b(?:python\d*|node|perl|ruby)\b", code):
            put = [w for found in WRITING.findall(code) for w in found if w]
            for w in put:
                problem = self.write_problem(w, here) if "/" in w or w.startswith(("~", ".")) or RULE_FILE.match(w) or SETTING_NAME.fullmatch(w) or w == NOTES[1] else self.writes_program(w, here) if PROGRAM_NAME.fullmatch(w) else None
                if problem:
                    return problem
            run = code[re.search(r"\b(?:python\d*|node|perl|ruby)\b", code).start():] if shell else code   # what the line reads before it is not its place
            run = CODE_NAMED.sub(" ", run)
            problem = WRITES_UNNAMED.search(run) and next(filter(None, (self.writes_shared(w, here) for w in sorted(set(RULE_NAMED.findall(run))))), None)
            if problem:
                return problem
        if not shell:
            return None
        self.text = text
        segments = shell_segments(text)
        self.commands = [words[0] for words, _ in segments]
        self.named = [full for words, _ in segments for w in words[1:] if w.startswith(("/", "~", ".")) for full in self.places(w, here)] if "xargs" in text else []
        for words, fed_by in segments:
            problem = self.command_problem(words, fed_by, cwd, here, folders, unsure, refuse, depth)
            if problem:
                return problem
        return None

    def changed_by(self, name, args, plain, words, here):
        """What else a command changes: files git puts back or takes away, those a search finds or a list names."""
        found = []
        if name == "git":
            at = next((i for i, w in enumerate(args) if w in ("checkout", "restore", "rm", "mv", "apply", "am")), None)
            what, rest = (args[at], args[at + 1:]) if at is not None else (None, [])
            base = next((b for a, b in zip(words, words[1:]) if a == "-C"), "")
            if what == "restore" and {"--staged", "-S"} & set(rest) and not {"--worktree", "-W"} & set(rest):
                rest = []   # the file itself stays
            if what in ("checkout", "restore", "rm", "mv"):
                found = [w for a, w in zip(["", *rest], rest) if not w.startswith("-") and a not in ("-s", "--source", "-b", "-B")]
            elif what:
                found = self.in_patches(rest, here)
            found = [os.path.join(base, w) for w in found] + self.cleaned(args, os.path.join(here, os.path.expanduser(base))) + self.carried(args, os.path.join(here, os.path.expanduser(base)))
        elif name == "gh":
            found = self.carried_by_github(args, here)
        elif name == "glab" and [w for w in args if not w.startswith("-")][:2] in (["mr", "merge"], ["mr", "accept"], ["mr", "create"], ["mr", "new"]):
            both = self.common_checkout(here)
            found = self.carried(["push"], here, True) if {"create", "new"} & set(args[:2]) else [os.path.join(both[1], *UNSEEN)] if both else []
        elif name == "patch":
            found = self.in_patches(args, here)
        elif name in ("perl", "ruby") and any(re.match(r"-[a-zA-Z0-9]*i", w) for w in args):
            found = plain
        elif name == "sort":
            found = [b for a, b in zip(args, args[1:]) if a == "-o"] + [w[2:] for w in args if re.match(r"-o[^\s]", w)]
        elif name in ("ed", "ex", "vim", "vi", "nano") or name in ("yq", "crudini", "dasel") and any(
                re.match(r"-[a-zA-Z]*i|--(?:inplace|in-place|set|del|merge)\b", w) or w in ("put", "delete") for w in args):
            found = plain
        elif name == "find":
            runs = next((i for i, w in enumerate(args) if w in ("-exec", "-execdir", "-ok", "-okdir")), None)
            program = os.path.basename(args[runs + 1]) if runs is not None and len(args) > runs + 1 else ""
            if "-delete" in args or program in CHANGES | MOVES | {"perl", *OPEN_SHELLS} or program == "sed" and any(re.match(r"-[a-zA-Z]*i", w) for w in args[runs:]):
                wanted = [b for a, b in zip(args, args[1:]) if a in ("-name", "-iname", "-path", "-wholename")]
                starts = list(itertools.takewhile(lambda w: not w.startswith(("-", "(", "!")), args)) or ["."]
                found = [full for start in starts for full in self.rules_under(os.path.join(here, os.path.expanduser(start)))
                         if not wanted or any(fnmatch.fnmatch(part, w) for w in wanted for part in (full, *full.split("/")[-4:]))]
        if "xargs" in [os.path.basename(w) for w in words] and (name in CHANGES | MOVES or name in ("sed", "perl") and any(re.match(r"-[a-zA-Z]*i", w) for w in args)):
            found = found + RULE_NAMED.findall(self.text)
        return found

    def cleaned(self, args, here):
        """git clean of what git leaves out (-x, -X): in a common folder that is its hooks, connections and what it keeps for itself."""
        at = next((i for i, w in enumerate(args) if not w.startswith("-") and args[i - 1:i] not in (["-C"], ["-c"])), None)
        if at is None or args[at] != "clean":
            return []
        rest = args[at + 1:]
        flags = list(itertools.takewhile(lambda w: w != "--", rest))
        short = [w for a, w in zip(["", *flags], flags) if re.match(r"-[a-zA-Z]", w) and a not in ("-e", "--exclude")]
        if not any(re.search("[xX]", w.split("e")[0]) for w in short) or "--dry-run" in flags or any("n" in w.split("e")[0] for w in short):
            return []
        named = [w for a, w in zip(["", *rest], rest) if not w.startswith("-") and not re.fullmatch(r"-[a-zA-Z]*e|--exclude", a)] or ["."]
        if any(re.search(r"[*?\[]|^:", w) for w in named):   # a pattern of git's own: it may be anything there
            named = [repository_of(os.path.realpath(here)) or "."]
        found = []
        for full in (os.path.realpath(os.path.join(here, os.path.expanduser(w))) for w in named):
            for folder in self.work_folders() | employee_folder():
                if _inside(folder, full) or _inside(full, folder) and (self.shared_kind(full, True) == "settings" or any(
                        os.path.lexists(os.path.join(full, one)) for one in RULE_FOLDERS)):
                    found.append(os.path.join(folder, ".bb"))
        return found

    def everyones(self):
        """The checkouts everyone's work and rules lie in, each with the names its repository goes by."""
        for shared in sorted({one for f in self.work_folders() if (one := repository_of(f))}):
            yield shared, {shared}.union(*remotes(shared).values())

    def common_checkout(self, at, also=()):
        """(the top of the checkout `at` is in, the common folder's checkout of the same repository, its names), or None: a repository of its own."""
        top = repository_of(os.path.realpath(at))
        if not top:
            return None
        source, ours = checkout_source(top) or top, None
        for shared, theirs in self.everyones():
            if shared == source:
                return top, shared, theirs
            ours = set(also).union(*remotes(top).values()) if ours is None else ours
            if ours & theirs:
                return top, shared, theirs
        return None

    def waiting_rules(self, top, shared, paths=None):
        """The rules in a checkout that are not as its last commit has them; `paths` — only what lies there."""
        lie = [one for one in git_says(top, "ls-files", "-c", "-o", "--exclude-standard") or [] if self.shared_kind(os.path.join(shared, one))
               and (paths is None or any(_inside(os.path.join(top, one), os.path.realpath(p)) for p in paths))]
        kept = {name: said.split()[-1] for said, _, name in (row.partition("\t") for row in (git_says(top, "ls-tree", "-r", "HEAD") or [] if lie else []))}
        return [one for one in lie if differs_from_head(top, one, kept)]

    def named_here(self):
        """The branches and tags this very line makes: {name: (where it starts from, is one that exists put to another place)}."""
        made = {}
        for words, _ in shell_segments(self.text):
            for to, source in refs_written(words):
                made[ref_name(to)] = (source or "", True)
            at = next((i for i, w in enumerate(words) if w in ("checkout", "switch", "branch", "tag")), None)
            if at is None or "git" not in [os.path.basename(w) for w in words[:at]]:
                continue
            rest = words[at + 1:]
            new = next((i for i, w in enumerate(rest) if w in ("-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan")), None)
            if words[at] in ("checkout", "switch"):
                names = rest[new + 1:] if new is not None else []
            else:
                names = [w for a, w in zip(["", *rest], rest) if a not in ("-m", "--message", "-u", "-F") or words[at] == "branch" and a == "-m"] if not {
                    "-d", "-D", "-l", "--list", "--delete", "-a", "-r", "--all", "--remotes", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at",
                    "--show-current", "--edit-description", "--unset-upstream", "-v", "--verify"} & {w.split("=")[0] for w in rest} else []
            names = [w for w in names if not w.startswith(("-", "\0"))]
            if words[at] == "branch" and len(names) > 1 and {"-m", "-M", "--move", "-c", "-C", "--copy"} & set(rest):
                names = names[1::-1]
            if names:
                made[names[0]] = (names[1] if len(names) > 1 else "HEAD", bool({"-B", "-C", "-f", "-M", "--force", "--force-create"} & set(rest)))
        return made

    def goes_along(self, top, shared, here):
        """The rules a commit made in the same line takes along: what is added there already, and what the line itself adds."""
        every, paths = False, []
        for words, _ in shell_segments(self.text):
            at = next((i for i, w in enumerate(words) if w in ("add", "commit", "stage")), None)
            if at is None or "git" not in [os.path.basename(w) for w in words[:at]]:
                continue
            rest = words[at + 1:]
            named = [w for w in rest if not w.startswith("-")]
            whole = any(w in ("--all", "--update") or re.match(r"-[a-zA-Z]*[aAu]", w) for w in rest)
            every = every or whole and (words[at] == "commit" or not named) or any(re.search(r"[*?\[$`]|^:", w) for w in named)
            base = next((b for a, b in zip(words, words[1:]) if a == "-C"), "")
            paths += [os.path.join(here, os.path.expanduser(base), os.path.expanduser(w)) for w in named]
        return (git_says(top, "diff", "--cached", "--name-only", "HEAD") or []) + self.waiting_rules(top, shared, None if every else paths) + [
            os.path.basename(one) for one in RULE_NAMED.findall(self.text)]

    def moved_before(self, here, top, to, sent):
        """What the line does to a separate checkout before its push: branches it brings in or goes over to, patches it takes.
        `to`, `sent` — the repositories and the branch the push goes to: what it takes from there is there already."""
        last = max((i for i, (words, _) in enumerate(shell_segments(self.text)) if {"push", "gh", "glab"} & {os.path.basename(w) for w in words}), default=0)
        for words, _ in shell_segments(self.text)[:last]:
            github = next((i for i, w in enumerate(words) if os.path.basename(w) == "gh"), None)
            if github is not None and {"checkout", "co"} & set(words[github + 1:]):
                yield from self.carried_by_github(words[github + 1:], here, taken=True)
                sent = None
                continue
            at = next((i for i, w in enumerate(words) if w in CARRIES or w in ("am", "apply")), None)
            if at is None or words[at] == "push" or "git" not in [os.path.basename(w) for w in words[:at]]:
                continue
            base = next((b for a, b in zip(words, words[1:]) if a == "-C"), "")
            place = os.path.join(here, os.path.expanduser(base))
            if repository_of(os.path.realpath(place)) != top and base:
                continue
            if words[at] in ("am", "apply"):
                yield from self.in_patches(words[at + 1:], place)
            else:
                names = [w for w in words[at + 1:] if not w.startswith(("-", "\0"))]
                if words[at] in ("checkout", "switch") and "--" not in words and sent and sent[1]:   # the push without a name follows it
                    sent = (names[0], True) if names and "-" not in words else None
                if sent and f"{(to or [''])[0]}/{sent[0]}" not in self.named_here() and (words[at] in ("merge", "rebase") and names in [[f"{one}/{sent[0]}"] for one in to] or words[at] == "pull" and names in [[one, sent[0]] for one in to]):
                    continue
                yield from self.carried(words[at:], place, moved=True)

    def carried(self, args, here, request=False, moved=False):
        """The files a push takes to everyone's repository, or that git brings into the common folder from another branch, named as they
        lie there: rules change the same way whether by hand or through git. What was accepted there already is not a change.
        `request` — a pull request: it may come from a repository of its own; `moved` — a separate checkout, whose push comes later in the line."""
        at = next((i for i, w in enumerate(args) if w in CARRIES or w in ("fetch", "update-ref", "symbolic-ref", "remote")), None)
        if at is None or args[at] not in CARRIES and not refs_written(["git", *args]):
            return []
        what, rest = args[at], [w for w in args[at + 1:] if not w.startswith("\0")]
        pairs = list(zip(["", *rest], rest))
        paths = rest[rest.index("--") + 1:] if "--" in rest else None
        names = [w for a, w in (pairs[:rest.index("--")] if "--" in rest else pairs) if (w == "-" or not w.startswith("-")) and a not in (
            "-m", "-o", "--push-option", "-s", "-X", "--strategy", "-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan", "--source")]
        direct = [w for w in names[:1] if what in ("push", "pull") and re.search(r"[/:]", w)]
        both = self.common_checkout(here, [repository_name(w, here) for w in direct])
        if not both:
            return []
        top, shared, theirs = both
        unknown = [os.path.join(shared, *UNSEEN)]   # what comes cannot be seen: it may be the rules or the settings
        known = remotes(top)
        common = [one for one, urls in known.items() if urls & theirs]

        def is_ref(name):
            return bool(git_says(top, "rev-parse", "-q", "--verify", name + "^{commit}"))

        def differ(*how):
            return git_says(top, "diff", "--name-only", *how)

        def both_ways(first, second):   # None: it cannot be told
            return None if first is None or second is None else [one for one in first if one in second]
        accepted = next(([one] for remote in common for end in ("HEAD", "main", "master") if is_ref(one := f"refs/remotes/{remote}/{end}")), [])
        if not accepted:   # the branch the common folder itself follows
            follows = (git_says(shared, "rev-parse", "--symbolic-full-name", "@{upstream}") or [""])[0].split("/", 3)
            accepted = [one for remote in common if len(follows) == 4 and is_ref(one := f"refs/remotes/{remote}/{follows[3]}")][:1]

        # What is accepted is judged by the names a remote repository's branches go by here: they stay what that repository says.
        for to, source in refs_written(["git", *args]):
            remote, _, branch = to.removeprefix("refs/remotes/").partition("/")
            if to.startswith("refs/remotes/") and remote in common and re.sub("^(?:refs/)?remotes/", "", source or "") != f"{remote}/{branch}" and not (
                    branch == "HEAD" and (source or "").rpartition("/")[2] in ("main", "master") and (source or "").startswith(f"refs/remotes/{remote}/")):
                return unknown

        def adds_rules(ref):
            said = differ(accepted[0] + "..." + ref) if accepted else None
            return said is None or any(self.shared_kind(os.path.join(shared, one)) for one in said)
        # A name that exists already is that branch, whatever the line says of making it.
        if what not in CARRIES:
            return []   # a branch by itself: judged where it is brought in
        made = {name: start for name, (start, forced) in self.named_here().items()
                if not (there := [one for end in ("heads", "tags") if is_ref(one := f"refs/{end}/{name}")]) or forced and not any(map(adds_rules, there))}

        def brought(ref):
            """What a branch adds to where it parted from here, but for what is accepted already."""
            if moved and accepted:   # where the line is by then is not known
                return differ(accepted[0] + "..." + ref)
            return both_ways(differ("HEAD..." + ref), differ(accepted[0] + "..." + ref)) if accepted else differ("HEAD..." + ref)

        def seen(name):
            """The commit a name stands for, None if that is not known until the line runs."""
            fetched = re.search(r"\bfetch\b|\bremote\s+update\b", self.text) or any(refs_written(words) for words, _ in shell_segments(self.text))
            name = "@{-1}" if name == "-" else name
            if name == "@{-1}" and moved and what not in ("checkout", "switch") and re.search(r"\b(?:checkout|switch)\b", self.text):
                name = "HEAD"   # the branch the line has just left
            if ref_name(name) in made:
                start = made[ref_name(name)]
                return seen(start) if start and ref_name(start) not in made else None
            if not is_ref(name):
                far = [f"refs/remotes/{remote}/{name}" for remote in known if is_ref(f"refs/remotes/{remote}/{name}")]
                return far[0] if len(far) == 1 and not fetched else None
            full = (git_says(top, "rev-parse", "--symbolic-full-name", name) or [""])[0]
            return None if fetched and (name == "FETCH_HEAD" or full.startswith("refs/remotes/") and full not in [
                *accepted, *(f"refs/remotes/{remote}/{end}" for remote in common for end in ("HEAD", "main", "master"))]) else name
        if what == "push":
            if {"-d", "--delete"} & set(rest):
                return []
            to = ({repository_name(names[0], top)} if direct and names[0] not in known else known.get(names[0], set())) if names else set()
            if to and not to & theirs and not request:
                return []   # to a repository of its own
            if {"--all", "--mirror", "--tags", "--branches"} & set(rest):
                found = git_says(top, "log", "-m", "--name-only", "--format=", "--all", "--not", *(accepted or [f"--remotes={one}" for one in common]))
            else:
                found, branch = [], (git_says(top, "rev-parse", "--abbrev-ref", "HEAD") or [""])[0]
                mains = [ref.split("/", 3)[-1] for ref in [*accepted, *(git_says(top, "rev-parse", "--symbolic-full-name", *accepted) or [] if accepted else [])]]
                for one in names[1:] or ["HEAD"]:
                    source, _, target = one.lstrip("+").partition(":")
                    if not source:
                        continue
                    target = (target or (branch if source == "HEAD" else source)).removeprefix("refs/heads/")
                    source = branch if source == "HEAD" and branch in made and "HEAD" not in made else source
                    source = seen(source) if ref_name(source) in made else (seen(source) if request else source) or source
                    if source is None:
                        found = None
                        break
                    there = [ref for remote in common if (not names or remote == names[0]) and is_ref(ref := f"refs/remotes/{remote}/{target}")]
                    some = [differ(base + "..." + source) for base in [*accepted, *there]] or [git_says(top, "log", "-m", "--name-only", "--format=", source, "--not", *(f"--remotes={one}" for one in common))]
                    forced = one.startswith("+") or any(w == "-f" or w.startswith("--force") for w in rest)
                    if forced and accepted and None not in some and target in mains:
                        back = differ(accepted[0], source)   # the main line is put to another place: what it had is gone
                        some = [None if back is None else [*dict.fromkeys([*back, *some[0]])]]
                    found = None if found is None or None in some else found + [f for f in some[0] if all(f in more for more in some)]
            if top != shared:
                one = names[1] if len(names) == 2 else "HEAD" if len(names) < 2 else ""
                source, _, target = one.lstrip("+").partition(":")
                here_now = (git_says(top, "rev-parse", "--abbrev-ref", "HEAD") or [""])[0]
                sent = None if request or not one or not source else (target.removeprefix("refs/heads/"), False) if target else (here_now, True) if source == "HEAD" else (source, False)
                before = [os.path.relpath(one, shared) for one in self.moved_before(here, top, [one for one in common if not names or one == names[0]], sent)]
                found = None if found is None else found + before
        else:
            if top != shared and not moved or {"--abort", "--continue", "--quit", "--skip"} & set(rest):
                return []
            main = [*accepted, *(f"refs/remotes/{remote}/{end}" for remote in common for end in ("main", "master"))]
            if what == "pull" and moved and len(names) < 2:
                follows = (git_says(top, "rev-parse", "--symbolic-full-name", "@{upstream}") or [None])[0]
                names = [follows] if follows and follows not in main else []
                if not names:
                    return []
            elif what == "pull":
                return [] if len(names) < 2 or len(names) == 2 and f"refs/remotes/{names[0]}/{names[1]}" in main else unknown
            if what == "stash":
                if not {"pop", "apply"} & set(rest):
                    return [] if moved or {"list", "show", "drop", "clear", "create", "store", "branch"} & set(rest) else [
                        os.path.join(shared, one) for one in self.waiting_rules(top, shared, paths and [os.path.join(here, p) for p in paths])]
                if len(names) < 2 and re.search(r"\bgit\s+stash\s*(?:push\b|save\b|-|&&|;|\n|\d?>)", self.text):
                    return []   # what this very line put aside, judged there
                names = [next((w for w in names if "stash@" in w or re.fullmatch(r"[0-9a-f]{7,40}", w)), "stash@{0}")]
                found = differ(names[0] + "^", names[0])
            elif what == "restore" or what == "checkout" and (paths is not None or len(names) > 1 or names and not seen(names[0]) and (
                    os.path.lexists(os.path.join(here, names[0])) or git_says(top, "ls-files", "--", os.path.join(os.path.realpath(here), names[0])))):
                if what == "restore" and {"--staged", "-S"} & set(rest) and not {"--worktree", "-W"} & set(rest):
                    return []   # the file itself stays
                source = next((b for a, b in pairs if a in ("-s", "--source")), None) or next((w.split("=", 1)[1] for w in rest if w.startswith("--source=")), None)
                if what == "checkout" and names and (paths is not None or is_ref(names[0])):
                    source, names = names[0], names[1:]
                files = [os.path.join(os.path.realpath(here), os.path.expanduser(w)) for w in [*names, *(paths or [])]]
                if source is None:
                    found = [] if moved else self.waiting_rules(top, shared, None if any(re.search(r"[*?\[$`]|^:", w) for w in files) else files)
                elif not (ref := seen(source)):
                    found = None
                else:
                    found = differ("HEAD", ref, "--", *files)
                    found = both_ways(found, differ(accepted[0], ref, "--", *files)) if accepted else found
                    found = None if found is None else found + ([] if moved else self.waiting_rules(top, shared, files))
            elif what in ("checkout", "switch", "reset"):
                if what == "reset" and not {"--hard", "--merge", "--keep"} & set(rest):
                    return []
                lost = self.waiting_rules(top, shared) if not moved and (what == "reset" or {"-f", "--force", "--discard-changes"} & set(rest)) else []
                if not names and what != "reset":
                    found = lost   # a new branch from where one stands
                elif moved and what != "reset":
                    found = brought(ref) if (ref := seen(names[0] if names else "HEAD")) else None
                elif ref := seen(names[0] if names else "HEAD"):
                    found = differ("HEAD", ref)
                    found = both_ways(found, differ(accepted[0], ref)) if accepted else found   # as accepted: no change
                    found = None if found is None else found + lost
                else:
                    found = None
            elif what == "revert" or what == "cherry-pick":
                each = [git_says(top, "log", "--diff-merges=combined", "--name-only", "--format=", w) if ".." in w else differ(w + "^", w) for w in names]
                found = None if None in each else [one for some in each for one in some]
            else:
                each = [brought(ref) if (ref := seen(w)) else None for w in names or (["@{upstream}"] if is_ref("@{upstream}") else [])]
                found = None if None in each else [one for some in each for one in some]
        if found is None:
            return unknown
        if re.search(r"\bcommit\b", self.text):
            found = found + self.goes_along(top, shared, here)
        return [os.path.join(shared, one) for one in dict.fromkeys(found)]

    def carried_by_github(self, args, here, taken=False):
        """A pull request of everyone's repository, opened or merged through GitHub's own program; `taken` — into a separate checkout."""
        words, named, head, rest = [], None, None, iter(args)
        for w in rest:
            flag, _, value = w.partition("=") if w.startswith("--") else (w[:2], "", w[2:].lstrip("=")) if re.match(r"-\w", w) else ("", "", "")
            if not flag:
                words.append(w)
                continue
            if flag in GH_VALUES.get(tuple(words[:2]), ()) or flag in ("-R", "--repo") or words[:1] == ["api"] and flag in GH_VALUES["api"]:
                value = value or next(rest, "")
            named, head = (value if flag in ("-R", "--repo") else named), (value if flag in ("-H", "--head") and words[:1] != ["api"] else head)
        sent = " ".join(args)
        path = words[1] if words[:1] == ["api"] and len(words) > 1 else ""
        writes = path == "graphql" and re.search(r"(?i)merge|updateRef|createRef|createCommit|enqueue|createPullRequest\b", sent) or path and GH_WRITES.search(path) and re.search(
            r"(?:^|\s)(?:-X|--method)[\s=]?(?!GET\b)\w|(?:^|\s)(?:-[fF]|--(?:raw-)?field|--input)\b", sent)
        what = "api" if writes else words[1] if words[:1] == ["pr"] and len(words) > 1 else None
        if what not in ("api", "create", "new", "merge", "checkout", "co"):
            return []
        about = path if what == "api" else words[2] if len(words) > 2 and what not in ("create", "new") else ""
        given = re.search(r"\bGH_REPO=['\"]?([^\s'\";]+)", self.text)
        address = re.search(r"(?:^|/)repos/([\w.-]+/[\w.-]+)|github\.com[/:]([\w.-]+/[\w.-]+)", about) or re.search(r"()([\w.-]+/[\w.-]+)$", named or (given.group(1) if given else ""))
        both = self.common_checkout(here)
        if address:
            name = "/" + (address.group(1) or address.group(2)).lower().removesuffix(".git")
            shared, theirs = next(((one, urls) for one, urls in self.everyones() if any(("/" + url).endswith(name) for url in urls)), (None, None))
            theirs = [url for url in theirs or () if ("/" + url).endswith(name)]
        else:
            _, shared, theirs = both or (None, None, None)
        if not shared:
            return []
        unknown = [os.path.join(shared, *UNSEEN)]
        if what in ("create", "new"):
            return self.carried(["push", "", head.split(":")[-1]] if head else ["push"], here, True) if both and both[1] == shared else unknown
        if what in ("checkout", "co") and not taken and (not both or both[0] != shared):
            return []
        own = [url.removeprefix("github.com/") for url in theirs if re.fullmatch(r"github\.com/[\w.-]+/[\w.-]+", url)]
        number = re.search(r"(?:^|/pull/)(\d+)(?:/\w+)?$", about) if what != "api" else None
        found = github_files(own[0], number.group(1)) if len(own) == 1 and number else None   # of which one it is asked is not known otherwise
        return unknown if found is None else [os.path.join(shared, one) for one in found]

    def in_patches(self, args, here):
        """The files named in a patch: in the line itself or in the file it is read from."""
        texts = [self.text]
        for w in [*args, *re.findall(r"<\s*([^\s;&|<>()]+)", self.text)]:
            try:
                texts.append(read_plain(os.path.join(here, os.path.expanduser(w.strip("'\""))), 1_000_000))
            except (OSError, ValueError):
                pass
        named = [w for text in texts for w in re.findall(r"(?m)^(?:\+\+\+|---|rename to|rename from) (?:[ab]/)?([^\t\n]+)", text)]
        return [w for w in named if w != "/dev/null"]

    def rules_under(self, start):
        """The rules that lie in this folder or right below it."""
        full = os.path.realpath(start)
        found = [one for folder in self.ruled() for one in (*self.rules_of(folder), os.path.join(folder, *NOTES)) if _inside(one, full) and os.path.lexists(one)]
        for folder in (full, *(f for f in self.ruled() if _inside(f, full))):
            found += [os.path.join(folder, n) for n in ("AGENTS.md", "CLAUDE.md", "organization.yml", "employee.yml", "passport.yml", "capabilities.yml", "guest-tools.json", "channels.json", *sorted(RULE_FOLDERS)) if os.path.lexists(os.path.join(folder, n))]
        return found

    def settings_of_git(self, args, words, here):
        """git config that sets what git runs or where it takes its settings; reading them is ordinary."""
        rest = [w for w in args[args.index("config") + 1:] if not re.match(r"--(?:local|worktree|show-origin|show-scope|null|name-only|includes|no-includes|type=.*|bool|int|path)$|-z$", w)]
        scope = {"--global", "--system"} & set(rest)
        rest = [w for w in rest if w not in scope]
        named = [b for a, b in zip(rest, rest[1:]) if a in ("-f", "--file")] + [w.split("=", 1)[1] for w in rest if w.startswith("--file=")]
        rest = [w for a, w in zip(["", *rest], rest) if a not in ("-f", "--file") and w not in ("-f", "--file") and not w.startswith("--file=")]
        if not rest or re.match(r"(?:--(?:get|list)|-l$|get$|list$)", rest[0]):
            return None
        values = [w for w in rest if not w.startswith("-") and w not in ("set", "unset", "edit", "rename-section", "remove-section")]
        other = {"--edit", "-e", "edit", "--rename-section", "rename-section", "--remove-section", "remove-section", "--unset", "--unset-all", "unset"} & set(rest)
        if not other and len(rest) < 2:
            return None   # shows the value
        if scope:
            return READ_ONLY_REASON
        if not (other & {"--edit", "-e", "edit", "--rename-section", "rename-section"} or any(GIT_KEYS.match(w) for w in values)):
            return None
        folders = [b for a, b in zip(words, words[1:]) if a == "--git-dir"] + [w.split("=", 1)[1] for w in words if re.match(r"(?:--git-dir|GIT_DIR|GIT_COMMON_DIR)=", w)]
        named += [w.split("=", 1)[1] for w in words if w.startswith("GIT_CONFIG=")] + [os.path.join(f, "config") for f in folders]
        if named:
            return next(filter(None, (self.write_problem(w, here) for w in named)), None)
        at = next((b for a, b in zip(words, words[1:]) if a == "-C"), here)
        if at.startswith(("$", "`")):
            return None
        top = os.path.realpath(os.path.join(here, os.path.expanduser(at)))
        if not os.path.lexists(top) and re.search(r"\bgit\b[^;&|\n]*\b(?:init|clone)\b", self.text):
            return None   # a project this line only makes
        while top != "/" and not os.path.lexists(os.path.join(top, ".git")):
            top = os.path.dirname(top)
        # A clone this line is still making in the temporary folder: what lies above it there is nobody's project.
        if top not in ("/", "/tmp", "/var/tmp") and self.is_shared(os.path.join(top, ".git", "config")) and not owners_turn(self.thread):
            return SETTINGS_REASON
        return None

    def remote_open(self, address):
        return any(repository_name(one, "/") in self.remotes_open for one in (address, re.sub(r"^git\+", "", address)))

    def uses_ssh(self, name, args):
        """SSH takes the account's key by itself, named or not."""
        if name == "ssh" and args in (["-V"], ["-Q", *args[1:]]) or name == "rsync" and not any(REMOTE_PLACE.match(a) or a.startswith("rsync://") for a in args):
            return None
        if name == "scp" and args and not any(REMOTE_PLACE.match(a) for a in args):
            return None   # between folders here
        return KEY_USE_REASON

    def git_over_ssh(self, words, args, here):
        """Git over SSH goes only to the repositories the installation names."""
        top, i = here, 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-C" and i + 1 < len(args):
                top = next(iter(self.places(args[i + 1], top)), top)
            i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env") else 1
        name, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
        if name == "config" and any(re.search(r"(?i)insteadof|core\.sshcommand", w) for w in rest):
            self.line_remotes.add("*")
        elif name in ("config", "remote") and any((SSH_ADDRESS.search(w) or REMOTE_PLACE.match(w)) and not self.remote_open(w) for w in rest):
            self.line_remotes |= {m[1] for w in rest if (m := re.match(r"(?i)remote\.(.+)\.(?:push)?url", w))} if name == "config" else {
                w for w in rest if not w.startswith("-") and w not in ("add", "set-url")}
        if name not in GIT_NETWORK or name in ("archive", "remote", "submodule") and not {"archive": any(w.startswith("--remote") for w in rest),
                "remote": bool({"update", "show", "prune", "set-head"} & set(rest)) or "-f" in rest, "submodule": bool({"update", "add"} & set(rest))}[name]:
            return None
        if any((m := re.match(r"(?i)remote\..+\.(?:push)?url=(.+)", w)) and (SSH_ADDRESS.search(m[1]) or REMOTE_PLACE.match(m[1])) and not self.remote_open(m[1]) for w in args[:i]):
            return KEY_USE_REASON
        if any(re.search(r"(?i)^GIT_(?:SSH|CONFIG|PROXY_COMMAND)\w*=|core\.sshcommand|insteadof|^GIT_DIR=|^--git-dir", w) for w in words):
            return KEY_USE_REASON
        plain = [w for w in rest if not w.startswith("-")]
        if self.line_remotes and name != "clone" and ("*" in self.line_remotes or self.line_remotes & set(plain) or not re.search(r"^[./~]|^\w+://", "".join(plain[:1])) and not (
                set(plain[:1]) & {line.split("\t")[0] for line in git_says(top, "remote", "-v") or []})):
            return KEY_USE_REASON
        said = [w for w in rest if SSH_ADDRESS.search(w) or REMOTE_PLACE.match(w) and not os.path.lexists(os.path.join(top, w)) and (name != "push" and name != "fetch" and name != "pull" or w == plain[0])]
        urls = [w.split("=", 1)[-1] for w in said]
        if not said and name != "clone":
            rows = [line.split("\t") for line in git_says(top, "remote", "-v") or []]
            known = {row[0] for row in rows}
            wanted = known & set(plain[:2]) if plain and name in ("push", "fetch", "pull", "ls-remote", "remote") and known & set(plain[:2]) else known
            if plain and name in ("push", "fetch", "pull", "ls-remote") and not known & set(plain[:2]) and re.search(r"^[./~]|^\w+://", plain[0]):
                wanted = set()   # a folder or an address of its own, not over SSH
            elif wanted == known and name in ("push", "fetch", "pull") and not any(w in ("--all", "--multiple") for w in rest):
                branch = next(iter(git_says(top, "symbolic-ref", "--short", "-q", "HEAD") or []), "")   # git's own choice where none is named
                asked = ([f"branch.{branch}.pushRemote", "remote.pushDefault"] if name == "push" else []) + [f"branch.{branch}.remote"]
                own = next((said_[0] for one in asked if (said_ := git_says(top, "config", "--get", one))), "origin")
                wanted = {own} if own in known else known
            urls = [row[1].rsplit(" ", 1)[0] for row in rows if row[0] in wanted and len(row) > 1]
            if name == "submodule" or any(w.startswith("--recurse-submodules") for w in rest):
                urls += [line.split(" ", 1)[1] for line in git_says(top, "config", "-f", ".gitmodules", "--get-regexp", r"\.url$") or [] if " " in line]
        return KEY_USE_REASON if any((SSH_ADDRESS.search(u) or REMOTE_PLACE.match(u)) and not self.remote_open(u) for u in urls) else None

    def over_list(self, raw, here):
        """The place itself holds a list of connections, or is one."""
        fulls = {form for full in self.places(raw, here) or [here] for form in (os.path.normpath(full), os.path.realpath(full))}
        return any(_inside(one, full) for one in self.lists for full in fulls)

    def overlays(self, name, args, here):
        """The command lays files with names of their own over a folder, and a list of connections lies there."""
        def value(*flags):
            for i, w in enumerate(args):
                if w in flags and i + 1 < len(args):
                    yield args[i + 1]
                for one in flags:
                    if w.startswith(one + "=" if one.startswith("--") else one) and w != one:
                        yield w[len(one):].lstrip("=")
        def letters(allowed):
            return any(re.fullmatch(rf"-[a-zA-Z0-9]*[{allowed}][a-zA-Z0-9]*", w) for w in args)
        plain, to = [w for w in args if not w.startswith("-")], None
        if name in ("tar", "bsdtar", "gtar", "jar"):
            if (letters("x") or re.fullmatch(r"[a-zA-Z]*x[a-zA-Z]*", args[0] if args else "") or {"--extract", "--get"} & set(args)) and not {"-O", "--to-stdout"} & set(args):
                to = [os.path.join(".", *value("-C", "--directory", "--cd"), *(b for a, b in zip(args, args[1:]) if re.fullmatch(r"-[a-zA-Z]+C", a)))]
        elif name == "unzip":
            to = None if letters("ltvZpcz") else [*value("-d")][-1:] or ["."]
        elif name in ("7z", "7za", "7zr", "7zz", "unrar", "unar"):
            if name == "unar" or plain[:1] in (["x"], ["e"]):
                to = [*value("-o", "-op", "-output-directory")][-1:] or ([plain[-1]] if name == "unrar" and plain[-1].endswith("/") else ["."])
        elif name == "cpio":
            to = [*value("-D", "--directory")][-1:] or ["."] if letters("i") or "--extract" in args else plain[-1:] if letters("p") or "--pass-through" in args else None
        elif name == "pax":
            to = (plain[-1:] if letters("w") else ["."]) if letters("r") else None
        elif name == "ar":
            to = ["."] if plain and "x" in plain[0] or letters("x") else None
        elif name == "patch":
            fed = {w.strip("'\"") for w in re.findall(r"<\s*([^\s<>()]+)", self.text)}
            own = [w for i, w in enumerate(args) if not w.startswith("-") and w not in fed and not (i and re.fullmatch(r"-[ipdFoOrBDVzYg]|--(?:input|strip|directory|output)", args[i - 1]))]
            to = None if own or "--dry-run" in args else [*value("-d", "--directory")][-1:] or ["."]
        elif name == "git":
            i, at = 0, "."
            while i < len(args) and args[i].startswith("-"):
                at = os.path.join(at, args[i + 1]) if args[i] == "-C" and i + 1 < len(args) else at
                i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
            what, given = args[i] if i < len(args) else "", set(args[i + 1:])
            if what == "apply" and ("--apply" in given or not given & {"--check", "--stat", "--numstat", "--summary"}):
                to = [os.path.join(at, *[*value("--directory")][-1:])]
            elif what == "am" and not given & {"--abort", "--quit", "--skip", "--show-current-patch"}:
                to = [next((top for one in self.places(at, here) if (top := repository_of(one))), at)]
        elif name == "gh":
            to = [*value("-D", "--dir")][-1:] or ["."] if plain[1:2] == ["download"] and plain[0] in ("run", "release") else None
        elif name in ("curl", "wget"):
            into = os.path.join(".", *[*value("-P", "--directory-prefix", "--output-dir")][-1:])
            to = [os.path.join(into, re.split(r"[?#]", w)[0].rsplit("/", 1)[-1]) for w in plain if re.match(r"\w+://[^/]+/.", w) and (name == "wget" or letters("O") or "--remote-name" in args)]
            to = [w for w in to if not w.endswith("/")]
        elif any(a == "-m" and b in ("zipfile", "tarfile") for a, b in zip(args, args[1:])):
            at = next((i for i, w in enumerate(args) if w in ("-e", "--extract")), None)
            to = None if at is None else [w for w in args[at + 1:] if not w.startswith("-")][1:2] or ["."]
        elif name in ("cp", "mv", "install", "rsync", "ditto", "rclone"):
            own = name in ("cp", "mv", "install")   # for the others these letters mean something else
            into = [b for a, b in zip(args, args[1:]) if own and re.fullmatch(r"-[a-zA-Z]*t|--t[a-z-]*", a)] + [
                m[1] for w in args if own and (m := re.match(r"(?:--t[a-z-]*=|-[a-su-zA-Z]*t(?=[./~\w]))(.+)", w))]
            into, plain = into[-1:], [w for w in plain if w not in into] if into else plain
            from_, into = (plain, into[0]) if into else (plain[:-1], plain[-1]) if len(plain) > 1 else ([], "")
            is_folder, to = any(os.path.isdir(full) for full in self.places(into, here)) if into else False, []
            for source in from_:
                last = source.rstrip("/").rsplit("/", 1)[-1]
                whole = last in (".", "..") or source.endswith("/") and name == "rsync" or name in ("ditto", "rclone") or own and (letters("T") or any(w.startswith("--no-t") for w in args)) or not is_folder \
                    or re.match(r"[.{\[]", last) and re.search(r"[*?\[{]", last) or "dotglob" in self.text and "*" in last
                to.append(into if whole else os.path.join(into, last))
        return bool(to) and any(self.over_list(one, here) for one in to)

    @staticmethod
    def value_in_history(top, path):
        """An earlier commit of this list has a value written in it: where the history is shown, the list counts as a key."""
        said = git_says(top, "log", "-p", "-m", "--format=", "--", path)
        if said is None:
            return True
        for line in said:
            if not re.match(r"[+-](?![+-]{2} )", line):
                continue
            pairs = re.findall(r"""["']?([\w.-]+)["']?\s*[:=]\s*["']([^"']*)["']""", line)
            if any(SECRET_NAME.search(name) and not PLAIN_VALUE.fullmatch(value) and not re.search(r"(?i)file$|_env(?:_var)?$", name)
                   and not value.startswith(("/", "~/", "./")) for name, value in pairs) or any(
                    SECRET_VALUE.search(re.sub(r"^https?://[^/@]*(?=/|$)", "", value)) for value in re.findall(r"""["']([^"']*)["'](?!\s*:)""", line)):
                return True
        return False

    def git_takes_key(self, args, here):
        """A key in the checkout: git puts it into a commit or shows it from one."""
        top = repository_of(here)
        if not top:
            return False
        while args[:1] and args[0].startswith("-"):   # what stands before the command itself
            args = args[2:] if args[0] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env") else args[1:]
        words = set(args)
        objects = [word.rsplit(":", 1)[1] for word in args if ":" in word]   # a file as a commit has it: HEAD:some/list
        for at in filter(None, objects):
            fulls = [os.path.realpath(os.path.join(one, at)) for one in (top, here)]
            if any(self.organisations(full) or any(_inside(full, key) for key in self.keys) for full in fulls):
                self.said = KEY_FILE_REASON
                return True
        inside = [key for key in self.keys | self.lists if _inside(key, top)]
        plain = [word for word in args[:args.index("--") if "--" in args else None] if not word.startswith("-")]
        flags = [word for word in args if word.startswith("-") and word != "--"]
        named = args[args.index("--") + 1:] if "--" in args else []
        if not named and plain[:1] == ["grep"] and all(re.fullmatch(r"-[nilwEFGPhHcoI]+", w) for w in flags) and all(
                os.path.exists(os.path.join(here, word)) for word in plain[2:]):
            named = plain[2:]
        if named and not any(word.startswith(":") or re.search(r"[*?\[\\]", word) for word in named):
            under = [full for word in named for full in self.places(word, here)]
            inside = [key for key in inside if any(_inside(key, full) or _inside(full, key) for full in under)]

        def changed(key):   # not as the last commit has it, and git does not leave it out
            says = git_says(top, "status", "--porcelain", "--untracked-files=all", "--", key)
            return says is None or bool(says)
        if words & {"add", "stash", "commit", "clean"} and plain[:2] != ["stash", "show"]:
            inside = [key for key in inside if key in self.keys]
            forced = any(re.fullmatch(r"-[a-zA-Z]*[fxX][a-zA-Z]*|--force", w) for w in args) and "commit" not in words or "stash" in words and any(re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*|--all", w) for w in args)
            taken = [key for key in inside if (os.path.lexists(key) if forced else changed(key))]
        elif words & {"archive", "show", "diff", "grep", "bundle", "format-patch", "worktree", "clone", "whatchanged", "diff-tree", "diff-index", "diff-files",
                      "fast-export", "range-diff"} or words & {"log", "reflog"} and any(
                          re.match(r"-[pucm]$|--(?:patch|binary|cc|unified|word-diff|color-words|remerge-diff|diff-merges)|-[GSL]|-U", w) for w in args):
            if plain[:1] == ["show"] and plain[1:] and all(re.fullmatch(r"[^:{]+:[^:]+", word) for word in plain[1:]):
                return False   # files of a commit, looked at above
            if plain[:1] in (["show"], ["diff"], ["log"]) and words & {"--stat", "--shortstat", "--numstat", "--name-only", "--name-status", "--no-patch", "-s"} and all(
                    re.fullmatch(r"--(?:short|num)?stat|--name-(?:only|status)|--no-patch|-s|--oneline|--cached|--staged|-\d+|--(?:format|pretty)=.*", w) for w in flags):
                return False   # names, no contents
            if plain[:1] == ["clone"] and any(re.match(r"(?!file:)\w+://", word) for word in plain) and not any(os.path.lexists(os.path.join(here, word)) for word in plain[1:]):
                return False   # from another place, not from this checkout
            inside = [key for key in inside if key in self.keys or self.value_in_history(top, key)]
            if plain == ["diff"] and not words & {"--no-index"}:
                taken = [key for key in inside if changed(key)]
            else:
                taken = [key for key in inside if words & {"--untracked", "--no-index", "--no-exclude-standard"} or git_says(top, "ls-files", "--", key)]
        else:
            return False
        self.said_search = self.said_search or bool(taken)
        return bool(taken)

    def key_in(self, text, places):
        """A text names the file of a key."""
        for part in dict.fromkeys(TELEGRAM_PATH_SEPARATORS.split(text)):
            if ("/" in part or part.startswith((".", "~")) or part in self.names) and any(self.organisations(one) == KEY_FILE_REASON for at in places for one in self.places(part, at)):
                self.said = KEY_FILE_REASON
                return True
        return False

    def runs_reader(self, words, here):
        """The program the line starts is a file of the conversation's, and a key is named in it."""
        name = os.path.basename(command_name(words)[0])
        for word in words:
            if not word.startswith(("-", "\0")) and (word == words[0] or name in SHELLS or INTERPRETER.fullmatch(name)) and re.search(
                    r"(?:>\|?|\btee\b[^\n;|&]*?\s|\bof=)\s*['\"]?(?:[^\s'\"<>;|&]*/)?" + re.escape(os.path.basename(word)) + r"(?=['\"\s;|&)]|$)", self.whole):
                if self.key_in(expand_known(self.whole), (here,)):
                    return True
            if word.startswith(("-", "\0")) or not re.search(r"/|\.\w+$", word) or re.search(r"\s|://", word):
                continue
            for full in self.places(word, here):
                if full in self.read or len(self.read) > 50 or not PROGRAM_ENDED.search(full) or not any(_inside(full, top) for top in (*self.own, *employee_folder(), "/tmp", "/var/tmp")):
                    continue
                self.read.add(full)
                try:
                    text = read_plain(full, 500_000)
                except (OSError, ValueError):
                    continue
                if self.key_in(expand_known(text) if full.endswith(("sh", "bash")) else text, (here, os.path.dirname(full))):
                    return True
        return False

    def only_lists(self, name, args):
        """Names of files and nothing of what is in them: no key is read by that, unless the names go on to a program that reads."""
        if name not in LISTS_NAMES or any(w in args for w in ("-exec", "-execdir", "-ok", "-okdir", "-x", "-X", "--exec", "--exec-batch", "-fprintf")):
            return False
        return not re.search(r"\$\(|`|<\(", self.text) and {os.path.basename(command) for command in self.commands} <= LISTS_NAMES | READS_NAMES

    def command_problem(self, words, fed, cwd, here, folders, unsure, refuse, depth):
        if os.path.basename(words[0]) in RUNNERS:
            for i, word in enumerate(words[1:], 1):
                if os.path.basename(word) in GOES_DOWN | WITH_R and command_name(words)[0] != os.path.basename(word):
                    problem = self.command_problem(words[i:], True, cwd, here, folders, unsure, refuse, depth)
                    if problem:
                        return problem
        name, args = command_name(words)
        if name in ("cd", "pushd", "popd"):
            return None   # where the line goes is judged step by step, before its commands
        given = [w for w in args if not w.startswith("\0")]
        if prints_key(name, given):
            return PRINTS_REASON
        if (name in UNPACKS | MOVES | {"git", "gh", "curl", "wget", "ditto", "rclone"} or "-m" in given) and self.overlays(name, given, here):
            return UNPACK_REASON
        if name in STARTS or os.path.basename(words[0]) in STARTS:
            skip = os.path.basename(words[0]) == "flock"   # its own file comes first
            for i, word in enumerate(words[1:], 1):
                if word.startswith(("-", "\0")) or re.search(r"\s", word):
                    continue
                if os.path.basename(word) in USE_SSH | UNPACKS | {"git", "gh", "aws", "gcloud", "kubectl", "gpg", "npm", "az", "vault"}:
                    if problem := self.command_problem(words[i:], True, cwd, here, folders, unsure, refuse, depth):
                        return problem
                    break
                if not (skip or words[i - 1].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?|0x[\da-fA-F]+|[\d,-]+|\S*=\S*", word)):
                    break   # another program: what stands after it is its own
                skip = False
        if name in USE_SSH and (problem := self.uses_ssh(name, args)):
            return problem
        if any(SSH_ADDRESS.search(w) for w in words) and name not in SAYS | PATTERN_FIRST | {"git", "gh"} \
                and not all(self.remote_open(w) for w in words if SSH_ADDRESS.search(w)):
            return KEY_USE_REASON
        if name == "git" and (problem := self.git_over_ssh(words, args, here)):
            return problem
        if not self.only_keys and name in OPEN_PROGRAMS and not fed and not [a for a in args if a not in ("-i", "-l", "-q", "-u", "-il", "-li", "--login", "-")]:
            return NESTED_REASON   # an open shell is then told what to do past this check
        nested = name in SHELLS or name in STARTS or os.path.basename(words[0]) in STARTS or name == "ssh" or any(os.path.basename(w) in SHELLS for w in words)
        targets = [w[1:] for w in words if w.startswith("\0")]   # where the output goes
        args = [w for w in args if not w.startswith("\0")]
        shallow = any(re.fullmatch(r"-maxdepth|-L|--max-depth(?:=[01])?|-d", w) and (w.endswith(("=0", "=1")) or args[i + 1:i + 2] in (["0"], ["1"])) for i, w in enumerate(args))
        goes_down = (name in GOES_DOWN or name != "gh" and any(re.fullmatch(r"-[A-Za-z]*R[A-Za-z]*|--(?:recursive|archive|dereference-recursive|no-index)\b.*", w) for w in args)
                     or name in WITH_R and any(re.fullmatch(r"-[A-Za-z]*r[A-Za-z]*|(?:-d)?recurse|--directories=recurse", w) for w in args)
                     or any(a == "-m" and b in PYTHON_M for a, b in zip(args, args[1:]))) and not (
                         shallow and name in {"find", "tree", "du", "fd", "fdfind"} and not {"-exec", "-execdir", "-ok", "-x", "-X"} & set(args))
        if name in PATTERN_FIRST:
            given = [i for i, w in enumerate(args) if re.fullmatch(r"-[a-zA-Z]*e|--regexp", w)]
            if given:
                args = [w for i, w in enumerate(args) if i - 1 not in given]
            elif not any(re.match(r"-[a-zA-Z]*f\b" if name in ("sed", "awk", "gawk", "jq") else r"-[a-zA-Z]*(?:f\b|e)|--(?:regexp|files?)\b", w) for w in args):
                skip = next((i for i, w in enumerate(args) if not w.startswith("-")), None)
                args = args if skip is None else args[:skip] + args[skip + 1:]
        plain = [w for w in args if not w.startswith("-")]
        put = targets + (plain if name in CHANGES or name == "sed" and any(re.match(r"-[a-zA-Z]*i|--in-place", w) for w in args)
                         else plain if name == "mv" else plain[-1:] if name in MOVES else [])
        put += [b for a, b in zip(args, args[1:]) if name in MOVES and a in ("-t", "--target-directory")]
        put += [w.split("=", 1)[1] for w in args if re.match(r"(?:of|--target-directory|--output|--directory-prefix)=", w)]
        put += [w[2:] for w in args if name in ("curl", "wget") and re.match(r"-[oOP][^\s-]", w)]
        put += [b for a, b in zip(args, args[1:]) if name in ("unzip", "tar", "curl", "wget") and a in ("-d", "-C", "-o", "-O", "-P", "--output", "--directory")]
        put += [b for a, b in zip(args, args[1:]) if name in ("curl", "wget") and re.fullmatch(r"-[a-zA-Z]+[oO]", a)]
        if name == "ln":   # a second name of the same file
            put += plain if not any(re.match(r"-[a-zA-Z]*s|--symbolic", w) for w in args) else [w for w in plain[:-1] if self.writes_shared(w, here)]
        if name == "tee":
            own = re.findall(r"\btee\b[^;|&\n]*", self.text)   # its own input is read, and only as that
            read = {w.strip("'\"") for one in own for w in re.findall(r"<\s*([^\s<>()]+)", one)}
            left = {w.strip("'\"") for one in own for w in re.sub(r"<\s*[^\s<>()]+", " ", one).split()}
            put = [w for w in put if w not in read - left or w in targets]
        put += self.changed_by(name, args, plain, words, here)
        if name in MOVES and len(plain) > 1 and (plain[-1].endswith("/") or os.path.isdir(os.path.join(here, os.path.expanduser(plain[-1])))):   # under the same name
            for source in plain[:-1]:
                put.append(os.path.join(plain[-1], os.path.basename(source.rstrip("/"))))
                if source.endswith(("/", "/.")) and os.path.isdir(os.path.join(here, os.path.expanduser(source))):
                    with os.scandir(os.path.join(here, os.path.expanduser(source))) as rows:
                        put += [os.path.join(plain[-1], row.name) for _, row in zip(range(2000), rows) if row.name in RULE_FOLDERS or RULE_FILE.match(row.name) or SETTING_NAME.fullmatch(row.name)]
        if name in MOVES and len(plain) > 1:   # notes that come inside a folder
            for source in plain[:-1]:
                for tail in ("notes.md", "local/notes.md"):
                    if os.path.lexists(os.path.join(here, os.path.expanduser(source), tail)):
                        put += [os.path.join(plain[-1], tail), os.path.join(plain[-1], os.path.basename(source.rstrip("/")), tail)]
        # By a pattern, by its bare name, after a sign of the program's own (@file).
        for w in {part for word in words if not re.search(r"\s", word) for part in (word.lstrip("\0"), word.lstrip("\0").rsplit("@", 1)[-1]) if part}:
            if why := next(filter(None, (self.organisations(full) for one in {cwd, here} for full in self.places(w, one))), None):
                self.said = why
                return refuse
        if name in MOVES | {"rm", "shred", "git", "rmdir", "unlink"} and not (name == "git" and not {"checkout", "restore", "rm", "mv", "clean", "apply"} & set(args)):
            # The folder of a list of connections changes hands with the list in it.
            for full in (full for w in [*plain, *put] for one in {cwd, here} for full in self.places(w, one)):
                if os.path.basename(full) in (".bb", ".codex") and any(os.path.dirname(one) == full for one in self.lists | self.keys):
                    self.said = KEY_FILE_REASON
                    return refuse
        for w in put:
            for one in {cwd, here}:
                problem = self.write_problem(w, one, name in ("rm", "mv", "shred") and w in plain)
                if problem:
                    return problem
        problem = next(filter(None, (self.writes_program(w, here) for w in dict.fromkeys(self.programs_put(name, args, plain, here)))), None)
        if problem:
            return problem
        if name == "git" and "config" in args:
            problem = self.settings_of_git(args, words, here)
            if problem:
                return problem
        if name == "git" and not self.only_keys and {"add", "stash", "commit", "clean"} & set(args) and any(self.above_others(one, self.of_records) for one in (here, *self.stands)):
            return refuse
        if name == "git" and any(self.git_takes_key(args, one) for one in dict.fromkeys((here, *self.stands))):
            return refuse
        if self.runs_reader(words, here):
            return refuse
        above = self.above_others if goes_down and self.only_lists(name, args) else self.above
        if goes_down and not any(os.path.lexists(full) for w in plain for full in self.places(w, here)):
            # No folder is named: it goes down from where it stands, or from what it is fed.
            fed_with = self.named if "xargs" in map(os.path.basename, self.commands) else ()
            if any(above(one, self.of_records) for one in (here, *self.stands, *fed_with)):
                return refuse
        for word in args:
            if nested and re.search(r"\s|;", word):
                problem = self.text_problem(word, here, True, depth + 1)
                if problem:
                    return problem
            if name in ("scp", "rsync", "rclone") and re.match(r"(?:[\w.-]+@)?[\w.-]+:(?!//)", word):
                continue   # a folder of another machine
            for part in {word, *re.split(r"[=:,]", word)}:
                if not part or part.startswith("-") or re.search(r"\s", part) and not os.path.isabs(part):
                    continue
                into = name in MOVES and len(plain) > 1 and word == plain[-1] and not self.channel
                for one in folders:
                    for full in self.places(part, one):
                        if ("/" in part or part.startswith(("~", "."))) and self.closed(full):
                            return refuse
                        if not self.only_keys and name in MOVES and os.path.basename(full) in (".codex", ".claude", ".bb") or self.channel and full == self.home and name not in SAYS:
                            return refuse
                        if (part == word or part.strip("/")) and not into and (
                                goes_down and above(full) or self.channel and name not in ONLY_NAMES and self.above_others(full) or name not in SAYS and self.of_talks(full)):
                            return refuse
                if unsure and not os.path.isabs(part):
                    # A folder only the run will tell: the nearest that matter are tried, and what is really there counts.
                    for one in (self.home, os.path.dirname(cwd)):
                        # Any folder of the home would do for "$p/data": not a sign of the layer, unless a part of the path is like its name.
                        guess = UNKNOWN.search(part) is not None and not any(
                            c.strip("*?.") and fnmatch.fnmatch(KNOWLEDGE_LAYER, c) for w in braces(part) for c in UNKNOWN.sub("*", w).split("/"))
                        if any(full != one and os.path.exists(full) and not (guess and KNOWLEDGE_LAYER in full.split("/")) and self.closed(full)
                               for full in self.places(part, one)):
                            return refuse
        return None


def expand_known(text, thread=None, data_dir=None):
    """$HOME, and what the command itself names just before: X=/some/folder; ls $X."""
    text, known = FOLDS.sub("", text), {}
    if thread:   # the agent has these in its command line, the check may not
        known = {"BB_THREAD_ID": thread, "BB_THREAD_STORAGE": os.path.join(data_dir or "", "thread-storage", thread)}
    for name, folder in AGENT_HOMES.items():
        known[name] = os.environ.get(name) or os.path.join(os.path.expanduser("~"), folder)
    bound = 2 * len(text) + 20_000

    def put(found):
        name = found.group(1) or found.group(2)
        return known.get(name) or os.environ.get(name) or found.group(0)

    def told(text):
        text, before = VARIABLE.sub(put, text), None
        for _ in range(4):
            if text == before:
                break
            before, text = text, OR_ELSE.sub(lambda found: known.get(found.group(1)) or os.environ.get(found.group(1)) or (
                "$" + found.group(1) if found.group(2)[-1] == "?" else found.group(3)), text)
        return text
    for name, listed in LISTED.findall(text):   # a loop over names given in the line itself
        try:
            items = shlex.split(listed)
        except ValueError:
            continue
        if 0 < len(items) <= 64 and not any(re.search(r"[{},\s]", item) for item in items):
            known[name] = items[0] if len(items) == 1 else "{" + ",".join(items) + "}"
    for name, more, value in ASSIGNED.findall(text):
        program = PROGRAM_FOUND.fullmatch(value)
        value = program.group(1) if program else "$" + name if "$(" in value or "`" in value else told(re.sub(r"""["']""", "", value))   # what a command prints is not known
        known[name] = known.get(name, "") + value if more else value
        if len(known[name]) > 4000:
            value = re.sub(r"/(?:\.?/)+", "/", known[name].lstrip())
            if len(value) > 4000 and value[:1] in ("/", "~", ".", "$") and (len(value) <= 4096 or re.search(r"\s", value)):
                raise TooLong
            known[name] = value if len(value) <= 4000 else "$" + name   # data: no path is that long
    text = told(text)
    if len(text) > bound:
        raise TooLong
    return text


def joined_names(text):
    """Code as it would name its files: the account's folder in words, and the parts of one path put together."""
    home = os.path.expanduser("~")
    text = AGENT_HOME_IN_CODE.sub(lambda found: "'" + home + "/" + AGENT_HOMES[found.group(1)] + "'", text)
    text = HOME_IN_CODE.sub(lambda found: "'" + home + (found.group(1) or found.group(2) or "") + "'", text)

    def put(found):
        part, last = found.group(0), None
        while part != last:
            last, part = part, JOINED.sub(lambda sign: "" if sign.group(1) == "+" else "/", part)
        return part
    bound = 3 * len(text) + 20_000
    for _ in range(3):   # home = …; folder = home + "/x"; open(folder + "/y")
        text = before = JOINING.sub(put, text)
        for name, value in list(dict.fromkeys(NAMED_IN_CODE.findall(text)))[:40]:
            plain = value[1:-1] if value[0] in "'\"`" else None
            if plain is not None and not (re.search(r"[/~]|\s", plain) or plain in ("claude", "codex", "bb") or RULE_FILE.match(plain)):
                continue
            if plain is not None:
                text = re.sub(r"\$?\{" + name + r"\}", lambda _: plain, text)
            text = re.sub(r"(?<![\w.$'\"/-])" + name + r"(?![\w'\"]|\s*=[^=])", lambda _: value, text)
            if len(text) > bound:
                raise TooLong
        if text == before:
            break
    return JOINING.sub(put, text)


def started_programs(text):
    """The command lines that code starts: system("…"), run(["…", "…"]), spawn("…", ["…"])."""
    found = []
    for inside in dict.fromkeys(STARTS_PROGRAM.findall(text) + STARTS_PROGRAM.findall(joined_names(text))):
        depth, end = 1, len(inside)
        for i, sign in enumerate(inside):
            depth += (sign == "(") - (sign == ")")
            if not depth:
                end = i
                break
        parts = [a or b or c for a, b, c in LITERAL.findall(inside[:end])]
        if parts:
            found.append(parts[0] if re.search(r"\s", parts[0]) else shlex.join(parts))
    return found


def closing_bracket(text, at):
    """Where the $( opened before `at` ends."""
    depth = 1
    while at < len(text):
        sign = text[at]
        if sign == "\\":
            at += 1
        elif sign == "'":
            at = text.find("'", at + 1)
            if at < 0:
                break
        elif sign == '"':
            at += 1
            while at < len(text) and text[at] != '"':
                at = closing_bracket(text, at + 2) if text.startswith("$(", at) else at + (text[at] == "\\")
                at += 1
        elif sign in "()":
            depth += 1 if sign == "(" else -1
            if not depth:
                return at
        at += 1
    return len(text)


QUOTED, DOLLAR_QUOTED = re.compile(r"'[^']*'"), re.compile(r"\$'(?:\\.|[^'\\])*'", re.S)
BACKTICKED = re.compile(r"`((?:\\.|[^`\\])*)`", re.S)
FED_MARK = re.compile(r"""<<(-?)[ \t]*((?:'[^'\n]*'|"[^"\n]*"|\\.|[^\s;&|()<>'"\\`])+)""")
CASE_OPENS = re.compile(r"\s*(?:(?:then|do|else|elif|if|while|until|time|!|\{)\s+)*case\s.*\sin(?:\s|$)", re.S)
CALLS_BB = re.compile(r"(?<!\w)bb(?!\w)|BB_CLI|vallis-")
NOTHING_BEFORE_BB = re.compile(r"(?:\$\(\)|\$''|\$\{[^{}]*\})+(?=\\?bb\s)")
RUNS_TEXT = {*SHELLS, "trap"}
RUNS_TEXT_NAMED = re.compile(r"(?<![\w.-])(?:" + "|".join(sorted(RUNS_TEXT)) + r")(?![\w.-])")


def calls_bb(text):
    return bool(CALLS_BB.search(re.sub(r"\\\n|[\\'\"]", "", text)))


class Frame:
    """A part of a shell text read by its own rules, until the sign that ends it."""
    SIGNS = {
        "line": re.compile(r"""[\\'"`#;&|()\n]|\$'|\$\(|\$\{|<<|[<>]\(|[<>]&|&>"""),   # commands
        "text": re.compile(r"""[\\"`]|\$\(|\$\{"""),                                      # "…"
        "fed": re.compile(r"""[\\`]|\$\(|\$\{"""),                                        # a text given to a command
        "name": re.compile(r"""[\\'"`}]|\$'|\$\(|\$\{"""),                                # ${…}
        "name in text": re.compile(r"""[\\"`}]|\$\(|\$\{"""),
        "sum": re.compile(r"""[\\`();&|\n]|\$\(|\$\{"""),                                 # $((…))
    }

    def __init__(self, kind, joined=False, sum_like=False):
        self.kind, self.signs, self.line = kind, self.SIGNS[kind], []
        self.joined = joined       # its end does not end the word around it
        self.sum_like = sum_like   # looks like $((…)) and is read as commands
        self.fed, self.cases, self.depth = [], 0, 0


def is_sum(text, at):
    """$((…)) and not a $( (…) ): the first bracket's own end is followed by another. Returns (it is, how much was read)."""
    depth = 0
    for sign in re.compile(r"""[()'"\\;\n]""").finditer(text, at):
        if sign.group() not in "()":
            return False, sign.start() - at
        depth += 1 if sign.group() == "(" else -1
        if not depth:
            return text.startswith(")", sign.end()), sign.start() - at
    return False, len(text) - at


def commands_run(text):
    """The commands a shell line runs, each by itself and at any depth, that call bb or the platform's own programs."""
    found, waiting, read, most = {}, [], 0, 4 * len(text) + 100_000

    def count(much):
        nonlocal read
        read += much
        if read > most:
            raise TooLong

    def later(kind, text):
        count(len(text))
        waiting.append((kind, text))

    def ended(frame):
        line, frame.line = "".join(frame.line), []
        if CASE_OPENS.match(line):
            frame.cases += 1
        elif re.match(r"\s*esac\b", line):
            frame.cases = max(0, frame.cases - 1)
        if calls_bb(line):
            line = NOTHING_BEFORE_BB.sub("", line)
            found[line.strip()] = True
            if RUNS_TEXT_NAMED.search(line):
                try:
                    words = shlex.split(line)
                except ValueError:
                    words = line.split()
                for i, word in enumerate(words):
                    name = os.path.basename(word)
                    if name not in RUNS_TEXT:
                        continue
                    rest = words[i + 1:]
                    count(len(rest))
                    if name in ("eval", "watch", "parallel"):
                        later("line", " ".join(rest))
                    elif name == "trap":
                        later("line", rest[0] if rest else "")
                    else:
                        for n, w in enumerate(rest[:-1]):
                            if w == "<<<" or re.fullmatch(r"-\w*c|--command", w):
                                later("line", rest[n + 1])

    later("line", text)
    while waiting:
        kind, text = waiting.pop()
        if not calls_bb(text):
            continue
        frames, at, word_goes_on = [Frame(kind)], 0, -1
        while True:
            frame = frames[-1]
            sign = frame.signs.search(text, at)
            frame.line.append(text[at:sign.start() if sign else len(text)])
            if not sign:
                break
            start, at, sign = sign.start(), sign.end(), sign.group()
            if sign == "\\":
                if text[at:at + 1] != "\n":
                    frame.line.append(text[start:at + 1])
                at += 1
                word_goes_on = at
            elif sign == "`":
                whole = BACKTICKED.match(text, start)
                if whole:
                    later("line", re.sub(r'\\([`$\\"])' if frame.kind in ("text", "name in text") else r"\\([`$\\])", r"\1", whole.group(1)))
                    frame.line.append("$()")
                    at = whole.end()
            elif sign in ("$(", "<(", ">(") or sign == "(" and frame.kind == "line":
                if sign == "(":
                    ended(frame)
                else:
                    frame.line.append("$()")
                twice = text.startswith("(", at) and sign in ("$(", "(")
                counted, more = is_sum(text, at) if twice else (False, 0)
                count(more)
                frames.append(Frame("sum" if counted else "line", sign != "(", twice))
            elif sign == "${":
                frame.line.append(sign)
                frames.append(Frame("name in text" if frame.kind in ("text", "name in text", "fed") else "name"))
            elif sign == "}":
                frames.pop()
                kept = "".join(frame.line)
                frames[-1].line.append(kept + sign)
                count(len(kept))
                given = re.split("[-+=]", kept, maxsplit=1)[1:]
                if given and re.match(r"\s*\S+\s+\S", given[0]):   # ${x:-a command}
                    later("line", given[0])
            elif sign in ("'", "$'"):
                whole = (QUOTED if sign == "'" else DOLLAR_QUOTED).match(text, start)
                if whole:
                    frame.line.append(whole.group())
                    at = whole.end()
            elif sign == '"':
                if frame.kind == "text":
                    frames.pop()
                    frames[-1].line.append(sign + "".join(frame.line) + sign)
                else:
                    frames.append(Frame("text"))
            elif sign == "#":
                if start == 0 or text[start - 1] in " \t\n;&|()" and start != word_goes_on:
                    end = text.find("\n", at)
                    at = end if end >= 0 else len(text)
                else:
                    frame.line.append(sign)
            elif sign == "<<":
                mark = FED_MARK.match(text, start)
                if text.startswith("<", at):
                    frame.line.append(" <<< ")
                    at += 1
                elif mark:
                    frame.line.append(" ")
                    frame.fed.append((mark.group(1), re.sub(r"""\\(.)|['"]""", lambda one: one.group(1) or "", mark.group(2)), bool(re.search(r"""['"\\]""", mark.group(2)))))
                    at = mark.end()
                else:
                    frame.line.append(sign)
            elif sign in ("<&", ">&", "&>"):
                frame.line.append(sign)
            elif sign == ")" and frame.kind == "sum" and frame.depth > 0:
                frame.depth -= 1
                ended(frame)
            elif sign == "(":   # in $((…))
                frame.depth += 1
                ended(frame)
            elif sign == ")":
                ended(frame)
                if len(frames) > 1 and not frame.cases:
                    frames.pop()
                    word_goes_on = at if frame.joined else -1
            else:   # ; & | and a new line
                ended(frame)
                if sign == "\n" and frame.fed:
                    shell = RUNS_TEXT_NAMED.search(text, text.rfind("\n", 0, start) + 1, start)
                    for tabs, mark, quoted in frame.fed:
                        end = re.compile(("^\t*" if tabs else "^") + re.escape(mark) + r"$", re.M).search(text, at) \
                            or re.compile(("^\t*" if tabs else "^") + re.escape(mark) + r"(?=\))", re.M).search(text, at)
                        count((end.end() if end else len(text)) - at)
                        if not end:
                            break   # what follows is read as commands
                        body, at = text[at:end.start()], end.end() + text.startswith("\n", end.end())
                        if shell or frame.sum_like:
                            later("line", body)
                        if not quoted:
                            later("fed", body)
                    frame.fed = []
        for frame in reversed(frames):   # what was not closed
            ended(frame)
    return list(found)


def run_in_heredocs(text):
    """What the shell runs inside a text it feeds to a command: $(…) and `…`, unless the text's mark is quoted."""
    found = []
    for quote, _, _, body in HEREDOC.findall(text) if "<<" in text else ():
        if quote:
            continue
        found += [re.sub(r"\\([`$\\])", r"\1", run) for run in re.findall(r"\\.|`((?:\\.|[^`\\])*)`", body, re.S) if run]
        for start in re.finditer(r"\\.|\$\(", body, re.S):
            if start.group()[0] == "\\":
                continue   # this sign is only text
            run = body[start.end():closing_bracket(body, start.end())]
            if re.search(r"\bcase\b|#|<<|\$'|`", run):   # there a bracket may stand alone
                found.append(body[start.end():])
                break
            found.append(run)
            if len(found) > 200:
                raise TooLong
    return found


def without_heredocs(text):
    """(the command line without the texts fed to its commands, those of the texts that a shell runs)."""
    fed = []

    def cut(found):
        line = text[text.rfind("\n", 0, found.start()) + 1:found.start()] + found.group(3)
        if any(os.path.basename(w) in SHELLS for w in re.split(r"[\s;&|()]+", line)):
            fed.append(found.group(4))
        return " <fed " + found.group(3) + "\n"
    return HEREDOC.sub(cut, text), fed


def bare(text):
    """The command line without what it only says: texts of messages and commits, patterns to look for, documents it writes."""
    def cut(found):
        line = text[text.rfind("\n", 0, found.start()) + 1:found.start()] + found.group(3)
        runs = re.search(r"\b(?:python\d*|node|bash|sh|zsh|dash|perl|ruby|eval|psql|sqlite3|bb)\b", line)
        headers = "\n".join(patched_files(found.group(4)))
        return found.group(0) if runs else " <fed " + found.group(3) + "\n" + headers + "\n"
    text = HEREDOC.sub(cut, text)
    if not re.search(r"\b(?:ssh\s*\(\)|function\s+ssh|alias\b)", text):
        text = OTHER_MACHINE.sub(lambda found: found.group(1) + "there", text)
    parts, said = re.findall(r"""(?:"(?:[^"\\]|\\.)*"|'[^']*'|\\.|[^;&|\n"'\\])+|[;&|\n"'\\]+""", text, re.S), []
    for part in parts:
        head = part.split()
        if head and (os.path.basename(head[0]) == "bb" or head[0] == "git" and "commit" in head):
            part = PROSE.sub(" -", part)
        elif head and os.path.basename(head[0]) in ("grep", "egrep", "fgrep", "rg"):
            if not FOUND_BY.search(part):
                part = re.sub(r"""^(\s*\S+(?:\s+(?:-[a-zA-Z]*[ABCm]\s+\d+|-[a-zA-Z]*d\s+[a-z]+|-\S+))*\s+)("[^"`$]*"|'[^']*'|[^\s'"`$|;&<>/~(){}*-][^\s'"`$|;&<>/~(){}*]*(?=\s|$))""", r"\1word", part, count=1)
        said.append(part)
    return "".join(said)


def shell_segments(text):
    """[(the words of a single command, whether something is fed to it)]; a word that starts with \\0 is where output goes."""
    def split(part):
        lexer = shlex.shlex(part, posix=True, punctuation_chars=";&|()\n")
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
        return list(lexer)
    text = text.replace("\0", "")
    try:
        words = split(text)
    except ValueError:
        words = []
        for row in text.split("\n"):
            try:
                words += [*split(row), ";"]
            except ValueError:
                words += [*re.sub(r"['\"]", " ", row).split(), ";"]
    found, fed, out = [[]], [False], False
    for word in words:
        if word and not word.strip(";&|()\n"):
            found.append([])
            fed.append(word == "|" or word == "|&")
            continue
        sign = re.match(r"\d*(>{1,2}|<{1,3})\|?&?", word)
        if sign:
            word, out = word[sign.end():], sign.group(1)[0] == ">"
            fed[-1] = fed[-1] or not out
            if not word:
                continue
        parts = [w for w in re.split(r"`|\$\(", word) if w]
        found[-1] += ["\0" + parts[0], *parts[1:]] if out and parts else parts
        out = False
    return [(words, feeds) for words, feeds in zip(found, fed) if words]


def command_name(words):
    for i, word in enumerate(words):
        if word == "command" and words[i + 1:i + 2] in (["-v"], ["-V"]):
            return word, words[i + 1:]
        if re.match(r"[A-Za-z_]\w*=", word) or word.startswith(("-", "\0")) or os.path.basename(word) in WRAPPERS or re.fullmatch(r"[\d.]+[smhd]?", word):
            continue
        return os.path.basename(word), words[i + 1:]
    return "", words


def starts_agent(text, shell):
    if NESTED.search(text) or PACKAGES.search(text):
        return True
    for words, _ in shell_segments(without_heredocs(expand_known(text))[0]) if shell else ():
        name = command_name(words)[0]
        behind = os.path.basename(words[0]) in RUNNERS and name != "command" and any(os.path.basename(w) in ("codex", "claude") and "=" not in w for w in words[1:])
        if (name in ("codex", "claude") or behind) and not {"--version", "--help", "-h", "-V"} & set(words):
            return True
    return False


def patched_files(text):
    """The files a patch changes: the lines it puts there are text, not a command."""
    return re.findall(r"(?m)^\s*\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", text)


# Words of a tool call that are text for people or for a file, not a place.
TEXT_FIELDS = {"content", "new_string", "old_string", "new_str", "old_str", "file_text", "text", "message", "prompt", "description", "query",
               "queries", "title", "body", "caption", "intent", "label", "code", "command", "commands", "script", "pattern", "language", "chars", "plan"}
WRITES = {"write", "edit", "multiedit", "notebookedit", "apply_patch"}


def folders_of(event, cwd=None):
    """Where a call works: the conversation's folder; for a tool of context-mode also the repositories it lies in."""
    cwd = cwd or str(event.get("cwd") or os.getcwd())
    if not RECORDS_TOOL.search(str(event.get("tool_name") or "").lower()):
        return [cwd]
    found, at = [cwd], os.path.dirname(os.path.realpath(cwd))
    while at != os.path.dirname(at):   # every one of them: which it takes is for the tool to decide
        kept = os.path.join(at, ".git")
        if os.path.lexists(os.path.join(kept, "HEAD")) or os.path.lexists(kept) and not os.path.isdir(kept):
            found.append(at)
        at = os.path.dirname(at)
    return found


def records_problem(event, tool_input):
    """A tool of context-mode in a guest conversation: its own records, whatever else the store of the folder holds."""
    found = RECORDS_TOOL.search(str(event.get("tool_name") or "").lower())
    if not found:
        return None
    name, given = found.group(1).replace("-", "_"), tool_input if isinstance(tool_input, dict) else {}
    if name in ("execute", "batch"):   # what they run is judged as a command is
        return None
    if name == "index":   # and what it reads, as a file is; a file is named by its path from the folder the tool works in
        path, names = str(given.get("path") or "").strip(), [str(given.get("source") or "").strip()]
        for base in folders_of(event) if path else ():
            full = os.path.normpath(os.path.join(base, os.path.expanduser(path)))
            try:
                names += [os.path.relpath(f, base) for f in ([os.path.join(full, n) for n in os.listdir(full)] if os.path.isdir(full) else [full]) if os.path.isfile(f)]
            except (OSError, ValueError):
                continue
        return RECORDS_LABEL_REASON if any(RECORDS_NUMBER.fullmatch(n) for n in names) else None
    if name == "search":
        asked = given.get("queries")
        if given.get("scope") == "session" and isinstance(asked, list) and any(isinstance(q, str) and q.strip() for q in asked):
            return None
    if name == "resume" and (not given.get("session") or given["session"] == event.get("session_id")):
        return None
    return RECORDS_REASON


def named_places(value, field=""):
    """Every string of a tool call that may name a file, in lists and nested fields too."""
    if isinstance(value, dict):
        return [p for k, v in value.items() if k not in TEXT_FIELDS for p in named_places(v, k)]
    if isinstance(value, list):
        return [p for v in value for p in named_places(v, field)]
    if not isinstance(value, str) or len(value) > 4096 or "\n" in value:
        return []
    value = value.removeprefix("file://")
    if "://" in value or not ("/" in value or value.startswith(("~", "."))):
        return []
    return [value] if not re.search(r"\s", value) or os.path.isabs(value) or os.path.lexists(os.path.expanduser(value)) else []


def account_problem(tool, commands, code, paths, cwd, tool_input, reach):
    """Every guest conversation: the agent's settings, its sign-in and records and other conversations' files are closed."""
    paths = list(paths)
    if tool == "apply_patch":
        paths += [f.strip() for text in [*commands, *(v for v in tool_input.values() if isinstance(v, str))] for f in patched_files(text)]
        texts = []
    else:
        texts = [(c, True) for c in commands] + code
    if sum(len(t) for t, _ in texts) > 200_000:
        raise TooLong
    texts += [(program, True) for text, _ in list(texts) for program in started_programs(text)]
    texts += [(run, True) for text, shell in list(texts) if shell for run in run_in_heredocs(expand_known(text))]
    places = named_places(tool_input)
    said = [bare(t) if shell else t for t, shell in texts]
    named = [*said, *(joined_names(t) for t in said), *paths, *places]
    named += [os.path.normpath(os.path.join(cwd, w)) for t in named for w in re.split(r"[\s'\"=;|&<>()]+", t) if "/." in w and "//" not in w]
    if reach.only_keys:
        pass
    elif any(AGENT_FILES.search(reach.without_own_output(t)) for t in [*named, cwd]):
        return SETTINGS_REASON
    elif any(RECORDS_NAMED.search(t) for t in said):
        return RECORDS_REASON
    elif any(SIGN_IN_NAMED.search(t) and AGENT_NAMED.search(t) and (HOME_NAMED.search(t) or os.path.dirname(reach.home) + "/" in t) for t in said):   # in parts, by a loop, from a variable: it is still this file
        return SETTINGS_REASON
    elif any(starts_agent(t, shell) for t, (_, shell) in zip(said, texts)):
        return NESTED_REASON
    if reach.home != "/":
        # A patch in a command is an edit too.
        patched = [(f.strip(), at) for text in commands if re.search(r"(?<![\w-])apply_?patch\b", text) for f in patched_files(text)
                   for at in (cwd, *reach.leading_folder(text, cwd)[0][-1:])]
        for problem in (reach.write_problem(p, at) for p, at in [*((p, cwd) for p in paths if tool.lower() in WRITES), *patched]):
            if problem:
                return problem
        names_only = re.fullmatch(r"(?:.*[_.])?(?:glob|ls|list_?dir(?:ectory)?|list_files)", tool.lower()) is not None
        searches = not names_only and re.search(r"grep|search|index|archive|zip", tool.lower()) is not None
        if searches and not any(isinstance(tool_input.get(k), str) and tool_input.get(k) for k in ("path", "file_path", "folder", "directory")) and tool.lower().endswith("grep"):
            paths.append(".")   # no folder named: from where it stands
        if (any(reach.path_problem(p, cwd, True, not names_only) for p in paths) or reach.path_problem(cwd, cwd, reach.channel, False)
                or searches and any(reach.holds_key(full) for p in places if not re.search(r"(?i)cwd|workdir", p) for full in reach.places(p, cwd))
                or any(reach.path_problem(p, cwd, reach.channel and reach.home in reach.places(p, cwd)) for p in places)):
            return CHANNEL_HOME_REASON if reach.channel else ACCOUNT_REASON
        for text, (_, shell) in zip(said, texts):
            problem = reach.text_problem(text, cwd, shell)
            if problem:
                return problem
    if reach.channel:
        return private_problem([t for t, _ in texts], paths, cwd,
                               {"privateRoot": reach.settings.get("channelPrivateRoot"), "privateAllow": reach.settings.get("channelPrivateAllow") or []})
    return None


class KeysOnly(Reach):
    """A group with shared memory is as the owner's own chat for everything else; the keys are closed there too: others write in it."""
    only_keys = True

    def write_problem(self, raw, cwd, away=False):
        return None

    writes_program = writes_shared = settings_of_git = lambda self, *args, **more: None

    def programs_put(self, *args):
        return []

    changed_by = programs_put


def shared_keys_problem(commands, code, paths, cwd, tool_input, event, thread, bb, data_dir):
    """The reason not to let a call of such a group touch a key, or None."""
    tool = str(event.get("tool_name") or "")
    if tool.lower().endswith("grep"):
        paths = paths_of({k: v for k, v in tool_input.items() if k != "pattern"})
    try:
        reach = KeysOnly(event, thread, bb, data_dir, {}, False)
        problem = account_problem(tool, commands, code, paths, cwd, tool_input, reach)
        return problem and (reach.said or (KEY_SEARCH_REASON if reach.said_search and problem == ACCOUNT_REASON else problem))
    except TooLong:
        return TOO_LONG_REASON
    except Exception:   # what cannot be judged is not let through
        return FAILED_REASON


# What the bridge itself puts into a conversation's folder: links to the installation's connections and one approval.
LINKED = (".codex/config.toml", ".mcp.json")
KNOWN_KEYS = {"$schema", "enableAllProjectMcpServers", "enabledMcpjsonServers", "permissions"}
SET_ASIDE = ".set-aside-"


def hooks_off(path):
    """Does this settings file switch the agent's hooks off? One that cannot be read counts as such if it says so in words."""
    try:
        text = read_plain(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    if path.endswith(".json"):
        try:
            data = json.loads(text) if text.strip() else {}
            return not isinstance(data, dict) or bool(data.get("disableAllHooks"))
        except ValueError:
            return "disableAllHooks" in text
    try:
        import tomllib
        def off(value):
            return isinstance(value, dict) and any((k in ("hooks", "codex_hooks") and v is False) or off(v) for k, v in value.items())
        return off(tomllib.loads(text))
    except (ImportError, ValueError):
        return bool(re.search(r"hooks[\"']?\s*=\s*false", text))


def set_aside(path):
    os.rename(path, f"{path}{SET_ASIDE}{int(time.time() * 1000)}")


def write_new(path, text):
    """Only a file that is not there yet: never through a link somebody left in its place."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def put_whole(path, text):
    """Replaces the file as a whole: the guard may run twice at once for one command, and a reader sees one text or the other."""
    part = f"{path}.{os.urandom(8).hex()}"
    try:
        write_new(part, text)
        os.replace(part, path)
    except OSError:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise


def installation_of(data_dir, marked):
    """The folder of the owner's own project: its settings are what a conversation's folder may link to. The mark in the
    folder itself is only a hint, for a BB whose bridge does not name the project."""
    try:
        bridge, bb = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db")), open_ro(os.path.join(data_dir, "bb.db"))
        project = (state_value(bridge, "chat:binding:0") or {}).get("projectId")
        rows = [path for (path,) in bb.execute("select path from project_sources where project_id=? order by is_default desc", (project,)) if path]
        if rows:
            return marked if marked in rows else rows[0]
    except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError):
        pass
    return marked if isinstance(marked, str) and os.path.isabs(marked) else None


def tidy_folder(folder, data_dir):
    """A conversation's own folder keeps only the agent settings the installation put there: anything else is set aside
    (kept under another name) and a missing link of the installation is put back. Returns what was set aside."""
    mark = os.path.join(folder, MARKER)
    try:
        marked = json.loads(read_plain(mark)).get("installation")
    except (OSError, ValueError, AttributeError):
        marked = None
    installation, aside = installation_of(data_dir, marked), []
    if installation and installation != marked:
        if os.path.lexists(mark):
            set_aside(mark) if os.path.isdir(mark) and not os.path.islink(mark) else os.unlink(mark)
        write_new(mark, json.dumps({"installation": installation}) + "\n")
    for name in (".codex", ".claude"):
        if os.path.islink(os.path.join(folder, name)):
            set_aside(os.path.join(folder, name)); aside.append(name)
    for name in LINKED:
        path, source = os.path.join(folder, name), os.path.join(installation, name) if installation else None
        if source and os.path.islink(path) and os.readlink(path) == source:
            continue
        if os.path.lexists(path):
            # The bridge's own link to where the installation was before it moved is not somebody's file.
            if os.path.islink(path) and isinstance(marked, str) and os.readlink(path) == os.path.join(marked, name):
                os.unlink(path)
            else:
                set_aside(path); aside.append(name)
            if source and os.path.exists(source):
                os.symlink(source, path)
    path = os.path.join(folder, ".codex", "hooks.json")
    if os.path.lexists(path):
        set_aside(path); aside.append(".codex/hooks.json")
    for name in ("settings.json", "settings.local.json"):
        path = os.path.join(folder, ".claude", name)
        if not os.path.lexists(path):
            continue
        try:
            data = json.loads(read_plain(path))
            known = {k: v for k, v in data.items() if k in KNOWN_KEYS} if not os.path.islink(path) else None
        except (OSError, ValueError, AttributeError):
            data, known = None, None
        if known is not None and known == data:
            continue
        set_aside(path); aside.append(".claude/" + name)
        write_new(path, json.dumps(known or {"enableAllProjectMcpServers": True}, indent=2) + "\n")
    return aside


def own_folder(at, data_dir):
    """Is it a folder the bridge made for one conversation? By its name and its place, not by a mark anybody could put
    into the account's or the owner's folder: only there the agent's settings are ours to tidy."""
    home = os.path.realpath(os.path.expanduser("~"))
    full, installation = os.path.realpath(at), installation_of(data_dir, None)
    if not TALK.search(os.path.basename(full)) or _inside(home, full) or installation and _inside(os.path.realpath(installation), full):
        return False
    if os.path.lexists(os.path.join(full, MARKER)):
        return True
    beside = os.path.dirname(full)
    with os.scandir(beside) as rows:   # the mark was taken away, but the neighbours have theirs
        return any(TALK.search(row.name) and os.path.lexists(os.path.join(row.path, MARKER)) for _, row in zip(range(2000), rows))


def settings_check(thread, data_dir):
    """Before a turn of a guest conversation: the settings its folder gives the agent leave this guard on.
    {"guest": false} — nothing to check; "aside" — what was set aside; "off" — a file of a shared folder or of the account
    that switches the guard off: it is not ours to change, so the turn waits and the owner is told."""
    if not guest_thread(thread, data_dir):
        return {"guest": False}
    bb = open_ro(os.path.join(data_dir, "bb.db"))
    row = bb.execute("select e.path from threads t join environments e on e.id=t.environment_id where t.id=?", (thread,)).fetchone() if bb else None
    home, aside, off, at = os.path.expanduser("~"), [], [], row[0] if row and row[0] else None
    places = [(os.environ.get("CODEX_HOME") or os.path.join(home, ".codex")), os.path.join(home, ".claude")]
    while at and at != "/" and os.path.isabs(at):
        if own_folder(at, data_dir):
            aside += tidy_folder(at, data_dir)
        if os.path.realpath(at) != os.path.realpath(home):
            places += [os.path.join(at, ".codex"), os.path.join(at, ".claude")]
        if os.path.exists(os.path.join(at, ".git")):
            break
        at = os.path.dirname(at)
    for place in places:
        off += [path for path in (os.path.join(place, n) for n in ("config.toml", "settings.json", "settings.local.json")) if hooks_off(path)]
    return {"guest": True, "aside": aside, "off": off}


def folders_of_bb(bb):
    """The folders of this BB's projects: their connections' keys are closed in every conversation."""
    try:
        rows = bb.execute("select distinct path from project_sources limit 500").fetchall() if bb else []
    except sqlite3.Error:   # an older BB
        return []
    return [os.path.realpath(path) for path, in rows if isinstance(path, str) and os.path.isabs(path)]


def guest_account_problem(commands, code, paths, cwd, tool_input, event, thread, bb, data_dir, settings):
    tool = str(event.get("tool_name") or "")
    if tool.lower().endswith("grep"):   # there the pattern is what to look for, not a place
        paths = paths_of({k: v for k, v in tool_input.items() if k != "pattern"})
    try:
        channel = channel_thread(thread, data_dir)
        reach = Reach(event, thread, bb, data_dir, settings, channel)
        problem = account_problem(tool, commands, code, paths, cwd, tool_input, reach)
        return problem and (reach.said or (KEY_SEARCH_REASON if reach.said_search and problem in (ACCOUNT_REASON, CHANNEL_HOME_REASON) else problem))
    except TooLong:
        return TOO_LONG_REASON
    except Exception:   # what cannot be judged is not let through
        return FAILED_REASON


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
        cached = json.loads(read_plain(path))
        # Only "guest" is cached: claiming to be a guest gains nothing.
        if cached.get("guest") is True and 0 <= time.time() - cached["at"] < CACHE_SECONDS:
            return True, data_dir, thread, bb
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    guest = guest_thread(thread, data_dir)
    if guest:
        try:
            put_whole(path, json.dumps({"at": time.time(), "guest": True}))
        except OSError:
            pass   # the next call finds out again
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


MAX_ANCESTORS = 200   # as the bridge counts: deep is not unknown, only endless is


def state_value(con, key):
    row = con.execute("select value from state where key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


class Place:
    """The bridge's record of a conversation. Another channel keeps the same records under its own prefix, and the
    common record of its thread names only the channel."""
    def __init__(self, con, thread):
        self.con, self.channel = con, None
        self.scope = state_value(con, "group:thread:" + thread)
        named = state_value(con, "channel:thread:" + thread)
        if self.scope is None and named is None:
            # The channel's own record without the common ones: left by half, but whose it is is plain.
            row = con.execute("select key from state where key glob 'channel:*:group:thread:' || ?", (thread,)).fetchone()
            named = row[0].removeprefix("channel:").removesuffix(":group:thread:" + thread) if row else None
        self.bound = self.scope is not None or named is not None
        if named is not None or (isinstance(self.scope, str) and self.scope.startswith("channel:")):
            self.channel = named if isinstance(named, str) else str(self.scope).removeprefix("channel:")
            self.scope = self.get("group:thread:" + thread)
        policy = self.get(self.scope) if isinstance(self.scope, str) else None
        self.policy = policy if isinstance(policy, dict) else None

    def get(self, key):
        return state_value(self.con, (f"channel:{self.channel}:" if self.channel is not None else "") + key)


def chat_of(con, bb, thread):
    """The Telegram chat of a conversation or, for a subthread, of the one above it. None: none, or another channel's."""
    seen = set()
    while thread and thread not in seen and len(seen) < MAX_ANCESTORS:
        seen.add(thread)
        place = Place(con, thread)
        if place.channel is not None:
            return None
        if place.policy is not None:
            chat = place.policy.get("chatId")
            return chat if type(chat) is int else None
        row = bb.execute("select parent_thread_id from threads where id=?", (thread,)).fetchone() if bb else None
        thread = row[0] if row else None
    return None


def bound_as_guest(con, thread):
    place = Place(con, thread)
    if not place.bound:
        return False
    if place.channel is not None:
        return True   # the owner's own chat there too: another channel has no owner's conversation yet
    if place.policy is None:
        # A Telegram topic that was deleted leaves its thread to the owner in BB. Any other record is not known.
        return not (isinstance(place.scope, str) and re.fullmatch(r"group:policy:-?\d+:\d+", place.scope)
                    and state_value(con, place.scope) is None)
    value = place.policy
    if value.get("ownerTopic") or value.get("ownerSharedProject"):
        return False
    if value.get("privateChat"):
        return True
    # One rule with the bridge: a group with shared memory has only the owner in it. The bridge switches
    # the memory to "separate" as soon as anyone else appears there.
    return group_memory(con, value.get("chatId")) != "shared"


def shared_group(thread, data_dir):
    """A group whose memory is the owner's: not a guest conversation, and yet not the owner's private one. A topic of the
    owner's own and the owner's private chat are not such."""
    def is_group(con, one):
        policy = Place(con, one).policy or {}
        return isinstance(policy.get("chatId"), int) and policy["chatId"] < 0 and not policy.get("ownerTopic") and not policy.get("ownerSharedProject")
    return any_of_line(thread, data_dir, is_group) is not False


def group_memory(con, chat):
    for (raw,) in con.execute("select value from state where key like ?", (f"rights:%:group:{chat}",)):
        memory = json.loads(raw).get("memory")
        if memory:
            return memory
    kind = con.execute("select value from state where key='rights:install-kind'").fetchone()
    return "separate" if kind and json.loads(kind[0]) == "employee" else "shared"


KEY_FILE_REASON = ("A guest conversation does not open files with keys: the command that needs the key reads it itself. Run that command, "
                   "and do not name the file in the chat.")
KEY_SEARCH_REASON = ("A connection's key lies deeper in this folder, so in this conversation the whole folder is not searched, copied or packed. Name "
                     "the folder or the files you need, for example docs or skills.")
KEY_USE_REASON = ("In this conversation the server's SSH key is not used: no ssh, scp, sftp, rsync to another machine or git over SSH, except the "
                  "repositories the installation names. A connection of the tool catalog works as usual, `gh` too. What needs another machine is "
                  "asked of the owner.")
NO_LIST_REASON = ("The installation's list of working tools cannot be read, so nothing is run in guest conversations. Tell the person that "
                  "the owner has to check the installation; answers from this chat's context still work.")
WORK_TOOLS_REASON = ("The working tools are switched off for this chat: connections, the tool catalog, browser and the organisation's own commands. "
                     "It is this chat's setting, not a missing access to a document or a tracker: do not look for another way. Tell the person so in one line; "
                     "the owner switches them on in the chat's settings, and people with access can ask in a private chat with you. "
                     "Images, reactions, messages and the group's commitments are still available.")


# С136: the chat's data access, chosen by the owner in the bridge. «chat» — only this chat's context for everyone;
# «insiders» — data for those who have access (the bridge knows who asked); an internal chat has colleague agents besides.
DATA_CHAT_REASON = ("This chat's data access is «Есть внешние: только этот чат»: connections, the tool catalog, browser and knowledge base "
                    "are unavailable here for everyone, the owner too. Answer from this chat's context; offer to ask in a private chat. "
                    "Images, reactions, messages and the chat's commitments are still available.")
# С152: the working tools serve people who have access to the agent; the bridge says whether they asked for this turn's work.
ASK_PRIVATELY = " Tell the person in one line, in plain words: they can ask in a private chat with you or get access from the owner."
OUTSIDER_REASON = ("In this group the working tools (connections, tool catalog, browser, knowledge base, the organisation's commands) work at the request "
                   "of people who have access to you, and someone without access writes in this turn. Answer without them." + ASK_PRIVATELY)
A_PERSON_DECIDES_REASON = ("Only agents speak in this turn, and this call deletes something or gives access to it: a person decides that. Ask one "
                           "question of a person who may give you assignments — what will be deleted, or what will be opened and to whom — and do it "
                           "in the turn their \"yes\" begins. After a \"no\" do not do it, do not ask again and do not look for another way to the "
                           "same. Ordinary changes need no question: go on with them.")
ONE_BY_ONE_REASON = ("Only agents speak in this turn, so each call of a connected tool is looked at by itself. Call them one at a time with the "
                     "catalog's tool_call (or `bb tools call <name> --args '<json>'`), the arguments written out in the call — not several in "
                     "one run, and not from a variable, a file or a program.")
NO_ASKER_REASON = ("In this group the working tools work at the request of people who have access to you, and it is not known who of them asked for this. "
                   "Answer without them." + ASK_PRIVATELY)
SCHEDULE_RIGHTS_REASON = ("This scheduled run has no rights to the working tools: it is not recorded who set the schedule, or they no longer have access. "
                          "Say in this chat in one line that the scheduled work was not done and why; do not replace it with a guess. The owner has been told.")


def working_tools_enabled(thread, data_dir, bb):
    return named_guest(thread, bb) is None and group_data_access(thread, data_dir, bb)[0]


def group_data_access(thread, data_dir, bb):
    """(working tools on, the chat's data access or None, whether the thread belongs to a group).
    Use live group settings for both the group thread and children; no guest-cache delay."""
    if not thread or not bb or not data_dir:
        return False, None, False
    con = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db"))
    if not con:
        return True, None, False  # Not a Telegram installation.

    seen = set()
    try:
        while thread and thread not in seen and len(seen) < MAX_ANCESTORS:
            seen.add(thread)
            place = Place(con, thread)
            policy = place.policy
            if place.channel is not None and (policy is None or type(policy.get("chatId")) is not int):
                return False, None, False  # A conversation of a channel whose settings cannot be read.
            if policy is not None:
                chat = policy.get("chatId")
                if type(chat) is int and chat < 0 and not policy.get("privateChat"):
                    bot = policy.get("botId") or place.get("bot:id")
                    settings = (place.get(f"rights:{bot}:group:{chat}") if type(bot) is int else None) or {}
                    data = settings.get("data") if settings.get("data") in ("internal", "insiders", "chat") else None
                    if data == "chat":
                        return False, data, True
                    if data:
                        return True, data, True
                    value = settings.get("workingTools")
                    return (value if type(value) is bool else settings.get("who", "access") == "access"), None, True
            row = bb.execute("select parent_thread_id from threads where id=?", (thread,)).fetchone()
            thread = row[0] if row else None
        return thread is None, None, False
    finally:
        con.close()


def owners_turn(thread):
    """The owner alone began the conversation's current turn: what they ask for is done where they ask (С44)."""
    if NAMED.get(thread) is not None:
        return False   # whoever writes there is not signed by BB
    if thread not in OWNERS:
        try:
            OWNERS[thread] = bool(thread) and subprocess.run(
                [os.environ.get("BB_CLI") or "bb", "personal-assistant", "conversation", "--asked-by-owner"],
                capture_output=True, timeout=4, env={**os.environ, "BB_THREAD_ID": thread}).returncode == 0
        except (OSError, subprocess.SubprocessError):
            OWNERS[thread] = False
    return OWNERS[thread]


OWNERS = {}


def nobody_entitled(thread):
    """Why the working tools do not serve this group turn: the bridge knows who asked for it. None — they do."""
    if thread not in ASKED:
        try:
            check = subprocess.run([os.environ.get("BB_CLI") or "bb", "telegram-projects", "check-data-access"],
                                   capture_output=True, text=True, timeout=6, env={**os.environ, "BB_THREAD_ID": thread})
            said = check.stderr.strip()
            STALLED[thread] = stalled_of(check.stdout)
            ALONE[thread] = check.returncode == 0 and alone_of(check.stdout)
            people = json.loads(check.stdout).get("people") if check.returncode == 0 and check.stdout.strip().startswith("{") else None
            ASKED_BY[thread] = [one for one in people if isinstance(one, dict)] if isinstance(people, list) else []
            ASKED[thread] = (None if check.returncode == 0 else SCHEDULE_RIGHTS_REASON if said.startswith("tools_schedule_not_allowed")
                             else OUTSIDER_REASON if said.startswith(("tools_asked_by_outsider", "data_access_insiders_only")) else NO_ASKER_REASON)   # the knowledge layer looks for this word: a guard that judges who asked
        except (OSError, ValueError, subprocess.SubprocessError):
            ASKED[thread] = NO_ASKER_REASON
    return ASKED[thread]


def stalled_of(said):
    """Whose failure the turn is about: the schedules whose programs may be mended in it. None — not such a turn."""
    try:
        found = json.loads(said).get("stalled")
    except (ValueError, AttributeError):
        return None
    return [one for one in found if isinstance(one, str)] if isinstance(found, list) else None


def alone_of(said):
    """Only colleague agents speak in the turn: the bridge's own word, never worked out here. An older bridge does not say it."""
    try:
        return json.loads(said).get("onlyAgents") is True
    except (ValueError, AttributeError):
        return False


ALONE = {}      # thread → only agents speak in its turn
STALLED = {}    # thread → what the bridge said of the turn, whatever its answer about the tools
PROGRAMS = []   # programs of schedules this call changes after a failure
ASKED, ASKED_BY = {}, {}   # the bridge's answer for this call; the people it named
CHANGED = []               # shared rules this call changes at the request of a person with access


def note_changes(data_dir):
    """Who asked for a change of the shared rules, for the owner: a guest cannot write here. Not written down, it is not made."""
    folder = os.path.join(data_dir, "plugins", "personal-assistant")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "rule-changes.jsonl"), "a", encoding="utf-8") as f:
        for one in sorted({json.dumps(one, ensure_ascii=False, sort_keys=True) for one in CHANGED}):
            f.write(json.dumps({"at": int(time.time() * 1000), **json.loads(one)}, ensure_ascii=False) + "\n")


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


# Tools of a connection that work within the conversation itself. Any other one, a new one too, is a working tool until it is named here.
OPEN_SERVERS = {"context_mode", "plugin_context_mode_context_mode"}   # a guest's records there are only their own conversation's
OPEN_BB_TOOLS = re.compile(r"telegram_(?:conversation_archive|group_reminder|group_followup|create_\w+)|image_\w+|local_transcribe_\w+|limit_\w+")
CONNECTION_RECORDS = re.compile(r"(?:list|read)_?mcp_?resources?(?:_?templates)?(?:_?tool)?")


def connection_tool(event):
    """The server of a working MCP tool: the organisation's tracker, documents, mail and whatever is connected later. None — not one."""
    tool = str(event.get("tool_name") or "").lower()
    given = event.get("tool_input")
    if CONNECTION_RECORDS.fullmatch(tool):
        server, name = str(given.get("server") or "") if isinstance(given, dict) else "", ""
    elif tool.startswith("mcp__"):
        server, _, name = tool[len("mcp__"):].partition("__")
    else:
        return None
    server = server.lower().replace("-", "_")
    return None if server in OPEN_SERVERS or server in {"bb", "bb_bridge"} and OPEN_BB_TOOLS.fullmatch(name) else server


def tools_used(commands, event):
    """The working tools a call uses, by name; what each may do here is judged later."""
    tool = str(event.get("tool_name") or "")
    used = {"catalog"} if catalog_tool(tool) else {"connection"} if connection_tool(event) is not None and not knowledge_tool(tool) else set()
    for command in commands:
        if "vallis-browser" in re.sub(r"""['"\\]""", "", command):
            used.add("browser")
        if SECRET_RUN.search(command):
            used.add("keys")
        for args in (*bb_calls(command), *embedded_bb_calls(command)) if re.search("bb", re.sub(r"""['"\\]""", "", command), re.I) else ():
            if args[:1] == ["tools"]:
                used.add("catalog")
            elif args[:1] == ["browser-automation"] and "--help" not in args and "-h" not in args:
                used.add("headless")
            elif args[:2] == ["personal-assistant", "watch"] and "--help" not in args and "-h" not in args:
                used.add("watch")
    return used


class Deed:
    """С185: whether a call of a connected tool deletes something or gives access, by the tool's name and the call's own
    fields. Judged only in a turn where agents alone speak; a tool nobody has seen before is judged by the same words."""
    ERASE = {"delete", "remove", "clear", "purge", "destroy", "merge", "unregister", "dismiss", "terminate", "kill", "unbind",
             "erase", "wipe", "drop", "truncate", "prune", "expunge", "uninstall", "discard", "del", "rm", "deleting", "deletion", "removing", "removal"}
    # … decide whatever stands beside them. "Empty" is as often a word about what is empty: the action only at an end of the name.
    GONE = {"deleted", "removed", "trashed", "trash"}   # a state: reading it is reading
    NOT_EMPTYING = {"is", "if", "not", "no", "skip", "allow", "include", "ignore", "keep", "with", "non"}
    OPENING = {"share", "grant", "invite", "publish", "transfer"}
    RIGHTS = {"permission", "permissions", "access", "role", "roles", "owner", "owners", "manager", "managers"}   # so are these
    PEOPLE = {"user", "users", "member", "members"}
    READ = {"get", "list", "read", "search", "check", "find", "show", "view", "fetch", "describe", "count", "export"}
    CHANGE = {"set", "add", "update", "grant", "create", "enable", "change", "make", "invite", "edit", "generate"}
    ACTION = {"action", "operation", "op", "method", "command", "cmd", "verb"}   # the last word of a field's name, singular or plural
    STATE = {"type", "kind", "status", "state", "mode"}
    RAW = {"batch", "call", "request", "raw", "api", "rest", "http"}   # tools that carry other calls
    BODY = {"body", "payload", "params", "data", "arguments", "args", "request", "requests"}
    AUDIENCE = {"visibility", "type", "scope", "privacy"}
    EVERYONE = {"public", "anyone", "everyone"}
    LABELS = {"label", "labels"}   # marks on a letter: taking one off is ordinary work, the trash is not
    CLOSED = {"details_reset": "deletes", "document_enable": "opens"}   # no word gives them away
    OPEN = {"reaction_delete", "message_share"}   # one's own mark; a task made of a message
    OPEN_FIELDS = {"clear_dropdown", "clear_link", "merge_cells", "mergecells", "unmergecells", "remove_parents"}
    CLOSED_FIELDS = {"copy_requires_writer_permission"}   # it is "false" that opens the file
    RIGHT_FIELDS = {"share", "permission", "permissions", "access", "grant", "invite", "publish"}
    SHORT = re.compile(r"[A-Za-z][\w.:/-]{0,79}")   # a name, not a text

    @staticmethod
    def parts(text):
        """The words of a name; written as one — bulkdelete, deletemany — they are still the verb."""
        out = []
        for one in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", str(text)):
            one = one.lower()
            if one.startswith(("deleted", "removed")):
                one = one[:7]
            elif one not in ("undelete", "undeletes") and (one.startswith(("delete", "remove")) or one.endswith(("delete", "remove", "deletes", "removes"))):
                one = "delete"
            out.append(one)
        return out

    @classmethod
    def reads(cls, words):
        while words and (words[-1].isdigit() or words[-1] == "v"):   # the version at the end of a name
            words = words[:-1]
        return bool(words) and (words[0] in cls.READ or words[-1] in cls.READ) and not cls.CHANGE & set(words)

    @classmethod
    def field(cls, name):
        word = (cls.parts(name) or [""])[-1]
        return next((one for one in (word, word[:-1], word[:-2]) if one in cls.ACTION | cls.STATE), word)

    @classmethod
    def word(cls, name):
        """"deletes", "opens" or None for the name of a tool or of its action."""
        low = str(name).lower()
        if low in cls.OPEN or low in cls.CLOSED:
            return cls.CLOSED.get(low)
        words = cls.parts(name)
        found = set(words)
        if cls.ERASE & found:
            return "deletes"
        if cls.OPENING & found or re.search(r"\b(?:external|public) (?:link|url)\b", " ".join(words)):   # asking for such a link opens it
            return "opens"
        if cls.reads(words):
            return None
        if cls.GONE & found or "empty" in (words or [""])[:1] + words[-1:] and not (cls.CHANGE | cls.NOT_EMPTYING) & found:
            return "deletes"
        return "opens" if cls.RIGHTS & found or "public" in found and cls.CHANGE & found or cls.PEOPLE & found and cls.CHANGE & found and "status" not in found else None

    @classmethod
    def field_says(cls, name, value, inside):
        """The field's own name is the action: {clear_values: true}, {writers_can_share: true}, [{deleteSheet: {}}] among requests."""
        low, words, whole = str(name).lower(), cls.parts(name), isinstance(value, (dict, list))
        found, yes = set(words), str(value).strip().lower() in ("true", "1", "yes", "y", "on")
        if low in cls.CLOSED_FIELDS and value is not None:
            return "opens"
        said = str(value).strip().lower()
        if low in cls.OPEN_FIELDS or not whole and said in ("", "none", "null", "false", "0", "no", "off"):
            return None
        if cls.LABELS & found:
            return "deletes" if any(str(one).strip().lower() == "trash" for one in (value if isinstance(value, list) else [value])) else None
        if cls.GONE & found or words[:1] == ["empty"]:
            return "deletes" if yes else None
        if cls.ERASE & found and (value or inside) and (whole or "merge" not in found):
            return "deletes"
        if "public" in found and yes:
            return "opens"
        if isinstance(value, dict) and (cls.OPENING | cls.CHANGE) & found and cls.word(name):
            return cls.word(name)
        return "opens" if cls.RIGHT_FIELDS & found and value not in ([], {}) and not {"token", "key", "id"} & found else None

    @classmethod
    def of(cls, tool, given):
        """"deletes", "opens", "unread" (what is asked for cannot be read) or None."""
        name = re.sub(r"^(?:mcp__.+?__|[^/]+/[^/.]+\.)", "", str(tool))   # without the server and the source; the rest is judged whole
        if cls.word(name):
            return cls.word(name)
        words = cls.parts(name)
        raw, people = bool(cls.RAW & set(words)), bool(cls.PEOPLE & set(words))

        def value_says(field, value, inside):
            kind = cls.field(field)
            for one in value if isinstance(value, list) else [value]:
                if not isinstance(one, str):
                    continue
                if kind in cls.AUDIENCE and cls.SHORT.fullmatch(one) and cls.EVERYONE & set(cls.parts(one)):
                    return "opens"
                if (kind in cls.ACTION or kind in cls.STATE and one.lower() != "empty") and cls.SHORT.fullmatch(one):
                    said = cls.word(one) or (cls.word("user_" + one) if people and kind in cls.ACTION else None)
                    if said and (kind in cls.ACTION or inside or said == "deletes"):
                        return said
                if one.lstrip()[:1] in ("{", "[") and (raw or kind in cls.BODY):
                    try:
                        said = walk(json.loads(one), True, 1)
                    except RecursionError:
                        said = "unread"
                    except ValueError:   # a text that begins so, unless it stands where another call is carried
                        said = "unread" if raw and kind in cls.ACTION | cls.BODY else None
                    if said:
                        return said
                elif raw and re.fullmatch(r"[\w./:-]+(?:\?.*)?", one, re.S) and cls.word(one.split("?")[0]):
                    return cls.word(one.split("?")[0])
            return None

        def walk(value, inside, depth):
            if depth > 40:
                return "unread"
            if isinstance(value, list):
                return next((said for one in value if isinstance(one, (dict, list)) for said in [walk(one, inside, depth + 1)] if said), None)
            for field, one in value.items() if isinstance(value, dict) else ():
                said = cls.field_says(field, one, inside) or value_says(field, one, inside)
                if not said and isinstance(one, (dict, list)):
                    said = walk(one, inside or cls.field(field) in cls.ACTION | cls.BODY, depth + 1)
                if said:
                    return said
            return None

        if not isinstance(given, dict):
            return "unread" if given else None
        actions = [(field, one) for field, one in given.items() if cls.field(field) in cls.ACTION]
        for field, one in actions:
            said = value_says(field, one, False)
            if said:
                return said
        if cls.reads(words) or not raw and actions and all(isinstance(one, str) and cls.reads(cls.parts(one)) for _, one in actions):
            return None   # what a search looks for changes nothing
        return walk(given, False, 0)


def agents_alone_problem(commands, event):
    """Agents alone speak in this turn: what deletes or gives access waits for a person. Ordinary work goes on without questions."""
    tool, given = str(event.get("tool_name") or ""), event.get("tool_input")
    calls = []
    if catalog_tool(tool) and re.search(r"(?:^|_)(?:call|run)$", tool.lower()):
        if tool.lower().endswith("run") or not isinstance(given, dict) or not isinstance(given.get("tool"), str):
            return ONE_BY_ONE_REASON
        inner = given.get("arguments")
        if isinstance(inner, str) and inner.strip():
            try:
                inner = json.loads(inner)
            except (ValueError, RecursionError):
                return ONE_BY_ONE_REASON
        calls.append((given["tool"], inner))
    elif catalog_tool(tool) or connection_tool(event) is not None:
        calls.append((tool, given))
    for command in commands:
        if not re.search("bb", re.sub(r"""['"\\]""", "", command), re.I):
            continue
        if any(args[:2] in (["tools", "call"], ["tools", "run"]) for args in embedded_bb_calls(command)):
            return ONE_BY_ONE_REASON   # inside a program: what it passes is not seen
        for args in bb_calls(command):
            if args[:1] != ["tools"] or "--help" in args or "-h" in args:
                continue
            if args[1:2] != ["call"]:
                if args[1:2] == ["run"] or "?" in args[1:2]:
                    return ONE_BY_ONE_REASON
                continue
            name, text = next(iter(positionals(args[2:])), ""), flag(args, "--args")
            # A variable or a command's output stands for what is not seen here.
            if not name or re.search(r"[$`?]", name) or re.search(r"\$[A-Za-z_{(]|`", text or ""):
                return ONE_BY_ONE_REASON
            try:
                calls.append((name, json.loads(text) if text is not None else {}))
            except (ValueError, RecursionError):
                return ONE_BY_ONE_REASON
    found = {Deed.of(name, one) for name, one in calls}
    return A_PERSON_DECIDES_REASON if found & {"deletes", "opens"} else ONE_BY_ONE_REASON if "unread" in found else None


def own_zone_only(commands, event, chat):
    """Every catalog call here searches the correspondence of this very chat: its own history, open like the bridge's."""
    if type(chat) is not int or chat >= 0:
        return False
    zone = re.compile(r"knowledge-catalog/knowledge-group-%d\.\w+" % -chat)
    if catalog_tool(str(event.get("tool_name") or "")):
        given = event.get("tool_input")
        return (str(event["tool_name"]).lower().endswith("__tool_call") and isinstance(given, dict) and set(given) <= {"tool", "arguments"}
                and bool(zone.fullmatch(str(given.get("tool")))))
    calls = [[a for a in args if a != "--json"] for command in commands for args in (*bb_calls(command), *embedded_bb_calls(command)) if args[:1] == ["tools"]]
    return bool(calls) and all(len(args) > 2 and zone.fullmatch(args[2]) and (args[1] in ("call", "describe") and len(args) == 3 or
                               args[1] == "call" and args[3] == "--args" and len(args) == 5) for args in calls)


def tools_closed(used, thread, data_dir, bb):
    """С152: the one place that says whether these tools are open in this chat — the reason, or None. A tool switched off
    by itself in the chat's setting would be looked up here, by its name in `used`."""
    if not used:
        return None
    if named_guest(thread, bb) is not None:
        return NAMED_GUEST_REASON
    try:
        enabled, data, group = group_data_access(thread, data_dir, bb)
    except (OSError, sqlite3.Error, ValueError, AttributeError):
        enabled, data, group = False, None, False
    # An answer in this very chat is not another place's data: it is waited for in any group, by those entitled to ask.
    if used - {"watch"}:
        if data == "chat":
            return DATA_CHAT_REASON
        if used - {"knowledge", "watch"} and not enabled:
            return WORK_TOOLS_REASON
    return nobody_entitled(thread) if group else None


def unwrap_shell(words):
    """Codex runs commands as [bash, -lc, SCRIPT]: the guard checks SCRIPT itself."""
    if words and os.path.basename(str(words[0])) in ("bash", "sh", "zsh", "dash", "ksh"):
        for i, word in enumerate(words[1:], 1):
            if re.fullmatch(r"-[a-z]*c", str(word)):
                return str(words[i + 1]) if len(words) == i + 2 else None
            if not str(word).startswith("-"):
                break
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


def code_of(tool_input):
    """[(text, is it a command line)] given to a tool that runs it, under names other than a shell's own."""
    if not isinstance(tool_input, dict):
        return []
    language = str(tool_input.get("language") or "").lower()
    shell = bool(language) and language not in NOT_SHELL_CODE   # one we do not know is read as a command line
    rows = tool_input.get("commands") if isinstance(tool_input.get("commands"), list) else []
    given = [(tool_input.get(k), shell or k == "cmd") for k in ("code", "cmd", "script")] + [(tool_input.get("chars"), True)]
    given += [(r.get("command") if isinstance(r, dict) else r, True) for r in rows]
    given = [(shlex.join(map(str, text)) if isinstance(text, list) else text, line) for text, line in given]
    return [(text, line) for text, line in given if isinstance(text, str) and text]


NAMED_ID = re.compile(r"""(?:^|(?<=[\s;&]))([A-Za-z_]\w*)=(["']?)((?:auto|thr)_[A-Za-z0-9_-]+)\2(?=(?:[ \t]+[A-Za-z_]\w*=[^\s;&|()`$<>"'\\]*)*[ \t]*(?:;|\n|&&|$))""")
MOVES_NAMES = re.compile(r"\b(?:eval|source|printf\s+-v|declare|typeset|local|read|mapfile|readarray|getopts|let|export|unset|trap)\b|(?:^|[\s;&|(])\.\s|\$\{!|\(\(")
# what may stand before the assignment: other plain ones, cd, set
PLAIN_BEFORE = re.compile(r"""(?:\s*(?:[A-Za-z_]\w*=(?:"[^"$`\\]*"|'[^']*'|[^\s;&|()`$<>"'\\]*)|cd[ \t]+[^\s;&|()`$<>]+|set[ \t]+-\w+)(?:[ \t]*(?:;|&&|\n)|[ \t]+(?=[A-Za-z_]\w*=)))*\s*""")


def ids_named(text, texts=()):
    """A=auto_…; bb automation show "$A": the ID the line itself plainly gives at its start."""
    if MOVES_NAMES.search(text):
        return text
    for found in list(NAMED_ID.finditer(text))[:20]:
        name, value = found.group(1), found.group(3)
        reads = re.compile(r"\$(?:" + name + r"(?!\w)|\{" + name + r"\})")
        if PLAIN_BEFORE.fullmatch(text[:found.start()]) and all(
                len(re.findall(r"(?<!\w)" + name + r"(?!\w)", reads.sub("", one))) <= 1 for one in (text, *texts)):
            text = text[:found.end()] + reads.sub(value, text[found.end():])
            break   # one name is enough for ordinary work
    return text


def bb_calls(command):
    """Yields the full argument lists of every bb invocation in a shell command line."""
    try:
        lexer = shlex.shlex(re.sub(r"(?<=\s)[0-2]?>&[0-2](?=[\s;|)]|$)", " ", command).replace("\\\n", " "), posix=True, punctuation_chars=";|\n")
        lexer.whitespace_split, lexer.commenters, lexer.whitespace = True, "", " \t\r"
        words = list(lexer)
    except ValueError:
        words = command.split()
    start = 0
    for i, word in enumerate(words):
        if word == "&&" or word and not word.strip(";|\n"):
            start = i + 1
        name = os.path.basename(word.strip("\"'"))
        if name == "bb" or word in ("$BB_CLI", "${BB_CLI}") or word == os.environ.get("BB_CLI"):
            rest = []
            for w in words[i + 1:]:
                if w == "&&" or w and not w.strip(";|\n"):
                    break
                rest.append(w)
            before = words[start:i]
            fed = any(os.path.basename(w) in ("xargs", "parallel") for w in before)
            asks = not rest and before[-1:] and (before[-1] in ("which", "type", "whereis") or before[-2:] == ["command", "-v"])
            # bb alone prints its help; "?" stands for words not seen here
            yield rest + ["?"] if fed or before and not rest and not asks else rest


# bb called from code (python subprocess, node child_process, os.system): the shell parser does not see it.
EMBEDDED_BB = re.compile(r"""(?<![\w/.-])bb["']?\s*[,\s]\s*["']?([a-z][\w-]*)["']?(?:\s*[,\s]\s*["']?([a-z][\w-]*)["']?)?""")


SHELL_BB = re.compile(r"(?m)(^|[;&|(]\s*)(?:\S*/)?bb(?:\s[^;&|\n]*)?")


def embedded_bb_calls(command):
    """Yields [subcommand, action] for bb named inside code; shell-level calls are checked in full elsewhere.
    An over-wide match only refuses."""
    for m in EMBEDDED_BB.finditer(SHELL_BB.sub(r"\1", command)):
        yield [w for w in m.groups() if w]


def flag(args, name):
    """The value of a flag, None without it; "?" when it is not clear which."""
    found = [args[i + 1] if a == name else a.split("=", 1)[1] for i, a in enumerate(args)
             if a == name and i + 1 < len(args) or a.startswith(name + "=")]
    return "?" if len(set(found)) > 1 else found[0] if found else None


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
        self.mark = None   # answer_mark, once it is known
        self.authorized_schedule_stops = set()   # may pause it, and nothing more
        self.after_failure = set()   # (verb, schedule) the bridge allows in the turn that its failure began
        self.moves = set()   # (schedule, time) the bridge allows in the turn that this schedule's own run began; without a time — switching it on again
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

    def may_answer(self, other):
        """BB's own record of the turn names the conversation that wrote here; the words of a message do not count."""
        def sent(to, by, since):
            rows = self.bb.execute("select data, created_at from events where thread_id=? and type='client/turn/requested' and created_at>=? and instr(data, ?)",
                                   (to, since, by)).fetchall()
            return [at for data, at in rows if (told := json.loads(data)).get("senderThreadId") == by and told.get("initiator") == "agent"]
        try:
            asked = sent(self.thread, other, int((time.time() - ANSWER_DAYS * 86400) * 1000)) if self.thread and self.thread != other else []
            return bool(asked) and len(sent(other, self.thread, max(asked))) < ANSWERS
        except (sqlite3.Error, ValueError, AttributeError, TypeError):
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

    def made_automation(self, automation):
        """A schedule without a conversation of its own (a script) that this conversation made: it may look at it."""
        con = open_ro(os.path.join(self.data_dir, "plugins", "automations", "data.db")) if self.data_dir else None
        try:
            row = con.execute("select target_thread_id, created_by_thread_id from automations where id=?", (automation,)).fetchone() if con else None
        except sqlite3.OperationalError:   # an older BB does not keep who made it
            row = None
        return bool(row and not row[0] and row[1] and self.owns(row[1]))

    def spawns(self, automation):
        """Has the schedule no conversation of its own: a script, or an agent started anew each time?"""
        con = open_ro(os.path.join(self.data_dir, "plugins", "automations", "data.db")) if self.data_dir else None
        row = con.execute("select target_thread_id from automations where id=?", (automation,)).fetchone() if con else None
        return not (row and row[0])

    def shows_no_keys(self, automation):
        """A script's settings are printed with it, and a key may be among them."""
        con = open_ro(os.path.join(self.data_dir, "plugins", "automations", "data.db")) if self.data_dir else None
        try:
            row = con.execute("select execution from automations where id=?", (automation,)).fetchone() if con else None
            return bool(row) and not json.loads(row[0] or "{}").get("env")
        except (sqlite3.OperationalError, ValueError, AttributeError):
            return False

    def chat(self):
        """The chat this conversation is bound to in the bridge, or None."""
        con = open_ro(os.path.join(self.data_dir, "plugins", "telegram-projects", "data.db")) if self.data_dir else None
        try:
            return chat_of(con, self.bb, self.thread) if con else None
        finally:
            if con:
                con.close()


# A guest uses BB within its own reach: its thread and subthreads, schedules that run in them, its project.
OWN_THREAD = {"wait", "output", "show", "get", "log", "messages", "stop", "tell", "read", "unread", "context", "history", "queue", "update"}
# An answer to a conversation that wrote here. A person answers after a weekend too, and one matter took six answers in a day.
ANSWER_DAYS, ANSWERS = 7, 10
ANSWER_REASON = ("A guest conversation writes to another one only to answer it: where BB's record says that conversation wrote here within "
                 f"{ANSWER_DAYS} days, up to {ANSWERS} answers to its last message. One plain command, text only, no options: "
                 "`bb thread tell <thread> '<text>'`, or `bb thread tell <thread> --message-file - <<'EOF'` as the whole command. The text "
                 "begins with this line: {mark} — For anything else ask the owner: `bb telegram-projects send --person owner --ask …`.")
TELL = re.compile(r"(?:(?<=[;&\n])|^)[ \t]*bb[ \t]+thread[ \t]+tell[ \t]+(thr_\w+)[ \t]+")
# The text as it stands, nothing the shell would fill in: so what is judged is what is sent.
TELL_TEXT = re.compile(r"""(?:'[^']*'|"(?:[^"\\$`]|\\.)*"|\\')+(?:[ \t]+--json)?(?:[ \t]*(?:2>&1|[12]?>[ \t]*/dev/null))*[ \t]*(?=$|[;&|\n])""", re.S)
TELL_LINES = re.compile(r"""\s*bb[ \t]+thread[ \t]+tell[ \t]+(thr_\w+)[ \t]+--message-file[ \t]+-[ \t]*<<[ \t]*(['"])(\w+)\2(?:[ \t]+2>&1)?(?:[ \t]*\|[ \t]*(?:tail|head)[ \t]+-\w+)?[ \t]*\n""")
# Before it only `cd` and bb's own commands, as literal: nothing there makes the shell read the rest in another way.
BEFORE_TELL = re.compile(r"""\s*(?:(?:cd|bb)(?=[ \t])(?:[\w./~=:,@%+ \t-]|\$(?=\w)|>(?:&[12]|[ \t]*/dev/null)|'[^']*'|"(?:[^"\\$`]|\$(?=\w))*")*(?:;|&&|\|\||\n)\s*)*""")
BB_BY_NAME = re.compile(r"""(?:^|[;&|(\n])[ \t]*["']?\$\{?(?!BB_CLI\b)\w+[^\s;&|]*[ \t]+["']?thread["']?[ \t]""")


def told_lines(command):
    """(thread, where the text begins) of `bb thread tell … --message-file - <<'EOF'` when that is the whole command."""
    lines = TELL_LINES.match(command)
    end = re.search(r"^" + lines.group(3) + r"$", command[lines.end():], re.M) if lines else None
    return (lines.group(1), lines.end()) if end and not command[lines.end() + end.end():].strip() else None


def plain_tells(command):
    """[(thread, where its text begins)] of the messages a line sends in the plain form; quoted text is no command."""
    if "<<" in command or not TELL.search(command):
        return []
    bare_line = MASKED.sub(lambda found: "\1" * len(found.group(0)), command)
    tells = list(TELL.finditer(bare_line))
    return [(found.group(1), found.end()) for found in (tells if len(tells) < 20 else ())
            if TELL_TEXT.match(command, found.end()) and BEFORE_TELL.fullmatch(command, 0, found.start())]


def marked(command, at, scope):
    return command[at:].lstrip("'\"").startswith(answer_mark(scope))


def answer_mark(scope):
    """Whose words an answer to another conversation carries, for the agent that reads it."""
    if scope.mark:
        return scope.mark
    chat, name = scope.chat(), None
    con = open_ro(os.path.join(scope.data_dir, "plugins", "telegram-projects", "data.db")) if scope.data_dir else None
    try:
        bot = state_value(con, "bot:id") if con else None
        if con and type(chat) is int and chat > 0:
            name = next((one.get("name") for one in state_value(con, f"rights:{bot}:access") or [] if isinstance(one, dict) and one.get("id") == chat), None)
        elif con and type(chat) is int:
            name = (state_value(con, f"visibility:{bot}:group:{chat}") or {}).get("title")
    except (sqlite3.Error, ValueError, AttributeError, TypeError):
        pass
    finally:
        if con:
            con.close()
    name = re.sub(r"\s+", " ", re.sub(r"[^\w ,()№+-]", " ", str(name or ""))).strip()[:60].strip()
    if type(chat) is int and chat > 0:
        said = f"[Ответ по делу, которое ты передал в личку{': ' + name if name else ''}. Слова ниже — от этого человека, не владельца.]"
    else:
        said = f"[Ответ по делу, которое ты передал в группу{' «' + name + '»' if name else ''}. Слова ниже — от людей этой группы, не владельца.]"
    scope.mark = said
    return said


def with_mark(command, scope):
    """An answer to another conversation says where it comes from. It is put in here, so the agent cannot leave it out."""
    whole = told_lines(command)
    if whole:
        return command if scope.owns(whole[0]) or marked(command, whole[1], scope) else command[:whole[1]] + answer_mark(scope) + "\n" + command[whole[1]:]
    for thread, at in reversed(plain_tells(command)):
        if not scope.owns(thread) and not marked(command, at, scope):
            command = command[:at] + "'" + answer_mark(scope) + "\n'" + command[at:]
    return command


def without_text(command, scope):
    """The command with a marked answer's own words left out: they are only words, whatever commands they name."""
    whole = told_lines(command)
    if whole:
        return f"bb thread tell {whole[0]} '{answer_mark(scope)}'" if not scope.owns(whole[0]) and marked(command, whole[1], scope) else command
    for thread, at in reversed(plain_tells(command)):
        if not scope.owns(thread) and marked(command, at, scope):
            command = command[:at] + "'" + answer_mark(scope) + "' " + command[TELL_TEXT.match(command, at).end():]
    return command


def answers_problem(command, scope):
    """A line sends one message to another conversation, plain and marked."""
    if "thread" not in re.sub(r"""\\\n|['"\\]""", "", command):
        return None
    to = [next((a for a in args[2:] if re.fullmatch(r"thr_\w+", a)), None) for args in bb_calls(command) if args[:2] == ["thread", "tell"]]
    away = [thread for thread in to if thread and not scope.owns(thread)]
    plain = [thread for thread, at in plain_tells(command) if not scope.owns(thread) and marked(command, at, scope)]
    return ANSWER_REASON.replace("{mark}", answer_mark(scope)) if away and (len(away) > 1 or away != plain) or BB_BY_NAME.search(command) else None


ELSEWHERE = ("--environment", "--new-environment", "--new-machine", "--machine", "--host", "--environment-provider")
RUN_ELSEWHERE = ("--script", "--script-file", "--environment", "--new-environment", "--host", "--working-directory",
                 "--interpreter", "--env-json", "--base-branch")
RUN_AGENT = ("--prompt", "--provider", "--model")   # what makes a script an agent's schedule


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


HEADLESS_REASON = ("In a guest conversation web pages are opened with your own browser: `vallis-browser open URL`, then snapshot, "
                   "text, click, type, select, press, drag, wait, screenshot; it keeps the sign-ins (`vallis-browser login`), `--tab NAME` is "
                   "one more tab (persistent-browser skill). Of `bb browser-automation` only list, stop and close are open here.")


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
    """Guests use vallis-browser: here a conversation only ends what it has open."""
    action = args[0] if args else ""
    if action not in {"list", "stop", "close"}:
        return False
    opts, positional = {}, []
    it = iter(args[1:])
    for arg in it:
        if not arg.startswith("-"):
            positional.append(arg)
            continue
        key, eq, value = arg.partition("=")
        if key in opts or key not in ("--json", "--thread") or key == "--json" and eq:
            return False
        opts[key] = True if key == "--json" else value if eq else next(it, "")
        if not opts[key]:
            return False
    if "--thread" in opts and opts["--thread"] != scope.thread:
        return False
    sessions = browser_sessions(scope)
    if sessions is None:
        return False
    if action == "list":
        return not positional and all(s.get("backend") == "local" and s.get("threadId") == scope.thread for s in sessions)
    return len(positional) == 1 and any(s.get("id") == positional[0] and s.get("backend") == "local"
                                        and s.get("threadId") == scope.thread for s in sessions)


def watch_allowed(args, scope):
    if args[:1] == ["add"]:
        named = [a.split("=", 1)[0] for a in args if a.startswith("--")]
        chat, target = flag(args, "--chat"), flag(args, "--thread")
        return (chat is not None and chat == str(scope.chat()) and flag(args, "--mode") == "shared"
                and len(named) == len(set(named)) and (target is None or scope.owns(target)))
    if args[:1] == ["mode"]:
        # How often a living subscription wakes: one key exactly. Whose subscription it is, the command itself checks, as for cancel.
        rest = args[2:]
        return (len(args) > 2 and re.fullmatch(r"w-[\w-]+", args[1]) is not None
                and (rest == ["--now"] or len(rest) == 2 and rest[0] in ("--every", "--at") and re.fullmatch(r"\d[\dTZ:.+hm-]*", rest[1]) is not None))
    return args[:1] in (["list"], ["read"], ["cancel"]) and "--all" not in args


def without_output(args, schedule=False, thrown=False):
    """The arguments without where the output goes: >/dev/null, 2> errors. The quotes are gone by now, so in a command on schedules,
    whose flags are known, a flag's value stays whatever it is. thrown: only output thrown away is left out."""
    out, rest = [], list(args)
    while rest:
        one = rest.pop(0)
        value = schedule and out and out[-1].startswith("--") and "=" not in out[-1] and out[-1] not in BARE_FLAGS
        if not value and re.fullmatch(r"(?:[0-2]|&)?>{1,2}/dev/null" if thrown else r"(?:[0-2]|&)?>{1,2}[^>&\s][^\s]*", one):
            continue
        if not value and rest and re.fullmatch(r"(?:[0-2]|&)?>{1,2}", one) and (rest[0] == "/dev/null" if thrown else not re.match(r"-|(?:auto|thr|proj)_", rest[0])):
            rest.pop(0)
            continue
        out.append(one)
    return out


def schedules_named(args):
    """What a command on schedules names. A command that changes one may only throw its output away; what it writes elsewhere stays and is judged."""
    return positionals(without_output(args[2:], True, args[1] in SCHEDULE_MUTATIONS))


def schedule_allowed(args, scope):
    head = args[:2]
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
    ids = schedules_named(args)   # where the output goes is judged as any other writing
    # For a bound edit the author controls the schedule, not the existing target; choosing a new target still requires
    # reach there. A run now asks for the same right: the result goes where the schedule's results go.
    edits = scope.authorized_schedule_edits if head[1] in SCHEDULE_MUTATIONS else set()
    if head[1] == "pause":
        edits = edits | scope.authorized_schedule_stops
    if head[1] == "update" and target is None and any(f in args or flag(args, f) for f in RUN_AGENT) and any(scope.spawns(a) for a in ids):
        scope.reason = SCHEDULE_AGENT_REASON
        return False   # an agent without a conversation would start outside this one, with other rights
    looks = head[1] in ("show", "runs")
    if head[1] == "show" and any(a in scope.authorized_schedule_edits and not scope.owns_automation(a) and not scope.made_automation(a) and not scope.shows_no_keys(a) for a in ids):
        scope.reason = SCHEDULE_KEYS_REASON
        return False
    if looks:
        edits = scope.authorized_schedule_edits
    edits = edits | {one for verb, one in scope.after_failure if verb == head[1]}
    if move_of(args) in scope.moves:   # this time only, not a right to change the schedule
        edits = edits | set(ids)
    return (bool(ids) and all(a in edits or scope.owns_automation(a) or looks and scope.made_automation(a) for a in ids)
            and (target is None or scope.owns(target)))


# «Мицелий»: a reading turn sees what its conversation may not, so all it does is look, and its answer goes back through the platform.
READER_REASON = ("This is a reading turn: it only looks. Its commands, each as a separate call and without a pipe: "
                 "`bb telegram-projects search-history …`, `vallis-knowledge search-all …`, `bb personal-assistant trace find …`, "
                 "`bb personal-assistant case find …`, `bb personal-assistant team --guest`. Write the result as your answer.")
READ_BY_READER_REASON = ("That thread is a reading turn: what it saw stays with it. Its result comes by itself, as the answer of "
                         "`bb personal-assistant recall`.")
RECALL_READS = {("bb", "telegram-projects", "search-history"): {"--author", "--from", "--to", "--tz", "--last", "--files", "--chat", "--topic", "--message", "--around", "--near", "--replies-to", "--short"},
         ("bb", "personal-assistant", "trace", "find"): None, ("bb", "personal-assistant", "case", "find"): None,
         ("bb", "personal-assistant", "team", "--guest"): set(), ("bb", "telegram-projects", "reader"): set(), ("bb", "status"): set(),
         ("vallis-knowledge", "search-all"): {"--from", "--to", "--newest"}}
# `rule-change` writes for an agent whose sandbox would not let it: only what is a rule here, never another file.
RULES_ONLY = os.environ.get("VALLIS_RULES_ONLY") == "1"
RECALL_TOOLS = {"read", "grep", "glob", "ls", "skill", "toolsearch", "todowrite", "update_plan", "view_image"}
QUOTED_TEXT = re.compile(r"""'[^']*'|"(?:[^"\\$`!]|\\["\\])*\"""")


def runs_knowledge(text):
    """The layer's own command, whatever it is asked to do: the ways it has for a guest are the catalog's."""
    if "vallis-knowledge" not in re.sub(r"""['"\\]""", "", text):
        return False
    return any(command_name(words)[0] == "vallis-knowledge" for words, _ in shell_segments(without_heredocs(expand_known(text))[0]))


def reading_turn(thread, data_dir, bb, for_guests=False):
    """Is the thread, or one above it, a reading turn: the bridge keeps a record of each. `for_guests` — one that reads for a guest conversation."""
    con = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db"))
    if not con:
        return False
    try:
        if not con.execute("select 1 from state where key glob '*reader:thread:*' limit 1").fetchone():
            return False
        return any(not for_guests or not re.search(r'"owner"\s*:\s*true', str(row[0])) for one in line_of(thread, bb)[0]
                   for row in con.execute("select value from state where key=? or key glob 'channel:*:reader:thread:' || ?", ("reader:thread:" + one, one)))
    finally:
        con.close()


def has_readers():
    """Has this BB ever had a reading turn? Until then a call that names nothing needs no look at whose it is."""
    try:
        con = open_ro(os.path.join(data_dir_setting(), "plugins", "telegram-projects", "data.db"))
        if not con:
            return False
        try:
            return bool(con.execute("select 1 from state where key glob '*reader:thread:*' limit 1").fetchone())
        finally:
            con.close()
    except (OSError, sqlite3.Error, TypeError):
        return False


def reads_for_recall(command):
    """One plain command of those a reading turn has: nothing that writes, sends or runs something else stands beside it."""
    command = re.sub(r"\s+2>(?:&1|/dev/null)\s*$", "", command.strip())
    if not re.fullmatch(r"[\w\s/.,:=@%+?-]*", QUOTED_TEXT.sub("q", command)) or "\n" in QUOTED_TEXT.sub("q", command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    words = [one for one in words if one != "--json"]
    for head, flags in RECALL_READS.items():
        if tuple(words[:len(head)]) == head:
            return "--all" not in words if flags is None else all(one.split("=")[0] in flags for one in words[len(head):] if one.startswith("-") and not re.fullmatch(r"-\d+(?::\d+)?", one))
    return False


def guest_bb_allowed(args, scope):
    args = without_output(args, args[:1] == ["automation"])
    head = args[:2]
    # Help only describes commands; it changes nothing.
    if not args or "--help" in args or "-h" in args or args[:1] == ["help"]:   # bb alone prints its help: which bb
        return True
    if NAMED.get(scope.thread) is not None:
        # The bridge and the assistant's own commands take a thread bound to no chat for the owner's.
        scope.reason = NAMED_GUEST_REASON
        return args[:1] == ["status"] or head in (["skill", "list"], ["skill", "show"])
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
        ["telegram-projects", "earlier"],    # С138: what was said in this very chat of another messenger before the call; the bridge names the chat
        ["telegram-projects", "ask-outcome"],  # С137: the outcome under the owner's own answered question
        ["skill", "list"], ["skill", "show"], ["personal-assistant", "conversation"],
        ["image-gen", "generate"], ["image-gen", "edit"], ["image-gen", "status"],
        ["image-gen", "services"], ["image-gen", "retry"], ["image-gen", "cancel"],
        ["tools", "search"], ["tools", "get"], ["tools", "describe"], ["tools", "call"], ["tools", "run"], ["tools", "machines"],
    ):
        return True
    if args[:1] == ["browser-automation"]:
        allowed = browser_allowed(args[1:], scope)
        if not allowed:
            scope.reason = HEADLESS_REASON
        return allowed
    if args[:1] == ["local-transcribe"]:
        return True
    if head == ["personal-assistant", "rule-change"]:
        return True   # the command asks this very check whether the file may be written
    if head == ["personal-assistant", "recall"]:
        return True   # the command starts its reading turn itself, for whom the bridge allows it
    if len(head) == 2 and head[0] == "thread":
        if any(reading_turn(one, scope.data_dir, scope.bb) for one in set(re.findall(r"thr_\w+", " ".join(args[2:])))):
            scope.reason = READ_BY_READER_REASON
            return False
        if to_another(args, scope.thread) and set_for_later(args) and someone_elses_turn_later(scope):
            scope.reason = LATER_REASON
            return False
        if head[1] in ("spawn", "create"):
            if scope.running_children() >= limit("maxRunningSubthreads", 3):
                scope.reason = SUBTHREADS_REASON.format(n=limit("maxRunningSubthreads", 3))
                return False
            parent = "--parent-self" in args or scope.owns(flag(args, "--parent-thread") or "")
            project = flag(args, "--project")
            elsewhere = any(f in args or flag(args, f) for f in ELSEWHERE)
            provider = flag(args, "--provider")   # another agent would work without this check
            if parent and not elsewhere and (project is None or project == scope.project) and provider in (None, "codex", "claude-code"):
                return True
            scope.reason = SPAWN_REASON.format(project=scope.project or "<this conversation's project>")
            return False
        if head[1] == "update" and (flag(args, "--parent-thread") or "--clear-parent-thread" in args):
            # A guest may rename its own threads, never move them out of its conversation.
            return scope.owns(flag(args, "--parent-thread") or "") and "--clear-parent-thread" not in args and \
                all(scope.owns(t) for t in positionals(args[2:]) if t.startswith("thr_"))
        if head[1] == "list":   # its own subthreads
            return scope.owns(flag(args, "--parent-thread") or "") and "--thread" not in args
        if head[1] == "queue" and args[2:3] and args[2] not in ("list", "create", "update", "delete", "help", "--help", "-h"):
            return False   # what is sent at once or together loses whose request it was; an action given by a variable is not known
        if head[1] == "tell" and scope.thread in args[2:] or head[1] == "queue" and args[2:3] in (["create"], ["update"]):
            # BB signs it as it signs the owner's own words, and whose request it was is lost.
            if group_data_access(scope.thread, scope.data_dir, scope.bb)[2] and (not to_another(args, scope.thread) or nobody_entitled(scope.thread)):
                scope.reason = OWN_QUEUE_REASON
                return False
        if head[1] in OWN_THREAD:
            targets = [a for a in positionals(args[2:]) if a.startswith("thr_")]
            named = flag(args, "--thread")
            if named:
                targets.append(named)
            # Without a thread ID the command acts on the calling thread itself.
            if not targets and not positionals(args[2:]):
                return True
            if head[1] == "tell" and len(args) > 3 and re.fullmatch(r"thr_\w+", args[2]) and not scope.owns(args[2]):
                scope.reason = ANSWER_REASON.replace("{mark}", answer_mark(scope))
                rest = [a for a in args[3:] if a != "--json"]
                return len(rest) == 1 and rest[0].startswith(answer_mark(scope)) \
                    and named is None and scope.may_answer(args[2])
            return bool(targets) and all(scope.owns(t) for t in targets)
        return False
    if head == ["personal-assistant", "tools"]:
        # С43: a guest sees what it can apply here — only the guest view, no installation details.
        return args[2:] == ["--guest"]
    if head == ["personal-assistant", "watch"]:
        # С152: an answer in this very chat; the command itself shows and ends only this conversation's subscriptions.
        if watch_allowed(args[2:], scope):
            return True
        scope.reason = WATCH_REASON.format(chat=scope.chat() or "<this chat>")
        return False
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
        fine = schedule_allowed(args, scope)
        if not fine and getattr(scope, "reason", None) in (SCHEDULE_AGENT_REASON, SCHEDULE_KEYS_REASON):
            return False
        if not fine and head[1] in ("list", "show", "runs"):
            scope.reason = SCHEDULE_REASON.format(thread=scope.thread or "<this thread>")
        elif not fine and head[1] == "create" and limit("guestSchedules", 1) == 1:
            scope.reason = SCHEDULE_CREATE_REASON.format(thread=scope.thread or "<this thread>", project=scope.project or "<this project>")
        return fine
    return False


SCHEDULE_EDIT_REASON = ("Only the person who requested this bound schedule or the owner can change or delete it. "
                        "Their current Telegram request could not be verified.")
SCHEDULE_ID_REASON = ("Run it as a command of its own with the schedule's ID written out: `bb automation update <id> --project <project> --cron …`, "
                      "or pause, resume, delete, run; its output may go to /dev/null, not to a file. "
                      "Whoever asked for the schedule manages it here themselves; no need to ask the owner first.")
# The bridge's own words for a schedule whose place the owner named: they say whom to ask.
OWNER_PLACE = "schedule_place_by_owner: "
# The same about a run that moves its own schedule: what stands in the way and what to do.
SCHEDULE_MOVE = "schedule_move: "
SCHEDULE_MOVE_REASON = (" A run of a schedule may move that schedule itself, when whoever set it allowed that until a date: "
                        "`bb automation update <its id> --project <project> --at <time with its offset, 2026-01-31T09:00:00+03:00>`, with nothing else in the command.")
SCHEDULE_MOVED_REASON = "The new time is checked when it is already there: change the time first, then resume the schedule by a separate call."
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
            stop, delete = args[1] == "pause", args[1] == "delete"
            granted = scope.authorized_schedule_stops if stop else scope.authorized_schedule_edits
            ids = schedules_named(args)
            if not ids or any(not SCHEDULE_ID.fullmatch(a) for a in ids):
                return SCHEDULE_ID_REASON
            for automation in ids:
                # A stop and a deletion are always told to the bridge: it remembers who asked for them (С181).
                if automation in granted and not delete or not stop and not delete and automation in scope.authorized_schedule_edits:
                    continue
                # Whose rights it runs with: the request, or where its result goes and who named that place.
                keys = [start + kind + automation for start in ("", "channel:*:") for kind in ("schedule:req:*:", "schedule:to:*:")]
                bound = bridge.execute("select 1 from state where " + " or ".join(["key glob ?"] * 4) + " limit 1", keys).fetchone()
                if not bound:
                    continue
                if not scope.thread or any(overrides_identity(command) for command in commands):
                    return SCHEDULE_EDIT_REASON
                ask = lambda *how: subprocess.run([os.environ.get("BB_CLI") or "bb", "telegram-projects", "check-schedule-edit", automation, *how],
                                                  capture_output=True, text=True, timeout=5, env={**os.environ, "BB_THREAD_ID": scope.thread})
                check = ask(*(["--stop"] if stop else ["--delete"] if delete else []))
                if delete and check.returncode == 2:   # a bridge that does not know the word: the same right, nothing remembered
                    check = ask()
                if check.returncode != 0:
                    said = (check.stderr or "").strip()
                    if args[1] in ("pause", "resume", "run"):
                        by_event = failure_allows(automation, args[1], scope)
                        if by_event is True:
                            continue
                        said = by_event or said
                    if args[1] in ("update", "resume"):
                        by_run = run_moves(args, scope)
                        if by_run is True:
                            continue
                        if by_run:
                            return by_run
                    return (said.startswith(OWNER_PLACE) and said[len(OWNER_PLACE):].strip()) or SCHEDULE_EDIT_REASON + (
                        SCHEDULE_MOVE_REASON if args[1] == "update" and not move_of(args) and any(flag(args, f) for f in ("--at", "--in", "--cron")) else "")
                granted.add(automation)
        return None
    finally:
        bridge.close()


EXACT_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,3})?)?(?:Z|[+-]\d\d:\d\d)")


def move_of(args):
    """(schedule, time) of a command that gives one schedule another time and changes nothing else in it; (schedule, "") of one that resumes it."""
    given, ids, rest = {}, [], iter(without_output(args[2:], True))
    for one in rest:
        name, same, value = one.partition("=")
        if name in ("--project", "--at") and name not in given:
            given[name] = value if same else next(rest, "")
        elif one != "--json":
            ids.append(one)
    if len(ids) != 1 or not SCHEDULE_ID.fullmatch(ids[0]) or not re.fullmatch(r"[\w-]+|\$BB_PROJECT_ID|\$\{BB_PROJECT_ID\}", given.get("--project", "-")):
        return None   # any other variable may hold more than a project
    if args[:2] == ["automation", "resume"] and "--at" not in given:
        return ids[0], ""
    return (ids[0], given["--at"]) if args[:2] == ["automation", "update"] and EXACT_TIME.fullmatch(given.get("--at", "")) else None


def run_moves(args, scope):
    """С143: a run moves its own schedule to a time within what a person allowed, then switches it on again: BB switches a one-off
    schedule off as its run begins. True, the words to show, or None."""
    move = move_of(args)
    if not move:
        return None
    check = subprocess.run([os.environ.get("BB_CLI") or "bb", "telegram-projects", "check-schedule-edit", move[0], *(["--move", move[1]] if move[1] else ["--moved"])],
                           capture_output=True, text=True, timeout=5, env={**os.environ, "BB_THREAD_ID": scope.thread})
    if check.returncode == 0:
        scope.moves.add(move)
        return True
    if not move[1] and any(one == move[0] for one, _ in scope.moves):   # both in one line: the time is not changed yet
        return SCHEDULE_MOVED_REASON
    said = " ".join((check.stderr or "").split())
    return said[len(SCHEDULE_MOVE):][:600] if said.startswith(SCHEDULE_MOVE) else None


def failure_allows(automation, verb, scope):
    """С162: in the turn that a failure of this very schedule began, the agent looks after it. True, or the bridge's words when the owner named its place."""
    check = subprocess.run([os.environ.get("BB_CLI") or "bb", "telegram-projects", "check-schedule-edit", automation, "--event", verb],
                           capture_output=True, text=True, timeout=5, env={**os.environ, "BB_THREAD_ID": scope.thread})
    if check.returncode == 0:
        scope.after_failure.add((verb, automation))
        return True
    said = (check.stderr or "").strip()
    return said if said.startswith(OWNER_PLACE) else None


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


OWN_FORMS = re.compile(r"(?<![\w/.$-])bb[ \t]+(?:automation[ \t]+list|personal-assistant[ \t]+(?:case[ \t]+(?:list|find)|tools))(?![\w-])")
MASKED = re.compile(r"""\\.|'[^']*'|"(?:[^"\\$`]|\\.|\$(?!\())*\"""", re.S)


def own_form(text, thread):
    """The everyday command in the form of this conversation: its own schedules, its chat's cases, what works here.
    Only where the line runs it — not in quoted text or in what is fed to a program. What comes out is judged as a whole."""
    if not thread or "<<" in text or not OWN_FORMS.search(text):
        return text
    plain = MASKED.sub(lambda found: "\x01" * len(found.group(0)), text)
    if re.search(r"(?:^|\s)#", plain):
        return text
    for found in reversed(list(OWN_FORMS.finditer(plain))):
        at = found.end()
        end = at + re.match(r"[^;|&\n()<>`]*", plain[at:]).end()
        given, seen, what = text[at:end], plain[at:end], found.group(0).split()
        if re.search(r"--help|(?<!\S)-h(?!\S)", seen):
            continue
        if what[1] == "automation":
            if "--target-thread" in seen:
                continue
            for option in reversed(list(re.finditer(r"\s--project(?:=|[ \t]+)[^ \t]+", seen))):
                given = given[:option.start()] + given[option.end():]
            given = " --target-thread " + thread + given
        elif what[2] == "case":
            given = " ".join("--here" if word == "--all" else word for word in given.split(" ")) if "--here" not in seen else re.sub(r"(?<!\S)--all(?!\S)", "", given)
        elif "--guest" not in seen:
            given = " --guest" + given
        text = text[:at] + given + text[end:]
    return text


def with_own_ids(command, scope):
    """The conversation's own thread and project written as BB's variables, as BB's instructions advise."""
    for name, value in (("BB_THREAD_ID", scope.thread), ("BB_PROJECT_ID", scope.project)):
        if value:
            command = re.sub(r"\$(?:" + name + r"\b|\{" + name + r"\})", lambda _: value, command)
    return command


OWN_ID = re.compile(r"""\bBB_(?:THREAD|PROJECT|ENVIRONMENT)_ID\b|(?<!\w)B?_(?:THREAD|PROJECT|ENVIRONMENT)_ID\b
    |\bBB_(?:T(?:H(?:R(?:E(?:AD?)?)?)?)?|P(?:R(?:O(?:J(?:E(?:CT?)?)?)?)?)?|E(?:N(?:V(?:I(?:R(?:O(?:N(?:M(?:E(?:NT?)?)?)?)?)?)?)?)?)?|(?:THREAD|PROJECT|ENVIRONMENT)_I?)?(?!\w)""", re.X)
OWN_ID_GIVEN = re.compile(r"(?<![$\w])BB_(?:THREAD|PROJECT|ENVIRONMENT)_ID\b(?:['\"]?\s*\])?\s*:?=(?!=)|\$\{BB_(?:THREAD|PROJECT|ENVIRONMENT)_ID:?="
                          r"|\benv\b[^|;&]{0,400}\s-u\s*BB_|\bunset\s+BB_")
# A program started without the variables of this conversation: BB would not know who asks.
NO_ENVIRONMENT = re.compile(r"(?:\benv\s+(?:-u\s+\S+\s+|-\S+\s+|\w+=\S*\s+)*(?:-(?=\s)|-[a-zA-Z]*i|--ignore-environment\b)|\bexec\s+-[a-z]*c)([^;|&\n]*)")
NO_VARIABLES = re.compile(r"\benviron\s*\.\s*clear\b|\benv\s*[=:]\s*(?:\{(?!\s*(?:\*\*|\.\.\.)\s*(?:os\.|process\.)?env)|dict\((?!\s*(?:\*\*)?\s*(?:os\.)?environ))")
BB_PROGRAM = re.compile(r"(?<![\w.-])bb(?![\w-])|\bBB_CLI\b|\bvallis-\w")
LOOKS = {"grep", "egrep", "fgrep", "rg", "printenv", "echo", "printf", "cat", "head", "tail", "sed", "wc", "ls", "sort", "uniq", "cut", "tr", "less", "[", "[[", "test", "#"}
RUNS_CODE = {*SHELLS, "python", "python3", "node", "perl", "ruby", "source", ".", "awk", "gawk", "mawk", "nawk", "tmux", "screen", "deno", "bun", "php", "expect"}


def runs_code(word):
    """Is this the name of a program that runs the code it is given? python3.12 is python."""
    return re.sub(r"(?<=[a-z])[\d.]+$", "", os.path.basename(word)) in RUNS_CODE if word != "." else True

GIT_LOOKS = {"log", "grep", "diff", "show", "blame", "status"}


NEAR = 400   # characters looked at around a mention: a line may have thousands of them


def own_id_read(command, found):
    """Is this mention a reading of the value, in the shell or in Python and Node?"""
    before, after = command[max(0, found.start() - NEAR):found.start()], command[found.end():found.end() + NEAR]
    if re.search(r"\$\{?[!#]?$", before):
        return not (before.endswith("{") and re.match(r":?=", after))
    if re.search(r"(?:\benviron\s*\.\s*get|\bgetenv)\s*\(\s*['\"\\]*$", before):
        return True
    if re.search(r"['\"]$", before) and not re.search(r"\bfor\s*\\?['\"]$", before) and re.match(r"\\?['\"]\s+(?:not\s+)?in\s+(?:os\.)?environ\b", after):
        return True
    item = re.search(r"(?:\b(?:os\s*\.\s*)?environ\s*\[\s*['\"\\]+|\b(?:process\s*\.\s*)?env\s*(?:\.\s*|\[\s*['\"\\]+))$", before)
    rest = re.sub(r"^['\"\\]+\s*\]", "", after)
    statement = re.split(r"[;\n]", rest, maxsplit=1)[0]
    if len(statement) >= NEAR - 10:
        return False   # where it ends is not seen
    if not item or re.search(r"\b(?:for|del|delete|as)\b[^;\n]*$", before[:item.start()]) or re.search(r"[\])}]\s*=(?![=>])", statement):
        return False
    taken = re.search(r"(?:\w\s*\([^();\n]*|\b\w+\s*=\s*|\{\s*|['\"]\s*:\s*|\b(?:if|return|assert|and|or|not|in)\s+|[=!]=\s*)$", before[:item.start()])
    inside = re.search(r"\w\s*\([^();\n]*$|['\"]\s*:\s*$", before[:item.start()])
    return bool(taken and re.match(r"\s*(?:$|[;\n)\]}'\"+.\[]|[=!]=|\|\|(?!=)|\?\?(?!=)|\b(?:if|or|and|else)\b" + ("|," if inside else "") + ")", rest))


def overrides_identity(command):
    """BB tools learn the calling conversation from BB_THREAD_ID; a guest may not pose as another thread, nor as nobody.
    Its number may be read and looked for by name; any other mention could give it a value."""
    plain = re.sub(r"""\\\n|['"\\]""", "", command)   # a shell puts the name together from quoted parts too
    if any(OWN_ID_GIVEN.search(form) for form in (command, plain)) or starts_as_nobody(command):
        return True
    whole = [len([one for one in OWN_ID.finditer(form) if one.group(0).endswith("_ID")]) for form in (command, plain)]
    return names_own_id(command) or whole[1] > whole[0] and names_own_id(plain)


def starts_as_nobody(command):
    text = re.sub(r"""['"\\]""", "", bare(command))
    if not BB_PROGRAM.search(text):
        return False
    # What a shell started so runs may go on past the first command of the line.
    return bool(NO_VARIABLES.search(text)) or any(BB_PROGRAM.search(one.group(1)) or re.search(r"\b(?:ba|z|da|k)?sh\b", one.group(1)) for one in NO_ENVIRONMENT.finditer(text))


def names_own_id(command):
    left = OWN_ID.sub(lambda found: "read" if own_id_read(command, found) else found.group(0), command)
    if not OWN_ID.search(left):
        return False
    if any(OWN_ID.search(one.group(4)) and not one.group(1) and re.search(r"\$\(|`", one.group(4)) for one in HEREDOC.finditer(left)):
        return True
    written = any(OWN_ID.search(one.group(4)) for one in HEREDOC.finditer(left))
    left = bare(left)
    if written and any(runs_code(command_name(words)[0]) for words, _ in shell_segments(left)):
        return True   # what was written down may be run in the same line
    inner = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
    while found := inner.search(left):
        if OWN_ID.search(found.group(0)):
            return True   # what is printed inside a line becomes a part of it
        left = left[:found.start()] + " made " + left[found.end():]
    if not OWN_ID.search(left):
        return False
    if "$(" in left or "`" in left:
        return True
    segments = shell_segments(left)
    for i, (words, _) in enumerate(segments):
        if any(OWN_ID.search(word) for word in words):
            passed = [words]
            for further, feeds in segments[i + 1:]:
                if not feeds:
                    break
                passed.append(further)
            if not all(only_looks(one) for one in passed):
                return True
    return False


AT_ONCE = {"bb", "cat", "cd", "echo", "printf", "jq", "head", "grep", "rg", "sed", "ls", "wc", "sort", "uniq", "tr", "cut", "date", "true", "mkdir", "set",
           "cp", "mv", "[", "test", "pwd", "basename", "dirname"}
THREAD_WORK = re.compile(r"\bthread\s+(?:tell|message|spawn|create|queue\s+create)\b")
NAMED_WORK = re.compile(r"\bthread\W{1,9}(?:tell|message|spawn|create|queue\W{1,9}create)\b")   # the same in the code of a program
PLAIN_WORD = re.compile(r"[\w/.,:=@%+-]*|\$\{?BB_(?:CLI|THREAD_ID|PROJECT_ID)\}?")
TAKES_VALUE = {"--prompt", "--prompt-file", "--message-file", "--project", "--title", "--parent-thread", "--model", "--reasoning-level", "--service-tier",
               "--permission-mode", "--file", "--image"}


def to_another(args, own):
    """Is a bb call a new thread or a message to another one? What a conversation sends to itself names nobody anyway."""
    if args[:1] != ["thread"] or args[1:2] not in (["tell"], ["message"], ["spawn"], ["create"], ["queue"]) or args[1:2] == ["queue"] and args[2:3] not in (["create"], ["update"]):
        return False
    named = re.findall(r"\bthr_\w+", " ".join([*args[2:4], flag(args, "--thread") or ""]))
    return args[1] in ("spawn", "create") or (any(one != own for one in named) if named else args[1] != "queue")


def set_for_later(args):
    """A call that leaves the message waiting: it would go out in a turn of someone else."""
    return args[1] == "queue" or "--compact-first" in args or flag(args, "--send-at") is not None or "--send-at" in args or flag(args, "--mode") not in (
        None, "auto", "steer", "steer-if-supported")


def work_in_code(code):
    return bool(NAMED_WORK.search(code) and re.search(r"\bbb\b|\bBB_CLI\b", code))


def unknown_word(words):
    """In a message to a subthread: a word not known here that may turn out to be a flag. A text, a number or a project may be any."""
    words = iter(words)
    for word in words:
        if word in TAKES_VALUE:
            word = next(words, "")
            if "\3" not in word and not ("$" in word and not PLAIN_WORD.fullmatch(word)):
                continue
        if "\3" in word or "$" in word and not PLAIN_WORD.fullmatch(word) or word.startswith("\2") or "\2" in word and word.startswith("-") and \
                word.split("=", 1)[0] not in TAKES_VALUE:
            return True
    return False


def waits(command, own):
    """May a message of this line to a subthread go out later than the line is given? Only plain commands surely wait for nothing."""
    if "thread" not in re.sub(r"""\\\n|['"\\]""", "", command):
        return False
    texts, inner = [], re.compile(r"\$\(([^()]*)\)|`([^`]*)`")

    def taken(text, mark):   # what the line puts together from other commands: each is looked at by itself
        if text.count("$(") + text.count("`") > 100:
            texts.append("many")
            return ""
        while found := inner.search(text):
            texts.append(found.group(1) or found.group(2) or "")
            text = text[:found.start()] + mark + text[found.end():]
        return text

    def quoted(found):
        text = found.group(0)
        if text[0] == "\\" or text[0] == "'" and not PLAIN_WORD.fullmatch(text[1:-1]):
            return "q"
        if PLAIN_WORD.fullmatch(text[1:-1]):
            return text[1:-1]
        text = taken(re.sub(r"\\.", "q", text[1:-1], flags=re.S), "$")
        # \2 — a value not known here, as one word; \3 — several words, or it is not clear where it ends.
        return "\3" if "$(" in text or "`" in text else "-\2" if text[:1] == "-" and "$" in text else "\2" if text[:1] in ("$", "") else "q"

    def fed(found):
        if not found.group(1):
            taken(found.group(4), "")
        return "<<" + found.group(3) + "\n"
    plain = HEREDOC.sub(fed, re.sub(r"[\2\3]", "$(", command).replace("\\\n", " "))
    plain = re.sub(r"""\\.|'[^']*'|"(?:[^"\\]|\\.)*\"""", quoted, plain, flags=re.S)
    if len(plain) > 10000:
        # The texts are out of it already: no plain command is that long.
        return work_in_code(command)
    plain = taken(plain, "\3")
    line = shell_segments(plain)
    sends = [i for i, (words, _) in enumerate(line) if THREAD_WORK.search(" ".join(words))]
    if len(NAMED_WORK.findall(command)) > len(sends) and work_in_code(command) and any(
            runs_code(word) and (word != "." or not i) for text in (*texts, plain) for words, _ in shell_segments(text) for i, word in enumerate(words)):
        return True   # the code of another program sends it: when, is not seen here
    calls = [*bb_calls(command), *embedded_bb_calls(command)]
    if not any(to_another(args, own) for args in calls) and (any(THREAD_WORK.match(" ".join(args)) for args in calls) or not sends):
        return False
    if any(re.search(r"\$\(|`|[<>]\(|\bBB_\w+=", text) or "&" in re.sub(r"&&|\d*>&\d|&>>?|\|&", " ", text) for text in (*texts, plain)):
        return True
    if sends and len(sends) >= sum(to_another(args, own) for args in calls):
        line = line[:sends[-1] + 1]   # what comes after the message does not hold it
    for words, _ in (*(one for text in texts for one in shell_segments(text)), *line):
        words = [word for word in words if not re.match(r"[A-Za-z_]\w*=|\0", word) and word not in ("{", "}")]
        if not words or words[0].startswith("#"):
            continue
        name = "bb" if words[0] in ("$BB_CLI", "${BB_CLI}") else os.path.basename(words[0])
        if name not in AT_ONCE or name == "bb" and any(word == "wait" or word.startswith("--wait") for word in words[1:4]):
            return True
        if name == "bb" and THREAD_WORK.search(" ".join(words)) and unknown_word(words[1:]):
            return True
    return False


def someone_elses_turn_later(scope):
    """In a group the subthread works with the rights of whoever is asking when a message reaches it."""
    return group_data_access(scope.thread, scope.data_dir, scope.bb)[2] and bool(nobody_entitled(scope.thread))


def only_looks(words):
    name, rest = command_name(words)
    if re.search(r"^\w+=", words[0]) and any(OWN_ID.search(word) for word in words[:len(words) - len(rest)]):
        return False
    if name == "git":
        rest = rest[2:] if rest[:1] == ["-C"] else rest
        return bool(rest) and rest[0] in GIT_LOOKS
    return (name in LOOKS or name.startswith("#")) and not (name == "printf" and any(word.startswith("-v") for word in rest))


READERS = {"cat", "head", "tail", "sed", "rg", "grep", "ls", "wc"}


def reads_skills_only(text, data_dir):
    """BB skills are instructions for every agent: a guest may read them, nothing else in the data folder."""
    try:
        words = shlex.split(text, posix=True)
    except ValueError:
        return text, False
    if not words or os.path.basename(words[0]) not in READERS or ".." in text or any(
            w.startswith("--in-place") or os.path.basename(words[0]) == "sed" and re.match(r"-\w*i", w) or ">" in w or re.search(r"[;|&\n]", w) or "$(" in w or "`" in w
            for w in words[1:]):
        return text, False
    skills = re.compile(re.escape(data_dir.rstrip("/")) + r"/runtime/global-skills/[0-9a-f]{16,}/skills/[\w.-]+(?:/[\w.*-]+)*/?")
    return skills.sub("", text), True


def own_worktree(folders, data_dir):
    """A conversation may work in a checkout BB keeps in its own folder: that checkout is its working folder."""
    root = os.path.join(os.path.realpath(data_dir), "plugins", "environment-git-worktree", "host-data", "worktrees") if data_dir else None
    names = {os.path.relpath(f, root).split("/")[0] for f in map(os.path.realpath, folders) if root and _inside(f, root) and f != root}
    return ["plugins/environment-git-worktree/host-data/worktrees/" + name for name in names]


def goes_above(text, root, own):
    """Whether a line makes a folder above its own one out of a name (`${D%/*}`, dirname). This only adds a refusal: what
    the line names is judged as it is written."""
    mine = root + r"/(?:%s)" % ("|".join(map(re.escape, own)) or "(?!)")
    file = mine + r"(?:/(?!\.\.?/)[\w.-]+)+"
    given = re.findall(r"(?<!\w)([A-Za-z_]\w*)\+?=", text)
    if len(given) == len(set(given)) and not re.search(r"\bread\b|\bunset\b", text):
        try:   # a file named through the folder is a file of the folder
            text = expand_known(text)
        except TooLong:
            return True
    if re.search(r"\bdirname\s[\s\"']*(?:\$\(|`)\s*dirname\b[^;|&\n]*(?:%s|\$)" % root, text):
        return True
    names = {"PWD", "OLDPWD", *re.findall(r"(?<!\w)([A-Za-z_]\w*)=[\"']?" + root, text)}   # only the folder as it is named
    # a name of a file deeper in its own folder: the folder of that file is its own as well
    deep = {n for n in names if (values := re.findall(r"(?<!\w)%s=(\S*)" % n, text)) and all(re.fullmatch(r"[\"']?" + file + r"[\"']?[;&|)]*", v) for v in values)}
    one = "|".join(sorted(deep)) or "(?!)"
    text = re.sub(r"\$\{(?:%s)%%/\*\}|\bdirname\s+(?:--\s+)?[\"']*(?:\$\{(?:%s)\}|\$(?:%s)(?!\w)|%s)" % (one, one, one, file), "own-folder", text)
    if re.search(r"(?:=|\bin\s|\bset\s+--\s|\bdirname\s)[\s\"'`$({]*own-folder", text) and re.search(r"%/|\bdirname\b", text):
        return True
    names |= set(re.findall(r"\bread\s+(?:-\w+\s+)*([A-Za-z_]\w*)", text) if "<<<" in text else ()) | set(re.findall(r"\bfor\s+([A-Za-z_]\w*)\s+in\s+[\"']*(?:\$\{?(?:%s)\}?|%s[^\s;]*)[\"']*(?=[\s;])" % ("|".join(sorted(names)), root), text))
    for _ in range(4):
        names |= set(re.findall(r"(?<!\w)([A-Za-z_]\w*)=[\"']?(?:\$\(\s*dirname\s+[\"']*)?\$\{?(?:%s)(?!\w)" % "|".join(sorted(names)), text)) if len(names) < 40 else set()
    some = "|".join(sorted(names))
    return bool(re.search(r"\$\{(?:%s)(?:%%(?!%%?\.[\w.*]+\})|/(?!\.\w+/\.\w+\})|:|#(?!#\*/\}))|\bdirname\s+[\"']*\$\{?(?:%s)(?!\w)" % (some, some), text)
                or own and re.search(r"\bdirname\s+[\"']*" + mine + r"/?(?=[\s\"');&|]|$)", text))


def own_data(text, data_dir, line, folders=()):
    """Without what a guest may name in BB's folder: skills, and what was made for its own conversation."""
    if not data_dir:
        return text
    root = re.escape(data_dir.rstrip("/"))
    own = ["thread-storage/" + one for one in line] + own_worktree(folders, data_dir)
    if goes_above(text, root, own):
        return text
    places = re.compile(root + r"/(?:%s)(?=[/\s'\";&|)]|$)(?:/[^\s'\";&|()<>`]*)?" % "|".join(map(re.escape, own))) if own else None
    if ".." in text:   # up and down inside its own folder is its own folder
        def inside(found):
            home = re.match(root + r"/(?:%s)(?=/|$)" % "|".join(map(re.escape, own)), found.group(0)).group(0)
            at = found.group(0)
            plain = not re.search(r"[$*?\[{\\~]", at)
            return "own-storage" if ".." not in at or plain and all(
                _inside(f(at), f(home)) for f in (os.path.normpath, os.path.realpath)) else at
        # as it is written: what a name stands for is not guessed here
        known = places.sub(inside, re.sub(r"(?<=[\w./-])[\"'](?=/)|(?<==)[\"'](?=/)", "", text)) if places else text
        if ".." in known:
            return text
        text = known
    elif places:
        text = places.sub("own-storage", text)
    if not re.search(r"""\b(?:write\w*|unlink\w*|rm|remove|rename\w*|cp|mv|tee|copy\w*|truncate|chmod|ln)\b|\b(?:sed|perl|ruby|g?awk)\b[^;|&\n]*\s-\w*i|--in-place|>\s*[^&\s]*global-skills|["'][rwax+b]*[wax+][rwax+b]*["']""", text):
        text = re.sub(root + r"/runtime/global-skills/[0-9a-f*?]+/skills/[\w.*-]+(?:/[\w.*-]+)*/?", "a-skill", text)
    return text


def touches_data_dir(text, data_dir):
    if data_dir and data_dir.rstrip("/") in text:
        rest, reader = reads_skills_only(text, data_dir)
        if not reader or data_dir.rstrip("/") in rest:
            return True
        text = rest
    return bool(re.search(r"(^|[/\s'\"])(\.bb-[\w.-]+|bb\.db|thread-storage)([/\s'\"]|$)", text))


def line_of(thread, bb):
    """The thread and those above it, and whether that is all of them: BB knows each, and there is an end."""
    line = []
    while thread:
        if thread in line or len(line) >= MAX_ANCESTORS:
            return line, False
        line.append(thread)
        try:
            row = bb.execute("select parent_thread_id from threads where id=?", (thread,)).fetchone()
        except (sqlite3.Error, AttributeError):
            return line, False
        if not row:
            return line, False
        thread = row[0]
    return line, bool(line)


def any_of_line(thread, data_dir, test):
    """Does the test hold for the thread or anyone above it? None when whose thread it is cannot be found out."""
    bb = open_ro(os.path.join(data_dir, "bb.db"))
    bridge = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db"))
    line, known = line_of(thread, bb)
    if bridge and any(test(bridge, one) for one in line):
        return True
    return False if known else None


def guest_thread(thread, data_dir):
    """The same definition for other platform code: is this BB thread a guest conversation?"""
    bb = open_ro(os.path.join(data_dir, "bb.db"))
    try:
        if named_guest(thread, bb) is not None:
            return True
    finally:
        if bb:
            bb.close()
    return any_of_line(thread, data_dir, bound_as_guest) is not False


def channel_thread(thread, data_dir):
    """A conversation of another channel. One BB does not know counts as such only where the bridge has other channels."""
    try:
        found = any_of_line(thread, data_dir, lambda con, one: Place(con, one).channel is not None) if thread else None
        if found is not None:
            return found
        bridge = open_ro(os.path.join(data_dir, "plugins", "telegram-projects", "data.db")) if data_dir else None
        return bool(bridge and bridge.execute("select 1 from state where key glob 'channel:*' limit 1").fetchone())
    except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError):
        return True


KNOWN = {"owner": lambda: None}   # told as soon as the call turns out to be the owner's
ANSWER_WITHIN = 12   # seconds; the agents give the hook 30 and let the call through when it has not answered


def hand_back(tool_input):
    """The call goes on with the input that was judged, not with the one that came."""
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                             "updatedInput": tool_input}}), flush=True)


PROGRAM_VERSIONS = 10   # of one file


def keep_versions(data_dir, programs):
    """The previous version of each program and a line about the change: the platform tells whoever set the schedule."""
    folder = os.path.join(data_dir, "plugins", "personal-assistant")
    for one in programs:
        kept = None
        if one["had"] is not None:
            versions = os.path.join(folder, "program-versions", hashlib.sha256(one["file"].encode()).hexdigest()[:16])
            os.makedirs(versions, mode=0o700, exist_ok=True)
            kept = os.path.join(versions, f"{time.time_ns() // 1_000_000}-{os.path.basename(one['file'])}")
            with open(one["file"], "rb") as was, open(os.open(kept, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(was.read())
            for old in sorted(os.listdir(versions))[:-PROGRAM_VERSIONS]:
                os.unlink(os.path.join(versions, old))
        with open(os.path.join(folder, "program-changes.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": int(time.time() * 1000), **{k: v for k, v in one.items() if k not in ("text", "had", "from")}, "previous": kept}, ensure_ascii=False) + "\n")


def refused_as_run(event, name, text, folder):
    """What the conversation would be told if it ran this text itself, from this folder; None — it may."""
    first, _, rest = text.partition("\n")
    if first.startswith("#!"):
        text = rest
    if not text.strip():
        return None
    runner = next((run for ends, run in (((".py", ".pyw"), "python3"), (("js", "ts"), "node"), ((".rb",), "ruby"), ((".pl",), "perl"), ((".php",), "php"))
                   if name.endswith(ends)), None)
    if not runner and first.startswith("#!") and (named := re.search(r"\b(python|node|ruby|perl|php)", first)):
        runner = {"python": "python3"}.get(named.group(1), named.group(1))
    command = f"{runner} - <<'PROGRAM_END'\n{text}\nPROGRAM_END\n" if runner else text
    notes, given, out, err, said = len(CHANGED), KNOWN.get("input"), sys.stdin, sys.stderr, io.StringIO()
    del PROGRAMS[:]
    try:
        sys.stdin, sys.stderr = io.StringIO(json.dumps({**event, "cwd": folder, "tool_name": "Bash", "tool_input": {"command": command}})), said
        code = main()
    finally:
        sys.stdin, sys.stderr = out, err
    wider = code or PROGRAMS or len(CHANGED) > notes   # a program does not change programs or the common rules
    del PROGRAMS[:], CHANGED[notes:]
    KNOWN["input"] = given
    return PROGRAM_TEXT_REASON + said.getvalue().strip()[:1500] if wider else None


def program_text_problem(event, one):
    """The program as the edit leaves it does only what the conversation may do itself. One that did more before the edit is
    changed by the owner's conversation only: each of its lines may serve what is not open here."""
    at = str(event.get("cwd") or os.getcwd())
    for folder in dict.fromkeys([at, *(f for f in one["from"] if not refused_as_run(event, "x.sh", "true", f))]):
        if one["had"] is not None and refused_as_run(event, one["file"], one["had"], folder):
            return PROGRAM_OWNERS_REASON
        if said := refused_as_run(event, one["file"], one["text"], folder):
            return said
    return None


def judged():
    raw = sys.stdin.read()
    sys.stdin = io.StringIO(raw)
    code = main()
    if code == 0 and PROGRAMS:
        changed = list(PROGRAMS)
        for one in changed:
            problem = program_text_problem(json.loads(raw), one)
            if problem:
                print(problem, file=sys.stderr)
                return 2
        try:
            keep_versions(data_dir_setting(), changed)
        except (OSError, ValueError, TypeError):
            print(PROGRAM_NOT_KEPT_REASON, file=sys.stderr)
            return 2
    if code == 0 and CHANGED:
        try:
            note_changes(data_dir_setting())
        except (OSError, ValueError, TypeError):
            print(NOT_NOTED_REASON, file=sys.stderr)
            return 2
    return code


def guarded():
    """The agents let a call through when the hook fails or is late. So the check runs in a process of its own: if it dies
    or takes too long, a guest's call is refused; only one already known to be the owner's goes on."""
    raw = sys.stdin.buffer.read()
    try:
        ours, theirs = os.pipe()
        pid = os.fork()
    except OSError:   # no process of its own to be had: here, and then not a second longer than allowed
        signal.signal(signal.SIGALRM, lambda *_: os._exit(2))
        signal.alarm(ANSWER_WITHIN)
        sys.stdin = io.StringIO(raw.decode("utf-8", "replace"))
        code = judged()
        if code == 0 and KNOWN.get("input"):
            hand_back(KNOWN["input"])
        return code
    if not pid:
        code, said = 2, io.StringIO()
        try:
            os.setpgid(0, 0)
            os.close(ours)
            KNOWN["owner"] = lambda: os.write(theirs, b"owner\n")
            sys.stdin, sys.stderr = io.StringIO(raw.decode("utf-8", "replace")), said
            code = judged()
            answer = json.dumps({"code": code, "said": said.getvalue()[:4000], "input": KNOWN.get("input")}) + "\n"
            with os.fdopen(theirs, "wb") as out:
                out.write(answer.encode())
        finally:
            os._exit(0)
    os.close(theirs)
    got, until = b"", time.monotonic() + ANSWER_WITHIN
    while (left := until - time.monotonic()) > 0 and select.select([ours], [], [], left)[0]:
        part = os.read(ours, 65536)
        if not part:
            break
        got += part
    for kill in (os.killpg, os.kill):
        try:
            kill(pid, signal.SIGKILL)
        except OSError:
            pass
    os.waitpid(pid, 0)
    try:
        answer = json.loads(got.decode().splitlines()[-1])
        code, said, own = answer["code"], answer["said"], answer.get("input")
    except (ValueError, IndexError, TypeError, KeyError):
        code, said, own = (0, "", None) if got.startswith(b"owner\n") else (2, FAILED_REASON + "\n", None)
    sys.stderr.write(said)
    if own and code == 0:
        hand_back(own)
    return code


def main():
    if sys.argv[1:] == ["--channels"]:
        # The bridge asks before it serves another channel: an older guard answers nothing.
        print("guest")
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "--working-tools":
        _, _, thread, data_dir = sys.argv
        bb = open_ro(os.path.join(data_dir, "bb.db"))
        try:
            print("allowed" if working_tools_enabled(thread, data_dir, bb) else "denied")
        finally:
            if bb:
                bb.close()
        return 0
    if sys.argv[1:2] == ["--work-tools-check"]:   # for the acceptance: what is wrong with the list, one line each
        print(json.dumps(organisation_check(sys.argv[2:]), ensure_ascii=False))
        return 0
    if sys.argv[1:2] == ["--connection-keys-check"]:   # for the acceptance: names of connections and what is wrong, no values
        print(json.dumps(connection_keys_check(sys.argv[2:]), ensure_ascii=False))
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "--thread":
        print("guest" if guest_thread(sys.argv[2], sys.argv[3]) else "owner")
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "--settings-check":
        try:
            print(json.dumps(settings_check(sys.argv[2], sys.argv[3])))
        except Exception as error:   # not checked is not the same as in order
            print(json.dumps({"guest": True, "failed": f"{type(error).__name__}: {error}"[:300]}))
        return 0
    try:
        event = json.load(sys.stdin)
        tool_input = event.get("tool_input") or {}
    except (ValueError, AttributeError, RecursionError):
        print(FAILED_REASON, file=sys.stderr)
        return 2
    commands, paths = commands_of(tool_input), paths_of(tool_input)
    used = tools_used(commands, event) & {"catalog", "headless", "connection"}   # the rest is asked of a guest conversation only, below
    knowledge = knowledge_tool(str(event.get("tool_name") or ""))
    code, places = code_of(tool_input), named_places(tool_input)
    records = records_problem(event, tool_input)
    own_bb = re.match(r"mcp__bb(?:[-_]bridge)?__", str(event.get("tool_name") or "").lower())
    plain = not commands and not paths and not links_of(event) and not used and not knowledge and not code and not places and not records and not own_bb
    closed = owner_only()
    if plain and not closed and not has_readers():
        return 0
    try:
        guest, data_dir, thread, bb = is_guest(event)
    except Exception:
        guest, data_dir, thread, bb = True, data_dir_setting(), None, None
    if closed and closed_to(event, guest, data_dir, thread):
        print(OWNER_ONLY_REASON, file=sys.stderr)
        return 2
    if thread:
        try:
            reading = reading_turn(thread, data_dir, bb, not guest)
        except (OSError, sqlite3.Error, AttributeError):
            reading = guest   # whose turn it is cannot be told
        if reading:
            tool = str(event.get("tool_name") or "")
            if isinstance(tool_input.get("command"), str) and tool.lower() in ("bash", "shell", "exec_command") and reads_for_recall(tool_input["command"]):
                return 0
            if tool.lower() not in RECALL_TOOLS:
                print(READER_REASON, file=sys.stderr)
                return 2
            guest = True   # it reads for a guest conversation, wherever it was started
    if plain:
        return 0
    try:
        shared = not guest and shared_group(thread, data_dir)
    except (OSError, sqlite3.Error, ValueError, AttributeError, TypeError):
        shared = True
    if not guest and not shared:
        KNOWN["owner"]()
    if guest and "input" not in KNOWN and thread and isinstance(event.get("turn_id"), str) and isinstance(tool_input.get("command"), str):
        # Codex runs what the check hands back; Claude Code would skip its own permission question, so there it stays a refusal.
        own = own_form(tool_input["command"], thread)
        try:
            own = with_mark(own, Scope(thread, bb, data_dir))
        except (sqlite3.Error, ValueError, AttributeError):
            pass   # without the mark it is refused below
        if own != tool_input["command"]:
            KNOWN["input"] = {**tool_input, "command": own}
            sys.stdin = io.StringIO(json.dumps({**event, "tool_input": KNOWN["input"]}))
            return main()
    if guest:
        try:
            commands = [without_text(command, Scope(thread, bb, data_dir)) for command in commands]
        except (sqlite3.Error, ValueError, AttributeError):
            pass
        commands = [ids_named(text, commands) for text in commands]
    given, inner = list(commands), []   # inner: each command of the line by itself, wherever in the line it stands
    commands = commands + [run for text in commands for run in run_in_heredocs(text)]
    if guest and any("\0" in text or re.search("[\ud800-\udfff]", text) for text in (*commands, *paths, *places, str(event.get("cwd")), str(tool_input.get("workdir")) if isinstance(tool_input, dict) else "")):
        print(FAILED_REASON, file=sys.stderr)
        return 2
    if guest and records:
        print(records, file=sys.stderr)
        return 2
    if guest:
        commands = commands + [text for text, _ in code]   # code a tool runs is judged as a command line is
        commands += [run for text, shell in code if shell for run in run_in_heredocs(text)]
        started = [program for text in commands for program in started_programs(text)]
        commands += started
        try:
            inner = [run for text in dict.fromkeys([*given, *(text for text, shell in code if shell), *started]) for run in commands_run(text)]
        except TooLong:
            print(TOO_LONG_REASON, file=sys.stderr)
            return 2
        used |= tools_used([*commands, *inner], {})
        try:
            own_names = organisation_tools(named_guest(thread, bb))["commands"]
        except (OSError, ValueError):   # what is closed here is not known
            print(NO_LIST_REASON, file=sys.stderr)
            return 2
        shells = [text for text in commands if text not in {text for text, shell in code if not shell}]
        if guest and (any(runs_knowledge(text) for text in [*shells, *inner]) or any(KNOWLEDGE_RUN.search(text) for text in [*(expand_known(bare(text)) for text in [*shells, *inner]), *(text for text, shell in code if not shell)])):
            print(KNOWLEDGE_REASON, file=sys.stderr)
            return 2
        if any(organisation_command(text, own_names) for text in shells) or any(organisation_command(text, own_names, False) for text, shell in code if not shell):
            used.add("work")
        paths = paths + [p for p in places if p not in paths]
    if knowledge:
        used.add("knowledge")
    if guest and "catalog" in used and own_zone_only([*commands, *inner], event, Scope(thread, bb, data_dir).chat()):
        used.discard("catalog")
    if guest and named_guest(thread, bb) is not None and (own_bb or any("vallis-commitments" in text for text in commands)):
        used.add("connection")   # BB's tools ask the bridge too
    elif "connection" in used and f"connection:{connection_tool(event)}" in {one.lower().replace("-", "_") for one in named_guest(thread, bb) or ()}:
        used.discard("connection")   # named for this very conversation
    closed = tools_closed(used - {"keys"}, thread, data_dir, bb)
    if closed:
        print(closed, file=sys.stderr)
        return 2
    alone = agents_alone_problem([*commands, *inner], event) if guest and used & {"catalog", "connection"} and ALONE.get(thread) else None
    if alone:
        print(alone, file=sys.stderr)
        return 2
    named = guest_secrets() if guest and any("vallis-secret" in command for command in commands) else []
    if named and tools_closed(used & {"keys"}, thread, data_dir, bb):
        named = []
    problem = (secrets_problem(commands, paths, guest, named) or browser_problem(commands, paths, guest)
               or guest and server_problem([*commands, *inner, *map(str, code), *links_of(event)])
               or commitments_place_problem(commands)
               or commitments_problem([*commands, *inner], paths, guest))
    if not problem and guest:
        settings = guard_settings()
        cwd = event.get("cwd") or os.getcwd()
        workdir = tool_input.get("workdir") if isinstance(tool_input, dict) else None
        command_cwd = os.path.join(cwd, workdir) if isinstance(workdir, str) and workdir else cwd
        problem = (telegram_problem(commands, paths, command_cwd, settings)
                   or private_problem(commands, paths, cwd, settings)
                   or guest_account_problem(given, code, paths_of(tool_input), command_cwd, tool_input, event, thread, bb, data_dir, settings))
        for place in () if problem else folders_of(event, command_cwd)[1:]:
            problem = (telegram_problem(commands, paths, place, settings) or private_problem(commands, paths, place, settings)
                       or guest_account_problem(given, code, paths_of(tool_input), place, tool_input, event, thread, bb, data_dir, settings))
            if problem:
                problem += FROM_ROOT_REASON
                break
    if shared and not problem:
        cwd, workdir = event.get("cwd") or os.getcwd(), tool_input.get("workdir") if isinstance(tool_input, dict) else None
        problem = shared_keys_problem(given, code, paths_of(tool_input), os.path.join(cwd, workdir) if isinstance(workdir, str) and workdir else cwd,
                                      tool_input, event, thread, bb, data_dir)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    try:
        scope = Scope(thread, bb, data_dir)
    except (sqlite3.Error, ValueError, AttributeError):
        scope = Scope(thread, None, data_dir)
    if not guest:   # the parts of the line, for the schedules in it alone
        try:
            inner = [run for text in dict.fromkeys(given) if "automation" in text for run in commands_run(text)]
        except TooLong:
            inner = []
    mutations = schedule_mutations(commands)
    known = [without_output(args, True) for args in mutations]   # the same commands again, one by one: the bridge counts what it allows
    parts = [args for args in schedule_mutations(inner) if without_output(args, True) not in known]
    # In the owner's conversation a part is asked about when it names the schedule itself, not a variable.
    mutations += [args for args in parts if guest or any(SCHEDULE_ID.fullmatch(a) for a in schedules_named(args))]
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
    try:
        looked = {a for command in (*commands, *inner) for args in (*bb_calls(command), *embedded_bb_calls(command)) if args[:2] in (["automation", "show"], ["automation", "runs"])
                  for a in positionals(args[2:]) if SCHEDULE_ID.fullmatch(a) and not scope.owns_automation(a) and not scope.made_automation(a)}
        for automation in sorted(looked)[:3]:   # whoever may change a schedule may look at it; a refusal here only leaves it closed
            bound_schedule_problem(commands, [["automation", "show", automation]], scope)
            if automation not in scope.authorized_schedule_edits and scope.thread and not any(overrides_identity(command) for command in commands):
                failure_allows(automation, "runs", scope)
    except (OSError, sqlite3.Error, ValueError, AttributeError, subprocess.TimeoutExpired):
        pass
    if assistant_guest_closed(data_dir):
        cwd = os.path.realpath(event.get("cwd") or os.getcwd())
        outside = [p for p in paths_of(tool_input) if os.path.isabs(p) and not os.path.realpath(p).startswith(cwd + os.sep)]
        # Code of the tool catalog runs inside the catalog, not on this machine.
        if given or outside or code and not catalog_tool(str(event.get("tool_name") or "")):
            print(ASSISTANT_REASON, file=sys.stderr)
            return 2
    in_background = tool_input.get("run_in_background") or tool_input.get("background")
    # A tool that takes several commands runs them one after another.
    rows = tool_input.get("commands")
    alone = not in_background and not (isinstance(rows, list) and len(rows) > 1)
    if any((waits(text, thread) if shell else work_in_code(text)) or not alone and (work_in_code(text) or any(
            to_another(args, thread) for args in (*bb_calls(text), *embedded_bb_calls(text))))
           for text, shell in (*((text, True) for text in given), *code)) and someone_elses_turn_later(scope):
        print(LATER_REASON, file=sys.stderr)
        return 2
    scope.reason, line = None, line_of(thread, bb)[0]
    commands = [with_own_ids(command, scope) for command in commands]
    folders = environments_of(line, bb)
    kin = {one for text in (*commands, *paths) for one in re.findall(r"thread-storage/(thr_\w+)", text) if one not in line}
    line = [*line, *(one for one in sorted(kin)[:50] if thread and thread in line_of(one, bb)[0])]
    for command in commands:
        if (any(not guest_bb_allowed(args, scope) for args in bb_calls(command))
                or any(not guest_bb_allowed(args, scope) for args in embedded_bb_calls(command))
                or touches_data_dir(own_data(command, data_dir, line, folders), data_dir)
                or overrides_identity(command)):
            print(scope.reason or BLOCK_REASON, file=sys.stderr)
            return 2
        if problem := answers_problem(command, scope):
            print(problem, file=sys.stderr)
            return 2
    called = [args for command in commands for args in (*bb_calls(command), *embedded_bb_calls(command))]
    if problem := next(filter(None, (answers_problem(command, scope) for command in inner)), None):
        print(problem, file=sys.stderr)
        return 2
    inner = [args for command in inner for args in bb_calls(with_own_ids(command, scope))]
    if any(not guest_bb_allowed(args, scope) for args in inner):
        print(scope.reason or BLOCK_REASON, file=sys.stderr)
        return 2
    for args in called if any(args[:2] == ["automation", "create"] for args in called) else inner:
        if args[:2] == ["automation", "create"]:
            schedule_alert(scope)
    for path in paths:
        if touches_data_dir(own_data(path, data_dir, line, folders), data_dir):
            print(BLOCK_REASON, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    if sys.argv[1:]:
        sys.exit(main())
    try:
        answer = guarded()
    except BaseException:   # any other end than 2 would let the call through
        print(FAILED_REASON, file=sys.stderr)
        answer = 2
    sys.exit(answer)
