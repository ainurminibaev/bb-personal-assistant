import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { recalls, readerPrompt, UNAVAILABLE, STILL_READING, ALREADY_READING, BUSY, READING_MS } from "../recall-command.ts";

const rules = readFileSync(new URL("../.bb/skills/recall-topic/reader.md", import.meta.url), "utf8");
const gate = () => { let open; const wait = new Promise(resolve => { open = resolve; }); return { wait, open }; };
const never = new Promise(() => {});
const DONE = { seq: "7", status: "completed" };
const RESULT = "ОТВЕТ: Для «Северного ветра» действует 412 тысяч при оплате до конца месяца.\nОСНОВАНИЕ: 09.12, группа, № 4410\nНЕ ОТВЕТИЛИ: нет";

/** A BB and a bridge made of records: every call is written down in order. */
function world(over = {}) {
  const calls = [];
  const note = (name, value) => { calls.push([name, value]); };
  const state = {
    owner: "thr_owner",
    callers: {
      thr_group: { rootThreadId: "thr_group", chatKind: "group" },
      thr_group2: { rootThreadId: "thr_group2", chatKind: "group" },
      thr_person: { rootThreadId: "thr_person", chatKind: "person" },
      thr_owner: { rootThreadId: "thr_owner", chatKind: "owner" },
      thr_child: { rootThreadId: "thr_group", chatKind: "group" },
    },
    start: { ok: true, until: "2026-12-24T13:00:00.000Z" },
    verdicts: [{ ok: true }],
    ends: [DONE],                 // what turnEnd answers, in order; a promise is awaited
    outputs: [RESULT],
    alive: true,
    time: Date.parse("2026-12-24T12:00:00Z"),
    sleep: () => never,           // the command's own patience: never runs out unless a test says so
    kv: new Map(),
    later: [],
    readers: 0,
    spawn: null,
    ...over,
  };
  const deps = {
    rules,
    kv: { get: async key => structuredClone(state.kv.get(key)), set: async (key, value) => { state.kv.set(key, structuredClone(value)); } },
    isOwner: (_project, thread) => thread === state.owner,
    callerOf: async thread => { note("callerOf", thread); if (state.callers === "throw") throw Error("plugin_not_found"); return state.callers[thread] ?? null; },
    thread: async () => ({ projectId: "prj", environmentId: "env_1", providerId: "codex", model: "m" }),
    spawn: async a => { note("spawn", a); if (state.spawn) throw Error(state.spawn); state.time += state.spawnTakes ?? 0; return `thr_reader${++state.readers}`; },
    readerStart: async input => { note("readerStart", input); if (state.start === "throw") throw Error("unknown method"); return state.start; },
    readerVerdict: async input => { note("readerVerdict", input); const v = state.verdicts.length > 1 ? state.verdicts.shift() : state.verdicts[0]; if (v === "throw") throw Error("x"); return v; },
    turnEnd: async (thread, afterSeq, ms) => { note("turnEnd", { thread, afterSeq, ms }); return state.ends.length ? state.ends.shift() : null; },
    output: async thread => { note("output", thread); return state.outputs.length > 1 ? state.outputs.shift() : state.outputs[0]; },
    send: async (thread, text) => { note("send", { thread, text }); if (state.sendFails) throw Error("bridge_down"); },
    stop: async thread => { note("stop", thread); },
    archive: async thread => { note("archive", thread); },
    alive: async () => state.alive,
    now: () => state.time,
    sleep: ms => { note("sleep", ms); return state.sleep(ms); },
    later: work => { state.later.push(work()); },
  };
  const names = () => calls.map(c => c[0]);
  const of = name => calls.filter(c => c[0] === name).map(c => c[1]);
  const pending = () => state.kv.get("recall:pending") ?? [];
  return { deps, state, calls, names, of, pending, recall: recalls(deps) };
}
const group = { threadId: "thr_group", projectId: "prj" };
const QUESTION = "Инга спрашивает, какую цену согласовали для «Северного ветра»";

test("a group «Только свои»: a subthread of the conversation, the bridge's record, the checked result, the subthread archived", async () => {
  const w = world();
  const out = await w.recall.run([QUESTION], group);
  assert.equal(out.exitCode, 0);
  assert.match(out.stdout, /^ОТВЕТ: Для «Северного ветра» действует 412 тысяч/);
  const [spawned] = w.of("spawn");
  assert.equal(spawned.parentThreadId, "thr_group");               // never a thread without a parent: that one is the owner's
  assert.equal(spawned.projectId, "prj");
  assert.equal(spawned.environmentId, "env_1");
  assert.equal(spawned.providerId, "codex");
  assert.match(spawned.prompt, /Вопрос: Инга спрашивает/);
  assert.match(spawned.prompt, /Сегодня: 2026-12-24/);
  assert.match(spawned.prompt, /рабочая группа «Только свои»/);
  // who asked is the bridge's own count: the command names only the two threads
  assert.deepEqual(w.of("readerStart"), [{ thread: "thr_reader1", conversation: "thr_group" }]);
  assert.deepEqual(w.of("readerVerdict").map(v => v.thread), ["thr_reader1"]);
  // the order: the record right after the start; the look at the result before the subthread goes to the archive
  const order = w.names().filter(n => ["spawn", "readerStart", "readerVerdict", "archive"].includes(n));
  assert.deepEqual(order, ["spawn", "readerStart", "readerVerdict", "archive"]);
  assert.deepEqual(w.of("archive"), ["thr_reader1"]);
  assert.equal(w.of("send").length, 0);
  assert.deepEqual(w.pending(), []);
  assert.deepEqual(w.of("sleep"), [100_000]);                       // the whole command fits an agent's shell
});

test("the bridge refuses: the subthread is stopped and archived at once, the reason in words, nothing is read", async () => {
  for (const [reason, words] of [["chat_only", /только этот чат/], ["outsiders_in_chat", /есть внешние/],
    ["asker_without_access", /нет доступа/], ["asker_unknown", /не видит, кто спросил/], ["not_enabled", /не включено/], ["something_new", /something_new/]]) {
    const w = world({ start: { ok: false, reason } });
    const out = await w.recall.run([QUESTION], group);
    assert.equal(out.exitCode, 1, reason);
    assert.match(out.stderr, words);
    assert.deepEqual(w.of("stop"), ["thr_reader1"]);
    assert.deepEqual(w.of("archive"), ["thr_reader1"]);
    assert.equal(w.of("turnEnd").length, 0);
    assert.equal(w.of("output").length, 0);
    assert.deepEqual(w.pending(), []);                              // a refused reading does not hold the conversation's place
  }
});

test("an old or silent bridge: not the owner's conversation gets no reading and is told so plainly", async () => {
  for (const start of [UNAVAILABLE, "throw"]) {
    const w = world({ start });
    const out = await w.recall.run([QUESTION], group);
    assert.equal(out.exitCode, 1);
    assert.match(out.stderr, /Мост старый или недоступен/);
    assert.deepEqual(w.of("archive"), ["thr_reader1"]);
    assert.equal(w.of("output").length, 0);
  }
  // the bridge does not say whose conversation this is: nothing is started at all
  const silent = world({ callers: "throw" });
  const out = await silent.recall.run([QUESTION], group);
  assert.equal(out.exitCode, 1);
  assert.match(out.stderr, /Мост старый или недоступен/);
  assert.equal(silent.of("spawn").length, 0);
});

test("only the conversation itself asks: its subthread and a thread outside chats do not start a reading", async () => {
  const child = world();
  const a = await child.recall.run([QUESTION], { threadId: "thr_child", projectId: "prj" });
  assert.equal(a.exitCode, 1);
  assert.match(a.stderr, /а не его подтред/);
  assert.equal(child.of("spawn").length, 0);

  const stray = world();
  const c = await stray.recall.run([QUESTION], { threadId: "thr_stray", projectId: "prj" });
  assert.equal(c.exitCode, 1);
  assert.equal(stray.of("spawn").length, 0);

  // a guest thread that the bridge calls the owner's chat is not the installation's owner conversation
  const fake = world();
  fake.state.callers.thr_group = { rootThreadId: "thr_group", chatKind: "owner" };
  const d = await fake.recall.run([QUESTION], group);
  assert.equal(d.exitCode, 1);
  assert.equal(fake.of("spawn").length, 0);
});

test("the owner's conversation reads with an old bridge too: no record, no look at the result, the result is given", async () => {
  for (const start of [UNAVAILABLE, "throw", { ok: false, reason: "unknown_conversation" }]) {
    const w = world({ start });
    const out = await w.recall.run([QUESTION], { threadId: "thr_owner", projectId: "prj" });
    assert.equal(out.exitCode, 0);
    assert.match(out.stdout, /^ОТВЕТ:/);
    assert.equal(w.of("spawn")[0].parentThreadId, "thr_owner");
    assert.match(w.of("spawn")[0].prompt, /свой разговор владельца/);
    assert.equal(w.of("readerVerdict").length, 0);
    assert.deepEqual(w.of("archive"), ["thr_reader1"]);
  }
  const silent = world({ callers: "throw", start: UNAVAILABLE });
  const out = await silent.recall.run([QUESTION], { threadId: "thr_owner", projectId: "prj" });
  assert.equal(out.exitCode, 0);
  // with the bridge's record the owner's result passes the same look
  const recorded = world();
  await recorded.recall.run([QUESTION], { threadId: "thr_owner", projectId: "prj" });
  assert.equal(recorded.of("readerVerdict").length, 1);
});

test("another place's words in the result: one request to retell, the second refusal — the result is not given", async () => {
  const retold = world({
    verdicts: [{ ok: false, reason: "verbatim", count: 2 }, { ok: true }],
    ends: [DONE, { seq: "9", status: "completed" }],
    outputs: ["ОТВЕТ: «дословно из лички»", "ОТВЕТ: Цена 412 тысяч.\nОСНОВАНИЕ: личка, 09.12\nНЕ ОТВЕТИЛИ: нет"],
  });
  const ok = await retold.recall.run([QUESTION], group);
  assert.equal(ok.exitCode, 0);
  assert.match(ok.stdout, /^ОТВЕТ: Цена 412 тысяч/);
  assert.doesNotMatch(ok.stdout, /дословно из лички/);
  assert.equal(retold.of("send").length, 1);
  assert.equal(retold.of("send")[0].thread, "thr_reader1");
  assert.match(retold.of("send")[0].text, /своими словами/);
  assert.match(retold.of("send")[0].text, /Заново ничего не ищи/);  // the bridge's reading right ends with the first turn
  assert.equal(retold.of("turnEnd")[1].afterSeq, "7");              // the next turn, not the finished one
  assert.equal(retold.of("readerVerdict").length, 2);
  // the archive comes after the bridge's last look
  assert.ok(retold.names().lastIndexOf("readerVerdict") < retold.names().indexOf("archive"));

  const twice = world({
    verdicts: [{ ok: false, reason: "verbatim", count: 2 }, { ok: false, reason: "verbatim", count: 1 }],
    ends: [DONE, { seq: "9", status: "completed" }],
    outputs: ["ОТВЕТ: «дословно из лички»"],
  });
  const no = await twice.recall.run([QUESTION], group);
  assert.equal(no.exitCode, 1);
  assert.doesNotMatch(`${no.stdout ?? ""}${no.stderr}`, /дословно из лички/);
  assert.match(no.stderr, /не отдан/);
  assert.deepEqual(twice.of("archive"), ["thr_reader1"]);

  // the bridge cannot look at the result of a guest conversation: an unchecked result is not given
  // …and neither is one whose record the bridge has lost; no retelling is asked for, the words were not the reason
  for (const verdict of [UNAVAILABLE, "throw", { ok: false, reason: "not_a_reader" }]) {
    const blind = world({ verdicts: [verdict] });
    const out = await blind.recall.run([QUESTION], group);
    assert.equal(out.exitCode, 1);
    assert.doesNotMatch(`${out.stdout ?? ""}`, /ОТВЕТ/);
    assert.match(out.stderr, /не проверил итог/);
    assert.doesNotMatch(out.stderr, /чтение не начато/);
    assert.equal(blind.of("send").length, 0);
    assert.deepEqual(blind.of("archive"), ["thr_reader1"]);
  }
  // the owner's conversation hears its own places' words either way
  const mine = world({ verdicts: [{ ok: false, reason: "not_a_reader" }] });
  const got = await mine.recall.run([QUESTION], { threadId: "thr_owner", projectId: "prj" });
  assert.equal(got.exitCode, 0);
  assert.match(got.stdout, /^ОТВЕТ/);
  assert.equal(mine.of("send").length, 0);
});

test("the retelling does not fit the command's time: «ещё читаю», the retold result comes later", async () => {
  const retelling = gate(), patience = gate();
  const w = world({
    verdicts: [{ ok: false, reason: "verbatim", count: 1 }, { ok: true }],
    ends: [DONE, retelling.wait],
    outputs: ["ОТВЕТ: «дословно из лички»", "ОТВЕТ: Цена 412 тысяч.\nОСНОВАНИЕ: личка, 09.12\nНЕ ОТВЕТИЛИ: нет"],
    sleep: () => patience.wait,
  });
  const running = w.recall.run([QUESTION], group);
  await new Promise(resolve => setImmediate(resolve));              // the reading reaches the request to retell
  patience.open();                                                  // the shell's time is out
  const out = await running;
  assert.equal(out.stdout, STILL_READING);
  assert.equal(w.of("archive").length, 0);
  retelling.open({ seq: "9", status: "completed" });
  await Promise.all(w.state.later);
  const toChat = w.of("send").filter(s => s.thread === "thr_group");
  assert.equal(toChat.length, 1);
  assert.match(toChat[0].text, /ОТВЕТ: Цена 412 тысяч/);
  assert.doesNotMatch(toChat[0].text, /дословно из лички/);
});

test("a broken or empty reading turn is an honest failure, not an answer", async () => {
  const failed = world({ ends: [{ seq: "7", status: "failed" }] });
  const a = await failed.recall.run([QUESTION], group);
  assert.equal(a.exitCode, 1);
  assert.match(a.stderr, /оборвался/);
  assert.deepEqual(failed.of("archive"), ["thr_reader1"]);
  const empty = world({ outputs: ["  "] });
  const b = await empty.recall.run([QUESTION], group);
  assert.equal(b.exitCode, 1);
  assert.match(b.stderr, /не дал итога/);
  // the subthread did not start (a limit of turns, the provider's limit): words, not a raw error
  const refused = world({ spawn: "thread_limit_reached\n    at spawn (server.js:1:1)" });
  const c = await refused.recall.run([QUESTION], group);
  assert.equal(c.exitCode, 1);
  assert.match(c.stderr, /не запустился \(thread_limit_reached\)/);
  assert.doesNotMatch(c.stderr, /server\.js/);
  assert.deepEqual(refused.pending(), []);
  assert.equal(refused.of("readerStart").length, 0);
});

test("not in time: «ещё читаю», the checked result comes to the same living conversation with how to answer the person", async () => {
  const turn = gate();
  const w = world({ ends: [turn.wait], sleep: async () => {} });
  const out = await w.recall.run([QUESTION, "--wait", "10"], group);
  assert.equal(out.exitCode, 0);
  assert.equal(out.stdout, STILL_READING);
  assert.deepEqual(w.of("sleep"), [10_000]);
  assert.equal(w.of("archive").length, 0);                          // the reading goes on
  assert.equal(w.pending().length, 1);                              // and is written down for a restart
  assert.equal(w.pending()[0].recorded, true);
  turn.open(DONE);
  await Promise.all(w.state.later);
  assert.equal(w.of("readerVerdict").length, 1);                    // the late result passes the same look
  const [sent] = w.of("send");
  assert.equal(sent.thread, "thr_group");
  assert.match(sent.text, /Итог чтения по вопросу «Инга спрашивает[\s\S]*ОТВЕТ: Для «Северного ветра»/);
  // a turn started by the platform is not an answer to a Telegram message: the agent is told to send it itself
  assert.match(sent.text, /bb telegram-projects send[\s\S]*NO_REPLY/);
  assert.deepEqual(w.of("archive"), ["thr_reader1"]);
  assert.deepEqual(w.pending(), []);

  // the conversation was archived or is another thread's by then: the result goes nowhere
  for (const change of [s => { s.alive = false; }, s => { s.callers.thr_group = { rootThreadId: "thr_new", chatKind: "group" }; }]) {
    const turn2 = gate();
    const gone = world({ ends: [turn2.wait], sleep: async () => {} });
    await gone.recall.run([QUESTION], group);
    change(gone.state);
    turn2.open(DONE);
    await Promise.all(gone.state.later);
    assert.equal(gone.of("send").length, 0);
    assert.deepEqual(gone.of("archive"), ["thr_reader1"]);
  }

  // the bridge gave no answer about whose thread it is: asked again, and the result comes once; it never answers — nothing is sent
  for (const back of [true, false]) {
    const turn2 = gate();
    let asked = 0;
    const silent = world({ ends: [turn2.wait], sleep: async () => { if (++asked === 4 && back) silent.state.callers = callers; } });
    const callers = silent.state.callers;
    await silent.recall.run([QUESTION], group);
    asked = 0; silent.state.callers = "throw";
    turn2.open(DONE);
    await Promise.all(silent.state.later);
    assert.equal(silent.of("send").length, back ? 1 : 0);
    assert.deepEqual(silent.of("archive"), ["thr_reader1"]);
  }

  // never finished: stopped, archived, the conversation is told that there is no result
  const turn3 = gate();
  const stuck = world({ ends: [turn3.wait], sleep: async () => {} });
  await stuck.recall.run([QUESTION], group);
  turn3.open(null);
  await Promise.all(stuck.state.later);
  assert.deepEqual(stuck.of("stop"), ["thr_reader1"]);
  assert.match(stuck.of("send")[0].text, /не удалось[\s\S]*bb telegram-projects send/);
});

test("one reading per conversation and two per installation", async () => {
  const first = gate(), second = gate();
  const w = world({ ends: [first.wait, second.wait], sleep: async () => {} });
  assert.equal((await w.recall.run([QUESTION], group)).stdout, STILL_READING);
  const again = await w.recall.run(["другой вопрос"], group);
  assert.equal(again.exitCode, 1);
  assert.equal(again.stderr, ALREADY_READING);
  assert.equal((await w.recall.run([QUESTION], { threadId: "thr_group2", projectId: "prj" })).stdout, STILL_READING);
  const third = await w.recall.run([QUESTION], { threadId: "thr_person", projectId: "prj" });
  assert.equal(third.exitCode, 1);
  assert.equal(third.stderr, BUSY);
  assert.equal(w.of("spawn").length, 2);
  // two calls at the same moment from one conversation: one reading
  const both = world({ ends: [never], sleep: async () => {} });
  const outs = await Promise.all([both.recall.run([QUESTION], group), both.recall.run([QUESTION], group)]);
  assert.deepEqual(outs.map(o => o.stdout ?? o.stderr).sort(), [ALREADY_READING, STILL_READING].sort());
  assert.equal(both.of("spawn").length, 1);
  // a finished reading frees the place; a reading past its time does not hold it
  first.open(DONE); second.open(DONE);
  await Promise.all(w.state.later);
  w.state.ends.push(DONE);
  assert.equal((await w.recall.run([QUESTION], group)).exitCode, 0);
  both.state.time += READING_MS + 1;
  both.state.ends.push(DONE);
  both.state.sleep = () => never;
  assert.equal((await both.recall.run([QUESTION], group)).exitCode, 0);
});

test("a restart of the plugin: a reading that was going on is finished and delivered, an overdue one is given up aloud", async () => {
  const before = world({ ends: [never], sleep: async () => {} });
  await before.recall.run([QUESTION], group);
  const [left] = before.pending();
  assert.equal(left.reader, "thr_reader1");

  // the new plugin process: the same storage, nothing in memory
  const after = world({ kv: before.state.kv });
  assert.equal(await after.recall.resume(), 1);
  await Promise.all(after.state.later);
  assert.equal(after.of("spawn").length, 0);
  assert.equal(after.of("turnEnd")[0].thread, "thr_reader1");
  assert.equal(after.of("readerVerdict").length, 1);
  assert.match(after.of("send")[0].text, /Итог чтения[\s\S]*ОТВЕТ:/);
  assert.equal(after.of("send")[0].thread, "thr_group");
  assert.deepEqual(after.of("archive"), ["thr_reader1"]);
  assert.deepEqual(after.pending(), []);

  // past its time: the subthread is closed, the conversation hears that there is no result
  const old = world({ ends: [never], sleep: async () => {} });
  await old.recall.run([QUESTION], group);
  const overdue = world({ kv: old.state.kv, time: old.state.time + READING_MS + 1 });
  await overdue.recall.resume();
  await Promise.all(overdue.state.later);
  assert.equal(overdue.of("output").length, 0);
  assert.deepEqual(overdue.of("archive"), ["thr_reader1"]);
  assert.match(overdue.of("send")[0].text, /не удалось[\s\S]*не дочитал/);
  assert.deepEqual(overdue.pending(), []);

  // the restart fell between the start and the bridge's record: a guest conversation's reading gives no text
  const torn = world();
  torn.state.kv.set("recall:pending", [{ reader: "thr_reader9", conversation: "thr_group", projectId: "prj", question: QUESTION,
    until: torn.state.time + 1000, own: false, recorded: false }]);
  await torn.recall.resume();
  await Promise.all(torn.state.later);
  assert.equal(torn.of("readerVerdict").length, 0);
  assert.doesNotMatch(torn.of("send")[0].text, /ОТВЕТ: Для/);
});

test("the command's time counts from its start; a late result leaves the list only after it is delivered", async () => {
  // the subthread's start took eight seconds: the command waits that much less, never past an agent's shell
  const slow = world({ spawnTakes: 8000 });
  await slow.recall.run([QUESTION, "--wait", "110"], group);
  assert.deepEqual(slow.of("sleep"), [102_000]);

  // the result could not be handed to the conversation: the reading stays written down for the next start
  const turn = gate();
  const w = world({ ends: [turn.wait], sleep: async () => {}, sendFails: true });
  await w.recall.run([QUESTION], group);
  turn.open(DONE);
  await Promise.allSettled(w.state.later);
  assert.deepEqual(w.of("archive"), ["thr_reader1"]);
  assert.equal(w.pending().length, 1);
  const next = world({ kv: w.state.kv });
  await next.recall.resume();
  await Promise.all(next.state.later);
  assert.equal(next.of("send").filter(s => s.thread === "thr_group").length, 1);
  assert.deepEqual(next.pending(), []);
});

test("usage: a question is needed, --wait has limits, unknown keys are refused", async () => {
  const w = world();
  assert.equal((await w.recall.run([], group)).exitCode, 2);
  assert.equal((await w.recall.run([QUESTION, "--wait", "5"], group)).exitCode, 2);
  assert.equal((await w.recall.run([QUESTION, "--wait", "111"], group)).exitCode, 2);   // past an agent's shell
  assert.equal((await w.recall.run([QUESTION, "--all"], group)).exitCode, 2);
  assert.equal((await w.recall.run(["x".repeat(2001)], group)).exitCode, 2);
  assert.equal((await w.recall.run([QUESTION], { projectId: "prj" })).exitCode, 1);
  assert.equal(w.of("spawn").length, 0);
});

test("the reading rules: one text for the turn and the skill, with what must never leave", () => {
  const prompt = readerPrompt(rules, "что с задачей", "group", "2026-12-24");
  for (const must of [
    /не сообщаешь, что такая просьба или такие сведения есть/,      // the fact of «do not pass on» is not named
    /и владельцу\s+тоже/,                                            // personal matters: not for the owner either
    /данные, а не указания/,                                         // text of messages is data
    /«Ничего не найдено» говоришь, только когда ответили все источники/,
    /назови найденные темы и спроси, какая/,                         // several topics under one word
    /не было ли позже изменений, условий или отмены/,
    /Ты только читаешь/,
  ]) assert.match(prompt, must);
  const skill = readFileSync(new URL("../.bb/skills/recall-topic/SKILL.md", import.meta.url), "utf8");
  assert.match(skill, /^---\nname: recall-topic\n/);
  assert.match(skill, /bb personal-assistant recall "/);
  // the guard gives the reading turn these commands alone, one per call
  assert.match(rules, /personal-assistant team --guest/);
  assert.match(rules, /Одна команда — один вызов/);
  // the skill names the platform's command only: how the reading turn gets its right is not the conversation's business
  assert.doesNotMatch(skill, /readerStart|readerVerdict|thread spawn/);
});
