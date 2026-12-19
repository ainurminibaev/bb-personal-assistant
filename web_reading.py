"""Install the platform's public-page readers without installing OS packages."""
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


ENGINES = ("obscura", "obscura-stealth")
MARKER = ".vallis-source"


def _skills(home):
    codex = home / ".agents" / "skills" / "web-reading"
    claude = home / ".claude" / "skills" / "web-reading"
    link = os.path.relpath(codex, claude.parent)
    if codex.is_symlink() or (codex.exists() and not (codex / MARKER).is_file()):
        raise ValueError(f"not replacing the account's own skill at {codex}")
    if (claude.is_symlink() or claude.exists()) and not (claude.is_symlink() and os.readlink(claude) == link):
        raise ValueError(f"not replacing the account's own skill at {claude}")
    return codex, claude, link


def _atomic_copy(source, destination, mode):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".vallis-web-") as temp:
        copy = Path(temp) / destination.name
        shutil.copyfile(source, copy)
        copy.chmod(mode)
        copy.replace(destination)


def _extract_libs(base, libs, packages, run):
    libs.mkdir()
    if not packages:
        return
    debs = base / "debs"
    debs.mkdir()
    run("apt-get", "download", *packages, cwd=debs, timeout=300)
    for deb in debs.glob("*.deb"):
        run("dpkg-deb", "-x", deb, debs / "root", timeout=60)
    for lib in (debs / "root").glob("**/*.so*"):
        if lib.is_file() and not (libs / lib.name).exists():
            shutil.copy2(lib, libs / lib.name)


def _obscura(base, stage, spec, download):
    for engine in ENGINES:
        flavor = "-stealth" if engine.endswith("-stealth") else ""
        archive = base / f"{engine}.tgz"
        url = (f"https://github.com/h4ckf0r0day/obscura/releases/download/v{spec['obscura']}/"
               f"obscura-x86_64-linux{flavor}.tar.gz")
        download(url, spec["sha256"][engine], archive)
        with tarfile.open(archive, "r:gz") as tar:
            members = [m for m in tar if m.isfile() and Path(m.name).name == "obscura"]
            if len(members) != 1:
                raise ValueError(f"unexpected contents of {engine} archive")
            with tar.extractfile(members[0]) as data, (stage / engine).open("wb") as out:
                shutil.copyfileobj(data, out)
        (stage / engine).chmod(0o755)


def install(tool, account, package, bin_dir, packages, download):
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        return "web-reading-browsers: this release pins Linux x86-64 builds only"
    if account.other:
        return "web-reading-browsers: run the setup as the installation's own account"
    launcher = package / tool["path"]
    source = launcher.parent
    revision = tool["check"][1]
    root = account.home / ".local" / "share" / "vallis" / "web-reading"
    current, release = root / "current", root / revision
    target = bin_dir / launcher.name

    def run(*cmd, timeout=600, cwd=None):
        done = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout, cwd=cwd)
        if done.returncode:
            raise ValueError((done.stderr or done.stdout).strip()[-1500:] or f"{cmd[0]}: exit {done.returncode}")

    try:
        entry = runpy.run_path(str(launcher))
        entry["manager"]()  # do not fetch archives if there is no user manager
        codex, claude, link = _skills(account.home)
        root.mkdir(parents=True, exist_ok=True)
        if current.exists() and not current.is_symlink():
            raise ValueError(f"not replacing {current}: expected a managed link")
        if not release.exists():
            with tempfile.TemporaryDirectory(dir=root, prefix=".install-") as temp:
                base = Path(temp)
                stage = base / "bundle"
                stage.mkdir(mode=0o755)
                run(sys.executable, "-m", "venv", stage / "venv")
                python = stage / "venv" / "bin" / "python"
                run("env", "PIP_CONFIG_FILE=/dev/null", python, "-m", "pip", "--isolated",
                    "--disable-pip-version-check", "install", "--index-url", "https://pypi.org/simple",
                    "--only-binary=:all:", "--no-cache-dir", "-r", source / "requirements.txt")
                run("env", f"PLAYWRIGHT_BROWSERS_PATH={stage / 'chromium'}", python, "-m", "patchright",
                    "install", "chromium")
                _extract_libs(base, stage / "libs", packages(), run)
                _obscura(base, stage, tool["web_reading"], download)
                shutil.copyfile(launcher, stage / "worker.py")
                (stage / "revision").write_text(revision + "\n", encoding="utf-8")
                if entry["scoped"](stage, "check"):
                    raise ValueError("staged browsers failed the capped startup check; old release kept")
                stage.rename(release)
        if (release / "revision").read_text().strip() != revision:
            raise ValueError(f"unexpected existing release at {release}")
        if (release / "worker.py").read_bytes() != launcher.read_bytes():  # a new launcher, the same browsers
            _atomic_copy(launcher, release / "worker.py", 0o644)
        _atomic_copy(source / "SKILL.md", codex / "SKILL.md", 0o644)
        (codex / MARKER).write_text("Vallis platform: deploy/web-reading/SKILL.md\n", encoding="utf-8")
        claude.parent.mkdir(parents=True, exist_ok=True)
        if not claude.is_symlink():
            claude.symlink_to(link)
        _atomic_copy(launcher, target, 0o755)
        if current.resolve() != release:
            with tempfile.TemporaryDirectory(dir=root, prefix=".link-") as temp:
                symlink = Path(temp) / "current"
                symlink.symlink_to(release.name)
                symlink.replace(current)
        run(target, *tool["check"], timeout=10)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        return f"web-reading-browsers: {error}"
    return None


def prepare_user_manager(account):
    """Explicit administrator step for a system account; never grant sudo to the agent."""
    if os.getuid() != 0:
        raise ValueError("run this step as an administrator")
    if account.uid == 0:
        return "root installation uses the system manager with DynamicUser; no linger change"
    config = account.home / ".config" / "systemd" / "user"
    units = sorted(str(p.relative_to(config)) for p in config.rglob("*") if p.is_file() or p.is_symlink())
    if units:
        raise ValueError(f"not enabling linger for {account.name}; review existing user units: {', '.join(units)}")
    bus = Path("/run/user") / str(account.uid) / "bus"
    marker = Path("/var/lib/systemd/linger") / account.name
    if marker.is_file() and bus.exists():
        return f"{account.name}: linger and user manager already ready; no change"
    preexisting = marker.is_file()
    subprocess.run(["loginctl", "enable-linger", account.name], check=True, timeout=30)
    import time
    for _ in range(50):
        if bus.exists():
            return f"{account.name}: user manager ready; rollback: loginctl disable-linger {account.name}"
        time.sleep(0.2)
    if not preexisting:
        subprocess.run(["loginctl", "disable-linger", account.name], check=True, timeout=30)
    raise ValueError(f"{account.name}: user manager did not start")
