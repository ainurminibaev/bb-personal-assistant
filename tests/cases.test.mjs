import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, existsSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import plugin from "../dist/server.js";

// An installation folder and a BB with: the owner's private chat (bound to topic 0), a group topic conversation, and
// subthreads of both. Schedules: the case's own one is on until removed.
async function setup({ conversations = null, callers = null, binding = { projectId: "proj", threadId: "owner-chat" }, pluginDir = null, root: kept = null } = {}) {
  const root = kept ?? mkdtempSync(join(tmpdir(), "cases-"));
  const threads = {
    "owner-chat": { id: "owner-chat", title: "🟢 Действующий · Личный помощник", parentThreadId: null },
    "owner-chat-2": { id: "owner-chat-2", title: "⏸ Резерв · Личный помощник", parentThreadId: null },
    "task-1": { id: "task-1", title: "⏳ разбор оплат", parentThreadId: "owner-chat" },
    "group": { id: "group", title: "Финансы — группа «Команда»", parentThreadId: null },
    "group-new": { id: "group-new", title: "Финансы — группа «Команда»", parentThreadId: null },
    "group-task": { id: "group-task", title: "⏳ отчёт", parentThreadId: "group" },
    "plain": { id: "plain", title: "Обычный тред", parentThreadId: null },
    "plain-next": { id: "plain-next", title: "Обычный тред", parentThreadId: null, sourceThreadId: "plain" },
  };
  const state = { owner: "owner-chat", live: new Set(["auto_a"]), made: [], broken: null, deleted: [], archived: [], author: { conversation: true, people: [], owner: false } };
  const sent = [], minute = [];
  let command, contributed;
  await plugin({
    settings: { define: () => ({ get: async () => binding, onChange() {} }) },
    agents: { configure() {}, registerTool() {}, contributeInstructions: p => { contributed = p; } },
    storage: { database: () => ({ exec() {}, prepare: () => ({ all: () => pluginDir ? [{ name: "main", file: join(pluginDir, "data.db") }] : [], get() {}, run() {} }) }), kv: { get: async () => undefined, set: async () => {} } },
    cli: { register: c => { command = c; } },
    rpc: { register() {} }, log: { info() {}, warn() {} },
    background: { schedule: (name, cron, fn) => { if (name === "guest-schedule-alerts") minute.push(fn); }, service() {} },
    experimental_aiServices: { register: () => ({ dispose() {} }) },
    sdk: {
      projects: { list: async ({ includePersonal } = {}) => [...(includePersonal ? [{ id: "personal", sources: [] }] : []), { id: "proj", sources: [{ path: root, isDefault: true }] },
                                     { id: "group-proj", sources: [{ path: mkdtempSync(join(tmpdir(), "group-")), isDefault: true }] }],
                  get: async () => ({ sources: [{ path: root }] }) },
      threads: { get: async ({ threadId }) => threads[threadId], list: async ({ parentThreadId } = {}) => parentThreadId ? Object.values(threads).filter(t => t.parentThreadId === parentThreadId && !t.archivedAt) : [],
                 send: async a => { sent.push(a); return {}; },
                 archive: async ({ threadId }) => { if (state.broken) throw Error(state.broken); state.archived.push(threadId); threads[threadId].archivedAt = 1; } },
      plugins: {
        getSettings: async () => ({ values: { installKind: "assistant" } }),
        callRpc: async ({ pluginId, method, input, outputSchema }) => {
          if (pluginId === "telegram-projects" && state.bridge) return outputSchema.parse(await state.bridge(method));
          if (pluginId === "telegram-projects" && method === "status")
            return outputSchema.parse({ chatBindings: [{ topicId: 0, threadId: state.owner }], ...(callers && { channels: [] }) });
          if (method === "placeMessage") return outputSchema.parse(typeof state.message === "function" ? state.message(input) : { from: "bot" });
          if (method === "turnPeople") { if (state.author instanceof Error) throw state.author;
            return outputSchema.parse(threads[input.threadId]?.parentThreadId ? { conversation: false, people: [], owner: false } : state.author); }
          if (method === "automations_delete") {
            if (state.broken) throw Error(state.broken);
            state.deleted.push(`${input.projectId}:${input.automationId}`);
            state.made = state.made.filter(a => a.id !== input.automationId);
            return outputSchema.parse({ ok: true });
          }
          if (method === "automations_runs") {
            if (state.broken) throw Error(state.broken);
            return outputSchema.parse({ runs: state.runs?.[input.automationId] ?? [], nextCursor: null });
          }
          if (pluginId === "automations" && state.unlisted) throw Error(state.unlisted);
          if (pluginId === "automations" && state.made.some(a => a.projectId)) return outputSchema.parse(state.made.filter(a => a.projectId === input.projectId));
          if (pluginId === "automations") return outputSchema.parse(state.made.length ? state.made : [...state.live].map(id => ({ id, enabled: true })));
          if (pluginId === "telegram-projects" && method === "conversationOf" && conversations)
            return outputSchema.parse(conversations[input.threadId] ?? null);
          if (method === "resolveThreadCaller" && callers) {
            if (callers[input.threadId] instanceof Error) throw callers[input.threadId];
            return outputSchema.parse(callers[input.threadId] ?? null);
          }
          throw Error("plugin_not_found");
        },
      },
    },
  });
  await new Promise(r => setTimeout(r, 20));
  // A case is closed with the number of the result already sent (С181): what that rule asks for has its own tests, assignment-ends.test.mjs.
  const run = async (threadId, ...argv) => command.run(["case", ...argv, ...(argv[0] === "close" ? ["--message", "900"] : [])], { threadId, projectId: threadId.startsWith("moved") ? "group-proj" : "proj" });
  const terminal = async (...argv) => command.run(["case", ...argv], {});
  const tick = async () => { for (const fn of minute) await fn(); };
  return { root, run, terminal, state, threads, sent, tick, hint: threadId => contributed({ threadId, projectId: "proj" }) };
}

test("a case opened in a task subthread lives on disk: card and index line, written together", async () => {
  const { root, run } = await setup();
  const opened = await run("task-1", "open", "--title", "Разбор оплат за ноябрь", "--by", "Анна", "--place", "личка владельца",
    "--thread", "task-1", "--next", "сверить выгрузку", "--promise", "Анне — итог до 25.11 18:00");
  assert.equal(opened.exitCode, 0, opened.stderr);
  const id = opened.stdout.split("\n")[0];
  assert.match(id, /^c-\d{8}-razbor-oplat-za-noyabr$/);
  const card = readFileSync(join(root, "local", "cases", `${id}.md`), "utf8");
  assert.match(card, /title: "Разбор оплат за ноябрь"/);
  assert.match(card, /promises: \["Анне — итог до 25.11 18:00"\]/);
  assert.match(readFileSync(join(root, "local", "cases", "index.md"), "utf8"), new RegExp(`^${id} \\| open \\| личка владельца \\| Анна`));
});

test("reminders belong to the case: check finds a case without a next step, close hands its schedules to remove", async () => {
  const { run, state } = await setup();
  const id = (await run("task-1", "open", "--title", "Отчёт", "--thread", "task-1")).stdout.split("\n")[0];
  assert.match((await run("task-1", "check", "--here")).stdout, /нет ни расписания следующего шага, ни ожидания с датой/);
  assert.equal((await run("task-1", "set", id, "--schedule", "auto_a", "--next", "проверить в 16:00")).exitCode, 0);
  assert.equal((await run("task-1", "check")).stdout, "У каждого открытого дела есть следующий шаг.");
  state.live.delete("auto_a");   // the schedule was removed or switched off behind the case's back
  assert.match((await run("task-1", "check")).stdout, /расписания нет или выключено — auto_a/);
  state.live.add("auto_a");
  const closed = await run("task-1", "close", id, "--result", "итог отправлен Анне");
  assert.match(closed.stdout, /Не убрано: auto_a — создано не этим разговором.*bb automation delete auto_a/);   // no creator known
  assert.match(closed.stdout, /bb thread-cleanup task task-1 closed/);
  assert.equal((await run("task-1", "list")).stdout, "Открытых дел нет.");
  assert.match((await run("task-1", "list", "--closed")).stdout, /closed \| Отчёт/);
  assert.match((await run("task-1", "set", id, "--state", "closed")).stderr, /case close/);
});

const cardOf = (root, id) => readFileSync(join(root, "local", "cases", `${id}.md`), "utf8");
async function longCase(t) {
  const { run, state, threads } = t;
  const id = (await run("task-1", "open", "--title", "Долгий отчёт", "--thread", "task-1")).stdout.split("\n")[0];
  threads["status-1"] = { id: "status-1", title: `${id}: статус`, parentThreadId: "owner-chat" };
  state.made = [
    { id: "auto_status", projectId: "proj", enabled: true, name: `${id}: статус`, createdByThreadId: "owner-chat" },
    { id: "auto_step", projectId: "group-proj", enabled: false, name: `${id}: проверить ответ`, createdByThreadId: "task-1" },
    { id: "auto_near", projectId: "proj", enabled: true, name: `${id}: забытое`, createdByThreadId: "owner-chat" },
  ];
  await run("task-1", "set", id, "--schedule", "auto_status", "--schedule", "auto_step", "--status-thread", "status-1");
  return id;
}

test("closing a case cleans up after it in any turn: its schedules in every project and its status thread; closing again is harmless", async () => {
  const t = await setup();
  const id = await longCase(t);
  const closed = await t.run("task-1", "close", id, "--result", "отчёт сдан");   // a subthread's turn: no person in it
  assert.deepEqual(t.state.deleted.sort(), ["group-proj:auto_step", "proj:auto_status"]);
  assert.deepEqual(t.state.archived, ["status-1"]);
  assert.match(closed.stdout, /Расписания дела сняты: auto_status, auto_step\./);
  assert.doesNotMatch(closed.stdout, /Не убрано/);
  assert.deepEqual(t.state.made.map(a => a.id), ["auto_near"]);   // not recorded in the card — not touched
  const card = cardOf(t.root, id);
  assert.match(card, /schedules: \[\]\n/); assert.match(card, /statusThread: null/);
  const again = await t.run("task-1", "close", id);
  assert.equal(again.exitCode, 0);
  assert.equal(t.state.deleted.length, 2); assert.equal(t.state.archived.length, 1);
  assert.equal(cardOf(t.root, id), card);
});

test("a schedule several cases share outlives the closed ones; the last case removes it, whichever is closed first", async () => {
  for (const order of [[0, 1, 2], [1, 2, 0], [2, 0, 1]]) {
    // The first is of the owner's private chat and gave the schedule its name; the other two are of a group.
    const t = await setup(), ids = [], from = ["task-1", "group", "group"];
    for (const n of [0, 1, 2]) ids.push((await t.run(from[n], "open", "--title", `Общее ${n}`)).stdout.split("\n")[0]);
    t.state.made = [{ id: "auto_shared", projectId: "proj", enabled: true, name: `${ids[0]}: обход`, createdByThreadId: "owner-chat" }];
    for (const n of [0, 1, 2]) await t.run(from[n], "set", ids[n], "--schedule", "auto_shared");
    for (const n of order.slice(0, 2)) {
      const got = await t.run(from[n], "close", ids[n], "--result", "готово"), closed = got.stdout ?? got.stderr;
      assert.match(closed, /Расписание auto_shared не снято, только отвязано: нужно /); assert.doesNotMatch(closed, /Не убрано|сняты/);
      assert.deepEqual(t.state.deleted, []);
      assert.match(cardOf(t.root, ids[n]), /schedules: \[\]\n/); assert.match(cardOf(t.root, ids[n]), /отвязано и оставлено: auto_shared — нужно /);
      // A chat does not learn the id of another chat's case, neither from the answer nor from the card.
      for (const text of [closed, cardOf(t.root, ids[n])]) for (const m of [0, 1, 2]) if (from[m] !== from[n]) assert.ok(!text.includes(ids[m]), text);
      // Closing again removes nothing and does not send the agent to delete it by its name.
      assert.match((await t.run(from[n], "close", ids[n])).stdout, /имена, начинающиеся с «c-[^»]*», кроме auto_shared: нужно/);
      assert.deepEqual(t.state.deleted, []);
    }
    assert.match((await t.run(from[order[2]], "close", ids[order[2]], "--result", "готово")).stdout, /Расписания дела сняты: auto_shared\./);
    assert.deepEqual(t.state.deleted, ["proj:auto_shared"]);
    const last = order[2], text = cardOf(t.root, ids[last]);
    assert.match(text, /убрано при закрытии.*auto_shared/);
    for (const m of [0, 1, 2]) if (from[m] !== from[last]) assert.ok(!text.includes(ids[m]), text);   // nor through the schedule's name
  }
  // BB does not list the schedules: the agent is not told to delete by hand the one another case needs.
  {
    const t = await setup(), [a, c] = [(await t.run("task-1", "open", "--title", "Первое")).stdout.split("\n")[0], (await t.run("task-1", "open", "--title", "Второе")).stdout.split("\n")[0]];
    t.state.made = [{ id: "auto_plain", projectId: "proj", enabled: true, name: "Общий обход", createdByThreadId: "owner-chat" }];
    for (const id of [a, c]) await t.run("task-1", "set", id, "--schedule", "auto_plain");
    t.state.unlisted = "нет связи";
    for (const _ of [1, 2]) {
      const closed = (await t.run("task-1", "close", a)).stdout;
      assert.match(closed, /auto_plain не снято, только отвязано/); assert.doesNotMatch(closed, /Не убрано|automation delete/);
    }
    assert.match((await t.run("task-1", "close", c)).stdout, /Не убрано: auto_plain — список расписаний не получен/);
    // Left on purpose by both: the check does not come back to it.
    t.state.unlisted = ""; t.state.live.add("auto_plain");
    await t.run("task-1", "set", c, "--unschedule", "auto_plain");
    assert.match((await t.run("owner-chat", "check", "--all")).stdout, new RegExp(`${a} «Первое»: закрыто, но не убрано — auto_plain`));
    assert.equal((await t.run("task-1", "set", a, "--unschedule", "auto_plain")).exitCode, 0);
    assert.doesNotMatch((await t.run("owner-chat", "check", "--all")).stdout, /auto_plain/);
    assert.deepEqual(t.state.deleted, []);
  }
  // The other case's line is torn, its card is not readable, or it records the schedule while the first is closing.
  for (const how of ["line", "card", "late"]) {
    const t = await setup(), a = (await t.run("task-1", "open", "--title", "Первое")).stdout.split("\n")[0], c = (await t.run("task-1", "open", "--title", "Второе")).stdout.split("\n")[0];
    t.state.made = [{ id: "auto_shared", projectId: "proj", enabled: true, name: `${a}: обход`, createdByThreadId: "owner-chat" }];
    await t.run("task-1", "set", a, "--schedule", "auto_shared");
    if (how !== "late") await t.run("task-1", "set", c, "--schedule", "auto_shared");
    const file = join(t.root, "local", "cases", `${c}.md`), index = join(t.root, "local", "cases", "index.md");
    if (how === "line") writeFileSync(index, readFileSync(index, "utf8").split("\n").map(l => l.startsWith(c) ? `${c} | open | ` : l).join("\n"));
    if (how === "card") writeFileSync(file, readFileSync(file, "utf8").replace(/^by: .*$/m, "by: 5"));
    const closing = t.run("task-1", "close", a);
    if (how === "late") writeFileSync(file, readFileSync(file, "utf8").replace("schedules: []", 'schedules: ["auto_shared"]'));
    assert.match((await closing).stdout, /auto_shared не снято, только отвязано/, how);
    assert.deepEqual(t.state.deleted, [], how);
    if (how !== "line") continue;
    // The other case drops it by hand and closes: the check names the closed case, closing that again removes it.
    await t.run("task-1", "set", c, "--unschedule", "auto_shared"); await t.run("task-1", "close", c);
    t.state.live.add("auto_shared");
    assert.match((await t.run("owner-chat", "check", "--all")).stdout, new RegExp(`${a} «Первое»: закрыто, но не убрано — auto_shared`));
    await t.run("task-1", "close", a);
    assert.deepEqual(t.state.deleted, ["proj:auto_shared"]);
  }
  // A schedule named after a case that never let it go is not removed by another one.
  const t = await setup(), named = (await t.run("task-1", "open", "--title", "Хозяин")).stdout.split("\n")[0], other = (await t.run("group", "open", "--title", "Чужой")).stdout.split("\n")[0];
  t.state.made = [{ id: "auto_named", projectId: "proj", enabled: true, name: `${named}: обход`, createdByThreadId: "owner-chat" }];
  await t.run("group", "set", other, "--schedule", "auto_named");
  assert.match((await t.run("group", "close", other)).stdout, /Не убрано: auto_named/);
  assert.deepEqual(t.state.deleted, []);
});

test("the name of another chat's schedule or thread does not get into the card, wherever its id stands", async () => {
  const t = await setup(), own = (await t.run("task-1", "open", "--title", "Зарплата директора")).stdout.split("\n")[0], id = (await t.run("group", "open", "--title", "Дело группы")).stdout.split("\n")[0];
  const ran = (n, name) => ({ id: `auto_ran${n}`, projectId: "proj", enabled: false, name, createdByThreadId: "owner-chat", trigger: { triggerType: "once", runAt: 1 } });
  t.state.made = [ran(1, `Напомнить ${own}: шаг`), ran(2, "Сверка зарплаты директора"), ran(3, `${own}: шаг`), ran(4, `${id}: шаг`)];
  t.threads["status-9"] = { id: "status-9", title: "Зарплата директора: статус", parentThreadId: "owner-chat", archivedAt: 1 };
  await t.run("group", "set", id, ...[1, 2, 3, 4].flatMap(n => ["--schedule", `auto_ran${n}`]), "--status-thread", "status-9");
  const closed = await t.run("group", "close", id), card = cardOf(t.root, id);
  assert.equal(closed.exitCode, 0, closed.stderr);
  for (const text of [closed.stdout, card]) assert.ok(!/зарплат/i.test(text) && !text.includes(own), text);
  assert.match(card, new RegExp(`убрано при закрытии.*: auto_ran1, auto_ran2, auto_ran3, auto_ran4 «${id}: шаг», status-9`));
});

test("closing finds a schedule of the personal project; one that is really gone is not called deleted", async () => {
  const t = await setup();
  const id = await longCase(t);
  t.state.made[0].projectId = "personal";
  t.state.made = t.state.made.filter(a => a.id !== "auto_step");
  const closed = await t.run("task-1", "close", id);
  assert.deepEqual(t.state.deleted, ["personal:auto_status"]);
  assert.match(closed.stdout, /сняты: auto_status\.\nЭтих расписаний в BB уже нет: auto_step\./);
});

test("a one-off schedule that has run leaves the card quietly, a paused recurring one does not; a lost closed card does not break the check", async () => {
  const t = await setup();
  const id = await longCase(t);
  t.state.made = [
    { id: "auto_status", projectId: "proj", enabled: false, nextRunAt: null, trigger: { triggerType: "once", runAt: 1 }, name: "Напомнить завтра", createdByThreadId: "owner-chat" },
    { id: "auto_paused", projectId: "proj", enabled: false, nextRunAt: null, trigger: { triggerType: "once", runAt: Date.now() + 86400000 }, name: `${id}: напомнить`, createdByThreadId: "owner-chat" },
    { id: "auto_step", projectId: "proj", enabled: false, nextRunAt: null, trigger: { triggerType: "schedule" }, name: "Утренняя сводка", createdByThreadId: "owner-chat" },
  ];
  await t.run("task-1", "set", id, "--schedule", "auto_paused");
  const closed = await t.run("task-1", "close", id);
  assert.match(closed.stdout, /уже отработали: auto_status\./); assert.match(closed.stdout, /Не убрано: auto_step/);
  assert.deepEqual(t.state.deleted, ["proj:auto_paused"]);   // paused before its time: it could be switched on again
  assert.match((await t.run("task-1", "check")).stdout, /не убрано — auto_step \(/);
  await t.run("task-1", "set", id, "--unschedule", "auto_step");
  assert.doesNotMatch((await t.run("task-1", "check")).stdout, /не убрано/);
  rmSync(join(t.root, "local", "cases", `${id}.md`));
  await t.run("task-1", "open", "--title", "Открытое");
  assert.match((await t.run("task-1", "check")).stdout, /Открытое.*нет ни расписания/);
});

test("a case watched by a schedule of another project is not called unwatched; a switched-off one there is", async () => {
  const t = await setup();
  const id = (await t.run("task-1", "open", "--title", "Договор")).stdout.split("\n")[0];
  const there = enabled => [{ id: "auto_there", projectId: "personal", enabled, nextRunAt: 4e12, trigger: { triggerType: "schedule" }, name: "Напомнить", createdByThreadId: "owner-chat" }];
  t.state.made = there(true);
  await t.run("task-1", "set", id, "--schedule", "auto_there");
  assert.doesNotMatch((await t.run("task-1", "check")).stdout, /auto_there|нет ни расписания/);
  t.state.made = there(false);
  assert.match((await t.run("task-1", "check")).stdout, /расписания нет или выключено — auto_there/);
});

test("a line of the list without its card is named and does not fail the check; the card is not made up; schedules after it still get their case", async () => {
  const t = await setup();
  const open = async title => (await t.run("task-1", "open", "--title", title)).stdout.split("\n")[0];
  const [lost, torn, live] = [await open("Пропавшее"), await open("Порванное"), await open("Живое")];
  const file = id => join(t.root, "local", "cases", `${id}.md`), index = join(t.root, "local", "cases", "index.md");
  const back = readFileSync(file(lost), "utf8");
  rmSync(file(lost)); writeFileSync(file(torn), "---\nid: \"c-");
  writeFileSync(index, readFileSync(index, "utf8") + "c-20261201-oborvano\n");
  const all = await t.run("owner-chat", "check", "--all");
  assert.equal(all.exitCode, 0);
  assert.match(all.stdout, new RegExp(`${lost} «Пропавшее»: в списке дел есть, а карточки нет — .*не восстанавливай.*скажи владельцу`));
  assert.match(all.stdout, new RegExp(`${torn} «Порванное»: в списке дел есть, а карточка не читается`));
  assert.match(all.stdout, /строка списка дел повреждена: «c-20261201-oborvano»/);
  assert.match(all.stdout, new RegExp(`${live} «Живое»: нет ни расписания`));   // the others are checked as usual
  assert.match((await t.run("owner-chat", "check", "--all", "--waits")).stdout, /Пропавшее.*карточки нет/);
  // A schedule named after the lost case makes no new case; the one after it gets its own.
  const auto = (id, name) => ({ id, projectId: "proj", enabled: true, name, createdByThreadId: "owner-chat", createdAt: Date.now() });
  t.state.made = [auto("auto_lost", `${lost}: статус`), auto("auto_next", "Сводка по складу")];
  await t.tick();
  assert.ok(!existsSync(file(lost)));
  const list = (await t.run("owner-chat", "list")).stdout;
  assert.match(list, /Сводка по складу/); assert.equal(list.split("Пропавшее").length, 2);
  assert.match(readFileSync(index, "utf8"), /^c-20261201-oborvano$/m);   // a later write does not hide the torn line
  // The id of the lost case is not given to a new one; its card comes back and gets the schedule it missed.
  assert.notEqual(await open("Пропавшее"), lost);
  writeFileSync(file(lost), back);
  await t.tick();
  assert.match((await t.run("owner-chat", "show", lost)).stdout, /"auto_lost"/);
});

test("torn and glued lines of the list are named with the cards that are whole; a card with fields of a wrong kind does not fail the check", async () => {
  const t = await setup();
  const open = async title => (await t.run("task-1", "open", "--title", title)).stdout.split("\n")[0];
  const [one, two, cut, odd] = [await open("Первое"), await open("Второе"), await open("Срезанное"), await open("Кривое")];
  const index = join(t.root, "local", "cases", "index.md"), lines = readFileSync(index, "utf8").trim().split("\n");
  const check = async () => (await t.run("owner-chat", "check", "--all")).stdout;
  // Glued, cut and shortened lines: each is named, none is changed or lost by a write, the write puts a whole line beside it.
  for (const bad of [lines[0] + lines[1], `${one} | open | `, one.slice(0, -3)]) {
    writeFileSync(index, [bad, ...lines.slice(2)].join("\n") + "\n");
    assert.ok((await check()).includes(`строка списка дел повреждена: «${bad.trim().slice(0, 200)}»`), bad);
    assert.equal((await t.run("owner-chat", "set", one, "--note", "запись")).exitCode, 0);
    const now = readFileSync(index, "utf8").split("\n");
    assert.ok(now.includes(bad)); assert.equal(now.filter(l => l.startsWith(`${one} | open | `) && l.split(" | ").length === 8).length, 1);
    assert.match(await check(), new RegExp(`${one} «Первое»: нет ни расписания`));
  }
  // A healthy list is written back as it was, an id with another case's id inside it too.
  writeFileSync(index, lines.join("\n") + "\n");
  const named = await open(`Проверить ${two}`), before = readFileSync(index, "utf8").trim().split("\n");
  assert.ok(named.includes(`-${two.slice(0, 10)}`));
  await t.run("owner-chat", "set", cut, "--note", "запись");
  assert.deepEqual(readFileSync(index, "utf8").trim().split("\n").filter(l => !l.startsWith(cut)), before.filter(l => !l.startsWith(cut)));
  assert.doesNotMatch(await check(), /повреждена/);
  writeFileSync(index, lines.join("\n") + "\n");
  const file = join(t.root, "local", "cases", `${odd}.md`), card = readFileSync(file, "utf8");
  for (const [field, value] of [["waiting", { who: "Вера", back: 20261201 }], ["by", 5], ["raised", { message: "5" }]]) {
    const other = card.split("\n").filter(l => !l.startsWith(`${field}: `)); other.splice(1, 0, `${field}: ${JSON.stringify(value)}`);
    writeFileSync(file, other.join("\n"));
    for (const how of [[], ["--waits"]]) {
      const got = await t.run("owner-chat", "check", "--all", ...how);
      assert.equal(got.exitCode, 0, field); assert.match(got.stdout, new RegExp(`${odd} .*карточка не читается`), field);
    }
  }
});

test("a participant can have closed only a case they gave, in their own chat; what was removed and at whose request is in the card", async () => {
  const t = await setup({ conversations: {
    "group": { kind: "group", chatId: -10077, topicId: 12 }, "group-task": { kind: "group", chatId: -10077, topicId: 12 },
    "plain": { kind: "group", chatId: -10088, topicId: 0 }, "other-task": { kind: "group", chatId: -10077, topicId: 12 },
  } });
  const make = async byId => {
    const id = (await t.run("group", "open", "--title", `Отчёт ${byId}`, "--by", "Анна", "--thread", "group-task")).stdout.split("\n")[0];
    const file = join(t.root, "local", "cases", `${id}.md`);
    writeFileSync(file, readFileSync(file, "utf8").replace(/byId: null/, `byId: ${JSON.stringify(byId)}`));
    t.state.made.push({ id: `auto_${byId}`, projectId: "proj", enabled: true, name: `${id}: статус`, createdByThreadId: "group" });
    await t.run("group", "set", id, "--schedule", `auto_${byId}`);
    return id;
  };
  const annas = await make("501"), before = cardOf(t.root, annas);
  const turn = (...people) => ({ conversation: true, people, owner: people.includes(1) });
  // Another participant of the same chat, several of them, a joined run; and the bridge that does not say who asks.
  for (const author of [turn(502), turn(502, 503), Error("timeout"), null]) {
    t.state.author = author;
    const r = await t.run("group", "close", annas, "--result", "готово");
    assert.equal(r.exitCode, 1);
    assert.match(r.stderr, author?.people ? /поручил участник 501 \(в карточке: Анна\), а сейчас просит не он.*спроси поручившего/ : /Не удалось узнать у моста, кто просит/);
  }
  // A subthread started at that participant's request is not the case's own.
  t.threads["other-task"] = { id: "other-task", title: "закрой", parentThreadId: "group" };
  assert.match((await t.run("other-task", "close", annas)).stderr, /может его рабочий подтред group-task или сам разговор/);
  // The one who gave it, but from another chat: the case is not there.
  t.state.author = turn(501);
  assert.match((await t.run("plain", "close", annas)).stderr, /no case .* in this chat/);
  assert.deepEqual(t.state.deleted, []); assert.equal(cardOf(t.root, annas), before);
  // In their own chat, others in the turn or not: closed, and the card says what was removed and who asked.
  t.state.author = turn(502, 501);
  assert.equal((await t.run("group", "close", annas, "--result", "готово")).exitCode, 0);
  assert.deepEqual(t.state.deleted, ["proj:auto_501"]);
  assert.match(cardOf(t.root, annas), /закрыто \(в ходе писали участники 502, 501; среди них поручивший, участник 501 \(в карточке: Анна\)\): готово\n.*убрано при закрытии \(в ходе писали [^\n]*\): auto_501 «c-.*: статус»/);
  // A case with no recorded giver: not by a participant's word; the owner closes it.
  t.state.author = turn();
  const unknown = await make(null);
  t.state.author = turn(501);
  assert.match((await t.run("group", "close", unknown)).stderr, /не записано, кто его поручил/);
  t.state.author = turn(1);
  assert.equal((await t.run("group", "close", unknown)).exitCode, 0);
  assert.match(cardOf(t.root, unknown), /закрыто \(просил владелец\)/);
  // The agent itself: a turn with no person's words, and the case's working subthread whoever writes in the chat.
  t.state.author = turn();
  const own = await make("503");
  // ...not while the answer is still waited for: "no answer yet" is no result.
  await t.run("group", "set", own, "--waiting-who", "Вера", "--waiting-what", "размер", "--waiting-back", "2099-01-01T10:00:00Z");
  const waits = cardOf(t.root, own), early = await t.run("group", "close", own, "--result", "ответа пока нет");
  assert.equal(early.exitCode, 1);
  assert.match(early.stderr, /ещё стоит ожидание \(Вера, до 2099-01-01.*дело остаётся открытым и ждёт молча.*--raised <номер>.*--no-waiting --note /);
  assert.match(early.stderr, /«Закрой» в задании проверки — твои слова, а не просьба человека/);
  assert.doesNotMatch(early.stderr, /ответ получен|больше не ждём/i);
  assert.equal(cardOf(t.root, own), waits); assert.ok(!t.state.deleted.includes("proj:auto_503"));
  assert.equal((await t.run("group", "set", own, "--no-waiting", "--note", "размер пришёл")).exitCode, 0);
  assert.equal((await t.run("group", "close", own, "--result", "Вера прислала размер")).exitCode, 0);
  assert.match(cardOf(t.root, own), /закрыто \(без просьбы в Telegram\): Вера прислала размер/);
  // Nothing to tell: the step and the wait are the platform's words, and nothing says that an answer is still awaited.
  t.state.author = turn(); const silent = await make("507");
  await t.run("group", "set", silent, "--next", "Ждать срока от Веры", "--waiting-who", "Вера", "--waiting-what", "срок поставки", "--waiting-back", "2099-01-01T10:00:00Z");
  const people = /^waiting: .*"people":(\[[^\]]*\])/m.exec(cardOf(t.root, silent))?.[1], hands = /^hands: .*$/m.exec(cardOf(t.root, silent))[0];
  for (const extra of [["--next", "Ждать срока"], ["--note=срок ждём"], ["--waiting-what", "срок"], ["--outcome", "срок"]]) {
    const words = await t.run("group", "set", silent, "--raised", "41", "--nothing-yet", ...extra);
    assert.equal(words.exitCode, 2, extra[0]); assert.match(words.stderr, /слова в карточку пишет сама платформа.*убери --/, extra[0]);
  }
  assert.equal((await t.run("group", "set", silent, "--nothing-yet")).exitCode, 2);
  assert.doesNotMatch((await t.run("group", "show", silent)).stdout, /"say"/);
  const marked = await t.run("group", "set", silent, "--raised", "41", "--nothing-yet"), only = /^(?:.*\n)?Пока нового ответа, который можно передать, нет: .*только: «По этому вопросу сообщить пока нечего».*Чего и от кого ждали, не называй/;
  assert.equal(marked.exitCode, 0); assert.match(marked.stdout, only); assert.match(JSON.parse((await t.run("group", "show", silent)).stdout).say, only);
  const said = cardOf(t.root, silent), [head] = said.split("\n---\n"), last = said.trim().split("\n").at(-1);
  assert.match(head, /^next: "Сообщить пока нечего\. Новая проверка — только если попросит поручивший"$/m);
  assert.match(head, /^waiting: .*"who":"Вера","what":"новая проверка, если попросят"/m);
  assert.doesNotMatch(head, /срок/); assert.match(last, /поднято поручившему, сообщение 41\. Сообщить пока нечего$/);
  assert.equal(/^waiting: .*"people":(\[[^\]]*\])/m.exec(said)?.[1], people); assert.equal(/^hands: .*$/m.exec(said)[0], hands);
  const row = readFileSync(join(t.root, "local", "cases", "index.md"), "utf8").split("\n").find(l => l.startsWith(silent));
  assert.match(row, /Сообщить пока нечего/); assert.doesNotMatch(row, /ждём/);
  // A new date the giver asked for: the words stay the platform's, and the agent's own are refused with the command to take.
  await t.run("group", "set", silent, "--later", "42", "--waiting-back", "2099-02-01T10:00:00Z", "--note", "Анна просит проверить ещё раз");
  assert.match(readFileSync(join(t.root, "local", "cases", "index.md"), "utf8").split("\n").find(l => l.startsWith(silent)), /Проверить ещё раз 2099-02-01T10:00:00Z/);
  const own507 = await t.run("group", "set", silent, "--next", "Ждать срока от Веры"); assert.notEqual(own507.exitCode, 0); assert.match(own507.stderr, /убери --next\. .*--later <номер его сообщения>/);
  assert.doesNotMatch(cardOf(t.root, silent).split("\n---\n")[0], /срок/);
  // The one who gave it closes it all the same, waited for or not, with no result named.
  t.state.author = turn(); const asked = await make("506");
  await t.run("group", "set", asked, "--waiting-who", "Вера", "--waiting-what", "размер", "--waiting-back", "2099-01-01T10:00:00Z");
  t.state.author = turn(506);
  assert.equal((await t.run("group", "close", asked)).exitCode, 0);
  const worked = await make("504");
  t.state.author = turn(502);
  assert.equal((await t.run("group-task", "close", worked)).exitCode, 0);
  assert.match(cardOf(t.root, worked), /закрыто \(закрыл рабочий подтред\)/);
  // Another participant cannot get round the refusal by naming a new working subthread, nor is one advised.
  const kept = await make("505");
  t.state.author = turn(502);
  const refused = (await t.run("group", "close", kept)).stderr;
  assert.match(refused, /done_unverified/); assert.doesNotMatch(refused, /подтред/);
  assert.match((await t.run("group", "set", kept, "--thread", "other-task")).stderr, /уже записан рабочий подтред group-task/);
  assert.match(cardOf(t.root, kept), /thread: "group-task"/);
  assert.equal((await t.run("group", "set", kept, "--thread", "group-task", "--note", "дальше")).exitCode, 0, "the same one is no change");
  t.state.author = turn(505);
  assert.equal((await t.run("group", "set", kept, "--thread", "other-task")).exitCode, 0, "the one who gave the case may");
  // The first subthread of a case recorded at another person's request works on it, but does not close it.
  t.state.author = turn(501);
  const bare = (await t.run("group", "open", "--title", "Без подтреда")).stdout.split("\n")[0];
  t.state.author = turn(502);
  assert.equal((await t.run("group", "set", bare, "--thread", "group-task", "--note", "взял")).exitCode, 0);
  assert.match(cardOf(t.root, bare), /рабочий подтред: group-task — записан не по просьбе поручившего/);
  assert.match((await t.run("group-task", "close", bare)).stderr, /закрыть дело он не может/);
  await t.run("group-task", "set", bare, "--thread", "group-task");
  assert.match((await t.run("group-task", "close", bare)).stderr, /закрыть дело он не может/, "nor lifts the mark itself");
  t.state.author = turn(501);
  assert.equal((await t.run("group", "set", bare, "--thread", "group-task")).exitCode, 0);
  assert.equal((await t.run("group-task", "close", bare)).exitCode, 0, "confirmed by the one who gave it");
  // A case that its schedule opened names the conversation itself: a working subthread is still recorded, with the mark.
  t.state.author = turn(501);
  const auto = (await t.run("group", "open", "--title", "Напоминание", "--thread", "group")).stdout.split("\n")[0];
  t.state.author = turn(502);
  assert.equal((await t.run("group", "set", auto, "--thread", "group-task", "--next", "проверить")).exitCode, 0);
  assert.match((await t.run("group-task", "close", auto)).stderr, /закрыть дело он не может/);
  // A name that the agent wrote is not joined to the id of whoever spoke.
  t.state.author = turn(502);
  const named = (await t.run("group", "open", "--title", "С именем", "--by", "Анна")).stdout.split("\n")[0];
  assert.doesNotMatch(cardOf(t.root, named), /byId: "502"/);
  // Opened without naming a message: the one person of the turn gave it.
  const fromTurn = (await t.run("group", "open", "--title", "Без номера")).stdout.split("\n")[0];
  assert.match(cardOf(t.root, fromTurn), /byId: "502"/);
});

test("a conversation moved to a new thread still cleans up the schedules that stand on it", async () => {
  const t = await setup();
  const id = await longCase(t);
  Object.assign(t.state.made[0], { createdByThreadId: "plain", execution: { targetThreadId: "status-1" } });
  await t.run("task-1", "close", id);
  assert.deepEqual(t.state.deleted.sort(), ["group-proj:auto_step", "proj:auto_status"]);
});

test("another case's working subthread, or a thread with children, is not archived as a status thread", async () => {
  const t = await setup();
  const id = await longCase(t);
  t.threads["task-2"] = { id: "task-2", title: `${id}: x`, parentThreadId: "owner-chat" };
  const other = (await t.run("task-2", "open", "--title", "Другое дело", "--thread", "task-2")).stdout.split("\n")[0];
  await t.run("task-1", "set", id, "--status-thread", "task-2");
  assert.match((await t.run("task-1", "close", id)).stdout, /task-2 — это рабочий подтред/);
  t.threads["child"] = { id: "child", title: "шаг", parentThreadId: "status-1" };
  await t.run("task-1", "set", id, "--status-thread", "status-1");
  assert.match((await t.run("task-1", "close", id)).stdout, /status-1 — у треда есть свои подтреды/);
  assert.deepEqual(t.state.archived, []);
  assert.ok(other);
  const check = (await t.run("task-1", "check")).stdout;   // the daily check does not forget what a closed case left
  assert.match(check, /закрыто, но не убрано — status-1/);
});

test("closing a case leaves what is foreign or not of this case, and says so in the card", async () => {
  const t = await setup();
  const id = await longCase(t);
  t.state.made = [
    { id: "auto_foreign", projectId: "group-proj", enabled: true, name: `${id}: чужое`, createdByThreadId: "group-task" },
    { id: "auto_other", projectId: "proj", enabled: true, name: "Утренняя сводка", createdByThreadId: "owner-chat" },
  ];
  t.threads["status-1"].parentThreadId = "group";
  await t.run("task-1", "set", id, "--unschedule", "auto_status", "--unschedule", "auto_step", "--schedule", "auto_foreign", "--schedule", "auto_other");
  const closed = await t.run("task-1", "close", id);
  assert.deepEqual(t.state.deleted, []); assert.deepEqual(t.state.archived, []);
  const card = cardOf(t.root, id);
  assert.match(card, /state: "closed"/);
  assert.match(card, /schedules: \["auto_foreign","auto_other"\]/); assert.match(card, /statusThread: "status-1"/);
  for (const text of [closed.stdout, card]) {
    assert.match(text, /auto_foreign — создано не этим разговором/);
    assert.match(text, /auto_other — имя не начинается с/);
    assert.match(text, /status-1 — тред заведён не этим разговором/);
  }
  // A conversation itself, its working subthread and a thread not named after the case are never archived.
  for (const [thread, why] of [["owner-chat", /заведён не этим/], ["task-1", /название не начинается/]]) {
    await t.run("task-1", "set", id, "--status-thread", thread);
    assert.match((await t.run("owner-chat", "close", id)).stdout, why);
  }
  t.threads["task-1"].title = `${id}: работа`;
  assert.match((await t.run("owner-chat", "close", id)).stdout, /рабочий подтред дела/);
  assert.deepEqual(t.state.archived, []);
});

test("a failed clean-up is seen in the card and finished by closing again; the status thread does not archive itself", async () => {
  const t = await setup();
  const id = await longCase(t);
  t.state.broken = "HTTP 500: storage is busy";
  const closed = await t.run("task-1", "close", id, "--result", "отчёт сдан");
  assert.equal(closed.exitCode, 0);
  assert.match(closed.stdout, /Не убрано: auto_status — HTTP 500/);
  assert.match(cardOf(t.root, id), /schedules: \["auto_status","auto_step"\][\s\S]*не убрано при закрытии: status-1 — HTTP 500/);
  await t.run("task-1", "close", id);
  assert.equal(cardOf(t.root, id).match(/не убрано при закрытии: auto_status/g).length, 1);   // the same trouble is one line
  t.state.broken = null;
  assert.match((await t.run("status-1", "close", id)).stdout, /status-1 — команда запущена в нём самом/);
  assert.deepEqual(t.state.archived, []);
  assert.match((await t.run("owner-chat", "close", id)).stdout, /Тред статуса убран в архив/);
  const card = cardOf(t.root, id);
  assert.match(card, /schedules: \[\]/); assert.match(card, /statusThread: null/);
  assert.equal(card.match(/ закрыто/g).length, 1);
});

test("after a restart the new conversation of the same chat gets its open cases, and only them", async () => {
  const { run, state, hint } = await setup();
  await run("task-1", "open", "--title", "Дело лички");
  await run("group-task", "open", "--title", "Дело группы");
  await run("plain", "open", "--title", "Дело обычного треда");
  // The owner's private chat moved to the other thread of the pair; a group topic got a new conversation; a plain
  // thread was handed off.
  state.owner = "owner-chat-2";
  assert.match((await run("owner-chat-2", "list", "--here")).stdout, /Дело лички/);
  assert.doesNotMatch((await run("owner-chat-2", "list", "--here")).stdout, /Дело группы/);
  const group = (await run("group-new", "list", "--here")).stdout;
  assert.match(group, /Дело группы/);
  assert.doesNotMatch(group, /Дело лички/);
  assert.match((await run("plain-next", "list")).stdout, /Дело обычного треда/);
  // The new conversation is told to pick them up, without a model turn to find out.
  assert.match(hint("group-new"), /case list --here/);
});

test("a chat cannot read or change another chat's cases; only the coordinator sees all", async () => {
  const { run } = await setup();
  const id = (await run("task-1", "open", "--title", "Личное дело владельца")).stdout.split("\n")[0];
  assert.match((await run("group", "show", id)).stderr, /no case .* in this chat/);
  assert.match((await run("group", "close", id)).stderr, /no case .* in this chat/);
  assert.match((await run("group", "list", "--all")).stderr, /coordinator/);
  assert.match((await run("owner-chat", "list", "--all")).stdout, /Личное дело владельца/);
  assert.match((await run("group", "find", "Личное")).stdout, /Ничего не найдено/);
});

test("closed lines older than 90 days move to the archive list; no open case — no hint", async () => {
  const { root, run, hint } = await setup();
  assert.doesNotMatch(String(hint("task-1")), /case list --here/);
  const dir = join(root, "local", "cases");
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, "index.md"), "c-20250101-staroe | closed | личка | Анна | Старое | — | 2025-01-01 | tg:owner\n");
  await run("task-1", "open", "--title", "Новое");
  assert.doesNotMatch(readFileSync(join(dir, "index.md"), "utf8"), /staroe/);
  assert.match(readFileSync(join(dir, "index-archive.md"), "utf8"), /staroe/);
  assert.ok(existsSync(join(dir, "index.md")));
});

test("with the bridge's conversationOf a chat is its numbers: a renamed topic keeps its cases, two people with one name do not share", async () => {
  const conversations = {
    "group": { chatId: -1001, topicId: 7 }, "group-renamed": { chatId: -1001, topicId: 7 },
    "alex-1": { chatId: 501, topicId: 0 }, "alex-2": { chatId: 502, topicId: 0 },
    "moved-group": { chatId: -1001, topicId: 7 },
  };
  const { run } = await setup({ conversations });
  await run("group", "open", "--title", "Отчёт группы");
  await run("alex-1", "open", "--title", "Дело первого Александра");
  assert.match((await run("group-renamed", "list")).stdout, /Отчёт группы/);
  assert.doesNotMatch((await run("alex-2", "list")).stdout, /первого Александра/);
  // The group moved into a project and folder of its own (С76): cases stay in the installation's folder.
  assert.match((await run("moved-group", "list")).stdout, /Отчёт группы/);
});

test("С160: a bridge that fails, is loading or says nothing — no case is opened or changed, and none goes to another place", async () => {
  const conversations = { "group": { chatId: -1001, topicId: 7, kind: "group" }, "alex-1": { chatId: 501, kind: "person" }, "owner-chat": { chatId: 9, kind: "owner" } };
  const { root, run, state, threads } = await setup({ conversations });
  threads["alex-1"] = { id: "alex-1", title: "личка «Алекс»", parentThreadId: null };
  const id = /c-\d{8}-[a-z0-9-]+/.exec((await run("group", "open", "--title", "Отчёт группы")).stdout)[0];
  const files = () => readdirSync(join(root, "local", "cases"), { recursive: true }).filter(f => String(f).endsWith(".md") || String(f).endsWith("json"))
    .sort().map(f => [f, readFileSync(join(root, "local", "cases", f), "utf8")]);
  const before = files();
  const fail = (message, code) => () => Promise.reject(Object.assign(Error(message), code && { code }));
  const troubles = { "an error": fail("boom", "handler_error"), "not loaded": fail('HTTP 503: plugin "telegram-projects" is not running (status: starting)'),
    "nonsense": () => ({ chatId: {} }), "no code": fail("socket hang up"), "nothing": () => new Promise(() => {}) };
  for (const [name, bridge] of Object.entries(troubles)) {
    state.bridge = bridge;
    const tried = await Promise.all([run("group", "open", "--title", "Новое"), run("alex-1", "open", "--title", "Новое"), run("owner-chat", "open", "--title", "Новое"),
      run("group", "set", id, "--next", "другое"), run("group", "list")]);
    for (const r of tried) { assert.equal(r.exitCode, 1, name); assert.match(r.stderr, /Мост не отвечает.*повтори/s, name); }
    assert.match((await run("owner-chat", "list")).stdout, /Отчёт группы[^]*место этого разговора не определено/, name);
    assert.deepEqual(files(), before, name);
  }
  state.bridge = null;
  await run("alex-1", "open", "--title", "Дело Алекса");
  assert.match((await run("alex-1", "list")).stdout, /Дело Алекса/);
  assert.match((await run("group", "show", id)).stdout, /tg:-1001:7/);
  assert.doesNotMatch((await run("group", "list")).stdout, /Дело Алекса/);
});

test("С160: a BB without the bridge, or with one that has no such question, still keeps a conversation's cases", async () => {
  for (const code of ["unknown_method", "unknown_plugin"]) {
    const { run, state } = await setup();
    state.bridge = () => Promise.reject(Object.assign(Error("HTTP 404"), { code }));
    assert.equal((await run("plain", "open", "--title", "Своё")).exitCode, 0, code);
    assert.match((await run("plain", "list")).stdout, /Своё/, code);
  }
});

test("С160: a bridge that says «no chat» is believed: neither the owner's binding nor a title at the root makes one", async () => {
  const { run, state, threads } = await setup();
  threads.root = { id: "root", title: "личка «Алекс»", parentThreadId: null };
  threads.kid = { id: "kid", title: "подзадача", parentThreadId: "root" };
  const bound = { chatBindings: [{ threadId: "root", topicId: 0 }] };
  let caller = null;
  state.bridge = method => method === "status" ? bound : method === "resolveThreadCaller" ? caller : null;
  const opened = await run("kid", "open", "--title", "Своё");
  assert.equal(opened.exitCode, 0, opened.stderr);
  const shown = (await run("kid", "show", /c-\d{8}-[a-z0-9-]+/.exec(opened.stdout)[0])).stdout;
  assert.match(shown, /thread:root/);
  assert.doesNotMatch(shown, /tg:/);
  // Its two answers do not agree: the place is not known, nothing is written.
  caller = { chatId: 501, threadId: "kid", rootThreadId: "root", isOwner: true };
  const refused = await run("kid", "open", "--title", "Новое");
  assert.equal(refused.exitCode, 1);
  assert.match(refused.stderr, /повтори/);
});

test("С160: a sub-thread of the thread that led the conversation before /new hears so and writes nothing", async () => {
  const { run, state } = await setup({ conversations: { "group": { chatId: -1001, topicId: 7, kind: "group" } } });
  state.bridge = () => Promise.reject(Object.assign(Error('HTTP 500: plugin "telegram-projects": conversation_moved'), { code: "handler_error" }));
  const refused = await run("group", "open", "--title", "Новое");
  assert.equal(refused.exitCode, 1);
  assert.match(refused.stderr, /ведёт уже другой тред/);
  assert.doesNotMatch(refused.stderr, /Мост не отвечает|через минуту/);
  state.bridge = null;
  assert.doesNotMatch((await run("group", "list")).stdout, /Новое/);
});

test("a conversation of another channel keeps its own cases; its title never opens a Telegram chat's ones", async () => {
  const channel = root => ({ channel: "demo", threadId: root, rootThreadId: root, chatId: 0, isOwner: true });
  const callers = { "demo-group": channel("demo-group"), "demo-kid": channel("demo-group"), "demo-other": channel("demo-other"),
    "demo-off": Error("channel_not_connected") };
  const { run, threads } = await setup({ conversations: {}, callers });
  await run("group-task", "open", "--title", "Дело группы Telegram");
  const title = Object.values(threads).find(t => /^группа «| — группа «/.test(t.title ?? "")).title;
  for (const id of ["demo-group", "demo-other", "demo-off"]) threads[id] = { id, title };
  threads["demo-kid"] = { id: "demo-kid", title: "подтред", parentThreadId: "demo-group" };
  await run("demo-group", "open", "--title", "Дело чата канала");
  for (const id of ["demo-group", "demo-kid"]) {
    assert.match((await run(id, "list")).stdout, /Дело чата канала/);
    assert.doesNotMatch((await run(id, "list")).stdout, /Telegram/);
  }
  assert.doesNotMatch((await run("demo-other", "list")).stdout, /Дело/);
  assert.match((await run("demo-off", "list")).stderr, /Мост не отвечает/);   // its channel is off: whose thread this is, nobody says
  assert.match((await run("group-task", "list")).stdout, /Дело группы Telegram/);
  assert.doesNotMatch((await run("group-task", "list")).stdout, /Дело чата канала/);
});

test("a terminal of the server sees every chat's cases from the installation's folder; a case is opened only from its chat", async () => {
  const { run, terminal } = await setup();
  await run("task-1", "open", "--title", "Дело лички");
  await run("group-task", "open", "--title", "Дело группы");
  const list = await terminal("list");
  assert.equal(list.exitCode, 0, list.stderr);
  assert.match(list.stdout, /Дело лички/);
  assert.match(list.stdout, /Дело группы/);
  assert.match((await terminal("open", "--title", "x")).stderr, /from its conversation/);
  assert.equal((await terminal("check")).exitCode, 0);
});

test("without any setting the cases live in the plugin's own data folder: a stand and a fresh employee need nothing", async () => {
  const pluginDir = mkdtempSync(join(tmpdir(), "plugin-"));
  const { run, terminal } = await setup({ binding: {}, pluginDir });
  const id = (await run("group-task", "open", "--title", "Итог к 10:00")).stdout.split("\n")[0];
  assert.ok(existsSync(join(pluginDir, "local", "cases", `${id}.md`)));
  const list = await terminal("list");
  assert.equal(list.exitCode, 0, list.stderr);
  assert.match(list.stdout, /Итог к 10:00/);
  assert.equal((await terminal("check")).exitCode, 0);
});

test("a store split between the coordinator folder and the plugin's folder is one again: every case is found", async () => {
  const pluginDir = mkdtempSync(join(tmpdir(), "plugin-"));
  const early = join(pluginDir, "local", "cases");
  mkdirSync(early, { recursive: true });
  writeFileSync(join(early, "c-20261220-svodka.md"), 'id: c-20261220-svodka\ntitle: "Сводка обещаний"\nstate: open\n');
  writeFileSync(join(early, "index.md"), "c-20261220-svodka | open | личка владельца | Владелец | Сводка обещаний |  | 2026-12-20 | tg:1:0\n");
  const { root, run, terminal } = await setup({ pluginDir });
  const later = join(root, "local", "cases");
  mkdirSync(later, { recursive: true });
  writeFileSync(join(later, "c-20261221-napomnit.md"), 'id: c-20261221-napomnit\ntitle: "Напомнить Борису"\nstate: open\n');
  writeFileSync(join(later, "index.md"), "c-20261221-napomnit | open | группа | Борис | Напомнить Борису |  | 2026-12-21 | tg:-1:0\n");
  const id = (await run("task-1", "open", "--title", "Новое дело")).stdout.split("\n")[0];
  assert.ok(existsSync(join(early, `${id}.md`)), "a new case goes to the plugin's folder");
  assert.ok(existsSync(join(early, "c-20261221-napomnit.md")), "the later case was moved there");
  const list = (await terminal("list")).stdout;
  for (const title of ["Сводка обещаний", "Напомнить Борису", "Новое дело"]) assert.match(list, new RegExp(title));
});

test("a schedule made from a Telegram chat becomes a case by itself; the agent is told its id", async () => {
  const { run, terminal, state, sent, tick, threads } = await setup();
  const now = Date.now();
  threads["group-task"].status = "active";
  state.made.push(
    { id: "auto_q", name: "Итог по вопросам поставщику", enabled: true, createdByThreadId: "group-task", createdAt: now,
      nextRunAt: now + 86400000, trigger: { triggerType: "once" } },
    { id: "auto_svc", name: "Уборка", enabled: true, createdByThreadId: "plain", createdAt: now, trigger: { triggerType: "schedule" } });
  await tick();
  const list = await terminal("list");
  assert.match(list.stdout, /Итог по вопросам поставщику/);          // the agent only created a schedule
  assert.doesNotMatch(list.stdout, /Уборка/);                         // not from a Telegram chat: stays a schedule
  const id = list.stdout.split(" | ")[0];
  assert.match((await run("group-task", "show", id)).stdout, /"auto_q"/);
  assert.match(sent.at(-1).input[0].text, new RegExp(`привязано к делу ${id}.*людям о ней не пиши`));
  assert.equal(sent.at(-1).mode, "steer");                            // never a turn of its own → never a message to people
  assert.doesNotMatch(sent.at(-1).input[0].text, /NO_REPLY/);         // it joins a running answer: must not silence it
  assert.equal(sent.at(-1).threadId, "group-task");
  const before = sent.length;
  await tick();                                                        // once only
  assert.equal(sent.length, before);
  // A schedule named «<case id>: <step>» joins that case instead of opening another.
  state.made.push({ id: "auto_step", name: `${id}: напомнить поставщику`, enabled: true, createdByThreadId: "group-task", createdAt: now });
  await tick();
  assert.equal((await terminal("list")).stdout.split("\n").filter(l => l.includes("поставщику")).length, 1);
  assert.match((await run("group-task", "show", id)).stdout, /"auto_step"/);
  // Its turn is over: BB would start another one for the note, asked for by nobody.
  threads["group-task"].status = "idle";
  const told = sent.length;
  state.made.push({ id: "auto_later", name: "Сверка остатков", enabled: true, createdByThreadId: "group-task", createdAt: now });
  await tick();
  assert.match((await terminal("list")).stdout, /Сверка остатков/);
  assert.equal(sent.length, told);
});

test("backward compatibility: legacy case card without deliver/delivered fields loads and updates cleanly", async () => {
  const { root, run } = await setup({
    conversations: { "group": { kind: "group", chatId: -10077, topicId: 12 } },
  });
  const dir = join(root, "local", "cases");
  mkdirSync(dir, { recursive: true });
  const legacyCard = [
    "---",
    'id: "c-20261120-legacy"',
    'title: "Старое дело"',
    'state: "open"',
    'opened: "2026-11-20T10:00:00.000Z"',
    'since: "2026-11-20T10:00:00.000Z"',
    'chat: "tg:-10077:12"',
    'place: "группа «Тест»"',
    'by: "Анна"',
    'message: ""',
    'thread: "group"',
    'next: "проверить"',
    "waiting: null",
    "schedules: []",
    "promises: []",
    "places: []",
    'people: ["Анна"]',
    'result: ""',
    "---",
    "2026-11-20 10:00 принято",
    "",
  ].join("\n");
  writeFileSync(join(dir, "c-20261120-legacy.md"), legacyCard);
  writeFileSync(join(dir, "index.md"), "c-20261120-legacy | open | группа «Тест» | Анна | Старое дело | проверить | 2026-11-20 | tg:-10077:12\n");

  const shown = await run("group", "show", "c-20261120-legacy");
  assert.equal(shown.exitCode, 0, shown.stderr);
  const card = JSON.parse(shown.stdout);
  assert.equal(card.deliver, null);
  assert.equal(card.delivered, null);

  const noTarget = await run("group", "deliver", "c-20261120-legacy", "--text", "Ответ");
  assert.equal(noTarget.exitCode, 1);
  assert.match(noTarget.stderr, /no_delivery_target/);

  const upd = await run("group", "set", "c-20261120-legacy", "--deliver-chat", "-10077", "--deliver-topic", "12");
  assert.equal(upd.exitCode, 0, upd.stderr);
  const card2 = JSON.parse((await run("group", "show", "c-20261120-legacy")).stdout);
  assert.deepEqual(card2.deliver, { chat: "-10077", topic: "12" });
});

test("step 1 mycelium: case open saves delivery address, case deliver sends via bridge with caller thread, blocks duplicate, records refusal", async () => {
  const { chmodSync } = await import("node:fs");
  const { root, run } = await setup({
    conversations: {
      "group": { kind: "group", chatId: -100555, topicId: 7 },
      "group-task": { kind: "group", chatId: -100555, topicId: 7 },
      "owner-chat": { kind: "owner", chatId: 42, topicId: 0 },
    },
  });

  const opened = await run("group", "open", "--title", "Проверка доставки", "--by", "Иван", "--place", "группа «Тест», тема 7", "--message", "321", "--thread", "group-task");
  assert.equal(opened.exitCode, 0, opened.stderr);
  const id = opened.stdout.split("\n")[0].trim();
  const card = JSON.parse((await run("group", "show", id)).stdout);
  assert.deepEqual(card.deliver, { chat: "-100555", topic: "7", replyTo: "321" });
  assert.equal(card.delivered, null);

  const dmOpened = await run("group", "open", "--title", "Ответ в личку", "--deliver-person", "777", "--deliver-reply-to", "55");
  assert.equal(dmOpened.exitCode, 0, dmOpened.stderr);
  const dmId = dmOpened.stdout.split("\n")[0].trim();
  const dmCard = JSON.parse((await run("group", "show", dmId)).stdout);
  assert.deepEqual(dmCard.deliver, { person: "777", replyTo: "55" });

  const binDir = mkdtempSync(join(tmpdir(), "fake-bb-"));
  const logFile = join(binDir, "calls.jsonl");
  const modeFile = join(binDir, "mode.txt");
  writeFileSync(modeFile, "ok");
  const fakeBb = join(binDir, "bb");
  writeFileSync(fakeBb, `#!/usr/bin/env node
const fs = process.getBuiltinModule("node:fs"); // CJS or ESM: TMPDIR may lie inside a "type": "module" package
const mode = fs.readFileSync(${JSON.stringify(modeFile)}, "utf8").trim();
fs.appendFileSync(${JSON.stringify(logFile)}, JSON.stringify({ argv: process.argv.slice(2), thread: process.env.BB_THREAD_ID || null, project: process.env.BB_PROJECT_ID || null }) + "\\n");
if (mode === "ok") {
  process.stdout.write(JSON.stringify({ sent: true, messageId: 901 }));
  process.exit(0);
} else {
  process.stderr.write("send_refused: нет прав писать в этот чат");
  process.exit(1);
}
`);
  chmodSync(fakeBb, 0o755);

  const prevPath = process.env.PATH, prevCli = process.env.BB_CLI;
  process.env.PATH = `${binDir}:${prevPath}`;
  process.env.BB_CLI = fakeBb;
  try {
    const res = await run("group-task", "deliver", id, "--text", "Итог готов");
    assert.equal(res.exitCode, 0, res.stderr);
    assert.match(res.stdout, /msg 901/);

    const calls1 = readFileSync(logFile, "utf8").trim().split("\n").map(l => JSON.parse(l));
    assert.equal(calls1.length, 1);
    assert.deepEqual(calls1[0].argv, ["telegram-projects", "send", "--chat", "-100555", "--topic", "7", "--reply-to", "321", "--text", "Итог готов"]);
    assert.equal(calls1[0].thread, "group-task");

    const after = JSON.parse((await run("group", "show", id)).stdout);
    assert.equal(after.delivered.messageId, 901);
    assert.equal(after.delivered.byThread, "group-task");
    assert.ok(after.journal.some(j => j.includes("доставлено") && j.includes("msg 901")));

    const dup = await run("group-task", "deliver", id, "--text", "Повтор");
    assert.equal(dup.exitCode, 1);
    assert.match(dup.stderr, /already_delivered/);
    assert.equal(readFileSync(logFile, "utf8").trim().split("\n").length, 1);

    // «No answer yet» raised the case: the answer goes out once, when the card says that the wait is over, and only in the case's own chat.
    const file = join(root, "local", "cases", `${id}.md`), put = (k, v) => writeFileSync(file, readFileSync(file, "utf8").replace(new RegExp(`^${k}: .*$`, "m"), `${k}: ${JSON.stringify(v)}`));
    const kept = readFileSync(file, "utf8"), wait = { who: "Вера", what: "размер", back: "2026-12-01T10:00:00Z", since: "2026-11-30T10:00:00Z" }, at = new Date().toISOString();
    const try_ = async () => { const r = await run("group-task", "deliver", id, "--text", "Размер 6 метров"); if (r.exitCode) assert.match(r.stderr, /already_delivered/); return r; };
    put("waiting", wait); put("raised", null); let no = await try_(); assert.equal(no.exitCode, 1, "sent, not recorded: the turn broke"); assert.doesNotMatch(no.stderr, /--no-waiting/);
    put("raised", { message: "901", at }); no = await try_(); assert.equal(no.exitCode, 1, "the answer is not recorded"); assert.match(no.stderr, /ответа пока нет.*--no-waiting/); assert.doesNotMatch(no.stderr, /--force/);
    put("waiting", null); const target = JSON.parse(/^delivered: (.*)$/m.exec(readFileSync(file, "utf8"))[1]);
    put("delivered", { ...target, target: "чат -100777, ответ на #1" }); assert.equal((await try_()).exitCode, 1, "the same number in another chat");
    put("delivered", target); put("raised", { message: "900", at }); assert.equal((await try_()).exitCode, 1, "raised by another message");
    for (const extra of [{ message: "901" }, { message: "901", done: true }, { message: "700", last: "901", done: true }]) {
      writeFileSync(file, kept); put("waiting", null); put("raised", { at, ...extra }); put("delivered", { ...target, messageId: 901 });
      const went = await try_(); assert.equal(went.exitCode, 0, went.stderr);
      put("delivered", { ...JSON.parse(/^delivered: (.*)$/m.exec(readFileSync(file, "utf8"))[1]), messageId: 902 }); assert.equal((await try_()).exitCode, 1, "once");
    }
    writeFileSync(file, kept);

    writeFileSync(modeFile, "refuse");
    const refused = await run("group", "deliver", dmId, "--text", "Попытка");
    assert.equal(refused.exitCode, 1);
    assert.match(refused.stderr, /send_refused: нет прав писать в этот чат/);
    const dmAfter = JSON.parse((await run("group", "show", dmId)).stdout);
    assert.equal(dmAfter.delivered, null);
    assert.equal(dmAfter.state, "undelivered");
    assert.ok(dmAfter.journal.some(j => j.includes("доставка не прошла") && j.includes("send_refused")));
  } finally {
    process.env.PATH = prevPath;
    if (prevCli === undefined) delete process.env.BB_CLI; else process.env.BB_CLI = prevCli;
  }
});

test("review hardening: closed guard, uncertain/incomplete delivery, setCase target switch, text-file scope, checkCases undelivered", async () => {
  const { chmodSync } = await import("node:fs");
  const { root, run } = await setup({
    conversations: {
      "group": { kind: "group", chatId: -100555, topicId: 7 },
      "group-task": { kind: "group", chatId: -100555, topicId: 7 },
    },
  });

  // Opening with explicit --deliver-topic inherits group chat; explicit --deliver-person does NOT inherit group --message as replyTo.
  const tOpen = await run("group", "open", "--title", "Другая тема", "--deliver-topic", "99");
  assert.equal(tOpen.exitCode, 0, tOpen.stderr);
  const tId = tOpen.stdout.split("\n")[0].trim();
  const tCard = JSON.parse((await run("group", "show", tId)).stdout);
  assert.deepEqual(tCard.deliver, { chat: "-100555", topic: "99" });

  const pOpen = await run("group", "open", "--title", "Личка без чужого reply", "--message", "555", "--deliver-person", "777");
  assert.equal(pOpen.exitCode, 0, pOpen.stderr);
  const pId = pOpen.stdout.split("\n")[0].trim();
  const pCard = JSON.parse((await run("group", "show", pId)).stdout);
  assert.deepEqual(pCard.deliver, { person: "777" });

  // Switching deliver chat drops stale topic/replyTo from previous chat.
  await run("group", "set", tId, "--deliver-chat", "-100999");
  const tCard2 = JSON.parse((await run("group", "show", tId)).stdout);
  assert.deepEqual(tCard2.deliver, { chat: "-100999" });

  // Relative --text-file and --text-file outside project are rejected for non-coordinator thread.
  const relErr = await run("group", "deliver", tId, "--text-file", "relative.txt");
  assert.equal(relErr.exitCode, 2);
  const outsideErr = await run("group", "deliver", tId, "--text-file", "/etc/hosts");
  assert.equal(outsideErr.exitCode, 1);
  assert.match(outsideErr.stderr, /text_file_outside_project/);

  // send_outcome_unknown marks uncertain and blocks retry without --force; checkCases flags undelivered.
  const binDir = mkdtempSync(join(tmpdir(), "fake-bb-unc-"));
  const modeFile = join(binDir, "mode.txt");
  writeFileSync(modeFile, "unknown");
  const fakeBb = join(binDir, "bb");
  writeFileSync(fakeBb, `#!/usr/bin/env node
const fs = process.getBuiltinModule("node:fs"); // CJS or ESM: TMPDIR may lie inside a "type": "module" package
const mode = fs.readFileSync(${JSON.stringify(modeFile)}, "utf8").trim();
if (mode === "unknown") {
  process.stderr.write("send_outcome_unknown: Telegram не ответил");
  process.exit(1);
} else if (mode === "incomplete") {
  process.stdout.write(JSON.stringify({ sent: true, messageId: 777, note: "часть файлов не ушла" }));
  process.stderr.write("часть файлов не ушла");
  process.exit(1);
} else {
  process.stdout.write(JSON.stringify({ sent: true, messageId: 888 }));
  process.exit(0);
}
`);
  chmodSync(fakeBb, 0o755);
  const prevPath = process.env.PATH, prevCli = process.env.BB_CLI;
  process.env.PATH = `${binDir}:${prevPath}`;
  process.env.BB_CLI = fakeBb;
  try {
    const uRes = await run("group", "deliver", tId, "--text", "Итог");
    assert.equal(uRes.exitCode, 1);
    assert.match(uRes.stderr, /send_outcome_unknown/);
    const uRetry = await run("group", "deliver", tId, "--text", "Повтор");
    assert.equal(uRetry.exitCode, 1);
    assert.match(uRetry.stderr, /delivery_uncertain/);

    const chk = await run("group", "check", "--here");
    assert.match(chk.stdout, /исход отправки не подтверждён/);

    // Partial/incomplete send (sent:true + exitCode:1) also blocks retry without --force.
    writeFileSync(modeFile, "incomplete");
    const iRes = await run("group", "deliver", pId, "--text", "Частично");
    assert.equal(iRes.exitCode, 1);
    const iRetry = await run("group", "deliver", pId, "--text", "Повтор");
    assert.equal(iRetry.exitCode, 1);
    assert.match(iRetry.stderr, /delivery_uncertain/);

    // Closed case blocks deliver without --force.
    await run("group", "close", pId, "--result", "закрыто");
    const cRes = await run("group", "deliver", pId, "--text", "После закрытия");
    assert.equal(cRes.exitCode, 1);
    assert.match(cRes.stderr, /case_closed/);
  } finally {
    process.env.PATH = prevPath;
    if (prevCli === undefined) delete process.env.BB_CLI; else process.env.BB_CLI = prevCli;
  }
});

test("review hardening: concurrent case deliver calls are serialized by atomic lease (no double send)", async () => {
  const { chmodSync } = await import("node:fs");
  const { run } = await setup({
    conversations: { "group": { kind: "group", chatId: -100555, topicId: 7 } },
  });
  const opened = await run("group", "open", "--title", "Параллельная доставка");
  const id = opened.stdout.split("\n")[0].trim();

  const binDir = mkdtempSync(join(tmpdir(), "fake-bb-race-"));
  const logFile = join(binDir, "calls.jsonl");
  const fakeBb = join(binDir, "bb");
  writeFileSync(fakeBb, `#!/usr/bin/env node
const fs = process.getBuiltinModule("node:fs"); // CJS or ESM: TMPDIR may lie inside a "type": "module" package
setTimeout(() => {
  fs.appendFileSync(${JSON.stringify(logFile)}, "sent\\n");
  process.stdout.write(JSON.stringify({ sent: true, messageId: 404 }));
  process.exit(0);
}, 150);
`);
  chmodSync(fakeBb, 0o755);

  const prevCli = process.env.BB_CLI;
  process.env.BB_CLI = fakeBb;
  try {
    const [r1, r2] = await Promise.all([
      run("group", "deliver", id, "--text", "Ответ 1"),
      run("group", "deliver", id, "--text", "Ответ 2"),
    ]);
    const ok = [r1, r2].filter(r => r.exitCode === 0);
    const blocked = [r1, r2].filter(r => r.exitCode !== 0);
    assert.equal(ok.length, 1);
    assert.equal(blocked.length, 1);
    assert.match(blocked[0].stderr, /delivery_in_progress/);
    assert.equal(readFileSync(logFile, "utf8").trim().split("\n").length, 1);
  } finally {
    if (prevCli === undefined) delete process.env.BB_CLI; else process.env.BB_CLI = prevCli;
  }
});

test("a daily result goes out once per term of the case's schedule, without --force", async () => {
  const binDir = mkdtempSync(join(tmpdir(), "fake-bb-")), log = join(binDir, "calls"), mode = join(binDir, "mode");
  writeFileSync(mode, "ok"); writeFileSync(log, "");
  writeFileSync(join(binDir, "bb"), `#!/usr/bin/env node
const fs = process.getBuiltinModule("node:fs");
fs.appendFileSync(${JSON.stringify(log)}, process.argv.at(-1) + "\\n");
if (fs.readFileSync(${JSON.stringify(mode)}, "utf8") === "ok") process.stdout.write(JSON.stringify({ sent: true, messageId: 253 }));
else { process.stderr.write("send_outcome_unknown"); process.exit(1); }
`, { mode: 0o755 });
  const sentTexts = () => readFileSync(log, "utf8").trim().split("\n").filter(Boolean);
  const prevPath = process.env.PATH, prevCli = process.env.BB_CLI;
  process.env.PATH = `${binDir}:${prevPath}`; process.env.BB_CLI = join(binDir, "bb");
  try {
    const chat = { kind: "group", chatId: -100555, topicId: 7 }, conversations = { group: chat, "group-task": chat }, DAY = 86_400_000, term = Math.floor(Date.now() / 60_000 - 5) * 60_000;
    const daily = { id: "auto_daily", name: "Просрочки", enabled: true, nextRunAt: term + DAY, trigger: { triggerType: "schedule" } };
    const ran = (scheduledFor, more = {}) => ({ status: "succeeded", trigger: "schedule", threadId: "group", scheduledFor, startedAt: scheduledFor + 5000, ...more });
    let h = await setup({ conversations }); h.state.made = [daily];
    const id = (await h.run("group", "open", "--title", "Просрочки", "--message", "5", "--schedule", "auto_daily")).stdout.split("\n")[0].trim();
    const card = async () => JSON.parse((await h.run("group", "show", id)).stdout);
    assert.deepEqual((await card()).schedules, ["auto_daily"]);
    const deliver = text => h.run("group", "deliver", id, "--text", text);
    // Yesterday's report went out a minute after its term.
    h.state.runs = { auto_daily: [ran(term - DAY)] };
    assert.equal((await deliver("вчера")).exitCode, 0);
    const file = join(h.root, "local", "cases", `${id}.md`), yesterday = new Date(term - DAY + 60_000).toISOString();
    const backdate = (to = yesterday) => writeFileSync(file, readFileSync(file, "utf8").replace(/("(?:at|started)":\s*")[^"]+/g, `$1${to}`));
    backdate(); assert.equal((await card()).delivered.at, yesterday);

    // The next day before the term; a run by hand, a skipped one, a run in another thread: still yesterday's result.
    for (const more of [[], [ran(term, { trigger: "manual" })], [ran(term, { status: "skipped" })], [ran(term, { threadId: "plain" })]]) {
      h.state.runs = { auto_daily: [...more, ran(term - DAY)] };
      const again = await deliver("ещё раз"); assert.equal(again.exitCode, 1); assert.match(again.stderr, /already_delivered/);
      assert.doesNotMatch(again.stderr, /--force/, "the refusal does not teach to go around it");
      assert.match(again.stderr, /следующего срока/);
    }
    // BB does not tell the runs: refused, and said why.
    h.state.runs = { auto_daily: [ran(term), ran(term - DAY)] }; h.state.broken = "сбой"; const list = h.state.made;
    const unknown = await deliver("сегодня"); assert.equal(unknown.exitCode, 1); assert.match(unknown.stderr, /узнать не удалось \(сбой\).*через минуту/);
    h.state.broken = null; h.state.made = list;

    // Today's term: a new report. The same turn repeated, also after a restart of everything, is refused.
    h.state.runs = { auto_daily: [ran(term, { status: "running" }), ran(term - DAY)] };
    const today = await deliver("сегодня"); assert.equal(today.exitCode, 0, today.stderr);
    assert.match((await deliver("сегодня")).stderr, /already_delivered/);
    const runs = h.state.runs; h = await setup({ conversations, root: h.root }); h.state.made = [daily]; h.state.runs = runs;
    assert.match((await deliver("сегодня")).stderr, /already_delivered/);
    assert.deepEqual(sentTexts(), ["вчера", "сегодня"]);

    // The turn broke after the sending: BB's quick repeat is the same term.
    h.state.runs.auto_daily = [ran(Date.now() + 30_123, { status: "running" }), ran(term, { status: "failed" }), ran(term - DAY)];
    assert.match((await deliver("сегодня")).stderr, /already_delivered/);
    // Twice a day: the second term of the same day is a new one; a working subthread delivers it as well.
    h.state.runs.auto_daily = [ran(term), ran(term - 8 * 3_600_000)]; backdate(new Date(term - 8 * 3_600_000 + 60_000).toISOString());
    await h.run("group", "set", id, "--waiting-who", "Пётр", "--waiting-what", "ответ", "--waiting-back", "2099-01-01");
    assert.equal((await h.run("group-task", "deliver", id, "--text", "вечер")).exitCode, 0);
    assert.equal((await card()).state, "waiting", "delivering does not end the waiting");
    await h.run("group", "set", id, "--no-waiting"); h.state.runs = runs;

    // Every half an hour: the run due at :30 waited for the one of :00, whose report went out at :31. It has its own report.
    const due = term - 10 * 60_000; h.state.runs = { auto_daily: [ran(due, { startedAt: due + 120_000 }), ran(due - 30 * 60_000)] };
    backdate(new Date(due + 60_000).toISOString()); assert.equal((await deliver("полчаса")).exitCode, 0);
    // The term's run failed before BB noted its thread, the quick repeat delivers: this is today's report.
    h.state.made = [{ ...daily, execution: { targetThreadId: "group" } }]; backdate();
    h.state.runs = { auto_daily: [ran(term + 30_123), ran(term, { status: "failed", threadId: null }), ran(term - DAY)] };
    assert.equal((await deliver("после сбоя")).exitCode, 0); assert.match((await deliver("после сбоя")).stderr, /already_delivered/);
    h.state.made = [daily]; h.state.runs = runs;

    // Unclear whether it arrived: not repeated in its term, the next term goes out and says to look.
    backdate(); writeFileSync(mode, "unknown");
    assert.equal((await deliver("неясно")).exitCode, 1);
    assert.match((await deliver("неясно")).stderr, /delivery_uncertain/);
    backdate(); writeFileSync(mode, "ok");
    const next = await deliver("новый срок"); assert.equal(next.exitCode, 0, next.stderr); assert.match(next.stdout, /не подтверждена/);
    assert.equal((await card()).state, "open");
    // A long task: its statuses run in a small thread of their own, a one-off step in the conversation. Neither opens the result again.
    const at = Math.floor(Date.now() / 60_000 + 1) * 60_000;
    h.state.made = [{ ...daily, id: "auto_status" }, { ...daily, id: "auto_step", trigger: { triggerType: "once" } }];
    await h.run("group", "set", id, "--schedule", "auto_status", "--schedule", "auto_step");
    h.state.runs = { auto_status: [ran(at, { threadId: "group-task" })], auto_step: [ran(at)] };
    assert.match((await deliver("итог ещё раз")).stderr, /already_delivered/);
    assert.deepEqual(sentTexts(), ["вчера", "сегодня", "вечер", "полчаса", "после сбоя", "неясно", "новый срок"]);
  } finally {
    process.env.PATH = prevPath;
    if (prevCli === undefined) delete process.env.BB_CLI; else process.env.BB_CLI = prevCli;
  }
});

test("С151 in the command: the card keeps the count and the journal, the refusal says what to do", async () => {
  const binding = { projectId: "proj", threadId: "owner-chat", overdueWaits: true };
  const { run, root } = await setup({ binding });
  const id = (await run("task-1", "open", "--title", "Доступ", "--by", "Анна")).stdout.split("\n")[0];
  assert.equal((await run("task-1", "set", id, "--waiting-who", "Вера", "--waiting-what", "доступ", "--waiting-back", "2026-01-12T10:00:00Z")).exitCode, 0);
  const no = await run("task-1", "set", id, "--note", "нового нет");
  assert.equal(no.exitCode, 1);
  assert.match(no.stderr, /запись без действия не принята/);
  // The bookkeeping of the same call is kept, only the words are not.
  const part = await run("task-1", "set", id, "--promise", "итог в пятницу", "--note", "нового нет");
  assert.equal(part.exitCode, 0);
  assert.match(part.stdout, /слова — нет\. .*запись без действия не принята/s);
  assert.match(readFileSync(join(root, "local", "cases", `${id}.md`), "utf8"), /итог в пятницу/);
  assert.doesNotMatch(readFileSync(join(root, "local", "cases", `${id}.md`), "utf8"), /нового нет/);
  assert.match((await run("task-1", "check")).stdout, /Поручил Анна — 1:\n- .*напоминали 0 из 3/);
  assert.equal((await run("task-1", "set", id, "--reminded", "41", "--waiting-back", "2099-01-01T10:00:00Z", "--note", "спросил в личке")).exitCode, 0);
  const card = readFileSync(join(root, "local", "cases", `${id}.md`), "utf8");
  assert.match(card, /reminded: \{"count":1,"message":"41"/);
  assert.match(card, /напоминание 1 из 3, сообщение 41, новый срок 2099-01-01T10:00:00Z\. спросил в личке/);
  assert.doesNotMatch((await run("task-1", "check")).stdout, /Срок ожидания прошёл/);
  assert.match((await run("task-1", "set", id, "--waiting-back", "завтра")).stderr, /--waiting-back — дата/);
  binding.overdueWaits = false;   // an installation that has not been switched on: as before
  assert.equal((await run("task-1", "set", id, "--waiting-back", "2026-01-12")).exitCode, 0);
  assert.equal((await run("task-1", "set", id, "--note", "нового нет")).exitCode, 0);
  assert.match((await run("task-1", "check")).stdout, /срок ожидания 2026-01-12 прошёл — напомни или реши/);
  const list = (await run("task-1", "check", "--waits")).stdout;
  assert.match(list, /список для координатора/);
  assert.doesNotMatch(list, /напомни или реши/);
});

test("С151 in the command: the working subthread's progress note is taken, the conversation's «nothing new» is not", async () => {
  const { run, root, state } = await setup({ binding: { projectId: "proj", threadId: "owner-chat", overdueWaits: true } });
  const id = (await run("owner-chat", "open", "--title", "Отчёт", "--by", "Анна", "--thread", "task-1")).stdout.split("\n")[0];
  assert.equal((await run("owner-chat", "set", id, "--thread", "task-1", "--waiting-who", "Вера", "--waiting-back", "2026-01-12")).exitCode, 0);
  assert.equal((await run("owner-chat", "set", id, "--note", "нового нет")).exitCode, 1);
  state.author = { conversation: false, people: [], owner: false };
  const step = await run("task-1", "set", id, "--next", "раздел 2", "--note", "раздел 1 готов");
  assert.equal(step.exitCode, 0, step.stderr);
  assert.match(readFileSync(join(root, "local", "cases", `${id}.md`), "utf8"), /раздел 1 готов/);
});

test("a key nobody reads is named and nothing is written: it used to be dropped with its value", async () => {
  const t = await setup();
  const id = (await t.run("group", "open", "--title", "Лампы", "--next", "спросить Марка")).stdout.match(/c-[\w-]+/)[0], before = cardOf(t.root, id);
  const res = await t.run("group", "set", id, "--next", "ждать", "--waiting-until", "2027-01-01T10:00:00Z");
  assert.equal(res.exitCode, 2);
  assert.match(res.stderr, /^Нет такого ключа: --waiting-until\. Ничего не записано\./);
  assert.equal(cardOf(t.root, id), before);
  assert.equal((await t.run("group", "set", id, "--note", "--waiting-until тут слова")).exitCode, 0, "a value may look like a key");
  assert.equal((await t.run("group", "list", "--here", "--json")).exitCode, 0, "a reading command is answered as before");
});
