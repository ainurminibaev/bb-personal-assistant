"""Opt-in systemd probe: sudo /path/to/venv/bin/python tests/linux_telegram_instances.py.

Uses temporary units and four locked, no-home Linux accounts (removed afterwards),
real service code and systemd activation/credentials. Only synthetic data and
loopback HTTP /connect are used. No Telegram API call is made.
"""
from __future__ import annotations

import errno
import json
import os
import pwd
import socket
import runpy
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from urllib.request import urlopen

REPO = Path(__file__).resolve().parents[1]
INSTALLER = runpy.run_path(str(REPO / "deploy/telegram-integration/install.py"))
UNIT_DIR = Path("/run/systemd/system")


def run(*args, **kwargs):
    return subprocess.run([str(x) for x in args], check=True, timeout=30, **kwargs)


def systemctl(*args, **kwargs):
    return run("/usr/bin/systemctl", *args, **kwargs)


def as_uid(uid, *args, **kwargs):
    return run("/usr/bin/setpriv", "--reuid", uid, "--regid", uid, "--clear-groups", "--", *args, **kwargs)


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as output:
        output.write(data)
    path.chmod(mode)


def assert_denied(uid, action, path):
    result = as_uid(uid, "/usr/bin/python3", "-I", "-c", """
import errno, socket, sys
try:
    if sys.argv[1] == 'connect':
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(4)
            s.connect(sys.argv[2])
    else:
        with open(sys.argv[2], 'rb') as f:
            f.read(1)
except OSError as exc:
    assert exc.errno == errno.EACCES, repr(exc)
    print(exc.strerror)
else:
    raise SystemExit('unexpected access')
""", action, path, capture_output=True, text=True)
    print(f"uid {uid} → {action} {path}: {result.stdout.strip()} (EACCES={errno.EACCES})", flush=True)


def create_user(cleanup, name):
    run("/usr/sbin/useradd", "--system", "--user-group", "--no-create-home", "--home-dir", "/nonexistent",
        "--shell", "/usr/sbin/nologin", name)
    cleanup.callback(run, "/usr/sbin/userdel", name)
    return pwd.getpwnam(name).pw_uid


def probe(root, prefix, cleanup):
    releases = root / "runtime"
    INSTALLER["directory"](releases, 0o755)
    release = INSTALLER["install_runtime"](releases)
    venv = release / "venv"
    assert venv.stat().st_mode & 0o777 == 0o755
    assert (venv / "bin").stat().st_mode & 0o777 == 0o755
    print("Fresh installer runtime with umask 077: venv and bin are 0755", flush=True)
    # Model a v0.4.16 runtime that remained closed after publishing its ready marker.
    venv.chmod(0o700)
    (venv / "bin").chmod(0o700)
    (venv / "pyvenv.cfg").chmod(0o600)
    assert INSTALLER["install_runtime"](releases) == release
    assert (venv / "pyvenv.cfg").stat().st_mode & 0o777 == 0o644
    print("Existing ready runtime repaired with umask 077", flush=True)
    client_dir = root / "client"
    client_dir.mkdir()
    client_dir.chmod(0o755)
    status = root / "vallis-tg-status"
    write(status, (REPO / "deploy/telegram-integration/vallis-tg-status").read_text().replace(
        'Path("/etc/vallis-integrations-clients")', f'Path("{client_dir}")'))
    reserved = set()
    units = {}
    entries = []
    for label in ("alpha", "beta"):
        name = f"p{prefix.removeprefix('vtg-probe-').replace('_', '0')}-{label}"
        bb_user = f"vtg-bb-{name}"
        uid = create_user(cleanup, bb_user)
        service_uid = create_user(cleanup, f"vallis-tg-{name}")
        state = root / name
        config = root / "private" / name
        config.mkdir(parents=True, mode=0o700)
        key, app = INSTALLER["credentials"](config, state)
        app.write_text("TELEGRAM_API_ID=12345\nTELEGRAM_API_HASH=" + "a" * 32 + "\n")
        port = INSTALLER["available_port"](reserved)
        reserved.add(port)
        origin = f"https://{label}.example.invalid"
        write(config / "telegram-wizard.env", f"VALLIS_TG_PUBLIC_ORIGIN={origin}\nVALLIS_TG_WIZARD_PORT={port}\n", 0o600)
        rpc = root / f"telegram-{name}.sock"
        write(client_dir / f"{uid}.json", json.dumps({"instance": name, "socketPath": str(rpc), "publicOrigin": origin}))
        files = INSTALLER["unit_files"](UNIT_DIR, bb_user, name, release)
        for path, text in (*files[0], *files[1]):
            target = UNIT_DIR / str(path.relative_to(UNIT_DIR)).replace("vallis-tg@", prefix + "@")
            # Keep production service hardening and identities; relocate test files and unit names.
            text = (text.replace("vallis-tg@", prefix + "@")
                    .replace("vallis-integrations/telegram-instances/%i", f"{root.name}/%i")
                    .replace("/run/vallis-integrations/", f"{root}/")
                    .replace(f"/etc/{root.name}/%i/", f"{root}/private/%i/"))
            if "[Service]" in text and "[Install]" in text:
                text = text.replace("[Service]\n", "[Service]\nNice=10\nMemoryMax=512M\n")
            units[target] = text
        entries.append((name, uid, service_uid, rpc, state / "shared.enc", key, app, port))

    names = [name for name, *_ in entries]
    sockets = [f"{prefix}@{name}.socket" for name in names]
    services = [f"{prefix}@{name}.service" for name in names]
    created = []
    try:
        for path, text in units.items():
            write(path, text)
            created.append(path)
        systemctl("daemon-reload")
        systemctl("start", *sockets)
        for name, uid, service_uid, rpc, state, key, app, port in entries:
            output = as_uid(uid, "/usr/bin/python3", "-I", status, "--json", capture_output=True, text=True)
            assert json.loads(output.stdout)["state"] == "installed", output.stdout
            props = systemctl("show", f"{prefix}@{name}.service", "-p", "MainPID", "--value",
                              capture_output=True, text=True)
            proc = Path("/proc") / props.stdout.strip() / "status"
            line = next(line for line in proc.read_text().splitlines() if line.startswith("Uid:"))
            assert int(line.split()[1]) == service_uid, line
            assert rpc.stat().st_uid == uid and rpc.stat().st_mode & 0o777 == 0o600
            assert state.parent.stat().st_uid == service_uid and state.parent.stat().st_mode & 0o777 == 0o700
            with urlopen(f"http://127.0.0.1:{port}/connect", timeout=4) as page:
                assert page.status == 200 and b"Telegram" in page.read()
            print(f"{name}: BB uid {uid} → own RPC: status ok; service uid {service_uid}; "
                  f"127.0.0.1:{port}/connect: HTTP 200", flush=True)
            write(state, "synthetic private state fixture\n", 0o600)
            os.chown(state, service_uid, service_uid)
            assert_denied(uid, "read", state)
            assert_denied(uid, "read", key)
            # Root can pass the DAC check; SO_PEERCRED must still reject an unlisted UID.
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(4)
                conn.connect(str(rpc))
                with conn.makefile("rb") as incoming:
                    assert json.loads(incoming.readline())["error"]["code"] == "unauthorized_uid"
            print(f"{name}: uid 0 → RPC peer check: unauthorized_uid (SO_PEERCRED)", flush=True)
        for own, other in (entries, entries[::-1]):
            own_name, own_uid, own_service_uid, *_ = own
            other_name, _, _, rpc, state, key, app, _ = other
            print(f"{own_name} → {other_name}:", flush=True)
            assert_denied(own_uid, "connect", rpc)
            for path in (state, key, app):
                assert_denied(own_uid, "read", path)
                assert_denied(own_service_uid, "read", path)
        print("PASS: both own RPCs healthy; cross-instance socket/state/key/app access denied in both directions", flush=True)
    except BaseException:
        subprocess.run(["journalctl", "--no-pager", "-n", "40", *sum((["-u", s] for s in (*sockets, *services)), [])],
                       check=False, timeout=15)
        raise
    finally:
        if created:
            systemctl("stop", *services, *sockets)
            for path in reversed(created):
                path.unlink()
                if path.parent != UNIT_DIR:
                    path.parent.rmdir()
            systemctl("daemon-reload")
            print("Temporary units stopped and removed.", flush=True)


def main():
    if not sys.platform.startswith("linux") or os.geteuid() != 0:
        raise SystemExit("Run as root under systemd with system Python and python3-venv installed.")
    os.umask(0o077)
    # /run is often noexec (the cryptography extension needs an executable filesystem).
    with tempfile.TemporaryDirectory(prefix="vtg-probe-", dir="/var/lib") as directory:
        root = Path(directory)
        root.chmod(0o755)
        print(f"Temporary systemd probe: {root.name}", flush=True)
        with ExitStack() as cleanup:
            probe(root, root.name, cleanup)
    print("Temporary files and test system accounts removed; no enabled units created.")


if __name__ == "__main__":
    main()
