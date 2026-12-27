"""Files of context-mode on an installation, handled by the installation's own account (С159).

The executor runs as root, these folders belong to the agent's account: every action here is started as that account, so a
link put there by the agent never makes root write elsewhere. Called with one JSON argument, prints one JSON object.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

LIST = "SHA256SUMS"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def differs(package, artifact):
    """Why the package is not the one of the release: its list, every file of the list, nothing besides. None — it is."""
    package = Path(package)
    try:
        if artifact and f"sha256:{digest(package / LIST)}" != artifact:
            return "the list of files is not the one of the release"
        listed = dict(reversed(line.split(maxsplit=1)) for line in (package / LIST).read_text().splitlines() if line.strip())
        listed = {name.strip().lstrip("*"): value for name, value in listed.items()}
        stands = set()
        for folder, folders, files in os.walk(package):
            for name in folders + files:
                path = Path(folder) / name
                if path.is_symlink():
                    return f"a link inside: {path.relative_to(package)}"
            stands.update(str((Path(folder) / name).relative_to(package)) for name in files)
        extra = stands - set(listed) - {LIST}
        if extra:
            return f"not in the list: {sorted(extra)[0]}"
        for name, value in listed.items():
            if name not in stands or digest(package / name) != value:
                return f"changed: {name}"
    except (OSError, ValueError) as error:
        return f"cannot be read: {type(error).__name__}"
    return None


def newest_record(store):
    """Milliseconds of the last record of a hook in any store of the account, or None."""
    last = None
    for base in Path(store).glob("*/context.db"):
        try:
            with sqlite3.connect(f"file:{base}?mode=ro", uri=True, timeout=5) as db:
                value = db.execute("SELECT max(created_at) FROM events").fetchone()[0]
        except sqlite3.Error:
            continue
        last = max(last or 0, value) if value else last
    return last


def copy_store(store, target):
    """The stores with their records; a base is copied by SQLite itself, its journal included."""
    shutil.copytree(store, target, symlinks=True, ignore=lambda _, names: [n for n in names if n.startswith("context.db")])
    for base in Path(store).glob("*/context.db"):
        with sqlite3.connect(f"file:{base}?mode=ro", uri=True, timeout=30) as source, \
                sqlite3.connect(Path(target) / base.parent.name / base.name) as copy:
            source.backup(copy)


def keep(settings, work):
    (work / "settings").mkdir()
    for n, path in enumerate(settings):
        if path.is_file():
            shutil.copy2(path, work / "settings" / str(n))


def act(a):
    package, store, work = Path(a["package"]), Path(a["store"]), Path(a["work"])
    old, before = work / "old", work / "projects"
    settings = [Path(p) for p in a.get("settings", [])]
    action = a["action"]
    if action == "check":
        artifact = f"sha256:{digest(package / LIST)}" if (package / LIST).is_file() else None
        return {"differs": differs(package, a.get("artifact")), "record": newest_record(store), "artifact": artifact}
    if action == "stage":
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, mode=0o700)
        if len({os.stat(p).st_dev for p in (work, package.parent, store.parent)}) > 1:
            return {"error": "the runtime and the records are on different disks: the replacement would not be whole"}
        done = subprocess.run(["npm", "install", "--prefix", str(work / "new"), "--ignore-scripts", "--no-fund", "--no-audit",
                               f"context-mode@{a['version']}"], capture_output=True, text=True, cwd=work)
        if done.returncode:
            return {"later": f"npm install: {(done.stderr or done.stdout).strip()[-160:]}"}
        fresh = work / "new" / "node_modules" / "context-mode"
        wrong = differs(fresh, a["artifact"])
        others = sorted(p.name for p in fresh.parent.iterdir() if p.name not in ("context-mode", ".bin", ".package-lock.json"))
        if wrong or others:
            return {"error": wrong or f"brings other packages: {others[0]}"}
        about = json.loads((fresh / "package.json").read_text())
        return {"version": about.get("version"), "node": (about.get("engines") or {}).get("node")}
    if action == "snapshot":
        if store.is_dir():
            shutil.rmtree(work / "part", ignore_errors=True)
            copy_store(store, work / "part")
            os.rename(work / "part", before)   # half a copy never looks like a snapshot
        keep(settings, work)
        return {"record": newest_record(store)}
    if action == "keep":   # the settings alone, before `setup` without a replacement
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, mode=0o700)
        keep(settings, work)
        return {}
    if action == "settled":   # what the settings became by our hand; a file changed later belongs to somebody else
        (work / "settled").write_text(json.dumps([digest(p) if p.is_file() else None for p in settings]))
        return {}
    if action == "swap":
        os.rename(package, old)
        os.rename(work / "new" / "node_modules" / "context-mode", package)
        return {}
    if action == "back":
        # Any half of the replacement leads here. Repeating it after another stop does no harm.
        if old.is_dir():
            if package.exists():
                shutil.rmtree(work / "failed", ignore_errors=True)
                os.rename(package, work / "failed")
            os.rename(old, package)
        if before.is_dir():
            if store.exists():
                shutil.rmtree(work / "failed-projects", ignore_errors=True)
                os.rename(store, work / "failed-projects")
            os.rename(before, store)
        settled = json.loads((work / "settled").read_text()) if (work / "settled").is_file() else None
        for n, path in enumerate([] if a.get("keep_settings") else settings):
            saved = work / "settings" / str(n)
            if settled and path.is_file() and digest(path) not in (settled[n], saved.is_file() and digest(saved)):
                continue   # changed after the update: a new hook, its permission, a connection stay
            if saved.is_file() and (not path.is_file() or saved.read_bytes() != path.read_bytes()):
                fresh = path.with_name(path.name + ".vallis-new")
                shutil.copy2(saved, fresh)
                os.replace(fresh, path)
        return {}
    if action == "probe":
        # One call of the hook in a folder of its own: the record must be in the base, not only the code 0.
        folder = work / "probe"
        folder.mkdir(exist_ok=True)
        known = {p.name for p in store.iterdir()} if store.is_dir() else set()
        errors = store.parent / "hook-errors.log"
        size = errors.stat().st_size if errors.is_file() else 0
        call = {"session_id": "vallis-update-check", "cwd": str(folder), "hook_event_name": "UserPromptSubmit",
                "prompt": "vallis-update-check", "turn_id": "1"}
        done = subprocess.run([a["node"], str(package / "hook.mjs"), "--agent", a["agent"]], input=json.dumps(call), text=True,
                              capture_output=True, cwd=folder, timeout=60)
        fresh = [p for p in store.iterdir() if p.name not in known] if store.is_dir() else []
        own = [p for p in fresh if _has_check(p)]
        for path in own:
            shutil.rmtree(path, ignore_errors=True)
        if done.returncode or not own:
            return {"error": f"the hook left no record (code {done.returncode})"}
        if errors.is_file() and errors.stat().st_size > size:
            return {"error": "the hook wrote an error"}
        return {}
    if action == "sessions":
        return sessions(package / "server.mjs")
    if action == "clean":
        shutil.rmtree(work, ignore_errors=True)
        return {}
    return {"error": f"unknown action {action}"}


def sessions(server):
    """Threads of BB whose open session runs the program's MCP server; `other` — such processes without a thread."""
    threads, other = set(), 0
    for folder in Path("/proc").glob("[0-9]*"):
        try:
            if os.fsencode(server) not in (folder / "cmdline").read_bytes().split(b"\0"):
                continue
            pid, found = folder.name, None
            while pid not in ("0", "1") and not found:
                try:
                    own = (Path("/proc") / pid / "environ").read_bytes().split(b"\0")
                except PermissionError:
                    break   # another account's process: the session ends below it
                found = next((v[13:].decode() for v in own if v.startswith(b"BB_THREAD_ID=")), None)
                pid = (Path("/proc") / pid / "stat").read_text().rsplit(")", 1)[1].split()[1]
        except (OSError, IndexError):
            continue   # it has just ended
        if found:
            threads.add(found)
        else:
            other += 1
    return {"threads": sorted(threads), "other": other}


def _has_check(folder):
    """The store the probe itself made: its only session is the probe's."""
    try:
        with sqlite3.connect(f"file:{Path(folder) / 'context.db'}?mode=ro", uri=True, timeout=5) as db:
            return [r[0] for r in db.execute("SELECT DISTINCT session_id FROM events")] == ["vallis-update-check"]
    except sqlite3.Error:
        return False


if __name__ == "__main__":
    try:
        print(json.dumps(act(json.loads(sys.argv[1]))))
    except Exception as error:   # the executor decides; a trace would only hide the reason
        print(json.dumps({"error": f"{type(error).__name__}: {str(error)[:160]}"}))
