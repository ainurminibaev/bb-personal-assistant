import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import plugin from "../dist/server.js";

// An employee's BB: its own project inside the organization's copy and an older project of a group outside it (the
// conversation of the leaders' group lived there). No coordinator project in the settings, as after setup.py.
test("the bridge asks the rules for a group's project outside the copy: it gets the organization's rules and the role", async () => {
  const root = mkdtempSync(join(tmpdir(), "org-"));
  writeFileSync(join(root, "organization.yml"), "name: test\nemployees: [bot]\n");
  mkdirSync(join(root, "shared"));
  writeFileSync(join(root, "shared", "AGENTS.md"), "# Правила организации\nОтвечай там, где спросили.\n");
  const own = join(root, "employees", "bot");
  mkdirSync(own, { recursive: true });
  writeFileSync(join(own, "AGENTS.md"), "# Роль\n## Как работаешь\n- веду встречи\n");
  const old = mkdtempSync(join(tmpdir(), "botsman-team-"));
  let rpc;
  await plugin({
    settings: { define: () => ({ get: async () => ({}), onChange() {} }) },
    agents: { configure() {}, registerTool() {}, contributeInstructions() {} },
    storage: { database: () => ({ exec() {}, prepare: () => ({ all: () => [], get() {}, run() {} }) }), kv: { get: async () => undefined, set: async () => {}, delete: async () => {} } },
    cli: { register() {} }, rpc: { register: (_c, h) => { rpc = h; } }, background: { schedule() {}, service() {} },
    experimental_hooks: { on() {} }, experimental_aiServices: { register: () => ({ dispose() {} }) },
    sdk: { projects: { list: async () => [{ id: "own", sources: [{ path: own, isDefault: true }] }, { id: "group-old", sources: [{ path: old, isDefault: true }] }] },
      threads: { list: async () => [] },
      plugins: { getSettings: async () => ({ values: {} }), callRpc: async () => { throw Error("plugin_not_found"); } } },
  });
  await new Promise(r => setTimeout(r, 20));
  const rules = await rpc.turnRules({ projectId: "group-old" });
  assert.match(rules.text, /### Общие правила платформы/);
  assert.match(rules.text, /### Общие правила организации[\s\S]*Отвечай там, где спросили/);
  assert.match(rules.text, /### Твоя роль[\s\S]*веду встречи/);
  mkdirSync(join(own, "local"), { recursive: true });
  writeFileSync(join(own, "local", "agents-custom.md"), "Личное: жена просила купить хлеб.\n");
  assert.doesNotMatch((await rpc.turnRules({ projectId: "group-old" })).text, /хлеб/);   // nothing personal in a group
  assert.match((await rpc.turnRules({ projectId: "own" })).text, /хлеб/);
  // С178: a conversation with a folder of its own remembers how it was asked to write; in the shared folder the request
  // holds while the conversation goes on, and the agent says so.
  const inShared = (await rpc.turnRules({ projectId: "own" })).text;
  assert.match(inShared, /10\. [^\n]*пока идёт этот разговор[^\n]*в общие такую просьбу не пиши[^\n]*надо повторить/);
  assert.doesNotMatch(inShared, /запомни в его заметках/);
  assert.match((await rpc.turnRules({ projectId: "group-old" })).text, /надо повторить/);   // a plain project, no marker
  writeFileSync(join(old, ".vallis-conversation.json"), JSON.stringify({ installation: own }));
  const inOwn = (await rpc.turnRules({ projectId: "group-old" })).text;
  assert.match(inOwn, /10\. [^\n]*запомни в его заметках \(`local\/notes\.md`\)[^\n]*не убирает правду/);
  assert.doesNotMatch(inOwn, /надо повторить/);
});

// С177: two employees in one BB. A group whose project lies in neither folder: whose role it is cannot be told, and the
// coordinator project of the settings is not an answer. Each employee's own project still has its own role.
test("with two employees in one BB a group outside both folders gets no one's role", async () => {
  const root = mkdtempSync(join(tmpdir(), "org-"));
  writeFileSync(join(root, "organization.yml"), "name: test\nemployees: [anna, boris]\n");
  mkdirSync(join(root, "shared"));
  writeFileSync(join(root, "shared", "AGENTS.md"), "# Правила организации\n");
  const [anna, boris] = ["anna", "boris"].map(n => {
    const f = join(root, "employees", n);
    mkdirSync(f, { recursive: true });
    writeFileSync(join(f, "AGENTS.md"), `# Роль\n## Карта\nроль ${n}\n`);
    return f;
  });
  const old = mkdtempSync(join(tmpdir(), "group-"));
  let rpc;
  const values = { projectId: "anna" };
  await plugin({
    settings: { define: () => ({ get: async () => values, onChange() {} }) },
    agents: { configure() {}, registerTool() {}, contributeInstructions() {} },
    storage: { database: () => ({ exec() {}, prepare: () => ({ all: () => [], get() {}, run() {} }) }), kv: { get: async () => undefined, set: async () => {}, delete: async () => {} } },
    cli: { register() {} }, rpc: { register: (_c, h) => { rpc = h; } }, background: { schedule() {}, service() {} },
    experimental_hooks: { on() {} }, experimental_aiServices: { register: () => ({ dispose() {} }) },
    sdk: { projects: { list: async () => [["anna", anna], ["boris", boris], ["group-old", old]].map(([id, path]) => ({ id, sources: [{ path, isDefault: true }] })) },
      threads: { list: async () => [] },
      plugins: { getSettings: async () => ({ values }), callRpc: async () => { throw Error("plugin_not_found"); } } },
  });
  await new Promise(r => setTimeout(r, 20));
  const group = (await rpc.turnRules({ projectId: "group-old" })).text;
  assert.match(group, /### Общие правила платформы/);
  assert.doesNotMatch(group, /роль anna|роль boris|### Твоя роль/);
  assert.match((await rpc.turnRules({ projectId: "boris" })).text, /роль boris/);
  assert.doesNotMatch((await rpc.turnRules({ projectId: "boris" })).text, /роль anna/);
  assert.match((await rpc.turnRules({ projectId: "anna" })).text, /роль anna/);
});
