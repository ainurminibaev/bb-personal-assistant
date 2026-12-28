"""Scheduled programs after an update: which of them worked before it and fail now, and whether a program gets the browser at all.

The journal of BB is all this needs: the runs before the update stand in it, so nothing has to be saved beforehand."""
import os
import re
import shutil
import subprocess
import time

DAY = 86400_000
RUNS = 200              # as many as BB gives at once
PROBE = "Приёмка: программа открывает браузер"
PROBE_TEXT = "vallis-browser open https://example.com >/dev/null && vallis-browser close >/dev/null && echo opened\n"


def finished(run):
    """True — it did its work, False — it failed, None — the run tells nothing (it goes on, or BB cut it off)."""
    if run.get("status") == "failed":
        return False
    return True if run.get("status") == "succeeded" or run.get("status") == "skipped" and run.get("exitCode") == 0 else None


def cause(run):
    """The error without what changes from run to run: numbers, times, identifiers."""
    lines = [one.strip() for one in f"{run.get('output') or ''}\n{run.get('error') or ''}".splitlines() if one.strip()]
    return re.sub(r"\b\w*\d\w*\b", "N", lines[-1])[:200] if lines else ""


def compare(runs, since):
    """What the update did to one program, by its journal: works, broken, changed (failed before, now of another cause),
    failing (as before), unknown (fails, and there is no run before the update) or waiting (has not run since)."""
    told = sorted((r for r in runs if finished(r) is not None), key=lambda r: r["startedAt"], reverse=True)
    now = next((r for r in told if r["startedAt"] >= since), None)
    before = next((r for r in told if r["startedAt"] < since), None)
    if not now:
        return "waiting"
    if finished(now):
        return "works"
    if not before:
        return "unknown"
    return "broken" if finished(before) else "failing" if cause(before) == cause(now) else "changed"


def updated_at(folders):
    """When this version came: the plugins of one update are put one after another, the first of them counts."""
    times = sorted(int(os.stat(f).st_mtime * 1000) for f in folders if f and os.path.exists(f))
    return next((t for t in times if times[-1] - t < DAY), None)


def look(bb, since):
    """[(state, name, schedule)] for every program that is switched on, in all the projects."""
    out = []
    for project in bb("project", "list", "--include-personal"):
        found = bb("automation", "list", "--project", project["id"])
        for one in found if isinstance(found, list) else found.get("automations", []):
            if one.get("enabled") and (one.get("execution") or {}).get("mode") == "script":
                runs = bb("automation", "runs", one["id"], "--project", project["id"], "--limit", str(RUNS))
                out.append((compare(runs if isinstance(runs, list) else runs.get("runs", []), since), one.get("name") or one["id"], one["id"]))
    return out


def browser_by_program(bb, project_id, owner_thread, wait=90, run=subprocess.run, pause=time.sleep):
    """By deed: BB runs a program the owner's conversation made, and it opens a page. "" — opened; else what went wrong.
    The schedule is made switched off, run once and taken away whatever comes of it."""
    env = {**os.environ, "BB_THREAD_ID": owner_thread}
    made = run(["bb", "automation", "create", "--project", project_id, "--name", PROBE, "--disabled", "--cron", "0 0 1 1 *", "--timezone", "UTC",
                "--script", PROBE_TEXT, "--interpreter", "bash", "--json"], capture_output=True, text=True, env=env)
    found = re.search(r'"(auto_[A-Za-z0-9_-]+)"', made.stdout or "")
    if made.returncode or not found:
        return "расписание для проверки не создалось: " + (made.stderr or made.stdout or "").strip()[-200:]
    schedule = found[1]
    try:
        bb("automation", "run", schedule, "--project", project_id)
        for _ in range(wait):
            runs = bb("automation", "runs", schedule, "--project", project_id, "--limit", "1")
            last = next(iter(runs if isinstance(runs, list) else runs.get("runs", [])), None)
            if last and finished(last) is not None:
                text = f"{last.get('output') or ''}\n{last.get('error') or ''}".strip()
                return "" if finished(last) and "opened" in text else text.splitlines()[-1][:300] if text else "программа закончилась без ответа"
            pause(1)
        return "программа не закончилась за отведённое время"
    finally:
        run(["bb", "automation", "delete", schedule, "--project", project_id, "--yes"], capture_output=True, text=True)


def has_browser():
    return bool(shutil.which("vallis-browser"))
