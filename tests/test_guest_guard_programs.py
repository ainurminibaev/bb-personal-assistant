"""С162: the programs that schedules run, and what is open to the agent in the turn that a failure began."""
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import test_guest_thread_guard

OUTSIDER = "tools_asked_by_outsider: …"


class Programs(unittest.TestCase):
    setUp_, hook_result = test_guest_thread_guard.GuestGuard.setUp, test_guest_thread_guard.GuestGuard.hook_result

    def setUp(self):
        self.setUp_()
        self.work = os.path.join(self.dir, "work")
        self.store = os.path.join(self.data, "thread-storage", "thr_group", "move")
        for folder in (os.path.join(self.work, "jobs"), self.store):
            os.makedirs(folder)
        with sqlite3.connect(os.path.join(self.data, "plugins", "automations", "data.db")) as con:
            for column in ("project_id text", "execution text", "created_by_thread_id text"):
                con.execute("alter table automations add column " + column)
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as con:
            con.execute("create table project_sources(project_id text, path text)")
            con.execute("insert into project_sources values('proj_team', ?)", (self.work,))
        self.file("jobs/sync.py", "import helper\nprint('old')\n")
        self.file("jobs/helper.py", "x = 1\n")
        self.file("jobs/notes.py", "y = 1\n")
        for name in ("prepare.py", "publish.py"):
            self.file(os.path.join(self.store, name), "print('old')\n")
        self.schedule("auto_sync", "python3 jobs/sync.py\n")
        self.schedule("auto_move", f"set -eu\ncd {self.store}\nvallis-secret run KEY -- python3 prepare.py\npython3 publish.py\n")

    def file(self, name, text):
        with open(os.path.join(self.work, name), "w") as f:
            f.write(text)

    def text(self, name):
        with open(os.path.join(self.work, name)) as f:
            return f.read()

    def schedule(self, one, script=None, by="102", env=None, prompt=None):
        execution = {"mode": "script", "scriptFile": "script.sh", "workingDirectory": {"type": "project"}, **({"env": env} if env else {})} if script else {"mode": "agent", "prompt": prompt}
        with sqlite3.connect(os.path.join(self.data, "plugins", "automations", "data.db")) as con:
            con.execute("insert into automations(id, target_thread_id, enabled, next_run_at, created_at, project_id, execution, created_by_thread_id) values(?,?,1,1,0,'proj_team',?,'thr_group')",
                        (one, None if script else "thr_group", json.dumps(execution)))
        if script:
            folder = os.path.join(self.data, "plugins", "automations", "scripts", one)
            os.makedirs(folder)
            self.file(os.path.join(folder, "script.sh"), script)
        with sqlite3.connect(os.path.join(self.data, "plugins", "telegram-projects", "data.db")) as con:
            con.execute("insert into state values(?,?)", (f"schedule:req:5:thr_group:{one}", by))

    def bridge(self, refuses="", stalled=None, events=(), people=({"id": 102, "name": "Мира"},)):
        """The bridge: who asked, whose failure it is, and which verbs it allows by the event."""
        answer = json.dumps({**({} if refuses else {"people": list(people)}), **({} if stalled is None else {"stalled": stalled})}, ensure_ascii=False)
        cases = "".join(f'"{one} --event {verb}") exit 0;;\n' for verb, one in events)
        with open(os.path.join(self.dir, "bb"), "w") as f:
            f.write(f"""#!/bin/sh
case "$1 $2" in
"telegram-projects check-data-access") echo '{answer}'; {f"echo '{refuses}' >&2; exit 1" if refuses else "exit 0"};;
"telegram-projects check-schedule-edit") shift 2; case "$*" in {cases}*) echo schedule_edit_requester_required >&2; exit 1;; esac;;
esac
exit 1
""")
        os.chmod(os.path.join(self.dir, "bb"), 0o700)
        return patch.dict(os.environ, {"PATH": self.dir + os.pathsep + os.environ.get("PATH", "")})

    def write(self, name, text="print('new')\n", tool="Write", session="s-group"):
        path = os.path.join(self.work, name)
        given = {"file_path": path, "content": text} if tool == "Write" else {"file_path": path, "old_string": "print('old')", "new_string": text}
        return self.hook_result(session, given, cwd=self.work, tool=tool)

    def shell(self, line, session="s-group"):
        return self.hook_result(session, {"command": line}, cwd=self.work).returncode

    # whoever asks without access does not change what schedules run

    def test_only_people_with_access_change_what_a_schedule_runs(self):
        named = ["jobs/sync.py", "jobs/helper.py", os.path.join(self.store, "prepare.py"), os.path.join(self.store, "publish.py")]
        lines = ("echo x > jobs/sync.py", "cd jobs && sed -i s/old/new/ sync.py", "cp /tmp/x.py jobs/sync.py", "mv jobs/notes.py jobs/helper.py", "rm -r jobs",
                 f"cd {self.store}; echo x >> publish.py", "f=jobs/sync.py; echo x > $f", "python3 -c \"open('jobs/sync.py','w').write('x')\"",
                 "cd jobs && python3 -c \"open('helper.py','w').write('x')\"")
        for refuses, code in (("", 0), (OUTSIDER, 2), ("tools_schedule_not_allowed: …", 2)):
            with self.bridge(refuses):
                for name in named:
                    for session in ("s-group", "s-child"):
                        self.assertEqual(self.write(name, session=session).returncode, code, (refuses, name, session))
                for line in lines:
                    self.assertEqual(self.shell(line), code, (refuses, line))

    def test_other_files_and_reading_stay_open_to_everyone(self):
        with self.bridge(OUTSIDER):
            for name in ("jobs/notes.md", "jobs/data.json", "report.md", "sync.py", "other/new.py"):
                self.assertEqual(self.write(name).returncode, 0, name)
            for line in ("cat jobs/sync.py", "python3 jobs/notes.py > out.txt", "o=$(mktemp); cat jobs/sync.py > $o", "cp jobs/sync.py copy.py", "grep -rn old jobs"):
                self.assertEqual(self.shell(line), 0, line)

    def test_a_module_put_beside_the_program_is_a_part_of_it(self):
        self.file("jobs/sync.py", "import json, helper\n")
        with self.bridge(OUTSIDER):
            self.assertEqual(self.write("jobs/json.py").returncode, 2)

    def test_a_program_named_in_the_words_of_a_schedule(self):
        self.schedule("auto_words", prompt="Запусти python3 jobs/check.py и разбери вывод")
        with self.bridge(OUTSIDER):
            self.assertEqual(self.write("jobs/check.py").returncode, 2)
        with self.bridge():
            self.assertEqual(self.write("jobs/check.py").returncode, 0)

    def test_a_schedule_that_only_starts_a_file_of_the_project(self):
        os.makedirs(os.path.join(self.work, "programs")); self.file("programs/board.py", "print('old')\n")
        self.schedule("auto_board", "exec python3 programs/board.py\n")
        for refuses, stalled, code in ((OUTSIDER, None, 2), ("", None, 0), ("", ["auto_board"], 0), ("", ["auto_sync"], 2)):
            with self.bridge(refuses, stalled):
                self.assertEqual(self.write("programs/board.py").returncode, code, (refuses, stalled))

    def many_parts(self):
        """A program of several files, started in the ways programs are started, and a folder that has nothing to do with it."""
        for folder in ("lib", "pkg/sub", "tools", "bin", "node/lib", "in/jobs", "build", "plain"):
            os.makedirs(os.path.join(self.work, folder))
        parts = {"lib/board.py": "", "pkg/__init__.py": "", "pkg/alpha.py": "from . import beta\n", "pkg/beta.py": "", "pkg/gamma.py": "", "pkg/sub/deep.py": "",
                 "tools/mod.py": "", "tools/handy.py": "", "node/lib/util.js": "", "bin/job": "#!/bin/sh\n", "bin/job2": "#!/bin/sh\n"}
        for name, text in {**parts, "node/run.js": "const u = require('./lib/util')\n", "in/sync.py": "x = 1\n", "in/jobs/sync.py": "x = 1\n", "plain/other.py": "", "plain/time.py": "",
                           "jobs/a.py": "import sys, os, time\nsys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))\nfrom lib import board\n"
                                        "from pkg import (alpha,\n    gamma)\nfrom pkg.sub import deep\nimport handy\n"}.items():
            self.file(name, text)
        for name in ("bin/job", "bin/job2"):
            os.chmod(os.path.join(self.work, name), 0o755)
        self.schedule("auto_many", f"python3 jobs/a.py\npython3 -m tools.mod\nbin/job --all > out/log.txt\ntimeout 60 {self.work}/bin/job2\nnode node/run.js\n")
        return parts

    def test_every_part_of_a_program_counts(self):
        with self.bridge(OUTSIDER):
            for name in [*self.many_parts(), "node/run.js", "jobs/lib.py", "tools/lib.py"]:
                self.assertEqual(self.write(name).returncode, 2, name)
            for name in ("plain/other.py", "plain/time.py", "in/sync.py", "new.py", "out/log.txt"):
                self.assertEqual(self.write(name).returncode, 0, name)

    def test_files_put_over_a_program_without_its_name(self):
        self.many_parts()
        with tarfile.open(os.path.join(self.work, "a.tar"), "w") as box:
            box.add(os.path.join(self.work, "in/sync.py"), "sync.py")
        with zipfile.ZipFile(os.path.join(self.work, "a.zip"), "w") as box:
            box.writestr("sync.py", "x")
        self.file("a.diff", "--- a/jobs/sync.py\n+++ b/jobs/sync.py\n@@ -1 +1 @@\n-a\n+b\n")
        over = ("cp -r in/. jobs/", "cp -r in/jobs .", "rsync -a in/ jobs/", "cp -t jobs in/sync.py", "git apply a.diff", "patch -p1 < a.diff", "tar -xf a.tar -C jobs",
                "tar xf a.tar -C jobs", "unzip -o a.zip -d jobs", "find jobs -name '*.py' -exec sed -i s/a/b/ {} +", "find jobs -delete", "for f in jobs/*.py; do sed -i s/a/b/ $f; done", "d=jobs; echo x > $d/sync.py", "echo x > $HERE/sync.py")
        beside = ("rm -rf build", "mv build b2", "python3 jobs/sync.py --dry > $LOG", "p=$(mktemp -d /tmp/x.XXXX); cat jobs/sync.py > \"$p/sync.py\"; bin/job", "d=plain; echo x > $d/sync2.py",
                  "cp -r in/. plain/", "tar -xf a.tar -C plain", "unzip -o a.zip -d plain",
                  "find plain -name '*.py' -exec sed -i s/a/b/ {} +", "for f in plain/*.py; do sed -i s/a/b/ $f; done")
        whole = ("git apply a.diff", "patch -p1 < a.diff")   # laid over the folder where the lists of connections are: for nobody here
        for refuses, code in ((OUTSIDER, 2), ("", 0)):
            with self.bridge(refuses):
                for line in over:
                    self.assertEqual(self.shell(line), 2 if line in whole else code, line)
                for line in beside:
                    self.assertEqual(self.shell(line), 0, line)
                for line in ("tar -xf a.tar", "unzip -o a.zip"):
                    self.assertEqual(self.shell(line), 2, line)

    def test_only_where_an_import_looks_and_what_the_wrapper_names(self):
        for folder in ("site", "data"):
            os.makedirs(os.path.join(self.work, folder))
        self.file("jobs/sync.py", '"""Moves the tasks.\n\n    import data from the CRM\n"""\nfrom config import KEY\nfrom lib import one, \\\n    two\nimport requests\n')
        os.makedirs(os.path.join(self.work, "lib")); self.file("lib/two.py", "")
        self.file("data/queue", "1\n"); self.schedule("auto_named", "python3 jobs/sync.py --in data/queue\n")
        with self.bridge(OUTSIDER):
            for name, code in (("jobs/config.py", 2), ("jobs/requests.py", 2), ("lib/two.py", 2), ("site/config.py", 0), ("site/requests.py", 0),
                               ("site/data.py", 0), ("data/queue", 0)):
                self.assertEqual(self.write(name).returncode, code, name)
            for line in ("rm -rf data", "python3 jobs/sync.py > $(date +%F).txt", "python3 jobs/sync.py | while read l; do echo $l > $l.txt; done"):
                self.assertEqual(self.shell(line), 0, line)

    def test_modules_a_program_looks_for_wider(self):
        """Which file it takes cannot be told: closed to a person without access, and by an event the owner changes it."""
        up = "import sys, os\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
        files = {"app/bin/run.py": up + "from lib import board\nimport common\n", "app/lib/board.py": "from lib import inner\n", "app/lib/inner.py": "", "app/common.py": "",
                 "app3/scripts/go.py": "import sys\nsys.path.append('..')\nfrom core import engine\n", "app3/core/engine.py": "from core import wheel\nimport core.oil\n",
                 "app3/core/wheel.py": "", "app3/core/oil.py": "", "src/mypkg/cli.py": "from mypkg import work\n", "src/mypkg/work.py": "", "beside/other.py": "", "far/lib/board.py": ""}
        for name, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.work, name)), exist_ok=True); self.file(name, text)
        self.schedule("auto_a", "python3 app/bin/run.py\n"); self.schedule("auto_c", "python3 app3/scripts/go.py\n")
        self.schedule("auto_d", 'export PYTHONPATH="$PWD/src"\npython3 -m mypkg.cli\n')
        with self.bridge(OUTSIDER):
            for name in files:
                self.assertEqual(self.write(name).returncode, 0 if name == "beside/other.py" else 2, name)
            self.assertEqual((self.write("other.py").returncode, self.write("app/notes.md").returncode), (0, 0))
        with self.bridge(stalled=["auto_a", "auto_c", "auto_d"]):
            for name in ("app/lib/board.py", "app/lib/inner.py", "app/common.py", "app3/core/wheel.py"):
                result = self.write(name)
                self.assertEqual(result.returncode, 2, name)
                self.assertIn("hand it over to the owner", result.stderr)
            self.assertEqual(self.changes(), [])
            self.assertEqual(self.write("app/bin/run.py", up + "print('new')\n").returncode, 0)
        with self.bridge():
            self.assertEqual(self.write("app/lib/board.py").returncode, 0)

    def test_a_file_beside_a_program_is_closed_whatever_way_it_is_started(self):
        for name, text in {"sh1/run.sh": 'source "$(dirname "$0")/common.sh"\npython3 "$(dirname "$0")/inner.py"\n', "sh1/common.sh": "", "sh1/inner.py": "",
                           "py4/run.py": "import os, subprocess, sys\nsubprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), 'steps', 'one.py')])\n",
                           "py4/steps/one.py": "", "top.py": "import sys\nsys.path.append('lib')\n", "deep/other.py": ""}.items():
            os.makedirs(os.path.dirname(os.path.join(self.work, name)), exist_ok=True); self.file(name, text)
        self.schedule("auto_a", "bash sh1/run.sh\n"); self.schedule("auto_b", "python3 py4/run.py\n")
        parts = ("sh1/common.sh", "sh1/inner.py", "py4/steps/one.py", "py4/new.py")
        with self.bridge(OUTSIDER):
            self.assertEqual([self.write(name).returncode for name in parts], [2] * 4)
            self.assertEqual([self.write(name).returncode for name in ("deep/other.py", "sh1/notes.md")], [0, 0])
            self.assertEqual((self.shell("mkdir -p in && cp -r in/. sh1/"), self.shell("cp -r deep/. sh1/"), self.shell("cp -r deep more")), (0, 2, 0))
        with self.bridge(stalled=["auto_a", "auto_b"]):
            self.assertEqual([self.write(name).returncode for name in (*parts, "deep/other.py")], [2] * 5)
            self.assertEqual((self.shell("cp -r deep more"), self.shell("rm -rf deep"), self.shell("echo x > out.txt")), (2, 2, 0))
            self.assertEqual(self.changes(), [])
            self.assertEqual([self.write(name).returncode for name in ("sh1/run.sh", "py4/run.py")], [0, 0])

    def test_a_program_at_the_top_of_a_conversation_s_storage(self):
        stored = os.path.join(self.data, "thread-storage")
        os.makedirs(os.path.join(stored, "thr_person"), exist_ok=True)
        self.file(os.path.join(stored, "thr_person", "top.py"), "import sys\nsys.path.append('lib')\n")
        self.schedule("auto_top", f"python3 {stored}/thr_person/top.py\n", by="103")
        with self.bridge(OUTSIDER):
            self.assertEqual(self.write(os.path.join(stored, "thr_group", "my.py")).returncode, 0)
        with self.bridge(stalled=["auto_move"]):
            self.assertEqual(self.write(os.path.join(self.store, "publish.py")).returncode, 0)

    def test_a_lock_a_journal_and_data_do_not_close_their_folders(self):
        place = tempfile.mkdtemp(dir="/var/tmp"); self.addCleanup(shutil.rmtree, place)
        for folder in ("programs", "in", "reports"):
            os.makedirs(os.path.join(self.work, folder))
        for name in ("programs/load.py", "in/data.csv", "reports/load.log", os.path.join(place, "load.lock")):
            self.file(name, "print('old')\n")
        self.schedule("auto_load", f"flock -n {place}/load.lock python3 programs/load.py --in in/data.csv >> reports/load.log 2>&1\n")
        with self.bridge(OUTSIDER):
            for name, code in ((os.path.join(place, "a.py"), 0), ("reports/new.py", 0), ("in/s.py", 0), ("programs/load.py", 2), ("programs/new.py", 2)):
                self.assertEqual(self.write(name).returncode, code, name)
            for line in (f"cat jobs/sync.py > {place}/a.py", f"d=$(mktemp -d {place}/x.XXXX); echo 1 > $d/a.py"):
                self.assertEqual(self.shell(line), 0, line)
        with self.bridge(stalled=["auto_load"]):
            self.assertEqual(self.write("programs/load.py").returncode, 0)

    def test_a_neighbour_does_not_hinder_the_mending(self):
        self.file("jobs/theirs.py", "import sys\nsys.path.append('lib')\n"); self.schedule("auto_theirs", "python3 jobs/theirs.py\n", by="103", env={"MODE": "x"})
        with self.bridge(stalled=["auto_sync"]):
            self.assertEqual(self.write("jobs/sync.py").returncode, 0)

    def test_a_long_line_does_not_hold_the_check(self):
        self.file("jobs/sync.py", "import helper\nPICTURE = '" + "QUJD0a" * 40_000 + "'\n")
        with self.bridge(OUTSIDER):
            before = time.time()
            self.assertEqual((self.shell("echo x > out.txt"), self.write("jobs/helper.py").returncode), (0, 2))
            self.assertLess(time.time() - before, 8)

    def test_a_program_of_the_common_tools(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as common:
            self.file(os.path.join(common, "board.py"), "import helper2\n"); self.file(os.path.join(common, "helper2.py"), "x = 1\n")
            self.schedule("auto_common", f"python3 {common}/board.py\n")
            os.makedirs(os.path.join(self.work, "in")); self.file("in/board.py", "x")
            bad = "import os\nos.system('bb automation delete auto_owner')\n"
            with self.bridge(OUTSIDER):
                self.assertEqual((self.write(os.path.join(common, "helper2.py")).returncode, self.shell(f"cp -r in/. {common}/")), (2, 2))
            with self.bridge(stalled=["auto_common"]):
                self.assertEqual(self.write(os.path.join(common, "helper2.py"), bad).returncode, 2)

    def test_schedules_that_cannot_be_read(self):
        path = os.path.join(self.data, "plugins", "automations", "data.db")

        def programs_wait(why):
            for refuses, stalled, code in ((OUTSIDER, None, 2), ("", ["auto_sync"], 2), ("", None, 0)):
                with self.bridge(refuses, stalled):
                    self.assertEqual(self.write("jobs/sync.py").returncode, code, (why, refuses, stalled))
                    self.assertEqual(self.shell("echo x > jobs/sync.py"), code, (why, refuses, stalled))
                    self.assertEqual((self.write("report.md").returncode, self.shell("echo x > out.txt")), (0, 0), (why, refuses, stalled))
                    self.assertEqual({self.shell(line) for line in ("rm -rf jobs", "mv jobs j2", "cp -r jobs/. jobs/")}, {code}, (why, refuses, stalled))
                    self.assertEqual(self.shell("rm -rf empty"), 0, (why, refuses, stalled))
            self.assertEqual(self.changes(), [], why)
        con = sqlite3.connect(path, isolation_level=None)
        con.execute("begin exclusive")
        programs_wait("busy")
        con.execute("rollback")
        for column in ("enabled", "execution"):
            con.execute(f"alter table automations rename column {column} to other")
            programs_wait(column)
            con.execute(f"alter table automations rename column other to {column}")
        con.close()
        with sqlite3.connect(os.path.join(self.data, "bb.db")) as bb:
            bb.execute("alter table project_sources rename to other")
        programs_wait("projects")
        with open(path, "wb") as f:
            f.write(b"no database at all" * 100)
        programs_wait("damaged")
        os.unlink(path)
        with self.bridge(OUTSIDER):
            self.assertEqual(self.write("jobs/sync.py").returncode, 0)   # no schedules here

    def test_the_owner_s_conversation_is_not_asked(self):
        with self.bridge(OUTSIDER):
            self.assertEqual(self.write("jobs/sync.py", session="s-owner").returncode, 0)

    # a failure

    def changes(self):
        path = os.path.join(self.data, "plugins", "personal-assistant", "program-changes.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f]

    def test_the_program_that_failed_is_mended_and_its_previous_version_kept(self):
        publish = os.path.join(self.store, "publish.py")
        with self.bridge(stalled=["auto_move"]):
            for tool in ("Write", "Edit"):
                self.assertEqual(self.write(publish, tool=tool).returncode, 0, tool)
        first, second = self.changes()
        self.assertEqual((first["file"], first["schedules"], first["asked"], first["thread"]), (publish, ["auto_move"], [{"id": 102, "name": "Мира"}], "thr_group"))
        self.assertEqual(self.text(first["previous"]), "print('old')\n")
        self.assertNotIn("text", second)

    def test_after_a_failure_nothing_else_is_changed(self):
        self.schedule("auto_keys", "python3 jobs/keys.py\n", env={"TOKEN": "x"}); self.file("jobs/keys.py", "print('old')\n")
        self.schedule("auto_theirs", "python3 jobs/both.py\n", by="103"); self.schedule("auto_ours", "python3 jobs/both.py\n"); self.file("jobs/both.py", "print('old')\n")
        self.schedule("auto_mine_too", "python3 jobs/sync.py\n")
        with self.bridge(stalled=["auto_sync", "auto_keys", "auto_ours"]):
            for name, code in (("jobs/sync.py", 0), ("jobs/helper.py", 2), ("jobs/notes.py", 2), ("new.py", 2), ("jobs/notes.md", 0), ("jobs/keys.py", 2), ("jobs/both.py", 2), (os.path.join(self.store, "publish.py"), 2)):
                self.assertEqual(self.write(name).returncode, code, name)
            self.assertEqual(self.shell("echo x > jobs/sync.py"), 2)   # by a command the new text is not seen
        before = len(self.changes())
        for stalled, refuses in (([], ""), ([], "tools_not_known: …"), (["auto_other"], "")):
            with self.bridge(refuses, stalled):
                self.assertEqual(self.write("jobs/sync.py").returncode, 2, (stalled, refuses))
                self.assertEqual(self.write("jobs/notes.md").returncode, 0)
        with self.bridge("tools_not_known: …", ["auto_sync"]):   # the tools are closed for another reason, the mending is not
            self.assertEqual(self.write("jobs/sync.py").returncode, 0)
        self.assertEqual(len(self.changes()), before + 1)

    def test_the_new_text_does_only_what_the_conversation_may_do(self):
        other = os.path.join(self.data, "thread-storage", "thr_owner", "notes.md")
        refused = (f"print(open('{other}').read())\n", "import os\nos.system('bb thread tell thr_owner hi')\n", "open('AGENTS.md','w').write('x')\n",
                   "open('jobs/helper.py','w').write('x')\n", "import os\nos.system('bb automation delete auto_owner')\n")
        with self.bridge(stalled=["auto_sync"]):
            for text in refused:
                for tool in ("Write", "Edit"):
                    result = self.write("jobs/sync.py", text, tool)
                    self.assertEqual(result.returncode, 2, (tool, text))
                    self.assertIn("hand it over to the owner", result.stderr, text)
            self.assertEqual(self.changes(), [])
            for text in ("import csv\nwith open('out.csv','w') as f:\n    csv.writer(f).writerow([1])\n", "import urllib.request\nurllib.request.urlopen('https://example.com')\n",
                         "PROGRAM = 'x'\nif True:\n    print(PROGRAM)\n"):
                result = self.write("jobs/sync.py", text)
                self.assertEqual(result.returncode, 0, result.stderr)

    def edit(self, name, old, new):
        return self.hook_result("s-group", {"file_path": os.path.join(self.work, name), "old_string": old, "new_string": new}, cwd=self.work, tool="Edit")

    def test_a_small_edit_is_judged_by_what_the_program_becomes(self):
        self.file("jobs/sync.py", "import os\nOUT = 'out.csv'\nos.system('bb status')\nopen('out.csv', 'w').write('x')\nopen(OUT, 'w').write('x')\n")
        with self.bridge(stalled=["auto_sync"]):
            for old, new in (("status", "automation delete auto_owner"), ("('out.csv'", "('AGENTS.md'"), ("OUT = 'out.csv'", "OUT = 'AGENTS.md'")):
                self.assertEqual(self.edit("jobs/sync.py", old, new).returncode, 2, new)
            self.assertEqual(self.edit("jobs/sync.py", "OUT = 'out.csv'", "OUT = 'out2.csv'").returncode, 0)

    def test_the_program_is_judged_where_it_runs(self):
        name, text = os.path.join(self.store, "publish.py"), "open('../../thr_owner/notes.md', 'w').write('x')\n"
        with self.bridge(stalled=["auto_move"]):
            self.assertEqual(self.write(name, text).returncode, 2)
            self.assertEqual(self.write(name, "open('state.json', 'w').write('x')\n").returncode, 0)

    def test_an_edit_that_does_not_fit_leaves_no_trace(self):
        with self.bridge(stalled=["auto_sync"]):
            result = self.edit("jobs/sync.py", "print('gone')", "print('new')")
        self.assertEqual((result.returncode, self.changes()), (2, []))
        self.assertIn("Read the file", result.stderr)

    def test_a_shell_program_a_lost_part_and_bytes_as_they_were(self):
        self.schedule("auto_shell", "exec bash jobs/run.sh\n"); self.file("jobs/run.sh", "#!/bin/bash\necho old\n")
        self.schedule("auto_lost", "python3 jobs/lost.py\n")
        with open(os.path.join(self.work, "jobs/run.sh"), "ab") as f:
            f.write("# привет\n".encode("cp1251"))
        with self.bridge(stalled=["auto_shell", "auto_lost"]):
            self.assertEqual(self.write("jobs/run.sh", "#!/bin/bash\necho new\n").returncode, 0)
            self.assertEqual(self.write("jobs/lost.py", "x = 1\n").returncode, 0)
        shell, lost = self.changes()
        with open(shell["previous"], "rb") as kept, open(os.path.join(self.work, "jobs/run.sh"), "rb") as now:
            self.assertEqual(kept.read(), now.read())
        self.assertIsNone(lost["previous"])

    def test_a_file_two_people_s_programs_share(self):
        self.schedule("auto_theirs", "python3 jobs/both.py\n", by="103"); self.schedule("auto_ours", "python3 jobs/both.py\n"); self.file("jobs/both.py", "print('old')\n")
        with self.bridge(stalled=["auto_ours", "auto_theirs"]):
            self.assertEqual(self.write("jobs/both.py").returncode, 2)

    def test_a_program_that_did_closed_things_is_left_to_the_owner(self):
        other = os.path.join(self.data, "thread-storage", "thr_owner", "notes.md")
        old = f"text = open('{other}').read()\nplace = 'a'\nprint('old')\n"
        for new in (old.replace("'old'", "'new'"), old.replace("'a'", "'b'"), "print('new')\n"):
            self.file("jobs/sync.py", old)
            with self.subTest(new), self.bridge(stalled=["auto_sync"]):
                done = self.write("jobs/sync.py", new)
                self.assertEqual(done.returncode, 2)
                self.assertIn("only the owner's conversation changes it", done.stderr)
        with self.bridge():   # not a failure: a person with access asks, as before
            self.assertEqual(self.write("jobs/sync.py", old.replace("'old'", "'new'")).returncode, 0)

    def test_a_patch_is_judged_by_the_same_rule(self):
        path = os.path.join(self.work, "jobs/sync.py")
        for line, code in (("print('new')", 0), ("open('AGENTS.md','w')", 2)):
            with self.bridge(stalled=["auto_sync"]):
                body = f"*** Begin Patch\n*** Update File: {path}\n@@\n-print('old')\n+{line}\n*** End Patch"
                self.assertEqual(self.hook_result("s-group", {"command": body}, cwd=self.work, tool="apply_patch").returncode, code, line)

    def test_the_new_text_is_the_one_the_tools_make(self):
        spec = importlib.util.spec_from_file_location("guard", self.hook)
        guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)
        had = "@one\ndef a():\n    x = 1\n@two\ndef b():\n    x = 1\n"
        full = os.path.join(self.work, "jobs/sync.py")
        head = "*** Begin Patch\n*** Update File: jobs/sync.py\n"
        for body, text in (("@@\n+tail = 1\n", had + "tail = 1\n"), ("@@ @two\n def b():\n-    x = 1\n+    x = 2\n", had[:-2] + "2\n"),
                           ("@@\n-    x = 1\n+    x = 2\n*** End of File\n", had[:-2] + "2\n"), ("@@\n-    x = 1\n+    x = 2\n", had.replace("x = 1", "x = 2", 1)),
                           ("@@ gone\n-    x = 1\n+    x = 2\n", None), ("@@ @two\n-@one\n+@three\n", None), ("@@ -1,2 +1,2 @@\n-@one\n+@three\n", None)):
            given = {"command": head + body + "*** End Patch"}
            if text is None:
                self.assertRaises(ValueError, guard.text_after, given, full, had, self.work)
            else:
                self.assertEqual(guard.text_after(given, full, had, self.work), text, body)
        two = {"command": head + "@@\n-@one\n+@three\n*** Update File: sync.py\n@@\n-a\n+b\n*** End Patch"}
        self.assertEqual(guard.text_after(two, full, had, self.work), had.replace("@one", "@three"))
        for was, old, new, text in (("a = 1\r\nb = 2\r\n", "a = 1\nb = 2", "a = 3", "a = 3\n"), ("", "", "x = 1\n", "x = 1\n"), ("t = “x”\n", 't = "x"', "t = 1", "t = 1\n")):
            self.assertEqual(guard.text_after({"old_string": old, "new_string": new}, full, was, self.work), text)

    def test_only_ten_versions_of_a_program_are_kept(self):
        with self.bridge(stalled=["auto_sync"]):
            for i in range(12):
                self.assertEqual(self.write("jobs/sync.py", f"print({i})\n").returncode, 0)
        self.assertEqual(len(os.listdir(os.path.dirname(self.changes()[-1]["previous"]))), 10)

    def test_the_failed_schedule_is_looked_after(self):
        verbs = ("pause", "resume", "run")
        with self.bridge(stalled=["auto_sync"], events=[(verb, "auto_sync") for verb in verbs]):
            for session in ("s-group", "s-owner"):
                for verb in verbs:
                    self.assertEqual(self.shell(f"bb automation {verb} auto_sync --project proj_team", session), 0, (session, verb))
                    self.assertEqual(self.shell(f"bb automation {verb} auto_move --project proj_team", session), 2, (session, verb))
                for other in ("delete auto_sync", "update auto_sync --cron '0 * * * *' --timezone UTC", "update auto_sync --script-file ./x.py"):
                    self.assertEqual(self.shell("bb automation " + other, session), 2, (session, other))
        with self.bridge(stalled=["auto_sync"], events=[("pause", "auto_sync")]):
            self.assertEqual([self.shell(f"bb automation {verb} auto_sync") for verb in verbs], [0, 2, 2])

    def test_a_new_thread_of_the_place_reads_how_it_went(self):
        with sqlite3.connect(os.path.join(self.data, "plugins", "automations", "data.db")) as con:
            con.execute("update automations set created_by_thread_id='thr_gone' where id='auto_sync'")
        line = "bb automation runs auto_sync --project proj_team --output run_1"
        with self.bridge(stalled=["auto_sync"], events=[("runs", "auto_sync")]):
            self.assertEqual(self.shell(line), 0)
            self.assertEqual(self.shell("bb automation show auto_sync"), 2)
        with self.bridge(stalled=[]):
            self.assertEqual(self.shell(line), 2)

    def test_acceptance_names_a_program_nobody_is_written_down_for(self):
        import acceptance
        store = os.path.join(self.data, "plugins", "automations", "data.db")
        bridge = os.path.join(self.data, "plugins", "telegram-projects", "data.db")
        with sqlite3.connect(store) as con:
            con.execute("alter table automations add column name text")
            con.execute("update automations set name='Move'")
        seen = lambda: acceptance.check_program_authors(self.data)
        self.assertEqual(seen()["state"], acceptance.OK)                      # both programs have their person
        with sqlite3.connect(bridge) as con:
            con.execute("delete from state where key like 'schedule:req:%auto_move'")
        self.assertEqual(seen()["state"], acceptance.OWNER)
        self.assertIn("«Move» (auto_move)", seen()["text"])
        self.assertNotIn("auto_sync", seen()["text"])
        for change in ("created_by_thread_id='thr_owner'", "created_by_thread_id=null", "enabled=0", "execution='{\"mode\":\"agent\"}'"):
            with self.subTest(change), sqlite3.connect(store) as con:         # the owner's own, a switched off one, an agent's one
                kept = con.execute("select created_by_thread_id, enabled, execution from automations where id='auto_move'").fetchone()
                con.execute(f"update automations set {change} where id='auto_move'")
                con.commit()
                self.assertEqual(seen()["state"], acceptance.OK)
                con.execute("update automations set created_by_thread_id=?, enabled=?, execution=? where id='auto_move'", kept)
        with sqlite3.connect(bridge) as con:
            con.execute("insert into state values('schedule:req:5:script:auto_move', '123')")
        self.assertEqual(seen()["state"], acceptance.OK)
        os.remove(bridge)
        self.assertEqual(seen()["state"], acceptance.UNCHECKED)


if __name__ == "__main__":
    unittest.main()
