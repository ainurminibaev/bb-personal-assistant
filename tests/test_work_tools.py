"""С36: the organisation's tools are written down with names; what is found and not written is named."""
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import acceptance  # noqa: E402
import completeness  # noqa: E402
import work_tools  # noqa: E402

STOCK = {"name": "Склад: остатки и заявки", "what": "остатки и сроки", "commands": ["stock"],
         "sockets": ["/run/stock/agent.sock"], "connections": ["stock-api"]}


class WorkTools(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="wt")
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.root, self.home, self.bin, self.run_ = (self.top / n for n in ("employee", "home", "bin", "run"))
        for d in (self.root, self.home / ".codex", self.bin, self.run_ / "stock", self.run_ / "systemd"):
            d.mkdir(parents=True)
        for name in ("stock", "vallis-pdf", "codex", "as-agent"):
            (self.bin / name).write_text("#!/bin/sh\n")
            (self.bin / name).chmod(0o755)
        (self.bin / "notes.txt").write_text("not a program")
        for path in ("stock/agent.sock", "systemd/notify", "bb-decide.sock"):
            s = socket.socket(socket.AF_UNIX)
            self.addCleanup(s.close)
            s.bind(str(self.run_ / path))
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"stock-api": {"url": "https://x.example"}, "tasks": {}}}))
        (self.home / ".codex" / "config.toml").write_text('[mcp_servers.context-mode]\n[mcp_servers.google-workspace]\n'
                                                           '[mcp_servers.old]\nenabled = false\n')
        self.where = {"codex_home": self.home / ".codex", "bins": (str(self.bin),), "run": str(self.run_)}

    def write(self, data):
        (self.root / work_tools.FILE).write_text(json.dumps(data, ensure_ascii=False))

    def check(self, description=None):
        return acceptance.check_unrecorded(self.root, self.home, description or {}, {}, **self.where)

    def test_a_new_command_connection_and_service_are_named_until_written_down(self):
        row = self.check()
        self.assertEqual(row["state"], acceptance.FAIL)
        for named in ("подключение stock-api", "подключение tasks", "команда stock", "команда as-agent", "локальная служба /run/stock/agent.sock"):
            self.assertIn(named, row["text"])
        for own in ("vallis-pdf", "codex", "notes", "systemd", "decide", "google", "context-mode", "old"):
            self.assertNotIn(own, row["text"])
        self.write({"tools": [STOCK], "service": ["as-agent"]})
        self.assertIn("подключение tasks", self.check()["text"])
        row = self.check({"mcp": {"tasks": {"url": "https://tasks.example", "what": "задачи"}}})
        self.assertEqual((row["state"], "Склад: остатки и заявки" in row["text"]), (acceptance.OK, True), row["text"])

    def test_connections_that_cannot_be_read_are_a_failure_not_none(self):
        self.write({"tools": [STOCK], "service": ["as-agent"]})
        for path in (self.root / ".mcp.json", self.home / ".codex" / "config.toml"):
            whole = path.read_text()
            path.write_text("{broken")
            row = self.check({"mcp": {"tasks": {}}})
            self.assertEqual((row["state"], path.name in row["text"]), (acceptance.FAIL, True), row["text"])
            path.write_text(whole)
        self.assertEqual(self.check({"mcp": {"tasks": {}}})["state"], acceptance.OK)

    def test_a_list_that_cannot_be_read_is_a_failure(self):
        for wrong in ({"tools": {}}, {"tools": [{"commands": ["x"]}]}, {"tools": [{**STOCK, "url": "x"}]}, {"tools": [{**STOCK, "sockets": "x"}]},
                      {"tools": [{**STOCK, "commands": ["/bin/x"]}]}, {"tools": [{**STOCK, "name": "https://x.example"}]}, {"other": []}):
            self.write(wrong)
            self.assertEqual(self.check()["state"], acceptance.FAIL, wrong)

    def test_the_guard_gets_the_names_alone_of_every_tool(self):
        self.write({"tools": [STOCK, {"name": "Отчёты", "commands": ["reports", "stock"]}], "commands": ["old"], "service": ["as-agent"]})
        completeness.put_guest_tools(os.getuid(), self.root / work_tools.FILE, self.top / "etc")
        put = json.loads((self.top / "etc" / f"{os.getuid()}.json").read_text())
        self.assertEqual(put, {"workTools": {"commands": ["old", "stock", "reports"], "sockets": ["/run/stock/agent.sock"]}})


if __name__ == "__main__":
    unittest.main()
