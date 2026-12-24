"""С146: git puts a version in: what a person does meanwhile stays, a half is only told about, good versions pass."""
import io, json, os, re, subprocess, sys, time, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules_fixture import RulesCase, git, organization, ru, write  # noqa: E402

BOARD = "employees/beta/playbooks/board.md"


class RulesCopy(RulesCase):
    # -- somebody at work in the same folder
    def meanwhile(self, act):
        """act() in the copy when the version is already checked and git is about to put it in."""
        real = ru.move

        def move(*args):
            act()
            return real(*args)
        with patch.object(ru, "move", move):
            return self.run_pass()

    def commit_own(self):
        write(self.copy / "employees/beta/playbooks/own.md", "own\n")
        git("add", "-A", cwd=self.copy)
        git("commit", "-q", "-m", "own", cwd=self.copy)

    def test_a_commit_or_an_edit_made_meanwhile_stays(self):
        first = self.head()
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n", BOARD: "board 2\n"})
        self.assertIn("изменили", self.meanwhile(lambda: write(self.copy / BOARD, "just now\n"))[0])
        self.assertEqual((self.head(), (self.copy / BOARD).read_text()), (first, "just now\n"))
        self.assertIn("old rule", self.rule())
        git("checkout", "--", ".", cwd=self.copy)
        self.meanwhile(self.commit_own)
        self.assertEqual(git("log", "-1", "--format=%s", cwd=self.copy), "own")
        self.clean()

    def test_a_busy_git_is_waited_for_quietly(self):
        first = self.head()
        new = self.publish({BOARD: "board 2\n"})
        lock = self.copy / ".git/index.lock"
        lock.write_text("")
        self.assertEqual(self.run_pass(now=1000), [])
        self.assertEqual(self.head(), first)
        self.assertTrue(lock.exists(), "somebody else's lock stays")
        lock.unlink()
        self.assertEqual(self.run_pass(now=1300), [])
        self.assertEqual(self.head(), new)

    # -- cut off in the middle
    def die_at(self, path):
        """git really is killed when it comes to write this file into the working copy (not while the check lays it out)."""
        git("config", "filter.die.smudge", "case $PWD in *vallis-rules*) cat;; *) kill -9 $PPID;; esac", cwd=self.copy)
        write(self.copy / ".git/info/attributes", f"{path} filter=die\n")

    def live(self):
        (self.copy / ".git/info/attributes").unlink()

    def test_a_half_is_told_with_the_folder_and_the_command_and_is_not_touched(self):
        first = self.head()
        self.publish({"employees/beta/AGENTS.md": "# beta 2\n", "employees/beta/playbooks/a.md": "a\n", "shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.die_at("shared/AGENTS.md")
        said = self.run_pass()
        self.live()
        self.assertEqual(len(said), 1)
        self.assertEqual(self.row()["problem"]["kind"], "broken")
        self.assertIn(f"git -C {self.copy} reset --hard", said[0])
        self.assertEqual((self.copy / "employees/beta/AGENTS.md").read_text(), "# beta 2\n", "it is a half indeed")
        write(self.copy / BOARD, "an edit made after it\n")
        half = git("status", "--porcelain", cwd=self.copy)
        newest = self.publish({"employees/beta/playbooks/z.md": "z\n"})
        self.assertEqual(self.run_pass(), [])
        self.assertIn("git -C", ru.rollback(ru.State(self.state))[0])
        self.assertEqual((self.head(), git("status", "--porcelain", cwd=self.copy)), (first, half))
        self.assertEqual((self.copy / BOARD).read_text(), "an edit made after it\n")
        subprocess.run(re.search(r"rm -f .*", said[0])[0], shell=True, check=True, capture_output=True)
        with redirect_stdout(io.StringIO()):
            ru.main(["--state", self.state, "resume"])
        self.assertIn("снова обновляются", self.run_pass()[0])
        self.assertEqual(self.head(), newest)
        self.clean()

    def test_a_half_mended_in_another_way_is_not_held(self):
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n", BOARD: "board 2\n"})
        self.die_at("shared/AGENTS.md")
        self.run_pass()
        self.live()
        newest = self.publish({BOARD: "board 3\n"})
        (self.copy / ".git/index.lock").unlink()
        git("fetch", "-q", "origin", cwd=self.copy)
        git("reset", "-q", "--hard", newest, cwd=self.copy)
        self.assertIn("снова обновляются", self.run_pass()[0])
        self.assertNotIn("applying", self.row())

    def half(self, update=ru.update_copy):
        """The newest version cut off in the middle of its way into the copy; what was said about it."""
        self.publish({"employees/beta/AGENTS.md": "# beta 2\n", "shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.die_at("shared/AGENTS.md")
        said = ru.run(ru.State(self.state), update=update)
        self.live()
        return said[0]

    def mend(self, said):
        subprocess.run(re.search(r"rm -f .*", said)[0], shell=True, check=True, capture_output=True)

    def test_a_half_mended_as_told_can_be_rolled_back(self):
        first = self.head()
        for before in (first, None):   # the very first update, then one after a good update
            if before is None:
                with redirect_stdout(io.StringIO()):
                    ru.main(["--state", self.state, "resume"])
                before = self.publish({"employees/beta/AGENTS.md": "# beta\n", "shared/AGENTS.md": "# Rules\nold rule\n"})
                self.run_pass()
            self.half()
            self.mend(ru.rollback(ru.State(self.state))[0])
            self.assertIn(f"возвращена версия {before[:7]}", ru.rollback(ru.State(self.state))[0])
            self.assertEqual(self.head(), before)

    def test_a_half_in_one_copy_does_not_take_another_too_far_back(self):
        other = self.install("other")
        self.enable(self.copy, other)
        good = self.publish({BOARD: "board 2\n"})
        self.run_pass()
        self.half(lambda copy, *rest: ru.update_copy(copy, *rest) if copy == self.copy else "current")
        ru.rollback(ru.State(self.state))
        self.assertEqual(self.head(other), good)

    def test_an_old_half_does_not_hide_the_last_version_of_another_copy(self):
        for mended in (False, True):
            with self.subTest(mended=mended):
                other = self.install(f"other{mended}")
                self.enable(self.copy, other)
                said = self.half(ru.update_copy)
                good = self.head(other)
                self.publish({BOARD: f"board {mended}\n"})
                self.run_pass()
                self.assertNotEqual(self.head(other), good)
                if mended:
                    self.mend(said)
                ru.rollback(ru.State(self.state))
                self.assertEqual(self.head(other), good)
                if not mended:   # as at the beginning, for the second round
                    self.mend(said)
                    with redirect_stdout(io.StringIO()):
                        ru.main(["--state", self.state, "resume"])
                    self.publish({"employees/beta/AGENTS.md": "# beta\n", "shared/AGENTS.md": "# Rules\nold rule\n"})
                    self.run_pass()
                else:
                    self.assertEqual(self.head(), good, "the mended one got no later version")

    def test_the_installer_names_a_half_too_also_on_pause(self):
        self.half()
        for paused in (False, True):
            with redirect_stdout(io.StringIO()):
                ru.main(["--state", self.state, "pause" if paused else "resume"])
            with self.assertRaises(SystemExit) as told:
                organization.checkout(self.source.as_uri(), self.copy, "beta", self.state)
        self.mend(str(told.exception))
        self.clean()

    def test_a_refusal_git_has_no_known_word_for_is_not_a_success(self):
        first = self.head()
        self.publish({BOARD: "board 2\n"})
        self.run_pass()
        git("reset", "-q", "--hard", first, cwd=self.copy)
        git("config", "merge.verifySignatures", "true", cwd=self.copy)
        self.assertIn("git не смог", self.run_pass()[0])

    def test_the_next_half_is_told_too(self):
        first = self.head()
        self.die_at("shared/AGENTS.md")
        for number in range(2):
            self.publish({"shared/AGENTS.md": f"# Rules\nnew rule {number}\n"})
            self.assertEqual(len(self.run_pass()), 1)
            (self.copy / ".git/index.lock").unlink()
            git("-c", "filter.die.smudge=cat", "reset", "-q", "--hard", first, cwd=self.copy)

    def test_a_dead_link_in_a_nested_list_is_seen(self):
        self.publish({"shared/more.md": "- a\n    - see [x](missing.md)\n"})
        self.assertIn("missing.md", self.run_pass()[0])

    def test_a_half_of_new_files_only_is_a_half_too(self):
        self.publish({"employees/beta/playbooks/a1.md": "a\n", "employees/beta/playbooks/a2.md": "a\n"})
        self.die_at("a2.md")
        git("config", "filter.die.smudge", "case $PWD in *vallis-rules*) cat;; *) exit 1;; esac", cwd=self.copy)
        git("config", "filter.die.required", "true", cwd=self.copy)
        self.run_pass()
        self.assertTrue((self.copy / "employees/beta/playbooks/a1.md").exists())
        self.assertEqual(self.row()["problem"]["kind"], "broken")

    def test_a_half_is_told_about_on_pause_too(self):
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.run_pass()
        self.die_at("shared/AGENTS.md")
        self.assertIn("reset --hard", ru.rollback(ru.State(self.state))[0])
        self.assertIn("reset --hard", self.run_pass()[0])
        self.assertEqual(self.run_pass(), [])

    def test_a_refusal_is_not_taken_for_a_half(self):
        self.publish({BOARD: "board 2\n"})
        self.run_pass()
        write(self.copy / "employees/beta/AGENTS.md", "# beta by hand\n")
        (self.copy / ".git/MERGE_HEAD").write_text(self.head() + "\n")
        line = ru.rollback(ru.State(self.state))[0]
        self.assertIn("не закончено слияние", line)
        self.assertNotIn("reset --hard", line)

    def test_links_that_failed_are_tried_again(self):
        self.publish({"shared/skills/report/SKILL.md": "---\nname: report\n---\n"})
        with patch.object(ru.organization, "link_skills", side_effect=PermissionError("no")):
            self.assertEqual(len(self.run_pass()), 1)
            self.assertEqual(self.run_pass(), [])
            first, new = self.head(), self.publish({BOARD: "board 2\n"})
            self.run_pass()
            self.assertEqual(self.head(), new, "rules go on without the links")
            self.assertIn(f"возвращена версия {first[:7]}", ru.rollback(ru.State(self.state))[0])
        with redirect_stdout(io.StringIO()):
            ru.main(["--state", self.state, "resume"])
        self.assertIn("снова обновляются", self.run_pass()[0])
        self.assertTrue((self.copy / "employees/beta/.agents/skills/report/SKILL.md").is_file())

    def test_a_run_killed_around_git_goes_on_by_itself(self):
        first = self.head()
        new = self.publish({"shared/skills/report/SKILL.md": "---\nname: report\n---\n"})
        for done in (False, True):   # before git began, and after it has finished
            state = ru.State(self.state)
            state.data["copies"][str(self.copy)]["applying"] = {"from": first, "to": new, "back": False, "at": 1}
            state.save()
            if done:
                git("reset", "-q", "--keep", first, cwd=self.copy)
                (self.copy / "employees/beta/.agents/skills/report").unlink()
                git("merge", "-q", "--ff-only", new, cwd=self.copy)
            self.assertEqual(self.run_pass(), [])
            self.assertEqual((self.head(), self.row()["previous"]), (new, first))
            self.assertTrue((self.copy / "employees/beta/.agents/skills/report/SKILL.md").is_file())
            self.clean()

    # -- the way back
    def test_rollback_never_drops_own_commits(self):
        self.publish({BOARD: "board 2\n"})
        self.run_pass()
        self.commit_own()
        own = self.head()
        self.run_pass()
        self.assertIn("не тронута", ru.rollback(ru.State(self.state))[0])
        self.assertEqual(self.head(), own)

    def test_rollback_right_after_an_update_that_was_cut_off_at_its_end(self):
        held = self.install("held")
        self.state = self.enable(self.copy, held)
        self.publish({BOARD: "board 2\n"})
        self.run_pass()
        first = self.head()
        new = self.publish({BOARD: "board 3\n"})
        state = ru.State(self.state)
        state.data["copies"][str(self.copy)]["applying"] = {"from": first, "to": new, "back": False, "at": time.time()}
        git("fetch", "-q", "origin", cwd=self.copy)
        git("merge", "-q", "--ff-only", new, cwd=self.copy)
        ru.rollback(state)
        self.assertEqual((self.head(), self.head(held)), (first, first))

    def test_a_copy_without_the_last_version_is_not_taken_further_back(self):
        second = self.install("second")
        self.state = self.enable(self.copy, second)
        self.publish({BOARD: "board 2\n"})
        self.run_pass()
        one = self.head()
        write(second / "employees/beta/AGENTS.md", "by hand\n")
        self.publish({BOARD: "board 3\n"})
        self.run_pass()
        for _ in range(2):   # pressed twice
            ru.rollback(ru.State(self.state))
            self.assertEqual((self.head(), self.head(second)), (one, one))
        state = ru.State(self.state)   # resumed, and rolled back again before anything new came
        state.data.update(paused=False)
        state.data.pop("back_from")
        ru.rollback(state)
        self.assertEqual((self.head(), self.head(second)), (one, one))

    def test_rollback_does_not_bring_back_what_was_deleted_by_hand(self):
        self.publish({BOARD: "board 2\n"})
        self.run_pass()
        (self.copy / BOARD).unlink()
        self.assertIn("удалены файлы", ru.rollback(ru.State(self.state))[0])
        self.assertFalse((self.copy / BOARD).exists())

    def test_rollback_goes_on_when_one_copy_fails(self):
        second = self.install("second")
        self.state = self.enable(self.copy, second)
        old = self.head()
        self.publish({BOARD: "board 2\n"})
        self.run_pass()
        (self.copy / ".git/index.lock").write_text("")
        self.assertIn("не тронута", ru.rollback(ru.State(self.state))[0])
        self.assertEqual(self.head(second), old)

    # -- files in the way
    def test_nothing_is_written_through_a_link(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.copy / "employees/beta/notes").symlink_to(outside)
        self.publish({"employees/beta/notes/a.md": "a\n"})
        self.assertIn("employees/beta/notes", self.run_pass()[0])
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_folder_with_a_foreign_file_does_not_become_a_file(self):
        write(self.source / "employees/beta/kit/one.md", "one\n")
        self.commit("a folder")
        self.run_pass()
        write(self.copy / "employees/beta/kit/mine.txt", "mine\n")
        (self.source / "employees/beta/kit/one.md").unlink()
        (self.source / "employees/beta/kit").rmdir()
        write(self.source / "employees/beta/kit", "a file now\n")
        self.commit("a file")
        self.assertIn("mine.txt", self.run_pass()[0])
        self.assertEqual((self.copy / "employees/beta/kit/mine.txt").read_text(), "mine\n")

    def test_an_edited_file_with_a_broken_name_does_not_stop_the_pass(self):
        second = self.install("second")
        self.state = self.enable(self.copy, second)
        name = os.fsdecode(b"employees/beta/playbooks/\xff.txt")
        write(self.source / name, "x\n")
        self.commit("a name that is not text")
        self.run_pass()
        write(self.copy / name, "edited\n")
        new = self.publish({BOARD: "board 3\n"})
        self.assertEqual(len(self.run_pass()), 1)
        self.assertEqual(self.head(second), new)

    # -- a good version is not refused, an old trouble does not hold a new version
    def test_what_only_looks_broken(self):
        good = {
            "nobody of the visible leads": {"employees/beta/passport.yml": "leads_chats: false\n",
                                            "employees/alpha/passport.yml": "leads_chats: true\n"},
            "a file outside this copy": {"shared/more.md": "[alpha](../employees/alpha/AGENTS.md)\n"},
            "brackets and spaces": {"employees/beta/my file (1).md": "x\n",
                                    "shared/more.md": "[x](<../employees/beta/my file (1).md>) [y](../employees/beta/my%20file%20(1).md#top)\n"},
            "an example": {"shared/more.md": "`[text](url.md)`\n```\n[text](other.md)\n<<<<<<< ours\n```\n- item\n  ```\n  [t](u.md)\n  ```\n"
                                             "\n    [t](v.md)\n\n<!-- [t](w.md) -->\n"},
        }
        for name, files in good.items():
            with self.subTest(name):
                new = self.publish(files, name)
                self.assertEqual(self.run_pass(), [])
                self.assertEqual(self.head(), new)

    def test_old_troubles_do_not_hold_a_new_version(self):
        key = "ghp_" + "a1B2" * 9
        write(self.source / "shared/keys.md", f"example {key}\n")
        (self.source / "employees/beta/away").symlink_to("/nonexistent/place")
        old = self.commit("troubles")
        git("fetch", "-q", "origin", cwd=self.copy)
        git("merge", "-q", "--ff-only", "origin/main", cwd=self.copy)
        new = self.publish({"shared/keys.md": f"one more line\nexample {key}\n"})
        self.assertNotEqual(old, new)
        self.assertEqual(self.run_pass(), [])
        self.assertEqual(self.head(), new)

    def test_a_value_from_a_broken_file_is_not_repeated(self):
        self.publish({"employees/beta/employee.yml": "kind: employee\ntools: *Pa55word-xyz\n"})
        said = self.run_pass()[0]
        self.assertIn("строка 2", said)
        self.assertNotIn("Pa55word", said + json.dumps(ru.State(self.state).data))

    # -- messages
    def test_a_lost_connection_does_not_repeat_what_was_said(self):
        write(self.copy / BOARD, "by hand\n")
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.assertEqual(len(self.run_pass(now=1000)), 1)
        away = self.tmp / "away"
        self.source.rename(away)
        self.assertEqual(self.run_pass(now=1300), [])
        away.rename(self.source)
        self.assertEqual(self.run_pass(now=1600), [])
        write(self.copy / ".bb/hands-off", "")
        self.assertEqual(self.run_pass(now=1900), [], "left alone is not mended")
        (self.copy / ".bb/hands-off").unlink()
        git("checkout", "--", ".", cwd=self.copy)
        self.source.rename(away)
        self.assertEqual(self.run_pass(now=2200), [])
        away.rename(self.source)
        self.assertIn("снова обновляются", self.run_pass(now=2500)[0])

    def test_two_reasons_in_turn_are_told_once_each(self):
        self.publish({"shared/AGENTS.md": "\n"})
        said = []
        for turn in range(6):
            write(self.copy / BOARD, "by hand\n") if turn % 2 else git("checkout", "--", ".", cwd=self.copy)
            said += self.run_pass()
        self.assertEqual(len(said), 2)

    def test_the_same_mistake_in_the_next_version_is_told_again(self):
        self.publish({"shared/AGENTS.md": "\n"})
        self.assertEqual(len(self.run_pass()), 1)
        self.assertEqual(self.run_pass(), [])
        self.publish({BOARD: "board 3\n"})
        self.assertEqual(len(self.run_pass()), 1)


class Installer(RulesCase):
    """The installer brings a copy up to date by the same update."""

    def again(self, copy=None):
        return organization.checkout(self.source.as_uri(), copy or self.copy, "beta", self.state)

    def rule(self):
        return (self.copy / "shared/AGENTS.md").read_text(encoding="utf-8")

    def test_it_brings_the_new_version_and_the_schedule_knows_it(self):
        self.assertEqual(self.again(), "current")
        new = self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.assertEqual(self.again(), "updated")
        self.assertIn("new rule", self.rule())
        self.assertEqual(ru.State(self.state).data["copies"][str(self.copy)]["version"], new)
        self.assertEqual(self.run_pass(), [])
        self.assertIn("возвращена версия", ru.rollback(ru.State(self.state))[0])
        self.assertIn("old rule", self.rule())

    def test_after_a_rollback_an_installation_does_not_bring_the_version_back(self):
        self.publish({"shared/AGENTS.md": "# Rules\nbad rule\n"})
        self.run_pass()
        ru.rollback(ru.State(self.state))
        self.assertEqual(self.again(), "paused")
        self.assertIn("old rule", self.rule())

    def test_a_copy_with_other_folders_is_left_alone(self):
        """A new choice of folders would delete git-ignored files there, and what a linked folder points to."""
        self.publish({"employees/alpha/AGENTS.md": "# Alpha\n"})
        write(self.copy / ".git/info/exclude", ".env\n")
        own = self.copy / "employees/beta/.env"
        write(own, "own\n")
        with self.assertRaisesRegex(SystemExit, "не для сотрудника alpha.*--employee"):   # a mistyped name
            organization.checkout(self.source.as_uri(), self.copy, "alpha", self.state)
        self.assertEqual(self.again(), "updated")
        git("config", "--worktree", "core.sparseCheckoutCone", "yes", cwd=self.copy)   # as good as true for git
        self.assertEqual(self.again(), "current")
        outside = self.copy.parent / "outside"
        write(outside / "plain.txt", "kept\n")
        (self.copy / "employees/alpha").symlink_to(outside)
        self.assertEqual(self.again(), "current")
        (self.copy / "employees/alpha").unlink()
        git("sparse-checkout", "disable", cwd=self.copy)
        secret = self.copy / "employees/alpha/.env"
        write(secret, "kept\n")
        with self.assertRaisesRegex(SystemExit, "sparse-checkout set --cone shared employees/beta"):
            self.again()
        for path, text in ((own, "own\n"), (secret, "kept\n"), (outside / "plain.txt", "kept\n")):
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_what_stops_the_schedule_stops_the_installer(self):
        self.publish({"employees/beta/playbooks/new.md": "from main\n"})
        foreign = self.copy / "employees/beta/playbooks/new.md"
        write(foreign, "somebody's\n")
        with self.assertRaisesRegex(SystemExit, "посторонние: employees/beta/playbooks/new.md"):
            self.again()
        self.assertEqual(foreign.read_text(encoding="utf-8"), "somebody's\n")
        foreign.unlink()
        write(self.copy / "shared/AGENTS.md", "# Rules\nmine\n")
        with self.assertRaisesRegex(SystemExit, "изменены файлы: shared/AGENTS.md"):
            self.again()
        self.assertIn("mine", self.rule())
        git("checkout", "-q", "--", "shared/AGENTS.md", cwd=self.copy)
        self.publish({"shared/AGENTS.md": "<<<<<<< a\n"})
        with self.assertRaisesRegex(SystemExit, "метки конфликта"):
            self.again()
        self.assertIn("old rule", self.rule())

    def test_the_version_is_checked_with_the_files_of_this_employee(self):
        self.publish({"employees/beta/AGENTS.md": "# beta\n[x](nowhere.md)\n"})
        with self.assertRaisesRegex(SystemExit, "nowhere.md"):
            self.again()
        self.publish({"employees/beta/AGENTS.md": "# beta\n", "employees/alpha/AGENTS.md": "# alpha\n[x](nowhere.md)\n"})
        self.assertEqual(self.again(), "updated")

    def test_a_copy_left_alone_stays_so_with_a_lock_too(self):
        (self.copy / ".bb").mkdir()
        (self.copy / ".bb/hands-off").touch()
        (self.copy / ".git/index.lock").touch()
        self.assertEqual(self.again(), "hands_off")

    def test_a_copy_the_schedule_does_not_lead_is_updated_too(self):
        other = self.install("other")
        self.publish({"shared/AGENTS.md": "# Rules\nnew rule\n"})
        self.assertEqual(self.again(other), "updated")
        self.assertIn("new rule", (other / "shared/AGENTS.md").read_text(encoding="utf-8"))
        self.assertNotIn(str(other), ru.State(self.state).data["copies"])


if __name__ == "__main__":
    unittest.main()
