"""С146: the organization's rules reach the working copies by themselves: whole files, nobody's edits lost, one message."""
import io, json, sys, unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules_fixture import RulesCase, git, ru, write  # noqa: E402


class RulesUpdate(RulesCase):
    # -- the usual way
    def test_new_commit_is_applied_and_nothing_is_said(self):
        self.assertEqual(self.run_pass(), [])
        new = self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n", "employees/beta/playbooks/new.md": "new\n",
                            "employees/beta/playbooks/gone.md": None, "employees/alpha/AGENTS.md": "# alpha 2\n",
                            "shared/skills/report/SKILL.md": "---\nname: report\n---\n"})
        self.assertEqual(self.run_pass(), [])
        self.assertEqual(self.head(), new)
        self.assertIn("new rule", self.rule())
        self.assertTrue((self.copy / "AGENTS.md").is_symlink())
        self.assertTrue((self.copy / "employees/beta/playbooks/new.md").is_file())
        self.assertFalse((self.copy / "employees/beta/playbooks/gone.md").exists())
        self.assertFalse((self.copy / "employees/alpha").exists(), "another employee's files stay off the server")
        self.assertTrue((self.copy / "employees/beta/.agents/skills/report/SKILL.md").is_file(), "a new skill is linked")
        self.clean()
        self.assertEqual(git("branch", "--show-current", cwd=self.copy), "main")

    def test_every_copy_is_updated_also_a_worktree_on_its_own_branch(self):
        second = self.install("second")
        worktree = self.tmp / "worktree"
        git("worktree", "add", "-q", "-b", "talks", str(worktree), "HEAD", cwd=second)
        self.state = self.enable(self.copy, second, worktree)
        new = self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.assertEqual(self.run_pass(), [])
        for copy in (self.copy, second, worktree):
            self.assertEqual(self.head(copy), new)
            self.assertIn("new rule", self.rule(copy))
        self.assertEqual(git("branch", "--show-current", cwd=worktree), "talks")

    # -- what stops it
    def stopped(self, kind, now=None):
        """The copy is on the old version; the coordinator hears it once."""
        before = self.head()
        said = self.run_pass(now)
        self.assertEqual(len(said), 1, said)
        self.assertEqual(self.row()["problem"]["kind"], kind)
        self.assertEqual(self.run_pass(), [], "the same case is not told twice")
        self.assertEqual(self.head(), before)
        self.assertIn("old rule", self.rule())
        return said[0]

    def test_an_edited_file_stops_the_update_and_stays(self):
        file = self.copy / "employees/beta/AGENTS.md"
        write(file, "# beta by hand\n")
        new = self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.assertIn("employees/beta/AGENTS.md", self.stopped("edited"))
        self.assertEqual(file.read_text(), "# beta by hand\n")
        write(self.copy / "employees/beta/playbooks/board.md", "one more edit\n")
        self.assertEqual(self.run_pass(), [], "a growing edit is the same case")
        git("checkout", "--", ".", cwd=self.copy)
        said = self.run_pass()
        self.assertEqual(len(said), 1)
        self.assertIn("снова обновляются", said[0])
        self.assertEqual(self.head(), new)
        self.assertEqual(self.run_pass(), [])

    def test_a_deleted_or_staged_file_is_an_edit_too(self):
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        (self.copy / "employees/beta/playbooks/board.md").unlink()
        self.stopped("edited")
        git("checkout", "--", ".", cwd=self.copy)
        write(self.copy / "employees/beta/draft.md", "draft\n")
        git("add", "employees/beta/draft.md", cwd=self.copy)
        self.run_pass()
        self.assertEqual(self.row()["problem"]["kind"], "edited")
        self.assertEqual((self.copy / "employees/beta/draft.md").read_text(), "draft\n")

    def test_foreign_files_do_not_matter_until_a_new_file_needs_their_place(self):
        write(self.copy / "employees/beta/notes.txt", "mine\n")
        new = self.publish({"employees/beta/playbooks/board.md": "board 2\n"})
        self.assertEqual(self.run_pass(), [])
        self.assertEqual(self.head(), new)
        self.publish({"employees/beta/notes.txt": "from the repository\n", "employees/beta/playbooks/z.md": "z\n"})
        self.assertIn("notes.txt", self.stopped("in_the_way"))
        self.assertEqual((self.copy / "employees/beta/notes.txt").read_text(), "mine\n")
        self.assertFalse((self.copy / "employees/beta/playbooks/z.md").exists())

    def test_own_commits_are_neither_merged_nor_rewritten(self):
        write(self.copy / "employees/beta/playbooks/own.md", "own\n")
        git("add", "-A", cwd=self.copy)
        git("commit", "-q", "-m", "own", cwd=self.copy)
        self.assertEqual(self.run_pass(), [], "nothing new in main: nothing to say")
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.stopped("own_commits")

    def test_a_broken_version_is_not_applied_and_the_next_commit_is_checked_again(self):
        broken = {
            "yaml": {"employees/beta/employee.yml": "kind: employee\ndescription: one: two: three\n"},
            "role": {"employees/beta/AGENTS.md": None},
            "empty": {"shared/AGENTS.md": "\n"},
            "link": {"employees/beta/AGENTS.md": "# beta\n[how](playbooks/nowhere.md)\n"},
            "removed target": {"employees/beta/playbooks/board.md": None},
            "conflict": {"shared/AGENTS.md": "# Rules\n<<<<<<< ours\na\n=======\nb\n>>>>>>> theirs\n"},
            "skill": {"shared/skills/report/SKILL.md": "no header\n"},
            "size": {"shared/AGENTS.md": "# Rules\n" + "x" * 40000 + "\n"},
            "secret": {"shared/AGENTS.md": "# Rules\ntoken ghp_" + "a1B2" * 9 + "\n"},
        }
        for number, (name, files) in enumerate(broken.items()):
            with self.subTest(name):
                self.publish(files, name)
                said = self.stopped("invalid")
                self.assertNotIn("ghp_", said)
                git("revert", "--no-edit", "HEAD", cwd=self.source)
                good = self.publish({"employees/beta/playbooks/count.md": f"{number}\n"})
                self.assertIn("снова обновляются", self.run_pass()[0])
                self.assertEqual(self.head(), good)

    def test_what_was_wrong_before_does_not_hold_the_new_version(self):
        write(self.source / "employees/beta/AGENTS.md", "# beta\n[old](../../elsewhere/file.md)\n[mine](local/n.md)\n")
        old = self.commit("a link that leads nowhere")
        git("fetch", "-q", "origin", cwd=self.copy)
        git("merge", "-q", "--ff-only", old, cwd=self.copy)
        new = self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.assertEqual(self.run_pass(), [])
        self.assertEqual(self.head(), new)

    def test_a_link_to_a_file_kept_only_on_the_server_is_fine(self):
        write(self.copy / "employees/beta/local/custom.md", "local\n")
        new = self.publish({"employees/beta/AGENTS.md": "# beta\n[custom](local/custom.md)\n"})
        self.assertEqual(self.run_pass(), [])
        self.assertEqual(self.head(), new)

    def test_no_connection_is_told_after_an_hour_once(self):
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        away = self.tmp / "away"
        self.source.rename(away)
        self.assertEqual(self.run_pass(now=1000), [])
        self.assertEqual(self.run_pass(now=1000 + 3000), [])
        self.assertEqual(len(self.run_pass(now=1000 + 3600)), 1)
        self.assertEqual(self.run_pass(now=1000 + 9000), [])
        away.rename(self.source)
        self.assertEqual(len(self.run_pass(now=1000 + 9300)), 1)
        self.assertIn("new rule", self.rule())

    def test_one_stopped_copy_does_not_hold_the_others(self):
        second = self.install("second")
        self.state = self.enable(self.copy, second)
        write(self.copy / "shared/AGENTS.md", "by hand\n")
        new = self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.assertEqual(len(self.run_pass()), 1)
        self.assertEqual(self.head(second), new)

    def test_hands_off_and_pause(self):
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        write(self.copy / ".bb/hands-off", "")
        self.assertEqual(self.run_pass(), [])
        self.assertIn("old rule", self.rule())
        (self.copy / ".bb/hands-off").unlink()
        with redirect_stdout(io.StringIO()):
            ru.main(["--state", self.state, "pause"])
        self.run_pass()
        self.assertIn("old rule", self.rule())
        with redirect_stdout(io.StringIO()):
            ru.main(["--state", self.state, "resume"])
        self.run_pass()
        self.assertIn("new rule", self.rule())

    # -- the way back
    def test_rollback_returns_the_previous_version_and_waits(self):
        old = self.head()
        new = self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n", "employees/beta/playbooks/new.md": "new\n",
                            "employees/beta/playbooks/gone.md": None})
        self.run_pass()
        write(self.copy / "employees/beta/playbooks/board.md", "an edit of another file\n")
        out = io.StringIO()
        with redirect_stdout(out):
            ru.main(["--state", self.state, "rollback"])
        self.assertIn(old[:7], out.getvalue())
        self.assertEqual(self.head(), old)
        self.assertIn("old rule", self.rule())
        self.assertTrue((self.copy / "employees/beta/playbooks/gone.md").is_file())
        self.assertFalse((self.copy / "employees/beta/playbooks/new.md").exists())
        self.assertEqual((self.copy / "employees/beta/playbooks/board.md").read_text(), "an edit of another file\n")
        self.assertEqual(self.run_pass(), [])
        self.assertEqual(self.head(), old, "nothing comes back until resume")
        git("checkout", "--", ".", cwd=self.copy)
        with redirect_stdout(io.StringIO()):
            ru.main(["--state", self.state, "resume"])
        self.run_pass()
        self.assertEqual(self.head(), new)

    def test_rollback_stops_when_an_edit_is_in_its_way(self):
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.run_pass()
        write(self.copy / "shared/AGENTS.md", "by hand\n")
        lines = ru.rollback(ru.State(self.state))
        self.assertIn("не тронута", lines[0])
        self.assertEqual((self.copy / "shared/AGENTS.md").read_text(), "by hand\n")

    # -- the switch
    def test_it_is_off_until_main_is_said_to_be_protected(self):
        state = str(self.tmp / "other")
        for words in ([], ["--main-protected", " "]):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                ru.main(["--state", state, "enable", "--employee", "beta", "--copy", str(self.copy), *words])
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        with redirect_stdout(io.StringIO()) as out:
            ru.main(["--state", state, "run"])
        self.assertEqual(out.getvalue(), "")
        self.assertIn("old rule", self.rule())

    def test_events_have_growing_numbers_for_the_reader(self):
        write(self.copy / "shared/AGENTS.md", "by hand\n")
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.run_pass()
        git("checkout", "--", ".", cwd=self.copy)
        self.run_pass()
        with redirect_stdout(io.StringIO()) as out:
            ru.main(["--state", self.state, "status"])
        events = json.loads(out.getvalue())["events"]
        self.assertEqual([(e["id"], e["kind"]) for e in events], [(1, "edited"), (2, "resolved")])


if __name__ == "__main__":
    unittest.main()
