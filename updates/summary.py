"""The summary of the fleet by exceptions (update-architecture §6.2–6.4): three levels from the mailbox.

    1. one line per fleet: how many installations are on their ring's release and how many are not;
    2. the exceptions: which installations are not, why (a closed code), who has to act; found outside the list;
       servers whose components differ;
    3. one installation or server: every component, what stands, what the release says.

The age of a report counts by the mailbox's time of receipt. An installation stays in the summary until it reaches the
release or is removed from the list explicitly; one that never reported is listed as «нет отчёта».
"""
from collections import Counter, defaultdict

NO_REPORT_HOURS = 26
VANISHED_HOURS = 1
GROUP_LIMIT = 10
# Installation states in the order the summary lists them, with words and who acts (§6.3).
STATES = {
    "on-release": ("совпадают с выпуском", ""),
    "waits": ("ждут своей доли", "никто"),
    "deferred": ("отложено", "сама; затем администратор"),
    "differs": ("отличаются от выпуска", "координатор"),
    "not-ready": ("не готовы", "администратор организации"),
    "failed": ("не получилось", "координатор"),
    "manual": ("вручную", "владелец установки и координатор"),
    "vanished": ("пропали после начала", "администратор организации"),
    "no-report": ("нет отчёта", "администратор организации"),
    "paused": ("закреплено или пауза", "тот, кто закрепил"),
}
REASONS = {
    "channel-unreachable": "витрина недоступна", "channel-signature": "неверная подпись канала",
    "channel-schema": "канал не по схеме", "channel-generation": "канал старше уже виденного",
    "channel-expired": "канал просрочен", "clock": "часы", "no-backup": "нет резервной копии",
    "stale-backup": "резервная копия несвежая", "config-refused": "установщик отказал на проверке настроек",
    "low-disk": "мало диска", "low-memory": "мало памяти", "no-profile-account": "нет учётки профиля",
}
ROW_WORDS = {"behind": "отстаёт", "ahead": "опережает", "diverged": "расходится", "absent": "нет на установке",
             "unknown": "не прочитано", "match": "совпадает", "unpinned": "не закреплено",
             "not-in-release": "не в выпуске", "excluded": "не для этой установки"}
HOOK_WORDS = {"trusted": "приняты", "waiting": "ждут разрешения", "altered": "подправлены", "off": "выключены человеком", "absent": "не стоят",
              "unknown": "не прочитаны"}
DIFFERENT = ("behind", "ahead", "diverged", "absent")


def _hours(seconds):
    hours = int(seconds // 3600)
    return f"{hours} ч" if hours < 48 else f"{hours // 24} сут."


def state_of(install, reports, now):
    """(state, reason) of one installation from its latest report and start mark."""
    own = reports.get(install["id"], {})
    report, start = own.get("installation"), own.get("start")
    if start and (not report or report["received"] < start["received"]) and now - start["received"] > VANISHED_HOURS * 3600:
        return "vanished", f"начала {_hours(now - start['received'])} назад, итога нет"
    if not report:
        return "no-report", "ни разу не отчиталась"
    age = now - report["received"]
    if age > NO_REPORT_HOURS * 3600:
        return "no-report", f"{_hours(age)} без отчёта"
    attempt = report.get("attempt") or {}
    alerts = [a for r in report.get("components", []) for a in (r.get("watch") or {}).get("alerts") or []]
    if alerts:
        return ("failed" if attempt.get("outcome") == "failed" else "not-ready"), "; ".join(alerts)
    if attempt.get("outcome") in ("failed", "manual", "deferred", "paused", "waits"):
        state = attempt["outcome"]
        return state, REASONS.get(attempt.get("code"), attempt.get("code") or attempt.get("note") or "")
    if attempt.get("outcome") == "unseen":
        return "not-ready", f"{attempt.get('component')}: {attempt.get('note')}"
    codes = (report.get("ready") or {}).get("codes") or []
    if codes:
        return "not-ready", ", ".join(REASONS.get(c, c) for c in codes)
    differs = [r for r in report.get("components", []) if r.get("state") in DIFFERENT]
    if report.get("release") is None:
        return "not-ready", "нет выпуска кольца"
    if differs:
        words = Counter(ROW_WORDS[r["state"]] for r in differs)
        return "differs", ", ".join(f"{w} {n}" for w, n in words.most_common())
    return "on-release", ""


def build(installations, reports, servers, now):
    """The summary as data: fleet line(s), exceptions, outside the list, servers."""
    live = [i for i in installations if not i.get("removed")]
    rows = []
    for install in sorted(live, key=lambda i: (i["organization"], i["name"])):
        state, reason = state_of(install, reports, now)
        report = reports.get(install["id"], {}).get("installation") or {}
        rows.append({"id": install["id"], "name": install["name"], "organization": install["organization"],
                     "ring": install["ring"], "state": state, "reason": reason, "release": report.get("release"),
                     "platform": report.get("platform")})
    # С134 (21.12): a key that must be the installation's own (the agent's mailbox) seen at two installations
    holders = defaultdict(list)
    for row in rows:
        report = reports.get(row["id"], {}).get("installation") or {}
        for line, mark in (report.get("keys") or {}).items():
            holders[(line, mark)].append(row)
    for (line, _), shared in holders.items():
        if len(shared) < 2:
            continue
        for row in shared:
            others = ", ".join(sorted(f"{o['organization']}/{o['name']}" for o in shared if o is not row))
            note = f"{line}: общий ключ с {others}"
            if row["state"] in ("on-release", "differs"):
                row["state"], row["reason"] = "not-ready", note
            else:
                row["reason"] = f"{row['reason']}, {note}" if row["reason"] else note
    rings = defaultdict(Counter)
    releases = defaultdict(Counter)
    for row in rows:
        rings[row["ring"]][row["state"]] += 1
        if row["release"] is not None:
            releases[row["ring"]][row["release"]] += 1
    outside = defaultdict(set)
    listed = {i["id"] for i in live}  # the last report of a removed installation stays in the mailbox
    for install_id, own in reports.items():
        if install_id not in listed:
            continue
        for found in (own.get("installation") or {}).get("outside", []):
            if found.get("state") == "unlisted":
                outside[f"{found['category']}: {found['name']}"].add(install_id)
    server_rows = []
    for server in sorted(servers, key=lambda s: str(s.get("server"))):
        issues = [r for r in server.get("components", []) if r.get("state") in DIFFERENT]
        unlisted = [f"{o['category']}: {o['name']}" for o in server.get("outside", []) if o.get("state") == "unlisted"]
        age = now - server.get("received", now)
        server_rows.append({"server": server["server"], "organization": server.get("organization"),
                            "issues": [{"id": r["id"], "state": r["state"], "fact": r.get("fact"),
                                        "release": r.get("release")} for r in issues],
                            "outside": unlisted, "stale": age > NO_REPORT_HOURS * 3600,
                            "disk_gb": (server.get("disk") or {}).get("free_gb")})
    return {"now": int(now), "total": len(rows), "counts": dict(Counter(r["state"] for r in rows)),
            "rings": {ring: {"counts": dict(c), "release": (releases[ring].most_common(1)[0][0]
                                                             if releases[ring] else None)}
                      for ring, c in sorted(rings.items())},
            "installations": rows,
            "outside": {name: sorted(ids) for name, ids in sorted(outside.items())},
            "servers": server_rows}


def word_installations(n):
    """«1 установка», «3 установки», «5 установок»."""
    if n % 10 == 1 and n % 100 != 11:
        return "установка"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "установки"
    return "установок"


def line(data):
    """Level 1: one line for the fleet (the daily line to the administrator)."""
    counts = data["counts"]
    total = data["total"]
    on = counts.get("on-release", 0)
    parts = [f"{STATES[s][0]}: {counts[s]}" for s in STATES if s != "on-release" and counts.get(s)]
    rings = ", ".join(f"{ring}: выпуск {info['release'] if info['release'] is not None else '—'}"
                      for ring, info in data["rings"].items())
    head = f"Обновления: {total} {word_installations(total)}, {STATES['on-release'][0]}: {on}"   # a count, not the number of a release
    tail = []
    if parts:
        tail.append("; ".join(parts))
    if data["outside"]:
        tail.append(f"вне списка: {len(data['outside'])}")
    servers = [s for s in data["servers"] if s["issues"] or s["outside"] or s["stale"]]
    if servers:
        tail.append(f"серверы с расхождениями: {len(servers)}")
    return head + (" — " + "; ".join(tail) if tail else " — всё сходится") + (f" ({rings})" if rings else "")


def text(data, limit=GROUP_LIMIT):
    """Levels 1 and 2: the line and the exceptions, grouped; long groups are cut with a count."""
    out = [line(data)]
    for state, (words, who) in STATES.items():
        if state == "on-release":
            continue
        group = [r for r in data["installations"] if r["state"] == state]
        if not group:
            continue
        out.append("")
        out.append(f"{words} ({len(group)})" + (f" — действует: {who}" if who else ""))
        for row in group[:limit]:
            out.append(f"  {row['organization']} / {row['name']}   {row['reason']}")
        if len(group) > limit:
            reasons = Counter(r["reason"] for r in group[limit:])
            out.append(f"  … и ещё {len(group) - limit}: " + "; ".join(f"{r or 'без причины'} — {n}"
                                                                        for r, n in reasons.most_common(3)))
    if data["outside"]:
        out.append("")
        out.append(f"вне списка ({len(data['outside'])}) — нет строки в tools.yml")
        for name, ids in list(data["outside"].items())[:limit]:
            out.append(f"  {name} — {len(ids)} {word_installations(len(ids))}")
        if len(data["outside"]) > limit:
            out.append(f"  … и ещё {len(data['outside']) - limit}")
    servers = [s for s in data["servers"] if s["issues"] or s["outside"] or s["stale"]]
    if servers:
        out.append("")
        out.append("серверы — кнопка администратора сервера")
        for server in servers[:limit]:
            what = [f"{i['id']} {ROW_WORDS[i['state']]} ({i['fact'] or '—'} → {i['release'] or '—'})"
                    for i in server["issues"][:5]]
            if server["outside"]:
                what.append(f"вне списка: {', '.join(server['outside'][:5])}")
            if server["stale"]:
                what.append("нет отчёта сервера")
            out.append(f"  {server['server']}   " + "; ".join(what))
    return "\n".join(out)


def _watched(watch, at):
    """The hooks of a watched line and how long ago they last wrote."""
    if not watch or "hooks" not in watch:
        return ""
    record = watch.get("record")
    ago = f"{max(0, int((at or 0) - record / 1000) // 60)} мин назад" if record else "ни разу"
    return f"; хуки {HOOK_WORDS.get(watch['hooks'], watch['hooks'])}, запись {ago}" + (", ходы идут без записей" if watch.get("silent") else "") \
        + (f", ждут разрешения чужие: {', '.join(watch['others'])}" if watch.get("others") else "") \
        + "".join(f", {version} не встал: {why}" for version, why in (watch.get("failed") or {}).items())


def detail(report, server=False):
    """Level 3: one installation (or server): every component, what stands, what the release says."""
    title = report.get("server") if server else f"{report.get('organization')} / {report.get('name')}"
    out = [f"{title} · кольцо {report.get('ring', '—')} · выпуск {report.get('release', '—')} · "
           f"платформа {report.get('platform') or '—'}"]
    ready = report.get("ready") or {}
    if ready.get("codes"):
        out.append("не готова: " + ", ".join(REASONS.get(c, c) for c in ready["codes"]))
    rows = report.get("components", [])
    width = max((len(r["id"]) for r in rows), default=10)
    for row in rows:
        mark = "" if row["state"] in ("match", "unpinned", "not-in-release", "excluded") else "  ←"
        out.append(f"  {row['id']:<{width}}  {str(row.get('fact') or '—'):<22} {str(row.get('release') or '—'):<22} "
                   f"{ROW_WORDS.get(row['state'], row['state'])}{mark}{_watched(row.get('watch'), report.get('at'))}")
    for found in report.get("outside", []):
        what = "вне списка" if found["state"] == "unlisted" else f"личное: {found.get('why') or 'местный файл'}"
        out.append(f"  {found['category']}: {found['name']} — {what}")
    return "\n".join(out)
