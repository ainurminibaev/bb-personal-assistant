"""vallis-updates — the update center, сдача 2 («вижу»): the list, the release check, observation, reports, the summary.

    vallis-updates check                                   the release check of the platform (static, §8 layers 1–2)
    vallis-updates verify --report FILE                    the inventory of a report against the list (§8 layer 3)
    vallis-updates keys new --out FILE --comment TEXT      a key pair (the root key: off the servers, with the owner)
    vallis-updates keys publish --showcase DIR --root-key FILE --center ID=PUBFILE … --generation N
    vallis-updates release zero --report FILE --showcase DIR --center-key FILE   release 0: what stands now
    vallis-updates channel publish --showcase DIR --center-key FILE --ring R --release N --generation G [--share P] [--stop]
    vallis-updates channel verify --showcase URL --root-public FILE --ring R [--seen G] [--now T]
    vallis-updates observe [--config-dir DIR] [--no-send]  one pass of the executor (systemd timer)
    vallis-updates mailbox serve --db FILE [--listen HOST:PORT]
    vallis-updates mailbox key --db FILE --party P [--organization O] [--installation ID]
    vallis-updates mailbox register --url URL --key-file FILE --id ID --name N --ring R [--server S] [--out FILE]
    vallis-updates summary (--url URL --key-file FILE | --db FILE) [--line | --json | --detail NAME]
    vallis-updates daily (--url URL --key-file FILE | --db FILE) -- COMMAND …   the daily line to the administrator

Nothing here installs or updates a component. Format and meaning: docs/updates.md.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from . import channel as ch
from . import components, observe, summary

EXCLUDED_FROM_RELEASE = ("backup", "description", "apt")


def zero_release(report, number=0, now=None):
    """A release from what stands on the stand now (the zero release): every installation-level line with a version."""
    parts = {}
    for row in report.get("components", []):
        fact = row.get("fact")
        if row.get("kind") in EXCLUDED_FROM_RELEASE or row.get("state") == "unpinned" or not fact or fact == "?":
            continue
        if not ch.TOKEN.match(str(fact)):
            continue
        parts[row["id"]] = {"version": str(fact)}
    order = [k for k in ("bb-app", "codex-cli", "claude-code") if k in parts]
    order += sorted(k for k in parts if k not in order)
    return ch.check_release({"format": ch.FORMAT, "number": number, "created": int(time.time() if now is None else now),
                             "platform": str(report.get("platform") or "0"), "components": parts, "class": "fix",
                             "data": "none", "order": order})


def _fleet(args):
    if args.db:
        from .mailbox import Store
        installs, reports, servers = Store(args.db).fleet(args.organization)
        return installs, reports, servers, time.time()
    from .mailbox import request
    key = Path(args.key_file).read_text().strip()
    data = request(args.url, key, "/v1/fleet")
    return data["installations"], data["reports"], data["servers"], data["now"]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="vallis-updates", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    verify = sub.add_parser("verify")
    verify.add_argument("--report", type=Path, required=True)

    keys = sub.add_parser("keys").add_subparsers(dest="action", required=True)
    new = keys.add_parser("new")
    new.add_argument("--out", type=Path, required=True)
    new.add_argument("--comment", required=True)
    pub = keys.add_parser("publish")
    pub.add_argument("--showcase", type=Path, required=True)
    pub.add_argument("--root-key", type=Path, required=True)
    pub.add_argument("--center", action="append", default=[], metavar="ID=PUBFILE")
    pub.add_argument("--revoke", action="append", default=[])
    pub.add_argument("--generation", type=int, required=True)

    release = sub.add_parser("release").add_subparsers(dest="action", required=True)
    zero = release.add_parser("zero")
    zero.add_argument("--report", type=Path, required=True)
    zero.add_argument("--showcase", type=Path, required=True)
    zero.add_argument("--center-key", type=Path, required=True)
    zero.add_argument("--number", type=int, default=0)

    chan = sub.add_parser("channel").add_subparsers(dest="action", required=True)
    cpub = chan.add_parser("publish")
    cpub.add_argument("--showcase", type=Path, required=True)
    cpub.add_argument("--center-key", type=Path, required=True)
    cpub.add_argument("--ring", choices=ch.RINGS, required=True)
    cpub.add_argument("--release", type=int, required=True)
    cpub.add_argument("--generation", type=int, required=True)
    cpub.add_argument("--share", type=int, default=100)
    cpub.add_argument("--stop", action="store_true")
    cpub.add_argument("--ttl", type=int, default=ch.CHANNEL_TTL)
    cpub.add_argument("--now", type=float)
    cver = chan.add_parser("verify")
    cver.add_argument("--showcase", required=True)
    cver.add_argument("--root-public", type=Path, required=True)
    cver.add_argument("--ring", choices=ch.RINGS, required=True)
    cver.add_argument("--seen", type=int, default=0)
    cver.add_argument("--now", type=float)

    obs = sub.add_parser("observe")
    obs.add_argument("--config-dir", type=Path, default=observe.CONFIG_DIR)
    obs.add_argument("--no-send", action="store_true")
    obs.add_argument("--now", type=float, help="tests: the time the executor believes it is")
    obs.add_argument("--print", action="store_true", help="print the reports")

    box = sub.add_parser("mailbox").add_subparsers(dest="action", required=True)
    serve = box.add_parser("serve")
    serve.add_argument("--db", type=Path, required=True)
    serve.add_argument("--listen", default="127.0.0.1:38700")
    key = box.add_parser("key")
    key.add_argument("--db", type=Path, required=True)
    key.add_argument("--party", required=True)
    key.add_argument("--organization")
    key.add_argument("--installation")
    reg = box.add_parser("register")
    reg.add_argument("--url", required=True)
    reg.add_argument("--key-file", type=Path, required=True)
    reg.add_argument("--id", required=True)
    reg.add_argument("--name", required=True)
    reg.add_argument("--ring", required=True)
    reg.add_argument("--server")
    reg.add_argument("--role")
    reg.add_argument("--out", type=Path, help="write the installation's key here (0600)")
    rem = box.add_parser("remove")
    rem.add_argument("--url", required=True)
    rem.add_argument("--key-file", type=Path, required=True)
    rem.add_argument("--id", required=True)

    for name in ("summary", "daily"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--url")
        cmd.add_argument("--key-file", type=Path)
        cmd.add_argument("--db", type=Path)
        cmd.add_argument("--organization")
        if name == "summary":
            cmd.add_argument("--line", action="store_true")
            cmd.add_argument("--json", action="store_true")
            cmd.add_argument("--detail")
        else:
            cmd.add_argument("deliver", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    if args.command == "check":
        problems = components.static_check()
        for problem in problems:
            print(problem)
        print("release check: " + ("refused" if problems else "passed"))
        return 1 if problems else 0
    if args.command == "verify":
        report = json.loads(args.report.read_text())
        bad = [o for o in report.get("outside", []) if o.get("state") == "unlisted"]
        bad += [{"category": "line", "name": r["id"]} for r in report.get("components", []) if r.get("state") == "absent"]
        for item in bad:
            if item["category"] == "line":
                print(f"строка {item['name']} есть в tools.yml, на установке её нет")
            else:
                print(components.missing_line(f"{item['category']}: {item['name']}", report.get("name") or report.get("server")))
        print("inventory: " + ("refused" if bad else "passed"))
        return 1 if bad else 0
    if args.command == "keys":
        if args.action == "new":
            print(ch.keygen(args.out, args.comment))
            return 0
        centers = dict(c.split("=", 1) for c in args.center)
        ch.publish_keys(args.showcase, args.root_key, {k: Path(v).read_text() for k, v in centers.items()},
                        args.generation, args.revoke)
        return 0
    if args.command == "release":
        data = zero_release(json.loads(args.report.read_text()), args.number)
        print(ch.publish_release(args.showcase, args.center_key, data))
        return 0
    if args.command == "channel":
        if args.action == "publish":
            data = ch.make_channel(args.ring, args.generation, args.release, args.share, args.stop, now=args.now,
                                   ttl=args.ttl)
            print(ch.publish_channel(args.showcase, args.center_key, data))
            return 0
        try:
            channel, _ = ch.read_channel(args.showcase, args.ring, args.root_public.read_text(), args.seen, args.now)
        except ch.Rejected as error:
            print(f"rejected: {error.code}" + (f" ({error.detail})" if error.detail else ""))
            return 1
        print(f"accepted: ring {channel['ring']}, release {channel['release']}, generation {channel['generation']}")
        return 0
    if args.command == "observe":
        reports = observe.run(args.config_dir, now=args.now, send=(lambda r: None) if args.no_send else None)
        if args.print:
            json.dump(reports, sys.stdout, ensure_ascii=False, indent=1)
            print()
        else:
            for report in reports:
                who = report.get("name") or f"server {report.get('server')}"
                codes = (report.get("ready") or {}).get("codes") or []
                print(f"{who}: {len(report.get('components', []))} components" + (f", not ready: {', '.join(codes)}" if codes else ""))
        return 0
    if args.command == "mailbox":
        from . import mailbox
        if args.action == "serve":
            mailbox.serve(args.db, args.listen)
            return 0
        if args.action == "key":
            print(mailbox.Store(args.db).add_key(args.party, args.organization, args.installation))
            return 0
        key = args.key_file.read_text().strip()
        if args.action == "register":
            answer = mailbox.request(args.url, key, "/v1/installations", {"id": args.id, "name": args.name,
                                     "ring": args.ring, "server": args.server, "role": args.role})
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.touch(mode=0o600)
                args.out.write_text(answer["key"] + "\n")
                print(f"registered {args.id}; key in {args.out}")
            else:
                print(answer["key"])
            return 0
        print(mailbox.request(args.url, key, "/v1/installations/remove", {"id": args.id}))
        return 0
    installs, reports, servers, now = _fleet(args)
    data = summary.build(installs, reports, servers, now)
    if args.command == "daily":
        text = summary.line(data)
        if args.deliver and args.deliver[0] == "--":
            args.deliver = args.deliver[1:]
        if args.deliver:
            return subprocess.run(args.deliver, input=text, text=True).returncode
        print(text)
        return 0
    if args.detail:
        target = next((i for i in installs if args.detail in (i["id"], i["name"])), None)
        if target:
            report = reports.get(target["id"], {}).get("installation")
            print(summary.detail(report) if report else f"{target['name']}: нет отчёта")
            return 0
        server = next((s for s in servers if str(s["server"]) == args.detail), None)
        print(summary.detail(server, server=True) if server else f"{args.detail}: не найдено")
        return 0
    if args.json:
        json.dump(data, sys.stdout, ensure_ascii=False, indent=1)
        print()
    elif args.line:
        print(summary.line(data))
    else:
        print(summary.text(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
