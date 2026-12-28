import type { BbPluginApi } from "@get-bb/plugin-sdk";
import { z } from "zod";
import { bridgeZone, chatContextOf } from "./case-command";
import { timed } from "./case-cleanup";
import { openHolder, readCard, setCase } from "./cases";
import { bbRuns, fateOf, SAY, type Event, type Run, type Schedule } from "./own-runs";

/**
 * С158: what the used-up limit of the model broke is carried on when the limit opens. BB does the main thing itself: its
 * `provider-retry` keeps a repeat of every broken turn in the thread's queue — a person's message, begun work, a subthread,
 * a schedule — continues a begun turn instead of starting it anew, and drops the repeat when the thread gets a newer turn.
 * The installer takes its six-hour limit off (`maximumWait`). What BB has not, is here, without a model turn:
 *
 * - it waits for the reset time it was told and does not see an account changed earlier: once a minute this looks whether
 *   the limit is open and lets the repeats go;
 * - at the reset all of them would start within half a minute: they go one by one, people before schedules, and stop when
 *   the limit closes again. Nothing is lost: what waits is a row of BB's own queue;
 * - at night only the owner and who wrote within the last hour are answered; work that writes to nobody goes on;
 * - a schedule's repeat that lost its meaning is taken off, with a line in the case.
 * - a schedule's repeat that BB dropped for another turn of the thread is not lost: the conversation is told of it, once.
 *
 * With `maximumWait` as BB sets it, or with a bridge that would not deliver the answer (older than 0.9.119), nothing here acts. Docs: ai_agents docs/tasks/requirements.md, С158.
 */
const MINUTE = 60_000, HOUR = 60 * MINUTE, DAY = 24 * HOUR;
const LOOK_MS = 5 * MINUTE;
const PAUSE_MS = 5 * MINUTE;         // a long turn does not hold the others longer
const NEAR_MS = 30 * MINUTE;
const ONCE_MS = 6 * HOUR;
const REPEAT_MS = 3 * MINUTE;        // a run this close to the broken one is BB's quick repeat of it
const KEY = "limit-return";
const REASON = "Rate limited";       // provider-retry's word for a used-up limit

export interface Row { id: string; threadId: string; sendAt?: number | null; state?: string; waitingOn?: { kind?: string } | null; payload?: { kind?: string; retryOfTurnRequestId?: string; reason?: string | null } | null }
export const isReturn = (r: Row | null | undefined) => r?.payload?.kind === "retry" && r.payload.reason === REASON;
/** A newer message overtook a repeat whose words the agent never got. BB keeps it and never sends it by itself. */
const overtaken = (r: Row) => r.waitingOn?.kind === "superseded";

export interface Turned extends Schedule {
  nextRunAt?: number | null;
  trigger?: { triggerType?: string; timezone?: string } | null;
}
export interface TurnRun extends Run { threadId?: string | null; finishedAt?: number | null }
/** owner, person — a conversation that answers there; work — writes to nobody itself. */
export type Place = "owner" | "person" | "work";
export interface Broken {
  place: Place;
  at: number;             // when the turn was asked for
  provider: string;
  wrote?: number;         // when a person last wrote here
  run?: { id: string; name: string; project: string; term: number; as: string };   // it was a run of this schedule
}
export interface State {
  seen: Record<string, Broken & { tries: number; since: number; thread?: string }>;
  /** `shut` — refused right after it was let go: whatever the numbers say, not before `not`. */
  limits: Record<string, { looked: number; open?: boolean; shut?: number; not?: number }>;
  /** Let go and not yet known to have ended, the last one last. */
  gone: { row: string; thread: string; at: number; provider: string; run?: { id: string; term: number } }[];
  /** Schedules whose last run BB calls failed though its repeat did the work: id → the term. */
  done: Record<string, number>;
  /** Runs of schedules whose repeat BB dropped because another turn of the thread began: nobody carries them on. */
  lost?: (Broken & { thread: string; since: number })[];
}
export const empty = (): State => ({ seen: {}, limits: {}, gone: [], done: {}, lost: [] });

export interface Deps {
  load(): Promise<State | undefined>;
  save(s: State): Promise<void>;
  /** BB keeps repeats however long the limit is closed, and the bridge delivers their answers. Throws — not known now. */
  on(): Promise<boolean>;
  paused(): Promise<boolean>;
  rows(): Promise<Row[]>;
  schedules(): Promise<Turned[]>;
  describe(row: Row, schedules: readonly Turned[]): Promise<Broken>;
  runs(s: { id: string; projectId: string }, limit: number): Promise<TurnRun[]>;
  limit(thread: string): Promise<{ open: boolean } | undefined>;
  busy(thread: string): Promise<boolean>;
  fate(thread: string, since: number): Promise<"taken" | "limit" | "broken" | "waiting">;
  release(row: Row): Promise<unknown>;
  cancel(row: Row): Promise<unknown>;
  zone(): Promise<string>;
  given(schedule: string, since: number): boolean;
  note(schedule: string, text: string): void;
  /** Words of the platform to the conversation itself, behind whatever it does now. */
  tell(thread: string, text: string): Promise<unknown>;
  log?(text: string): void;
}

const once = (s: Turned) => s.trigger?.triggerType === "once";
/** What a person may change in a schedule. BB moves the time of the next run itself. */
export const asSet = (s: Turned) => JSON.stringify([s.trigger, s.execution]);
const clock = (t: number, timeZone = "Europe/Moscow") => new Date(t).toLocaleTimeString("ru-RU", { timeZone, hour: "2-digit", minute: "2-digit" });
export const night = (t: number, timeZone: string) => {
  let hour: number;
  try { hour = Number.parseInt(clock(t, timeZone), 10); } catch { hour = Number.parseInt(clock(t), 10); }
  return hour >= 21 || hour < 9;
};
/** The next run is near: a third of the way between the two terms is left, or half an hour. */
export const near = (term: number, next: number, now: number) => next - now <= Math.max(NEAR_MS, (next - term) / 3);

/** Why this run is not to be carried on any more; undefined — it still is. */
export function stale(run: NonNullable<Broken["run"]>, s: Turned | undefined, runs: readonly TurnRun[], given: boolean, now: number): string | undefined {
  if (!s) return "расписание убрали";
  if (asSet(s) !== run.as) return "расписание изменили";
  // A one-off schedule is switched off by its own start.
  if (!once(s) && (!s.enabled || !s.nextRunAt)) return "расписание остановили";
  if (runs.some(r => r.startedAt > run.term && (r.status === "succeeded" || r.status === "running" || r.startedAt - run.term > REPEAT_MS))) return "был следующий запуск";
  if (given) return "итог уже отдан";
  if (once(s)) return now - run.term > ONCE_MS ? "срок давно прошёл" : undefined;
  return near(run.term, s.nextRunAt!, now) ? `рядом следующий, в ${clock(s.nextRunAt!)}` : undefined;
}

/** May it write to people at this hour? */
export const quiet = (b: Broken, now: number, zone: string) => night(now, zone) && b.place === "person" &&
  !(b.wrote && now - b.wrote < HOUR) && !(b.run && night(b.run.term, zone));

/** The first minute at or after `t` when it may go: the bridge names it to the person. */
export function goesAt(b: Broken, t: number, zone: string): number {
  if (!quiet(b, t, zone)) return t;
  let at = Math.ceil(t / NEAR_MS) * NEAR_MS;   // zones differ by half an hour too
  for (let i = 0; i < 25 && night(at, zone); i++) at += NEAR_MS;
  return at;
}

const rank = (b: Broken) => b.run ? 3 : b.place === "owner" ? 0 : b.place === "person" ? 1 : 2;

export function limitReturn(d: Deps, started = Date.now()) {
  // `active` — whether this acts at all, as it was known last, at `known`; nothing yet — BB has just started.
  let busy = false, ticked = started, known = started, active: boolean | undefined, released: string | undefined;
  return {
    /** BB asks before every dispatch. Holds a repeat whose turn has not come; anything else passes. */
    gate(rows: readonly Row[] | undefined, now = Date.now()): { action: "wait"; reason: string; recheckAt: number } | undefined {
      // Together with anything else they pass: a message is never held because of a repeat beside it.
      if (!rows?.length || !rows.every(isReturn) || rows.some(r => r.id === released)) return undefined;
      // This watch does not run: BB sends them by itself, all at once, but sends.
      if (active === false || now - ticked > 5 * MINUTE) return undefined;
      // The bridge is off or starting: without it the turn has no working tools and its commands to Telegram fail.
      if (now - known > DAY) return undefined;
      return { action: "wait", reason: "Ход сорвал лимит модели; продолжаются по одному.", recheckAt: now + (active ? 2 * MINUTE : MINUTE / 2) };
    },
    /** About when the broken turn of this thread goes on: the reset, or the morning; null — not known or not at all. It may go earlier. */
    async expected(thread: string, now = Date.now()): Promise<number | null> {
      const row = (await d.rows()).find(r => r.threadId === thread && isReturn(r) && !overtaken(r));
      if (!row) return null;
      const t = Math.max(now, row.sendAt ?? now);
      return await d.on() ? goesAt(await d.describe(row, await d.schedules()), t, await d.zone()) : t;
    },
    async tick(now = Date.now()): Promise<string | undefined> {
      if (busy) return undefined;
      busy = true;
      try {
        ticked = now;
        active = await d.on();
        known = now;
        return active ? await pass(d, now, id => { released = id; }) : undefined;
      } finally { busy = false; }
    },
  };
}

async function pass(d: Deps, now: number, let_: (row: string) => void): Promise<string | undefined> {
  const st: State = { ...empty(), ...await d.load() };
  const before = JSON.stringify(st), queue = await d.rows(), rows = queue.filter(isReturn);
  if (st.gone.length) let_(st.gone[st.gone.length - 1].row);   // after a restart

  const letGo = new Set(st.gone.map(g => g.row));

  // 1. The one let go last: while it works the next waits.
  let wait = false;
  const last = st.gone[st.gone.length - 1], still: State["gone"] = [];
  for (const g of st.gone) {
    const fate = await d.fate(g.thread, g.at).catch(() => "waiting" as const), l = st.limits[g.provider] ??= { looked: 0 };
    if (fate === "waiting") {
      if (now - g.at < DAY) still.push(g);
      if (g === last) wait = now - g.at < PAUSE_MS && (now - g.at < 2 * MINUTE || await d.busy(g.thread).catch(() => true));
    } else if (fate === "limit") {
      // Closed again. The numbers may still say «open»: every refusal doubles the wait, BB repeats a turn four times only.
      l.shut = (l.shut ?? 0) + 1; l.not = now + Math.min(HOUR, LOOK_MS * 2 ** l.shut); l.looked = 0;
    } else {
      delete l.shut; delete l.not;
      if (fate === "taken" && g.run) st.done[g.run.id] = g.run.term;
    }
  }
  st.gone = still;
  const save = async () => { if (JSON.stringify(st) !== before) await d.save(st); };
  const known = new Set(rows.map(r => r.id));
  for (const [id, { tries: _, ...b }] of Object.entries(st.seen)) if (!known.has(id)) {
    delete st.seen[id];
    if (b.run && b.thread && !letGo.has(id)) (st.lost ??= []).push({ ...b, thread: b.thread });
  }
  if (!rows.length && !st.lost?.length) { await save(); return undefined; }

  // 2. What each of them is.
  const schedules = await d.schedules();
  if (st.lost?.length) await takeUp(d, st, schedules, queue, now);
  if (!rows.length) { await save(); return undefined; }
  for (const [id, term] of Object.entries(st.done)) if ((schedules.find(s => s.id === id)?.lastRunAt ?? 0) > term + REPEAT_MS) delete st.done[id];
  for (const r of rows) if (!st.seen[r.id]) {
    try { st.seen[r.id] = { ...await d.describe(r, schedules), tries: 0, since: now, thread: r.threadId }; } catch { /* next minute */ }
  }

  // 3. A schedule's repeat that lost its meaning.
  const live: Row[] = [];
  for (const r of rows) {
    const b = st.seen[r.id];
    if (!b) continue;
    const s = b.run && schedules.find(s => s.id === b.run!.id);
    const runs = b.run && s ? await d.runs(s, 10).catch(() => null) : [];
    if (!runs) continue;
    const why = b.run && stale(b.run, s, runs, d.given(b.run.id, b.run.term), now);
    if (!why) { live.push(r); continue; }
    try { await d.cancel(r); } catch { continue; }
    const text = `сорванный лимитом модели запуск ${b.run!.id} (${clock(b.run!.term)} МСК) не продолжаю: ${why}`;
    d.log?.(`limit return: ${text}`);
    try { d.note(b.run!.id, text); } catch { /* the log has it */ }
    delete st.seen[r.id];
  }

  // 4. One of those that may go.
  if (wait || !live.length || await d.paused()) { await save(); return undefined; }
  const zone = await d.zone().catch(() => "Europe/Moscow");
  live.sort((a, b) => { const x = st.seen[a.id], y = st.seen[b.id]; return x.tries - y.tries || rank(x) - rank(y) || x.at - y.at; });
  let out: string | undefined;
  for (const r of live) {
    const b = st.seen[r.id], late = overtaken(r);
    if (quiet(b, now, zone)) continue;
    // Sent before the thread's current repeat it would take that one's place in the queue, and BB would drop it.
    if (late && (queue.some(o => o.threadId === r.threadId && o.payload?.kind === "retry" && !overtaken(o) && o.state !== "failed_exhausted") || await d.busy(r.threadId).catch(() => true))) continue;
    const l = st.limits[b.provider] ??= { looked: 0 };
    if (l.not && now < l.not) continue;
    // Read before the last turn broke, the numbers say nothing about the limit that broke it.
    if (now - l.looked >= LOOK_MS || live.some(o => st.seen[o.id].provider === b.provider && st.seen[o.id].since > l.looked)) {
      const got = await d.limit(r.threadId).catch(() => undefined);
      l.looked = now;
      if (got) l.open = got.open; else delete l.open;
    }
    // Not known: when BB meant to send it itself. Said to be closed an hour after that: one is tried, the account may count otherwise.
    // An overtaken one has no time of its own: only into an open limit, or, with the limit not known, an hour later.
    if (late ? !(l.open ?? now - b.since >= HOUR) : !(l.open ?? now >= (r.sendAt ?? 0)) && now - (r.sendAt ?? 0) < HOUR) continue;
    b.tries++;
    st.gone.push({ row: r.id, thread: r.threadId, at: now, provider: b.provider, ...(b.run && { run: { id: b.run.id, term: b.run.term } }) });
    let_(r.id);
    await d.save(st);
    // Asked twice it goes once: it is one row, and BB takes it out of the queue when it starts.
    try { await d.release(r); out = r.id; d.log?.(`limit return: ${r.threadId} goes on, ${live.length - 1} left`); }
    catch (e) { d.log?.(`limit return: ${r.threadId} not sent: ${String((e as Error)?.message ?? e).slice(0, 120)}`); }
    break;
  }
  await save();
  return out;
}

/** The event of С162: the bridge knows the mark, and the turn may work and write by the command. */
export const lostText = (run: NonNullable<Broken["run"]>) => `[сбой расписания ${run.id}] Запуск «${run.name.replace(/[\p{Cc}\p{Cf}«»[\]]+/gu, " ").slice(0, 80)}» в ${clock(run.term)} МСК сорвал лимит модели, ` +
  `а его повтор снял другой ход этого разговора: сам он уже не продолжится. Что надо было сделать — выше в разговоре и в \`bb automation show ${run.id} --project ${run.project}\`. ` +
  `Итог ещё нужен и его не отдавали — сделай сейчас, один раз. Итогу назначено другое место (\`bb telegram-projects bind-schedule --automation ${run.id} --show\`) — отсюда туда не ` +
  `отправить: итог сюда не присылай, напиши одну строку, что запуск сорвался и итог туда не ушёл. Уже сделано или не нужно — никому не пиши. ` + SAY;

/** BB drops a repeat when the thread gets a newer turn. A person's words the bridge brings again; a schedule's run is told of here, once. */
async function takeUp(d: Deps, st: State, schedules: readonly Turned[], queue: readonly Row[], now: number) {
  const keep: NonNullable<State["lost"]> = [], zone = await d.zone().catch(() => "Europe/Moscow");
  for (const x of st.lost!) {
    const run = x.run!, s = schedules.find(s => s.id === run.id), runs = s ? await d.runs(s, 10).catch(() => null) : [];
    const leave = (why: string) => { try { d.note(run.id, `сорванный лимитом модели запуск ${run.id} (${clock(run.term)} МСК) не продолжаю: ${why}`); } catch { /* the log has it */ } };
    if (!runs) { keep.push(x); continue; }
    const why = stale(run, s, runs, d.given(run.id, run.term), now);
    if (why) { leave(why); continue; }
    // Not beside another repeat of the thread: these words would drop that one too.
    if (queue.some(r => r.threadId === x.thread) || quiet(x, now, zone) || await d.busy(x.thread).catch(() => true)) { keep.push(x); continue; }
    const fate = await d.fate(x.thread, x.since).catch(() => undefined);
    if (!fate) { keep.push(x); continue; }
    if (fate === "waiting") { leave("повтор сняли вручную"); continue; }   // no newer turn: somebody's decision
    try { await d.tell(x.thread, lostText(run)); d.log?.(`limit return: ${run.id} was dropped by another turn, ${x.thread} is told`); }
    catch (e) { d.log?.(`limit return: ${run.id}: ${String((e as Error)?.message ?? e).slice(0, 120)}`); keep.push(x); }
  }
  st.lost = keep;
}

/** For the check of cases: BB calls these runs failed, their repeats did the work. */
export async function carriedOn(kv: { get<T>(key: string): Promise<T | undefined> }): Promise<Record<string, number>> {
  return (await kv.get<State>(KEY).catch(() => undefined))?.done ?? {};
}

/** An older bridge tells the person «ask again» and drops the answer. A bridge that does not run may be starting: not known. */
export function bridgeCarries(bridge: { version?: string; status?: string } | undefined): boolean {
  const v = /^(\d+)\.(\d+)\.(\d+)/.exec(bridge?.version ?? "")?.slice(1).map(Number);
  if (!v || (v[0] || v[1] - 9 || v[2] - 119) < 0) return false;
  if (bridge!.status !== "running") throw new Error("the bridge does not run");
  return true;
}

// ----- BB -----
type Asked = Event & { data?: { requestId?: string; originPluginId?: string; initiator?: string; retryOfRequestId?: string; automationId?: unknown; metadata?: { automationId?: unknown }; input?: { type?: string; text?: string }[] } };

/** The schedule whose run this request is: by BB's own mark, the same way the bridge reads it. Never by the time. */
export function scheduleOf(e: Asked): string | undefined {
  if (e.data?.originPluginId !== "automations") return undefined;
  const given = e.data.automationId ?? e.data.metadata?.automationId;
  if (given !== undefined) return typeof given === "string" ? given : undefined;
  const first = e.data.input?.[0];
  return first?.type === "text" ? /^\[bb automation due:(auto_[a-zA-Z0-9_-]{1,120})\](?:\r?\n|$)/.exec(first.text ?? "")?.[1] : undefined;
}
interface Queue {
  queue: { list(a: object): Promise<Row[]> };
  queuedMessages: { send(a: object): Promise<unknown>; delete(a: object): Promise<unknown> };
  list(a: object): Promise<{ id: string; providerId?: string; status?: string; parentThreadId?: string | null }[]>;
}

/** Whose turn it was: by the request BB repeats, the runs of schedules and the chat of the thread. */
export function brokenOf(row: Row, asked: readonly Asked[], thread: { providerId?: string; parentThreadId?: string | null }, owners: boolean,
  mine?: { s: Turned; runs: readonly TurnRun[] }): Broken {
  const first = asked.find(e => e.data?.requestId === row.payload?.retryOfTurnRequestId);
  if (!first) throw new Error("the request is not seen");
  // The mark says that it is a run; the time only chooses which one.
  const run = mine && scheduleOf(first) === mine.s.id ? mine.runs.filter(r => (!r.threadId || r.threadId === row.threadId) && Math.abs(first.createdAt - r.startedAt) <= MINUTE)
    .sort((a, b) => Math.abs(first.createdAt - a.startedAt) - Math.abs(first.createdAt - b.startedAt))[0] : undefined;
  const byPerson = (e: Asked) => e.data?.initiator === "user" && !e.data.retryOfRequestId &&
    !["personal-assistant", "automations", "provider-retry"].includes(e.data.originPluginId ?? "");
  const wrote = Math.max(0, ...asked.filter(byPerson).map(e => e.createdAt));
  return {
    // A subthread is asked by its parent, not by a person, and answers it. Everything else may write to people.
    place: owners ? "owner" : !byPerson(first) && !run && thread.parentThreadId ? "work" : "person",
    at: first.createdAt, provider: thread.providerId ?? "?", ...(wrote && { wrote }),
    ...(run && mine && { run: { id: mine.s.id, name: mine.s.name ?? mine.s.id, project: mine.s.projectId, term: run.startedAt, as: asSet(mine.s) } }),
  };
}

export function limitReturnOf(bb: BbPluginApi, o: { ownerThread(): string | undefined; paused(): Promise<boolean>; casesRoot(): string | undefined; enabled(): boolean }) {
  const base = bbRuns(bb, o), threads = bb.sdk.threads as unknown as Queue;
  const threadOf = async (id: string) => (await timed(threads.list({ threadIds: [id], archived: false, includeHidden: true, limit: 1 })))[0];
  const runs = async (s: { id: string; projectId: string }, limit: number) => await base.runs(s, limit) as TurnRun[];
  const cardOf = (schedule: string) => {
    const root = o.casesRoot(), held = root ? openHolder(root, schedule) : null;
    return held && root ? { root, card: readCard(root, held.id) } : null;
  };
  return limitReturn({
    load: async () => await bb.storage.kv.get<State>(KEY) ?? undefined,
    save: s => bb.storage.kv.set(KEY, s as never),
    on: async () => {
      if (!o.enabled()) return false;
      const got = await timed(bb.sdk.plugins.getSettings({ pluginId: "provider-retry" }) as Promise<{ values?: Record<string, unknown> }>);
      if (got?.values?.maximumWait !== "No limit") return false;
      const { plugins } = await timed(bb.sdk.plugins.list()) as unknown as { plugins: { id: string; version?: string; status?: string }[] };
      return bridgeCarries(plugins.find(p => p.id === "telegram-projects"));
    },
    paused: o.paused,
    rows: () => timed(threads.queue.list({})),
    schedules: async () => (await base.schedules() as Turned[]).filter(s => s.execution?.mode === "agent"),
    describe: async (row, schedules) => {
      const [thread, asked] = await Promise.all([threadOf(row.threadId), base.events(row.threadId, ["client/turn/requested"]) as Promise<Asked[]>]);
      if (!thread) throw new Error("no such thread");
      const first = asked.find(e => e.data?.requestId === row.payload?.retryOfTurnRequestId), id = first && scheduleOf(first), s = id && schedules.find(s => s.id === id);
      const mine = s ? { s, runs: await runs(s, 20) } : undefined;
      const ctx = row.threadId === o.ownerThread() ? { kind: "owner", key: "", silent: false } : await chatContextOf(bb.sdk, row.threadId);
      if (ctx.silent && !ctx.moved) throw new Error("bridge_silent");   // «moved» never changes: the repeat is let go
      return brokenOf(row, asked, thread, ctx.kind === "owner", mine);
    },
    runs, limit: base.limit,
    busy: async thread => !["idle", "error"].includes((await threadOf(thread))?.status ?? "idle"),
    fate: async (thread, since) => fateOf(await base.events(thread, ["turn/started", "turn/completed", "provider/error"]), since),
    release: r => timed(threads.queuedMessages.send({ threadId: r.threadId, queuedMessageId: r.id, mode: "auto" })),
    cancel: r => timed(threads.queuedMessages.delete({ threadId: r.threadId, queuedMessageId: r.id })),
    zone: async () => await bridgeZone(bb.sdk, Date.now() + 4000) ?? "Europe/Moscow",
    given: (schedule, since) => {
      try { return Date.parse(cardOf(schedule)?.card.delivered?.at ?? "") > since; } catch { return false; }
    },
    tell: (thread, text) => base.send(thread, text),
    note: (schedule, note) => { const c = cardOf(schedule); if (c) setCase(c.root, c.card.id, { note, quiet: true }); },
    log: text => bb.log.info(text),
  });
}
