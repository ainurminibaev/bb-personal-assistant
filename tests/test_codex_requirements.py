"""The server's Codex requirements: one value is added, what the administrator wrote stays."""
import os
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import acceptance
import codex_requirements as req


class Requirements(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "codex" / "requirements.toml"

    def write(self, text):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(text, encoding="utf-8")

    def test_a_new_file_is_readable_by_every_account(self):
        old = os.umask(0o077)
        try:
            self.assertTrue(req.put(self.path))
        finally:
            os.umask(old)
        self.assertEqual(self.path.read_text(), "[features]\nhooks = true\n")
        self.assertEqual((self.path.stat().st_mode & 0o777, self.path.parent.stat().st_mode & 0o777), (0o644, 0o755))
        self.assertIs(req.stands(self.path), True)
        self.assertFalse(req.put(self.path))

    def test_what_was_there_stays(self):
        for text in ("", "# note", 'allowed_approval_policies = ["on-request"]\n', "[features]\napps = false\n",
                     "[features] # ours\napps = false\n[other]\na = 1", "[mcp_servers.x]\nurl = 'y'\n"):
            with self.subTest(text):
                self.write(text)
                self.path.chmod(0o640)
                self.assertTrue(req.put(self.path))
                new = self.path.read_text()
                was = tomllib.loads(text)
                self.assertEqual(tomllib.loads(new), {**was, "features": {**was.get("features", {}), "hooks": True}})
                self.assertTrue(all(line in new.splitlines() for line in text.splitlines()))
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
                self.assertEqual([p.name for p in self.path.parent.iterdir()], ["requirements.toml"])

    def test_every_other_byte_stays(self):
        for data in (b'# a\r\nx = 1\r\n', b'[features] # ours\r\napps = false\r\n[b]\r\ny = 2\r\n', b'x = 1\r\n[features]',
                     b'x = 1\n\n\n', '# заметка\n[features]\t\napps = true'.encode(), b'a = 1\r\nb = 2\n'):
            with self.subTest(data):
                self.write("")
                self.path.write_bytes(data)
                self.assertTrue(req.put(self.path))
                new, end = self.path.read_bytes(), b"\r\n" if b"\r\n" in data else b"\n"
                at = next(i for i in range(len(new) + 1) if i == len(data) or new[i:i + 1] != data[i:i + 1])
                self.assertTrue(any(new[:k] + new[k + len(new) - len(data):] == data for k in range(at + 1)), new)
                self.assertIn(req.LINE, new.split(end))
                self.assertIs(req.stands(self.path), True)

    def test_the_reason_is_the_right_one(self):
        for text, said in (("[[features]]\na = 1\n", req.BY_HAND), ("[features]\nhooks = false\n", "другое значение hooks")):
            self.write(text)
            with self.assertRaisesRegex(ValueError, re.escape(said)):
                req.put(self.path)

    def test_a_file_that_cannot_be_added_to_for_sure_is_left(self):
        for text in ("[features]\nhooks = false\n", "features = { apps = false }\n", "features.apps = false\n[a]\nb = 1\n",
                     "features = 1\n", "not toml", 'a = """\n[features]\n"""\n[features.sub]\nb = 1\n'):
            with self.subTest(text):
                self.write(text)
                with self.assertRaises(ValueError):
                    req.put(self.path)
                self.assertEqual(self.path.read_text(), text)
                self.assertIsNot(req.stands(self.path), True)
                self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    def test_a_link_is_not_replaced(self):
        self.write("")
        target = self.path.with_name("real.toml")
        self.path.rename(target)
        self.path.symlink_to(target)
        with self.assertRaises(ValueError):
            req.put(self.path)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.read_text(), "")


class Acceptance(unittest.TestCase):
    def test_the_row(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"CODEX_HOME": ""}), \
                patch.object(acceptance.shutil, "which", return_value=None) as which:
            home, path = Path(folder), Path(folder) / "requirements.toml"
            self.assertIsNone(acceptance.check_codex_hooks(home, path))   # no Codex here
            which.return_value = "/usr/bin/codex"
            row = acceptance.check_codex_hooks(home, path)
            self.assertEqual(row["state"], acceptance.FAIL)
            self.assertIn("server-modules", str(row))
            path.write_text("[features]\nhooks = true\n")
            self.assertEqual(acceptance.check_codex_hooks(home, path)["state"], acceptance.OK)


if __name__ == "__main__":
    unittest.main()
