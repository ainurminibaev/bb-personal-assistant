import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

registerHooks({ resolve: (name, context, next) => next(/^\.\/[\w-]+$/.test(name) && context.parentURL?.endsWith(".ts") ? `${name}.ts` : name, context) });
const { asSet, bridgeCarries, brokenOf, carriedOn, limitReturn, limitReturnOf, near, night, quiet } = await import("../limit-return.ts");

const MIN = 60_000, HOUR = 60 * MIN;
const at = (h, m = 0, day = 25) => Date.UTC(2026, 11, day, h - 3, m);   // Moscow time
const ID = "auto_aaaaaaaaaaa";

/** BB as it is: a queue with repeats, each sent by BB at its time if the hook lets it; a turn lasts `takes` minutes. */
function world(o = {}) {
  const w = { now: at(12), rows: [], what: {}, turns: [], open: false, known: true, on: true, paused: false, takes: 2, resets: at(21, 58, 26), schedules: [], runs: {}, notes: [], told: [], given: 0,
    store: undefined, looks: 0, calls: 0, gone: [], n: 0, lying: false, ...o };
  w.broke = (thread, more = {}, sendAt = w.resets) => {
    w.rows = w.rows.filter(r => r.threadId !== thread);   // BB drops the older repeat of the thread
    const row = { id: `q${++w.n}`, threadId: thread, sendAt, payload: { kind: "retry", reason: "Rate limited", retryOfTurnRequestId: `rq_${thread}` } };
    w.rows.push(row); w.what[thread] = { place: "person", at: w.now, provider: "codex", wrote: w.now, ...more };
    return row;
  };
  w.program = (more = {}) => {
    const s = { id: ID, projectId: "p", name: "Сверка", enabled: true, trigger: { triggerType: "schedule", cron: "0 13,16 * * *" }, execution: { mode: "agent", targetThreadId: "t_run" },
      lastRunAt: w.now, lastRunStatus: "failed", nextRunAt: at(16), ...more };
    w.schedules = [s]; w.runs[ID] = [{ id: "r1", status: "failed", startedAt: w.now, threadId: "t_run" }];
    w.broke("t_run", { run: { id: ID, name: s.name, project: "p", term: w.now, as: asSet(s) } });
    return s;
  };
  const start = row => {
    const reason = w.tick.gate([row], w.now);
    if (reason) { row.recheck = reason.recheckAt; return { delivery: "queued" }; }
    w.rows = w.rows.filter(r => r !== row); w.gone.push(row.id);
    if (row.waitingOn?.kind !== 'superseded') w.rows = w.rows.filter(r => r.threadId !== row.threadId || r.waitingOn?.kind === 'superseded');
    else w.rows = w.rows.filter(r => r.threadId !== row.threadId);   // BB drops the thread's current repeat
    const fails = !w.open || w.lying;
    w.turns.push({ thread: row.threadId, at: w.now, end: w.now + (fails ? 0 : w.takes * MIN), fate: fails ? "limit" : "taken" });
    if (fails) w.broke(row.threadId, w.what[row.threadId], Math.max(w.resets, w.now + HOUR));
    return { delivery: "sent" };
  };
  const deps = {
    load: async () => w.store && structuredClone(w.store), save: async s => { w.store = structuredClone(s); },
    on: async () => w.on, paused: async () => w.paused, rows: async () => { w.calls++; return structuredClone(w.rows); }, schedules: async () => structuredClone(w.schedules),
    describe: async row => structuredClone(w.what[row.threadId]), runs: async s => w.runs[s.id] ?? [],
    limit: async () => { w.looks++; return w.known ? { open: w.open } : undefined; },
    busy: async thread => w.turns.some(t => t.thread === thread && t.end > w.now),
    fate: async (thread, since) => { const t = w.turns.find(t => t.thread === thread && t.at >= since); return !t || t.end > w.now ? "waiting" : t.fate; },
    release: async row => start(w.rows.find(r => r.id === row.id)), cancel: async row => { w.rows = w.rows.filter(r => r.id !== row.id); },
    zone: async () => "Europe/Moscow", given: (_, since) => w.given > since, note: (_, text) => { w.notes.push(text); },
    tell: async (thread, text) => { if (w.deaf) throw new Error("no such thread"); w.told.push({ thread, text, at: w.now }); },
  };
  w.fresh = () => { w.tick = limitReturn(deps, w.now); };
  w.fresh();
  w.until = async end => {
    for (; w.now <= end; w.now += MIN) {
      await w.tick.tick(w.now);
      for (const r of [...w.rows]) if (r.sendAt && r.sendAt <= w.now && !(r.recheck > w.now)) start(r);   // BB's own queue
    }
  };
  w.order = () => w.turns.map(t => t.thread);
  return w;
}
const alone = w => w.turns.every((t, i) => !i || t.at >= w.turns[i - 1].end);

test("С158: people, begun work, a subthread and a schedule are broken; the account is changed — each goes on once, one by one, people first", async () => {
  const w = world(); w.program(); w.now += MIN;
  w.broke("t_sub", { place: "work" }); w.now += MIN;
  w.broke("t_anna"); w.now += MIN; w.broke("t_boris"); w.broke("t_owner", { place: "owner" });
  await w.until(at(14, 27)); assert.equal(w.turns.length, 0, "the limit is closed");
  w.open = true; await w.until(at(15));
  assert.deepEqual(w.order(), ["t_owner", "t_anna", "t_boris", "t_sub", "t_run"]);
  assert.ok(alone(w)); assert.ok(w.turns[0].at - at(14, 28) <= 5 * MIN);
  assert.equal(w.rows.length, 0);
});

test("the window opens at its own time: BB would start all at once, they go one by one", async () => {
  const w = world({ resets: at(14) });
  for (const t of ["t1", "t2", "t3", "t4"]) { w.now += 1000; w.broke(t); }
  w.now = at(13, 50); await w.until(at(13, 59)); w.open = true; await w.until(at(14, 30));
  assert.deepEqual(w.order(), ["t1", "t2", "t3", "t4"]); assert.ok(alone(w));
});

test("a long turn does not hold the others longer than five minutes", async () => {
  const w = world({ takes: 40, open: true }); w.broke("t1"); w.broke("t2");
  await w.until(at(12, 20)); assert.equal(w.turns.length, 2); assert.ok(w.turns[1].at - w.turns[0].at <= 6 * MIN);
});

test("the limit closes again: the rest waits in BB's queue and goes on later, nothing is lost", async () => {
  const w = world({ open: true }); for (const t of ["t1", "t2", "t3"]) { w.now += 1000; w.broke(t); }
  w.now = at(12, 5); await w.until(at(12, 5)); w.open = false; await w.until(at(13));
  assert.ok(w.turns.length <= 2, "one more try at most"); assert.equal(w.rows.length, 2);
  w.open = true; await w.until(at(14, 30));
  assert.deepEqual([...new Set(w.turns.filter(t => t.fate === "taken").map(t => t.thread))].sort(), ["t1", "t2", "t3"]);
  assert.equal(w.turns.filter(t => t.fate === "taken").length, 3);
});

test("numbers read before a turn broke are not believed: its repeat is not sent into the limit that has just closed", async () => {
  const w = world({ open: true }); w.broke("t1"); await w.until(at(12, 1)); assert.deepEqual(w.order(), ["t1"]);
  await w.until(at(12, 3)); w.open = false; w.broke("t2");
  await w.until(at(12, 30)); assert.equal(w.turns.length, 1, "a try lost for nothing");
  w.open = true; await w.until(at(12, 40)); assert.deepEqual(w.order(), ["t1", "t2"]);
});

test("the numbers say «open» and every turn is refused: tries become rare", async () => {
  const w = world({ open: true, lying: true }); for (const t of ["t1", "t2", "t3"]) w.broke(t);
  await w.until(at(13)); assert.ok(w.turns.length <= 4, String(w.turns.length)); assert.equal(w.rows.length, 3);
});

test("the limit is not known: BB's own time decides", async () => {
  const w = world({ known: false, open: true, resets: at(14) }); w.broke("t1"); w.broke("t2");
  await w.until(at(13, 59)); assert.equal(w.turns.length, 0); await w.until(at(14, 10)); assert.equal(w.turns.length, 2);
});

test("at night: the owner, whoever wrote within the hour and work without people go on; the others in the morning", async () => {
  const w = world(); w.now = at(19); w.broke("t_anna"); w.broke("t_owner", { place: "owner" }); w.broke("t_sub", { place: "work" });
  w.now = at(23, 30); w.broke("t_late"); w.now = at(23, 50); w.open = true;
  await w.until(at(8, 59, 26)); assert.deepEqual(w.order(), ["t_owner", "t_late", "t_sub"]);
  await w.until(at(9, 5, 26)); assert.deepEqual(w.order().slice(3), ["t_anna"]);
  assert.ok(night(at(21), "Europe/Moscow") && night(at(8, 59), "Europe/Moscow") && !night(at(9), "Europe/Moscow"));
  const b = { place: "person", at: 0, provider: "codex" };
  assert.ok(quiet(b, at(22), "Asia/Yekaterinburg") && quiet(b, at(19, 30), "Asia/Yekaterinburg") && !quiet(b, at(19, 30), "Europe/Moscow"), "the organization's clock");
  assert.ok(!quiet({ ...b, run: { term: at(22, 0, 24) } }, at(22, 30), "Europe/Moscow"), "a schedule set for the night");
});

test("the day of 25.12: the check of 13:00 is carried on once after 14:28, BB's journal no longer counts it as failed", async () => {
  const w = world(); w.now = at(13); const s = w.program();
  await w.until(at(14, 27)); w.open = true; await w.until(at(15));
  assert.deepEqual(w.order(), ["t_run"]);
  assert.deepEqual(await carriedOn({ get: async () => w.store }), { [ID]: at(13) });
  assert.equal(s.lastRunStatus, "failed");
});

test("a schedule's repeat that lost its meaning is taken off with a line in the case", async () => {
  for (const [how, why] of [[w => { w.now = at(15, 5); }, /рядом следующий, в 16:00/], [w => { w.given = at(14); }, /итог уже отдан/], [w => { w.schedules[0].execution.prompt = "Иначе"; }, /изменили/],
    [w => { w.schedules[0].enabled = false; }, /остановили/], [w => { w.schedules = []; }, /убрали/],
    [w => { w.runs[ID].unshift({ id: "r2", status: "failed", startedAt: at(13, 30), threadId: "t_new" }); }, /был следующий запуск/]]) {
    const w = world(); w.now = at(13); w.program(); await w.until(at(14)); how(w); w.open = true; await w.until(w.now + 20 * MIN);
    assert.equal(w.turns.length, 0, String(why)); assert.equal(w.rows.length, 0); assert.match(w.notes[0], why);
  }
  const quick = world(); quick.now = at(13); quick.program(); quick.runs[ID].unshift({ id: "r2", status: "failed", startedAt: at(13, 1), threadId: "t_run" });
  await quick.until(at(13, 30)); quick.open = true; await quick.until(at(14)); assert.equal(quick.turns.length, 1, "BB's quick repeat is the same run");
});

test("a one-off is switched off by its own start: carried on within six hours", async () => {
  for (const [hours, n] of [[2, 1], [7, 0]]) {
    const w = world(); w.now = at(9, 30); w.program({ trigger: { triggerType: "once", runAt: at(9, 30) }, enabled: false, nextRunAt: null });
    await w.until(at(9 + hours, 31)); w.open = true; await w.until(at(10 + hours)); assert.equal(w.turns.length, n, `${hours} h`);
  }
});

test("near: a frequent check comes by itself, a weekly one is carried on two days later", () => {
  assert.ok(near(at(8), at(8, 30), at(8, 1))); assert.ok(!near(at(10, 0, 18), at(10, 0, 25), at(9, 0, 20)));
});

test("stopped by the owner: nothing goes; a restart in the middle sends nothing twice", async () => {
  const w = world({ open: true, paused: true }); w.broke("t1"); w.broke("t2"); await w.until(at(12, 30)); assert.equal(w.turns.length, 0);
  w.paused = false; await w.until(at(12, 31)); w.fresh(); await w.until(at(13)); assert.deepEqual(w.order(), ["t1", "t2"]);
});

test("BB's own six-hour wait is left as it is: nothing is held, looked at or sent", async () => {
  const w = world({ on: false, open: true, resets: at(14) }); w.broke("t1"); w.broke("t2");
  await w.until(at(13)); assert.deepEqual([w.turns.length, w.looks, w.calls], [0, 0, 0]);
  await w.until(at(14)); assert.equal(w.turns.length, 2, "BB sends them itself, both at once");
});

test("only a repeat after the limit is held; this watch does not run — nothing is", async () => {
  const w = world(); await w.tick.tick(w.now);
  const row = { id: "q", threadId: "t", payload: { kind: "retry", reason: "Rate limited" } };
  assert.equal(w.tick.gate([row], w.now).action, "wait");
  for (const other of [undefined, [], [{ ...row, payload: { kind: "inline" } }], [{ ...row, payload: { kind: "retry", reason: "Provider overloaded" } }]]) assert.equal(w.tick.gate(other, w.now), undefined);
  assert.equal(w.tick.gate([{ id: "m", payload: { kind: "inline" } }, row], w.now), undefined, "a message is not held because of a repeat beside it");
  assert.equal(w.tick.gate([row], w.now + 6 * MIN), undefined);
});

test("an older bridge would drop the answers: nothing is let go; while it is off its turns would have no tools: they wait, a day at most", async () => {
  for (const version of ["0.9.118", "0.9.111", "0.8.200", "", undefined]) assert.equal(bridgeCarries({ version, status: "running" }), false, String(version));
  assert.equal(bridgeCarries(undefined), false);
  for (const version of ["0.9.119", "0.9.120", "0.10.0", "1.0.0"]) assert.equal(bridgeCarries({ version, status: "running" }), true, version);
  assert.throws(() => bridgeCarries({ version: "0.9.119", status: "error" }));
  const w = world({ open: true }), row = w.broke("t1"); w.paused = true; await w.tick.tick(w.now);
  w.on = undefined; Object.defineProperty(w, "on", { get() { throw new Error("the bridge does not run"); } });
  await assert.rejects(w.tick.tick(w.now + MIN));
  assert.equal(w.tick.gate([row], w.now + 2 * MIN).action, "wait"); assert.equal(w.tick.gate([row], w.now + 7 * MIN), undefined, "the watch itself stands");
  await assert.rejects(w.tick.tick(w.now + 40 * MIN)); assert.equal(w.tick.gate([row], w.now + 41 * MIN).action, "wait");
  await assert.rejects(w.tick.tick(w.now + 25 * HOUR)); assert.equal(w.tick.gate([row], w.now + 25 * HOUR), undefined);
});

test("BB has just started: a repeat whose time has passed waits for the first look, not into a closed limit all at once", async () => {
  const w = world({ resets: at(12) }), row = w.broke("t1"); w.fresh();
  const held = w.tick.gate([row], w.now + 1000);
  assert.equal(held.action, "wait"); assert.ok(held.recheckAt - w.now <= MIN);
  const off = world({ on: false }), other = off.broke("t1"); await off.tick.tick(off.now);
  assert.equal(off.tick.gate([other], off.now + 1000), undefined, "not for this installation: as BB does");
});

test("a quiet minute costs one look at the queue", async () => {
  const w = world(); await w.until(at(12, 9)); assert.deepEqual([w.calls, w.looks], [10, 0]);
});

test("when it goes on, for the bridge's line to the person", async () => {
  const w = world({ resets: at(2, 10, 26) }); w.broke("t_anna"); w.broke("t_owner", { place: "owner" }); w.broke("t_late", { wrote: at(1, 30, 26) });
  const when = t => w.tick.expected(t, at(12));
  assert.equal(await when("t_anna"), at(9, 0, 26)); assert.equal(await when("t_owner"), at(2, 10, 26)); assert.equal(await when("t_late"), at(2, 10, 26));
  assert.equal(await when("t_none"), null);
  w.resets = at(14); w.broke("t_day"); assert.equal(await when("t_day"), at(14)); assert.equal(await w.tick.expected("t_day", at(15)), at(15), "its time has passed: now");
  w.on = false; assert.equal(await when("t_anna"), at(2, 10, 26), "BB sends it itself");
});

test("whose turn it was: a schedule's run is known by BB's mark, not by the time", () => {
  const row = { id: "q", threadId: "t", payload: { kind: "retry", retryOfTurnRequestId: "rq" } }, ask = (requestId, createdAt, data) => ({ type: "client/turn/requested", createdAt, data: { requestId, initiator: "user", ...data } });
  const due = (requestId, createdAt, id = ID) => ask(requestId, createdAt, { originPluginId: "automations", input: [{ type: "text", text: `[bb automation due:${id}]\n\nСверка` }] });
  const said = (requestId, createdAt) => ask(requestId, createdAt, { originPluginId: "telegram-projects", input: [{ type: "text", text: `[bb automation due:${ID}] что это?` }] });
  const s = { id: ID, projectId: "p", name: "Сверка", trigger: { triggerType: "schedule" }, execution: { mode: "agent" } };
  const mine = { s, runs: [{ id: "r2", status: "failed", startedAt: at(13, 1), threadId: "t" }, { id: "r1", status: "failed", startedAt: at(13), threadId: "t" }] };
  const codex = { providerId: "codex" };
  assert.deepEqual(brokenOf(row, [said("rq", at(12))], codex, false), { place: "person", at: at(12), provider: "codex", wrote: at(12) });
  // A person writes twenty seconds after the start; whichever turn broke last holds the repeat.
  const person = brokenOf(row, [said("rq", at(13) + 20_000), due("a", at(13) + 300)], codex, false, mine);
  assert.equal(person.run, undefined); assert.equal(person.wrote, at(13) + 20_000);
  const planned = brokenOf(row, [said("a", at(13) + 20_000), due("rq", at(13) + 300)], codex, false, mine);
  assert.deepEqual([planned.run.id, planned.run.term, planned.wrote], [ID, at(13), at(13) + 20_000]);
  assert.equal(brokenOf(row, [due("rq", at(13) + 300, "auto_bbbbbbbbbbb")], codex, false, mine).run, undefined, "another schedule");
  for (const data of [{ automationId: ID }, { metadata: { automationId: ID } }]) assert.equal(brokenOf(row, [ask("rq", at(13), { originPluginId: "automations", ...data })], codex, false, mine).run.id, ID);
  assert.equal(brokenOf(row, [ask("rq", at(13), { originPluginId: "automations", input: [] })], codex, false, mine).run, undefined, "no number");
  assert.equal(brokenOf(row, [ask("rq", at(12), { initiator: "agent" })], { parentThreadId: "p" }, false).place, "work");
  assert.equal(brokenOf(row, [ask("rq", at(12), { initiator: "system" })], {}, false).place, "person", "a conversation woken by its subthread answers people");
  assert.equal(brokenOf(row, [ask("rq", at(12))], {}, true).place, "owner");
  assert.throws(() => brokenOf(row, [], {}, false));
});

test("a message the agent never got was overtaken by a newer one: first the newer, then it, and only into an open limit", async () => {
  const w = world({ resets: at(14) }), late = { id: "old", threadId: "t1", sendAt: null, waitingOn: { kind: "superseded" }, payload: { kind: "retry", reason: "Rate limited", retryOfTurnRequestId: "rq_old" } };
  const start = w.broke("t1"); w.what.t1.at = at(12); w.rows.unshift(late);
  assert.equal(await w.tick.expected("t1", at(12)), at(14), "the time of the current one");
  await w.until(at(13)); assert.equal(w.turns.length, 0);
  w.open = true; await w.until(at(13, 5) + MIN); assert.deepEqual(w.gone, [start.id]);
  await w.until(at(13, 30)); assert.deepEqual(w.gone, [start.id, "old"]); assert.ok(alone(w));
});

test("an overtaken message waits for the thread's repeat of any other reason too, but not for one BB gave up", async () => {
  for (const [state, n] of [["scheduled", 0], ["failed_exhausted", 1]]) {
    const w = world({ open: true }); w.broke("t1"); Object.assign(w.rows[0], { sendAt: null, waitingOn: { kind: "superseded" } });
    w.rows.push({ id: "other", threadId: "t1", sendAt: at(20), state, payload: { kind: "retry", reason: "Provider overloaded", retryOfTurnRequestId: "rq_other" } });
    await w.until(at(12, 30)); assert.equal(w.turns.length, n, state);
  }
});

test("an overtaken message alone, the limit not known: not at once, but not lost either", async () => {
  const w = world({ known: false, open: true }); w.broke("t1");
  Object.assign(w.rows[0], { sendAt: null, waitingOn: { kind: "superseded" } });
  assert.equal(await w.tick.expected("t1", at(12)), null);
  await w.until(at(12, 50)); assert.equal(w.turns.length, 0); await w.until(at(13, 10)); assert.equal(w.turns.length, 1);
});

test("a schedule's repeat dropped by another turn of the thread: the conversation is told once, when it is free", async () => {
  const w = world(); w.program({ trigger: { triggerType: "once" }, enabled: false, nextRunAt: null }); await w.until(at(12, 3));
  const other = (fate, takes = 3) => { w.rows = []; w.turns.push({ thread: "t_run", at: w.now, end: w.now + takes * MIN, fate }); };
  other("taken"); await w.until(at(12, 5)); assert.equal(w.told.length, 0, "the turn is still going");
  await w.until(at(13)); assert.equal(w.told.length, 1); assert.equal(w.told[0].thread, "t_run");
  assert.match(w.told[0].text, /^\[сбой расписания auto_[^\]]+\] Запуск «Сверка» в 12:00 МСК.*bind-schedule --automation auto_\S+ --show.*итог туда не ушёл.*ровно NO_REPLY/s);
});

test("the other turn broke too: its own repeat goes first, then the schedule is told of", async () => {
  const w = world(); w.program({ trigger: { triggerType: "once" }, enabled: false, nextRunAt: null }); await w.until(at(12, 3));
  w.turns.push({ thread: "t_run", at: w.now, end: w.now, fate: "limit" }); w.broke("t_run", { run: undefined });
  await w.until(at(13)); assert.equal(w.told.length, 0);
  w.open = true; await w.until(at(13, 30)); assert.equal(w.told.length, 1); assert.ok(w.told[0].at >= w.turns.at(-1).end);
});

test("no word of a dropped repeat that a person took off, whose result is given or that lost its meaning", async () => {
  const drop = async (o, change) => {
    const w = world(); w.program({ trigger: { triggerType: "once" }, enabled: false, nextRunAt: null, ...o }); await w.until(at(12, 3));
    w.rows = []; change(w); await w.until(at(19)); return w;
  };
  const turn = w => w.turns.push({ thread: "t_run", at: w.now, end: w.now + MIN, fate: "taken" });
  const byHand = await drop({}, () => {}); assert.equal(byHand.told.length, 0); assert.match(byHand.notes[0], /сняли вручную/);
  assert.equal((await drop({}, w => { turn(w); w.given = w.now; })).told.length, 0);
  assert.equal((await drop({}, w => { turn(w); w.schedules = []; })).told.length, 0);
  const deaf = await drop({}, w => { turn(w); w.deaf = true; }); assert.equal(deaf.store.lost.length, 0, "not kept for ever");
  const sent = world(); sent.program({ trigger: { triggerType: "once" }, enabled: false, nextRunAt: null }); await sent.until(at(12, 3));
  sent.open = true; await sent.until(at(13)); assert.equal(sent.turns.length, 1); assert.equal(sent.told.length, 0, "let go by the platform itself");
});

test("С160: the thread that led the conversation before /new gives its repeat back; a silent bridge is asked again", async () => {
  const seen = async (failure) => {
    const kv = new Map(), row = { id: "q1", threadId: "thr_former", sendAt: Date.now() + HOUR, payload: { kind: "retry", reason: "Rate limited", retryOfTurnRequestId: "rq" } };
    const bb = { log: { info() {}, warn() {} }, storage: { kv: { get: async k => kv.get(k), set: async (k, v) => { kv.set(k, v); } } }, sdk: {
      projects: { list: async () => [{ id: "p" }] },
      plugins: { getSettings: async () => ({ values: { maximumWait: "No limit" } }), list: async () => ({ plugins: [{ id: "telegram-projects", version: "0.9.120", status: "running" }] }),
        callRpc: async ({ method }) => { if (method === "conversationOf") throw failure; if (method === "automations_list") return []; throw Object.assign(Error("no"), { code: "unknown_method" }); } },
      threads: { list: async () => [{ id: "thr_former", providerId: "codex", status: "idle" }], get: async () => ({ id: "thr_former", title: "" }), queue: { list: async () => [row] },
        events: { list: async () => [{ type: "client/turn/requested", createdAt: Date.now() - MIN, data: { requestId: "rq", initiator: "user", input: [] } }] } } } };
    const limits = limitReturnOf(bb, { ownerThread: () => "thr_owner", paused: async () => false, casesRoot: () => undefined, enabled: () => true });
    return limits.expected("thr_former").then(at => typeof at, e => e.message);
  };
  assert.equal(await seen(Object.assign(Error("HTTP 500: conversation_moved"), { code: "handler_error" })), "number");
  assert.equal(await seen(Object.assign(Error("HTTP 503"), { code: "plugin_not_running" })), "bridge_silent");
});
