"""Who changes what in a copy of the organization: its setup — the owner; the texts of rules and skills — a person with access too;
ordinary documents — everyone in the conversation. By hand or through git, the same."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_guest_thread_guard  # noqa: E402

GUARD = Path(__file__).resolve().parent.parent / "hooks/guest-thread-guard.py"
ROLE = "employees/anna"
SETUP = ["organization.yml", *(f"{ROLE}/{name}" for name in (
    "employee.yml", "passport.yml", "capabilities.yml", "guest-tools.json", "channels.json", "local/modules.yml", "local/mcp-managed.json", "local/catalog-managed.json"))]
FILES = [*SETUP, "shared/AGENTS.md", "shared/skills/plan/SKILL.md", f"{ROLE}/AGENTS.md", f"{ROLE}/skills/letter/SKILL.md", f"{ROLE}/docs/a.md", f"{ROLE}/.bb/keep"]
OUTSIDER = {"said": "tools_asked_by_outsider: …"}
ENTITLED = {"people": [{"id": 102, "name": "Мира"}]}
OWNER = {"people": [{"id": 5, "name": "Анна", "owner": True}]}


class OrganizationsSetup(unittest.TestCase):
    Base = test_guest_thread_guard.GuestGuard
    hook_result, bridge_says, bridge_rows = Base.hook_result, Base.bridge_says, Base.bridge_rows

    def setUp(self):
        self.Base.setUp(self)
        self.top = os.path.join(self.dir, "acct/org")
        self.role = os.path.join(self.top, ROLE)
        for name in FILES:
            path = Path(self.top, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}\n" if name.endswith("json") else "x: 1\n")
        for agent in (".claude", ".agents"):
            os.makedirs(os.path.join(self.role, agent, "skills"))
            os.symlink("../../skills/letter", os.path.join(self.role, agent, "skills/letter"))
        bare = os.path.join(self.dir, "bare.git")
        subprocess.run(["git", "init", "-q", "-b", "main", "--bare", bare], check=True)
        self.git("init", "-q", "-b", "main")
        Path(self.top, ".git/info/exclude").write_text("local/\n.bb/\n")
        self.git("add", "-A"), self.git("commit", "-qm", "1"), self.git("remote", "add", "origin", bare), self.git("push", "-q", "-u", "origin", "main")
        self.git("remote", "set-head", "origin", "main")
        self.branch("setup", "organization.yml"), self.branch("words", "shared/AGENTS.md"), self.branch("papers", f"{ROLE}/docs/a.md")
        shutil.copy(GUARD, self.hook)
        db = sqlite3.connect(self.data + "/bb.db")
        db.executescript("create table project_sources(project_id text,path text,is_default int default 1); create table environments(id text,path text);"
                         "alter table threads add column environment_id text")
        db.execute("insert into project_sources(project_id,path) values('proj_team',?)", (self.role,))
        db.execute("insert into environments values('g',?)", (self.role,))
        db.execute("update threads set environment_id='g'")
        db.commit(), db.close()
        self.bridge_rows({"rights:5:group:-100": {"memory": "separate", "workingTools": True, "data": "internal"}})

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.org", "-C", self.top, *args], capture_output=True, check=True)

    def branch(self, name, file):
        self.git("checkout", "-q", "-b", name)
        with open(os.path.join(self.top, file), "a") as f:
            f.write("y: 2\n")
        self.git("commit", "-qam", name), self.git("push", "-q", "origin", name), self.git("checkout", "-q", "main")

    def check(self, commands, outsider, entitled, tool="Bash"):
        """Every command from the employee's folder, in a turn of an outsider and of a person with access: is it refused."""
        for who, refused in ((OUTSIDER, outsider), (ENTITLED, entitled)):
            with self.bridge_says(**who), ThreadPoolExecutor(4) as pool:
                said = list(pool.map(lambda one: self.hook_result("s-group", {"command": one}, cwd=self.role, tool=tool), commands))
            for one, r in zip(commands, said):
                with self.subTest(one, entitled=who is ENTITLED):
                    self.assertEqual(r.returncode, 2 if refused else 0, r.stderr)
        return [r.stderr for r in said]

    def test_the_setup_is_changed_by_the_owner_only(self):
        self.check([f"echo x >> ../../{name}" for name in SETUP] + ["sed -i s/1/2/ employee.yml", "rm -rf local", "git merge setup"], True, True)

    def test_who_owns_the_bot_is_not_said_from_a_conversation_with_people(self):
        command = "bb telegram-projects expect-owner --id 5 --name x"
        self.check([command, "bb telegram-projects expect-owner --first-to-send"], True, True)
        self.assertEqual(self.hook_result("s-owner", {"command": command}, cwd=self.role).returncode, 0)

    def test_another_working_copy_is_everyones_before_anyone_works_there(self):
        copy = os.path.join(self.dir, "acct/second")
        shutil.copytree(self.top, copy)
        hooks = Path(copy, ROLE, ".bb/hooks")
        hooks.mkdir(parents=True), shutil.copy(GUARD, hooks)
        db = sqlite3.connect(self.data + "/bb.db")
        db.execute("insert into project_sources(project_id,path) values('proj_second',?)", (os.path.join(copy, ROLE),)), db.commit(), db.close()
        # its rules and skills are another project's from here: they too change only when the owner asks
        self.check([f"echo x >> {copy}/{name}" for name in ("organization.yml", *(f"{ROLE}/{one}" for one in ("employee.yml", "AGENTS.md", "skills/letter/SKILL.md")))], True, True)
        self.check([f"cat {copy}/{ROLE}/employee.yml"], False, False)

    def test_a_patch_to_the_setup_is_the_same_change(self):
        self.check(["*** Begin Patch\n*** Update File: employee.yml\n@@\n-x: 1\n+x: 2\n*** End Patch"], True, True, "apply_patch")

    def test_the_owner_changes_it_in_a_private_chat(self):
        r = self.hook_result("s-owner", {"command": "echo x >> ../../organization.yml"}, cwd=self.role)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_setup_is_read_and_copied_by_everyone(self):
        self.check(["cat ../../organization.yml", "grep x employee.yml > docs/found.txt", "cp passport.yml docs/passport-copy.txt", "echo x > docs/organization.yml",
                    "git log -3 -- ../../organization.yml", "git diff main setup"], False, False)

    def test_the_texts_of_skills_go_by_the_word_of_a_person_with_access(self):
        self.check(["echo x >> skills/letter/SKILL.md", "echo x >> .claude/skills/letter/SKILL.md", "echo x >> ../../shared/skills/plan/SKILL.md",
                    "for f in skills/*/SKILL.md; do sed -i s/1/2/ $f; done", "git merge words", "cp -r docs/new skills/"], True, False)
        self.check(["cat skills/letter/SKILL.md > docs/copy.md", "mkdir -p outputs/skills && echo x > outputs/skills/SKILL.md"], False, False)

    def test_a_branch_nobody_has_seen_yet_is_fetched_first(self):
        said = self.check(["git pull origin later", "git fetch origin later && git merge FETCH_HEAD"], True, True)
        for one in said:
            self.assertIn("git fetch origin <branch>", one)
        self.check(["git fetch origin papers", "git merge papers", "git merge origin/papers", "git pull"], False, False)

    def test_what_git_leaves_out_is_not_cleaned_in_a_common_folder(self):
        self.check(["git clean -fdx", "git clean -fdX", "git clean -xdf ../..", "git -C ../.. clean -d -f -x", "git clean -fdx local", "git clean -fdx '*'"], True, True)
        self.check(["git clean -fd", "git clean -ndx", "git clean -fdx docs", "git clean -fd -e x"], False, False)

    def test_a_conversation_cleans_its_own_folder_but_not_the_employees(self):
        guard = Path(self.role, ".bb/hooks/guest-thread-guard.py")
        guard.parent.mkdir(), shutil.copy(self.hook, guard), shutil.copy(Path(self.hook).with_suffix(".json"), guard.with_suffix(".json"))
        self.hook = str(guard)
        own = os.path.join(self.dir, "conversations/group-100")
        os.makedirs(own)
        Path(own, ".vallis-conversation.json").write_text(json.dumps({"installation": self.role}))
        db = sqlite3.connect(self.data + "/bb.db")
        db.execute("update environments set path=?", (own,)), db.commit(), db.close()
        employees, self.role = self.role, own
        self.check(["git clean -fdx", "git clean -fdx ."], False, False)
        self.check([f"git -C {employees} clean -fdx", f"git clean -fdx {employees}"], True, True)


if __name__ == "__main__":
    unittest.main()
