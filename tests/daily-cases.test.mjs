import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { registerHooks } from "node:module";
registerHooks({ resolve: (name, context, next) => next(/^\.\/[\w-]+$/.test(name) && context.parentURL?.endsWith(".ts") ? `${name}.ts` : name, context) });
const { runCase } = await import("../case-command.ts");
const { openCase, readCard, setCase } = await import("../cases.ts");

const ID = "auto_aaaaaaaaaaa";
function place() {
  const root = mkdtempSync(join(tmpdir(), "daily-cases-")), sent = [], data = {};
  const bb = { log: { warn() {} }, storage: { kv: { get: async k => data[k], set: async (k, v) => { data[k] = v; } } }, sdk: {
    projects: { list: async () => [{ id: "proj_1" }] },
    threads: { get: async () => ({ providerId: "codex" }), send: async a => { sent.push(a); } },
    plugins: { callRpc: async ({ pluginId }) => { if (pluginId !== "automations") throw Error("no bridge");
      return [{ id: ID, enabled: true, lastRunStatus: "succeeded", execution: { mode: "script" } }]; } } } };
  const work = runs => { data["own-runs"] = { recs: {}, sent: [], limits: {}, checked: 1, work: { [ID]: { at: 2, last: 2, runs, failed: 0, since: 1, project: "proj_1" } } }; };
  const run = (argv, ctx = {}, owner = "thr_owner") => runCase(bb, argv, ctx, root, id => id === "thr_owner", undefined, root, false, owner);
  return { root, sent, data, work, run, end: () => rmSync(root, { recursive: true, force: true }) };
}

test("15: a day without work and without overdue cases — no output, no turn; with work — one message, and nothing is counted off", async () => {
  const p = place();
  try {
    openCase(p.root, { title: "Перенос задач", chat: "owner", schedule: ID, expect: "все закрытые задачи есть на доске" });
    p.work(0);
    assert.deepEqual(await p.run(["check", "--daily"]), { exitCode: 0 }); assert.equal(p.sent.length, 0);
    p.work(10);
    const said = await p.run(["check", "--daily"]);
    assert.equal(said.exitCode, 0); assert.equal(p.sent.length, 1); assert.equal(p.sent[0].threadId, "thr_owner");
    assert.match(p.sent[0].input[0].text, /^\[ежедневная сверка дел\] Замечаний по делам: 0; программ по расписанию, у которых была работа: 1\./);
    assert.equal(p.data["own-runs:checked"], undefined);
    const seen = await p.run(["check", "--all"]);
    assert.match(seen.stdout, /Результаты программ:\n.*запусков с работой 10; должно получиться: «все закрытые задачи есть на доске»/s);
    assert.equal(p.data["own-runs:checked"], undefined, "a person at the terminal only looks");
  } finally { p.end(); }
});

test("a case that needs a step wakes too; a used-up limit does not; a refusal without an owner's conversation; not from a group", async () => {
  const p = place();
  try {
    openCase(p.root, { title: "Без шага", chat: "owner" });
    assert.match((await p.run(["check", "--daily"])).stdout, /замечаний 1/); assert.equal(p.sent.length, 1);
    p.data["own-runs"] = { recs: {}, sent: [], work: {}, limits: { codex: { since: 1 } } };
    assert.deepEqual(await p.run(["check", "--daily"]), { exitCode: 0 }); assert.equal(p.sent.length, 1);
    const lost = await p.run(["check", "--daily"], {}, null);
    assert.equal(lost.exitCode, 1); assert.match(lost.stderr, /ещё нет разговора/);
    assert.notEqual((await p.run(["check", "--daily"], { threadId: "thr_group" })).exitCode, 0);
  } finally { p.end(); }
});

test("14: the expected result is kept on the card and can be changed", () => {
  const p = place();
  try {
    const { id } = openCase(p.root, { title: "Перенос", chat: "owner", expect: "первое: \"с кавычками\"" });
    assert.equal(readCard(p.root, id).expect, "первое: \"с кавычками\"");
    setCase(p.root, id, { expect: "второе" }); assert.equal(readCard(p.root, id).expect, "второе");
  } finally { p.end(); }
});
