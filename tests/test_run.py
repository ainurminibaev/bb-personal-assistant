"""The set itself: every test once, whether its file goes whole or in parts."""
import unittest
from collections import Counter
from pathlib import Path

from tests import run


class WholeSet(unittest.TestCase):
    def test_no_test_belongs_to_two_files(self):
        # A class imported by name into another file runs there once more.
        found = Counter()
        for file in sorted((run.ROOT / "tests").glob("test_*.py")):
            for name in set(run.names(unittest.defaultTestLoader.loadTestsFromName(f"tests.{file.stem}"))):
                if "_FailedTest" not in name:
                    found[name.removeprefix("tests.")] += 1
        self.assertGreater(len(found), 1000)
        self.assertEqual([name for name, times in found.items() if times > 1], [])

    def test_the_parts_of_a_file_are_all_its_tests_once(self):
        file = Path("tests/test_guest_thread_guard.py")
        whole = sorted(run.names(unittest.defaultTestLoader.loadTestsFromName("tests.test_guest_thread_guard")))
        cut = run.parts(file, run.PART * 4)
        self.assertEqual(len(cut), 4)
        self.assertEqual(sorted(test for _, tests in cut for test in tests), whole)
        self.assertEqual(run.parts(file, 5), [("test_guest_thread_guard", ["tests.test_guest_thread_guard"])])


if __name__ == "__main__":
    unittest.main()
