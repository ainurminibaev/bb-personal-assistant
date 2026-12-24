"""vallis-secret: own keys, encrypt to self and the administrator, use without printing, list without values.

Runs against real sops when it is on PATH (or VALLIS_TEST_SOPS); otherwise against tests/fake_sops.py,
which keeps the same arguments and real age encryption. Needs age and age-keygen.
"""
import json, os, shutil, signal, stat, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "deploy" / "vallis-secret"
REAL_SOPS = os.environ.get("VALLIS_TEST_SOPS") or shutil.which("sops")
CANARY = "canary-Zq7!x-not-a-real-secret"
HAVE_AGE = bool(shutil.which("age") and shutil.which("age-keygen"))


def fake_sops(folder):
    path = Path(folder) / "sops"
    path.write_text(f"#!/bin/sh\nexec {sys.executable} {ROOT / 'tests' / 'fake_sops.py'} \"$@\"\n")
    path.chmod(0o755)
    return str(path)


@unittest.skipUnless(HAVE_AGE, "age and age-keygen are needed")
class Base:
    sops = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.sops_bin = self.sops or fake_sops(self.tmp)
        self.alpha = self.account("alpha")
        self.beta = self.account("beta")
        self.admin = self.account("admin")

    def account(self, name):
        home = self.tmp / name
        home.mkdir()
        env = dict(os.environ, HOME=str(home), VALLIS_SOPS=self.sops_bin,
                   VALLIS_AGE_KEY=str(home / ".config/vallis/age.key"),
                   VALLIS_SECRETS_DIR=str(home / ".local/share/vallis/secrets"),
                   VALLIS_ADMIN_RECIPIENTS=str(home / ".config/vallis/admin.recipients"))
        env.pop("SOPS_AGE_KEY_FILE", None)
        # no test may open a real BB form: bb is a stand-in that fails if a test forgets its own
        guard = self.tmp / "bb-not-in-tests"
        if not guard.exists():
            guard.write_text("#!/bin/sh\necho 'bb called' >&2\nexit 99\n")
            guard.chmod(0o755)
        env["BB_CLI"] = str(guard)
        done = self.call(env, "init")
        self.assertEqual(done.returncode, 0, done.stderr)
        return {"env": env, "home": home, "public": done.stdout.strip()}

    def call(self, who, *args, stdin=None):
        env = who["env"] if isinstance(who, dict) and "env" in who else who
        return subprocess.run([sys.executable, str(TOOL), *args], env=env, input=stdin,
                              capture_output=True, text=True)

    def ok(self, who, *args, stdin=None):
        done = self.call(who, *args, stdin=stdin)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(CANARY, done.stdout + done.stderr)
        return done

    def store(self, who):
        return Path(who["env"]["VALLIS_SECRETS_DIR"])

    def put_canary(self, who, name="SITE_PASSWORD"):
        return self.ok(who, "put", name, "--stdin", "--what", "вход на тестовый сайт", stdin=CANARY + "\n")

    # --- tests ---------------------------------------------------------------------------------------------

    def test_init_makes_private_key_and_store(self):
        key = Path(self.alpha["env"]["VALLIS_AGE_KEY"])
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        for folder in (self.store(self.alpha), self.store(self.alpha) / "own", self.store(self.alpha) / "org"):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertTrue(self.alpha["public"].startswith("age1"))
        again = self.ok(self.alpha, "init")
        self.assertEqual(again.stdout.strip(), self.alpha["public"], "init keeps the existing key")

    def test_put_stores_encrypted_with_open_description(self):
        self.put_canary(self.alpha)
        path = self.store(self.alpha) / "own" / "SITE_PASSWORD.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        text = path.read_text()
        self.assertNotIn(CANARY, text)
        doc = json.loads(text)
        self.assertEqual(doc["what"], "вход на тестовый сайт")
        self.assertEqual(doc["source"], "agent")
        self.assertTrue(doc["value"].startswith("ENC["))

    def test_run_gives_value_to_the_command_only(self):
        self.put_canary(self.alpha)
        out = self.tmp / "seen"
        self.ok(self.alpha, "run", "SITE_PASSWORD", "--", sys.executable, "-c",
                f"import os; open({str(out)!r}, 'w').write(os.environ['SITE_PASSWORD'])")
        self.assertEqual(out.read_text(), CANARY)

    def shown(self, script, *args, value=None, **more):
        """A command of a conversation: what comes out of it."""
        if value is not None:
            self.ok(self.alpha, "put", "BOARD_KEY", "--stdin", "--what", "ключ доски", stdin=value)
        env = dict(self.alpha["env"], BB_THREAD_ID="thr_1", **more)
        return subprocess.run([sys.executable, str(TOOL), "run", "BOARD_KEY", "--", sys.executable, "-u", "-c", script, *args],
                              env=env, capture_output=True, text=True, timeout=30)

    def test_a_conversation_does_not_see_the_value_in_output_or_errors(self):
        value = 'k3y"ab/ab+ab\\zz'
        done = self.shown("""import os, sys, json, urllib.parse
v = os.environ["BOARD_KEY"]
print("key", v, "end"); print(json.dumps({"k": v})); print(urllib.parse.quote(v, safe=""))
print("failed with", v, file=sys.stderr); sys.exit(7)""", value=value)
        self.assertEqual(done.returncode, 7)
        self.assertEqual(done.stdout, 'key *** end\n{"k": "***"}\n***\n')
        self.assertEqual(done.stderr, "failed with ***\n")

    def test_a_value_in_pieces_is_not_seen_and_the_rest_is_not_lost(self):
        done = self.shown("""import os, sys, time
v = os.environ["BOARD_KEY"]
for c in "a" + v + "b" + v[:5] + "|" + v[:-1]: os.write(1, c.encode()); time.sleep(0.004)""", value="abcabcabd-77")
        self.assertEqual(done.stdout, "a***babcab|abcabcabd-7")

    def test_two_values_one_inside_another(self):
        self.ok(self.alpha, "put", "LONG_KEY", "--stdin", "--what", "второй", stdin="board-key-and-more")
        self.ok(self.alpha, "put", "BOARD_KEY", "--stdin", "--what", "первый", stdin="board-key")
        done = subprocess.run([sys.executable, str(TOOL), "run", "BOARD_KEY", "LONG_KEY", "--", sys.executable, "-u", "-c",
                               "import os, time\nos.write(1, b'x board-key'); time.sleep(0.1); os.write(1, b'-and-more board-key.')"],
                              env=dict(self.alpha["env"], BB_THREAD_ID="thr_1"), capture_output=True, text=True)
        self.assertEqual(done.stdout, "x *** ***.")

    def test_what_is_not_a_conversation_gets_the_output_as_it_is(self):
        script = "import os; print(os.environ['BOARD_KEY'], os.environ.get('VALLIS_SECRET_OUTPUT'))"
        self.assertEqual(self.shown(script, value="board-key-1", VALLIS_SECRET_OUTPUT="raw").stdout, "board-key-1 None\n")
        env = {k: v for k, v in self.alpha["env"].items() if k != "BB_THREAD_ID"}
        done = subprocess.run([sys.executable, str(TOOL), "run", "BOARD_KEY", "--", sys.executable, "-c", script], env=env,
                              capture_output=True, text=True)
        self.assertEqual(done.stdout, "board-key-1 None\n")

    def test_input_large_output_and_a_program_left_behind(self):
        self.ok(self.alpha, "put", "BOARD_KEY", "--stdin", "--what", "ключ доски", stdin="board-key-1")
        env = dict(self.alpha["env"], BB_THREAD_ID="thr_1")
        run = [sys.executable, str(TOOL), "run", "BOARD_KEY", "--"]
        text = "строка board-key-1\n" * 20000
        done = subprocess.run([*run, "cat"], input=text, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout, text.replace("board-key-1", "***"))
        began = time.monotonic()
        done = subprocess.run([*run, "sh", "-c", "sleep 20 & echo done"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout, "done\n")
        self.assertLess(time.monotonic() - began, 10)

    def test_answers_come_at_once_and_a_stop_reaches_the_command(self):
        self.ok(self.alpha, "put", "BOARD_KEY", "--stdin", "--what", "ключ доски", stdin="board-key-1")
        env = dict(self.alpha["env"], BB_THREAD_ID="thr_1")
        script = "import sys\nfor line in sys.stdin: print('got', line.strip(), flush=True)"
        with subprocess.Popen([sys.executable, str(TOOL), "run", "BOARD_KEY", "--", sys.executable, "-c", script], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as live:
            live.stdin.write("one\n"); live.stdin.flush()
            self.assertEqual(live.stdout.readline(), "got one\n")
            live.send_signal(signal.SIGTERM)
            self.assertEqual(live.wait(10), 128 + signal.SIGTERM)

    def in_shell(self, line, **more):
        self.ok(self.alpha, "put", "BOARD_KEY", "--stdin", "--what", "ключ доски", stdin="board-key-1")
        env = dict(self.alpha["env"], BB_THREAD_ID="thr_1", RUN=f"{sys.executable} {TOOL} run BOARD_KEY --")
        return subprocess.run(["bash", "-c", line], env=env, capture_output=True, text=True, timeout=30, **more)

    def test_a_login_header_does_not_show_the_value(self):
        for user in ("a", "ab", "abc"):
            done = self.in_shell(f"""$RUN sh -c 'printf "Basic %s" "$(printf "{user}:$BOARD_KEY" | base64)"'""")
            shown = done.stdout.removeprefix("Basic ")
            self.assertIn("***", shown)
            self.assertLessEqual(len(shown.replace("***", "")), 8)

    def test_one_value_the_beginning_of_another_leaves_no_tail(self):
        for name, value in (("SHORT", "abcd"), ("LONG", "abcd12ab")):
            self.ok(self.alpha, "put", name, "--stdin", "--what", name, stdin=value)
        done = subprocess.run([sys.executable, str(TOOL), "run", "SHORT", "LONG", "--", sys.executable, "-c",
                               "import os, time\nos.write(1, b'abcd12ab'); time.sleep(0.2); os.write(1, b'.')"],
                              env=dict(self.alpha["env"], BB_THREAD_ID="thr_1"), capture_output=True, text=True)
        self.assertEqual(done.stdout, "***.")

    def test_the_command_is_over_though_a_program_left_behind_goes_on_writing(self):
        began = time.monotonic()
        done = self.in_shell("$RUN sh -c '(for i in $(seq 200); do echo x; sleep 0.05; done) & echo started; exit 3'")
        self.assertEqual(done.returncode, 3)
        self.assertIn("started\n", done.stdout)
        self.assertLess(time.monotonic() - began, 8)

    def test_closed_or_cut_output_does_not_stop_the_command(self):
        for closed in (">&-", "2>&-", ">&- 2>&-"):
            self.assertEqual(self.in_shell(f"$RUN sh -c 'exit 3' {closed}").returncode, 3, closed)
        mark = self.tmp / "last-step"
        done = self.in_shell(f"$RUN sh -c 'echo one; sleep 0.3; echo two; echo ERR $BOARD_KEY >&2; echo ok > {mark}' | head -1")
        self.assertEqual((done.stdout, done.stderr.splitlines()[-1], mark.read_text()), ("one\n", "ERR ***", "ok\n"))

    def test_generate_is_strong_and_unseen(self):
        done = self.ok(self.alpha, "put", "NEW_ACCOUNT", "--generate", "--what", "учётка, заведённая агентом")
        self.assertEqual(done.stdout.strip(), "stored NEW_ACCOUNT")
        out = self.tmp / "gen"
        self.ok(self.alpha, "run", "NEW_ACCOUNT", "--", sys.executable, "-c",
                f"import os; open({str(out)!r}, 'w').write(os.environ['NEW_ACCOUNT'])")
        value = out.read_text()
        self.assertEqual(len(value), 24)
        self.assertNotIn(value, done.stdout + done.stderr)

    def test_list_json_has_no_values(self):
        self.put_canary(self.alpha)
        self.ok(self.alpha, "put", "OTHER", "--generate", "--what", "второй")
        done = self.ok(self.alpha, "list", "--json")
        data = json.loads(done.stdout)
        names = {r["name"]: r for r in data["secrets"]}
        self.assertEqual(set(names), {"SITE_PASSWORD", "OTHER"})
        row = names["SITE_PASSWORD"]
        self.assertEqual((row["level"], row["source"], row["state"]), ("agent", "agent", "present"))
        self.assertEqual(row["what"], "вход на тестовый сайт")
        self.assertTrue(row["created"])
        self.assertNotIn("value", row)
        self.assertNotIn("ENC[", done.stdout)

    def test_other_account_cannot_decrypt_a_copy(self):
        self.put_canary(self.alpha)
        theirs = self.store(self.alpha) / "own" / "SITE_PASSWORD.json"
        shutil.copy(theirs, self.store(self.beta) / "own" / "SITE_PASSWORD.json")
        done = self.call(self.beta, "run", "SITE_PASSWORD", "--", "true")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("cannot decrypt", done.stderr)
        self.assertNotIn(CANARY, done.stdout + done.stderr)

    def test_administrator_can_decrypt(self):
        Path(self.alpha["env"]["VALLIS_ADMIN_RECIPIENTS"]).write_text("# admin\n" + self.admin["public"] + "\n")
        self.put_canary(self.alpha)
        theirs = self.store(self.alpha) / "own" / "SITE_PASSWORD.json"
        self.assertEqual(len(json.loads(theirs.read_text())["sops"]["age"]), 2)
        shutil.copy(theirs, self.store(self.admin) / "own" / "SITE_PASSWORD.json")
        out = self.tmp / "admin-seen"
        self.ok(self.admin, "file", "SITE_PASSWORD", str(out))
        self.assertEqual(out.read_text(), CANARY)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

    def test_import_keeps_binary_and_original(self):
        source = self.tmp / "key.pem"
        source.write_bytes(b"\x00\xffbinary " + CANARY.encode())
        self.ok(self.alpha, "import", "APP_KEY", "--file", str(source), "--what", "ключ приложения")
        self.assertTrue(source.exists())
        out = self.tmp / "restored.pem"
        self.ok(self.alpha, "file", "APP_KEY", str(out))
        self.assertEqual(out.read_bytes(), source.read_bytes())
        done = self.call(self.alpha, "run", "APP_KEY", "--", "true")
        self.assertIn("binary value", done.stderr)

    def test_organization_key_is_found_and_listed(self):
        Path(self.alpha["env"]["VALLIS_ADMIN_RECIPIENTS"]).write_text(self.admin["public"] + "\n")
        self.put_canary(self.alpha, "TRACKER_TOKEN")
        own = self.store(self.alpha) / "own" / "TRACKER_TOKEN.json"
        os.replace(own, self.store(self.alpha) / "org" / "TRACKER_TOKEN.json")
        rows = json.loads(self.ok(self.alpha, "list", "--json").stdout)["secrets"]
        self.assertEqual(rows[0]["level"], "organization")
        out = self.tmp / "org"
        self.ok(self.alpha, "file", "TRACKER_TOKEN", str(out))
        self.assertEqual(out.read_text(), CANARY)
        done = self.call(self.alpha, "remove", "TRACKER_TOKEN")
        self.assertNotEqual(done.returncode, 0, "organization keys are not removed by the agent")

    def test_bad_input_is_refused(self):
        for args, stdin in ((["put", "lower", "--generate", "--what", "x"], None),
                            (["put", "OK_NAME", "--generate", "--stdin", "--what", "x"], ""),
                            (["put", "OK_NAME", "--stdin", "--what", "x"], ""),
                            (["put", "OK_NAME", "--generate", "--what", " "], None),
                            (["run", "MISSING", "--", "true"], None),
                            (["run", "NO_SEPARATOR"], None)):
            done = self.call(self.alpha, *args, stdin=stdin)
            self.assertNotEqual(done.returncode, 0, args)

    def test_file_refuses_the_store_itself(self):
        self.put_canary(self.alpha)
        target = self.store(self.alpha) / "own" / "OTHER.json"
        done = self.call(self.alpha, "file", "SITE_PASSWORD", str(target))
        self.assertNotEqual(done.returncode, 0)

    def test_update_keeps_created(self):
        self.put_canary(self.alpha)
        path = self.store(self.alpha) / "own" / "SITE_PASSWORD.json"
        doc = json.loads(path.read_text())
        doc["created"] = "2026-01-01"
        path.write_text(json.dumps(doc))
        if self.sops:  # real sops checks the MAC of the whole file, editing an open field breaks it on purpose
            return
        self.ok(self.alpha, "put", "SITE_PASSWORD", "--generate", "--what", "новый пароль")
        self.assertEqual(json.loads(path.read_text())["created"], "2026-01-01")

    def test_ask_parses_the_form_file(self):
        bb = self.tmp / "bb"
        bb.write_text("#!/bin/sh\n# fake bb: secret request NAME --write-env PATH …\n"
                      f"printf \"%s='%s'\\n\" \"$3\" '{CANARY}' > \"$5\"\necho '{{\"ok\":true}}'\n")
        bb.chmod(0o755)
        env = dict(self.alpha["env"], BB_CLI=str(bb))
        done = self.call(env, "ask", "HANDED_KEY", "--what", "ключ, который передал человек")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(CANARY, done.stdout + done.stderr)
        out = self.tmp / "handed"
        self.ok(self.alpha, "file", "HANDED_KEY", str(out))
        self.assertEqual(out.read_text(), CANARY)
        row = json.loads(self.ok(self.alpha, "list", "--json").stdout)["secrets"][0]
        self.assertEqual(row["source"], "handed")

    def test_header_for_claude_code(self):
        self.put_canary(self.alpha, "TASKS_TOKEN")
        done = self.call(self.alpha, "header", "TASKS_TOKEN")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"Authorization": "Bearer " + CANARY})

    def test_leaks_finds_values_and_names_only_the_file(self):
        self.put_canary(self.alpha)
        work = self.tmp / "work"
        work.mkdir()
        (work / "clean.md").write_text("nothing here\n")
        (work / "notes.md").write_text("password: " + CANARY + "\n")
        done = self.call(self.alpha, "leaks", str(work))
        self.assertEqual(done.returncode, 1)
        self.assertIn("SITE_PASSWORD found in", done.stdout)
        self.assertIn("notes.md", done.stdout)
        self.assertNotIn(CANARY, done.stdout + done.stderr)
        (work / "notes.md").write_text("password: in the store\n")
        self.ok(self.alpha, "leaks", str(work))

    def test_leaks_in_a_staged_commit(self):
        self.put_canary(self.alpha)
        repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "a.txt").write_text("key=" + CANARY + "\n")
        subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
        blob = subprocess.run(["git", "ls-files", "-s", "a.txt"], cwd=repo, capture_output=True, text=True).stdout.split()[1]
        done = subprocess.run([sys.executable, str(TOOL), "leaks", "--git-staged"], cwd=repo, env=self.alpha["env"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("SITE_PASSWORD found in a.txt", done.stdout)
        self.assertNotIn(CANARY, done.stdout + done.stderr)
        staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=repo, capture_output=True, text=True)
        self.assertEqual(staged.stdout, "", "the leaking file is taken out of the commit")
        gone = subprocess.run(["git", "cat-file", "-e", blob], cwd=repo, capture_output=True)
        self.assertNotEqual(gone.returncode, 0, "its staged copy is not left in .git")
        found = subprocess.run(["grep", "-r", "-l", CANARY, str(repo / ".git")], capture_output=True, text=True)
        self.assertEqual(found.stdout, "")

    def commit_repo(self):
        """A repository with the installed pre-commit check and vallis-secret + sops in one folder off the PATH."""
        import tools
        repo, bin_dir = self.tmp / "repo", self.tmp / "installed"
        bin_dir.mkdir()
        shutil.copy(TOOL, bin_dir / "vallis-secret")
        (bin_dir / "vallis-secret").chmod(0o755)
        shutil.copy(self.sops_bin, bin_dir / "sops")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.assertIsNone(tools.install_leak_check(repo, bin_dir / "vallis-secret"))
        env = {k: v for k, v in self.alpha["env"].items() if k not in ("VALLIS_SOPS", "PATH")}
        # sops is not on the PATH (the stand case); age stays reachable only for the fake sops of these tests — through
        # a folder of its own: a machine may keep a real sops next to age
        age_dir = repo.parent / (repo.name + "-age")
        age_dir.mkdir()
        (age_dir / "age").symlink_to(shutil.which("age"))
        env.update(PATH=f"/usr/bin:/bin:{age_dir}", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        return repo, bin_dir, env

    def git(self, repo, env, *args):
        return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True)

    def objects_with(self, repo, env, text):
        listed = self.git(repo, env, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").stdout.split()
        return [o for o in listed if text in self.git(repo, env, "cat-file", "-p", o).stdout]

    def test_commit_hook_off_the_path_refuses_and_leaves_no_copy(self):
        self.put_canary(self.alpha)
        repo, bin_dir, env = self.commit_repo()
        (repo / "ok.txt").write_text("fine\n")
        self.git(repo, env, "add", "ok.txt")
        self.assertEqual(self.git(repo, env, "commit", "-q", "-m", "ok").returncode, 0)
        # a new file with the value, plain commit
        (repo / "leak.txt").write_text("token " + CANARY + "\n")
        self.git(repo, env, "add", "leak.txt")
        done = self.git(repo, env, "commit", "-q", "-m", "leak")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("no copy of them is left", done.stdout + done.stderr)
        self.assertEqual(self.objects_with(repo, env, CANARY), [])
        # a tracked file changed with the value, commit -a (a temporary index)
        (repo / "ok.txt").write_text("fine " + CANARY + "\n")
        done = self.git(repo, env, "commit", "-q", "-a", "-m", "leak2")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.objects_with(repo, env, CANARY), [])
        self.assertNotIn(CANARY, done.stdout + done.stderr)

    def test_commit_hook_refuses_when_it_cannot_read_the_store(self):
        self.put_canary(self.alpha)
        repo, bin_dir, env = self.commit_repo()
        (bin_dir / "sops").unlink()
        (repo / "a.txt").write_text("anything\n")
        self.git(repo, env, "add", "a.txt")
        done = self.git(repo, env, "commit", "-q", "-m", "x")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("cannot be read", done.stderr)
        # the key is gone while the store is there: refused too
        shutil.copy(self.sops_bin, bin_dir / "sops")
        os.rename(self.alpha["env"]["VALLIS_AGE_KEY"], str(self.tmp / "moved.key"))
        done = self.git(repo, env, "commit", "-q", "-m", "x")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("key is missing", done.stderr)
        # an account without any store: nothing to check, the commit goes
        env2 = dict(env, VALLIS_AGE_KEY=str(self.tmp / "none.key"), VALLIS_SECRETS_DIR=str(self.tmp / "none"))
        done = self.git(repo, env2, "commit", "-q", "-m", "x")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_an_account_without_a_store_is_told_what_to_do(self):
        # never a real BB form from a test: bb is a stand-in that fails if it is ever called
        fake = self.tmp / "bb-must-not-run"
        fake.write_text("#!/bin/sh\necho 'bb called' >&2\nexit 99\n")
        fake.chmod(0o755)
        fresh = dict(self.alpha["env"], VALLIS_AGE_KEY=str(self.tmp / "none.key"),
                     VALLIS_SECRETS_DIR=str(self.tmp / "none-store"), BB_CLI=str(fake))
        for args, stdin in ((["put", "A_KEY", "--generate", "--what", "x"], None), (["run", "A_KEY", "--", "true"], None),
                            (["ask", "A_KEY", "--what", "x"], None), (["file", "A_KEY", str(self.tmp / "x")], None),
                            (["leaks", str(self.tmp)], None), (["header", "A_KEY"], None)):
            done = self.call(fresh, *args, stdin=stdin)
            self.assertNotIn("Traceback", done.stderr, args)
            self.assertNotIn("bb called", done.stderr, args)
        done = self.call(fresh, "put", "A_KEY", "--generate", "--what", "x")
        self.assertIn("vallis-secret init", done.stderr)

    def test_grant_to_named_and_receive(self):
        to = self.tmp / "to.recipients"
        to.write_text("# alpha only\n" + self.alpha["public"] + "\n")
        out = self.tmp / "TASKS_TOKEN.json"
        done = self.call(self.admin, "grant", "TASKS_TOKEN", "--what", "трекер", "--to", str(to), "--out", str(out),
                         "--stdin", stdin=CANARY)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(CANARY, out.read_text())
        self.ok(self.alpha, "receive", str(out))
        row = json.loads(self.ok(self.alpha, "list", "--json", "--verify").stdout)["secrets"][0]
        self.assertEqual((row["name"], row["level"], row["source"], row["state"]),
                         ("TASKS_TOKEN", "organization", "preset", "present"))
        seen = self.tmp / "seen"
        self.ok(self.alpha, "file", "TASKS_TOKEN", str(seen))
        self.assertEqual(seen.read_text(), CANARY)
        # not named: cannot take it
        done = self.call(self.beta, "receive", str(out))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("this access is not granted to you", done.stderr)
        fresh = dict(self.beta["env"], VALLIS_AGE_KEY=str(self.tmp / "none.key"),
                     VALLIS_SECRETS_DIR=str(self.tmp / "none-store"))
        done = self.call(fresh, "receive", str(out))
        self.assertIn("run vallis-secret init", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertFalse((self.store(self.beta) / "org" / "TASKS_TOKEN.json").exists())
        # an own key is not an organization key
        self.put_canary(self.beta, "OWN_KEY")
        done = self.call(self.beta, "receive", str(self.store(self.beta) / "own" / "OWN_KEY.json"))
        self.assertIn("not an organization key", done.stderr)

    def test_list_verify_marks_a_key_that_does_not_open(self):
        self.put_canary(self.alpha)
        shutil.copy(self.store(self.alpha) / "own" / "SITE_PASSWORD.json", self.store(self.beta) / "own" / "X_KEY.json")
        row = json.loads(self.ok(self.beta, "list", "--json", "--verify").stdout)["secrets"][0]
        self.assertEqual(row["state"], "cannot decrypt")


class WithFakeSops(Base, unittest.TestCase):
    sops = None


@unittest.skipUnless(REAL_SOPS, "sops is not installed")
class WithRealSops(Base, unittest.TestCase):
    sops = REAL_SOPS


class DotenvParsing(unittest.TestCase):
    """The three forms BB's secret form writes (single quotes, double quotes, bare)."""

    def setUp(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("vallis_secret", str(TOOL))
        spec = importlib.util.spec_from_loader("vallis_secret", loader)
        self.m = importlib.util.module_from_spec(spec)
        loader.exec_module(self.m)

    def test_forms(self):
        p = self.m.parse_dotenv
        self.assertEqual(p("A='x\"y'\n", "A"), b'x"y')
        self.assertEqual(p('A="it\'s"\n', "A"), b"it's")
        self.assertEqual(p("OTHER=1\nexport A=it's\"x\n", "A"), b"it's\"x")
        with self.assertRaises(self.m.Fail):
            p("A=1\nA=2\n", "A")
        with self.assertRaises(self.m.Fail):
            p("B=1\n", "A")


if __name__ == "__main__":
    unittest.main()
