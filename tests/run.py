"""The whole set, several files at once, the slowest first; a long Python file goes in parts, by its own tests.

Run from the project's folder after the build: python3 tests/run.py [-j 4] [--node PATH] [--only WORD]
Prints what failed, how long the run took and the slowest pieces; tests/durations.json (the former run, seconds) sets the order."""
import argparse
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMES = ROOT / "tests" / "durations.json"
LONGEST = 900   # seconds for one piece
PART = 60   # a file longer than this is cut into parts of about so many seconds


def names(suite):
    for one in suite:
        if isinstance(one, unittest.TestSuite):
            yield from names(one)
        else:
            yield one.id()


def parts(file, seconds):
    """A file as it is, or its tests dealt out into parts. What cannot be loaded goes whole: the failure is then told by the run."""
    module = f"tests.{file.stem}"
    count = round(seconds / PART)
    if count < 2:
        return [(file.stem, [module])]
    listed = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from tests.run import names; import unittest; "
                             f"print(*names(unittest.defaultTestLoader.loadTestsFromName({module!r})), sep='\\n')"],
                            cwd=ROOT, capture_output=True, text=True)
    tests = [line for line in listed.stdout.splitlines() if line.startswith(module + ".")]
    if listed.returncode or len(tests) < 2:
        return [(file.stem, [module])]
    count = min(count, len(tests))
    return [(f"{file.stem} {n + 1}/{count}", tests[n::count]) for n in range(count)]


def run(piece):
    name, command = piece
    began = time.monotonic()
    try:
        done = subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors="replace", timeout=LONGEST)
    except subprocess.TimeoutExpired as late:
        return name, -1, time.monotonic() - began, 0, 0, f"no end in {LONGEST} s\n{(late.stdout or b'').decode(errors='replace')}"
    found = re.findall(r"^(?:Ran|# tests) (\d+)", done.stdout, re.M)
    skipped = re.findall(r"^(?:# skipped |.*\bskipped=)(\d+)", done.stdout, re.M)
    return name, done.returncode, time.monotonic() - began, sum(map(int, found)), sum(map(int, skipped)), done.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-j", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--node", default="node")
    parser.add_argument("--only", default="", help="files whose name has this word")
    parser.add_argument("--record", action="store_true", help="write this run's seconds to tests/durations.json")
    args = parser.parse_args()
    known = json.loads(TIMES.read_text()) if TIMES.exists() else {}
    work = []
    for file in sorted([*ROOT.glob("tests/test_*.py"), *ROOT.glob("tests/*.test.mjs")]):
        if args.only not in file.name:
            continue
        seconds = known.get(file.name, 5)
        if file.suffix == ".py":
            cut = parts(file, seconds)
            work += [(seconds / len(cut), (name, [sys.executable, "-m", "unittest", *tests])) for name, tests in cut]
        else:
            work.append((seconds, (file.name, [args.node, "--experimental-strip-types", "--test", "--test-reporter=tap", str(file.relative_to(ROOT))])))
    work.sort(key=lambda one: -one[0])
    began, took, failed, counted, left_out = time.monotonic(), {}, [], {"py": 0, "node": 0}, 0
    with concurrent.futures.ThreadPoolExecutor(args.j) as pool:
        for name, code, seconds, tests, skipped, said in pool.map(run, [piece for _, piece in work]):
            took[name] = seconds
            counted["node" if name.endswith(".mjs") else "py"] += tests
            left_out += skipped
            if code or not tests:
                failed.append(name)
                print(f"FAILED {name}, code {code}\n{said[-4000:]}", flush=True)
    whole = time.monotonic() - began
    print(f"{int(whole // 60)} min {int(whole % 60)} s; pieces {len(work)}, at once {args.j}; python {counted['py']}, node {counted['node']}, "
          f"skipped {left_out}; failed {len(failed)}")
    for name, seconds in sorted(took.items(), key=lambda one: -one[1])[:8]:
        print(f"{seconds:6.1f} s  {name}")
    if args.record and not args.only:
        files = {}
        for name, seconds in took.items():
            file = name if name.endswith(".mjs") else name.split()[0] + ".py"
            files[file] = files.get(file, 0) + seconds
        TIMES.write_text(json.dumps({name: round(files[name]) for name in sorted(files) if files[name] >= 5}, indent=1) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
