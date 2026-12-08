"""Privileged host phase of setup.py for the isolated Telegram integration."""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
import pwd
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2]
HOST = Path("/")
NAME = "vallis-tg"
SERVICE = NAME + ".service"
SOCKET = NAME + ".socket"
WIZARD_PORT = 18341
ROOT_OWNER = (0, 0)
MANAGED = "# Managed by setup.py telegram-integration."
CLIENT_DIR = "etc/vallis-integrations-clients"
INSTANCE_RE = r"[a-z][a-z0-9-]{0,20}"


class SetupError(Exception):
    pass


def public_origin(value):
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    match = re.fullmatch(rf"https://({label}(?:\.{label})+)/?", value.lower(), re.ASCII)
    if not match or len(match[1]) > 253:
        raise argparse.ArgumentTypeError("use a dedicated HTTPS hostname, e.g. https://telegram.example.org (no port or path)")
    return f"https://{match[1]}"


def instance_name(value):
    if not re.fullmatch(INSTANCE_RE, value):
        raise argparse.ArgumentTypeError("use 1–21 lowercase ASCII letters, digits or hyphens, starting with a letter")
    return value


def run(*args, **kwargs):
    return subprocess.run([str(x) for x in args], check=True, **kwargs)


def systemctl(*args):
    run("/usr/bin/systemctl", *args)


def directory(path, mode, owner=None):
    owner = ROOT_OWNER if owner is None else owner
    path.mkdir(mode=mode, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != owner[0] or st.st_mode & 0o022:
        # For a newly created service directory, root can hand ownership to the dedicated user.
        if not (stat.S_ISDIR(st.st_mode) and st.st_uid == ROOT_OWNER[0] and not st.st_mode & 0o022):
            raise SetupError(f"Review ownership and permissions of {path}; setup did not use it.")
    if (st.st_uid, st.st_gid) != owner:
        os.chown(path, *owner)
    if stat.S_IMODE(st.st_mode) != mode:
        path.chmod(mode)


def regular(path, *, mode=None):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(st.st_mode) or (st.st_uid, st.st_gid) != ROOT_OWNER or st.st_mode & 0o022
            or (mode is not None and stat.S_IMODE(st.st_mode) != mode)):
        extra = f", mode {mode:04o}" if mode is not None else ""
        raise SetupError(f"Expected a regular root-owned file at {path}{extra}; setup did not use it.")
    return True


def write(path, data, mode, *, keep=False):
    """Publish complete files atomically. Credentials must never replace a file."""
    if regular(path, mode=mode if keep else None):
        if keep or (path.read_bytes() == data and stat.S_IMODE(path.stat().st_mode) == mode):
            return False
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchown(out.fileno(), *ROOT_OWNER)
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            if keep:
                os.link(tmp, path)
            else:
                tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return True


def service_account(name):
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        run("/usr/sbin/useradd", "--system", "--user-group", "--no-create-home", "--home-dir", "/nonexistent",
            "--shell", "/usr/sbin/nologin", name)
        account = pwd.getpwnam(name)
    if (account.pw_uid == 0 or account.pw_gid == 0 or account.pw_dir != "/nonexistent"
            or account.pw_shell not in {"/usr/sbin/nologin", "/sbin/nologin"}
            or any(p.pw_uid == account.pw_uid and p.pw_name != name for p in pwd.getpwall())):
        raise SetupError(f"{name} must be a dedicated unprivileged user with login disabled.")
    return account


def runtime_permissions(path):
    """Make the root-owned, code-only venv usable by the unprivileged services."""
    directory(path, 0o755)
    for entry in path.iterdir():
        st = entry.lstat()
        is_link = stat.S_ISLNK(st.st_mode)
        if (st.st_uid, st.st_gid) != ROOT_OWNER or (not is_link and st.st_mode & 0o022):
            raise SetupError(f"Expected a root-owned runtime entry not writable by others at {entry}.")
        if stat.S_ISDIR(st.st_mode):
            runtime_permissions(entry)
        elif is_link:
            # Leave the permissions of the system interpreter and lib64 targets alone.
            continue
        elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            mode = 0o755 if st.st_mode & stat.S_IXUSR else 0o644
            if stat.S_IMODE(st.st_mode) != mode:
                entry.chmod(mode)
        else:
            raise SetupError(f"Unexpected entry in the Python runtime at {entry}.")


def install_runtime(root):
    source = PACKAGE / "telegram-account" / "service"
    files = {p.name: p.read_bytes() for p in sorted(source.iterdir()) if p.suffix in {".py", ".html", ".txt"}}
    digest = hashlib.sha256(repr(sys.version_info).encode())
    for name, data in files.items():
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    release = root / digest.hexdigest()[:20]
    directory(release, 0o755)
    venv = release / "venv"
    if regular(release / ".ready"):
        # Older installers could mark a runtime ready while leaving it root-only.
        runtime_permissions(venv)
        return release
    try:
        code = release / "service"
        directory(code, 0o755)
        for name, data in files.items():
            write(code / name, data, 0o644)
        python = venv / "bin/python"
        try:
            run(sys.executable, "-I", "-m", "venv", "--clear", venv)
        except subprocess.CalledProcessError as exc:
            raise SetupError("Cannot create the Python venv; install python3-venv and rerun setup.") from exc
        # No pip configuration or user cache is inherited into a root-operated install.
        env = {"PATH": "/usr/bin:/bin", "PIP_CONFIG_FILE": os.devnull}
        pip = (python, "-I", "-m", "pip", "--disable-pip-version-check", "--no-cache-dir", "install",
               "--require-hashes", "--only-binary=:all:")
        run(*pip, "-r", code / "requirements-build.txt", env=env)
        run(*pip, "--no-build-isolation", "--no-binary=pyaes", "-r", code / "requirements.txt", env=env)
        runtime_permissions(venv)
        run(python, "-EsB", "-c", "import service.main, telethon, qrcode", cwd=release, env=env)
        write(release / ".ready", b"verified\n", 0o644)
    except (OSError, SetupError, subprocess.CalledProcessError):
        shutil.rmtree(release)
        raise
    return release


def credentials(config, state):
    key = config / "telegram.key"
    if not regular(key, mode=0o600):
        if any(state.glob("*.enc")):
            raise SetupError(f"Encrypted connections exist; restore the original {key} instead of generating another key.")
        write(key, base64.b64encode(secrets.token_bytes(32)) + b"\n", 0o600, keep=True)
    app = config / "telegram-app.env"
    write(app, b"# Supply TELEGRAM_API_ID and TELEGRAM_API_HASH here, one NAME=value per line.\n", 0o600, keep=True)
    return key, app


def install(bb_user, origin, instance=None):
    if sys.platform != "linux" or os.geteuid() != 0:
        raise SetupError("Run this host step as a server administrator (root) on Linux with systemd.")
    if (not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]*", bb_user)
            or bb_user == NAME or bb_user.startswith(NAME + "-")):
        raise SetupError("--bb-user must name the account running the BB server, not the Telegram service.")
    try:
        client = pwd.getpwnam(bb_user)
    except KeyError as exc:
        raise SetupError(f"BB system account {bb_user} does not exist on this server.") from exc
    if client.pw_uid == 0:
        raise SetupError("Run BB under its own unprivileged system account before enabling Telegram integration.")

    config = HOST / "etc/vallis-integrations"
    directory(config, 0o700)
    lock_path = config / ".telegram-install.lock"
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600), "wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return install_locked(client, origin, config, instance)


def managed_unit(path):
    if not regular(path):
        return None
    text = path.read_text()
    if MANAGED not in text.splitlines():
        raise SetupError(f"{path.name} is not managed by this installer; it was not changed.")
    return text


def legacy_binding(units, config):
    # Recognize the pre-multi-instance layout before it has a per-UID record.
    legacy = units / SOCKET
    if not regular(legacy):
        return None, None
    owners = re.findall(r"^SocketUser=(.+)$", legacy.read_text(), re.M)
    wizard = config / "telegram-wizard.env"
    origins = (re.findall(r"^VALLIS_TG_PUBLIC_ORIGIN=(.+)$", wizard.read_text(), re.M)
               if regular(wizard, mode=0o600) else [])
    return next(iter(owners), None), next(iter(origins), None)


def available_port(reserved):
    # The installer lock excludes other installs; bind checks for unrelated listeners.
    # Once allocated, the port is kept on reruns, even while the instance is stopped.
    for port in range(WIZARD_PORT + 1, WIZARD_PORT + 1001):
        if port not in reserved:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                try:
                    listener.bind(("127.0.0.1", port))
                except OSError:
                    continue
                return port
    raise SetupError("No free loopback wizard port in 18342–19341.")


def instance_files(instance):
    if instance is None:
        return SOCKET, SERVICE, "vallis-integrations/telegram", "/run/vallis-integrations/telegram.sock"
    unit = f"{NAME}@{instance}"
    return (unit + ".socket", unit + ".service", f"vallis-integrations/telegram-instances/{instance}",
            f"/run/vallis-integrations/telegram-{instance}.sock")


def client_record(client, origin, instance, public, units, config):
    target = public / f"{client.pw_uid}.json"
    port = WIZARD_PORT if instance is None else None
    reserved = {WIZARD_PORT}
    for path in public.glob("*.json"):
        regular(path, mode=0o644)
        try:
            record = json.loads(path.read_text())
            name, other_port, other_origin = record["instance"], record["wizardPort"], record["publicOrigin"]
            if name is not None:
                instance_name(name)
            if type(other_port) is not int or not (1 <= other_port <= 65535):
                raise ValueError("bad port")
        except (ValueError, KeyError, TypeError, argparse.ArgumentTypeError) as exc:
            raise SetupError(f"Invalid client binding at {path}; review it before rerunning setup.") from exc
        if path == target:
            if name != instance:
                raise SetupError(f"The BB UID {client.pw_uid} is already bound to another Telegram instance.")
            port = other_port
        else:
            if name == instance:
                raise SetupError(f"Telegram instance {instance or NAME} already belongs to another client.")
            if other_origin == origin:
                raise SetupError(f"The HTTPS origin {origin} already belongs to another Telegram instance.")
        reserved.add(other_port)
    if instance is not None:
        legacy_user, legacy_origin = legacy_binding(units, config)
        try:
            legacy_uid = pwd.getpwnam(legacy_user).pw_uid if legacy_user else None
        except KeyError:
            legacy_uid = None
        if legacy_user == client.pw_name or legacy_uid == client.pw_uid:
            raise SetupError("This BB account already has the legacy instance; rerun without --instance.")
        if legacy_origin == origin:
            raise SetupError(f"The HTTPS origin {origin} already belongs to the legacy Telegram instance.")
    _, service_id, state_rel, socket_path = instance_files(instance)
    config_path = "/etc/vallis-integrations" + (f"/telegram-instances/{instance}" if instance else "")
    return target, dict(instance=instance, socketPath=socket_path, publicOrigin=origin,
                        wizardPort=port or available_port(reserved),
                        protectedPaths=[f"/var/lib/{state_rel}", config_path, f"/run/credentials/{service_id}"])


def unit_files(units, client_name, instance, release):
    source = PACKAGE / "telegram-account/systemd"
    socket_id, service_id, _, _ = instance_files(instance)
    if instance is None:
        service = (source / SERVICE).read_text().replace("@BB_USER@", client_name).replace("@RELEASE@", str(release))
        listener = (source / SOCKET).read_text().replace("@BB_USER@", client_name)
        return [(units / socket_id, listener)], [(units / service_id, service)]
    socket_template, service_template = f"{NAME}@.socket", f"{NAME}@.service"
    return ([(units / socket_template, (source / socket_template).read_text()),
             (units / (socket_id + ".d") / "10-vallis.conf", f"{MANAGED}\n[Socket]\nSocketUser={client_name}\n")],
            [(units / service_template, (source / service_template).read_text()),
             (units / (service_id + ".d") / "10-vallis.conf",
              f"{MANAGED}\n[Service]\nEnvironment=VALLIS_TG_CLIENT_USER={client_name}\n"
              f"WorkingDirectory={release}\nExecStart={release}/venv/bin/python -EsB -m service.main\n")])


def install_locked(client, origin, config, instance):
    units = HOST / "etc/systemd/system"
    socket_id, service_id, state_rel, _ = instance_files(instance)
    if instance is None:
        installed = managed_unit(units / socket_id)
        if installed is not None and f"SocketUser={client.pw_name}" not in installed.splitlines():
            raise SetupError(f"{socket_id} already belongs to another client. Use --instance for a new instance.")
    else:
        for unit in (socket_id, service_id):
            if regular(units / unit):
                raise SetupError(f"{unit} overrides the shared template; it was not changed.")
        for unit in (f"{NAME}@.socket", f"{NAME}@.service"):
            managed_unit(units / unit)
        for unit in (socket_id, service_id):
            dropin = units / (unit + ".d")
            if dropin.exists() or dropin.is_symlink():
                directory(dropin, 0o755)
                prior = managed_unit(dropin / "10-vallis.conf")
                if unit == socket_id and prior is not None and f"SocketUser={client.pw_name}" not in prior.splitlines():
                    raise SetupError(f"{socket_id} already belongs to another client.")
    public = HOST / CLIENT_DIR
    directory(public, 0o755)
    binding, record = client_record(client, origin, instance, public, units, config)
    account = service_account(NAME if instance is None else f"{NAME}-{instance}")
    if account.pw_uid == client.pw_uid or (public / f"{account.pw_uid}.json").exists():
        raise SetupError("BB and the Telegram service must run under different UIDs.")
    # Reserve the UID, origin and port before creating private files, including on an incomplete first run.
    write(binding, (json.dumps(record, sort_keys=True) + "\n").encode(), 0o644)
    if instance is not None:
        instances = config / "telegram-instances"
        directory(instances, 0o700)
        config = instances / instance
        directory(config, 0o700)
    directory(HOST / "var/lib/vallis-integrations", 0o755)
    state = HOST / "var/lib" / state_rel
    if instance is not None:
        directory(state.parent, 0o755)
    directory(state, 0o700, (account.pw_uid, account.pw_gid))
    key, app = credentials(config, state)
    root = HOST / "opt/vallis-integrations"
    directory(root, 0o755)
    releases = root / "telegram-releases"
    directory(releases, 0o755)
    release = install_runtime(releases)
    check = (
        "from pathlib import Path; from service.app_credentials import load_app_credentials; "
        "from service.crypto_store import load_key_file; import sys; "
        "load_key_file(Path(sys.argv[1])); load_app_credentials(Path(sys.argv[2]))"
    )
    try:
        run(release / "venv/bin/python", "-EsB", "-c", check, key, app, cwd=release, stderr=subprocess.DEVNULL)
        configured = True
    except subprocess.CalledProcessError:
        configured = False
    socket_files, service_files = unit_files(units, client.pw_name, instance, release)
    if instance is not None:
        for unit in (socket_id, service_id):
            directory(units / (unit + ".d"), 0o755)
    socket_changes = [write(path, text.encode(), 0o644) for path, text in socket_files]
    for path, text in service_files:
        write(path, text.encode(), 0o644)
    port = record["wizardPort"]
    wizard = (f"VALLIS_TG_PUBLIC_ORIGIN={origin}\nVALLIS_TG_WIZARD_HOST=127.0.0.1\n"
              f"VALLIS_TG_WIZARD_PORT={port}\n")
    write(config / "telegram-wizard.env", wizard.encode(), 0o600)
    status = HOST / "usr/local/bin/vallis-tg-status"
    write(status, (PACKAGE / "deploy/telegram-integration/vallis-tg-status").read_bytes(), 0o755)
    # Reload even on an identical rerun to recover if a previous run wrote the units but could not reload systemd.
    systemctl("daemon-reload")
    print(f"Caddy (add this site manually):\n{origin.removeprefix('https://')} {{\n    reverse_proxy 127.0.0.1:{port}\n}}", flush=True)
    if not configured:
        raise SetupError(f"Credentials are not ready. Set TELEGRAM_API_ID and TELEGRAM_API_HASH in {app} "
                         f"(root:root, 0600) and check {key}, then rerun this step. No socket activation was requested.")
    # Remember what completed successfully, so a failed reload/restart can be retried.
    # Use file metadata, not credential contents or hashes, for changes to credentials.
    socket_digest = hashlib.sha256("\n".join(text for _, text in socket_files).encode()).hexdigest()
    stamp = config / ".telegram-applied"
    previous = stamp.read_text().splitlines() if regular(stamp, mode=0o600) else []
    revisions = [(p.stat().st_ino, p.stat().st_mtime_ns) for p in (key, app)]
    service_digest = hashlib.sha256(("\n".join(text for _, text in service_files) + wizard + repr(revisions)).encode()).hexdigest()
    restart_socket = any(socket_changes) or (previous and previous[0] != socket_digest)
    if restart_socket and subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", socket_id]).returncode == 0:
        systemctl("stop", service_id, socket_id)
    systemctl("enable", "--now", socket_id)
    if not restart_socket and previous != [socket_digest, service_digest]:
        systemctl("try-restart", service_id)
    # A local health request as BB both checks the actual peer UID and starts the wizard through socket activation.
    run("/usr/sbin/runuser", "-u", client.pw_name, "--", status)
    write(stamp, f"{socket_digest}\n{service_digest}\n".encode(), 0o600)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="setup.py telegram-integration", description=__doc__)
    parser.add_argument("--bb-user", required=True, help="Linux user running the BB server and plugin")
    parser.add_argument("--public-origin", required=True, type=public_origin, help="public HTTPS origin of Telegram setup")
    parser.add_argument("--instance", type=instance_name, help="installation name; omit for the legacy single instance")
    args = parser.parse_args(argv)
    try:
        install(args.bb_user, args.public_origin, args.instance)
    except (OSError, SetupError, subprocess.CalledProcessError) as error:
        print(f"Telegram integration: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
