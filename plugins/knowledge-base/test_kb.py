import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

KB = Path(__file__).with_name("kb.py")
REBUILD = "from pathlib import Path\nPath('INDEX.md').write_text('\\n'.join(sorted(str(p) for p in Path('topics').rglob('*.md'))))\n"


def run(root, *args, stdin=None):
    proc = subprocess.run([sys.executable, str(KB), "--root", str(root), *args], input=stdin,
                          capture_output=True, text=True)
    return proc.returncode, json.loads(proc.stdout)


class KbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "kb-rebuild.py").write_text(REBUILD)
        items = self.root / "topics" / "scraping" / "items"
        items.mkdir(parents=True)
        (items / "001-obscura.md").write_text(
            "---\nid: 001\nslug: obscura\nsource: https://github.com/a/obscura\ntype: github-repo\n"
            "date_added: 2026-01-01\nstatus: pointer\ntopic: scraping\ntags: [browser, stealth]\n---\n\n# Obscura\n\nHeadless browser.\n")
        (self.root / "INDEX.md").write_text("old")
        for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(self.root), *cmd], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_search_and_read(self):
        code, data = run(self.root, "search", "headless")
        self.assertEqual(code, 0)
        self.assertEqual(data["results"][0]["slug"], "obscura")
        code, data = run(self.root, "search", "--tag", "stealth")
        self.assertEqual(len(data["results"]), 1)
        code, data = run(self.root, "read", "scraping/1")
        self.assertIn("Headless browser", data["content"])

    def test_add_duplicate_and_remove(self):
        base = ["add", "--topic", "scraping", "--title", "Test", "--slug", "kb-test", "--type", "article", "--tags", "x"]
        code, data = run(self.root, *base, "--source", "https://www.github.com/A/obscura/tree/main", stdin="## Что внутри\nx")
        self.assertEqual(code, 3)
        self.assertEqual(data["status"], "duplicate")
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "t"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "t@t"], check=True)
        code, data = run(self.root, *base, "--source", "https://www.instagram.com/reel/XYZ/", stdin="## Что внутри\nx")
        self.assertEqual(code, 0, data)
        self.assertEqual(data["id"], "002")
        self.assertTrue(data["commit"])
        self.assertIn("INDEX.md", data["committed_files"])
        text = (self.root / data["path"]).read_text()
        self.assertIn("---\n\n# Test\n\n## Что внутри", text)
        code, data = run(self.root, "remove", "kb-test")
        self.assertEqual(data["status"], "removed")
        self.assertTrue(data["commit"])


class FirstUseTest(unittest.TestCase):
    def test_empty_base_created_on_first_use(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "kb"
            code, data = run(root, "topics")
            self.assertEqual(code, 0)
            self.assertEqual(data["topics"], [])
            self.assertTrue((root / "AGENTS.md").is_file())
            code, data = run(root, "add", "--topic", "tools", "--create-topic", "--title", "Tool", "--slug", "tool",
                             "--source", "https://example.com/tool", "--type", "article", "--tags", "x", stdin="Body")
            self.assertEqual(code, 0, data)
            self.assertTrue(data["commit"])
            self.assertIn("tools/items/001-tool.md", (root / "INDEX.md").read_text())

    def test_refuses_non_empty_foreign_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "other.txt").write_text("x")
            code, data = run(tmp, "topics")
            self.assertEqual(code, 2)
            self.assertIn("not a knowledge base", data["error"])


class SemanticSearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "kb"
        self.data_dir = Path(self.tmp.name) / "plugin-data"
        self.data_dir.mkdir(parents=True)
        self.db_path = self.data_dir / "vectors.db"
        (self.root / "scripts").mkdir(parents=True)
        (self.root / "scripts" / "kb-rebuild.py").write_text(REBUILD)

        scraping = self.root / "topics" / "scraping" / "items"
        scraping.mkdir(parents=True)
        (scraping / "001-obscura.md").write_text(
            "---\nid: 001\nslug: obscura\nsource: https://example.com/obscura\ntype: github-repo\n"
            "date_added: 2026-01-01\nstatus: pointer\ntopic: scraping\ntags: [browser, stealth]\n---\n\n"
            "# Obscura\n\n## Overview\n\nHeadless browser wrapper.\n\n"
            "## Stealth\n\nBypasses anti-bot fingerprinting cleanly.\n",
            encoding="utf-8",
        )
        agents = self.root / "topics" / "agents" / "items"
        agents.mkdir(parents=True)
        (agents / "001-planner.md").write_text(
            "---\nid: 001\nslug: planner\nsource: https://example.com/planner\ntype: article\n"
            "date_added: 2026-01-02\nstatus: researched\ntopic: agents\ntags: [workflow, planning]\n---\n\n"
            "# Task Planner\n\n## Overview\n\nBreaks complex work into small steps.\n",
            encoding="utf-8",
        )
        (self.root / "INDEX.md").write_text("old")
        for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(self.root), *cmd], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _start_mock_server(self, handler):
        sock_dir = self.data_dir / f"run-{time.time_ns()}"
        sock_dir.mkdir(parents=True, exist_ok=True)
        sock_path = sock_dir / "me-search.sock"
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(sock_path))
        srv.listen(8)
        srv.settimeout(0.1)
        stop_ev = threading.Event()
        received: list[dict] = []

        def loop():
            while not stop_ev.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    buf = b""
                    while not buf.endswith(b"\n"):
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                    if not buf:
                        continue
                    req = json.loads(buf.decode("utf-8"))
                    received.append(req)
                    resp = handler(req)
                    if resp is not None:
                        try:
                            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                        except OSError:
                            pass

        th = threading.Thread(target=loop, daemon=True)
        th.start()

        def close():
            stop_ev.set()
            srv.close()
            th.join(timeout=2)

        return sock_path, received, close

    def test_without_semantic_output_unchanged_and_empty_query_lists(self):
        code, data = run(self.root, "search", "headless")
        self.assertEqual(code, 0)
        self.assertEqual(data["mode"], "all-terms")
        self.assertEqual(set(data.keys()), {"query", "topic", "tag", "mode", "total", "results"})
        self.assertEqual(data["results"][0]["slug"], "obscura")

        # Empty query with --semantic still lists newest without calling daemon
        unused_sock = self.data_dir / "unused.sock"
        code, data = run(
            self.root,
            "--semantic",
            "--search-socket",
            str(unused_sock),
            "--search-db",
            str(self.db_path),
            "search",
        )
        self.assertEqual(code, 0)
        self.assertEqual(data["mode"], "list")
        self.assertEqual(data["results"][0]["slug"], "planner")

    def test_filters_applied_before_semantic_scoring(self):
        embedded: dict[str, str] = {}

        def handler(req):
            op = req["op"]
            if op == "ping":
                return {"ok": True, "model": "mock"}
            if op == "missing":
                return {"ok": True, "missing": [i for i in req["ids"] if i not in embedded]}
            if op == "embed":
                for it in req["items"]:
                    embedded[it["id"]] = it["text"]
                return {"ok": True, "embedded": len(req["items"]), "skipped": 0}
            if op == "score":
                return {"ok": True, "scores": [{"id": i, "score": 0.9} for i in req["ids"]]}
            return {"ok": True}

        sock, received, close = self._start_mock_server(handler)
        try:
            # Topic filter: only scraping chunks sent to score
            code, data = run(
                self.root,
                "--semantic",
                "--search-socket",
                str(sock),
                "--search-db",
                str(self.db_path),
                "search",
                "--topic",
                "scraping",
                "steps",
            )
            self.assertEqual(code, 0)
            self.assertEqual(data["mode"], "hybrid")
            self.assertEqual([r["slug"] for r in data["results"]], ["obscura"])
            score_ids = next(r["ids"] for r in reversed(received) if r["op"] == "score")
            for cid in score_ids:
                self.assertIn("Obscura", embedded[cid])
                self.assertNotIn("Task Planner", embedded[cid])

            # Tag filter: only planning chunks sent to score
            received.clear()
            code, data = run(
                self.root,
                "--semantic",
                "--search-socket",
                str(sock),
                "--search-db",
                str(self.db_path),
                "search",
                "--tag",
                "planning",
                "browser",
            )
            self.assertEqual(code, 0)
            self.assertEqual(data["mode"], "hybrid")
            self.assertEqual([r["slug"] for r in data["results"]], ["planner"])
            score_ids = next(r["ids"] for r in reversed(received) if r["op"] == "score")
            for cid in score_ids:
                self.assertIn("Task Planner", embedded[cid])
                self.assertNotIn("Obscura", embedded[cid])
        finally:
            close()

    def test_semantic_error_timeout_and_missing_binary_fallback_to_words(self):
        # 1) Missing binary -> word fallback
        code, data = run(
            self.root,
            "--semantic",
            "--search-socket",
            str(self.data_dir / "absent.sock"),
            "--search-db",
            str(self.db_path),
            "--search-binary",
            str(self.data_dir / "no-me-search"),
            "search",
            "headless",
        )
        self.assertEqual(code, 0)
        self.assertEqual(data["mode"], "all-terms")
        self.assertEqual(data["results"][0]["slug"], "obscura")

        # 2) Daemon returns error -> word fallback
        def err_handler(req):
            if req["op"] == "ping":
                return {"ok": True, "model": "mock"}
            return {"ok": False, "error": "boom"}

        sock_err, _, close_err = self._start_mock_server(err_handler)
        try:
            code, data = run(
                self.root,
                "--semantic",
                "--search-socket",
                str(sock_err),
                "--search-db",
                str(self.db_path),
                "search",
                "headless",
            )
            self.assertEqual(code, 0)
            self.assertEqual(data["mode"], "all-terms")
            self.assertEqual(data["results"][0]["slug"], "obscura")
        finally:
            close_err()

        # 3) Daemon times out -> word fallback
        def slow_handler(req):
            if req["op"] == "ping":
                return {"ok": True, "model": "mock"}
            time.sleep(0.8)
            return {"ok": True, "missing": []}

        sock_slow, _, close_slow = self._start_mock_server(slow_handler)
        try:
            code, data = run(
                self.root,
                "--semantic",
                "--search-socket",
                str(sock_slow),
                "--search-db",
                str(self.db_path),
                "--search-timeout",
                "0.25",
                "search",
                "headless",
            )
            self.assertEqual(code, 0)
            self.assertEqual(data["mode"], "all-terms")
            self.assertEqual(data["results"][0]["slug"], "obscura")
        finally:
            close_slow()

    def test_multi_chunk_item_deduplicated_with_best_chunk_snippet(self):
        embedded: dict[str, str] = {}

        def handler(req):
            op = req["op"]
            if op == "ping":
                return {"ok": True, "model": "mock"}
            if op == "missing":
                return {"ok": True, "missing": [i for i in req["ids"] if i not in embedded]}
            if op == "embed":
                for it in req["items"]:
                    embedded[it["id"]] = it["text"]
                return {"ok": True, "embedded": len(req["items"]), "skipped": 0}
            if op == "score":
                # Give highest score to the Stealth section chunk of Obscura
                scored = []
                for cid in req["ids"]:
                    txt = embedded.get(cid, "")
                    sc = 0.99 if "fingerprinting" in txt else 0.50 if "Obscura" in txt else 0.10
                    scored.append({"id": cid, "score": sc})
                scored.sort(key=lambda x: -x["score"])
                return {"ok": True, "scores": scored}
            return {"ok": True}

        sock, _, close = self._start_mock_server(handler)
        try:
            code, data = run(
                self.root,
                "--semantic",
                "--search-socket",
                str(sock),
                "--search-db",
                str(self.db_path),
                "search",
                "anti-detection",
            )
            self.assertEqual(code, 0)
            self.assertEqual(data["mode"], "hybrid")
            slugs = [r["slug"] for r in data["results"]]
            # Obscura has multiple chunks, must appear exactly once
            self.assertEqual(slugs.count("obscura"), 1)
            self.assertEqual(slugs[0], "obscura")
            # Best-scoring chunk provides the snippet
            self.assertIn("fingerprinting", data["results"][0]["snippet"])
        finally:
            close()

    def test_modified_item_reembedded_and_index_batches_and_gc(self):
        stored: set[str] = set()
        batch_sizes: list[int] = []
        gc_calls: list[list[str]] = []

        def handler(req):
            op = req["op"]
            if op == "ping":
                return {"ok": True, "model": "mock"}
            if op == "missing":
                return {"ok": True, "missing": [i for i in req["ids"] if i not in stored]}
            if op == "embed":
                batch_sizes.append(len(req["items"]))
                for it in req["items"]:
                    stored.add(it["id"])
                return {"ok": True, "embedded": len(req["items"]), "skipped": 0}
            if op == "gc":
                keep = set(req["ids"])
                gc_calls.append(list(req["ids"]))
                removed = len(stored - keep)
                stored.intersection_update(keep)
                return {"ok": True, "deleted": removed}
            return {"ok": True}

        sock, _, close = self._start_mock_server(handler)
        try:
            code1, res1 = run(
                self.root,
                "--search-socket",
                str(sock),
                "--search-db",
                str(self.db_path),
                "index",
            )
            self.assertEqual(code1, 0, res1)
            self.assertEqual(res1["status"], "ok")
            self.assertGreater(res1["embedded"], 0)
            self.assertTrue(all(1 <= sz <= 4 for sz in batch_sizes))
            ids_before = set(stored)

            # Modify Obscura -> chunk id changes, index embeds new chunk and gc removes stale chunk
            p = self.root / "topics" / "scraping" / "items" / "001-obscura.md"
            p.write_text(p.read_text(encoding="utf-8") + "\nUpdated notes.\n", encoding="utf-8")

            code2, res2 = run(
                self.root,
                "--search-socket",
                str(sock),
                "--search-db",
                str(self.db_path),
                "index",
            )
            self.assertEqual(code2, 0, res2)
            self.assertGreater(res2["embedded"], 0)
            self.assertGreater(res2["gc_deleted"], 0)
            self.assertNotEqual(ids_before, stored)
        finally:
            close()


if __name__ == "__main__":
    unittest.main()
