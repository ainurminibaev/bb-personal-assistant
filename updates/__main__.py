"""vallis-updates — the update center, сдача 2 («вижу»): the list, the release check, observation, reports, the summary.

    vallis-updates check                                   the release check of the platform (static, §8 layers 1–2)
    vallis-updates verify --report FILE                    the inventory of a report against the list (§8 layer 3)
    vallis-updates keys new --out FILE --comment TEXT      a key pair (the root key: off the servers, with the owner)
    vallis-updates keys publish --showcase DIR --root-key FILE --center ID=PUBFILE … --generation N
    vallis-updates release zero --report FILE --showcase DIR --center-key FILE   release 0: what stands now
    vallis-updates channel publish --showcase DIR --center-key FILE --ring R --release N --generation G [--share P] [--stop]
    vallis-updates channel verify --showcase URL --root-public FILE --ring R [--seen G] [--now T]
    vallis-updates observe [--config-dir DIR] [--no-send]  one pass of the executor (systemd timer)
    vallis-updates recover                                 a broken-off change is brought to a whole state (units)
    vallis-updates mailbox serve --db FILE [--listen HOST:PORT]
    vallis-updates mailbox key --db FILE --party P [--organization O] [--installation ID]
    vallis-updates mailbox register --url URL --key-file FILE --id ID --name N --ring R [--server S] [--out FILE]
    vallis-updates summary (--url URL --key-file FILE | --db FILE [--now T]) [--line | --json | --detail NAME]
    vallis-updates daily (--url URL --key-file FILE | --db FILE [--now T]) -- COMMAND …   the daily line to the administrator
    vallis-updates profile --name N --id ID --organization O --role R --ring R --account A [--workspace DIR] …
                                                           write /etc/vallis/updates/<name>.json (the installer; root)
    vallis-updates server --server ID --organization O --showcase URL --root-key FILE [--mailbox URL --key-file F]

One line, context-mode, is updated by `observe` where the profile says `"mode": "auto"`; nothing else here installs or
updates a component. Format and meaning: docs/updates.md.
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
        watch = row.get("watch") or {}
        if watch.get("files") == "altered":
            raise ValueError(f"{row['id']}: the files on the stand are not the ones of the package")
        artifact = watch.get("artifact")
        parts[row["id"]] = {"version": str(fact), **({"artifact": artifact} if artifact else {})}
    order = [k for k in ("bb-app", "codex-cli", "claude-code") if k in parts]
    order += sorted(k for k in parts if k not in order)
    return ch.check_release({"format": ch.FORMAT, "number": number, "created": int(time.time() if now is None else now),
                             "platform": str(report.get("platform") or "0"), "components": parts, "class": "fix",
                             "data": "none", "order": order})


def write_config(args):
    """The installer's step: one installation profile or the server file, checked before it is written (0640)."""
    args.config_dir.mkdir(parents=True, exist_ok=True)
    if args.command == "server":
        data = {"server": args.server, "organization": args.organization, "showcase": args.showcase,
                "rootKey": args.root_key, "state": args.state, **({"local": args.local} if args.local else {}),
                **({"wide": True} if args.wide else {}), **({"busyLocks": args.busy_lock} if args.busy_lock else {}),
                **({"mailbox": {"url": args.mailbox, "keyFile": args.key_file}} if args.mailbox else {})}
        target = args.config_dir / "server.json"
    else:
        written = args.config_dir / f"{args.name}.json"
        before = json.loads(written.read_text(encoding="utf-8")) if written.is_file() else {}
        data = {"format": observe.FORMAT, "id": args.id, "name": args.name, "organization": args.organization,
                "role": args.role, "ring": args.ring, "mode": args.mode or before.get("mode", "observe"), "account": args.account,
                "timezone": args.timezone, "window": args.window}
        optional = {"kind": args.kind, "workspace": args.workspace, "dataDir": args.data_dir,
                    "runtimeDir": args.runtime_dir, "bbCommand": args.bb_command, "backupStamp": args.backup_stamp,
                    "mailboxKeyFile": args.mailbox_key_file, "alert": args.alert or before.get("alert"),
                    "skills": args.skills or before.get("skills"),
                    "bbEnv": dict(e.split("=", 1) for e in args.bb_env) or None}
        data.update({k: v for k, v in optional.items() if v})
        if not ch.ID.match(args.name) or args.name == "server":
            raise SystemExit("--name: lower-case letters, digits and dashes; not «server»")
        target = args.config_dir / f"{args.name}.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    temporary.chmod(0o640)
    if args.command == "profile":
        try:
            observe.load_profile(temporary)
        except ValueError as error:
            temporary.unlink()
            raise SystemExit(str(error).replace(temporary.name, target.name)) from None
    temporary.replace(target)
    print(f"written {target}")
    return 0


def _fleet(args):
    if args.db:
        from .mailbox import Store
        installs, reports, servers = Store(args.db).fleet(args.organization)
        return installs, reports, servers, time.time() if args.now is None else args.now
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

    rec = sub.add_parser("recover")
    rec.add_argument("--config-dir", type=Path, default=observe.CONFIG_DIR)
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

    prof = sub.add_parser("profile")
    prof.add_argument("--config-dir", type=Path, default=observe.CONFIG_DIR)
    for field in ("name", "id", "organization", "role", "ring", "account"):
        prof.add_argument(f"--{field}", required=True)
    prof.add_argument("--mode", choices=observe.MODES, help="kept as it was; observe for a new profile")
    prof.add_argument("--skills", choices=("first", "next", "off"),
                      help="plugins that only carry skills follow their tag: first, next (after the first one, the default) or off")
    prof.add_argument("--alert", nargs="+", help="the command that tells the owner; the text is its last argument")
    prof.add_argument("--kind")
    prof.add_argument("--timezone", default="UTC")
    prof.add_argument("--window", default="03:00-05:00")
    prof.add_argument("--workspace")
    prof.add_argument("--data-dir")
    prof.add_argument("--runtime-dir")
    prof.add_argument("--bb-command", nargs="+")
    prof.add_argument("--bb-env", action="append", default=[], metavar="VAR=VALUE")
    prof.add_argument("--backup-stamp")
    prof.add_argument("--mailbox-key-file")
    srv = sub.add_parser("server")
    srv.add_argument("--config-dir", type=Path, default=observe.CONFIG_DIR)
    srv.add_argument("--server", required=True)
    srv.add_argument("--organization", required=True)
    srv.add_argument("--showcase", required=True)
    srv.add_argument("--root-key", required=True, help="the root public key file")
    srv.add_argument("--mailbox")
    srv.add_argument("--key-file", help="the server's key for the mailbox")
    srv.add_argument("--state", default=str(observe.STATE_DIR))
    srv.add_argument("--local", help="components-local.yml of the server")
    srv.add_argument("--wide", action="store_true", help="the stand: look at the whole server, not only the platform's space")
    srv.add_argument("--busy-lock", action="append", default=[], metavar="FILE",
                     help="a lock file of an installer or a release; while someone holds it, the pass is skipped")

    for name in ("summary", "daily"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--url")
        cmd.add_argument("--key-file", type=Path)
        cmd.add_argument("--db", type=Path)
        cmd.add_argument("--organization")
        cmd.add_argument("--now", type=float, help="tests and the stand: read the mailbox (--db) as at this time")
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
    if args.command == "recover":
        done = observe.recover(args.config_dir)
        for name, what in done.items():
            print(f"{name}: {what}")
        return 1 if any(str(w).startswith("not yet") for w in done.values()) else 0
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
    if args.command in ("profile", "server"):
        return write_config(args)
    if args.now is not None and not args.db:
        print("--now works only with --db: the mailbox's own clock is the time of the summary", file=sys.stderr)
        return 2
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
