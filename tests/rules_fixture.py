"""An organization repository with two employees, a working copy of one of them, and the schedule switched on."""
import io, os, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import organization  # noqa: E402
import rules_update as ru  # noqa: E402


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class RulesCase(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.tmp = Path(place.name).resolve()
        home = patch.dict(os.environ, {"CODEX_HOME": str(self.tmp / "codex-home")})
        home.start()
        self.addCleanup(home.stop)
        self.source = self.tmp / "source"
        self.source.mkdir()
        git("init", "-q", "-b", "main", cwd=self.source)
        write(self.source / "organization.yml", "name: Example\ntimezone: Europe/Moscow\nemployees: [alpha, beta]\n")
        write(self.source / "shared/AGENTS.md", "# Rules\nold rule\n")
        os.symlink("shared/AGENTS.md", self.source / "AGENTS.md")
        write(self.source / "CLAUDE.md", "@AGENTS.md\n")
        for name in ("alpha", "beta"):
            write(self.source / f"employees/{name}/employee.yml", "kind: employee\n")
            write(self.source / f"employees/{name}/AGENTS.md", f"# {name}\n[how](playbooks/board.md)\n")
            write(self.source / f"employees/{name}/playbooks/board.md", "board\n")
        write(self.source / "employees/beta/playbooks/gone.md", "to be removed\n")
        self.commit("first")
        self.copy = self.install("copy")
        self.state = self.enable(self.copy)

    # -- helpers
    def commit(self, message):
        git("add", "-A", cwd=self.source)
        git("commit", "-q", "-m", message, cwd=self.source)
        return git("rev-parse", "HEAD", cwd=self.source)

    def publish(self, files, message="next"):
        for path, text in files.items():
            if text is None:
                (self.source / path).unlink()
            else:
                write(self.source / path, text)
        return self.commit(message)

    def install(self, folder):
        copy = self.tmp / folder
        organization.checkout(self.source.as_uri(), copy, "beta")
        links, _ = organization.link_skills(copy, "beta")
        organization.exclude_installation_files(copy, "beta", links)
        return copy

    def enable(self, *copies):
        state = str(self.tmp / "state")
        with redirect_stdout(io.StringIO()):
            ru.main(["--state", state, "enable", "--employee", "beta", "--main-protected", "tester, today",
                     *[x for c in copies for x in ("--copy", str(c))]])
        return state

    def run_pass(self, now=None):
        return ru.run(ru.State(self.state), now=now)

    def row(self, copy=None):
        return ru.State(self.state).data["copies"][str(copy or self.copy)]

    def head(self, copy=None):
        return git("rev-parse", "HEAD", cwd=copy or self.copy)

    def rule(self, copy=None):
        return ((copy or self.copy) / "AGENTS.md").read_text(encoding="utf-8")

    def clean(self, copy=None):
        self.assertEqual(git("status", "--porcelain", cwd=copy or self.copy), "")
