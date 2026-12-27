"""The executor changes one line of the list by itself: context-mode (С159).

What may be changed without a person is the constant below, not a field of the release: another line in a signed release
changes nothing until this code does. The installation must be in the mode `auto` (its profile; `observe` by default).

One attempt: get the package aside and compare it with the release → hold new turns in BB's own line (the overall limit 0)
→ no turn is running → snapshot (program, records, settings) → replace by renaming → check → reload the idle sessions →
give the limit back. Every step is in a journal written before it: after a break the next start brings the installation to
the previous version whole, or finishes the new one. The snapshot stays until the new version made its first record.
"""
import json
import os
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SELF_APPLY = ("context-mode",)

NAME = "context-mode"
PYTHON = ("/usr/bin/python3", "-I")   # not the first one on the account's PATH
EVENTS = ("sessionStart", "userPromptSubmit", "preToolUse", "postToolUse")
HOOK = '"{node}" "{package}/hook.mjs" --agent codex'
RIVAL = "context-mode-rollout"   # the plugin of BB that installs context-mode by itself, straight from npm
SILENT_MS = 30 * 60_000
QUIET_WAIT, STEP = 90, 3
FILES = (Path(__file__).parent / "context_files.py").read_text(encoding="utf-8")
# Codex names its hooks and whether they are allowed; nothing is written.
HOOKS_LIST = r"""
import json,subprocess,sys
p=subprocess.Popen(["codex","app-server"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,bufsize=1)
def req(i,m,a):
    p.stdin.write(json.dumps({"jsonrpc":"2.0","id":i,"method":m,"params":a})+"\n"); p.stdin.flush()
    for line in p.stdout:
        try: r=json.loads(line)
        except ValueError: continue
        if r.get("id")==i: return r["result"]
    sys.exit(3)
req(1,"initialize",{"clientInfo":{"name":"vallis-updates","version":"1"}})
p.stdin.write('{"jsonrpc":"2.0","method":"initialized"}\n'); p.stdin.flush()
keep=("eventName","command","trustStatus","enabled","sourcePath")
print(json.dumps([{k:h.get(k) for k in keep} for d in req(2,"hooks/list",{"cwds":sys.argv[1:]})["data"] for h in d.get("hooks",[])]))
p.kill()
"""


ANSWER = {"error": str, "later": str, "record": int, "differs": str, "artifact": str, "version": str, "node": str,
          "threads": list, "other": int}


class Failed(Exception):
    pass


class Installation:
    """One installation as this module sees it: files by its account, BB by its CLI."""

    def __init__(self, profile, runner):
        self.profile, self.runner = profile, runner
        modules = runner.runtime / "node" / "lib" / "node_modules"
        self.package, self.node = modules / NAME, runner.runtime / "node" / "bin" / "node"
        self.store = runner.home / ".context-mode" / "projects"
        self.work = runner.runtime / ".vallis-context-mode"
        self.settings = [runner.home / part for part in (".codex/config.toml", ".codex/hooks.json", ".claude/settings.json",
                                                         ".claude.json")]
        self.agents = [a for a, program in (("codex", "codex"), ("claude-code", "claude")) if runner.which(program)]

    def files(self, action, **more):
        if action == "check" and not self.package.is_dir():
            raise Failed(f"not in {self.package.parent}")   # installed elsewhere: left to whoever put it there
        request = {"action": action, "package": str(self.package), "store": str(self.store), "work": str(self.work),
                   "settings": [str(p) for p in self.settings], "node": str(self.node), **more}
        done = self.runner.run(*PYTHON, "-c", FILES, json.dumps(request), timeout=600)
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            raise Failed(f"{action}: {(done.stderr or 'no answer').strip()[-160:]}") from None
        if not isinstance(answer, dict):
            raise Failed(f"{action}: not an answer")
        for key, kind in ANSWER.items():   # the account's process answers: only what is expected goes on
            if answer.get(key) is not None and (not isinstance(answer[key], kind) or isinstance(answer[key], bool)):
                raise Failed(f"{action}: {key} is not {kind.__name__}")
        if answer.get("error"):
            raise Failed(f"{action}: {answer['error'][:200]}")
        return answer

    def version(self):
        return self.runner.run(str(self.node), str(self.package / "cli.mjs"), "--version").stdout.strip() or None

    def setup(self):
        done = self.runner.run(str(self.node), str(self.package / "cli.mjs"), "setup", "--yes", "--no-input", "--agents",
                               ",".join(self.agents), "--json", timeout=300)
        try:
            bad = [a["id"] for a in json.loads(done.stdout)["agents"] if a.get("status") != "PASS"]
        except (ValueError, KeyError, TypeError):
            bad = ["no answer"]
        if done.returncode or bad:
            raise Failed(f"setup: {', '.join(bad) or done.returncode}")

    def hooks(self):
        """{"state": trusted | waiting | off | altered | absent | unknown, "others": the hooks of others that wait,
        "allowed": the hooks of others that run — the guard of the guest conversations is one of them}."""
        if "codex" not in self.agents:
            return {"state": "trusted", "others": [], "allowed": []}
        done = self.runner.run(*PYTHON, "-c", HOOKS_LIST, self.profile.get("workspace") or str(self.runner.home))
        try:
            listed = [{k: h[k] if k == "enabled" else str(h[k] or "") for k in ("eventName", "command", "trustStatus", "enabled", "sourcePath")}
                      for h in json.loads(done.stdout)]
        except (ValueError, TypeError, KeyError):
            return {"state": "unknown", "others": [], "allowed": []}
        right = HOOK.format(node=os.path.realpath(self.node), package=os.path.realpath(self.package))   # as it writes them
        allowed = lambda h: h["trustStatus"] in ("trusted", "managed")
        own = [h for h in listed if h["command"] == right]
        # A command that only resembles ours is somebody else's: it is named, never allowed.
        others = [h for h in listed if h["command"] != right and not allowed(h)]
        altered = [h for h in others if "context-mode" in (h["command"] or "")]
        missing = set(EVENTS) - {h["eventName"] for h in own}
        off = [h for h in own if h["enabled"] is False]   # switched off by a person: `setup` would switch it on
        waiting = [h for h in own if not allowed(h)]
        state = "altered" if altered else "absent" if missing else "off" if off else "waiting" if waiting else "trusted"
        return {"state": state, "others": sorted({f"{h['eventName']}: {_file(h['command'])}" for h in others if h not in altered}),
                "allowed": sorted([h["eventName"], h["command"], h["sourcePath"]] for h in listed
                                  if h["command"] != right and allowed(h) and h["enabled"] is not False)}

    # BB

    def threads(self):
        listed = self.runner.bb("thread", "list", "--include-hidden", "--include-archived", "--limit", "5000")
        if not isinstance(listed, list):
            raise Failed("the list of threads is not a list")
        return listed

    def running(self):
        """Turns that run now. A turn held by the limit waits in the line of an idle or a not yet started thread."""
        return [t["id"] for t in self.threads() if t.get("status") not in ("idle", "error")
                and not (t.get("status") == "pending" and t.get("queuedWork") == "waiting")]

    def rival(self):
        """Another updater of the same program lives in this BB: two would undo each other's work."""
        listed = self.runner.bb("plugin", "list")
        listed = listed if isinstance(listed, list) else listed.get("plugins", [])
        return any(p.get("id") == RIVAL and p.get("enabled") is not False for p in listed)

    def limit(self):
        return self.runner.bb("concurrency-limit", "status")["globalLimit"]

    def set_limit(self, value):
        self.runner.bb("concurrency-limit", "global", "unlimited" if value is None else str(value))
        if self.limit() != value:
            raise RuntimeError("the limit did not change")


def _file(command):
    names = re.findall(r"[^\s\"']+\.(?:py|mjs|js|sh|ts)\b", command or "")
    return Path(names[-1]).name if names else "a command"


def observe(place, wanted, last_turn):
    """What the center shows about the line: the files, the hooks, the last record, and whether it is silent under turns."""
    release = wanted if wanted and wanted.get("version") == place.version() else {}
    seen = place.files("check", artifact=release.get("artifact"))
    hooks = place.hooks()
    record = seen["record"]
    silent = bool(hooks["state"] != "off" and last_turn and last_turn - (record or 0) > SILENT_MS)
    return {"allowed": hooks["allowed"], "files": "altered" if seen["differs"] else "match" if release.get("artifact") else "own-list",
            "hooks": hooks["state"], "others": hooks["others"], "artifact": seen["artifact"], "record": record, "turn": last_turn,
            "silent": silent}


def last_turn(place, now):
    """When an agent last finished or began something here (ms), from BB; a thread that runs now counts as of now."""
    times = [int(now * 1000) if t.get("status") == "active" else t.get("statusChangedAt") or 0 for t in place.threads()
             if t.get("providerId") in ("codex", "claude-code")]
    return max(times, default=0)


def reasons(row, seen, now, state):
    """Reasons to tell the owner. The key is what is not repeated; the text is for a person."""
    found = {}
    if row.get("state") == "behind":
        since = state.setdefault("behind", int(now))
        if now - since > 86400:
            found["behind"] = f"context-mode отстаёт больше суток, в выпуске {row.get('release')}"
    else:
        state.pop("behind", None)
    if row.get("state") == "absent":
        found["absent"] = "context-mode не установлен"
    if seen:
        words = {"waiting": "хуки context-mode ждут разрешения", "altered": "хук context-mode изменён, сам не принят",
                 "absent": "хуки context-mode не стоят или записаны иначе, сам не правлю", "unknown": "не удалось прочитать хуки Codex"}
        if seen["files"] == "altered":
            found["files"] = "файлы context-mode не совпадают с выпуском, хуки не принимаются"
        if seen["hooks"] in words:
            found["hooks-" + seen["hooks"]] = words[seen["hooks"]]
        for other in seen["others"]:
            found["other-" + other] = "новый или изменённый хук ждёт разрешения"
        if seen["silent"]:
            found["silent"] = "ходы идут, а context-mode ничего не записывает"
    return found


def tell(found, state, send, now):
    """Each reason once; it is told again only if it went away and came back. Kept as told only when the message left."""
    told = state.setdefault("told", {})
    for key in [k for k in told if k not in found]:
        del told[key]
    fresh = [k for k in found if k not in told]
    if fresh and send("\n".join(dict.fromkeys(found[k] for k in fresh))):
        told.update({k: int(now) for k in fresh})
    return fresh


def in_window(profile, now):
    try:
        begin, end = profile.get("window", "03:00-05:00").split("-")
        clock = datetime.fromtimestamp(now, ZoneInfo(profile.get("timezone") or "UTC")).strftime("%H:%M")
    except (ValueError, KeyError):
        return False
    return begin <= clock < end if begin <= end else clock >= begin or clock < end


def why_not(name, profile, row, wanted, ready, now, state):
    """The reason to leave the line as it stands, or None."""
    if name not in SELF_APPLY:
        return "not in the list of what changes itself"
    if profile["mode"] != "auto":
        return "switched off"
    if row.get("state") != "behind":
        return "nothing to do"
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(wanted.get("version"))) or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(wanted.get("artifact"))):
        return "the release does not name the files"
    if wanted["version"] in state.get("failed", {}):
        return "this version failed here"
    if not ready:
        return "not ready"
    return None if in_window(profile, now) else "outside the window"


class Journal:
    """What is being done, on disk before it is done (root's folder)."""

    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def write(self, **data):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fresh = self.path.with_suffix(".new")
        with open(fresh, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(fresh, self.path)
        folder = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    def clear(self):
        self.path.unlink(missing_ok=True)


def quiet(place, wait=QUIET_WAIT, sleep=time.sleep):
    """No turn runs: looked at until it is so, for a while."""
    for _ in range(max(1, wait // STEP)):
        if not place.running():
            return True
        sleep(STEP)
    return False


def allow(place, allowed):
    """Our hooks are allowed by the package's own `setup`; the hooks of others that ran before must run after. Codex keeps
    the permission by the place in the list: a hook that moved is silently not run."""
    state = place.hooks()["state"]
    if state not in ("trusted", "waiting"):
        raise Failed(f"the hooks are {state}: setup would rewrite the list")
    place.setup()
    hooks = place.hooks()
    if hooks["state"] != "trusted":
        raise Failed(f"the hooks are {hooks['state']}")
    if lost(allowed, hooks):
        raise Failed("a hook of somebody else stopped being allowed")


def lost(allowed, hooks):
    """Those of `allowed` that do not run now. The same command may stand in several files, and in one file twice."""
    return [list(h) for h in (_bag(allowed) - _bag(hooks["allowed"])).elements()]


def _bag(hooks):
    return Counter(tuple(h) for h in hooks)


def bring_back(place, entry, state):
    """Files from the snapshot, then the hooks of others: those that ran before the update and those allowed since then."""
    now = place.hooks()
    added = _bag(now["allowed"]) - _bag(entry["allowed"])
    due = [list(h) for h in (_bag(now["allowed"]) | _bag(entry["allowed"])).elements()]
    # After a break it is not known whose hand changed the settings last. They go back at once only when nobody else could
    # have touched them; otherwise only if the hooks are out of order without that, and never over a newly allowed one.
    ours = entry.get("alone") and not added
    place.files("back", keep_settings=not ours)
    hooks = place.hooks()
    known = "unknown" not in (now["state"], hooks["state"])   # Codex did not answer: whether a new one came is not known
    if known and not ours and not added and (lost(due, hooks) or hooks["state"] not in ("trusted", "waiting", "off")):
        place.files("back")
        hooks = place.hooks()
    state["lost"] = lost(due, hooks)


def verify(place, version, artifact, allowed):
    stands = place.version()
    if stands != version:
        raise Failed(f"the version is {stands}")
    if place.files("check", artifact=artifact)["differs"]:
        raise Failed("the files differ from the release")   # before setup: setup allows the hooks of what stands
    allow(place, allowed)
    for agent in place.agents:
        place.files("probe", agent=agent)


def reload_sessions(place):
    """An open session keeps the old program, which cannot read the new records. New turns are held, so none is cut."""
    for thread in [t for t in place.files("sessions")["threads"] if re.fullmatch(r"thr_[a-z0-9]+", str(t))]:
        place.runner.bb("thread", "stop", thread)


def attempt(place, wanted, fact, journal, state, now, allowed, sleep=time.sleep):
    """→ (outcome, note): applied, deferred or failed. After `failed` the previous version stands."""
    version, artifact = wanted["version"], wanted["artifact"]
    try:
        fresh = place.files("stage", version=version, artifact=artifact)
        if fresh.get("later"):   # the registry did not answer: the version itself is not to blame
            place.files("clean")
            return "deferred", fresh["later"]
        if fresh["version"] != version:
            raise Failed(f"the package calls itself {fresh['version']}")
        node = place.runner.run(str(place.node), "--version").stdout.strip()
        if not node_fits(node, fresh.get("node")):
            raise Failed(f"needs Node {fresh['node']}, here is {node}")
    except Failed as error:
        place.files("clean")
        state.setdefault("failed", {})[version] = str(error)
        return "failed", str(error)
    before = place.limit()
    if before == 0 or place.running():
        place.files("clean")
        return "deferred", "turns are running" if before != 0 else "new turns are held by someone else"
    about = {"limit": before, "version": version, "previous": fact, "at": int(now), "allowed": allowed}
    journal.write(phase="held", **about)
    place.set_limit(0)
    if not quiet(place, sleep=sleep):
        give_back(place, journal, before)
        return "deferred", "turns are running"
    try:
        record = place.files("snapshot")["record"]
        if place.running() or place.files("check")["record"] != record:   # once more, right before the replacement
            give_back(place, journal, before)
            return "deferred", "a turn went on during the snapshot"
        journal.write(phase="replacing", **about)
        place.files("swap")
        verify(place, version, artifact, allowed)
        place.files("settled")
        reload_sessions(place)
    except Exception as error:   # whatever it is, the previous version stands afterwards
        state.setdefault("failed", {})[version] = str(error)
        go_back(place, journal, {**journal.read(), "alone": True}, state)   # the pause and the lock are still ours
        return "failed", str(error)
    about["at"] = time.time()   # not rounded down: a record of the same second is still an old one
    journal.write(phase="new", **about)
    place.set_limit(before)
    journal.write(phase="watching", **about)
    return "applied", f"{fact} → {version}"


def give_back(place, journal, limit):
    place.files("clean")
    place.set_limit(limit)
    journal.clear()


def go_back(place, journal, entry, state):
    """The previous version whole: program, records, settings. Records made after the snapshot are gone; a settings file
    somebody changed after the update stays as it is."""
    if entry["phase"] == "watching":
        entry = {**entry, "limit": place.limit(), "alone": True}   # what changed since then is seen by its print (settled)
        if entry["limit"] == 0:
            raise RuntimeError("new turns are held by someone else")
        journal.write(**{**entry, "phase": "held-again"})
        place.set_limit(0)
        if not quiet(place):
            place.set_limit(entry["limit"])
            journal.write(**{**entry, "phase": "watching"})
            return False
    journal.write(**{**{k: v for k, v in entry.items() if k != "alone"}, "phase": "replacing"})   # a break ends that
    bring_back(place, entry, state)
    if place.version() != entry["previous"]:
        raise RuntimeError("the previous version did not come back")
    reload_sessions(place)
    give_back(place, journal, entry["limit"])
    return True


def recover(place, journal, state):
    """After a break: one of two whole states. Called before anything else; without a journal does nothing."""
    entry = journal.read()
    if not entry or entry["phase"] == "watching":
        return None
    if entry["phase"] == "held":
        give_back(place, journal, entry["limit"])
        return "nothing was replaced"
    if entry["phase"] == "hooks":
        restore_settings(place, journal, entry, state)
        return "the settings are back"
    if entry["phase"] == "new":
        place.set_limit(entry["limit"])
        journal.write(**{**entry, "phase": "watching"})
        return "the new version was complete"
    if entry["phase"] == "held-again":
        place.set_limit(entry["limit"])
        journal.write(**{**entry, "phase": "watching"})
        return "the new version stays, the return begins anew"
    state.setdefault("failed", {})[entry["version"]] = "interrupted"
    go_back(place, journal, entry, state)
    return "the previous version is back"


def allow_again(place, journal, allowed, state):
    """The permission of our exact hooks was taken away: given again, with the settings kept in case others are touched."""
    place.files("keep")
    journal.write(phase="hooks", allowed=allowed)
    try:
        allow(place, allowed)
    except Exception:
        restore_settings(place, journal, {"allowed": allowed, "alone": True}, state)
        raise
    place.files("clean")
    journal.clear()


def restore_settings(place, journal, entry, state):
    bring_back(place, entry, state)
    place.files("clean")
    journal.clear()


def watch(place, journal, seen, state):
    """The snapshot is kept until the first record of the new version; silence under turns brings the old one back."""
    entry = journal.read()
    if not entry or entry["phase"] != "watching":
        return None
    if seen["record"] and seen["record"] > entry["at"] * 1000:
        place.files("clean")
        journal.clear()
        return "works"
    if seen["turn"] <= entry["at"] * 1000:
        seen["silent"] = False   # no turn since the replacement: nothing could have been written
    if seen["silent"]:
        state.setdefault("failed", {})[entry["version"]] = "no records under turns"
        return "returned" if go_back(place, journal, entry, state) else None
    return None


def node_fits(node, wanted):
    if not wanted:
        return True
    need = re.fullmatch(r">=\s*(\d+)\.(\d+)\.(\d+)", wanted.strip())
    have = re.match(r"v?(\d+)\.(\d+)\.(\d+)", node or "")
    return bool(need and have) and tuple(map(int, have.groups())) >= tuple(map(int, need.groups()))


def step(place, row, wanted, ready, now, state, journal, send=None, sleep=time.sleep):
    """The line in one pass: finish what was broken off, look, change if allowed, tell once. → (seen, attempt)."""
    done, seen, note, returned = None, None, None, False
    state["failed"] = {v: why for v, why in state.get("failed", {}).items() if v == (wanted or {}).get("version")}
    try:
        note = recover(place, journal, state)
        entry = journal.read()
        if row.get("state") != "absent":
            try:
                seen = observe(place, wanted, last_turn(place, now))
            except Exception as error:
                note = note or f"not looked at: {error}"[:200]   # nothing was being changed: the report says it
        if state.get("lost") and seen and not lost(state["lost"], seen):
            state["lost"] = []   # they run again
        if seen and entry and entry["phase"] == "watching":
            note = watch(place, journal, seen, state) or note
        elif seen and not entry:
            if seen["hooks"] in ("trusted", "waiting") and why_not(NAME, place.profile, row, wanted, ready, now, state) is None:
                done = ("deferred", f"{RIVAL} updates it here") if place.rival() else \
                    attempt(place, wanted, row["fact"], journal, state, now, seen["allowed"], sleep=sleep)
            elif seen["hooks"] == "waiting" and seen["files"] == "match" and place.profile["mode"] == "auto" \
                    and not place.running():
                allow_again(place, journal, seen["allowed"], state)   # our own exact hooks, the files of the release
                seen = observe(place, wanted, last_turn(place, now))
                returned = seen["hooks"] == "trusted"
    except Exception as error:   # one installation never stops the pass of the others
        done = ("failed", f"{type(error).__name__}: {error}"[:200])
    found = reasons(row, seen, now, state)
    if returned:
        found["hooks-waiting"] = "доверие к хукам context-mode снималось, возвращено"
    if state.get("lost"):
        found["lost"] = "после возврата context-mode чужой хук перестал быть разрешён, проверьте защиту разговоров"
    for version in state["failed"]:
        found["failed-" + version] = f"context-mode {version} не встал, работает прежний"
    if done and done[0] == "failed" and not any(k.startswith("failed-") for k in found):
        found["step"] = "обновление context-mode остановилось, причина в отчёте"
    tell(found, state, send or (lambda text: False), now)
    seen = {k: v for k, v in (seen or {}).items() if k != "allowed"}
    outcome = {"component": NAME, "outcome": done[0], "note": done[1]} if done else \
        {"component": NAME, "outcome": "note" if "hooks" in seen else "unseen", "note": note} if note else None
    return {**seen, **({"failed": state["failed"]} if state["failed"] else {}), "alerts": list(found.values())}, outcome
