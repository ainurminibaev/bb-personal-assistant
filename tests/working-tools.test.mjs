import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { codexServers, hasBitrix, workingTools } from "../working-tools.ts";

test("С136: what is connected is named in people's words, unknown connections without their internal names", () => {
  const root = mkdtempSync(join(tmpdir(), "working-tools-"));
  try {
    const folder = join(root, "employee"), codexHome = join(root, ".codex"), list = join(root, "list.json");
    for (const d of [join(folder, "local"), join(folder, ".codex"), codexHome]) mkdirSync(d, { recursive: true });
    const put = (path, text) => writeFileSync(path, typeof text === "string" ? text : JSON.stringify(text));
    const names = () => workingTools(folder, { home: root, codexHome, list });
    assert.deepEqual(names(), [], "nothing connected");
    put(join(codexHome, "config.toml"), `[mcp_servers.context-mode]\ncommand = "x"\n[mcp_servers.google-workspace]\ncommand = "x"\n` +
      `[mcp_servers.google-workspace.env]\nTOKEN_FILE = "/secret/path"\n[mcp_servers.google-sheets]\n[mcp_servers.jira]\nenabled = false\n[mcp_servers."acme.internal"]\nurl = "https://acme.example"\n`);
    put(join(folder, ".mcp.json"), { mcpServers: { yougile: { url: "https://tasks.example" }, vallis_guest_platform: {} } });
    put(join(folder, "local", "tools-report.json"), { tools: [{ id: "persistent-browser", state: "installed" }, { id: "browser", state: "error" }] });
    put(list, { workTools: { commands: ["orders"] } });
    assert.deepEqual(names(), ["Google Диск, документы и таблицы", "задачи в YouGile", "браузер", "рабочие программы организации", "другие подключения"]);
    assert.doesNotMatch(names().join(), /acme|secret|orders|jira/i);
    put(join(folder, "guest-tools.json"), { tools: [{ name: "Склад: остатки и заявки", commands: ["orders"], connections: ["acme.internal"] }, { commands: ["x"] }] });
    assert.deepEqual(names(), ["Склад: остатки и заявки", "Google Диск, документы и таблицы", "задачи в YouGile", "браузер"], "written down: by its own name");
    put(join(folder, "guest-tools.json"), { workTools: { tools: [...Array(30).keys()].map(i => ({ name: "Инструмент " + i })).concat({ name: "https://acme.example" }) } });
    assert.deepEqual([names().length, names().at(-1), names().some(n => n.includes("://"))], [16, "другие подключения", false]);
    rmSync(join(folder, "guest-tools.json"));
    put(list, "{broken");
    put(join(folder, ".mcp.json"), "{broken");
    assert.deepEqual(names(), ["Google Диск, документы и таблицы", "браузер", "другие подключения"], "an unreadable file does not break the question");
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test("a Codex config names its servers, not their subsections", () => {
  assert.deepEqual(codexServers('[mcp_servers.a]\n[mcp_servers.a.tools.x]\nenabled = false\n[mcp_servers."b c"]\n[other]\nenabled = false\n'), ["a", "b c"]);
});

test("С167: a connection to Bitrix24 is seen in the agent's own list and in the project's catalog; one switched off is not", () => {
  const root = mkdtempSync(join(tmpdir(), "working-tools-"));
  try {
    const folder = join(root, "employee"), codexHome = join(root, ".codex"), has = f => hasBitrix(f, root, codexHome);
    for (const d of [join(folder, ".bb"), codexHome]) mkdirSync(d, { recursive: true });
    const sources = value => writeFileSync(join(folder, ".bb", "tool-sources.json"), typeof value === "string" ? value : JSON.stringify({ mcpServers: value }));
    assert.equal(has(folder), false);
    assert.equal(has(undefined), false);
    sources({ jira: { command: "x" }, bitrix24: { command: "x" } });
    assert.equal(has(folder), true);
    sources({ bitrix24: { command: "x", enabled: false } });
    assert.equal(has(folder), false);
    sources("{broken");
    assert.equal(has(folder), false);
    writeFileSync(join(codexHome, "config.toml"), `[mcp_servers.bitrix24]\ncommand = "x"\n`);
    assert.equal(has(undefined), true);
  } finally { rmSync(root, { recursive: true, force: true }); }
});
