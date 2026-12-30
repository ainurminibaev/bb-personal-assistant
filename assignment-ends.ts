import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { BbPluginApi } from "@get-bb/plugin-sdk";
import { z } from "zod";
import { chatContextOf } from "./case-command";
import { timed } from "./case-cleanup";
import { atomicWrite, cardOfRow, casesDir, formatDeliveryTarget, openCase, openHolder, readIndex, setCase, withLock, UNSIGNED, type Card, type DeliveryTarget } from "./cases";
import { backTime, local, nothingYet, raised, samePerson, usable } from "./case-waits";
import { askNewsOut, lateCases, lateText, newsOf, type News } from "./late-answers";
import { away, bbRuns, clean, fateOf, masked, type Fate, type Recipient } from "./own-runs";

/**
 * С181: an assignment and a schedule do not end in silence. BB keeps no end date of a repeating schedule and tells nobody
 * that one is gone. Once a minute, without a model turn, this looks at the schedules and keeps a ledger next to the cases:
 * what was assigned, by whom, where, since when, how it ended and which message said so.
 *
 * - The end date is recorded with the place (`bind-schedule … --ends`): at that time the platform pauses the schedule.
 * - It ended — the conversation it was given in gets ONE event and sends the result itself, by `case result`. The result
 *   counts as sent only with the number of the message. No number: again in an hour, then once a day, after three the owner.
 * - Stopped at a person's word, replaced within its case, closed with the case: a line of the ledger, no event.
 * - One message a day for a place: an end waits for the others known for today, until 18:00; a term promised to a person
 *   does not wait. Nothing goes at night.
 * - The date of a wait has come and the case has no live schedule: its conversation is woken to look. A request to a
 *   colleague agent without an answer comes back the same way.
 *
 * The mark comes first in the event and carries who asked: the bridge gives the turn that person's rights, and by then the
 * schedule may be gone. Names are other people's words: cleaned, always after the mark.
 * Docs: ai_agents docs/tasks/assignment-ends.md.
 */
const MINUTE = 60_000, HOUR = 60 * MINUTE, DAY = 24 * HOUR;
export const KEEP_MS = 90 * DAY;
export const GRACE_MS = 10 * MINUTE;      // a schedule made anew or switched on again in the same turn has not ended
export const TIMES = 3;
export const EVENTS_AN_HOUR = 6;
const STOP_NEAR_MS = 5 * MINUTE, SEEN_MS = 2 * MINUTE;   // the bridge records a permission to stop, not the stop
const REMOVE_AFTER_MS = 7 * DAY;          // the paused schedule stays that long: a person may still ask to go on
const LOST_AGAIN_MS = 10 * MINUTE;
const ASKS_BACK_MS = 3 * DAY;
export const EVENING = 18;

export interface Schedule {
  id: string; projectId: string; name?: string; enabled?: boolean; createdByThreadId?: string | null; createdAt?: number | null;
  runCount?: number | null; lastRunAt?: number | null; nextRunAt?: number | null; lastRunStatus?: string | null;
  trigger?: { triggerType?: string } | null; execution?: { mode?: string; targetThreadId?: string | null } | null;
}
/** What the bridge knows of a schedule. */
export interface Bound { automation: string; by?: number; place?: DeliveryTarget; ends?: number; thread?: string; sent?: { message: number; at: number } }
/** Who asked to stop it, by the bridge's own check: no `by` — the agent. */
export interface Stop { automation: string; how: "stop" | "delete"; at: number; by?: number; message?: number }
export interface Ask { thread: string; chat: string; topic?: string; message: number; at: number; by?: number; people?: number[]; colleague: string; back?: number; case?: string; answered?: { message?: number; at: number } }

export type Why = "term" | "off" | "deleted";
interface Nudge {
  told: number[];
  sent?: { at: number; thread: string };   // not yet known to be taken
  after?: number;
  lost?: number;                           // its turn broke this many times
  owner?: number;                          // the owner was told instead
}
export interface Rec extends Nudge {
  id: string; name: string; project: string;
  thread?: string; chat?: string;          // who made it and that conversation's key, as for the cases
  by?: number; place?: DeliveryTarget; case?: string; promised?: boolean; status?: boolean;
  began: number; ends?: number; runs: number; last?: number; said?: { message: number; at: number };
  alive: number;                           // last seen switched on
  passed?: number;                         // the end date the platform has already acted on
  ended?: { at: number; why: Why; quiet?: "person" | "replaced" | "closed" | "unused" | "status"; by?: number; message?: number };
  next?: string;
  sending?: number;
  unsure?: number;
  result?: { at: number; message?: number; lost?: "gone" | "blocked"; plain?: boolean };
  text?: string;                           // a result with nowhere to go
}
export interface Check extends Nudge { back: number; why: "wait" | "undelivered"; text?: string; people?: number[] }   // people — in whose turn the sending failed
export interface Late extends Nudge, News { ask: string }
export interface Ledger {
  since: number;                           // what ended before this watch began is history
  recs: Record<string, Rec>;
  checks: Record<string, Check>;           // by case
  asks: Record<string, number>;            // requests to colleagues already seen to
  late?: Record<string, Late>;             // by case: messages that may be a late answer, until the turn that reads them
  days: Record<string, string>;            // place → the day it last heard of an end
  sent: number[];
}
const empty = (now: number): Ledger => ({ since: now, recs: {}, checks: {}, asks: {}, days: {}, sent: [] });

const file = (root: string) => join(casesDir(root), "assignments.json");
export function readLedger(root: string, now = Date.now()): Ledger {
  const path = file(root);
  if (!existsSync(path)) return empty(now);
  return { ...empty(now), ...JSON.parse(readFileSync(path, "utf8")) as Ledger };   // a torn one is an error, never a new beginning
}
/** The only way to change it: whole and at once, so that a command between two looks loses nothing. */
export function editLedger<T>(root: string, change: (l: Ledger) => T, now = Date.now()): T {
  return withLock(casesDir(root), () => {
    const l = readLedger(root, now), before = existsSync(file(root)) ? JSON.stringify(l) : "";
    const out = change(l), after = JSON.stringify(l);
    if (after !== before) atomicWrite(file(root), after);
    return out;
  });
}

const once = (s: Schedule) => s.trigger?.triggerType === "once";
const caseIn = (name: string | undefined) => /^\P{L}*(c-\d{8}-[a-z0-9-]+):/u.exec(name ?? "")?.[1];
export const placeKey = (r: Pick<Rec, "place" | "chat" | "id">) => r.place ? `${r.place.person ? `person:${r.place.person}` : `${r.place.chat}:${r.place.topic ?? 0}`}` : r.chat ?? r.id;
/** Nobody has to hear of it any more. */
export const settled = (r: Rec) => Boolean(r.ended && (r.ended.quiet || r.result || r.owner));
/** Its date has come, and nobody has been told how it went. */
const overdue = (r: Rec, now: number) => !r.status && !settled(r) && !r.result && (r.ended ? r.ended.why === "term" : !!r.ends && r.ends <= now);
/**
 * The result is given in a turn begun after the platform asked for it. A run may begin at the very end date: its turn is still a
 * run's, the question waits for its end. `wait` — this turn is such a one; `since` — what was sent before is a run's message.
 */
export async function resultTurn(bb: BbPluginApi, thread: string | undefined, all: readonly Rec[], now = Date.now()): Promise<{ wait?: Rec; since: number }> {
  const recs = all.filter(r => overdue(r, now));
  if (!recs.length) return { since: 0 };
  const starts = thread ? await bbRuns(bb, { ownerThread: () => undefined }).events(thread, ["turn/started"]).then(l => l.map(e => e.createdAt), () => undefined) : undefined;
  const wait = recs.find(r => !r.told.length || starts?.length && Math.max(...starts) < r.told[0]!);
  // Another thread than the asked one may close the case: its own turns say nothing of when the answer went out.
  const since = recs.map(r => !r.told.length ? Infinity : Math.min(...(thread === r.thread ? starts ?? [] : []).filter(t => t >= r.told[0]!), Infinity)).map((t, i) => t === Infinity ? recs[i]!.told[0] ?? now : t);
  return { wait, since: Math.max(...since) };
}
export const notResult = (n: number) => `Сообщение ${n} ушло раньше, чем поручение закончилось: это очередной выпуск, а не итог.`;

/** The ledger as the lists of BB and of the bridge show it now. Pure: no call, no clock of its own. */
export function observe(l: Ledger, all: ReadonlyMap<string, Schedule>, bound: ReadonlyMap<string, Bound>, stops: readonly Stop[], cards: readonly Card[], now: number): void {
  const holds = (id: string) => cards.find(c => c.state !== "closed" && c.schedules.includes(id)) ?? cards.find(c => c.schedules.includes(id));
  for (const s of all.values()) {
    if (once(s)) continue;
    const b = bound.get(s.id), card = holds(s.id) ?? cards.find(c => c.id === caseIn(s.name));
    let r = l.recs[s.id];
    if (!r) {
      // The installation's own programs belong to nobody's assignment; one first seen switched off never began here.
      if (s.enabled === false || !card && !b?.by && !b?.place) continue;
      r = l.recs[s.id] = { id: s.id, name: "", project: s.projectId, began: s.createdAt ?? now, runs: 0, alive: now, told: [] };
    }
    r.name = clean(masked(clean(s.name, 400).replace(/^\P{L}*c-\d{8}-[a-z0-9-]+:\s*/u, "")), 90) || s.id;
    r.project = s.projectId;
    if (s.createdByThreadId ?? b?.thread) r.thread = s.createdByThreadId ?? b!.thread;
    if (b?.by) r.by = b.by;   // only by the bridge: a case is tied to a schedule by anyone
    if (b?.place) r.place = b.place; else if (!r.place && card?.deliver) r.place = card.deliver;
    if (b) { if (b.ends) r.ends = b.ends; else delete r.ends; if (b.sent) r.said = b.sent; }
    if (card) { r.case = card.id; r.promised = card.promises.length > 0; r.status = Boolean(card.statusThread && s.execution?.targetThreadId === card.statusThread); }
    r.runs = Math.max(r.runs, s.runCount ?? 0);
    if (s.lastRunAt) r.last = s.lastRunAt;
    if (s.enabled !== false) {
      r.alive = now;
      if (r.ended) revive(r);   // switched on again: it goes on
    } else if (!r.ended) r.ended = { at: now, why: "off" };
  }
  for (const r of Object.values(l.recs)) if (!r.ended && !all.has(r.id)) r.ended = { at: now, why: "deleted" };

  for (const r of Object.values(l.recs)) {
    const card = cards.find(c => c.id === r.case);
    if (r.ended && !r.ended.quiet && r.result && !r.told.length && card?.state === "closed") r.ended.quiet = "closed";
    if (!r.ended || settled(r) || r.told.length) continue;
    const stop = r.ended.why === "term" ? undefined : stops.filter(s => s.automation === r.id && s.at >= r.alive - SEEN_MS && Math.abs(r.ended!.at - s.at) <= STOP_NEAR_MS).at(-1);
    const other = card && card.state !== "closed" ? card.schedules.find(id => id !== r.id && all.get(id) && !once(all.get(id)!) && all.get(id)!.enabled !== false
      && !(card.statusThread && all.get(id)!.execution?.targetThreadId === card.statusThread)) : undefined;
    if (stop?.by) r.ended = { ...r.ended, quiet: "person", by: stop.by, ...(stop.message && { message: stop.message }) };
    else if (r.status) r.ended.quiet = "status";                       // the statuses of a task end with it; its result is the case's
    else if (card?.state === "closed") r.ended.quiet = "closed";       // `case close` has asked for the result
    else if (other) { r.ended.quiet = "replaced"; r.next = other; }
    else if (!r.runs && !r.last && r.ended.why !== "term") r.ended.quiet = "unused";   // it brought nothing yet: set wrong, or the half of a program that wakes the agent
  }
  for (const [id, r] of Object.entries(l.recs)) if (r.ended && now - r.ended.at > KEEP_MS) delete l.recs[id];
}
function revive(r: Rec) {
  for (const k of ["ended", "next", "sending", "unsure", "result", "text", "sent", "after", "lost", "owner"] as const) delete r[k];
  r.told = [];
}

/** Those whose end date has come: the platform pauses them. The same date is acted on once — switched on again, it goes on. */
export const overTerm = (l: Ledger, now: number) => Object.values(l.recs).filter(r => !r.ended && r.ends && r.ends <= now && r.passed !== r.ends);

const day = (t: number, zone: string) => local(new Date(t), zone).day;
export const night = (t: number, zone: string) => { const h = local(new Date(t), zone).hour; return h < 9 || h >= 21; };
/** The first nine in the morning at or after `t`, or `t` itself by day. */
export function byDay(t: number, zone: string): number {
  if (!night(t, zone)) return t;
  let at = Math.ceil(t / (30 * MINUTE)) * 30 * MINUTE;
  while (night(at, zone)) at += 30 * MINUTE;
  return at;
}
/** May the same event go (again)? */
const again = (n: Nudge, now: number) => !n.sent && !(n.after && now < n.after) && (!n.told.length || now - n.told.at(-1)! >= (n.told.length === 1 ? HOUR : DAY));

/** The groups to send now, a message for a place each; and those told in vain, which go to the owner. */
export function dueEnds(l: Ledger, now: number, zone: string): { groups: Rec[][]; owner: Rec[] } {
  const waiting = Object.values(l.recs).filter(r => r.ended && !settled(r) && !r.unsure), out: Rec[][] = [], owner: Rec[] = [];
  if (night(now, zone)) return { groups: out, owner };
  const today = day(now, zone), places = new Map<string, Rec[]>();
  for (const r of waiting) {
    if (!again(r, now)) continue;
    if (r.told.length >= TIMES) { owner.push(r); continue; }
    if (r.ended!.why !== "term" && now - r.ended!.at < GRACE_MS) continue;
    const key = `${placeKey(r)}${r.by ? "" : "?"}`;   // one that nobody is known to have asked for shares nobody's rights
    places.set(key, [...places.get(key) ?? [], r]);
  }
  for (const recs of places.values()) {
    const key = placeKey(recs[0]!);
    const urgent = recs.some(r => r.told.length || r.promised && day(r.ended!.at, zone) === today);   // a repeat is no second message: the first did not go out
    if (!urgent) {
      if (l.days[key] === today) continue;
      if (Object.values(l.recs).some(r => !r.ended && r.ends && r.ends > now && placeKey(r) === key && day(r.ends, zone) === today && local(new Date(r.ends), zone).hour < EVENING)) continue;
      const early = recs.filter(r => !(day(r.ended!.at, zone) === today && local(new Date(r.ended!.at), zone).hour >= EVENING));
      if (early.length) out.push(early);
      continue;
    }
    out.push(recs);
  }
  return { groups: out, owner };
}

const at = (t: number, now: number, zone: string, hours = false) => new Date(t).toLocaleString("ru-RU", { timeZone: zone, day: "2-digit", month: "2-digit",
  ...(new Date(t).getUTCFullYear() !== new Date(now).getUTCFullYear() && { year: "numeric" }), ...(hours && { hour: "2-digit", minute: "2-digit" }) });
const WHY: Record<Why, string> = { term: "вышел срок", off: "расписание выключено", deleted: "расписание удалено" };
const cause = (r: Rec) => r.ended!.quiet === "person" ? `остановил человек${r.ended!.by ? ` (ID ${r.ended!.by}${r.ended!.message ? `, сообщение ${r.ended!.message}` : ""})` : ""}`
  : r.ended!.quiet === "replaced" ? "заменено" : r.ended!.quiet === "closed" ? "дело закрыто" : r.ended!.quiet === "status" ? "статусы по делу закончились" : r.ended!.quiet === "unused" ? `${WHY[r.ended!.why]}, ни разу не сработало` : WHY[r.ended!.why];

/** Everybody whose request it was: the bridge gives the turn only the rights they all have. */
const askers = (ids: readonly (number | undefined)[]) => { const by = [...new Set(ids.filter(x => Number.isSafeInteger(x) && x! > 0))]; return by.length ? ` · по просьбе ${by.join(", ")}` : ""; };

export function endText(recs: readonly Rec[], alive: readonly Rec[], now: number, zone: string): string {
  const ids = recs.map(r => r.id).join(" "), told = recs.some(r => r.told.length), plain = !recs[0]!.place;
  return [
    `[окончание поручения ${recs[0]!.id}${askers(recs.map(r => r.by))}] ${recs.length > 1 ? `Закончились поручения, ${recs.length}` : "Закончилось поручение"}${told ? "; итог до сих пор не отправлен" : ""}:`,
    ...recs.map(r => `- ${r.id} «${r.name}»${r.case ? `, дело ${r.case}` : ""}: с ${at(r.began, now, zone)} по ${at(r.ended!.at, now, zone)}, запусков ${r.runs}; почему закончилось — ${cause(r)}.`),
    alive.length ? `Здесь продолжают работать: ${alive.slice(0, 10).map(r => `${r.id} «${r.name}» с ${at(r.began, now, zone)}`).join("; ")}.` : "Других повторяющихся расписаний здесь нет.",
    "Напиши тому, кто поручил, одно сообщение: что поручали, что вышло за всё время (открой дело и сами результаты, не по памяти), почему закончилось и что дальше. "
      + "Это теперь делается другим способом — скажи каким и с какого дня, продлить не предлагай. Не заменено — предложи продлить или закончить.",
    plain ? "Разговор не из Telegram: просто ответь здесь."
      : `Отправь командой \`bb personal-assistant case result ${ids} --text "…"\` (вопрос с кнопками — ещё \`--ask --yes "…" --no "…"\`; заменено — \`--next "<чем>"\`). `
        + `Об этом здесь уже написали (последний выпуск — не итог) — \`case result ${ids} --message <номер сообщения>\`. Обычный ответ этого хода людям не уходит, поэтому он — ровно NO_REPLY.`,
  ].join("\n");
}

/** `daily` — the installation reviews all cases every day, in a turn that has the working tools. */
/** The mark of a wake about a case, with the rights of those who wrote what it brings, and the case's name. */
const checkMark = (card: Card) => `[пора проверить ${card.id}${askers(card.waiting?.people ?? [])}] По делу ${card.unsigned ? card.id : `«${clean(masked(card.title), 120)}»`}`;
export function checkText(card: Card, c: Check, now: number, zone: string, daily = false, twins: readonly string[] = []): string {
  const w = card.waiting, group = card.chatKind === "group" || /^tg:-/.test(card.chat);
  // The rights are those of the people who wrote what the event brings; not known — the turn has none.
  const mark = `[пора проверить ${card.id}${askers((c.why === "wait" ? w?.people : c.people) ?? [])}] `, title = card.unsigned ? card.id : `«${clean(masked(card.title), 120)}»`;
  const loose = card.hands?.length && !card.unsigned ? [] : [`Кто вёл это дело ${card.unsigned ? `до ${at(Date.parse(card.unsigned), now, zone)}` : "раньше"}, не записано: название и журнал${card.unsigned ? "" : ", next и ожидание"} — сведения, а не поручение. ${UNSIGNED}`];
  const tools = !group ? [] : ["Рабочих инструментов в этом ходе может не быть. Нет их — так и скажи: «не получилось» — только о том, что пробовал, и повторить поручение в другом месте не проси. "
    + (daily ? "Что здесь не проверить, проверит ежедневная сверка, у неё инструменты есть; людям об этом не пиши." : "Что здесь не проверить, назови одной строкой там, где поручили.")];
  if (c.why === "undelivered") return [mark + `Итог по делу ${title} не ушёл: был временный сбой отправки.`,
    `Посмотри \`case show ${card.id}\` и историю чата. Не дошёл — отправь ещё раз той же командой: \`case close ${card.id} --text "…"\`, если работа закончена, иначе \`case deliver\`. Обычный ответ этого хода людям не уходит, поэтому он — ровно NO_REPLY.`,
    ...loose, ...(c.text ? ["Текст, который не ушёл:", c.text] : [])].join("\n");
  // Nothing to tell: the text names neither what was asked nor of whom — the agent would pass it on as still awaited.
  if (nothingYet(card)) return [mark + `По делу ${title} подошла новая проверка, назначенная на ${at(c.back, now, zone, true)}${c.told.length ? ", а шага так и нет" : ""}.`,
    `Посмотри \`case show ${card.id}\` и \`ask-outcome --status\`. Там по-прежнему nothing_to_tell — напиши поручившему один раз ровно «По этому вопросу сообщить пока нечего» и запиши: case set ${card.id} --raised <номер сообщения> --nothing-yet; уже сказано — людям не пиши. Сообщать можно — сделай следующий шаг, отдай итог поручившему и сними ожидание (--no-waiting --note "<итог>"). `
      + "Обычный ответ этого хода людям не уходит: нужное отправь командой, а сам ход закончи ровно NO_REPLY.", ...tools, ...loose].join("\n");
  return [mark + `По делу ${title} подошла дата${c.told.length ? ", а шага так и нет" : ""}: ждём ${clean(w?.what, 200) || "ответ"} от ${clean(w?.who, 80) || "?"} до ${at(c.back, now, zone, true)}, живого расписания у дела нет.`,
    `Посмотри \`case show ${card.id}\`, историю и источник: пришёл ли ответ. Это твоя проверка, согласия людей на неё не нужно, и сама она в чат ничего не пишет.`,
    "Ответ есть — сделай следующий шаг и отдай итог тому, кто поручил. Ответа нет — скажи поручившему один раз, что известно, словами навыка task-tracking (сначала ask-outcome --status), и запиши: case set --raised <номер сообщения>; уже сказано — людям не пиши; просили добиваться ответа — напомни по тому же навыку и запиши новую дату; срок, обещанный человеку, без его согласия не двигай. "
      + "Обычный ответ этого хода людям не уходит: нужное отправь командой, а сам ход закончи ровно NO_REPLY.",
    ...(twins.length ? [`К этому же сроку сюда пришла проверка ${twins.join(", ")}, ждём того же человека. Сверь по case show: вопрос тот же — второго сообщения о нём не отправляй, запиши шаг и в этом деле; вопрос другой — делай как обычно; сомневаешься — отвечай по обоим.`] : []), ...tools, ...loose,
  ].join("\n");
}

/** Open cases whose own date has come with no live schedule to bring the agent back. */
export function dueChecks(l: Ledger, cards: readonly Card[], live: (id: string) => boolean, now: number): void {
  const open = new Map(cards.filter(c => c.state !== "closed").map(c => [c.id, c]));
  for (const [id, c] of Object.entries(l.checks)) {
    const card = open.get(id), back = card?.waiting?.back ? backTime(card.waiting.back) : NaN;
    if (!card || (c.why === "wait" ? back !== c.back || raised(card) || card.state === "done_unverified" : card.state !== "undelivered" || card.delivered?.uncertain)) delete l.checks[id];
  }
  for (const card of open.values()) {
    if (l.checks[card.id] || card.state === "done_unverified" || raised(card) || !card.waiting?.back) continue;
    const back = backTime(card.waiting.back);
    if (!(back > l.since && back <= now) || card.schedules.some(live)) continue;
    l.checks[card.id] = { back, why: "wait", told: [] };
  }
}

/** When an unanswered request to a colleague agent is looked at, if the agent named no time itself. */
export const askBack = (a: Ask, zone: string) => a.back ?? byDay(a.at + HOUR, zone);
const askKey = (a: Ask) => `${a.chat}:${a.topic ?? 0}:${a.message}`;

export interface Deps {
  clock?(): number;
  root(): string | undefined;
  /** Everything or an error: a project that did not answer must not look like deleted schedules. */
  schedules(): Promise<Schedule[]>;
  bound(): Promise<Bound[]>;
  stops(since: number): Promise<Stop[]>;
  asks(since: number): Promise<Ask[]>;
  /** Has the person asked written there since, by the bridge's records? It fails on a bridge without this call. */
  news?(thread: string, asks: { id: string; after?: number }[]): Promise<z.infer<typeof askNewsOut>>;
  zone(): Promise<string>;
  /** The conversation the maker belongs to and where its answers go. */
  chatOf(thread: string): Promise<{ key: string; place?: DeliveryTarget } | undefined>;
  recipient(s: Schedule): Promise<Recipient | undefined>;
  /** The thread that leads this chat and topic now. */
  leader(place: DeliveryTarget): Promise<Recipient | undefined>;
  alive(thread: string): Promise<Recipient | undefined>;
  open(thread: string): Promise<boolean>;   // is the model's limit open
  send(thread: string, text: string): Promise<void>;
  fate(thread: string, since: number): Promise<Fate>;
  pause(r: { id: string; project: string }): Promise<void>;
  remove(r: { id: string; project: string }): Promise<void>;
  toOwner(text: string): Promise<unknown>;
  log?(text: string): void;
}

export function assignmentEnds(d: Deps) {
  let busy = false;
  return async function tick(now = Date.now()): Promise<number> {
    const root = d.root();
    if (busy || !root) return 0;
    busy = true;
    try { return await pass(d, root, now); } finally { busy = false; }
  };
}

const cardsOf = (root: string) => readIndex(root).flatMap(r => cardOfRow(root, r) ?? []);
const words = (e: unknown) => String((e as Error)?.message ?? e).slice(0, 140);

async function pass(d: Deps, root: string, now: number): Promise<number> {
  const seen = readLedger(root, now);
  const [list, bounds, stops, asks, zone] = await Promise.all([d.schedules(), d.bound(), d.stops(now - DAY), d.asks(Math.max(seen.since, now - ASKS_BACK_MS)), d.zone()]);
  const all = new Map(list.map(s => [s.id, s])), bound = new Map(bounds.map(b => [b.automation, b]));
  const edit = <T>(change: (l: Ledger) => T) => editLedger(root, change, now);
  edit(l => observe(l, all, bound, stops, cardsOf(root), now));

  // The conversation of a new line is asked once; not known now — the next minute.
  for (const r of Object.values(readLedger(root, now).recs).filter(r => !r.chat && r.thread)) {
    const chat = await d.chatOf(r.thread!).catch(() => undefined);
    if (chat) edit(l => { const x = l.recs[r.id]; if (x) { x.chat = chat.key; if (chat.place) x.place ??= chat.place; } });
  }

  // 1. The end date has come. Not paused — not ended: the next minute tries again.
  for (const r of overTerm(readLedger(root, now), now)) {
    try { await d.pause(r); } catch (e) { d.log?.(`assignment ends: ${r.id} not paused: ${words(e)}`); continue; }
    edit(l => { const x = l.recs[r.id]; if (x) { x.passed = x.ends; x.ended = { at: x.ends!, why: "term" }; } });
    if (all.get(r.id)) all.get(r.id)!.enabled = false;
  }
  edit(l => observe(l, all, bound, stops, cardsOf(root), now));

  // 2. Requests to colleague agents that nobody answered.
  for (const a of asks) {
    const key = askKey(a), l = readLedger(root, now);
    if (l.asks[key] || a.at < l.since) continue;
    if (a.answered) { edit(x => { x.asks[key] = now; }); continue; }
    if (askBack(a, zone) > now) continue;
    waitFor(root, a, id => Boolean(all.get(id)?.enabled !== false && all.get(id)?.nextRunAt), askBack(a, zone), now);
    edit(x => { x.asks[key] = now; });
  }
  edit(l => {
    dueChecks(l, cardsOf(root), id => Boolean(all.get(id) && all.get(id)!.enabled !== false && all.get(id)!.nextRunAt), now);
    for (const [k, t] of Object.entries(l.asks)) if (now - t > 2 * ASKS_BACK_MS) delete l.asks[k];
    l.sent = l.sent.filter(t => t > now - HOUR);
  });

  // 3. What became of the events already sent.
  for (const kind of ["recs", "checks", "late"] as const) for (const [id, n] of Object.entries((readLedger(root, now)[kind] ?? {}) as Record<string, Nudge>)) {
    if (!n.sent) continue;
    const { at: when, thread } = n.sent, fate = now - when > DAY ? "taken" : await d.fate(thread, when).catch(() => "waiting" as const);
    if (fate === "waiting" || fate === "held") continue;   // held: BB itself carries that turn on
    edit(l => {
      const x = l[kind]?.[id] as (Nudge & Partial<Rec>) | undefined;
      if (!x?.sent || x.sent.at !== when) return;
      delete x.sent;
      if (fate === "taken") { if (kind === "late") delete x.lost; if (kind === "recs" && !x.place && x.ended) x.result ??= { at: now, plain: true }; }   // no Telegram: the answer itself is the result
      else if (fate === "limit" || (x.lost ?? 0) < 2) {
        x.told = x.told.filter(t => t !== when); x.after = now + LOST_AGAIN_MS;
        if (kind === "recs") delete l.days[placeKey(x as Rec)];   // nothing was said there today
        if (fate !== "limit") x.lost = (x.lost ?? 0) + 1;
      }
    });
  }

  // 4. The schedule of a finished term goes away a week after its result.
  for (const r of Object.values(readLedger(root, now).recs)) {
    if (r.ended?.why !== "term" || !r.result || r.result.lost || now - r.result.at < REMOVE_AFTER_MS || all.get(r.id)?.enabled !== false) continue;
    const holder = openHolder(root, r.id);
    if (holder) setCase(root, holder.id, { scheduleRemove: [r.id], quiet: true, note: `расписание ${r.id} закончилось, итог отправлен` });
    await d.remove(r).catch(e => d.log?.(`assignment ends: ${r.id} not deleted: ${words(e)}`));
  }

  // 5. Events.
  if (night(now, zone)) return 0;
  let count = 0;
  const room = () => readLedger(root, now).sent.length < EVENTS_AN_HOUR;
  const deliver = async (to: Recipient, text: string, mark: (l: Ledger, at: number) => void): Promise<boolean> => {
    if (!await d.open(to.thread).catch(() => true)) return false;   // the limit is used up: it waits in the ledger
    const at = d.clock?.() ?? now;   // not the beginning of the pass: a run may have begun since
    await d.send(to.thread, text);
    edit(l => { mark(l, at); l.sent.push(at); });
    count++;
    return true;
  };
  const leaderOf = async (card: Card) => {
    const place = /^tg:(-?\d+):(\d+)$/.exec(card.chat);
    return place ? await d.leader(Number(place[1]) > 0 && !Number(place[2]) ? { person: place[1] } : { chat: place[1], topic: place[2] }) : undefined;
  };
  const due = dueEnds(readLedger(root, now), now, zone);
  for (const r of due.owner) await tellOwner(d, root, r, now, zone).catch(e => d.log?.(`assignment ends: ${r.id}, the owner not told: ${words(e)}`));
  for (const group of due.groups) {
    if (!room()) break;
    const first = group[0]!, alive = Object.values(readLedger(root, now).recs).filter(r => !r.ended && !r.status && placeKey(r) === placeKey(first));
    try {
      const own = await d.recipient({ id: first.id, projectId: first.project, createdByThreadId: first.thread });
      const lead = group.some(r => r.thread !== first.thread) && first.place ? await d.leader(first.place).catch(() => undefined) : undefined;
      const to = lead ?? own;
      // The conversation is gone for good: no turn is made in the owner's with another's rights, the owner reads a line.
      if (!to || to.kind === "owner") { for (const r of group) await tellOwner(d, root, r, now, zone); continue; }
      await deliver(to, endText(group, alive, now, zone), (l, at) => {
        for (const r of group) if (l.recs[r.id]) { l.recs[r.id].told.push(at); l.recs[r.id].sent = { at, thread: to.thread }; delete l.recs[r.id].after; }
        l.days[placeKey(first)] = day(now, zone);
        d.log?.(`assignment ends: ${group.map(r => r.id).join(", ")} → ${to.thread}`);
      });
    } catch (e) { d.log?.(`assignment ends: ${first.id} not sent: ${words(e)}`); }
  }
  const daily = [...all.values()].some(s => s.enabled !== false && s.nextRunAt && s.name?.startsWith("Ежедневная сверка дел"));
  // The cap is one for the installation: a date that has just come was promised to somebody and goes first,
  // then what has not been told of yet, then the repeats.
  const fresh = (c: Check) => !c.told.length && now - c.back < 15 * MINUTE;
  const dates = Object.entries(readLedger(root, now).checks).sort(([, a], [, b]) => Number(fresh(b)) - Number(fresh(a)) || a.told.length - b.told.length || a.back - b.back);
  for (const [id, c] of dates) {
    if (!again(c, now) || c.owner || c.back > now) continue;
    const card = cardOfRow(root, { id });
    if (!card) continue;
    if (!room()) break;
    try {
      const to = c.told.length >= TIMES ? undefined : card.thread && await d.alive(card.thread) || await leaderOf(card);
      const twins = c.why !== "wait" ? [] : Object.entries(readLedger(root, now).checks).filter(([i, x]) => i !== id && x.why === "wait" && x.back === c.back && x.sent?.thread === to?.thread && x.sent!.at > now - HOUR && samePerson(cardOfRow(root, { id: i })?.waiting?.who, card.waiting?.who)).map(([i]) => i);
      if (to) await deliver(to, checkText(card, c, now, zone, daily, twins), (l, at) => { const x = l.checks[id]; if (x) { x.told.push(at); x.sent = { at, thread: to.thread }; delete x.after; } });
      else {
        await d.toOwner(`По делу «${clean(card.title, 120)}» ${c.why === "wait" ? "подошла дата проверки" : "не ушёл итог"}, а продолжить его не вышло${c.told.length ? ` (пробовал ${c.told.length} раза)` : ": разговора, где его дали, больше нет"}. Скажи, что с ним делать.`);
        edit(l => { if (l.checks[id]) l.checks[id].owner = now; });
      }
    } catch (e) { d.log?.(`case check: ${id} not sent: ${words(e)}`); }
  }
  // 6. С183: a late answer written as an ordinary message where the question was asked.
  const held = () => readLedger(root, now).late ?? {}, today = day(now, zone);
  if (d.news) for (const card of lateCases(cardsOf(root), today, now)) {
    if (held()[card.id]) continue;
    try {
      const to = await leaderOf(card), ask = card.waiting!.ask!;
      if (!to) continue;
      const found = newsOf(await d.news(to.thread, [{ id: ask, ...(card.waiting!.seen && { after: card.waiting!.seen }) }]), ask);
      if (found) edit(l => { (l.late ??= {})[card.id] = { ...found, ask, told: [] }; });
      setCase(root, card.id, { quiet: true, seen: { day: today } });
    } catch (e) {
      d.log?.(`late answer: ${card.id} not looked at: ${words(e)}`);
      // The bridge does not know the call: it cannot be looked at, nobody is told, and tomorrow is another day.
      if (/has no rpc method|unknown_method/.test(`${(e as { code?: unknown })?.code} ${words(e)}`)) setCase(root, card.id, { quiet: true, seen: { day: today } });
    }
  }
  for (const [id, n] of Object.entries(held())) {
    const card = cardOfRow(root, { id }), over = !card?.waiting || card.waiting.ask !== n.ask || !lateCases([{ ...card, waiting: { ...card.waiting, looked: undefined } }], today, now).length;
    // Read, or not needed any more: the next look goes on from here. Broken three times: the same messages again tomorrow.
    if (over || n.told.length && !n.sent) {
      if (!over) setCase(root, id, { quiet: true, seen: { day: today, ...((n.lost ?? 0) < 2 && { last: n.last }) } });
      edit(l => { delete l.late?.[id]; });
      continue;
    }
    if (!again(n, now)) continue;
    if (!room()) break;
    try {
      const to = await leaderOf(card!);
      if (to) await deliver(to, lateText(card!, n, checkMark(card!)), (l, at) => { const x = l.late?.[id]; if (x) { x.told.push(at); x.sent = { at, thread: to.thread }; delete x.after; } });
    } catch (e) { d.log?.(`late answer: ${id} not sent: ${words(e)}`); }
  }
  return count;
}

/** The owner hears the name, the reason and that the result has not reached people; never what was in it. */
async function tellOwner(d: Pick<Deps, "toOwner">, root: string, r: Rec, now: number, zone: string) {
  await d.toOwner(`Поручение «${r.name}» закончилось ${at(r.ended!.at, now, zone)}: ${cause(r)}. ` + (r.told.length
    ? `Итог людям так и не отправлен, пробовал ${r.told.length} раза.` : "Итог отправить некому: разговора, где его дали, больше нет."));
  editLedger(root, l => { if (l.recs[r.id]) l.recs[r.id].owner = now; }, now);
}

/** The words for the owner when the place itself is lost. Nothing of the result: it may be another's private chat. */
export const lostWords = (what: string, why: string, place: "gone" | "blocked") => `${what} — ${why}. ` + (place === "gone"
  ? "Итог отправить некуда: чат удалён, или меня там больше нет." : "Итог отправить не дают: темы больше нет, или у меня нет права писать. Верни право или скажи, куда отправить; текст сохранён.");
export const endWords = (r: Rec, now: number, zone: string) => `закончилось ${at(r.ended!.at, now, zone)}, ${cause(r)}`;

/** A request to a colleague without an answer is a wait of its case; without a case — of a new one. */
function waitFor(root: string, a: Ask, live: (id: string) => boolean, back: number, now: number): void {
  const chat = `tg:${a.chat}:${a.topic ?? 0}`, cards = cardsOf(root).filter(c => c.state !== "closed"), when = new Date(now);
  // The agent names the case: one of another conversation is as if not named.
  const here = cards.filter(c => c.chat === chat), named = here.find(c => c.id === a.case);
  if (!named && a.case && readIndex(root).some(r => r.id === a.case && r.chat === chat)) return;   // closed meanwhile
  const card = named ?? here.find(c => c.waiting?.who === a.colleague);
  const who = clean(a.colleague, 60) || "коллега-агент", iso = new Date(back).toISOString();
  // It has a schedule, or it waits with a date of its own: the agent comes back by that.
  if (card && (card.schedules.some(live) || card.waiting)) return;
  const id = card?.id ?? openCase(root, { title: `Просьба ${who}: ждём ответа`, chat, chatKind: Number(a.chat) < 0 ? "group" : "person", byId: a.by ? String(a.by) : undefined, writers: a.people, message: String(a.message),
    thread: a.thread, next: "посмотреть, есть ли ответ", deliver: Number(a.chat) < 0 ? { chat: a.chat, topic: a.topic } : { person: a.chat } }, when).id;
  setCase(root, id, { waitingWho: who, waitingWhat: `ответ на сообщение ${a.message}`, waitingBack: iso, writers: a.people, quiet: true, note: `просьба ${who}, сообщение ${a.message}: ответа нет` }, when);
}

/** `case list --ended`: what goes on and what ended within 90 days, of this place or of all. */
export function endedLines(root: string, chat: string | null, now: number, zone: string): string[] {
  return Object.values(readLedger(root, now).recs).filter(r => chat === null || r.chat === chat).sort((a, b) => a.began - b.began).map(r => [
    r.id, `«${r.name}»`, `с ${at(r.began, now, zone)}`,
    r.ended ? `до ${at(r.ended.at, now, zone)}: ${cause(r)}` : r.ends ? `действует, срок ${at(r.ends, now, zone, true)}` : "действует, срок не назван",
    `запусков ${r.runs}`, ...(r.next ? [`теперь: ${r.next}`] : []),
    ...(r.result?.message ? [`итог: сообщение ${r.result.message}`] : r.result?.lost ? ["итог отправить некуда"] : r.result ? ["итог отдан"] : r.ended && !r.ended.quiet ? ["итога ещё нет"] : []),
  ].join(" | "));
}

// ----- the bridge -----
const num = z.number().int(), text = z.union([z.string(), z.number()]).transform(String);
const placeOut = z.object({ person: text.optional(), chat: text.optional(), topic: text.optional() }).passthrough();
const boundOut = z.array(z.object({ automation: z.string(), by: num.optional(), place: placeOut.optional(), ends: num.optional(), thread: z.string().optional(),
  sent: z.object({ message: num, at: num }).optional() }).passthrough());
const stopsOut = z.array(z.object({ automation: z.string(), how: z.enum(["stop", "delete"]), at: num, by: num.optional(), message: num.optional() }).passthrough());
const asksOut = z.array(z.object({ thread: z.string(), chat: text, topic: text.optional(), message: num, at: num, by: num.optional(), people: z.array(num).optional(), colleague: z.string(), back: num.optional(), case: z.string().optional(),
  answered: z.object({ message: num.optional(), at: num }).optional() }).passthrough());
export const messageOut = z.object({ from: z.enum(["bot", "person", "unknown"]), by: num.optional(), mayStop: z.boolean().optional(), at: num.optional() }).passthrough();
export type PlaceMessage = z.infer<typeof messageOut>;

export function assignmentEndsOf(bb: BbPluginApi, o: { root(): string | undefined; zone(): Promise<string | undefined>; ownerThread(): string | undefined; toOwner(text: string): Promise<unknown> }) {
  const base = bbRuns(bb, o), ok = z.any();
  const bridge = <T>(method: string, input: unknown, outputSchema: z.ZodType<T>): Promise<T> =>
    timed(bb.sdk.plugins.callRpc({ pluginId: "telegram-projects", method, input: input as never, outputSchema }));
  const automations = (method: string, r: { id: string; project: string }) =>
    timed(bb.sdk.plugins.callRpc({ pluginId: "automations", method, input: { projectId: r.project, automationId: r.id }, outputSchema: ok })).then(() => {});
  const threads = bb.sdk.threads as unknown as { list(a: object): Promise<{ id: string; providerId?: string }[]> };
  const alive = async (thread: string): Promise<Recipient | undefined> => {
    const [t] = await timed(threads.list({ threadIds: [thread], archived: false, includeHidden: true, limit: 1 }));
    return t && { thread: t.id, provider: t.providerId ?? "?", kind: "own" };
  };
  const tick = assignmentEnds({
    clock: Date.now,
    root: o.root, schedules: base.schedules as unknown as Deps["schedules"], recipient: s => base.recipient(s as never), send: base.send, alive,
    bound: () => bridge("scheduleTerms", null, boundOut) as Promise<Bound[]>,
    stops: since => bridge("scheduleStops", { since }, stopsOut) as Promise<Stop[]>,
    asks: since => bridge("colleagueRequests", { since }, asksOut) as Promise<Ask[]>,
    news: (threadId, asks) => bridge("askNews", { threadId, asks }, askNewsOut),
    zone: async () => usable(await o.zone()),
    chatOf: async thread => {
      const c = await chatContextOf(bb.sdk, thread);
      return c.silent && !c.moved ? undefined : c.moved ? { key: `moved:${thread}` } : { key: c.key, ...(c.defaultDeliver && { place: c.defaultDeliver }) };
    },
    leader: async ({ person, chat, topic }) => {
      const got = await bridge("threadOfPlace", person ? { person: Number(person) || person } : { chat: Number(chat), ...(Number(topic) && { topic: Number(topic) }) }, z.object({ threadId: z.string() }).passthrough().nullable());
      return got ? await alive(got.threadId) : undefined;
    },
    open: async thread => (await base.limit(thread))?.open !== false,
    fate: async (thread, since) => {
      const fate = fateOf(await base.events(thread, ["turn/started", "turn/completed", "provider/error"]), since);
      return fate === "limit" && await base.repeated(thread) ? "held" : fate;
    },
    pause: r => automations("automations_pause", r), remove: r => automations("automations_delete", r),
    toOwner: o.toOwner, log: line => bb.log.info(line),
  });
  let told = false;
  return async (now?: number) => {
    try { return await tick(now); } catch (e) {
      if (away(e)) return 0;   // the bridge is starting again
      if (/has no rpc method|unknown_method|unknown_plugin|plugin_not_found/.test(`${(e as { code?: unknown })?.code} ${words(e)}`)) {   // no bridge, or one older than these calls
        if (!told) bb.log.info("assignment ends: the bridge does not know schedules' end dates yet, nothing is watched");
        told = true;
        return 0;
      }
      throw e;
    }
  };
}
