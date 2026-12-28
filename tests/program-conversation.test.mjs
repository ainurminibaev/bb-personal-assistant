import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

registerHooks({ resolve: (name, context, next) => next(/^\.\/[\w-]+$/.test(name) && context.parentURL?.endsWith(".ts") ? `${name}.ts` : name, context) });
const { asksOf, programConversation, REFUSED } = await import("../program-conversation.ts");

const ARGS = ["--automation", "auto_aaaaaaaaaaa", "--run", "run_1"];
/** BB with one program of a group's conversation, running now, made by a person who has access. */
function world(o = {}) {
  const asked = [];
  const ask = {
    schedule: async id => (asked.push(["schedule", id]), id === "auto_aaaaaaaaaaa" ? { projectId: "proj_1", createdByThreadId: "thr_maker", execution: { mode: "script" }, ...o.schedule } : undefined),
    runs: async () => o.runs ?? [{ id: "run_1", status: "running" }, { id: "run_0", status: "failed" }],
    kind: async thread => (asked.push(["kind", thread]), "kind" in o ? o.kind : "guest"),
    tools: async thread => (asked.push(["tools", thread]), o.tools ?? true),
    rights: async (id, thread) => { asked.push(["rights", id, thread]); if (o.broken) throw new Error("not_found"); return o.rights ?? { ok: true }; },
  };
  return { ask, asked };
}
const refusal = async (o, argv = ARGS) => {
  const said = await programConversation(argv, world(o).ask);
  assert.notEqual(said.exitCode, 0); assert.equal(said.stdout, undefined);
  return said.stderr.split(":")[0];
};

test("a program works for the conversation that made its schedule", async () => {
  const w = world(), said = await programConversation(ARGS, w.ask);
  assert.deepEqual([said.exitCode, JSON.parse(said.stdout)], [0, { thread: "thr_maker", kind: "guest" }]);
  assert.deepEqual(w.asked, [["schedule", "auto_aaaaaaaaaaa"], ["kind", "thr_maker"], ["tools", "thr_maker"], ["rights", "auto_aaaaaaaaaaa", "thr_maker"]]);
});

test("a program of the owner's conversation has the owner's rights unless it is recorded as another person's", async () => {
  const kind = async rights => JSON.parse((await programConversation(ARGS, world({ kind: "owner", rights }).ask)).stdout).kind;
  assert.equal(await kind({ ok: true, author: "none" }), "owner");
  assert.equal(await kind({ ok: true, author: "owner" }), "owner");
  assert.equal(await kind({ ok: true, author: "other" }), "guest");
  assert.equal(await kind({ ok: true }), "guest");
  assert.equal(await refusal({ kind: "owner", rights: { ok: false, reason: "no_access" } }), "no_access");
  assert.equal(await refusal({ kind: "owner", broken: true }), "unanswered");
});

test("a guest's program never gets the owner's rights", async () => {
  assert.equal(JSON.parse((await programConversation(ARGS, world({ rights: { ok: true, author: "owner" } }).ask)).stdout).kind, "guest");
});

test("only a program BB runs right now is answered", async () => {
  assert.equal(await refusal({ runs: [{ id: "run_1", status: "succeeded" }] }), "not_running");
  assert.equal(await refusal({ runs: [{ id: "run_2", status: "running" }] }), "not_running");
  assert.equal(await refusal({ schedule: { execution: { mode: "agent" } } }), "not_running");
  assert.equal(await refusal({}, ["--automation", "auto_other", "--run", "run_1"]), "not_running");
});

test("no author, a conversation that is gone and access taken away are refused in words that say what to do", async () => {
  assert.equal(await refusal({ schedule: { createdByThreadId: null } }), "author_unknown");
  assert.equal(await refusal({ rights: { ok: false, reason: "author_unknown" } }), "author_unknown");
  assert.equal(await refusal({ kind: null }), "gone");
  assert.equal(await refusal({ rights: { ok: false, reason: "unknown_conversation" } }), "gone");
  assert.equal(await refusal({ tools: false }), "no_access");
  assert.equal(await refusal({ rights: { ok: false, reason: "no_access" } }), "no_access");
  for (const key of ["author_unknown", "gone", "no_access"]) assert.match(REFUSED[key], /made again|Make the schedule again/);
});

test("nothing is opened when the bridge does not answer or answers something new", async () => {
  assert.equal(await refusal({ broken: true }), "unanswered");
  assert.equal(await refusal({ rights: { ok: false } }), "unanswered");
  assert.equal(await refusal({ rights: { ok: false, reason: "later" } }), "unanswered");
});

test("the program cannot name a conversation", async () => {
  for (const argv of [[], ["--automation", "auto_aaaaaaaaaaa"], [...ARGS, "--thread", "thr_other"], ["--run", "run_1", "--automation", "auto_aaaaaaaaaaa"], ["--automation", "../x", "--run", "run_1"]])
    assert.equal((await programConversation(argv, world().ask)).exitCode, 2);
});

test("BB and the bridge are asked with the schedule's own project and maker", async () => {
  const calls = [];
  const bb = { sdk: { projects: { list: async () => [{ id: "proj_1" }] }, plugins: { callRpc: async c => {
    calls.push([c.pluginId, c.method, c.input]);
    return c.outputSchema.parse(c.method === "automations_runs" ? { runs: [{ id: "run_1", status: "running", startedAt: 1 }] } : { ok: true });
  } } } };
  const ask = asksOf(bb, { kind: async () => "guest", tools: async () => true });
  assert.equal((await ask.runs("auto_aaaaaaaaaaa", "proj_1"))[0].status, "running");
  assert.deepEqual(await ask.rights("auto_aaaaaaaaaaa", "thr_maker"), { ok: true });
  assert.deepEqual(calls, [["automations", "automations_runs", { projectId: "proj_1", automationId: "auto_aaaaaaaaaaa", limit: 5 }],
    ["telegram-projects", "scheduleRights", { automationId: "auto_aaaaaaaaaaa", threadId: "thr_maker" }]]);
});
