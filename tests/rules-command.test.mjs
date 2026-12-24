import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import plugin from "../dist/server.js";

async function command() {
  const kv = new Map();
  const data = mkdtempSync(join(tmpdir(), "rules-"));
  let run;
  await plugin({
    settings: { define: () => ({ get: async () => ({}), onChange() {} }) },
    agents: { configure() {}, registerTool() {}, contributeInstructions() {} },
    storage: { database: () => ({ exec() {}, prepare: () => ({ all: () => [{ name: "main", file: join(data, "data.db") }], get() {}, run() {} }) }),
               kv: { get: async k => kv.get(k), set: async (k, v) => { kv.set(k, v); }, delete: async k => { kv.delete(k); } } },
    cli: { register: c => { run = c.run; } },
    rpc: { register() {} },
    background: { schedule() {}, service() {} },
    experimental_hooks: { on() {} },
    experimental_aiServices: { register: () => ({ dispose() {} }) },
    sdk: { projects: { list: async () => [], get: async () => ({ sources: [] }) },
           threads: { get: async ({ threadId }) => ({ id: threadId }), list: async () => [], send: async () => ({}) },
           plugins: { getSettings: async () => ({ values: {} }), callRpc: async () => { throw Error("plugin_not_found"); } } },
  });
  return run;
}

test("С146: a guest's conversation cannot touch the version of the rules", async () => {
  const run = await command();
  for (const action of ["run", "status", "pause", "resume", "rollback"]) {
    const answer = await run(["rules-update", action], { threadId: "thr_guest", projectId: "proj_guest" });
    assert.equal(answer.exitCode, 1);
    assert.match(answer.stderr, /владелец/);
  }
});

test("С146: it cannot be switched on from a conversation or with anything else", async () => {
  const run = await command();
  for (const argv of [[], ["enable"], ["run", "--state", "/tmp/x"]])
    assert.equal((await run(["rules-update", ...argv], {})).exitCode, 2);
});

test("С146: the server's schedule may call it; until it is switched on a pass changes nothing and says nothing", async () => {
  const run = await command();
  assert.deepEqual(await run(["rules-update", "run"], {}), { exitCode: 0, stdout: "", stderr: "" });
  const status = await run(["rules-update", "status"], {});
  assert.equal(status.exitCode, 0);
  assert.notEqual(JSON.parse(status.stdout).enabled, true);
});
