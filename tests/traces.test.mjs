import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { existsSync, mkdtempSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import plugin from "../dist/server.js";

// Mycelium step 1: traces and «не вижу ≠ нет» (error 47). Invented names and numbers only.
// An employee folder inside an organization copy: the owner's chat (7), a private chat with a person of the
// organization (21), a person outside it (99), the employee's connected group (-1001) and a group it is not connected to
// (-1002). Each conversation is a BB thread; the case subthread «task» belongs to the owner's conversation.
const OWNER = 7, PERSON = 21, STRANGER = 99, TEAM = -1001, FOREIGN = -1002, TEAM2 = -1003;
const calls = [];   // the bridge calls a silent bridge received (hang "all")

async function setup({ organization = true, binding = { projectId: "proj", threadId: "owner" }, pluginDir = null,
  spaces = "", catalog = null, secondEmployee = false, automations = null, members = null, archive = {}, hang: hangAs = false, bots = "", rights = null, data = {}, terms = null } = {}) {
  // hang: false, true (the archive is silent), "all" (the whole bridge is silent) — or a function giving one of them now.
  const hanging = () => typeof hangAs === "function" ? hangAs() : hangAs;
  const base = mkdtempSync(join(tmpdir(), "traces-"));
  let root = base;
  if (organization) {
    writeFileSync(join(base, "organization.yml"), `name: Тестовая\nemployees:\n  - bot1\n  - bot2\npeople:\n  Вера:\n    telegram: ${PERSON}\n${spaces}`);
    root = join(base, "employees", "bot1");
    mkdirSync(root, { recursive: true });
    writeFileSync(join(root, "employee.yml"), `kind: employee\ngroups: [${TEAM}, ${TEAM2}]\n`);
    writeFileSync(join(root, "AGENTS.md"), "# bot1\n");
    if (secondEmployee) {
      mkdirSync(join(base, "employees", "bot2"), { recursive: true });
      writeFileSync(join(base, "employees", "bot2", "employee.yml"), "kind: employee\ngroups: []\n");
    }
  }
  const threads = {
    owner: { id: "owner", title: "Владелец", parentThreadId: null },
    task: { id: "task", title: "⏳ отчёт", parentThreadId: "owner" },
    person: { id: "person", title: "личка «Вера»", parentThreadId: null },
    stranger: { id: "stranger", title: "личка «Гость»", parentThreadId: null },
    team: { id: "team", title: "Работа — группа «Команда»", parentThreadId: null },
    team2: { id: "team2", title: "Работа — группа «Вторая»", parentThreadId: null },
    foreign: { id: "foreign", title: "Чужая — группа «Склад»", parentThreadId: null },
  };
  const conversations = {
    owner: { kind: "owner", chatId: OWNER, topicId: 0 }, task: { kind: "owner", chatId: OWNER, topicId: 0 },
    person: { kind: "person", chatId: PERSON }, stranger: { kind: "person", chatId: STRANGER },
    team: { kind: "group", chatId: TEAM, topicId: 3 }, team2: { kind: "group", chatId: TEAM2, topicId: 0 }, foreign: { kind: "group", chatId: FOREIGN, topicId: 0 },
  };
  let command, contributed;
  const jobs = {}, kv = new Map();
  await plugin({
    settings: { define: () => ({ get: async () => binding, onChange() {} }) },
    agents: { configure() {}, registerTool() {}, contributeInstructions: p => { contributed = p; } },
    storage: { kv: { get: async k => kv.get(k), set: async (k, v) => { kv.set(k, v); } }, database: () => ({ exec() {}, prepare: () => ({ all: () => pluginDir ? [{ name: "main", file: join(pluginDir, "data.db") }] : [], get() {}, run() {} }) }) },
    cli: { register: c => { command = c; } },
    rpc: { register() {} }, log: { info() {}, warn() {} },
    background: { schedule: (name, _cron, fn) => { jobs[name] = fn; }, service() {} },
    experimental_aiServices: { register: () => ({ dispose() {} }) },
    sdk: {
      projects: { list: async () => [{ id: "proj", name: "bot1", sources: [{ path: root, isDefault: true }] },
          ...(secondEmployee ? [{ id: "proj2", name: "bot2", sources: [{ path: join(base, "employees", "bot2"), isDefault: true }] }] : [])],
        get: async ({ projectId }) => projectId === "proj" ? { name: "bot1", sources: [{ path: root }] } : { name: "bot2", sources: [{ path: join(base, "employees", "bot2") }] } },
      threads: { get: async ({ threadId }) => threads[threadId], list: async q => q?.threadIds ? [{ id: "owner", projectId: "proj" }] : [], send: async () => ({}) },
      plugins: {
        getSettings: async () => hanging() === "all" ? new Promise(() => {}) : ({ values: { installKind: "employee", ...(bots ? { agentBots: bots } : {}) } }),
        callRpc: async ({ pluginId, method, input, outputSchema }) => {
          // hang "all": the bridge answers nothing at all, the conversation's own lookup included.
          if (hanging() === "all" && pluginId === "telegram-projects") { calls.push(method); return new Promise(() => {}); }
          // The bridge's list of people with rights (Telegram ids and names).
          if (pluginId === "telegram-projects" && method === "rightsAccess" && rights) return outputSchema.parse(rights);
          // «Доступ к данным в этом чате», as the bridge keeps it: chat → internal | insiders | chat (С136).
          if (pluginId === "telegram-projects" && method === "rightsGroup") {
            if (data[input.chatId] === "broken") throw Error("bridge_error");
            return outputSchema.parse(data[input.chatId] ? { version: 1, data: data[input.chatId] } : null);
          }
          if (pluginId === "telegram-projects" && method === "scheduleTerms" && terms) return outputSchema.parse(terms);
          if (pluginId === "automations") return outputSchema.parse(automations && method === "automations_list" && input?.projectId === "proj" ? automations : [{ id: "auto_a", enabled: true }]);
          if (pluginId === "telegram-projects" && method === "placeMessage") return outputSchema.parse({ from: "bot" });
          if (pluginId === "telegram-projects" && method === "turnPeople") return { conversation: true, people: [], owner: false };
          if (pluginId === "telegram-projects" && method === "conversationOf") return outputSchema.parse(conversations[input.threadId] ?? null);
          if (pluginId === "tool-catalog" && method === "registry" && catalog) return outputSchema.parse({ sources: catalog });
          // The bridge's archive, read as a conversation reads it: one list of messages per chat, all its topics together
          // (archive: chat → messages with topic); a group only for its member (members: chat → ids). hang: never answers.
          if (pluginId === "telegram-projects" && method === "searchArchive" && (members || Object.keys(archive).length || hanging())) {
            if (hanging()) return new Promise(() => {});
            const conv = conversations[input.threadId];
            const msgs = archive[conv?.chatId] ?? [];
            if (input.message) {
              // A message of this chat, with its chat and topic, as the bridge gives it.
              const m = msgs.find(x => x.message === input.message.message);
              return outputSchema.parse({ json: JSON.stringify(m ? { chat: conv.chatId, topic: 0, ...m } : { message: input.message.message, unavailable: true }) });
            }
            if (input.chat !== undefined) {
              const readable = conv?.kind === "person" && (members?.[input.chat] ?? []).includes(conv.chatId);
              return outputSchema.parse({ json: JSON.stringify({ messages: [], coverage: { complete: readable, searched: { groups: readable ? 1 : 0, privates: 0 } } }) });
            }
            return outputSchema.parse({ json: JSON.stringify({ messages: msgs.slice(-(input.last ?? 20)), coverage: { complete: true } }) });
          }
          throw Error("plugin_not_found");
        },
      },
    },
  });
  await new Promise(r => setTimeout(r, 20));
  const as = (word) => async (threadId, ...argv) => command.run([word, ...argv, ...(argv[0] === "close" && !argv.includes("--text") ? ["--message", "900"] : [])], { threadId, projectId: "proj" });   // С181: the result has gone out
  return { root, jobs, kase: as("case"), trace: as("trace"), command, rules: () => contributed({ threadId: "owner", projectId: "proj" }) };
}

const lines = root => readdirSync(join(root, "local", "traces")).flatMap(f =>
  readFileSync(join(root, "local", "traces", f), "utf8").split("\n").filter(Boolean).map(l => JSON.parse(l)));

test("case events leave traces by code: opened, answer received, delivered is skipped without a send, closed", async () => {
  const { root, kase } = await setup();
  const opened = await kase("task", "open", "--title", "Сверить отчёт", "--by", "Вера", "--space", "TST-16", "--thread", "task");
  assert.equal(opened.exitCode, 0, opened.stderr);
  const id = opened.stdout.split("\n")[0];
  await kase("task", "set", id, "--waiting-who", "Вера", "--waiting-back", "2030-01-01T10:00:00Z");
  await kase("task", "set", id, "--no-waiting");
  await kase("task", "set", id, "--schedule", "auto_a");          // not a change of the picture: no trace
  await kase("task", "close", id, "--result", "отчёт сверен");
  const t = lines(root);
  assert.deepEqual(t.map(x => x.kind), ["opened", "state", "answer", "closed"]);
  assert.deepEqual(t.map(x => x.state), ["open", "waiting", "open", "done"]);
  for (const x of t) {
    assert.equal(x.case, id);
    assert.equal(x.space, "TST-16");
    assert.deepEqual(x.place, { key: `tg:${OWNER}:0`, kind: "owner" });
    assert.ok(x.id && x.at && x.what);
  }
});

test("error 47: the case waits in the owner's chat, the result comes in a private chat — the check says done", async () => {
  const { root, kase, trace } = await setup();
  const id = (await kase("task", "open", "--title", "Уточнить провайдера", "--by", "Вера", "--space", "TST-16",
    "--waiting-who", "Вера", "--thread", "task")).stdout.split("\n")[0];
  await kase("task", "set", id, "--waiting-who", "Вера");
  // The private chat cannot read the owner's case …
  assert.match((await kase("person", "show", id)).stderr, /no case .* in this chat/);
  // … but leaves a trace; the same tracker link ties it to the case, which gets a line without the text.
  const added = await trace("person", "add", "--what", "Вера прислала реквизиты Банка-Тест, задача закрыта", "--space", "TST-16", "--done");
  assert.equal(added.exitCode, 0, added.stderr);
  assert.match(added.stdout, new RegExp(`Дело ${id} \\(найдено само, по задаче\\): отмечено в журнале, состояние done_unverified`));
  // The scheduled check (the case subthread) sees it is done.
  const show = JSON.parse((await kase("task", "show", id)).stdout);
  assert.equal(show.state, "done_unverified");
  assert.match(show.journal.at(-1), /итог получен в личке, состояние: сделано/);
  assert.ok(!show.journal.join(" ").includes("Банка-Тест"), "the other chat's case gets no text of the result");
  assert.ok(show.traces.some(l => /сделано/.test(l) && /Банка-Тест/.test(l) && new RegExp(`tg:${PERSON}:0`).test(l)),
    "the owner's conversation sees the result in full, with the place");
  assert.match((await kase("task", "check")).stdout, /есть итог .* проверь и закрой/);
  // In a work group: an agent's trace names no tracker, the group has no case with this link — the same answer as
  // for a task nobody touched (review 2, item 1).
  const none = (await trace("team", "find", "--space", "TST-99")).stdout;
  assert.equal((await trace("team", "find", "--space", "TST-16")).stdout, none);
  // With its own case on the link: «сделано» without the private chat — no text, no who, no id, no title, no link.
  const own = (await kase("team", "open", "--title", "Своё дело группы", "--space", "TST-16")).stdout.split("\n")[0];
  const inGroup = await trace("team", "find", "--space", "TST-16");
  assert.match(inGroup.stdout, /^\d{4}-\d\d-\d\d \d\d:\d\d · сделано — есть в личке, здесь закрыто; здесь можно ответить: «сделано, итог получен лично [^»]+; содержание здесь не пересказываю»\. Нет доступа к трекеру или к тому разговору — не повод говорить «не подтверждено»; закрывать дело словами «итога не вижу» нельзя\. Что именно решили, отсюда не видно: не додумывай, спроси .*$/m);
  for (const secret of ["Банка-Тест", "Вера", `tg:${PERSON}:`, id, "Уточнить", "провайдер"]) assert.ok(!inGroup.stdout.includes(secret), secret);
  const groupShow = JSON.parse((await kase("team", "show", own)).stdout);
  assert.ok(groupShow.traces.some(l => /есть в личке, здесь закрыто/.test(l)));
  assert.ok(!JSON.stringify(groupShow.traces).includes(id));
  assert.doesNotMatch((await trace("team", "find")).stdout, /здесь закрыто/);
});

test("boundaries: a group outside the employee, and a person outside the organization, see nothing of other places", async () => {
  const { trace, kase } = await setup();
  const id = (await kase("task", "open", "--title", "Секретное дело", "--space", "TST-7")).stdout.split("\n")[0];
  await trace("person", "add", "--what", "итог по делу", "--case", id, "--done");
  for (const place of ["foreign", "stranger"]) {
    const out = await trace(place, "find", "--space", "TST-7");
    assert.equal(out.exitCode, 0);
    assert.match(out.stdout, /только следы этого разговора; их нет/);
    assert.ok(!out.stdout.includes("Секретное"), place);
    assert.ok(!out.stdout.includes(id), place);
  }
  // A place outside cannot attach anything to a case it is not part of.
  const outside = await trace("foreign", "add", "--what", "попытка", "--case", id);
  assert.match(outside.stdout, new RegExp(`Дело ${id} не найдено или не связано`));
  // Searching hidden words from a work place does not reveal a closed trace.
  assert.doesNotMatch((await trace("team", "find", "итог")).stdout, /TST-7/);
});

test("the source place sees its own trace in full; words search the visible fields", async () => {
  const { trace } = await setup();
  await trace("person", "add", "--what", "договор подписан", "--by", "Вера", "--message", "4242");
  const own = await trace("person", "find", "договор");
  assert.match(own.stdout, /договор подписан \(Вера\) \[tg:21:0#4242\]/);
  const owner = await trace("owner", "find", "договор");
  assert.match(owner.stdout, /договор подписан/);
  assert.match((await trace("owner", "find", "нет-такого")).stdout, /Это не значит «нет»/);
  assert.match((await trace("person", "add", "--what", "x", "--message", "abc")).stderr, /message number/);
});

test("without an organization a place sees only its own traces; the doctor tells whether traces are written", async () => {
  const { trace, command } = await setup({ organization: false });
  await trace("person", "add", "--what", "сделано в личке");
  assert.match((await trace("team", "find")).stdout, /только следы этого разговора/);
  assert.match((await trace("owner", "find")).stdout, /сделано в личке/);
  const doctor = await command.run(["doctor"], { threadId: "owner", projectId: "proj" });
  assert.equal(doctor.exitCode, 0, doctor.stderr);
  assert.match(doctor.stdout, /traces: written, last 20\d\d-/);
});

test("rules: one line for a result, an agreement a person just told included", async () => {
  const { rules } = await setup();
  const text = rules();
  const line = text.split("\n").find(l => l.startsWith("Человек сообщил рабочее"));
  assert.ok(line, "the new rule is there");
  assert.ok(line.length <= 480, `rule length ${line.length}`);
  assert.doesNotMatch(text, /во всех своих местах, включая личку/);
});

test("review 1 · a missing case and another chat's case give one answer", async () => {
  const { kase } = await setup();
  const id = (await kase("task", "open", "--title", "Дело владельца")).stdout.split("\n")[0];
  const foreign = await kase("team", "show", id), missing = await kase("team", "show", "c-20300101-net-takogo");
  assert.equal(foreign.stderr.replace(id, "ID"), missing.stderr.replace("c-20300101-net-takogo", "ID"));
});

test("review 2 · an employee with no coordinator project: cases in the plugin folder, the work place still known", async () => {
  const pluginDir = mkdtempSync(join(tmpdir(), "plugin-"));
  const { kase, trace, root } = await setup({ binding: { projectId: "", threadId: "" }, pluginDir });
  const id = (await kase("team", "open", "--title", "Отчёт группы", "--space", "TST-30", "--by", "Вера")).stdout.split("\n")[0];
  assert.ok(readdirSync(join(pluginDir, "local", "cases")).includes(`${id}.md`), "cases live in the plugin folder");
  const added = await trace("person", "add", "--what", "отчёт готов", "--space", "TST-30", "--done");
  assert.match(added.stdout, new RegExp(`Дело ${id} \\(найдено само, по задаче\\): отмечено`));
  assert.match((await kase("team", "check")).stdout, /есть итог .* проверь и закрой/);
  assert.match((await trace("team", "find", "--space", "TST-30")).stdout, /сделано — есть в личке, здесь закрыто/);
  assert.ok(root);
});

test("review 3 · after a result the overdue wait is no longer reminded", async () => {
  const { kase, trace } = await setup();
  const id = (await kase("team", "open", "--title", "Ждём акт", "--space", "TST-31")).stdout.split("\n")[0];
  await kase("team", "set", id, "--waiting-who", "Вера", "--waiting-back", "2000-01-01T10:00:00Z");
  assert.match((await kase("team", "check")).stdout, /срок ожидания .* прошёл/);
  await trace("person", "add", "--what", "акт пришёл", "--space", "TST-31", "--done");
  const check = (await kase("team", "check")).stdout;
  assert.match(check, /есть итог .* проверь и закрой/);
  assert.doesNotMatch(check, /срок ожидания|напомни|нет ни расписания/);
});

test("review 5 · a torn last line and a line without fields do not break the journal", async () => {
  const { trace, root } = await setup();
  await trace("owner", "add", "--what", "первая запись");
  const dir = join(root, "local", "traces");
  const file = join(dir, readdirSync(dir)[0]);
  writeFileSync(file, readFileSync(file, "utf8") + "{}\n" + '{"id":"t-x","at":"2026-');   // a bad line and a torn tail
  const added = await trace("owner", "add", "--what", "вторая запись");
  assert.equal(added.exitCode, 0, added.stderr);
  const found = await trace("owner", "find", "запись");
  assert.equal(found.exitCode, 0, found.stderr);
  assert.match(found.stdout, /первая запись/);
  assert.match(found.stdout, /вторая запись/);
});

test("review · an ordinary word of a link does not tie a trace to a case; a task ref does, «TST-1» is not «TST-16»", async () => {
  const { kase, trace } = await setup();
  const id = (await kase("team", "open", "--title", "Дело по ссылке", "--space", "https://tracker.example/team/board/TST-16", "--by", "Вера")).stdout.split("\n")[0];
  assert.doesNotMatch((await trace("person", "add", "--what", "x", "--space", "board")).stdout, /отмечено/);
  assert.doesNotMatch((await trace("person", "add", "--what", "x", "--space", "TST-1")).stdout, /отмечено/);
  assert.match((await trace("person", "add", "--what", "x", "--space", "TST-16")).stdout, new RegExp(`Дело ${id} \\(найдено само, по задаче\\): отмечено`));
});

test("review 2 · item 1: a closed marker by task number only for a place with the right to the tracker space", async () => {
  // The tracker is a catalog source shared with the first group only (bb tools grant … --chat group:-1001).
  const catalog = [{ server: "tracker", project: "Общие", scope: "shared", status: "ok",
    grants: [{ project: "proj", chats: [`group:${TEAM}`], threads: null }] }];
  const { trace } = await setup({ catalog, spaces: "spaces:\n  tasks:\n    what: задачник\n    kind: tracker\n    via: mcp:tracker\n" });
  await trace("person", "add", "--kind", "tracker", "--tracker", "tracker", "--what", "трекер: tracker.complete_task TST-40", "--space", "TST-40", "--done");
  assert.match((await trace("team", "find", "--space", "TST-40")).stdout, /сделано — есть в трекере, здесь закрыто/);
  const none = (await trace("team2", "find", "--space", "TST-404")).stdout;
  assert.equal((await trace("team2", "find", "--space", "TST-40")).stdout, none, "no right: the same as a task nobody touched");
});

test("review 2 · item 1: a tracker connected to the employee directly reaches its work places; unknown service — nothing", async () => {
  const { trace } = await setup({ spaces: "spaces:\n  tasks: {what: задачник, kind: tracker, via: mcp:tracker}\n" });
  await trace("person", "add", "--kind", "tracker", "--tracker", "tracker", "--what", "x", "--space", "TST-41", "--done");
  await trace("person", "add", "--kind", "tracker", "--tracker", "other", "--what", "x", "--space", "TST-42", "--done");
  assert.match((await trace("team2", "find", "--space", "TST-41")).stdout, /есть в трекере, здесь закрыто/);
  assert.equal((await trace("team2", "find", "--space", "TST-42")).stdout, (await trace("team2", "find", "--space", "TST-404")).stdout);
});

test("review 2 · item 2: two employee folders in one BB, no coordinator project — the folder of the call's project", async () => {
  const pluginDir = mkdtempSync(join(tmpdir(), "plugin-"));
  const { kase, trace } = await setup({ binding: { projectId: "", threadId: "" }, pluginDir, secondEmployee: true });
  const id = (await kase("team", "open", "--title", "Отчёт группы", "--space", "TST-50", "--by", "Вера")).stdout.split("\n")[0];
  assert.match((await trace("person", "add", "--what", "готово", "--space", "TST-50", "--done")).stdout, new RegExp(`Дело ${id} \\(найдено само, по задаче\\): отмечено`));
  assert.match((await kase("team", "check")).stdout, /есть итог .* проверь и закрой/);
});

test("review 2 · new a: a number ties to the whole last segment of a link; a task reference to a whole word; no parts", async () => {
  const { kase, trace } = await setup();
  const a = (await kase("team", "open", "--title", "По номеру", "--space", "https://tracker.example/items/70821", "--by", "Вера")).stdout.split("\n")[0];
  const b = (await kase("team", "open", "--title", "По ключу", "--space", "https://tracker.example/board/QRX-16", "--by", "Вера")).stdout.split("\n")[0];
  assert.doesNotMatch((await trace("person", "add", "--what", "x", "--space", "7082")).stdout, /отмечено/);
  assert.doesNotMatch((await trace("person", "add", "--what", "x", "--space", "items")).stdout, /отмечено/);
  assert.doesNotMatch((await trace("person", "add", "--what", "x", "--space", "QRX-1")).stdout, /отмечено/);
  assert.match((await trace("person", "add", "--what", "x", "--space", "70821")).stdout, new RegExp(`Дело ${a} \\(найдено само, по задаче\\): отмечено`));
  assert.match((await trace("person", "add", "--what", "x", "--space", "QRX-16")).stdout, new RegExp(`Дело ${b} \\(найдено само, по задаче\\): отмечено`));
});

test("review 2 · item 4: a case with a tracker task and no tracker trace says so in case show and case check", async () => {
  const { kase, trace } = await setup({ spaces: "spaces:\n  tasks:\n    what: задачник\n    kind: tracker\n    via: mcp:tracker\n" });
  const id = (await kase("team", "open", "--title", "Задача трекера", "--space", "TST-60")).stdout.split("\n")[0];
  const hint = /статус в трекере не записан — сверь его в трекере, прежде чем отвечать «не сделано»/;
  assert.match(JSON.parse((await kase("team", "show", id)).stdout).tracker, hint);
  assert.match((await kase("team", "check")).stdout, hint);
  await trace("person", "add", "--kind", "tracker", "--tracker", "tracker", "--what", "x", "--space", "TST-60");
  assert.equal(JSON.parse((await kase("team", "show", id)).stdout).tracker, undefined);
  assert.doesNotMatch((await kase("team", "check")).stdout, hint);
});

test("review 3 · item 3: a link to a document with a number in its path gives no tracker hint; a task of a connected tracker does", async () => {
  const hint = /статус в трекере не записан/;
  const plain = await setup({ spaces: "spaces:\n  tasks:\n    what: задачник\n    kind: tracker\n    via: mcp:tracker\n" });
  const doc = (await plain.kase("team", "open", "--title", "Инструкция", "--space", "https://docs.example/manual/123")).stdout.split("\n")[0];
  assert.equal(JSON.parse((await plain.kase("team", "show", doc)).stdout).tracker, undefined);
  assert.doesNotMatch((await plain.kase("team", "check")).stdout, hint);
  const task = (await plain.kase("team", "open", "--title", "Задача", "--space", "TST-61")).stdout.split("\n")[0];
  assert.match(JSON.parse((await plain.kase("team", "show", task)).stdout).tracker, hint);
  // No tracker connected to this place: a task-looking reference is not a tracker task either.
  const none = await setup();
  const id = (await none.kase("team", "open", "--title", "Без трекера", "--space", "TST-62")).stdout.split("\n")[0];
  assert.equal(JSON.parse((await none.kase("team", "show", id)).stdout).tracker, undefined);
});

test("review 3 · item 5: several employees and a call without a project — no guessed folder, an explicit warning, nothing linked", async () => {
  const pluginDir = mkdtempSync(join(tmpdir(), "plugin-"));
  const { kase, command } = await setup({ binding: { projectId: "", threadId: "" }, pluginDir, secondEmployee: true });
  const id = (await kase("team", "open", "--title", "Отчёт группы", "--space", "TST-70")).stdout.split("\n")[0];
  const r = await command.run(["trace", "add", "--what", "готово", "--space", "TST-70", "--done"], { threadId: "person" });
  assert.match(r.stdout, /рабочее место не определено.*след .* записан локально/);
  assert.doesNotMatch(r.stdout, /отмечено/);
  assert.doesNotMatch((await kase("team", "check")).stdout, new RegExp(`${id}.*есть итог`));
});

test("review 4 · item 1: the tracker hint — never to a guest place, never for an address; an own task gets it until a trace", async () => {
  const spaces = "spaces:\n  tasks:\n    what: задачник\n    kind: tracker\n    via: mcp:tracker\n";
  const hint = /статус в трекере не записан/;
  const show = async (env, who, id) => JSON.parse((await env.kase(who, "show", id)).stdout);
  const connected = await setup({ spaces }), plain = await setup();
  for (const who of ["stranger", "foreign"]) {
    const a = (await connected.kase(who, "open", "--title", "Гость", "--space", "TST-86")).stdout.split("\n")[0];
    const b = (await plain.kase(who, "open", "--title", "Гость", "--space", "TST-86")).stdout.split("\n")[0];
    const shown = await show(connected, who, a), bare = await show(plain, who, b);
    assert.equal(shown.tracker, undefined);
    assert.deepEqual(Object.keys(shown), Object.keys(bare));
    assert.doesNotMatch((await connected.kase(who, "check")).stdout, hint);
  }
  const doc = (await connected.kase("team", "open", "--title", "Инструкция", "--space", "https://docs.example/manual/TST-42")).stdout.split("\n")[0];
  assert.equal((await show(connected, "team", doc)).tracker, undefined);
  const own = (await connected.kase("team", "open", "--title", "Своя задача", "--space", "TST-42")).stdout.split("\n")[0];
  assert.match((await show(connected, "team", own)).tracker, hint);
  await connected.trace("team", "add", "--kind", "tracker", "--tracker", "tracker", "--what", "статус записан", "--space", "TST-42");
  assert.equal((await show(connected, "team", own)).tracker, undefined);
});

test("review 4 · item 2: a coordinator project is set, the call has none, two employees — warning, the group's case stays open", async () => {
  const { kase, command } = await setup({ secondEmployee: true });
  const id = (await kase("team", "open", "--title", "Отчёт группы", "--space", "TST-71")).stdout.split("\n")[0];
  const r = await command.run(["trace", "add", "--what", "готово", "--space", "TST-71", "--done"], { threadId: "person" });
  assert.match(r.stdout, /рабочее место не определено/);
  assert.doesNotMatch(r.stdout, /отмечено/);
  assert.equal(JSON.parse((await kase("team", "show", id)).stdout).state, "open");
});

test("live run · a result reached in a closed place gives the place a ready answer, never its content", async () => {
  const { kase, trace } = await setup();
  const id = (await kase("team", "open", "--title", "Сводка", "--space", "TST-80", "--by", "Вера")).stdout.split("\n")[0];
  await trace("person", "add", "--what", "секретная строка лички", "--space", "TST-80", "--done");
  const say = /здесь можно ответить: «сделано, итог получен лично \d{4}-\d\d-\d\d \d\d:\d\d UTC; содержание здесь не пересказываю»/;
  const card = JSON.parse((await kase("team", "show", id)).stdout);
  assert.match(card.received, say);
  assert.match(card.received, /не повод говорить «не подтверждено»/);
  assert.match(card.received, /закрывать дело словами «итога не вижу» нельзя/);
  const found = (await trace("team", "find", "--case", id)).stdout;
  assert.match(found, /сделано — есть в личке, здесь закрыто; здесь можно ответить: «сделано, итог получен лично/);
  const check = (await kase("team", "check")).stdout;
  assert.match(check, /ответить «сделано» там, где поручили, можно уже сейчас/);
  assert.match(check, /не закрывай дело словами «итога не вижу»/);
  for (const out of [JSON.stringify(card), found, check]) {
    assert.doesNotMatch(out, /секретная строка/);
    assert.doesNotMatch(out, /tg:21:/);
  }
  // A guest place still gets nothing: the same as for a task that does not exist.
  assert.equal((await trace("foreign", "find", "--space", "TST-80")).stdout, (await trace("foreign", "find", "--space", "TST-404")).stdout);
  assert.match((await kase("team", "close", id, "--result", "итога не вижу")).stdout, /У дела есть отметка итога \(в личке, .* UTC\)/);
});

test("live run · a tracker status from another place is named as the tracker's; no mark — no ready answer", async () => {
  const { kase, trace } = await setup({ spaces: "spaces:\n  tasks:\n    what: задачник\n    kind: tracker\n    via: mcp:tracker\n" });
  const id = (await kase("team", "open", "--title", "Задача", "--space", "TST-81")).stdout.split("\n")[0];
  assert.equal(JSON.parse((await kase("team", "show", id)).stdout).received, undefined);
  assert.doesNotMatch((await kase("team", "close", id, "--result", "x")).stdout, /отметка итога/);
  const other = (await kase("team", "open", "--title", "Задача 2", "--space", "TST-82", "--by", "Вера")).stdout.split("\n")[0];
  await trace("person", "add", "--kind", "tracker", "--tracker", "tracker", "--what", "готово", "--space", "TST-82", "--done");
  assert.match(JSON.parse((await kase("team", "show", other)).stdout).received, /«сделано, отмечено в трекере \d{4}-/);
});

const SPACES = "spaces:\n  tasks:\n    what: задачник\n    kind: tracker\n    via: mcp:tracker\n";
const GRANT = [{ server: "tracker", project: "Общие", scope: "shared", status: "ok", grants: [{ project: "proj", chats: [`group:${TEAM}`], threads: null }] }];
const opened = async (kase, who, key) => (await kase(who, "open", "--title", `Проба ${key}`, "--space", key, "--by", "Вера")).stdout.split("\n")[0];
const shown = async (kase, who, id) => JSON.parse((await kase(who, "show", id)).stdout);
const READY = /здесь можно ответить/;

test("review 5 · item 1: received comes from the same visibility as the marker of trace find — a guest gets neither", async () => {
  const { kase, trace } = await setup({ catalog: GRANT, spaces: SPACES });
  for (const [who, key, expected] of [["stranger", "TST-701", false], ["team", "TST-702", true], ["team2", "TST-703", true]]) {
    const id = await opened(kase, who, key);
    await trace("person", "add", "--kind", "tracker", "--tracker", "tracker", "--space", key, "--what", "Кварц-проба", "--by", "Вера", "--message", "757575", "--done");
    const card = await shown(kase, who, id);
    const found = (await trace(who, "find", "--case", id)).stdout;
    assert.equal(Boolean(card.received), expected, who);
    assert.equal(READY.test(found), expected, who);
    assert.equal(READY.test((await kase(who, "check")).stdout) || /можно уже сейчас/.test((await kase(who, "check")).stdout), expected, who);
    assert.equal(/отметка итога/.test((await kase(who, "close", id, "--result", "закрыто")).stdout), expected, who);
    assert.doesNotMatch((card.received ?? "") + found + card.traces.join(" "), /Кварц-проба|tg:21:|757575/);
  }
});

test("review 5 · item 2: a later «not done» of the same place takes the result back — no received, no ready answer", async () => {
  const { kase, trace } = await setup({ spaces: SPACES });
  const id = await opened(kase, "team", "TST-710");
  await trace("person", "add", "--space", "TST-710", "--what", "x", "--done");
  assert.match((await shown(kase, "team", id)).received, READY);
  await trace("person", "add", "--space", "TST-710", "--what", "x");
  const card = await shown(kase, "team", id);
  assert.equal(card.received, undefined);
  assert.equal(card.state, "open");
  assert.doesNotMatch((await kase("team", "check")).stdout, /можно уже сейчас/);
  assert.doesNotMatch((await trace("team", "find", "--case", id)).stdout, READY);
  assert.doesNotMatch((await kase("team", "close", id, "--result", "x")).stdout, /отметка итога/);
});

test("review 5 · item 3: a tracker status written in a private chat is named the tracker's by case show and trace find alike", async () => {
  const { kase, trace } = await setup({ spaces: SPACES });
  const id = await opened(kase, "team", "TST-720");
  await trace("person", "add", "--kind", "tracker", "--tracker", "tracker", "--space", "TST-720", "--what", "x", "--done");
  const card = await shown(kase, "team", id);
  const found = (await trace("team", "find", "--case", id)).stdout;
  assert.match(card.received, /«сделано, отмечено в трекере /);
  assert.match(found, /сделано — есть в трекере, здесь закрыто; здесь можно ответить: «сделано, отмечено в трекере /);
  for (const out of [card.received, found, ...card.traces]) assert.doesNotMatch(out, /лично|в личке/);
});

test("review 5 · item 4: a result of this same place — case check gives the plain line, no reference to received", async () => {
  const { kase, trace } = await setup({ spaces: SPACES });
  const id = await opened(kase, "team", "TST-730");
  await trace("team", "add", "--space", "TST-730", "--what", "x", "--done");
  assert.equal((await shown(kase, "team", id)).received, undefined);
  const check = (await kase("team", "check")).stdout;
  assert.match(check, new RegExp(`${id} «Проба TST-730»: есть итог \\(журнал и следы в case show\\) — проверь и закрой`));
  assert.doesNotMatch(check, /received/);
});

test("review 6: done from a private chat → «open» from the group itself → done again — the latest record of any place decides", async () => {
  const { kase, trace } = await setup({ spaces: SPACES });
  const id = await opened(kase, "team", "TST-740");
  const state = async () => {
    const card = await shown(kase, "team", id);
    return { received: Boolean(card.received), card: card.state, find: READY.test((await trace("team", "find", "--case", id)).stdout),
      check: /можно уже сейчас/.test((await kase("team", "check")).stdout) };
  };
  await trace("person", "add", "--space", "TST-740", "--what", "x", "--done");
  assert.deepEqual(await state(), { received: true, card: "done_unverified", find: true, check: true });
  await trace("team", "add", "--space", "TST-740", "--what", "ещё не готово");
  assert.deepEqual(await state(), { received: false, card: "open", find: false, check: false });
  await trace("person", "add", "--space", "TST-740", "--what", "x", "--done");
  assert.deepEqual(await state(), { received: true, card: "done_unverified", find: true, check: true });
  await trace("team", "add", "--space", "TST-740", "--what", "ещё не готово");
  assert.doesNotMatch((await kase("team", "close", id, "--result", "x")).stdout, /отметка итога/);
  // A done of this place itself gives no ready answer here.
  const own = await opened(kase, "team", "TST-741");
  await trace("team", "add", "--space", "TST-741", "--what", "x", "--done");
  assert.equal((await shown(kase, "team", own)).received, undefined);
});

// Live run fbe46d0, scenario 1: the case opened in the group without the task's key, the result written in the private
// chat with a link to the asking message as its space, the tracker status from the terminal with the key only.
const KEYED = "spaces:\n  tasks:\n    what: задачник\n    kind: tracker\n    via: mcp:tracker\n    keys: [TST]\n    links: [https://tracker.example/task/]\n";
const LINK = n => `https://t.me/c/${String(-TEAM)}/${n}`;
const asTerminal = (command, ...argv) => command.run(["trace", ...argv], { projectId: "proj" });

test("review 7 · item 1: the case knows its task — keys and task addresses of the title and the text, by the tracker's format", async () => {
  const { kase } = await setup({ spaces: KEYED });
  const id = await (async () => (await kase("team", "open", "--title", "Сводка", "--text",
    "до 15:00 пришли сводку по TST-7 и QRX-3, макет https://tracker.example/task/77, инструкция https://docs.example/manual/TST-42")).stdout.split("\n")[0])();
  assert.deepEqual((await shown(kase, "team", id)).places, ["TST-7", "https://tracker.example/task/77"]);
  const plain = await setup();
  const other = (await plain.kase("team", "open", "--title", "Сводка по TST-8", "--text", "после Covid-19 и ABC-12")).stdout.split("\n")[0];
  // No keys configured: nothing is taken by itself — «UTF-8», «GPT-4» or a key alike.
  assert.deepEqual((await shown(plain.kase, "team", other)).places, []);
  const given = (await plain.kase("team", "open", "--title", "Без ключа", "--space", "TST-9")).stdout.split("\n")[0];
  assert.deepEqual((await shown(plain.kase, "team", given)).places, ["TST-9"]);
});

test("review 7 · item 2: the result finds its case — by the asking message, the task; several — named, not linked", async () => {
  const { kase, trace, command } = await setup({ spaces: KEYED });
  // Exactly the run: no key on the case, the result's space is the link to the asking message.
  const id = (await kase("team", "open", "--title", "Сводка", "--message", "597")).stdout.split("\n")[0];
  const byLink = (await trace("person", "add", "--what", "сводку отправила", "--space", LINK(597), "--done")).stdout;
  assert.match(byLink, new RegExp(`Дело ${id} \\(найдено само, по ссылке на сообщение поручения\\): отмечено в журнале, состояние done_unverified`));
  assert.match((await shown(kase, "team", id)).received, /здесь можно ответить: «сделано, итог получен лично/);
  await kase("team", "close", id, "--result", "x");
  // The task named in the text only (the case is hers); a tracker status from the terminal by its key.
  const task = (await kase("team", "open", "--title", "Сводка по TST-7", "--by", "Вера")).stdout.split("\n")[0];
  assert.match((await trace("person", "add", "--what", "TST-7 готова", "--done")).stdout, new RegExp(`Дело ${task} \\(найдено само, по задаче\\)`));
  const tracked = (await kase("team", "open", "--title", "Отчёт", "--text", "по TST-11")).stdout.split("\n")[0];
  assert.match((await asTerminal(command, "add", "--kind", "tracker", "--tracker", "tracker", "--space", "TST-11", "--what", "готово", "--done")).stdout,
    new RegExp(`Дело ${tracked} \\(найдено само, по задаче\\)`));
  // Two of her cases on one task: none linked, both named to her, asked to repeat with --case.
  const a = (await kase("team", "open", "--title", "Первое Веры", "--by", "Вера", "--space", "TST-12")).stdout.split("\n")[0];
  const b = (await kase("team", "open", "--title", "Второе Веры", "--by", "Вера", "--space", "TST-12")).stdout.split("\n")[0];
  const two = (await trace("person", "add", "--what", "TST-12 готово", "--done")).stdout;
  assert.match(two, /Подходит несколько дел, след ни к одному не привязан\. Повтори с --case <id>: /);
  assert.ok(two.includes(a) && two.includes(b), two);
  assert.doesNotMatch(two, /отмечено в журнале/);
  assert.equal((await shown(kase, "team", a)).state, "open");
});

test("review 8 · item 1: the person alone links nothing — it asks; a result naming another task is not hers to that case", async () => {
  const { kase, trace } = await setup({ spaces: KEYED });
  const one = (await kase("team", "open", "--title", "Сверка первой", "--space", "TST-1", "--by", "Вера")).stdout.split("\n")[0];
  // Another task named: not this case, not asked about.
  const other = (await trace("person", "add", "--what", "готова TST-2", "--done")).stdout;
  assert.doesNotMatch(other, new RegExp(one));
  assert.equal((await shown(kase, "team", one)).state, "open");
  assert.equal((await shown(kase, "team", one)).received, undefined);
  // Nothing named: a question to the agent, not a link — the case stays open, no received.
  const asked = (await trace("person", "add", "--what", "всё сделала", "--done")).stdout;
  assert.match(asked, new RegExp(`След ни к какому делу не привязан\\. У этого человека есть открытое дело ${one} «Сверка первой» — относится ли итог к нему\\? Если да, повтори с --case <id>\\.`));
  assert.equal((await shown(kase, "team", one)).state, "open");
  assert.equal((await shown(kase, "team", one)).received, undefined);
  // Its own key: linked by the task.
  assert.match((await trace("person", "add", "--what", "готова TST-1", "--done")).stdout, new RegExp(`Дело ${one} \\(найдено само, по задаче\\)`));
});

test("review 7 · item 5 / review 8 · item 3: an automatic link gives no place a case it may not see — as if there were none", async () => {
  const { kase, trace } = await setup({ spaces: KEYED });
  const strip = r => r.stdout.replace(/t-\d{8}-[0-9a-f]+/, "t");
  const one = (await kase("team", "open", "--title", "Одно", "--text", "TST-21")).stdout.split("\n")[0];
  const a = (await kase("team", "open", "--title", "Первое", "--text", "TST-20")).stdout.split("\n")[0];
  const b = (await kase("team", "open", "--title", "Второе", "--text", "TST-20")).stdout.split("\n")[0];
  for (const who of ["team2", "person", "stranger"]) {
    // One case or two of another chat, not given by or to this place: no link, no id, the answer of «none».
    for (const key of ["TST-21", "TST-20"]) {
      const out = await trace(who, "add", "--what", `${key} готово`, "--done");
      for (const x of [one, a, b, "Одно", "Первое", "Второе"]) assert.ok(!out.stdout.includes(x), `${who} ${key} ${x}`);
      assert.equal(strip(out), strip(await trace(who, "add", "--what", "TST-404 готово", "--done")), `${who} ${key}`);
    }
  }
  assert.equal((await shown(kase, "team", one)).state, "open");
});

test("review 7 · item 3: «trace find TST-7» and «trace find --space TST-7» give one result, with the case's traces", async () => {
  const { kase, trace } = await setup({ spaces: KEYED });
  const id = (await kase("team", "open", "--title", "Сводка", "--text", "по TST-7", "--message", "601")).stdout.split("\n")[0];
  await trace("person", "add", "--what", "сводка", "--space", LINK(601), "--done");
  const byWord = (await trace("team", "find", "TST-7")).stdout, bySpace = (await trace("team", "find", "--space", "TST-7")).stdout;
  assert.equal(byWord, bySpace);
  assert.match(byWord, /сделано — есть в личке, здесь закрыто; здесь можно ответить/);
  assert.equal((await trace("stranger", "find", "TST-7")).stdout, (await trace("stranger", "find", "--space", "TST-7")).stdout);
  assert.ok(id);
});

test("review 7 · item 4 / review 8 · item 5: no result yet where one is awaited — say what is not seen, never «close»", async () => {
  const { kase, trace } = await setup({ spaces: KEYED });
  const id = (await kase("team", "open", "--title", "Сводка", "--text", "по TST-30", "--by", "Вера", "--promise", "сводка к 15:00")).stdout.split("\n")[0];
  const say = "итога здесь не видно; личные разговоры отсюда не видны — спроси человека или владельца, не говори «не сделано»; дело не закрывай, пока итога нет";
  assert.equal((await shown(kase, "team", id)).notSeen, say);
  const check = (await kase("team", "check")).stdout;
  assert.ok(check.includes(`${id} «Сводка»: ${say}`), check);
  assert.doesNotMatch(check, new RegExp(`${id}[^\\n]*проверь и закрой`));
  // The owner sees every chat: no such line for the owner.
  assert.equal((await shown(kase, "owner", id)).notSeen, undefined);
  await trace("person", "add", "--what", "TST-30 готово", "--done");
  assert.equal((await shown(kase, "team", id)).notSeen, undefined);
  assert.doesNotMatch((await kase("team", "check")).stdout, /итога здесь не видно/);
  // A case that awaits nothing («отменить напоминание»: no wait, no promise, no schedule) — no such line.
  const cancel = (await kase("team", "open", "--title", "Отменить напоминание")).stdout.split("\n")[0];
  assert.equal((await shown(kase, "team", cancel)).notSeen, undefined);
  assert.equal((await kase("team", "close", cancel, "--result", "поручение отменено")).exitCode, 0);
});

test("review 8 · item 2: with no keys configured nothing is taken from the text, nothing unrelated is linked", async () => {
  const { kase, trace } = await setup();
  for (const term of ["UTF-8", "ISO-9001", "GPT-4", "COVID-19", "A-1", "TST-7"]) {
    const id = (await kase("team", "open", "--title", "Проверить документ", "--text", `В справке упомянут ${term}`)).stdout.split("\n")[0];
    assert.deepEqual((await shown(kase, "team", id)).places, [], term);
    assert.ok(!(await trace("team", "add", "--what", `Другой документ использует ${term}`, "--done")).stdout.includes(id), term);
    assert.equal((await shown(kase, "team", id)).state, "open", term);
    await kase("team", "close", id, "--result", "проверено");
  }
});

test("review 8 · item 4: a result linked by the asking message that names a configured key adds the key to the case", async () => {
  const { kase, trace, command } = await setup({ spaces: KEYED });
  const id = (await kase("team", "open", "--title", "Сверка", "--message", "801")).stdout.split("\n")[0];
  const out = (await trace("person", "add", "--what", "сверено по TST-810", "--space", LINK(801), "--done")).stdout;
  assert.match(out, new RegExp(`Дело ${id} \\(найдено само, по ссылке на сообщение поручения\\): .*; задача TST-810 добавлена в места дела\\.`));
  assert.deepEqual((await shown(kase, "team", id)).places, ["TST-810"]);
  // The tracker status by the key now finds the same case.
  assert.match((await asTerminal(command, "add", "--kind", "tracker", "--tracker", "tracker", "--space", "TST-810", "--what", "сверено", "--done")).stdout,
    new RegExp(`Дело ${id} \\(найдено само, по задаче\\)`));
});

test("review 7 · item 1: a case opened by itself from a schedule knows its task too", async () => {
  const automations = [{ id: "auto_t7", name: "Проверить сводку по TST-7", enabled: true, createdByThreadId: "team", createdAt: Date.now(),
    prompt: "Сверь итог по TST-7 и задаче https://tracker.example/task/70", trigger: { triggerType: "once", runAt: Date.now() + 600000 } }];
  const { kase, jobs } = await setup({ spaces: KEYED, automations });
  await jobs["guest-schedule-alerts"]?.().catch(() => {});
  const row = (await kase("team", "list")).stdout.split("\n").find(l => /Проверить сводку/.test(l));
  assert.ok(row, "the case opened by itself");
  const id = row.match(/c-\d{8}-[a-z0-9-]+/)[0];
  assert.deepEqual((await shown(kase, "team", id)).places, ["TST-7", "https://tracker.example/task/70"]);
});
test("С181: a case opened by itself has the hands of whoever set the schedule, as the bridge names them; not named — nobody's", async () => {
  const automations = ["auto_known", "auto_nobody"].map(id => ({ id, name: `Сводка ${id}`, enabled: true, createdByThreadId: "team", createdAt: Date.now() }));
  for (const [terms, known] of [[[{ automation: "auto_known", by: PERSON }, { automation: "auto_nobody" }], [Number(PERSON)]], [undefined, undefined]]) {
    const { jobs, root } = await setup({ automations, terms }); await jobs["guest-schedule-alerts"]();
    const dir = join(root, "local", "cases"), cards = readdirSync(dir).filter(f => f.startsWith("c-")).map(f => readFileSync(join(dir, f), "utf8"));
    const hands = id => /^hands: (.*)$/m.exec(cards.find(c => c.includes(`"${id}"`)))?.[1];
    assert.equal(cards.length, 2); assert.equal(hands("auto_known"), JSON.stringify(known ?? null)); assert.equal(hands("auto_nobody"), "null");
  }
});

// Review 9 (live run f135952): a case opened by itself from a group has nobody who asked; a result written by another
// member of the group, named only in the text. Invented people: Вера (21), Нина (99), Вера Т. (55, a namesake).
const ROLES = "  Нина:\n    telegram: 99\n  Вера Т.:\n    telegram: 55\nspaces:\n  tasks:\n    kind: tracker\n    via: mcp:tracker\n    keys: [TST]\n";
const NEUTRAL = "След записан и ни к какому делу не привязан. Если это итог по поручению из другого разговора — повтори с --case <id> или со ссылкой на сообщение поручения.";
const minutesAgo = m => new Date(Date.now() - m * 60000).toISOString();

test("review 10 · item 1: a case opened by itself in a group guesses nobody — another topic's writer is not who asked", async () => {
  // The reviewer's case: Вера asks in topic 3, Нина then writes about something else in topic 9 of the same group.
  const automations = [{ id: "auto_case", enabled: true, name: "Проверка TST-135", prompt: "проверить TST-135",
    createdByThreadId: "team", createdAt: Date.now() }];
  const archive = { [TEAM]: [
    { message: 300, topic: 3, date: minutesAgo(3), author: "Вера", authorId: PERSON, text: "проверь TST-135" },
    { message: 301, topic: 9, date: minutesAgo(2), author: "Нина", authorId: 99, text: "про обед" },
  ] };
  const { kase, trace, jobs } = await setup({ spaces: ROLES, automations, archive, members: { [TEAM]: [PERSON, 99] } });
  await jobs["guest-schedule-alerts"]();
  const id = (await kase("team", "list")).stdout.match(/c-\d{8}-[a-z0-9-]+/)[0];
  const card = await shown(kase, "team", id);
  assert.deepEqual({ by: card.by, byId: card.byId ?? null, message: card.message, places: card.places }, { by: "", byId: null, message: "", places: ["TST-135"] });
  // Her result by key still finds it: she is a member of the group.
  assert.match((await trace("person", "add", "--what", "Готово по TST-135", "--done")).stdout, new RegExp(`Дело ${id} \\(найдено само, по задаче\\)`));
  assert.equal((await shown(kase, "team", id)).state, "done_unverified");
});

test("review 10 · item 1: by --message the author is the author of that very message, whatever was written later in another topic", async () => {
  const archive = { [TEAM]: [
    { message: 300, topic: 3, date: minutesAgo(3), author: "Вера", authorId: PERSON, text: "проверь TST-135" },
    { message: 301, topic: 9, date: minutesAgo(2), author: "Нина", authorId: 99, text: "про обед" },
    { message: 302, topic: 3, date: minutesAgo(1), author: "Нина", authorId: 99, text: "и TST-136" },
  ] };
  const { kase } = await setup({ spaces: ROLES, archive, members: {} });
  const id = (await kase("team", "open", "--title", "Сверка", "--message", "300", "--space", "TST-135")).stdout.split("\n")[0];
  const card = await shown(kase, "team", id);
  assert.deepEqual({ by: card.by, byId: card.byId, message: card.message }, { by: "Вера", byId: String(PERSON), message: "300" });
  // The reply-to of the answer in this same chat is the asking message too.
  const viaReply = (await kase("team", "open", "--title", "Сверка 2", "--deliver-reply-to", "302", "--space", "TST-136")).stdout.split("\n")[0];
  assert.equal((await shown(kase, "team", viaReply)).byId, "99");
  // A reply-to of another topic of the chat is not this case's asking message (review 11).
  const otherTopic = (await kase("team", "open", "--title", "Сверка 4", "--deliver-reply-to", "301", "--space", "TST-138")).stdout.split("\n")[0];
  assert.equal((await shown(kase, "team", otherTopic)).byId ?? null, null);
  // No asking message known: nobody.
  const none = (await kase("team", "open", "--title", "Сверка 3", "--space", "TST-137")).stdout.split("\n")[0];
  assert.equal((await shown(kase, "team", none)).byId ?? null, null);
});

test("review 10 · item 2: a bridge that does not answer hangs nothing — no author, no link, the neutral line", async () => {
  const { kase, trace } = await setup({ spaces: ROLES, hang: true });
  const started = Date.now();
  const id = (await kase("team", "open", "--title", "Сверка", "--message", "300", "--space", "TST-135")).stdout.split("\n")[0];
  assert.equal((await shown(kase, "team", id)).byId ?? null, null);
  const out = (await trace("stranger", "add", "--what", "Готово по TST-135", "--done")).stdout;
  assert.ok(out.endsWith(NEUTRAL), out);
  assert.equal((await shown(kase, "team", id)).state, "open");
  assert.ok(Date.now() - started < 15000, "waits a few seconds at most");
});

test("review 9 · item 1: case open from a group without --by takes the author of the asking message", async () => {
  const archive = { [TEAM]: [{ message: 410, topic: 3, date: minutesAgo(1), author: "Нина", authorId: 99, text: "сделай TST-140" }] };
  const { kase } = await setup({ spaces: ROLES, archive, members: {} });
  const id = (await kase("team", "open", "--title", "Сверка", "--message", "410", "--space", "TST-140")).stdout.split("\n")[0];
  const card = await shown(kase, "team", id);
  assert.deepEqual({ by: card.by, byId: card.byId }, { by: "Нина", byId: "99" });
});

test("review 9 · item 2: a member of the group links her result by key; not a member — the neutral line, the case untouched", async () => {
  for (const [members, linked] of [[{ [TEAM]: [99] }, true], [{ [TEAM]: [PERSON] }, false], [null, false]]) {
    const { kase, trace } = await setup({ spaces: ROLES, members: members ?? {} });
    const id = (await kase("team", "open", "--title", "Сверка", "--text", "Вера поручила Нине подготовить TST-135", "--by", "Вера")).stdout.split("\n")[0];
    // Нина (99) reports in her private chat; she is named only in the text.
    const out = (await trace("stranger", "add", "--what", "Готово по TST-135", "--done")).stdout;
    const card = await shown(kase, "team", id);
    if (linked) {
      assert.match(out, new RegExp(`Дело ${id} \\(найдено само, по задаче\\)`));
      assert.equal(card.state, "done_unverified");
    } else {
      assert.ok(out.endsWith(NEUTRAL), out);
      assert.ok(!out.includes(id) && !out.includes("Сверка"), out);
      assert.equal(card.state, "open");
      assert.equal(card.received, undefined);
    }
  }
});

test("review 9 · item 3: the neutral line is the same whether a case of another chat exists or not", async () => {
  const { kase, trace } = await setup({ spaces: ROLES, members: {} });
  await kase("team", "open", "--title", "Сверка", "--space", "TST-150");
  const strip = r => r.stdout.replace(/t-\d{8}-[0-9a-f]+/, "t");
  for (const who of ["stranger", "team2", "person"]) {
    const real = await trace(who, "add", "--what", "Готово по TST-150", "--done");
    assert.equal(strip(real), strip(await trace(who, "add", "--what", "Готово по TST-404", "--done")), who);
    assert.ok(real.stdout.endsWith(NEUTRAL), who);
    assert.equal(strip(await trace(who, "add", "--what", "x", "--space", "https://docs.example/a", "--done")).includes(NEUTRAL), true, who);
  }
});

test("review 9 · item 4: a person is told by id or by the exact record — never by the start of a name", async () => {
  const { kase, trace } = await setup({ spaces: ROLES, members: {} });
  // «Вера Т.» (55) and «Вера» (21) share the start of a name.
  const hers = (await kase("team", "open", "--title", "Поручение Веры Т.", "--by", "Вера Т.")).stdout.split("\n")[0];
  const vera = await trace("person", "add", "--what", "всё сделала", "--done");
  assert.ok(vera.stdout.endsWith(NEUTRAL), vera.stdout);
  assert.ok(!vera.stdout.includes(hers));
  const exact = (await kase("team", "open", "--title", "Поручение Веры", "--by", "Вера")).stdout.split("\n")[0];
  const asked = (await trace("person", "add", "--what", "всё сделала", "--done")).stdout;
  assert.match(asked, new RegExp(`У этого человека есть открытое дело ${exact} «Поручение Веры» — относится ли итог к нему\\?`));
  assert.ok(!asked.includes(hers), asked);
  // By id: the case given in her private chat (its answer goes to her) is hers whatever the name says.
  await kase("team", "close", exact, "--result", "x");
  const byId = (await kase("team", "open", "--title", "Поручение по номеру", "--by", "В.", "--deliver-person", String(PERSON))).stdout.split("\n")[0];
  assert.match((await trace("person", "add", "--what", "всё сделала", "--done")).stdout, new RegExp(`есть открытое дело ${byId}`));
});

// Review 11 (of d48a008): the author only from a message of this very chat and topic, written by a person; one wait for
// the bridge per command, however many places it asks about. Invented: Вера (21), Нина (99), a bot (555).
test("review 11 · item 1: a message of another topic, or written by a bot, gives no author", async () => {
  const archive = { [TEAM]: [
    { message: 601, topic: 3, author: "Вера", authorId: PERSON, text: "проверь TST-160" },
    { message: 602, topic: 9, author: "Нина", authorId: 99, text: "про обед" },
    { message: 603, topic: 3, author: "Тестовый бот", authorId: 555, text: "напоминаю" },
    { message: 604, topic: 3, author: "Агент", authorId: 777, text: "готово" },
  ] };
  // 777 is in the bridge's list of people with rights, but also one of the organization's agent bots.
  const { kase } = await setup({ spaces: ROLES, archive, members: {}, rights: [{ id: 777, name: "Агент" }], bots: "777" });
  const byOf = async args => {
    const id = (await kase("team", "open", "--title", "Сверка", ...args)).stdout.split("\n")[0];
    const c = await shown(kase, "team", id);
    return { by: c.by, byId: c.byId ?? null };
  };
  assert.deepEqual(await byOf(["--message", "601"]), { by: "Вера", byId: String(PERSON) });
  assert.deepEqual(await byOf(["--message", "602"]), { by: "", byId: null });           // topic 9, the case is in topic 3
  assert.deepEqual(await byOf(["--deliver-reply-to", "602"]), { by: "", byId: null });
  assert.deepEqual(await byOf(["--message", "603"]), { by: "", byId: null });           // a sender no list names a person
  assert.deepEqual(await byOf(["--message", "604"]), { by: "", byId: null });           // an agent bot of the organization
  assert.deepEqual(await byOf(["--message", "603", "--by", "Вера"]), { by: "Вера", byId: null });
});

test("review 11 · item 1: a person of the bridge's rights list is a person, even outside the organization", async () => {
  const archive = { [TEAM]: [{ message: 610, topic: 3, author: "Гость", authorId: 4242, text: "сделай TST-161" }] };
  const { kase } = await setup({ spaces: ROLES, archive, members: {}, rights: [{ id: 4242, name: "Гость" }] });
  const id = (await kase("team", "open", "--title", "Сверка", "--message", "610")).stdout.split("\n")[0];
  assert.equal((await shown(kase, "team", id)).byId, "4242");
});

test("review 11 · item 2: three places and a silent bridge — one wait of about four seconds for the command, not one each", async () => {
  const { kase, trace } = await setup({ spaces: ROLES, hang: true });
  const ids = [];
  for (const room of ["team", "team2", "foreign"]) ids.push([room, (await kase(room, "open", "--title", "Сверка", "--space", "TST-170")).stdout.split("\n")[0]]);
  const started = Date.now();
  const out = (await trace("person", "add", "--what", "Готово", "--space", "TST-170", "--done")).stdout;
  const took = Date.now() - started;
  assert.ok(took >= 3500 && took < 6000, `took ${took} ms`);
  assert.ok(out.endsWith(NEUTRAL), out);
  for (const [room, id] of ids) assert.equal((await shown(kase, room, id)).state, "open");
});

test("review 11 · item 2: a bridge silent from the start — the conversation's lookup shares the same wait", async () => {
  const { kase, trace } = await setup({ spaces: ROLES, hang: "all" });
  calls.length = 0;
  let started = Date.now();
  const out = await trace("person", "add", "--what", "Готово по TST-171", "--done");
  let took = Date.now() - started;
  assert.ok(took >= 3500 && took < 6000, `took ${took} ms`);
  // С160: whose conversation this is, is not known — a trace is not written on a place that does not exist.
  assert.equal(out.exitCode, 1);
  assert.match(out.stderr, /Мост не отвечает.*след не записан/);
  assert.ok(calls.includes("conversationOf"), calls.join());
  // Not knowing the conversation, a case command says so and does not answer «no cases».
  started = Date.now();
  const list = await kase("team", "list");
  took = Date.now() - started;
  assert.ok(took < 6000, `took ${took} ms`);
  assert.equal(list.exitCode, 1);
  assert.match(list.stderr, /Мост не отвечает.*Это не «дел нет»/);
  assert.match((await trace("team", "find", "TST-171")).stdout, /Мост не отвечает.*не значит «нет»/);
});

// Review 12 (of 69773b5): with a working bridge everything is as in 4ad55eb. Only when the bridge is silent, the
// configured coordinator thread (the owner's) reads as the owner's view of every case, with one line saying so, and
// writes nothing that needs this conversation's place.
const SILENT_OWNER = "мост не ответил: показаны все дела, место этого разговора не определено";
test("review 12: a silent bridge — the coordinator thread reads every case with one line, writes nothing; others refuse", async () => {
  let mode = false;
  const { kase, trace, root } = await setup({ spaces: ROLES, hang: () => mode });
  const own = (await kase("owner", "open", "--title", "Дело владельца", "--space", "TST-180")).stdout.split("\n")[0];
  const group = (await kase("team", "open", "--title", "Дело группы")).stdout.split("\n")[0];
  assert.equal((await shown(kase, "owner", own)).chat, `tg:${OWNER}:0`);     // the bridge's key, as before
  await trace("owner", "add", "--what", "Готово по TST-180", "--done");
  const files = () => readdirSync(join(root, "local")).flatMap(d => readdirSync(join(root, "local", d)).map(f => readFileSync(join(root, "local", d, f), "utf8")));
  const before = JSON.stringify(files());
  mode = "all";
  const timed = async (run) => { const started = Date.now(); const r = await run(); return { ...r, ms: Date.now() - started }; };
  // Reading: every case, one line saying the place is not known.
  const show = await timed(() => kase("owner", "show", group));
  assert.equal(show.exitCode, 0, show.stderr);
  assert.equal(JSON.parse(show.stdout).bridge, SILENT_OWNER);
  for (const args of [["list"], ["list", "--all"], ["find", "Дело"], ["check"], ["check", "--all", "--waits"]]) {
    const r = await timed(() => kase("owner", ...args));
    assert.equal(r.exitCode, 0, `${args}: ${r.stderr}`);
    assert.ok(r.stdout.endsWith(`\n${SILENT_OWNER}`), `${args}: ${r.stdout}`);
    if (args[0] !== "check") assert.ok(r.stdout.includes(own) && r.stdout.includes(group), `${args}: ${r.stdout}`);
    assert.ok(r.ms < 6000, `${args}: ${r.ms} ms`);
  }
  const found = await trace("owner", "find", "TST-180");
  assert.ok(found.stdout.includes("Готово по TST-180") && found.stdout.endsWith(`\n${SILENT_OWNER}`), found.stdout);
  // Writing needs the place: refused, nothing written.
  for (const [run, label] of [[() => kase("owner", "open", "--title", "Новое"), "open"], [() => kase("owner", "set", own, "--note", "x"), "set"],
    [() => kase("owner", "deliver", own, "--text", "x"), "deliver"], [() => kase("owner", "close", own, "--result", "x"), "close"],
    [() => trace("owner", "add", "--what", "ещё", "--done"), "trace add"]]) {
    const r = await run();
    assert.equal(r.exitCode, 1, label);
    assert.match(r.stderr, /Мост не отвечает/, label);
  }
  // Another conversation: the refusal of review 11.
  assert.match((await kase("team", "show", group)).stderr, /Мост не отвечает.*Это не «дел нет»/);
  assert.equal(JSON.stringify(files()), before);
});

// Stand run of 266734c, scenario 2: a result in a private chat for a task with no case. Its trace keeps, as a note, the
// task key its text names first: the owner's trace find <key> finds it. A note is never a result of a case — no ready
// answer, no received, no done_unverified, no marker for a group; a group sees what it sees for a key nobody touched.
const LINKED = ROLES.replace("keys: [TST]", "keys: [TST]\n    links: [https://tracker.example/task/]");
const noted = root => lines(root).filter(t => t.kind === "result").map(t => [t.case ?? null, t.space ?? null, t.ref ?? null]);
test("a result with no case keeps the first task key as a note; an address first — no key; --space and a linked case as before", async () => {
  const { kase, trace, root } = await setup({ spaces: LINKED, members: {} });
  await trace("person", "add", "--what", "Готово по TST-8 и TST-14", "--done");
  await trace("person", "add", "--what", "Отчёт отправила", "--done");
  await trace("person", "add", "--what", "Обработана https://tracker.example/task/118; следующая задача TST-119", "--done");
  await trace("person", "add", "--what", "См. https://docs.example/a/TST-5, потом TST-6", "--done");
  await trace("person", "add", "--what", "Готово по TST-8", "--space", "TST-30", "--done");
  const id = (await kase("person", "open", "--title", "Сверка", "--space", "TST-31")).stdout.split("\n")[0];
  await trace("person", "add", "--what", "Готово", "--case", id, "--done");
  assert.deepEqual(noted(root), [[null, null, "TST-8"], [null, null, null], [null, null, null], [null, null, "TST-6"],
    [null, "TST-30", null], [id, null, null]]);
});

test("the owner finds a note by its key, the latest last; a group or a guest gets the answer for a key nobody touched", async () => {
  const { kase, trace } = await setup({ spaces: ROLES, members: {} });
  const strip = r => r.stdout.replace(/t-\d{8}-[0-9a-f]+/g, "t");
  const before = {};
  for (const who of ["team", "team2", "stranger", "foreign"]) before[who] = strip(await trace(who, "find", "TST-72"));
  await trace("person", "add", "--what", "Готово по TST-72", "--done");
  await trace("person", "add", "--what", "TST-72 отозван, снова в работе");
  await trace("person", "add", "--what", "Отчёт отправила", "--done");
  const owner = (await trace("owner", "find", "TST-72")).stdout.split("\n");
  assert.equal(owner.length, 2, owner.join("\n"));
  assert.match(owner[0], /сделано · TST-72 — Готово по TST-72 \[tg:21:/);
  assert.match(owner[1], /открыто · TST-72 — TST-72 отозван, снова в работе \[tg:21:/);
  assert.match((await trace("owner", "find", "TST-73")).stdout, /^Следов не найдено/);
  for (const who of Object.keys(before)) assert.equal(strip(await trace(who, "find", "TST-72")), before[who], who);
});

test("a case opened after a note of its task stays open, with no ready answer; an existing one is not touched by a note", async () => {
  const { kase, trace } = await setup({ spaces: LINKED, members: {} });
  await trace("person", "add", "--what", "Обработана https://tracker.example/task/118; следующая задача TST-119", "--done");
  await trace("person", "add", "--what", "Готово по TST-72", "--done");
  await trace("person", "add", "--what", "TST-72 отозван, снова в работе");
  for (const key of ["TST-119", "TST-72"]) {
    const id = (await kase("team", "open", "--title", "Сверка", "--space", key)).stdout.split("\n")[0];
    const card = await shown(kase, "team", id);
    assert.equal(card.state, "open", key);
    assert.equal(card.received, undefined, key);
    assert.ok(!JSON.stringify(card.traces).includes("в личке"), key);
    assert.ok(!(await trace("team", "find", key)).stdout.includes("сделано"), key);
    assert.ok(!(await kase("team", "check")).stdout.includes("можно ответить"), key);
  }
  // A case that exists already, of a place that cannot know of the private chat: a note leaves it as it is.
  const old = (await kase("team2", "open", "--title", "Сверка", "--space", "TST-90")).stdout.split("\n")[0];
  const out = await trace("stranger", "add", "--what", "Готово по TST-90", "--done");
  assert.ok(out.stdout.endsWith(NEUTRAL), out.stdout);
  const card = await shown(kase, "team2", old);
  assert.equal(card.state, "open");
  assert.equal(card.received, undefined);
});

test("a silent bridge: received is measured from the case's own place, not from an unknown one", async () => {
  let mode = false;
  const { kase, trace } = await setup({ spaces: ROLES, members: { [TEAM]: [PERSON] }, hang: () => mode });
  // The owner's own result in the owner's conversation: no «received» with the bridge, none without it.
  const own = (await kase("owner", "open", "--title", "Сверка владельца", "--space", "TST-21")).stdout.split("\n")[0];
  await trace("owner", "add", "--case", own, "--what", "Проверено", "--done");
  // A group's case whose result came in a private chat: received either way.
  const group = (await kase("team", "open", "--title", "Сверка группы", "--space", "TST-22")).stdout.split("\n")[0];
  await trace("person", "add", "--case", group, "--what", "Готово", "--done");
  assert.equal((await shown(kase, "owner", own)).received, undefined);
  const healthyGroup = (await shown(kase, "owner", group)).received;
  assert.match(healthyGroup, /итог получен лично/);
  mode = "all";
  const silentOwn = await shown(kase, "owner", own);
  assert.equal(silentOwn.bridge, SILENT_OWNER);
  assert.equal(silentOwn.received, undefined);
  assert.equal((await shown(kase, "owner", group)).received, healthyGroup);
});

// С122, the work result: «срок записан, а группа его не видит» (24.12).
const PRIVATE = /свадьб|дословно|секрет/i;
const told = ["add", "--what", "Вера рассказала про свадьбу, дословно: секрет", "--by", "Вера Секретова", "--topic", "секретная тема",
  "--outcome", "макет каталога: сдаём вариант 3", "--with", "Верой", "--due", "21 января"];

test("records of a case written in one millisecond keep the order they were written in", async () => {
  const data = { [FOREIGN]: "internal" }, { kase, trace, root } = await setup({ data });
  const id = (await kase("foreign", "open", "--title", "Согласовать срок макета", "--by", "Анна")).stdout.split("\n")[0];
  await trace("person", ...told, "--case", id);
  await trace("person", "add", "--what", "секрет: передумали", "--case", id);
  const dir = join(root, "local", "traces"), [name] = readdirSync(dir).filter(f => f.endsWith(".jsonl")), file = join(dir, name);
  const rows = readFileSync(file, "utf8").trim().split("\n").map(line => JSON.parse(line));
  writeFileSync(file, rows.map(row => JSON.stringify({ ...row, at: rows[0].at }) + "\n").join(""));
  assert.match(JSON.parse((await kase("foreign", "show", id)).stdout).received, /снова открыто/);
});

test("a work result told in a private chat: the group's case gets the result itself, nothing else of the conversation", async () => {
  const data = { [FOREIGN]: "internal" }, { kase, trace, root } = await setup({ data });
  const id = (await kase("foreign", "open", "--title", "Согласовать срок макета", "--by", "Анна")).stdout.split("\n")[0];
  await kase("foreign", "set", id, "--waiting-who", "Вера", "--waiting-back", "2030-01-01T10:00:00Z", "--schedule", "auto_a");
  assert.equal((await trace("person", ...told, "--case", id)).exitCode, 0);
  const shown = JSON.parse((await kase("foreign", "show", id)).stdout), check = (await kase("foreign", "check", "--here")).stdout;
  const found = (await trace("foreign", "find", "--case", id)).stdout;
  for (const text of [shown.received, check, found]) {
    assert.match(text, /макет каталога: сдаём вариант 3; с кем: Верой; срок: 21 января/); assert.doesNotMatch(text, PRIVATE);
  }
  assert.doesNotMatch(JSON.stringify(shown), PRIVATE);
  assert.match(shown.received, /назови его здесь.*не пересказывай и не цитируй/); assert.equal(shown.notSeen, undefined);
  // The date moved, and later the work was opened again: the last word is told, the earlier one is not lost.
  await trace("person", "add", "--outcome", "макет каталога: срок перенесён", "--due", "28 января", "--case", id);
  await trace("person", "add", "--what", "секрет: передумали", "--case", id);
  const later = JSON.parse((await kase("foreign", "show", id)).stdout).received;
  assert.match(later, /^Итог по делу есть: макет каталога: срок перенесён; срок: 28 января/); assert.match(later, /Раньше по этому делу: макет каталога: сдаём вариант 3/);
  assert.match(later, /снова открыто/); assert.doesNotMatch(later, PRIVATE);
  assert.match((await trace("foreign", "find", "--case", id)).stdout, /21 января — .*раньше по тому же делу/);
  // The wait is off: the check does not repeat it. The setting changed: the case stops showing it at once.
  await kase("foreign", "set", id, "--no-waiting");
  assert.doesNotMatch((await kase("foreign", "check", "--here")).stdout, /итог получен/);
  data[FOREIGN] = "chat";
  assert.doesNotMatch((await kase("foreign", "show", id)).stdout, /января|вариант/);
  assert.doesNotMatch(readFileSync(join(root, "local", "cases", `${id}.md`), "utf8"), /января|вариант/);
});

test("a work result with no case is found by its words, in the words of a question; what is closed does not help to find it", async () => {
  const { trace } = await setup({ data: { [FOREIGN]: "internal" } });
  await trace("person", ...told);
  await trace("owner", "add", "--what", "секрет владельца", "--outcome", "выезд на склад", "--due", "28 января");
  for (const q of [["макета", "каталога"], ["какой", "срок", "по", "каталогу"], ["каталог"], ["вера"]]) {
    const out = (await trace("foreign", "find", ...q)).stdout;
    assert.match(out, /рабочий итог: макет каталога/, q.join(" ")); assert.doesNotMatch(out, PRIVATE);
  }
  assert.doesNotMatch((await trace("foreign", "find", "каталог")).stdout, /склад/);
  for (const q of ["свадьба", "секретова", "тема"]) assert.match((await trace("foreign", "find", q)).stdout, /Следов не найдено/, q);
  assert.match((await trace("owner", "find", "каталог")).stdout, /Вера рассказала.*рабочий итог: макет/);   // the owner sees all
});

test("who may read a work result: the chat's setting in the bridge decides; no answer, no choice, an outsider — nothing", async () => {
  const dir = mkdtempSync(join(tmpdir(), "bb-cli-")), bin = join(dir, "bb"), before = process.env.BB_CLI;
  try {
    const seen = async (value, turn) => {
      writeFileSync(bin, `#!/bin/sh\n[ "$1 $2" = "telegram-projects check-data-access" ] && [ "$BB_THREAD_ID" = foreign ] && exit ${turn === "ours" ? 0 : 1}\nexit 1\n`, { mode: 0o755 });
      process.env.BB_CLI = bin;
      const { trace } = await setup({ data: value ? { [FOREIGN]: value, [TEAM]: value } : {} });
      await trace("person", ...told);
      return /21 января/.test((await trace("foreign", "find", "каталог")).stdout);
    };
    assert.equal(await seen("internal"), true);
    assert.equal(await seen("insiders", "ours"), true);
    assert.equal(await seen("insiders", "outsider"), false);
    for (const v of ["chat", "broken", undefined]) assert.equal(await seen(v, "ours"), false, String(v));
  } finally { if (before === undefined) delete process.env.BB_CLI; else process.env.BB_CLI = before; }
  // A group listed in employee.yml, its access not chosen: markers as before, no result. A person of the organization reads it, another does not.
  const { trace, kase } = await setup(), id = (await kase("team", "open", "--title", "Дело команды")).stdout.split("\n")[0];
  await trace("owner", ...told, "--case", id, "--done");
  const team = (await trace("team", "find", "--case", id)).stdout;
  assert.match(team, /сделано — есть в разговоре владельца/); assert.match(team, /Что именно решили, отсюда не видно/); assert.doesNotMatch(team, /января|вариант/);
  assert.match((await trace("person", "find", "каталог")).stdout, /21 января/);
  assert.match((await trace("stranger", "find", "каталог")).stdout, /только следы этого разговора/);
});

test("an old trace and a malformed one: no result is made up, the agent is told where to ask", async () => {
  const { root, kase, trace } = await setup({ data: { [TEAM]: "internal" } });
  const id = (await kase("team", "open", "--title", "Старое дело")).stdout.split("\n")[0];
  await trace("person", "add", "--what", "секрет: срок 14 января", "--case", id);
  const file = join(root, "local", "traces", readdirSync(join(root, "local", "traces"))[0]);
  const old = JSON.parse(readFileSync(file, "utf8").trim().split("\n").at(-1));
  for (const outcome of ["срок", 5, null, [], {}, { decided: 7 }, { with: "Вера" }]) writeFileSync(file, readFileSync(file, "utf8") + JSON.stringify({ ...old, id: "t-20261224-0000000" + Math.random(), outcome }) + "\n");
  const out = (await trace("team", "find", "--case", id)).stdout;
  assert.match(out, /Что именно решили, отсюда не видно: не додумывай, спроси об этом здесь/); assert.doesNotMatch(out, /рабочий итог|14 января|секрет|undefined/);
  assert.doesNotMatch((await kase("team", "show", id)).stdout, /14 января|undefined/);
});

test("--with and --due need --outcome; a long result is cut; the case's own commands leave it too", async () => {
  const { root, kase, trace } = await setup({ data: { [TEAM]: "internal" } });
  for (const a of [["--with", "Вера"], ["--due", "завтра"], ["--outcome", " "]]) assert.equal((await trace("person", "add", "--what", "ответ", ...a)).exitCode, 2, a.join(" "));
  await trace("person", "add", "--outcome", "я".repeat(500), "--with", "в".repeat(200), "--due", "с".repeat(90));
  const o = lines(root).at(-1).outcome;
  assert.deepEqual([o.decided.length, o.with.length, o.due.length], [200, 80, 40]);
  const id = (await kase("person", "open", "--title", "Личная сверка")).stdout.split("\n")[0];
  await kase("person", "set", id, "--note", "секретная заметка", "--outcome", "сверка склада: пересчёт", "--due", "12 января");
  await kase("person", "close", id, "--result", "секретный итог", "--outcome", "сверка склада: расхождений нет");
  const out = (await trace("team", "find", "сверка")).stdout;
  assert.match(out, /расхождений нет/); assert.match(out, /12 января.*раньше по тому же делу/); assert.doesNotMatch(out, PRIVATE); assert.doesNotMatch(out, /Личная/);
});

test("case check names the result of an open case too, and not a result older than the wait", async () => {
  const { kase, trace, command, root } = await setup({ data: { [FOREIGN]: "internal" } });
  const id = (await kase("foreign", "open", "--title", "Согласовать срок макета", "--by", "Анна", "--promise", "ответ завтра", "--schedule", "auto_a")).stdout.split("\n")[0];
  assert.match((await kase("foreign", "check", "--here")).stdout, /итога здесь не видно/);
  await trace("person", ...told, "--case", id);
  const check = (await kase("foreign", "check", "--here")).stdout;
  assert.match(check, /итог получен — макет каталога.*21 января/); assert.doesNotMatch(check, /итога здесь не видно/); assert.doesNotMatch(check, PRIVATE);
  // The group writes its own result down: the one from the private chat is not hidden by it.
  await kase("foreign", "set", id, "--outcome", "типография: выбрали Альфу");
  const shown = JSON.parse((await kase("foreign", "show", id)).stdout);
  assert.match(shown.received, /21 января.*Позже по этому делу записано: типография: выбрали Альфу — о том же предмете действует более позднее/); assert.equal(shown.notSeen, undefined);
  // The owner's overview: a result the group wrote itself did not come «from another group».
  const own = (await kase("team", "open", "--title", "Своё дело команды", "--promise", "ответ завтра")).stdout.split("\n")[0];
  await kase("team", "set", own, "--outcome", "склад: переезжаем");
  assert.equal(JSON.parse((await kase("owner", "show", own)).stdout).received, undefined);
  // The wait is off, another one begins: the old result is not told as its answer, taking a wait off opens nothing again.
  await kase("foreign", "set", id, "--waiting-who", "Вера", "--waiting-back", "2030-01-01T10:00:00Z");
  await kase("foreign", "set", id, "--no-waiting");
  await new Promise(done => setTimeout(done, 5));
  await kase("foreign", "set", id, "--waiting-who", "Пётр", "--waiting-what", "смета", "--waiting-back", "2030-01-01T10:00:00Z");
  const next = (await kase("foreign", "check", "--here")).stdout;
  assert.doesNotMatch(next, /итог получен/); assert.match(next, /итога здесь не видно/);
  const last = JSON.parse((await kase("foreign", "show", id)).stdout);
  assert.doesNotMatch(last.received, /снова открыто/); assert.match(last.notSeen, /^итог в received старше этого ожидания/);
  // The owner writes the result on the group's case: for the group it came from elsewhere.
  await kase("owner", "set", own, "--outcome", "склад: переезд отложен", "--due", "5 мая");
  assert.match(JSON.parse((await kase("team", "show", own)).stdout).notSeen ?? "", /итога здесь не видно/);   // access not chosen
  const third = (await kase("foreign", "open", "--title", "Третье дело", "--promise", "ответ завтра")).stdout.split("\n")[0];
  await kase("owner", "set", third, "--outcome", "склад: переезд отложен", "--due", "5 мая");
  assert.match(JSON.parse((await kase("foreign", "show", third)).stdout).received, /переезд отложен; срок: 5 мая \(получено через владельца/);
  // From the server's terminal no conversation is known: the result has a place of its own and opens by the data access.
  assert.equal((await command.run(["case", "set", own, "--outcome", "склад: ключи у Анны"], {})).exitCode, 0);
  assert.deepEqual(lines(root).findLast(t => t.outcome).place, { key: "terminal", kind: "other" });
  const closed = JSON.stringify([(await kase("team", "show", own)).stdout, (await trace("team", "find", "склад")).stdout]);
  assert.doesNotMatch(closed, /ключи|Анны/);   // access not chosen
  assert.equal((await command.run(["case", "set", third, "--outcome", "склад: ключи у Анны"], {})).exitCode, 0);
  assert.match(JSON.parse((await kase("foreign", "show", third)).stdout).received, /ключи у Анны/);   // access chosen
});

test("the task a closed result was written for is closed too; a task named by the result itself finds it", async () => {
  const { trace } = await setup({ data: { [FOREIGN]: "internal" } });
  await trace("person", ...told, "--space", "TST-7");
  await trace("person", "add", "--outcome", "упаковка: синяя", "--space", "https://t.me/c/555/77");
  for (const q of [["TST-7"], ["--space", "TST-7"], ["--space", "https://t.me/c/555/77"]]) assert.match((await trace("foreign", "find", ...q)).stdout, /Следов не найдено/, q.join(" "));
  assert.match((await trace("owner", "find", "TST-7")).stdout, /21 января/);
  await trace("person", "add", "--outcome", "TST-9: выпуск", "--due", "4 февраля");
  assert.match((await trace("foreign", "find", "TST-9")).stdout, /4 февраля/);
  assert.match((await trace("foreign", "find", "TST-90")).stdout, /Следов не найдено/);
  // A number of a date is not a task: a link that ends in it finds nothing.
  await trace("person", "add", "--outcome", "каталог сдаём 21 января");
  assert.match((await trace("foreign", "find", "--space", "https://t.example/items/21")).stdout, /Следов не найдено/);
});

test("a question as people write it finds the result; an outdated one brings the latest", async () => {
  const { trace, kase } = await setup({ data: { [FOREIGN]: "internal" } });
  await trace("person", "add", "--outcome", "ТЗ сайта: сдаём версию 2", "--due", "3 марта");
  for (const q of [["когда", "сайт?"], ["«сайт»"], ["когда готов сайт?"], ["срок", "ТЗ"]]) assert.match((await trace("foreign", "find", ...q)).stdout, /3 марта/, q.join(" "));
  // Words that say nothing of a subject offer nothing.
  assert.match((await trace("foreign", "find", "что", "с", "ней")).stdout, /Следов не найдено/);
  const id = (await kase("person", "open", "--title", "Личное дело")).stdout.split("\n")[0];
  await trace("person", "add", "--outcome", "каталог сдаём", "--due", "14 января", "--case", id);
  await trace("person", "add", "--outcome", "макет перенесли", "--due", "21 января", "--case", id);
  assert.match((await trace("foreign", "find", "каталог")).stdout, /14 января.*раньше по тому же делу[^\n]*\n.*макет перенесли.*21 января/);
  await trace("person", "add", "--outcome", "TST-9: выпуск", "--due", "2 июня", "--case", id);
  await trace("person", "add", "--outcome", "выпуск перенесли", "--due", "9 июня", "--case", id);
  assert.match((await trace("foreign", "find", "TST-9")).stdout, /2 июня[^\n]*\n.*9 июня/);
});

test("«only this chat» closes work results and leaves the markers of its own case; the owner is not sent to ask; writing asks no rights", async () => {
  const { trace, kase } = await setup({ data: { [TEAM]: "chat" } });
  const id = (await kase("team", "open", "--title", "Дело команды")).stdout.split("\n")[0];
  await trace("person", ...told, "--case", id, "--done");
  const shown = JSON.parse((await kase("team", "show", id)).stdout);
  assert.match(shown.received, /итог получен лично/); assert.doesNotMatch(JSON.stringify(shown), /января|вариант/);
  const plain = (await kase("team", "open", "--title", "Второе дело")).stdout.split("\n")[0];
  await trace("person", "add", "--what", "Готово", "--case", plain, "--done");
  assert.match(JSON.parse((await kase("team", "show", plain)).stdout).received, /отсюда не видно/);
  assert.doesNotMatch(JSON.parse((await kase("owner", "show", plain)).stdout).received, /отсюда не видно/);
  const dir = mkdtempSync(join(tmpdir(), "bb-cli-")), bin = join(dir, "bb"), log = join(dir, "log"), before = process.env.BB_CLI;
  try {
    writeFileSync(bin, `#!/bin/sh\necho "$2" >> ${log}\nexit 0\n`, { mode: 0o755 });
    process.env.BB_CLI = bin;
    const ours = await setup({ data: { [FOREIGN]: "insiders" } });
    await ours.trace("foreign", "add", "--what", "Готово");
    assert.equal(existsSync(log), false);
    await ours.trace("foreign", "find", "готово");
    assert.match(readFileSync(log, "utf8"), /check-data-access/);
  } finally { if (before === undefined) delete process.env.BB_CLI; else process.env.BB_CLI = before; }
});
