"""setup.py update-copy: the copy an installation goes back to when an update fails, and the end of the previous one (С184).

`make` before the update, `accept` after it, `undone` after a rollback, `list` to look. Run as root on the installation's server.
There is one way out for a copy: the next accepted update of the same installation. A copy says about itself in
`made-by-update.json`; its name decides nothing. What cannot be proven to be ours is left where it is and named."""
import argparse
import contextlib
import hashlib
import json
import os
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import acceptance
from updates import installation_lock
from updates.observe import Runner

PLACE = Path("/var/backups")
ABOUT = "made-by-update.json"
PLUGINS = {"bridge": "telegram-projects", "platform": "personal-assistant"}
KEPT = ("telegram-projects", "personal-assistant", "automations", "bitrix-channel")   # their folders of data
HOME = (".codex/config.toml", ".codex/hooks.json", ".codex/AGENTS.md", ".claude/settings.json", ".claude.json", ".claude/CLAUDE.md",
        ".codex/skills", ".claude/skills", ".agents/skills")
WORK = (".bb", ".codex", ".claude", ".mcp.json", "AGENTS.md", "guest-tools.json", "local/cases", "local/traces", "local/tools-report.json")
WHOLE_BB = 1 << 30   # a larger bb.db is not copied whole: the records of the plugins are what a rollback needs
SHA = re.compile(r"[0-9a-f]{40}")
WAITS = {"programs"}   # after an update this check is to wait for the next runs of the programs
# What an account's own process does in the account's own folder: root never deletes or writes there.
IN_HOME = r"""
import json, os, shutil, stat, sys
action, path, home, text = sys.argv[1:]
name = "made-by-update.json"
gone = os.path.join(home, "." + os.path.basename(path) + ".removing")
def ours(p):
    s = os.lstat(p)
    return (stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and os.path.realpath(p) == p and os.path.dirname(p) == home
            and os.path.basename(path).startswith("rollback-"))
if action == "write":
    if not ours(path): sys.exit("not a folder of this account in its home")
    fd = os.open(os.path.join(path, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f: f.write(text); f.flush(); os.fsync(fd)
else:
    if os.path.lexists(path):
        if not ours(path): sys.exit("not a folder of this account in its home")
        if os.path.lexists(gone): sys.exit("an unfinished removal lies beside it")
        about = os.path.join(path, name)
        if os.path.islink(about): sys.exit("its description is a link")
        want, has = json.loads(text), json.load(open(about))
        if any(has.get(k) != want.get(k) for k in ("format", "installation", "from", "to", "made_at")) or has.get("kind") != "rollback":
            sys.exit("its description is not the one of the copy")
        os.rename(path, gone)
    if os.path.lexists(gone):
        if not ours(gone) or not os.path.lexists(os.path.join(gone, name)): sys.exit("an unfinished removal without a description")
        for part in os.listdir(gone):
            whole = os.path.join(gone, part)
            if part == name: continue
            shutil.rmtree(whole) if os.path.isdir(whole) and not os.path.islink(whole) else os.unlink(whole)
        os.unlink(os.path.join(gone, name)); os.rmdir(gone)
"""


class Refused(Exception):
    """Said to the person; nothing was removed."""


def now():
    return datetime.now(timezone.utc)


def write(folder, about):
    """The description appears whole or not at all."""
    fresh = folder / f".{ABOUT}.new"
    fresh.unlink(missing_ok=True)
    handle = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(about, ensure_ascii=False, indent=1) + "\n")
        stream.flush()
        os.fsync(handle)
    os.replace(fresh, folder / ABOUT)


def why_foreign(folder, place):
    """Why this folder may not be touched, or None. The name is not looked at."""
    about = os.lstat(folder)
    if not stat.S_ISDIR(about.st_mode):
        return "not a folder"
    if folder.parent != place or Path(os.path.realpath(folder)) != folder:
        return "it does not lie right in the place of the copies"
    if about.st_uid != os.geteuid() or about.st_mode & 0o077:
        return "it is not closed to others"
    return None


def read(folder, place):
    """The description of a copy that is certainly ours, else (None, why)."""
    try:
        why = why_foreign(folder, place)
        if why:
            return None, why
        if (folder / ABOUT).is_symlink():
            return None, "its description is a link"
        about = json.loads((folder / ABOUT).read_text(encoding="utf-8"))
        place_of = about["installation"]
        if about["format"] != 1 or about.get("kind") != "copy" or about["state"] not in ("making", "made", "accepted"):
            return None, "its description is of another kind"
        if not all(isinstance(place_of[k], t) for k, t in (("account", str), ("uid", int), ("data", str), ("workspace", str))):
            return None, "its description names no installation"
        if not all(SHA.fullmatch(about[side][part]["sha"]) for side in ("from", "to") for part in PLUGINS):
            return None, "its description names no versions"
        return about, None
    except FileNotFoundError:
        return None, "no description"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, "its description is not readable"


def copies(place):
    """Every folder of the place: [(folder, about or None, why)], the unfinished removals too."""
    if not place.is_dir():
        return []
    return [(folder, *read(folder, place)) for folder in sorted(place.iterdir()) if folder.is_symlink() or folder.is_dir()]


def unfinished(place):
    return [(folder, about) for folder, about, _ in copies(place) if about and about["state"] == "made" and not folder.name.endswith(".removing")]


def same(about, account, uid, data):
    where = about["installation"]
    # an assistant runs under root; the first descriptions called that account "owner"
    named = where["account"] == account or (uid == 0 and where["account"] == "owner")
    return named and where["uid"] == uid and os.path.realpath(where["data"]) == os.path.realpath(data)


def erase(folder, place):
    """Root's own copy. An interrupted removal goes on from its new name; the description goes last, so what is left stays ours."""
    gone = folder if folder.name.endswith(".removing") else place / f".{folder.name}.removing"
    if folder != gone:
        if os.path.lexists(gone):
            raise Refused(f"an unfinished removal lies beside {folder}: {gone}")
        os.rename(folder, gone)
    for part in gone.iterdir():
        if part.name != ABOUT:
            shutil.rmtree(part) if part.is_dir() and not part.is_symlink() else part.unlink()
    (gone / ABOUT).unlink()
    gone.rmdir()


class Installation:
    """The commands of the installation, all of them under its own account."""

    def __init__(self, account, data, workspace, url=None, project=None):
        self.data, self.workspace = os.path.realpath(data), os.path.realpath(workspace)
        env = {"BB_DATA_DIR": self.data, **({"BB_SERVER_URL": url} if url else {}), **({"BB_PROJECT_ID": project} if project else {})}
        self.url, self.project, self.account = url, project, account
        self.dropped = {}
        self.runner = Runner({"account": account, "dataDir": self.data, "workspace": self.workspace, "bbEnv": env})
        self.runner.path = os.pathsep.join((f"{self.data}/bin", self.runner.path))   # an assistant's bb lies beside its data
        self.uid, self.home = self.runner.uid, os.path.realpath(self.runner.home)

    def about(self):
        return {"account": self.account, "uid": self.uid, "data": self.data, "workspace": self.workspace, "url": self.url,
                "project": self.project}

    def versions(self):
        """What stands now, with whole commits."""
        try:
            listed = self.runner.bb("plugin", "list")
            listed = {p["id"]: p["version"] for p in (listed.get("plugins", []) if isinstance(listed, dict) else listed)}
            answer = {}
            for part, plugin in PLUGINS.items():
                source = self.runner.bb("plugin", "source", plugin)
                sha = max(source["history"], key=lambda row: row["activatedAt"])["version"]
                if not SHA.fullmatch(sha) or f"({sha[:12]})" not in source["resolved"]:
                    raise ValueError(plugin)
                answer[part] = {"version": listed[plugin], "sha": sha}
            return answer
        except (RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise Refused(f"BB did not say which versions stand ({type(error).__name__}: {str(error)[:120]})") from None

    def programs(self):
        """Where the files of the versions that stand lie, from the root of the disk. BB deletes them when it replaces a version, and a
        restored bb.db then names a folder that is not there."""
        listed = self.runner.bb("plugin", "list")
        rows = listed.get("plugins", []) if isinstance(listed, dict) else listed
        return sorted(row["rootDir"][1:] for row in rows if row["id"] in PLUGINS.values()
                      and str(row.get("rootDir") or "").startswith("/") and os.path.isdir(row["rootDir"]))

    def checks(self):
        """The rows of the acceptance: [[check, state, the text of a red one]]. It runs whole or it is a refusal."""
        done = self.runner.run("python3", "-B", str(Path(__file__).resolve().parent / "setup.py"), "acceptance", "--workspace",
                               self.workspace, "--json", timeout=400)
        try:
            rows = json.loads(done.stdout)["rows"]
            if done.returncode not in (0, 1) or not rows:
                raise ValueError
            self.dropped = json.loads(done.stdout).get("dropped") or {}
            return sorted([row["id"], row["state"], row["text"] if row["state"] == acceptance.FAIL else ""] for row in rows)
        except (ValueError, KeyError, TypeError):
            raise Refused(f"the acceptance did not run to its end (exit {done.returncode}: {(done.stderr or '').strip()[-160:]})") from None

    def in_home(self, action, path, about):
        done = self.runner.run("python3", "-I", "-c", IN_HOME, action, str(path), self.home, json.dumps(about, ensure_ascii=False))
        return None if done.returncode == 0 else ((done.stderr or "").strip().splitlines() or ["no answer"])[-1][:200]


def sources(one):
    """What goes into the copy: databases {name in the copy: file} and the paths of the archive, from the root of the disk."""
    data = Path(one.data)
    bases = {"bridge.db": data / "plugins/telegram-projects/data.db", "automations.db": data / "plugins/automations/data.db",
             "bb.db": data / "bb.db"}
    paths = [data / "plugins" / name for name in KEPT] + [Path(one.home) / name for name in HOME] \
        + [Path(one.workspace) / name for name in WORK]
    return bases, [str(p)[1:] for p in paths if os.path.lexists(p)]


def copy_base(source, target):
    """A database as one state of it. Returns the name it got: a large bb.db gives only the tables of plugins."""
    whole = source.name != "bb.db" or source.stat().st_size <= WHOLE_BB
    target = target if whole else target.with_name("bb-plugins.db")
    old = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)
    new = sqlite3.connect(target)
    try:
        if whole:
            old.backup(new)
        else:
            old.execute("begin")
            for name, made in old.execute("select name, sql from sqlite_master where type='table' and name like 'plugin%'").fetchall():
                new.execute(made)
                rows = old.execute(f'select * from "{name}"')
                new.executemany(f'insert into "{name}" values({",".join("?" * len(rows.description))})', rows)
            new.commit()
    finally:
        old.close()
        new.close()
    return target.name


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check(folder, about):
    """The copy opens and is the one that was made."""
    for name in about["databases"]:
        try:
            base = sqlite3.connect(f"file:{folder / name}?mode=ro", uri=True)
            good = base.execute("pragma quick_check").fetchone()[0] == "ok"
            base.close()
        except sqlite3.Error:
            good = False
        if not good:
            raise Refused(f"{folder / name} does not open")
    for name, want in about.get("files", {}).items():
        if not (folder / name).is_file() or digest(folder / name) != want:
            raise Refused(f"{folder / name} is not what was copied")


def pack(one, target, leave, paths):
    """The account reads its own files and root keeps one closed archive: nothing of the account's is unpacked by root."""
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        command = ["tar", "-C", "/", *leave, "--warning=no-file-changed", "-cf", "-", *paths]
        if os.getuid() != one.uid:
            command = ["runuser", "-u", one.account, "--", "env", "-i", "PATH=/usr/bin:/bin", *command]
        done = subprocess.run(command, stdout=stream, stderr=subprocess.PIPE, text=True, timeout=900, cwd="/")
    if done.returncode not in (0, 1):   # 1: a file changed while it was read
        raise Refused(f"the files were not copied: {done.stderr.strip()[-200:]}")
    with tarfile.open(target) as archive:
        if not any(True for _ in archive):
            raise Refused(f"the archive {target.name} is empty")


def make(one, to, rollback, place=None, say=print):
    place = place or PLACE
    held = [folder for folder, about in unfinished(place) if same(about, one.account, one.uid, one.data)]
    if held:
        raise Refused(f"an update of this installation is not finished: {held[0]}. First `update-copy accept`, or after a rollback `update-copy undone`")
    for folder, about, _ in copies(place):   # a copy whose making was killed: closed, with the databases in it, and of no use
        if about and about["state"] == "making" and same(about, one.account, one.uid, one.data):
            erase(folder, place)
            say(f"removed: {folder} (its making was interrupted)")
    before = one.versions()
    if before == to:
        raise Refused("the versions of --to stand already: the copy is made before the update")
    bases, paths = sources(one)
    programs = one.programs()
    if len(programs) != len(PLUGINS):
        raise Refused("BB did not say where the files of the bridge and the platform lie")
    for source in bases.values():   # root reads them: a link would bring somebody else's database into the copy
        if not source.is_file() or os.path.realpath(source) != str(source) or source.stat().st_uid != one.uid:
            raise Refused(f"{source} is not a database of this account")
    size = sum(p.stat().st_size for p in bases.values() if p.stat().st_size <= WHOLE_BB or p.name != "bb.db")
    for leave, some in ((["--exclude=cache"], paths), ([], programs)):
        counted = one.runner.run("du", "-sbc", *leave, *["/" + p for p in some], timeout=120)
        try:
            size += int(counted.stdout.strip().splitlines()[-1].split()[0])
        except (IndexError, ValueError):
            raise Refused("the size of the installation could not be counted") from None
    place.mkdir(mode=0o755, exist_ok=True)
    free = shutil.disk_usage(place).free
    if free < 2 * size:
        raise Refused(f"no room for two copies in {place}: {2 * size >> 20} MB needed, {free >> 20} MB free. Nothing was updated")
    checks = one.checks()
    made_at = now()
    folder = place / f"vallis-update-{one.account}-{made_at:%Y%m%dT%H%M%SZ}"
    about = {"format": 1, "kind": "copy", "what": "copy before an update", "installation": one.about(), "from": before, "to": to,
             "made_at": made_at.isoformat(timespec="seconds"), "accepted_at": None, "state": "making", "made_by": "setup.py update-copy"}
    folder.mkdir(mode=0o700)
    try:
        write(folder, about)
        names = [copy_base(source, folder / name) for name, source in bases.items()]
        pack(one, folder / "files.tar", ["--exclude=plugins/*/cache", "--exclude=plugins/*/data.db*"], paths)
        pack(one, folder / "programs.tar", [], programs)
        guard = Path(f"/etc/vallis-guest-guard/{one.uid}.json")
        if guard.is_file():
            shutil.copy(guard, folder / "guard.json")
        about = {**about, "state": "made", "databases": names, "files": {name: digest(folder / name) for name in ("files.tar", "programs.tar")},
                 "checks_before": checks, "rollback": rollback}
        check(folder, about)
        write(folder, about)
        wrong = rollback and one.in_home("write", rollback, {**about, "kind": "rollback"})
        if wrong:
            raise Refused(f"{rollback}: {wrong}")
    except BaseException:
        # made a moment ago by this very call; the description goes last here too
        erase(folder, place) if (folder / ABOUT).exists() else shutil.rmtree(folder)
        raise
    say(f"copy: {folder}")
    return folder


def pending(one, place):
    held = [(folder, about) for folder, about in unfinished(place) if same(about, one.account, one.uid, one.data)]
    if len(held) != 1:
        raise Refused("no unfinished update of this installation" if not held else
                      "several unfinished updates: " + ", ".join(str(folder) for folder, _ in held))
    return held[0]


def remove(one, folder, about, place, say):
    """A copy with its rollback folder; the folder in the home goes first, while the copy still tells about it."""
    if about.get("rollback"):
        wrong = one.in_home("remove", about["rollback"], about)
        if wrong:
            say(f"left as it is: {about['rollback']} ({wrong})")
    erase(folder, place)
    say(f"removed: {folder}")


def dropped(one, since):
    """The checks the acceptance itself says it gave up on purpose after the version `since`; any other lost one is a fault."""
    number = lambda version: [int(part) for part in version.split(".")]
    return {name for name, version in one.dropped.items() if number(since) < number(version)}


def worse(before, after, known, gone=()):
    """What the acceptance says worse than before the update: a red line that is new or says something else, and a check that had
    an answer and has none now — a bridge that keeps silent must not pass for a good one."""
    lines = []
    for check_, state, text in after:
        if state == acceptance.FAIL and [check_, state, text] not in before:
            lines.append((check_, text + "".join(f"\n  before: {old}" for name, was, old in before if name == check_ and was == acceptance.FAIL)))
    count = lambda rows, name, *states: sum(1 for row in rows if row[0] == name and row[1] in states)
    for name in sorted({row[0] for row in before if row[1] in (acceptance.OK, acceptance.FAIL)}):
        if not count(after, name, acceptance.OK, acceptance.FAIL, acceptance.OWNER, acceptance.UNCHECKED):
            if name in gone:
                continue
            lines.append((name, "this check is not in the acceptance any more"))
        elif name not in WAITS and count(after, name, acceptance.UNCHECKED) > count(before, name, acceptance.UNCHECKED):
            lines.append((name, f"{acceptance.UNCHECKED}; before the update it had an answer"))
    return [line for line in lines if line[0] not in known]


def accept(one, known=(), named=None, place=None, say=print):
    """`named`: the versions a person says stand now, when a failed update was mended by a newer one."""
    place = place or PLACE
    folder, about = pending(one, place)
    stands, want = one.versions(), named or about["to"]
    if stands != want:
        raise Refused(f"other versions stand: {brief(stands)}, not {brief(want)}. Nothing was removed. If the update was mended by newer "
                      "versions, name them with --to-bridge and --to-platform")
    if stands == about["from"]:
        raise Refused("the former versions stand: after a rollback it is `update-copy undone`")
    check(folder, about)
    after = one.checks()
    lines = worse([list(row) for row in about["checks_before"]], after, known, dropped(one, about["from"]["platform"]["version"]))
    if lines:
        raise Refused("the acceptance is worse than before the update; nothing was removed:" + "".join(f"\n- {name}: {text}" for name, text in lines)
                      + "\nGo back, or, when a person has read a line and leaves it, repeat with --known <check>")
    # `to` stays as it was: the description in the rollback folder is compared with it
    about = {**about, "state": "accepted", "accepted_at": now().isoformat(timespec="seconds"), "accepted_versions": stands,
             "checks_after": after, "known": sorted(set(known))}
    write(folder, about)
    say(f"accepted: {folder}")
    still = [f"\n- {name}: {text}" for name, state, text in after if state == acceptance.FAIL]
    if still:
        say("still red, as before the update or left by a person:" + "".join(still))
    sweep(one, folder, place, say)


def sweep(one, keep, place, say):
    """The accepted copies of this installation before the present one, and the removals that were interrupted."""
    for folder, about, why in copies(place):
        if folder == keep:
            continue
        if about is None:
            if folder.name.endswith(".removing"):
                say(f"left as it is: {folder} ({why})")
            continue
        if same(about, one.account, one.uid, one.data) and (about["state"] == "accepted" or folder.name.endswith(".removing")):
            try:
                remove(one, folder, about, place, say)
            except (OSError, Refused) as error:
                say(f"left as it is: {folder} ({error})")


def undone(one, place=None, say=print):
    place = place or PLACE
    folder, about = pending(one, place)
    stands = one.versions()
    if stands != about["from"]:
        raise Refused(f"the installation has not gone back: {brief(stands)} stand, not {brief(about['from'])}. Nothing was removed")
    remove(one, folder, about, place, say)


def brief(versions):
    return ", ".join(f"{part} {v['version']} ({v['sha'][:7]})" for part, v in versions.items())


def show(place=None, say=print):
    others = 0
    for folder, about, why in copies(place or PLACE):
        if about is None:
            others += 1
            if os.path.lexists(folder / ABOUT):
                say(f"{folder}: not touched, {why}")
            continue
        size = sum(p.lstat().st_size for p in folder.rglob("*"))
        say(f"{folder}: {about['installation']['account']}, {about['state']}, from {brief(about['from'])} to {brief(about.get('accepted_versions') or about['to'])}, "
            f"{size >> 20} MB")
    say(f"folders that are not such copies, never touched: {others}")


def version(text):
    name, _, sha = text.partition(":")
    if not re.fullmatch(r"\d+\.\d+\.\d+", name) or not SHA.fullmatch(sha):
        raise argparse.ArgumentTypeError("a version and its whole commit are needed: 1.2.3:<40 characters>")
    return {"version": name, "sha": sha}


def main(argv):
    parser = argparse.ArgumentParser(prog="setup.py update-copy", description=__doc__.split("\n\n")[0])
    todo = parser.add_subparsers(dest="action", required=True)
    for name, text in (("make", "before the update"), ("accept", "after it: runs the acceptance, then removes the previous copy"),
                       ("undone", "after a rollback: removes the copy of the failed attempt"), ("list", "what lies there")):
        one = todo.add_parser(name, help=text)
        if name == "list":
            continue
        one.add_argument("--account", required=True, help="the account the installation runs under")
        if name == "make":
            one.add_argument("--data", required=True, help="the data folder of its BB")
            one.add_argument("--workspace", required=True, help="the agent's folder")
            one.add_argument("--bb-url", help="when its BB listens on a port of its own")
            one.add_argument("--project", help="the agent's project in BB")
            one.add_argument("--to-bridge", required=True, type=version, metavar="VERSION:COMMIT")
            one.add_argument("--to-platform", required=True, type=version, metavar="VERSION:COMMIT")
            one.add_argument("--rollback", help="the folder rollback-<version> in the account's home, when one is prepared")
        else:
            one.add_argument("--data", help="needed only when the account has several installations")
        if name == "accept":
            one.add_argument("--known", action="append", default=[], metavar="CHECK", help="a line a person has read and leaves")
            one.add_argument("--to-bridge", type=version, metavar="VERSION:COMMIT", help="both, when a newer version mended the update")
            one.add_argument("--to-platform", type=version, metavar="VERSION:COMMIT")
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise SystemExit("Run as root: the copies are closed to the account.")
    if args.action == "list":
        return show()
    if args.action == "accept" and bool(args.to_bridge) != bool(args.to_platform):
        parser.error("name both versions: --to-bridge and --to-platform")
    try:
        uid = pwd.getpwnam(args.account).pw_uid
    except KeyError:
        raise SystemExit(f"no account {args.account}") from None
    try:
        # for root's own installation setup.py holds the lock already
        with contextlib.nullcontext() if uid == os.getuid() else installation_lock.hold(uid, 60):
            if args.action == "make":
                one = Installation(args.account, args.data, args.workspace, args.bb_url, args.project)
                return make(one, {"bridge": args.to_bridge, "platform": args.to_platform}, args.rollback) and None
            found = [about["installation"] for _, about in unfinished(PLACE)
                     if same(about, args.account, uid, args.data or about["installation"]["data"])]
            if len(found) != 1:
                raise Refused("no unfinished update of this account" if not found else "several installations: name one with --data")
            where = found[0]
            one = Installation(args.account, where["data"], where["workspace"], where.get("url"), where.get("project"))
            if args.action == "undone":
                return undone(one)
            return accept(one, args.known, args.to_bridge and {"bridge": args.to_bridge, "platform": args.to_platform})
    except (Refused, installation_lock.Busy, installation_lock.NotOurs) as error:
        raise SystemExit(f"update-copy: {error}") from None
    except subprocess.TimeoutExpired as error:
        raise SystemExit(f"update-copy {args.action}: the files were not read within {error.timeout:.0f} s") from None
    except (OSError, sqlite3.Error, tarfile.TarError) as error:   # no room, a locked database: a reason, not a traceback
        raise SystemExit(f"update-copy {args.action}: {type(error).__name__}: {error}") from None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
