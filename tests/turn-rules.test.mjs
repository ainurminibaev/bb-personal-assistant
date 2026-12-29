import "./host-isolation.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { linkSync, mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync, utimesSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { checkoutRule, organizationRoot, rulesSecret, turnRules } from "../turn-rules.ts";

function org() {
  const root = mkdtempSync(join(tmpdir(), "org-"));
  writeFileSync(join(root, "organization.yml"), "name: test\n");
  mkdirSync(join(root, "shared"));
  writeFileSync(join(root, "shared", "AGENTS.md"), "# Правила\n1. Делай там, где просят.\n");
  const folder = join(root, "employees", "bot");
  mkdirSync(join(folder, "local"), { recursive: true });
  writeFileSync(join(folder, "AGENTS.md"), "# Роль\n## Карта проекта\nдлинная карта\n## Как работаешь\n- коротко\n## Мои учётки\nсекретно не тут\n## Не делаешь\n- лишнего\n");
  writeFileSync(join(folder, "local", "agents-custom.md"), "Заметка: сроки — у исполнителей.\n");
  return { root, folder };
}

test("the rules in force: platform, organization, the whole role and the employee's notes, with a fingerprint", () => {
  const { root, folder } = org();
  assert.equal(organizationRoot(folder), root);
  const r = turnRules(folder, "Поручение владельца выполняешь там, где оно дано (С44).");
  assert.ok(r);
  assert.match(r.text, /Общие правила платформы[\s\S]*С44/);
  assert.match(r.text, /Делай там, где просят/);
  assert.match(r.text, /## Как работаешь[\s\S]*## Не делаешь/);
  assert.match(r.text, /### Твоя роль \(AGENTS\.md проекта, целиком\)\n# Роль\n## Карта проекта\nдлинная карта/, "С177: a section comes whatever its heading");
  assert.match(r.text, /## Мои учётки/);
  assert.match(r.text, /сроки — у исполнителей/);
  assert.match(r.version, /^[a-f0-9]{12}$/);
});

test("an edit of any part changes the fingerprint; no edit keeps it", () => {
  const { folder } = org();
  const a = turnRules(folder, "x");
  assert.equal(turnRules(folder, "x").version, a.version);
  const notes = join(folder, "local", "agents-custom.md");
  writeFileSync(notes, "Заметка: новая строка.\n");
  utimesSync(notes, new Date(), new Date(Date.now() + 5000)); // a later mtime, as a real edit
  const b = turnRules(folder, "x");
  assert.notEqual(b.version, a.version);
  assert.match(b.text, /новая строка/);
  const role = join(folder, "AGENTS.md");
  writeFileSync(role, "# Роль\n## Карта проекта\nдругая карта\n## Как работаешь\n- коротко\n");
  utimesSync(role, new Date(), new Date(Date.now() + 6000));
  const c = turnRules(folder, "x");
  assert.notEqual(c.version, b.version, "С177: an edit under any heading reaches a conversation that is going on");
  assert.match(c.text, /другая карта/);
  assert.doesNotMatch(c.text, /длинная карта|лишнего/, "what was taken out of the role is not in the text any more");
});

test("С177: an empty, missing or unreadable role — the platform's and the organization's rules still go", () => {
  const { folder } = org();
  const role = join(folder, "AGENTS.md");
  const without = text => { assert.match(text, /### Общие правила платформы\nОбщее\./); assert.match(text, /Делай там, где просят/); assert.doesNotMatch(text, /### Твоя роль/); };
  writeFileSync(role, "\n"); utimesSync(role, new Date(), new Date(Date.now() + 5000));
  without(turnRules(folder, "Общее.").text);
  rmSync(role);
  without(turnRules(folder, "Общее.").text);
  mkdirSync(role);
  without(turnRules(folder, "Общее.").text);
});

test("outside an organization (the assistant, a conversation in a folder of its own) the platform's rules still go", () => {
  const plain = mkdtempSync(join(tmpdir(), "plain-"));
  const r = turnRules(plain, "Поручение со сроком — сразу дело.");
  assert.match(r.text, /^### Общие правила платформы\nПоручение со сроком — сразу дело\.$/);
  assert.equal(turnRules(undefined, "Поручение со сроком — сразу дело.").version, r.version);
  assert.notEqual(turnRules(plain, "другое правило").version, r.version);   // an edit of the platform's rules reaches it
  assert.equal(turnRules(plain, ""), null);
});

test("a conversation's project outside the organization's copy gets the organization's rules and the role from the installation", () => {
  const { folder } = org();
  const old = mkdtempSync(join(tmpdir(), "botsman-team-"));     // an older project of a group, outside the copy
  const r = turnRules(old, "Общее правило.", folder);
  assert.match(r.text, /### Общие правила организации \(shared\/AGENTS\.md\)\n# Правила/);
  assert.match(r.text, /### Твоя роль[\s\S]*## Как работаешь/);
  assert.doesNotMatch(r.text, /Заметка: сроки — у исполнителей/);       // the employee's own notes never reach a group
  mkdirSync(join(old, "local"), { recursive: true });
  writeFileSync(join(old, "local", "notes.md"), "В этой группе отчёт по пятницам.\n");
  assert.match(turnRules(old, "Общее правило.", folder).text, /### Твои постоянные заметки \(local\/notes\.md этого разговора\)\nВ этой группе отчёт по пятницам\./);
  assert.match(turnRules(old, "Общее правило.").text, /^### Общие правила платформы\nОбщее правило\.$/);   // no installation known
});

test("a conversation folder of its own (С76 marker) takes the rules and the role from the installation, its own notes only", () => {
  const { folder } = org();
  const conv = mkdtempSync(join(tmpdir(), "group-"));
  writeFileSync(join(conv, ".vallis-conversation.json"), JSON.stringify({ installation: folder }));
  mkdirSync(join(conv, "local"), { recursive: true });
  writeFileSync(join(conv, "local", "notes.md"), "Своя заметка группы.\n");
  const r = turnRules(conv, "Общее правило.");                         // the marker works without the fallback too
  assert.match(r.text, /### Общие правила организации/);
  assert.match(r.text, /## Как работаешь/);
  assert.match(r.text, /Своя заметка группы/);
  assert.doesNotMatch(r.text, /Заметка: сроки — у исполнителей/);
  writeFileSync(join(conv, ".vallis-conversation.json"), JSON.stringify({ installation: "/nowhere" }));
  utimesSync(join(conv, ".vallis-conversation.json"), new Date(), new Date(Date.now() + 5000));   // a later edit
  assert.match(turnRules(conv, "Общее правило.").text, /^### Общие правила платформы\nОбщее правило\.$/);   // a broken marker: platform only
});

test("С135: an employee inside the organization's copy is told to make subthreads and schedules in its own folder", () => {
  const root = mkdtempSync(join(tmpdir(), "org-"));
  writeFileSync(join(root, "organization.yml"), "name: example\n");
  const own = join(root, "employees", "agent-one");
  mkdirSync(own, { recursive: true });
  const rule = checkoutRule(own);
  assert.match(rule, /--environment .*agent-one/);
  assert.match(rule, /bb automation create/);
  assert.equal(checkoutRule(root), null);                       // the organization's own folder: nothing to say
  assert.equal(checkoutRule(mkdtempSync(join(tmpdir(), "solo-"))), null);   // not an organization: as before
  assert.equal(checkoutRule(undefined), null);
});

// С76, С178: an assistant lives outside an organization's copy. A conversation it moved into a folder of its own still
// reads its own notes; the assistant's own folder and its notes stay out of it.
test("a conversation folder of an installation outside an organization reads its own notes only", () => {
  const home = mkdtempSync(join(tmpdir(), "assistant-"));
  mkdirSync(join(home, "local"));
  writeFileSync(join(home, "AGENTS.md"), "# Роль\nЛичное владельца.\n");
  writeFileSync(join(home, "local", "agents-custom.md"), "Заметка из лички.\n");
  const conv = mkdtempSync(join(tmpdir(), "group-"));
  mkdirSync(join(conv, "local"));
  writeFileSync(join(conv, ".vallis-conversation.json"), JSON.stringify({ installation: home }));
  writeFileSync(join(conv, "local", "notes.md"), "Отвечай здесь таблицей.\n");
  const text = turnRules(conv, "правила").text;
  assert.match(text, /### Твои постоянные заметки \(local\/notes\.md этого разговора\)\nОтвечай здесь таблицей/);
  assert.doesNotMatch(text, /Личное владельца|Заметка из лички/);
  assert.doesNotMatch(turnRules(home, "правила").text, /Заметка из лички/);
});

test("a conversation's own notes are a plain file inside its folder", () => {
  const home = mkdtempSync(join(tmpdir(), "assistant-"));
  mkdirSync(join(home, "local"));
  for (const f of ["agents-custom.md", "notes.md"]) writeFileSync(join(home, "local", f), "Заметка из лички.\n");
  const conversation = make => {
    const conv = mkdtempSync(join(tmpdir(), "group-"));
    writeFileSync(join(conv, ".vallis-conversation.json"), JSON.stringify({ installation: home }));
    make(conv);
    return turnRules(conv, "правила").text;
  };
  const inLocal = make => conversation(conv => { mkdirSync(join(conv, "local")); make(join(conv, "local", "notes.md")); });
  assert.match(inLocal(p => writeFileSync(p, "Своя заметка.\n")), /Своя заметка/);
  for (const text of [
    inLocal(p => symlinkSync(join(home, "local", "agents-custom.md"), p)),
    inLocal(p => linkSync(join(home, "local", "agents-custom.md"), p)),
    conversation(conv => symlinkSync(join(home, "local"), join(conv, "local"))),
  ]) assert.doesNotMatch(text, /Заметка из лички|постоянные заметки/);
});

test("С177: an edit waits for the mark's secret; a failed reading is read again and never makes a second secret", async () => {
  const later = ms => new Promise(done => setTimeout(done, ms));
  const store = new Map(); let fails = 0, writes = 0;
  const kv = { get: async k => { await later(20); if (fails > 0) { fails--; throw new Error("busy"); } return store.get(k); },
    set: async (k, v) => { writes++; await later(5); store.set(k, v); } };
  const slow = rulesSecret(kv); assert.equal(slow.known(), undefined);
  const [a, b] = await Promise.all([slow.get(), slow.get()]);
  assert.match(a, /^[0-9a-f]{64}$/); assert.equal(a, b); assert.equal(slow.known(), a); assert.equal(writes, 1);
  fails = 1; assert.equal(await rulesSecret(kv).get(), a);                       // refused once: the same call has it
  const twice = rulesSecret(kv); fails = 2; assert.equal(await twice.get(), undefined); assert.equal(await twice.get(), a);
  assert.equal(writes, 1);                                                       // what could not be read is not replaced
  assert.equal(await rulesSecret(undefined).get(), undefined);
});
