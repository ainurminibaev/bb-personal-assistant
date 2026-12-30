"""Plugins of ours that only carry skills follow their tag by themselves (С171).

Which lines: a plugin of the list from the repositories below that is nothing but skills by what is inside it (skill_files.py):
no code that does anything, no settings, records, schedules or secrets of its own. The version that stands and the one that
comes are both looked at. The bridge, the platform, the guard and other people's plugins never pass and wait for a person.

One attempt: the newest tag of the list's range → the first installation, then the others (the profile's `skills`) → its files
aside, looked at → no turn is running → `bb plugin update` → the commit, the state and every skill open → otherwise the version
that stood. The journal is written before the change: after a break the next pass finishes or brings back. This is apart from the
mode `auto`, which is about context-mode only.
"""
import json
import os
import re
import stat
import time
from collections import namedtuple
from pathlib import Path

from . import apply, skill_files

OURS = "https://github.com/ainurminibaev/"
# One repository under two names: a rename on GitHub keeps the former address working, and what is installed from either is the
# same line. No new repository may take the former name: GitHub's redirect would be lost, and the installed ones with it. BB changes the address of an installed plugin only by a removal, which deletes what it keeps, so nobody does it.
RENAMED = {OURS + "vallis-agents-platform.git": OURS + "bb-personal-assistant.git"}
TURNS = ("first", "next", "off")   # the profile's `skills`; `next` when the field is absent
WAIT = 12 * 3600   # the others take a version that long after it was seen, or as soon as it works on this server
CODE = Path(skill_files.__file__).read_text(encoding="utf-8")

Source = namedtuple("Source", "url prefix range folder")


def one_name(text):
    """An address or a whole `git:…@…` source with the former name of a renamed repository, for comparing only."""
    text = str(text or "")
    url = re.match(r"(?:git:)?([^@\s]+)", text)
    return text.replace(url[1], RENAMED[url[1]], 1) if url and url[1] in RENAMED else text


def source(text, prefix="", folder=""):
    """`git:<url>@semver:<prefix>:<range>` in parts; None for a folder, a builtin and anything else."""
    parts = re.fullmatch(r"git:(https://[^@\s]+)@(?:semver:)?(.+)", str(text or ""))
    if not parts:
        return None
    own, _, span = parts[2].rpartition(":")
    return Source(parts[1], own or prefix or "", span, folder or "")


def standing(plugin):
    """The source BB has for an installed plugin; the folder comes from where its files are."""
    place = re.search(r"/[0-9a-f]{40}(?:/(.+))?$", str(plugin.get("rootDir") or ""))
    found = source(plugin.get("source"))
    return found and found._replace(folder=(place[1] or "") if place else None)


def of_tool(tool):
    return source(tool.get("source"), tool.get("tag_prefix"), tool.get("subdirectory"))


def _numbers(version):
    return tuple(int(n) for n in version.split("."))


def lower(version, than):
    try:
        return _numbers(version) < _numbers(than)
    except ValueError:
        return True


def bounds(span):
    """(lowest, first not allowed) of a range; None for a form this code does not read."""
    caret = re.fullmatch(r"\^(\d+\.\d+\.\d+)(-[\w.]+)?", span)
    if caret:
        major, minor, patch = low = _numbers(caret[1])
        return low, (major + 1, 0, 0) if major else (0, minor + 1, 0) if minor else (0, 0, patch + 1)
    between = re.fullmatch(r">=\s*(\d+\.\d+\.\d+)(-[\w.]+)?\s+<\s*(\d+\.\d+\.\d+)", span)
    return (_numbers(between[1]), _numbers(between[3])) if between else None


def difference(tool, plugin):
    """Why the plugin does not follow the line of the list, or None. A higher start of the range is no difference: what can
    come is decided by its end. A plugin put from a folder or built into BB is not compared."""
    want, have = of_tool(tool), standing(plugin)
    if not want or not have:
        return None
    if one_name(have.url) != one_name(want.url):
        return "источник — другой репозиторий"
    if have.folder is not None and have.folder != want.folder:
        return "источник — другая папка репозитория"
    if have.prefix != want.prefix:
        return f"следует за метками {have.prefix}v*, в списке {want.prefix}v*"
    ends = [(bounds(s.range) or (None, s.range))[1] for s in (have, want)]
    return None if ends[0] == ends[1] else f"диапазон {have.range}, в списке {want.range}"


def same_line(tool, plugin):
    """Only the range may differ: `bb plugin update --range` can change nothing else."""
    want, have = of_tool(tool), standing(plugin)
    return bool(want and have) and (one_name(want.url), want.prefix, want.folder) == (one_name(have.url), have.prefix, have.folder)


def _small(path, most=262_144):
    """A small ordinary file. The path and the file are the account's, the reader may be root for a whole server: a pipe or
    a link put in its place is refused at once instead of being waited for."""
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with open(handle, "rb") as stream:
        about = os.fstat(handle)
        if not stat.S_ISREG(about.st_mode) or about.st_size > most:
            raise ValueError("not a small file")
        return stream.read(most)


def _release(plugin):
    """(commit, version of the repository) of an installed plugin; the version is for a person's eyes only."""
    place = re.match(r"(.+/([0-9a-f]{40}))(?:/|$)", str(plugin.get("rootDir") or ""))
    if not place:
        return None, None
    try:
        said = str(json.loads(_small(Path(place[1]) / "package.json"))["version"])
    except (OSError, ValueError, KeyError, TypeError):
        said = ""
    return place[2], said if re.fullmatch(r"[\w.+-]{1,40}", said) else place[2][:12]


def apart(name, tool, plugins):
    """A plugin that goes out with another one's releases (`release_of`) and stands from a different release, or None.
    One put from a folder is not compared: it has no release."""
    lead = tool.get("release_of")
    ours, other = plugins.get(tool.get("plugin_id", name)), plugins.get(lead)
    if not lead or not ours or not other:
        return None
    (mine, version), (its, main) = _release(ours), _release(other)
    if not mine or not its or mine == its:
        return None
    return f"{name} из выпуска {version}, {lead} — {main}: они выходят вместе"


def install_args(line, span=None):
    """The words of `bb plugin install` for a source; BB takes no --tag-prefix together with an explicit semver:."""
    prefix = f"{line.prefix}:" if line.prefix else ""
    return ["plugin", "install", f"git:{line.url}@semver:{prefix}{span or line.range}",
            *(["--subdirectory", line.folder] if line.folder else []), "--yes"]


class Failed(Exception):
    pass


class Unreachable(Exception):
    """The repository did not answer: nothing was touched, the next pass looks again."""


class Place:
    """One installation for one plugin: BB by its CLI, files by its account."""

    pause = 5

    def __init__(self, profile, runner, plugin_id):
        self.profile, self.runner, self.id = profile, runner, plugin_id

    def plugins(self):
        listed = self.runner.bb("plugin", "list")
        listed = listed if isinstance(listed, list) else listed["plugins"]
        return {p["id"]: p for p in listed}

    def look(self, **asked):
        done = self.runner.run(*apply.PYTHON, "-c", CODE, json.dumps(asked), timeout=120)
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            raise Failed("the files were not read") from None
        if not isinstance(answer, dict) or not all(isinstance(n, str) for n in answer.get("skills") or []):
            raise Failed("not an answer")
        return answer

    def keeps(self):
        return self.look(data=str(self.profile["dataDir"]), id=self.id)["keeps"]

    def git(self, *args, timeout=120):
        done = self.runner.run("/usr/bin/env", "GIT_TERMINAL_PROMPT=0", "git", "-c", "core.hooksPath=/dev/null", *args,
                               timeout=timeout)
        if done.returncode:
            raise Unreachable(f"the repository did not answer: {args[0]}")
        return done.stdout

    def newest(self, line):
        """The highest released version of the list's range that has a tag, or None."""
        span = bounds(line.range)
        found = re.findall(re.escape("refs/tags/" + line.prefix) + r"v(\d+\.\d+\.\d+)$",
                           self.git("ls-remote", "--tags", line.url, f"refs/tags/{line.prefix}v*"), re.M)
        fit = [v for v in found if span and span[0] <= _numbers(v) < span[1]]
        return max(fit, key=_numbers, default=None)

    def aside(self, line, version):
        """(commit, why it is more than skills, names) of a tag; its files are looked at in a folder of the account."""
        folder = self.runner.run("/usr/bin/mktemp", "-d", "/tmp/vallis-skills.XXXXXXXX").stdout.strip()
        if not re.fullmatch(r"/tmp/vallis-skills\.\w{8}", folder):
            raise Failed("no folder for the files")
        try:
            # The tag by its full name: a branch may be called the same, and BB installs the tag.
            self.git("init", "-q", folder + "/tag")
            self.git("-C", folder + "/tag", "fetch", "-q", "--depth", "1", line.url, f"refs/tags/{line.prefix}v{version}", timeout=300)
            commit = self.git("-C", folder + "/tag", "rev-parse", "FETCH_HEAD^{commit}").strip()
            if not re.fullmatch(r"[0-9a-f]{40}", commit):
                raise Failed("the commit of the tag is not known")
            self.git("-C", folder + "/tag", "checkout", "-q", "--detach", commit)
            seen = self.look(folder=f"{folder}/tag/{line.folder}".rstrip("/"), built=False)
        finally:
            self.runner.run("/usr/bin/rm", "-rf", "--", folder)
        return commit, seen["more"], seen["skills"]

    def bb(self, *args):
        """A command that changes: longer than a question, and its answer is not relied on, what stands is looked at."""
        return self.runner.run(*self.runner.command(), *args, timeout=300)

    def verify(self, version, commit=None, names=(), others=None, tries=6):
        """BB may still be starting the plugin: looked at for half a minute."""
        for left in reversed(range(tries)):
            try:
                return self._verify(version, commit, names, others)
            except Exception:
                if not left:
                    raise
            time.sleep(self.pause)

    def _verify(self, version, commit, names, others):
        plugins = self.plugins()
        plugin = plugins.pop(self.id, None)
        if not plugin or plugin.get("version") != version or (commit and f"/{commit}" not in str(plugin.get("rootDir"))):
            raise Failed(f"{plugin.get('version') if plugin else 'nothing'} stands")
        if plugin.get("enabled") is False or plugin.get("status", "running") != "running":
            raise Failed("the plugin does not run")
        if others is not None and summary(plugins) != others:
            raise Failed("another plugin changed")
        listed = self.runner.bb("skill", "list")
        listed = listed if isinstance(listed, list) else listed["skills"]
        mine = {s["name"]: s["id"] for s in listed if s.get("pluginId") == self.id}
        for name in names:
            if name not in mine or not str(self.runner.bb("skill", "show", mine[name]).get("content") or "").strip():
                raise Failed(f"the skill {name} does not open")


def summary(plugins):
    return sorted([p["id"], str(p.get("version")), str(p.get("source")), p.get("enabled") is not False] for p in plugins.values())


def change(place, line, version, commit, names, journal):
    """The version by BB's own update; what stood comes back when it does not work. → None or why it failed."""
    plugins = place.plugins()
    now = plugins.pop(place.id)
    entry = {"phase": "changing", "id": place.id, "line": list(line), "previous": now["version"], "version": version,
             "commit": commit, "names": names, "others": summary(plugins)}
    journal.write(**entry)
    place.bb("plugin", "update", place.id, "--range", line.range, "--yes")
    try:
        place.verify(version, commit, names, entry["others"])
    except Exception as error:
        go_back(place, entry, journal)
        return str(error)[:200]
    journal.clear()
    return None


def go_back(place, entry, journal):
    """The previous version. BB does not lower a version by itself, so the plugin is put anew: it keeps nothing of its own,
    which was looked at before the change and is looked at again here."""
    journal.write(**{**entry, "phase": "returning"})
    line = Source(*entry["line"])
    stands = place.plugins().get(place.id)
    if stands and stands.get("version") != entry["previous"]:
        kept = place.keeps()
        if kept:
            raise Failed(f"{place.id} now keeps {kept}: left as it is")
        place.bb("plugin", "remove", place.id)
        stands = place.plugins().get(place.id)
    if not stands:
        place.bb(*install_args(line, entry["previous"]))
    place.verify(entry["previous"])
    journal.clear()


def recover(place, journal):
    """After a break: the new version when it is whole, otherwise the previous one. → None, or why the new one failed."""
    entry = journal.read()
    if entry["phase"] == "changing":
        try:
            place.verify(entry["version"], entry["commit"], entry["names"], entry["others"])
            journal.clear()
            return None
        except Exception:
            pass
    go_back(place, entry, journal)
    return "interrupted"


def why_wait(profile, name, version, shared, now):
    """The first installation takes a version at once; the others when it works on this server or after WAIT."""
    seen = shared.setdefault("seen", {}).setdefault(name, {}).setdefault(version, int(now))
    if profile.get("skills") == "first" or shared.get("works", {}).get(name) == version or now - seen >= WAIT:
        return None
    return "waits for the first installation"


def step(make, tools, profile, ready, now, shared, own, journal, hold, send, quiet=apply.quiet):
    """One pass over the plugins of the list. `make(plugin id)` gives the Place, `tools` are the selected lines
    {name: line}, `hold()` the lock an installer takes. → {line: {"outcome", "note", "alerts"}} for those that are ours."""
    rows, alarms = {}, {}
    broken = finish(make, tools, shared, journal, hold)
    if broken:
        rows[broken[0]] = {"outcome": broken[1], "note": broken[2]}
    for name, tool in tools.items():
        line = of_tool(tool)
        if tool.get("kind") != "plugin" or not line or not line.url.startswith(OURS):
            continue
        failed = shared.setdefault("failed", {}).setdefault(name, {})
        if (profile.get("skills") or "next") != "off" and not journal.read():
            try:
                outcome = _line(make(tool.get("plugin_id", name)), name, line, tool, profile, ready, now, shared, failed,
                                journal, hold, quiet)
            except Unreachable as error:
                outcome = ("deferred", str(error))
            except Exception as error:   # one plugin never stops the others
                outcome = ("failed", f"{type(error).__name__}: {error}"[:200])
            if outcome:
                rows[name] = {"outcome": outcome[0], "note": outcome[1]}
        alerts = {f"{name}-{v}": f"{name} {v} не встал сам, работает прежний: {why}" for v, why in failed.items()}
        if rows.get(name, {}).get("outcome") == "failed" and not alerts:
            alerts[f"{name}-step"] = f"обновление {name} остановилось: {rows[name]['note']}"
        if alerts:
            rows.setdefault(name, {"outcome": "failed", "note": "\n".join(failed.values())})["alerts"] = list(alerts.values())
            alarms.update(alerts)
    apply.tell(alarms, own, send, now)
    return rows


def finish(make, tools, shared, journal, hold):
    """What a break left half-done, before anything else. → (line, outcome, note) when there was something to say."""
    entry = journal.read()
    if not entry:
        return None
    name = next((n for n, t in tools.items() if t.get("plugin_id", n) == entry["id"]), entry["id"])
    try:
        with hold() as ours:
            if not ours:
                return name, "deferred", "an installation is going on"
            why = recover(make(entry["id"]), journal)
    except Exception as error:
        return name, "failed", f"{type(error).__name__}: {error}"[:200]
    if why:
        shared.setdefault("failed", {}).setdefault(name, {})[entry["version"]] = why
        return name, "failed", why
    shared.setdefault("works", {})[name] = entry["version"]
    return name, "applied", entry["version"]


def _line(place, name, line, tool, profile, ready, now, shared, failed, journal, hold, quiet):
    plugin = place.plugins().get(place.id)
    if not plugin or plugin.get("enabled") is False or not re.fullmatch(r"\d+\.\d+\.\d+", str(plugin.get("version"))):
        return None
    if place.look(folder=plugin["rootDir"])["more"]:
        return None   # not one of these lines: a person decides
    if not same_line(tool, plugin):
        return "manual", difference(tool, plugin)
    version = place.newest(line)
    for old in [v for v in failed if v != version]:
        del failed[old]
    if not version or _numbers(version) <= _numbers(plugin["version"]):
        return None
    if version in failed:
        return None
    why = why_wait(profile, name, version, shared, now)
    if why:
        return "deferred", why
    if not ready:
        return "deferred", "not ready"
    kept = place.keeps()
    if kept:
        return "manual", f"the plugin keeps {kept}"
    commit, more, names = place.aside(line, version)
    if more:
        failed[version] = f"в новой версии не только навыки ({more}), нужен человек"
        return "manual", more
    with hold() as ours:
        if not ours:
            return "deferred", "an installation is going on"
        if not quiet(apply.Installation(profile, place.runner)):
            return "deferred", "turns are running"
        error = change(place, line, version, commit, names, journal)
    if error:
        failed[version] = error
        return "failed", error
    shared.setdefault("works", {})[name] = version
    return "applied", version
