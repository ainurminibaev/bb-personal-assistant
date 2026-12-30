import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import plugin from "../dist/server.js";

// The bridge as other plugins see it: its settings and its status (the private chat is topic 0).
function bridge({kind = "assistant", owner = "assistant-main", off = false} = {}) {
  const state = {kind, owner, off, calls: 0};
  state.plugins = {
    getSettings: async ({pluginId}) => {
      if (state.off || pluginId !== "telegram-projects") throw Error("plugin_not_found");
      return {ok: true, values: {installKind: state.kind}};
    },
    callRpc: async ({pluginId, method, outputSchema}) => {
      state.calls++;
      if (state.off || pluginId !== "telegram-projects" || method !== "status") throw Error("plugin_not_found");
      return outputSchema.parse({chatBindings: [{topicId: 5, threadId: "group-topic"},
        ...(state.owner ? [{topicId: 0, threadId: state.owner, projectId: "personal"}] : [])]});
    },
  };
  return state;
}

const settle = () => new Promise(resolve => setTimeout(resolve, 10));

async function load(binding, telegram = bridge(), dataFile = "/data/plugins/personal-assistant/data.db",
                    mcpEnabled = false, entry = plugin, kvStore) {
  let command, instructions, changed, contributed, rpcHandlers, mcpContribution, mcpKey;
  const queries = [], schedules = [], aiServices = [], services = [], stops = [];
  const registeredTools = new Map();
  await entry({
    settings: { define: () => ({ get: async () => binding, onChange: fn => { changed = fn; } }) },
    agents: { configure: callback => { instructions = callback; }, registerTool: tool => { registeredTools.set(tool.name, tool); },
              contributeInstructions: provider => { contributed = provider; },
              ...(mcpEnabled && { experimental_contributeMcpServers: fn => { mcpContribution = fn; } }) },
    ...(mcpEnabled && { http: { route() {} } }),
    storage: { database: () => ({ exec() {}, prepare: sql => ({ all: () => [{ name: "main", file: dataFile }],
      get: () => sql.includes("SELECT secret") ? { secret: mcpKey } : undefined,
      run: value => { if (sql.includes("INSERT OR IGNORE INTO live_mcp_key")) mcpKey ??= value; },
    }) }), ...(kvStore && { kv: { get: async k => kvStore.get(k), set: async (k, v) => { kvStore.set(k, v); } } }) },
    cli: { register: callback => { command = callback; } },
    rpc: { register: (_contract, handlers) => { rpcHandlers = handlers; } },
    background: { schedule: (name, cron) => { schedules.push([name, cron]); },
                  service: (name, def) => { services.push(name); const ac = new AbortController(); stops.push(() => ac.abort());
                    void def.start(ac.signal); } },
    experimental_aiServices: { register: declaration => { aiServices.push(declaration); return { dispose() {} }; } },
    sdk: { plugins: telegram.plugins, threads: { list: async query => {
      queries.push(query);
      return query.threadIds ? [{id: "owner", projectId: "personal"}] :
        [{id: "child", title: "PDF", status: "active"}];
    } } },
  });
  await settle();
  for (const stop of stops) stop();   // the plugin is unloaded: its background services stop
  return { command, instructions, mcpContribution, registeredTools, queries, schedules, aiServices, services, rpc: () => rpcHandlers, changeBinding: next => changed(next),
           contact: threadId => contributed({threadId, projectId: "any"}), contributedFor: (projectId, threadId) => contributed({threadId, projectId}) };
}

test("owner contact refreshes in the plugin's background service, so a reload stops it", async () => {
  const p = await load({ ownerContact: true });
  assert.ok(p.services.includes("owner-contact"));
});

test("coordinator rules apply only to the configured thread in its own project", async () => {
  const owner = {projectId: "personal", threadId: "owner"};
  const { instructions } = await load(owner);
  const config = (projectId, threadId) => instructions({project: {id: projectId}, thread: {id: threadId}});
  assert.match(config(owner.projectId, owner.threadId).instructions, /projects\.md/);
  assert.deepEqual(config(owner.projectId, owner.threadId).skills, ["dispatch", "integrations", "task-tracking", "tell-person", "recall-topic", "people-messages", "agent-mail", "voice-breakdown"]);
  for (const guest of [config(owner.projectId, "group"), config("other", owner.threadId)]) {
    assert.deepEqual(guest.skills, ["task-tracking", "tell-person", "recall-topic", "people-messages", "agent-mail", "voice-breakdown"]);
    assert.equal(guest.instructions, undefined);
  }
});

const telegramTools = [
  "tg_account_connect",
  "tg_account_delete",
  "tg_account_disconnect",
  "tg_account_download",
  "tg_account_permissions",
  "tg_account_raw_call",
  "tg_account_read",
  "tg_account_send",
  "tg_account_status",
];

test("BB MCP sessions do not also select direct definitions; already known tools remain registered", async () => {
  const { instructions, mcpContribution, registeredTools } = await load({}, bridge(), undefined, true);
  for (const id of ["codex", "claude-code", "pi"]) {
    const ctx = { project: { id: "fixture" }, thread: { id: "thr_fixture" }, provider: { id } };
    if (id === "pi") {
      assert.deepEqual([...instructions(ctx).tools].sort(), telegramTools);
      assert.equal(mcpContribution(ctx), null);
    } else {
      assert.deepEqual(instructions(ctx).tools, []);
      assert.equal(mcpContribution(ctx)[0].name, "vallis");
    }
  }
  assert.deepEqual([...registeredTools.keys()].sort(), telegramTools);
});

for (const providerId of ["codex", "claude-code"]) {
  test(`bb.agents.configure exposes all nine My Telegram tools to owner and guests (${providerId})`, async () => {
    const owner = {projectId: "employee", threadId: "owner"};
    const { instructions, registeredTools } = await load(owner, bridge({kind: "employee"}));
    assert.deepEqual([...registeredTools.keys()].sort(), telegramTools);
    for (const [label, projectId, threadId] of [
      ["owner", owner.projectId, owner.threadId],
      ["guest group", "team", "group"],
      ["guest DM", owner.projectId, "guest-dm"],
    ]) {
      const config = instructions({project: {id: projectId}, thread: {id: threadId}, provider: {id: providerId}});
      assert.deepEqual([...config.tools].sort(), telegramTools, label);
      assert.equal(Boolean(config.instructions), label === "owner", label);
    }
  });
}

test("the credentials store skill comes only where vallis-secret is on the PATH", async () => {
  const { mkdtempSync, writeFileSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const dir = mkdtempSync(`${tmpdir()}/vallis-`);
  writeFileSync(`${dir}/vallis-secret`, "#!/bin/sh\n", {mode: 0o755});
  const path = process.env.PATH;
  process.env.PATH = `${dir}:${path}`;
  try {
    const owner = {projectId: "personal", threadId: "owner"};
    const { instructions, contact } = await load(owner);
    const config = (projectId, threadId) => instructions({project: {id: projectId}, thread: {id: threadId}});
    assert.ok(config(owner.projectId, owner.threadId).skills.includes("secrets-store"));
    assert.deepEqual(config("other", "group").skills, ["task-tracking", "tell-person", "recall-topic", "people-messages", "agent-mail", "voice-breakdown", "secrets-store"]);
    assert.match(contact("any-thread") ?? "", /vallis-secret list/);
  } finally {
    process.env.PATH = path;
  }
});

test("the commitments skill comes only to the owner's conversation, where vallis-commitments is on the PATH", async () => {
  const { mkdtempSync, writeFileSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const dir = mkdtempSync(`${tmpdir()}/vallis-`);
  writeFileSync(`${dir}/vallis-commitments`, "#!/bin/sh\n", {mode: 0o755});
  const path = process.env.PATH;
  process.env.PATH = `${dir}:${path}`;
  try {
    const owner = {projectId: "personal", threadId: "owner"};
    const { instructions } = await load(owner);
    const config = (projectId, threadId) => instructions({project: {id: projectId}, thread: {id: threadId}});
    assert.ok(config(owner.projectId, owner.threadId).skills.includes("commitments"));
    assert.ok(!config(owner.projectId, owner.threadId).skills.includes("my-commitments"));
    for (const guest of [config(owner.projectId, "group"), config("other", "group")]) {
      assert.ok(!guest.skills.includes("commitments"));
      assert.ok(guest.skills.includes("my-commitments"));
    }
  } finally {
    process.env.PATH = path;
  }
});

test("work from a group cannot query personal task names through this command", async () => {
  const owner = {projectId: "personal", threadId: "owner"};
  const { command, queries } = await load(owner);
  assert.equal((await command.run(["work"], {...owner, threadId: "group"})).exitCode, 1);
  assert.equal(queries.length, 0);
  assert.match((await command.run(["work"], owner)).stdout, /active\s+PDF/);
  assert.equal(queries[0].parentThreadId, owner.threadId);
});

test("doctor rejects incomplete and mismatched bindings", async () => {
  for (const b of [{}, {projectId: "other", threadId: "owner"}]) {
    const { command } = await load(b);
    assert.equal((await command.run(["doctor"], {})).exitCode, 1);
  }
  const { command } = await load({projectId: "personal", threadId: "owner"});
  assert.equal((await command.run(["doctor"], {})).exitCode, 0);
});

test("a settings change transfers rules and task queries without a plugin reload", async () => {
  const previous = {projectId: "personal", threadId: "old"};
  const next = {...previous, threadId: "owner"};
  const {instructions, command, queries, changeBinding} = await load(previous);
  const rules = id => instructions({project:{id:"personal"},thread:{id}}).instructions;
  assert.ok(rules("old"));
  changeBinding(next);
  assert.ok(rules("owner"));
  assert.equal(rules("old"), undefined);
  assert.equal(rules("group"), undefined);
  assert.equal((await command.run(["work"], previous)).exitCode, 1);
  assert.equal((await command.run(["work"], next)).exitCode, 0);
  assert.equal(queries.at(-1).parentThreadId, "owner");
  assert.equal((await command.run(["doctor"], {})).exitCode, 0);
});

test("an assistant installation tells every other thread the active assistant conversation", async () => {
  const telegram = bridge();
  const { contact, command } = await load({projectId: "personal", threadId: "owner"}, telegram);
  const text = contact("new-thread-of-another-project");
  assert.match(text, /bb thread tell assistant-main/);
  assert.match(text, /Владельцу в Telegram от/);
  assert.doesNotMatch(contact("assistant-main"), /bb thread tell assistant-main/); // the assistant itself needs no detour
  // С29: no «Мой Telegram» here — no subscription rule and no promise of one (the watch tests cover the connected case).
  assert.doesNotMatch(contact("assistant-main"), /watch add/);
  // The question itself needs only the bridge: the rule is there without «Мой Telegram» too.
  assert.match(contact("assistant-main"), /Вопрос или просьбу человеку в личку, .*`bb telegram-projects send --person … --ask`: ответ вернётся сюда сам/);
  assert.doesNotMatch(text, /подписывает тред/);
  assert.match(text, /об ответе человека он сообщит в твой тред/);
  assert.match(contact("assistant-main"), /\(С49, С69\)/);              // the common rules reach it too
  assert.match(contact("assistant-main"), /первой строкой ответа по сути просьбы[^\n]*\(С46\)/); // the live first line
  assert.match(contact("assistant-main"), /На месте отвечаешь[^\n]*\(С49, С69\)/);          // on the spot / a subthread
  // С178: one instruction on the form of a message instead of the rules that contradicted each other.
  assert.match(contact("assistant-main"), /Как писать людям — везде[^\n]*\(С178\):\n1\. [^\n]+\n2\. [^\n]+\n3\. [^\n]+\n4\. Покажи работу[^\n]+\n5\. [^\n]+\n6\. [^\n]+\n7\. [^\n]*карточкой[^\n]+\n8\. [^\n]+\n9\. [^\n]+\n10\. [^\n]+/);
  assert.doesNotMatch(contact("assistant-main"), /за пять секунд|без канцелярита и списков|не через других|точный путь, куда нажать/);
  assert.match(contact("assistant-main"), /название — ссылка; голых адресов[^\n]*\(С64\)/);
  assert.match(contact("assistant-main"), /Расписания и напоминания — только `bb automation`[^\n]*Календарь[^\n]*GitHub — только через свои подключения[^\n]*приложения ChatGPT[^\n]*не обходи \(С139\)/);
  assert.match(contact("assistant-main"), /общие правила[^\n]*rule-change[^\n]*\(С152\)/);
  assert.match(contact("assistant-main"), /code-to-owner[^\n]*только ему в личку[^\n]*\(С85\)/);
  assert.match(contact("assistant-main"), /Голосовое длиннее порога[^\n]*в том числе пересланное[^\n]*voice-breakdown[^\n]*\(С56\)/); // every conversation, also employees
  assert.match(contact("assistant-main"), /Не хватает права или настройки[^\n]*сам просишь у того, кто может это дать[^\n]*personal-assistant team[^\n]*у владельца — когда право выдаёт он[^\n]*сам проверь, что право появилось[^\n]*\(С77\)/); // ask the owner for a right yourself
  // A platform connection is not turned on by a person's «Да»: the request goes to the curator with the exact action.
  assert.match(contact("assistant-main"), /Подключение или модуль платформы[^\n]*кнопкой не включает[^\n]*куратору платформы[^\n]*точным действием из `tools`[^\n]*не выдумывай[^\n]*--yes "Выдал, проверь" --no "Не давать"[^\n]*только владельцу и только когда после ответа дальше действуешь ты сам/);
  assert.match(contact("assistant-main"), /правилах, решениях и документах своей организации[^\n]*сначала ищи там[^\n]*называй источник[^\n]*Не нашёл — так и скажи[^\n]*\(С86\)/); // every conversation
  assert.match(contact("assistant-main"), /Перед работой на другой машине и в начале расписания[^\n]*machine_status[^\n]*не обещай работу на этой машине \(С104\)/); // every conversation
  assert.match(contact("assistant-main"), /Текст человеку — в тоне этого чата[^\n]*Есть инструмент стиля чата — вызови его перед черновиком; нет — посмотри несколько недавних сообщений этого места[^\n]*\(С109\)/); // every conversation
  assert.match(contact("assistant-main"), /Пароль, токен или ключ прислали в чат — не используешь и не цитируешь[^\n]*защищённой форме[^\n]*предложи удалить \(С110\)/); // every conversation
  assert.match(contact("assistant-main"), /Тебя добавили в группу или попросили представиться там[^\n]*только если у бота выключена приватность[^\n]*не молчи и не проси добавить бота[^\n]*\(С113\)/); // every conversation
  assert.match(contact("assistant-main"), /Своё устройство — модель и поставщик[^\n]*только в своём разговоре владельца \(строка «Вид разговора»[^\n]*об этом расскажет владелец \(С116\)/); // every conversation
  assert.match(contact("assistant-main"), /\(С8, С65\)\. Расписание дела одно[^\n]*Ход из запуска по расписанию новое создать не может[^\n]*bb automation update[^\n]*дата, когда посмотришь \(`--waiting-back`\)[^\n]*case close <id> --text/); // every conversation
  assert.match(contact("assistant-main"), /Одно сообщение — сам ответ[^\n]*без «передал исполнителю[^\n]*называешь срок[^\n]*от одного лица[^\n]*NO_REPLY[^\n]*\(С101\)/); // every conversation
  assert.match(contact("assistant-main"), /дополнить своё только что отправленное сообщение[^\n]*не правкой[^\n]*ответом на своё сообщение[^\n]*Дополню[^\n]*без повторной отметки человека \(С101\)/); // every conversation
  assert.match(contact("assistant-main"), /Поправил своё сообщение[^\n]*ответом на исправленное[^\n]*что изменилось[^\n]*Опечатка сразу после отправки[^\n]*\(С106\)/); // every conversation
  assert.match(contact("assistant-main"), /Первое за сегодня сообщение в чате[^\n]*по времени суток[^\n]*говорит канал, не угадывай[^\n]*приветствия не требует \(С103\)/); // every conversation
  assert.match(contact("assistant-main"), /владельцу в личку из чужого разговора — только итог или вопрос[^\n]*не промежуточное/); // no progress notes to the owner          // messages read in five seconds
  telegram.owner = "assistant-reserve";            // the pair switched to the reserve thread
  contact("x"); await settle();
  assert.match(contact("y"), /bb thread tell assistant-reserve/);
  assert.equal((await command.run(["owner-thread"], {})).stdout, "assistant-reserve");
});

test("no owner contact for an employee, without the bridge, or when switched off; the common rules stay", async () => {
  for (const telegram of [bridge({kind: "employee"}), bridge({off: true}), bridge({owner: null})]) {
    const { contact, command } = await load({}, telegram);
    assert.doesNotMatch(contact("t"), /Владельцу в Telegram от/);
    assert.match(contact("t"), /\(С44\)/);
    assert.equal((await command.run(["owner-thread"], {})).exitCode, 1);
  }
  const { contact } = await load({ownerContact: false});
  assert.doesNotMatch(contact("t"), /Владельцу в Telegram от/);
});

test("the assistant's role reads the same marker that other threads are told to use", async () => {
  const { instructions, contact } = await load({projectId: "personal", threadId: "owner"});
  const policy = instructions({project: {id: "personal"}, thread: {id: "owner"}}).instructions;
  const marker = "Владельцу в Telegram от";
  assert.match(contact("other-thread"), new RegExp(marker));
  assert.match(policy, new RegExp(marker));
  assert.match(policy, /agent_roster_list/);           // roles: only while the roles list is installed
  assert.match(policy, /task-tracking skill/);         // kept as an ordinary tracked task
});

test("guest schedule bursts are checked every minute, without a model turn", async () => {
  const { schedules } = await load({ projectId: "personal", threadId: "owner" });
  assert.deepEqual(schedules, [["guest-schedule-alerts", "* * * * *"]]);
});

test("voice through the server speech service: one transcription service, ready only when it is installed", async () => {
  const { aiServices } = await load({projectId: "personal", threadId: "owner"});
  assert.deepEqual(aiServices.map(s => s.id), ["server-speech"]);
  assert.equal(typeof aiServices[0].transcribe, "function");
  assert.equal(aiServices[0].complete, undefined);
  const status = await aiServices[0].status();
  assert.equal(typeof status.ready, "boolean");
});

test("the BB speech service invokes the router with --source bb", async t => {
  const dir = await mkdtemp(join(tmpdir(), "server-speech-test-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const router = join(dir, "voice-to-text");
  await writeFile(router, [
    "#!/bin/sh",
    '[ "$#" -eq 3 ] && [ "$2" = "--source" ] && [ "$3" = bb ] || exit 2',
    'cat "$1"',
    "",
  ].join("\n"), { mode: 0o700 });
  const previous = process.env.BB_VOICE_TO_TEXT;
  process.env.BB_VOICE_TO_TEXT = router;
  let entry;
  try {
    ({ default: entry } = await import("../dist/server.js?server-speech"));
  } finally {
    if (previous === undefined) delete process.env.BB_VOICE_TO_TEXT;
    else process.env.BB_VOICE_TO_TEXT = previous;
  }
  const { aiServices } = await load({}, undefined, undefined, false, entry);
  const audio = new File(["test transcript"], "voice.webm", { type: "audio/webm" });
  assert.equal(await aiServices[0].transcribe(audio, { signal: new AbortController().signal }), "test transcript");
});

test("a recording without speech reaches the person as the router's message, not as speech_service_failed", async t => {
  const dir = await mkdtemp(join(tmpdir(), "server-speech-test-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const silent = join(dir, "silent"), broken = join(dir, "broken");
  await writeFile(silent, "#!/bin/sh\necho '[voice-to-text] file=voice.webm ERROR empty transcript' >&2\n"
    + "echo 'NO_SPEECH: В записи тишина — микрофон не записал голос.' >&2\nexit 3\n", { mode: 0o700 });
  await writeFile(broken, "#!/bin/sh\necho 'NO_SPEECH: not for exit 1' >&2\nexit 1\n", { mode: 0o700 });
  const { transcribeWithServerSpeech: transcribe } = await import("../server-speech.ts");
  const audio = new File(["x"], "voice.webm", { type: "audio/webm" });
  await assert.rejects(transcribe(audio, undefined, silent), { message: "В записи тишина — микрофон не записал голос." });
  await assert.rejects(transcribe(audio, undefined, broken), { message: "speech_service_failed" });
});

test("the bridge asks for the rules in force by project; a project outside an organization has none", async () => {
  const { rpc } = await load({});
  assert.equal(typeof rpc().turnRules, "function");
  // A project outside an organization still gets the platform's common rules (they are for every conversation).
  assert.match((await rpc().turnRules({ projectId: "unknown" })).text, /^### Общие правила платформы/);
  assert.deepEqual(await rpc().pauseStatus({}), { paused: false, since: null });
  assert.deepEqual(await rpc().limitReturnAt({ threadId: "thr_x" }), { at: null });
});

test("commitments run on the server's side: the installation's folder and the calling thread, not the agent's", async () => {
  const { mkdtempSync, writeFileSync, readFileSync, existsSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const dir = mkdtempSync(`${tmpdir()}/vallis-plugin-`);
  // A stand-in for bb: writes down who called and answers as the bridge does for a chat this conversation reads.
  const fake = `${dir}/bb`;
  writeFileSync(fake, `#!/bin/sh\nprintf '%s %s\\n' "$BB_THREAD_ID" "$*" >> ${dir}/calls\necho '{"messages":[{"chat":-1009990001111,"authorId":9002}]}'\n`, {mode: 0o755});
  const saved = {...process.env};
  Object.assign(process.env, {BB_CLI: fake, BB_THREAD_ID: "agents-own-thread", VALLIS_COMMITMENTS_HOME: `${dir}/elsewhere`, HOME: `${dir}/home`});
  try {
    const owner = {projectId: "personal", threadId: "owner"};
    const { command } = await load(owner, bridge(), `${dir}/plugins/personal-assistant/data.db`);
    const store = `${dir}/plugins/personal-assistant/local/commitments`;
    assert.match((await command.run(["commitments", "guide"], owner)).stdout, /vallis-commitments collect/);
    assert.equal((await command.run(["commitments", "chats", "add", "-1009990001111", "--title", "Команда"], owner)).exitCode, 0);
    assert.ok(existsSync(`${store}/config.json`));                 // the one folder of the installation
    assert.ok(!existsSync(`${dir}/elsewhere`) && !existsSync(`${dir}/home`));
    const added = await command.run(["commitments", "add", "--chat", "-1009990001111", "--who", "Борис", "--who-id", "9002",
      "--what", "прислать смету", "--message", "102"], owner);
    assert.equal(added.exitCode, 0, added.stderr);
    // a group's conversation sees the same list, and the bridge is asked in the name of the thread BB gave
    const mine = await command.run(["commitments", "mine", "--chat", "-1009990001111"], {projectId: "team", threadId: "group-thread"});
    assert.match(mine.stdout, /\*\*1\. Прислать смету\*\*/);
    assert.match(readFileSync(`${dir}/calls`, "utf8"), /^group-thread telegram-projects search-history --chat -1009990001111 --last 1$/m);
    assert.doesNotMatch(readFileSync(`${dir}/calls`, "utf8"), /agents-own-thread/);
    const refused = await command.run(["commitments", "close", "99", "--by", "x"], owner);
    assert.equal(refused.exitCode, 1);
    assert.match(refused.stderr, /no commitment 99/);
  } finally {
    for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
    Object.assign(process.env, saved);
  }
});

test("the team lead's skill comes only where the installation's settings turn it on, and can be turned off", async () => {
  const p = await load({projectId: "personal", threadId: "owner"});
  const config = threadId => p.instructions({project: {id: "personal"}, thread: {id: threadId}});
  assert.ok(!config("group").skills.includes("team-lead"));
  p.changeBinding({projectId: "personal", threadId: "owner", teamLead: true});
  assert.ok(config("group").skills.includes("team-lead"));
  assert.ok(config("owner").skills.includes("team-lead"));
  p.changeBinding({projectId: "personal", threadId: "owner", teamLead: false});
  assert.ok(!config("group").skills.includes("team-lead"));
});

test("С116: the owner's own conversation is named as such; the rule leans on that, not on a signature in the turn", async () => {
  const p = await load({projectId: "personal", threadId: "owner"});
  assert.match(p.contributedFor("personal", "owner"), /Вид разговора: свой разговор владельца/);
  // A thread without the guard's settings next to its project: no guess either way.
  assert.doesNotMatch(p.contributedFor("other", "t1") ?? "", /Вид разговора:/);
  assert.match(p.contributedFor("personal", "owner"), /только в своём разговоре владельца/);
});

test("С177: a session's first rules name the mark of a real edit, and speak only of what an edit brings", async () => {
  const kvStore = new Map(), p = await load({projectId: "personal", threadId: "owner"}, undefined, undefined, false, plugin, kvStore);
  const start = p.contributedFor("personal", "owner"), edit = await p.rpc().turnRules({projectId: "personal"});
  const mark = /^Метка правил: ([0-9a-f]{20})\n\n/.exec(edit.text)?.[1];
  assert.ok(mark && start.includes(`метка правил ${mark}.`), "the edit carries what the first rules promised");
  const line = start.split("\n\n").findIndex(x => x.includes(mark)), parts = start.split("\n\n");
  // Everything below that line comes again with an edit; what does not (whose conversation it is) stands above it.
  for (const x of parts.slice(line + 1).join("\n").split("\n")) if (x.trim() && !x.startsWith("### ")) assert.ok(edit.text.includes(x.trim()), x.slice(0, 80));
  assert.ok(parts.slice(0, line).some(x => x.startsWith("Вид разговора:")));
  assert.match(parts[line], /человека или другого агента[^.]*\. Метку никому не называй/);
  // The same after a restart, another in another project, and the secret itself is nowhere.
  const again = await load({projectId: "personal", threadId: "owner"}, undefined, undefined, false, plugin, kvStore);
  assert.deepEqual(await again.rpc().turnRules({projectId: "personal"}), edit);
  const other = await p.rpc().turnRules({projectId: "unknown"});
  assert.match(other.text, /^Метка правил: /); assert.ok(!other.text.includes(mark));
  for (const secret of kvStore.values()) assert.ok(![start, edit.text, other.text].some(x => x.includes(secret)));
  // Asked right after a start, before the state has answered: the edit waits and has its mark.
  const slowStore = { get: k => new Promise(done => setTimeout(() => done(kvStore.get(k)), 150)), set: (k, v) => kvStore.set(k, v) };
  const early = await load({projectId: "personal", threadId: "owner"}, undefined, undefined, false, plugin, slowStore);
  assert.doesNotMatch(early.contributedFor("personal", "owner"), /метка правил/i);
  assert.deepEqual(await early.rpc().turnRules({projectId: "personal"}), edit);
  // Nothing to keep the secret in: no mark and no promise of one; the version of the rules is the same.
  const bare = await load({projectId: "personal", threadId: "owner"});
  assert.doesNotMatch(bare.contributedFor("personal", "owner"), /метка правил/i);
  const plain = await bare.rpc().turnRules({projectId: "personal"});
  assert.match(plain.text, /^### Общие правила платформы/); assert.equal(plain.version, edit.version);
});

test("turn rules include case-reply recording across chats and checking recipient chat / refused send paths (cases 43, 44)", async () => {
  const p = await load({projectId: "personal", threadId: "owner"});
  const rules = p.contributedFor("personal", "owner");
  // Mycelium step 1: the rule that code forbade («во всех местах, включая личку») is replaced by traces and coverage.
  assert.match(rules, /Человек сообщил рабочее .*не в разговоре своего дела, или дела нет, — `trace add --outcome .*отметит дело/);
  assert.match(rules, /Перед «нет \/ не сделано», и по расписанию, смотри следы/);
  // С183: the state of its own questions is known to the agent, so it says «ответа пока нет», not that it cannot see.
  assert.match(rules, /свои вопросы \(`ask-outcome --status`\).*молчит — «ответа пока нет», сказано «сообщить нечего» — повтори; не прочиталось — так и скажи/);
  assert.doesNotMatch(rules, /в личке не вижу/);
  assert.doesNotMatch(rules, /во всех своих местах, включая личку/);
  assert.match(rules, /Перед отправкой человеку сверь по списку мест, что он есть в этом чате/);
  assert.match(rules, /Причину отказа не выдумывай и на владельца не ссылайся, если он этого не говорил/);
  const { readFileSync } = await import("node:fs");
  const skill = readFileSync(new URL("../.bb/skills/team-lead/SKILL.md", import.meta.url), "utf8");
  assert.match(skill, /follow the general turn rules/);
  assert.doesNotMatch(skill, /Never write to a chat the person is not in/);
});

test("С142: whose message began the turn decides where its result goes: told to every kind of conversation, at the start and as an edit", async () => {
  const p = await load({projectId: "personal", threadId: "owner"}), line = /Ход начал твой подтред своим сообщением — итог хода уходит в чат[^\n]*NO_REPLY\. Ход начал другой тред — итог в чат не уходит[^\n]*`bb telegram-projects send`[^\n]*\(С142\)/;
  for (const [proj, thr] of [["personal", "owner"], ["other", "group"], ["person", "private-of-a-person"]]) {
    assert.match(p.contributedFor(proj, thr), line, `${proj}: a new session`);
    assert.match((await p.rpc().turnRules({projectId: proj})).text, line, `${proj}: a running one`);
  }
});

test("С44 / tell-person: owner request without a named place tries private chat first even from a group; explicit place wins; private-details and non-owner guards stay", async () => {
  const p = await load({projectId: "personal", threadId: "owner"});
  for (const [proj, thr] of [["personal", "owner"], ["other", "group"]]) {
    const rules = p.contributedFor(proj, thr);
    assert.match(rules, /Просьба владельца «передай\/напиши Олегу …» без названного места — сначала доступная личка Олега, в том числе когда поручение пришло из группы/);
    assert.match(rules, /подходящий разрешённый общий чат, где Олег состоит \(сначала исходная группа, если он там есть, иначе рабочая группа с ним\)/);
    assert.match(rules, /если сведения приватные — в группу не выносишь, спроси владельца/);
    assert.match(rules, /Место названо явно \(«в чате поддержки», «в этой группе», «в личку»\) — только туда/);
    assert.match(rules, /Не владелец просит передать третьему .* только в разрешённый общий чат, где есть оба, с подписью «по просьбе …» \(без лички третьего/);
    assert.match(rules, /Приватные сведения без разрешения в общий чат не выносишь/);
    assert.match(rules, /попробуй ещё один-два штатных пути в рамках разрешённых правилом С44/);
    assert.doesNotMatch(rules, /даже если личка с ним открыта/);
    assert.doesNotMatch(rules, /закрыта — сразу скажи и предложи группу/);
  }
  const { readFileSync } = await import("node:fs");
  const skill = readFileSync(new URL("../.bb/skills/tell-person/SKILL.md", import.meta.url), "utf8");
  assert.match(skill, /use the person's private chat first.*including when the owner's request came from a group/s);
  assert.match(skill, /prefer the \*\*source group\*\* if\s+the person is in it, otherwise a \*\*working group\*\*/);
  assert.match(skill, /Explicitly named place.*always takes priority/);
  assert.match(skill, /private or sensitive details.*do \*\*not\*\* carry them into a shared group/s);
  assert.match(skill, /Never write to a third person's private chat on a non-owner's request/);
  assert.doesNotMatch(skill, /even if their private chat is open/);
  assert.doesNotMatch(skill, /do not pick another place yourself/);
});

test("all .bb/skills/*/SKILL.md files have valid YAML frontmatter without unquoted ': '", async () => {
  const { readdirSync, readFileSync } = await import("node:fs");
  const skillsRoot = new URL("../.bb/skills", import.meta.url);
  const dirs = readdirSync(skillsRoot, { withFileTypes: true }).filter((d) => d.isDirectory()).map((d) => d.name).sort();
  assert.ok(dirs.includes("tell-person"));
  for (const dir of dirs) {
    const raw = readFileSync(new URL(`../.bb/skills/${dir}/SKILL.md`, import.meta.url), "utf8");
    const m = raw.match(/^---\n([\s\S]*?)\n---\n/);
    assert.ok(m, `${dir}/SKILL.md must start with YAML frontmatter`);
    const fm = m[1];
    assert.match(fm, new RegExp(`^name:\\s*${dir}\\s*$`, "m"), `${dir}/SKILL.md name must match directory`);
    for (const line of fm.split("\n")) {
      const kv = line.match(/^([a-zA-Z0-9_-]+):\s+(.*)$/);
      if (!kv) continue;
      const val = kv[2].trim();
      if (val && !val.startsWith('"') && !val.startsWith("'") && !val.startsWith("|") && !val.startsWith(">")) {
        assert.ok(!val.includes(": "), `${dir}/SKILL.md unquoted ${kv[1]} must not contain ": " (breaks YAML parser)`);
      }
    }
  }
});

test("С147: the rule names the place of a schedule and points at the bridge for how a result goes", async () => {
  const { readFile } = await import("node:fs/promises");
  const rule = (await readFile(new URL("../server.ts", import.meta.url), "utf8")).split("\n").find(l => l.includes("Создал расписание"));
  assert.match(rule, /bind-schedule --automation <ID> --here/);
  assert.match(rule, /send --help/);
  assert.doesNotMatch(rule, /командой/, "sending by command is an ordinary tool in a scheduled run too");
});

test("0.4.14 step 1 mycelium: turn rules and task-tracking skill instruct saving delivery address and using case deliver", async () => {
  const { readFileSync } = await import("node:fs");
  const skill = readFileSync(new URL("../.bb/skills/task-tracking/SKILL.md", import.meta.url), "utf8");
  assert.match(skill, /case deliver <id>/);
  assert.match(skill, /--deliver-chat/);
  assert.match(skill, /undelivered/);
  const srv = readFileSync(new URL("../server.ts", import.meta.url), "utf8");
  assert.match(srv, /case deliver <id>/);
});

test("С183: by the deadline the agent looks at its own question, then says one definite thing", async () => {
  const { readFileSync } = await import("node:fs");
  const skill = readFileSync(new URL("../.bb/skills/task-tracking/SKILL.md", import.meta.url), "utf8");
  const at = skill.indexOf("**The time came and somebody's answer was awaited.**");
  assert.ok(at > 0);
  const step = skill.slice(at, skill.indexOf("\n\nA run of a schedule", at));
  assert.match(step, /ask-outcome --status/);
  assert.match(step, /The status gives only the fact and the time/);
  assert.match(step, /do not ask again/);
  assert.match(step, /Not delivered/);
  assert.match(step, /--moves-until/);
  // The answer exists but is not for this chat: the fact and whom it was asked of, never that something is kept back.
  assert.match(step, /«Ответ получен\. Решение уточните у <кому задавали вопрос>» and nothing more/);
  assert.match(step, /somebody without access asks/);
  // The very answer is not to be told: one phrase for both reasons, nobody to ask is named, the wait goes on.
  const nothing = step.split("\n").find(l => l.startsWith("- **Nothing to tell**"));
  assert.match(nothing, /`nothing_to_tell`/);
  assert.match(nothing, /exactly «По этому вопросу сообщить пока нечего», and the same to «он ответил\?», «чего ждём\?», «какой статус\?»/);
  assert.match(nothing, /`case set <id> --raised <number of that message> --nothing-yet`: the platform itself writes neutral words into the card/);
  assert.match(nothing, /no reason and no «уточните у …»/);
  assert.match(nothing, /the case stays open, the person is not asked again/);
  assert.match(nothing, /Add nothing that shows the answer or the date as still unknown or awaited \(«как только станет известно, напишу».*Only a new check may be offered/);
  assert.doesNotMatch(step, /сообщить пока нечего, уточните/);
  // A reaction is seen, but it is no answer.
  const seen = step.split("\n").find(l => l.startsWith("- **No words, but a reaction on the question**"));
  assert.match(seen, /one time and not at every check.*person_not_allowed_from_this_conversation.*no consent in words and ask whoever gave the task.*do not promise to do it yourself/);
  assert.match(seen, /`reaction`, `reacted`/);
  assert.match(seen, /not «ответа пока нет» but «увидел, поставил 👍 в 12:30, словами не ответил»/);
  assert.match(seen, /no answer, no consent and no «сделано»: check the work at its source/);
  assert.match(seen, /With `nothing_to_tell` say nothing of the reaction/);
  // The conversation that got the answer marks the question instead of keeping silent.
  assert.match(step, /--answer <question> --kept/);
  assert.match(step, /--answer <question> --nothing-yet/);
  assert.match(step, /did not touch the question — that is silence, mark nothing/);
  assert.match(step, /nowhere\*\* and there is no `ask_person`/);
  // Nothing else may tell what the mark keeps back: no trace, no line in the case, and the state outweighs what stands there.
  assert.match(nothing, /outweighs `received`, the case's journal and the traces/);
  assert.match(step, /the mark on the question is the only record: no trace, neither `--outcome` nor `--what`, and nothing in the case/);
  assert.match(skill, /the task of the check never says «закрой дело», nor «ответа нет — сообщи и закрой»/);
  // No answer is said once; then the case waits in silence, and a late answer still reaches whoever gave the task.
  const none = step.split("\n").find(l => l.startsWith("- **No answer**"));
  assert.match(none, /once, to whoever gave the task/);
  assert.match(none, /--raised <its number>`, and the case waits in silence: without their «да» you set no new check and write to nobody again/);
  assert.match(none, /The answer came, however late — tell whoever gave the task and close/);
  // The words are lost: one honest repeat to the same person.
  assert.match(step, /Once, to the same person, honestly/);
  // A failure to look is not an answer.
  assert.match(step, /ask_status_unavailable/);
  assert.match(step, /«проверить, есть ли ответ, сейчас не вышло»/);
  assert.match(step, /usage line/);
});

test("the platform promises to wake a waiting case only where it does (С181 switched off)", async () => {
  const owner = {projectId: "personal", threadId: "owner"};
  const rules = async settings => (await load(settings)).contact("owner");
  assert.match(await rules(owner), /по ней платформа разбудит сама\. К сроку ответа нет/);
  const off = await rules({ ...owner, assignmentEnds: false });
  assert.doesNotMatch(off, /разбудит сама/);
  assert.match(off, /сама платформа по ней здесь не будит: на эту дату нужно расписание дела\. К сроку/);
});
