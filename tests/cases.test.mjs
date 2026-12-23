import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, mkdirSync, readFileSync, existsSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import plugin from "../dist/server.js";

// An installation folder and a BB with: the owner's private chat (bound to topic 0), a group topic conversation, and
// subthreads of both. Schedules: the case's own one is on until removed.
async function setup({ conversations = null, binding = { projectId: "proj", threadId: "owner-chat" }, pluginDir = null } = {}) {
  const root = mkdtempSync(join(tmpdir(), "cases-"));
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
  const state = { owner: "owner-chat", live: new Set(["auto_a"]), made: [] };
  const sent = [], minute = [];
  let command, contributed;
  await plugin({
    settings: { define: () => ({ get: async () => binding, onChange() {} }) },
    agents: { configure() {}, registerTool() {}, contributeInstructions: p => { contributed = p; } },
    storage: { database: () => ({ exec() {}, prepare: () => ({ all: () => pluginDir ? [{ name: "main", file: join(pluginDir, "data.db") }] : [], get() {}, run() {} }) }), kv: { get: async () => undefined, set: async () => {} } },
    cli: { register: c => { command = c; } },
    rpc: { register() {} },
    background: { schedule: (name, cron, fn) => { if (name === "guest-schedule-alerts") minute.push(fn); }, service() {} },
    experimental_aiServices: { register: () => ({ dispose() {} }) },
    sdk: {
      projects: { list: async () => [{ id: "proj", sources: [{ path: root, isDefault: true }] },
                                     { id: "group-proj", sources: [{ path: mkdtempSync(join(tmpdir(), "group-")), isDefault: true }] }],
                  get: async () => ({ sources: [{ path: root }] }) },
      threads: { get: async ({ threadId }) => threads[threadId], list: async () => [], send: async a => { sent.push(a); return {}; } },
      plugins: {
        getSettings: async () => ({ values: { installKind: "assistant" } }),
        callRpc: async ({ pluginId, method, input, outputSchema }) => {
          if (pluginId === "telegram-projects" && method === "status")
            return outputSchema.parse({ chatBindings: [{ topicId: 0, threadId: state.owner }] });
          if (pluginId === "automations") return outputSchema.parse(state.made.length ? state.made : [...state.live].map(id => ({ id, enabled: true })));
          if (pluginId === "telegram-projects" && method === "conversationOf" && conversations)
            return outputSchema.parse(conversations[input.threadId] ?? null);
          throw Error("plugin_not_found");
        },
      },
    },
  });
  await new Promise(r => setTimeout(r, 20));
  const run = async (threadId, ...argv) => command.run(["case", ...argv], { threadId, projectId: threadId.startsWith("moved") ? "group-proj" : "proj" });
  const terminal = async (...argv) => command.run(["case", ...argv], {});
  const tick = async () => { for (const fn of minute) await fn(); };
  return { root, run, terminal, state, sent, tick, hint: threadId => contributed({ threadId, projectId: "proj" }) };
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
  assert.match(closed.stdout, /bb automation delete auto_a/);
  assert.match(closed.stdout, /bb thread-cleanup task task-1 closed/);
  assert.equal((await run("task-1", "list")).stdout, "Открытых дел нет.");
  assert.match((await run("task-1", "list", "--closed")).stdout, /closed \| Отчёт/);
  assert.match((await run("task-1", "set", id, "--state", "closed")).stderr, /case close/);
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
  writeFileSync(join(early, "index.md"), "c-20261220-svodka | open | личка владельца | Владелец | Сводка обещаний\n");
  const { root, run, terminal } = await setup({ pluginDir });
  const later = join(root, "local", "cases");
  mkdirSync(later, { recursive: true });
  writeFileSync(join(later, "c-20261221-napomnit.md"), 'id: c-20261221-napomnit\ntitle: "Напомнить Борису"\nstate: open\n');
  writeFileSync(join(later, "index.md"), "c-20261221-napomnit | open | группа | Борис | Напомнить Борису\n");
  const id = (await run("task-1", "open", "--title", "Новое дело")).stdout.split("\n")[0];
  assert.ok(existsSync(join(early, `${id}.md`)), "a new case goes to the plugin's folder");
  assert.ok(existsSync(join(early, "c-20261221-napomnit.md")), "the later case was moved there");
  const list = (await terminal("list")).stdout;
  for (const title of ["Сводка обещаний", "Напомнить Борису", "Новое дело"]) assert.match(list, new RegExp(title));
});

test("a schedule made from a Telegram chat becomes a case by itself; the agent is told its id", async () => {
  const { run, terminal, state, sent, tick } = await setup();
  const now = Date.now();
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

test("С147: a result handed to the bridge is not a failure; its outcome is read before a new send", async () => {
  const { chmodSync } = await import("node:fs");
  const { run } = await setup({ conversations: { "group": { kind: "group", chatId: -100555, topicId: 7 } } });
  const binDir = mkdtempSync(join(tmpdir(), "fake-bb-hand-"));
  const logFile = join(binDir, "calls.jsonl"), stateFile = join(binDir, "state.json"), fakeBb = join(binDir, "bb");
  writeFileSync(fakeBb, `#!/usr/bin/env node
const fs = process.getBuiltinModule("node:fs"); // CJS or ESM: TMPDIR may lie inside a "type": "module" package
const argv = process.argv.slice(2);
fs.appendFileSync(${JSON.stringify(logFile)}, JSON.stringify(argv) + "\\n");
const answer = JSON.parse(fs.readFileSync(${JSON.stringify(stateFile)}, "utf8"));
if (argv[1] === "send") {
  process.stdout.write(JSON.stringify(answer.sent ? { sent: true, messageId: 5 }
    : { sent: false, code: "schedule_result_by_bridge", automationId: "auto_1", run: "turn_1" }));
  process.exit(answer.sent ? 0 : 1);
}
if (answer.broken) { process.stderr.write("usage: bind-schedule"); process.exit(2); }
process.stdout.write(JSON.stringify({ automationId: "auto_1", placed: true, places: [], runs: answer.runs }));
`);
  chmodSync(fakeBb, 0o755);
  const bridge = answer => writeFileSync(stateFile, JSON.stringify(answer));
  const runs = (state, ...places) => ({ runs: [{ run: "turn_2", state: "running", places: [] },
    { run: "turn_1", at: "2026-01-02T10:00:00.000Z", state, text: "Итог готов", places }] });
  const calls = () => readFileSync(logFile, "utf8").trim().split("\n").map(l => JSON.parse(l));
  const sends = () => calls().filter(a => a[1] === "send").length;
  const show = async id => JSON.parse((await run("group", "show", id)).stdout);
  const handed = async title => {
    const id = (await run("group", "open", "--title", title)).stdout.split("\n")[0].trim();
    bridge({ runs: [] });
    const res = await run("group", "deliver", id, "--text", "Итог готов", "--file", "/tmp/a.pdf");
    assert.equal(res.exitCode, 0, res.stderr);
    assert.match(res.stdout, /Ещё не отправлено.*доставит мост.*последним сообщением.*ссылкой/);
    return id;
  };
  const prevCli = process.env.BB_CLI;
  process.env.BB_CLI = fakeBb;
  try {
    // Still with the bridge: neither delivered nor failed, no second send, no closing.
    const a = await handed("Ушло");
    bridge(runs("running"));
    let card = await show(a);
    assert.equal(card.state, "open");
    assert.equal(card.delivered, null);
    assert.equal(card.handed.run, "turn_1");
    assert.match(card.delivery, /ещё не отправлен/);
    const before = sends();
    const again = await run("group", "deliver", a, "--text", "Повтор");
    assert.equal(again.exitCode, 1);
    assert.match(again.stderr, /delivery_by_bridge/);
    assert.equal(sends(), before);
    const early = await run("group", "close", a, "--result", "отдал");
    assert.equal(early.exitCode, 1);
    assert.match(early.stderr, /закрой следующим ходом/);
    assert.deepEqual(calls().at(-1), ["telegram-projects", "bind-schedule", "--automation", "auto_1", "--show", "--run", "turn_1"]);

    // The bridge cannot say (an older bridge): still no second send.
    bridge({ broken: true });
    assert.match((await run("group", "deliver", a, "--text", "Повтор")).stderr, /узнать не удалось/);
    assert.equal(sends(), before);

    // Delivered: the receipt is the bridge's; a repeat is refused as for any delivered result; closing works.
    bridge(runs("delivered", { place: "тема", state: "delivered", messageIds: [31, 32], at: "2026-01-02T10:01:00.000Z" }));
    card = await show(a);
    assert.equal(card.handed, null);
    assert.equal(card.delivered.messageId, 31);
    assert.equal(card.delivered.at, "2026-01-02T10:01:00.000Z");
    assert.match((await run("group", "deliver", a, "--text", "Повтор")).stderr, /already_delivered/);
    assert.equal((await run("group", "close", a, "--result", "отдал")).exitCode, 0);

    // Not delivered: the card says so, and a new send is allowed.
    for (const state of ["failed", "no_right", "no_place", "self_send", "silent"]) {
      const id = await handed(`Не ушло ${state}`);
      bridge(runs(state, { place: "тема", state, messageIds: [], reason: "нет права писать" }));
      card = await show(id);
      assert.equal(card.state, "undelivered", state);
      assert.equal(card.delivered, null);
      assert.match(card.journal.at(-1), state === "silent" ? /без итога/ : /нет права писать/);
      bridge({ sent: true });
      assert.equal((await run("group", "deliver", id, "--text", "Итог готов")).exitCode, 0, state);
    }

    // Unknown, partly delivered, or a run the bridge no longer remembers: it may have arrived — no blind repeat.
    for (const answer of [runs("unknown", { place: "тема", state: "unknown" }), { runs: [] },
      runs("failed", { place: "тема", state: "delivered", messageIds: [1] }, { place: "личка", state: "failed", reason: "закрыта" })]) {
      const id = await handed("Неизвестно");
      bridge(answer);
      assert.match((await run("group", "check", "--here")).stdout, /исход отправки не подтверждён/);
      assert.match((await run("group", "deliver", id, "--text", "Повтор")).stderr, /delivery_uncertain/);
      assert.equal((await run("group", "close", id, "--result", "проверил чат")).exitCode, 0);
    }

    // A failure found while closing is told before the case is closed.
    const last = await handed("Закрывают сразу");
    bridge(runs("failed", { place: "тема", state: "failed", reason: "чат удалён" }));
    const closing = await run("group", "close", last, "--result", "отдал");
    assert.equal(closing.exitCode, 1);
    assert.match(closing.stderr, /чат удалён/);
    assert.equal((await show(last)).state, "undelivered");
  } finally {
    if (prevCli === undefined) delete process.env.BB_CLI; else process.env.BB_CLI = prevCli;
  }
});
