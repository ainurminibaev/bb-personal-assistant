import "./host-isolation.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import { applyWait, overdueReport, quietUntil, waitOver, waitStep } from "../case-waits.ts";

// Wednesday 23.12.2026, 12:00 in Moscow.
const NOW = new Date("2026-12-23T09:00:00Z"), DAY = 86_400_000;
const later = days => new Date(NOW.getTime() + days * DAY);
const card = (over = {}) => ({ id: "c-1", title: "Доступ", state: "waiting", by: "Анна", byId: "100", places: [], journal: [], reminded: null, raised: null,
  waiting: { who: "Вера", what: "доступ", back: "2026-12-09T12:00:00Z", since: "2026-12-01T09:00:00Z" }, ...over });
/** One record as setCase makes it. */
function record(c, a, now = NOW) {
  const { words, refused } = waitStep(c, { act: true, ...a }, now), had = c.waiting;
  if (refused) throw new Error(refused);
  if (a.noWaiting) c.waiting = null;
  if (a.waitingWho || a.waitingBack) c.waiting = { ...c.waiting, ...(a.waitingWho && { who: a.waitingWho }), ...(a.waitingBack && { back: a.waitingBack }) };
  applyWait(c, a, had, now);
  return words;
}

test("«nothing new» on an overdue wait is refused, a date is not moved silently, bookkeeping goes on", () => {
  for (const a of [{ note: "нового нет" }, { next: "ждём" }, { waitingBack: "2026-12-30" }, { state: "waiting" }])
    assert.throws(() => record(card(), a), /срок ожидания .* прошёл, запись без действия не принята.*--reminded.*--raised.*--no-waiting.*--later.*case close/s);
  assert.throws(() => record(card(), { waitingWho: "Пётр", waitingBack: "2026-12-30" }), /напиши в --note/);
  assert.equal(record(card(), { scheduleAdd: ["auto_a"] }), undefined);
  assert.equal(record(card(), { note: "уборка", quiet: true }), undefined);
  assert.equal(record(card(), { state: "done_unverified", note: "итог есть" }), undefined);
  assert.equal(record(card(), { note: "нового нет", act: false }), undefined);   // the installation only lists them yet
  assert.equal(record(card({ waiting: { who: "Вера", back: "2026-12-23" } }), { note: "жду до вечера" }), undefined);   // a date lasts through its day
});

test("a reminder needs a message and a new date; the fourth is refused; the count outlives the journal", () => {
  const c = card();
  assert.throws(() => record(c, { reminded: "11" }), /новый срок в будущем/);
  assert.throws(() => record(c, { reminded: "11", waitingBack: "2026-12-10" }), /новый срок в будущем/);
  assert.throws(() => record(c, { reminded: "написал", waitingBack: "2026-12-24" }), /номер сообщения или ссылка/);
  for (const n of [1, 2, 3]) {
    const at = later(n * 2);
    assert.match(record(c, { reminded: String(10 + n), waitingBack: later(n * 2 + 1).toISOString() }, at), new RegExp(`напоминание ${n} из 3, сообщение ${10 + n}`));
    if (n === 1) assert.throws(() => record(c, { reminded: "11", waitingBack: later(9).toISOString() }, at), /уже записано/);
  }
  assert.throws(() => record(c, { reminded: "14", waitingBack: later(20).toISOString() }, later(10)), /больше не напоминай: подними вопрос поручившему/);
  assert.equal(c.reminded.count, 3);
});

test("a holiday moves the date and is not a reminder; an answer or another person starts a new count", () => {
  const c = card({ reminded: { count: 2, message: "12", at: "2026-12-08T09:00:00Z" } });
  assert.match(record(c, { later: "41", note: "Вера: в отпуске, вернусь 11.01", waitingBack: "2027-01-11" }), /срок перенесён на 2027-01-11, сообщение 41/);
  assert.equal(c.reminded.count, 2);
  assert.throws(() => record(card(), { later: "41", note: "Вера: позже" }), /новый срок/);
  record(c, { noWaiting: true, note: "Вера: доступ выдан" });
  assert.equal(c.reminded, null);
});

test("a raised case waits for the giver a week, then comes back; the giver's decision starts a new round", () => {
  const c = card({ reminded: { count: 3, message: "13", at: "2026-12-20T09:00:00Z" } });
  assert.equal(record(c, { raised: "21" }), "поднято поручившему, сообщение 21");
  assert.equal(c.state, "decision");
  assert.equal(waitOver(c, later(6)), false);
  assert.equal(waitOver(c, later(8)), true);
  assert.throws(() => record(c, { waitingBack: later(3).toISOString() }, later(1)), /по его ответу: --later/);
  assert.throws(() => record(c, { reminded: "30", waitingBack: later(3).toISOString() }, later(1)), /сначала его решение/);
  assert.throws(() => record(c, { raised: "22" }, later(1)), /не раньше чем через неделю/);
  record(c, { later: "25", note: "Анна: спросить ещё раз", waitingBack: later(3).toISOString() }, later(1));
  assert.deepEqual([c.state, c.reminded, c.raised.done], ["waiting", null, true]);
  assert.match(record(c, { reminded: "31", waitingBack: later(6).toISOString() }, later(4)), /напоминание 1 из 3/);
});

test("five overdue cases of one giver are one entry; told today — not again before tomorrow; next day nothing", () => {
  const five = [1, 2, 3, 4, 5].map(n => card({ id: `c-${n}` })), other = card({ id: "c-9", by: "Борис", byId: "200" });
  const text = overdueReport([...five, other], NOW, { act: true });
  assert.equal(text.filter(l => l.startsWith("Поручил ")).length, 2);
  assert.match(text.join("\n"), /Поручил Анна — 5:/);
  assert.match(text.join("\n"), /ждём доступ от Вера с 01\.12; напоминали 0 из 3/);
  record(five[0], { raised: "21" });
  assert.match(overdueReport(five, NOW, { act: true }).join("\n"), /Поручил Анна — 4 \(сегодня ему уже писали: поднимай не раньше завтра\)/);
  for (const c of five.slice(1)) record(c, { raised: "21" });
  assert.deepEqual(overdueReport(five, later(1), { act: true }), []);
});

test("closed in the tracker: propose to close and write to nobody; the first run is only a list", () => {
  const line = task => overdueReport([card()], NOW, { act: true, task: () => task }).at(-1);
  assert.match(line("closed"), /задача в трекере закрыта — никому не пиши, предложи поручившему закрыть дело/);
  assert.match(line("unknown"), /сначала сверь статус задачи в трекере/);
  assert.match(overdueReport([card()], NOW, { act: true, list: true })[0], /Что можно/);
  const list = overdueReport([card()], NOW, { act: false, list: true });
  assert.match(list[0], /список для координатора: по нему пока никому не пиши/);
  assert.doesNotMatch(list[0], /Что можно/);
  assert.deepEqual(overdueReport([card()], NOW, { act: false }), ["c-1 «Доступ»: срок ожидания 2026-12-09T12:00:00Z прошёл — напомни или реши"]);
});

test("people are not reminded at night and at the weekend", () => {
  assert.equal(quietUntil(NOW), null);
  assert.equal(quietUntil(new Date("2026-12-23T19:00:00Z")), "24.12 09:00");
  assert.equal(quietUntil(new Date("2026-12-24T05:59:00Z")), "24.12 09:00");
  assert.equal(quietUntil(new Date("2026-12-24T06:00:00Z")), null);
  assert.equal(quietUntil(new Date("2026-12-26T09:00:00Z")), "28.12 09:00");
  assert.equal(quietUntil(new Date("2026-12-25T18:30:00Z")), "28.12 09:00");
  assert.equal(quietUntil(new Date("2026-12-23T16:30:00Z"), "Asia/Yekaterinburg"), "24.12 09:00");
  assert.match(overdueReport([card()], new Date("2026-12-26T09:00:00Z"), { act: true })[0], /людям не напоминай, ближайшее время — 28\.12 09:00/);
});

test("the count is not lost by the same person under another spelling, by one message twice or by a bare date", () => {
  const c = card({ reminded: { count: 3, message: "13", at: "2026-12-08T09:00:00Z" } });
  assert.throws(() => record(c, { noWaiting: true, waitingWho: "вера т.", waitingBack: "2026-12-30" }), /напиши в --note, что ответили/);
  record(c, { later: "41", note: "Вера: вернусь 28-го", waitingBack: "2026-12-28" });
  assert.throws(() => record(c, { later: "41", note: "Вера: ещё позже", waitingBack: "2027-01-28" }, later(7)), /уже переносили/);
  assert.throws(() => record(c, { reminded: "14", waitingBack: "2027-01-28" }, later(7)), /больше не напоминай/);
  assert.throws(() => record(c, { later: "42", waitingBack: "2027-01-28" }, later(7)), /--note/);
  assert.throws(() => record(card(), { waitingBack: "завтра" }), /--waiting-back — дата/);
});

test("a case that awaits nobody may be raised: it waits for the giver", () => {
  const c = card({ waiting: null, state: "open", reminded: { count: 3, message: "13", at: "2026-12-08T09:00:00Z" } });
  record(c, { raised: "21" });
  assert.deepEqual([c.state, c.waiting.who, c.reminded], ["decision", "Анна", null]);
  assert.equal(waitOver(c, later(6)), false);
  assert.equal(waitOver(c, later(8)), true);
});

test("one giver by name and by id is one entry; a message from another chat today counts, also after his answer", () => {
  const named = card({ id: "c-2", byId: null }), elsewhere = card({ id: "c-3" });
  record(elsewhere, { raised: "21" });
  record(elsewhere, { noWaiting: true, note: "Анна: не ждём" });
  const text = overdueReport([card(), named], NOW, { act: true, everywhere: () => [card(), named, elsewhere] });
  assert.equal(text.filter(l => l.startsWith("Поручил ")).length, 1);
  assert.match(text.join("\n"), /Поручил Анна — 2 \(сегодня ему уже писали/);
});

test("a reminded wait ends or changes the person only with the reason; its date moves only by a step; #41 is 41", () => {
  const c = () => card({ reminded: { count: 3, message: "13", at: "2026-12-22T09:00:00Z" }, waiting: { who: "Вера", what: "доступ", back: "2026-12-25" } });
  assert.throws(() => record(c(), { noWaiting: true }), /напиши в --note/);
  assert.throws(() => record(c(), { waitingWho: "@vera", waitingBack: "2026-12-30" }), /напиши в --note/);
  assert.throws(() => record(c(), { waitingBack: "2026-12-30" }), /срок переносит только новый шаг/);
  const moved = c();
  record(moved, { waitingWho: "Пётр", waitingBack: "2026-12-30", note: "Вера передала Петру" });
  assert.deepEqual([moved.waiting.who, moved.reminded], ["Пётр", null]);
  const one = card();
  record(one, { later: "41", note: "Вера: 30-го", waitingBack: "2026-12-30" });
  assert.throws(() => record(one, { later: "#41", note: "Вера: позже", waitingBack: "2027-01-30" }), /уже переносили/);
});

test("a raised case comes back in a week whatever its date; a result or a handover settles the question", () => {
  for (const back of ["2027-02-20", undefined]) {
    const c = card({ waiting: { who: "Вера", back } });
    record(c, { raised: "21" });
    assert.deepEqual([1, 8].map(d => waitOver(c, later(d))), [false, true]);
  }
  const c = card();
  record(c, { raised: "21" });
  c.waiting = null; c.state = "open";   // a result came and was taken back
  record(c, { waitingWho: "Пётр", waitingBack: "2026-12-30" });
  assert.deepEqual([c.raised.done, c.state], [true, "open"]);
  const other = card();
  record(other, { raised: "21" });
  record(other, { waitingWho: "Пётр", waitingBack: "2026-12-30", note: "Анна: спросить Петра" });
  assert.deepEqual([other.waiting.who, other.raised.done, other.state], ["Пётр", true, "waiting"]);
});

test("the working subthread's progress note is taken and the case stays on the list; an old card without a name is reminded", () => {
  const c = card();
  assert.equal(record(c, { progress: true, next: "раздел 2", note: "раздел 1 готов" }), undefined);
  assert.equal(waitOver(c, NOW), true);
  assert.throws(() => record(c, { progress: true, note: "ждём", waitingBack: "2026-12-30" }), /запись без действия не принята/);
  const old = card({ waiting: { back: "2026-12-09" } });
  assert.match(record(old, { reminded: "5", waitingWho: "Вера", waitingBack: "2026-12-30" }), /напоминание 1 из 3/);
  assert.equal(old.reminded.count, 1);
});

test("what an ended wait left does not block a new one; an overdue wait is not restarted without a reason", () => {
  const c = card({ reminded: { count: 2, message: "12", at: "2026-12-08T09:00:00Z" }, waiting: null, state: "open" });   // a result came and was taken back
  record(c, { waitingWho: "Пётр", waitingBack: "2026-12-30" });
  assert.deepEqual([c.waiting.who, c.reminded], ["Пётр", null]);
  for (const a of [{ noWaiting: true }, { noWaiting: true, waitingWho: "Вера", waitingBack: "2027-01-22" }])
    assert.throws(() => record(card(), a), /напиши в --note/);
  assert.throws(() => record(card(), { progress: true, note: "нового нет" }), /запись без действия не принята/);
  assert.equal(waitOver(card({ waiting: { who: "Вера", back: "2026-12-10 15:00" } }), NOW), true);
});

test("nothing to tell: a week later the line still names nobody as awaited", () => {
  const c = card({ waiting: { who: "Вера", what: "срок", back: "2027-02-20" }, next: "Ждать срока" });
  record(c, { raised: "21", nothing: true });
  for (const v of [{ act: true }, { act: false, list: true }]) {
    const line = overdueReport([c], later(8), v).at(-1);
    assert.match(line, /неделю без решения; новая проверка, если попросят;/); assert.doesNotMatch(line, /ждём|срок/);
  }
  // Asked again a week later without the key: the words stay neutral.
  record(c, { raised: "22" }, later(8)); assert.equal(c.raised.nothing, true);
});

test("a raised case that came back says so instead of its date", () => {
  const c = card({ waiting: { who: "Вера", back: "2027-02-20" } });
  record(c, { raised: "21" });
  assert.match(overdueReport([c], later(8), { act: true }).at(-1), /вопрос поднят поручившему 2026-12-23, неделю без решения; ждём от Вера.*; напиши только поручившему, одно короткое сообщение: «спросить ещё, закрыть или передать\?»$/);
  // The switch is off, as it is by default: the same question to the giver; the coordinator's list gives no orders.
  assert.match(overdueReport([c], later(8), { act: false }).at(-1), /неделю без решения — спроси поручившего один раз: «спросить ещё, закрыть или передать\?» — и запиши: case set \S+ --raised <номер сообщения>, тогда строка вернётся через неделю$/);
  assert.doesNotMatch(overdueReport([c], later(8), { act: false, list: true }).join("\n"), /напиши только/);
  // Asked and recorded: not the next day, again in a week.
  record(c, { raised: "22", act: false }, later(8));
  assert.deepEqual(overdueReport([c], later(9), { act: false }), []);
  assert.match(overdueReport([c], later(16), { act: false }).at(-1), /неделю без решения — спроси поручившего/);
});
