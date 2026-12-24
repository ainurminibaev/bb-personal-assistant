import { appendFileSync, closeSync, existsSync, fstatSync, mkdirSync, openSync, readdirSync, readFileSync, readSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { join } from "node:path";

/**
 * Traces (mycelium step 1, С122): every result leaves a pointer — what, who, when, where its source lies — that every
 * conversation of the agent can find, so a check in one place does not say «нет» about work finished in another.
 * local/traces/<YYYY-MM>.jsonl next to local/cases/ — one JSON line per event, appended, never rewritten.
 * Written by code on events: case opened / answer received / delivered / closed (cases.ts); `trace add` is for a
 * result that has no event — an answer in another place, a tracker status the agent wrote (`--kind tracker`).
 * A trace is a pointer, not a source: `what` is a short line of the agent's own words, never the text of a chat.
 * The one exception is `outcome`, the work result in the agent's own words (what was decided, with whom, by when): a work
 * place may read it although the conversation it came from is closed there. Who sees what is decided when reading, by
 * the place that asks (see view()).
 */

export type PlaceKind = "owner" | "group" | "person" | "other";
export type TraceKind = "opened" | "answer" | "result" | "delivered" | "closed" | "state" | "tracker";
export type TraceState = "done" | "waiting" | "open";

export interface Place { key: string; kind: PlaceKind }

/** The work result of a conversation: what was decided (naming its subject), with whom, by when. No quotes, nothing private. */
export interface Outcome { decided: string; with?: string; due?: string }

export interface Trace {
  id: string;
  at: string;            // ISO time of the event
  kind: TraceKind;
  state: TraceState;     // what the event means for the work: done, waiting, open
  case?: string;         // the case id, when there is one
  topic?: string;        // the case title or the topic in words
  what: string;          // short: the agent's own words or the event's text; never a quote of a chat
  who?: string;          // the person it is about
  place: Place;          // where it happened (the source of the details)
  message?: string;      // the source message in that place
  space?: string;        // a tracker task or another space link
  tracker?: string;      // the tracker service the task belongs to (`via` of the space), when the code knows it
  ref?: string;          // a trace with no case: the task key its text names first — a note for the owner's search only,
                         // never a result of a case (no ready answer, no received, no marker for anyone else)
  outcome?: Outcome;     // the work result, for every work place; the rest of the trace stays closed there
}

const WHAT_MAX = 200;
export const tracesDir = (root: string) => join(root, "local", "traces");
const clean = (s: string | undefined, max = WHAT_MAX) => (s ?? "").replace(/[\r\n]+/g, " ").trim().slice(0, max);

/** The outcome of a record as it may be shown; anything malformed is no outcome. */
export function outcomeOf(o: unknown): Outcome | undefined {
  const x = (o ?? {}) as Record<string, unknown>, text = (v: unknown, max: number) => typeof v === "string" ? clean(v, max) : "";
  const decided = text(x.decided, WHAT_MAX), who = text(x.with, 80), due = text(x.due, 40);
  return decided ? { decided, ...(who ? { with: who } : {}), ...(due ? { due } : {}) } : undefined;
}
export const outcomeWords = (o: Outcome) => `${o.decided}${o.with ? `; с кем: ${o.with}` : ""}${o.due ? `; срок: ${o.due}` : ""}`;

/** The place of a conversation key from case-command's chatContextOf: tg:<chat>:<topic>, tg:owner, thread:… */
export function placeOf(key: string, kind?: PlaceKind): Place {
  if (kind) return { key, kind };
  if (key === "tg:owner") return { key, kind: "owner" };
  const m = /^tg:(-?\d+):/.exec(key);
  if (m) return { key, kind: Number(m[1]) < 0 ? "group" : "person" };
  return { key, kind: "other" };
}

export function appendTrace(root: string, t: Omit<Trace, "id" | "at"> & { at?: string }, now = new Date()): Trace {
  const outcome = outcomeOf(t.outcome);
  const trace: Trace = {
    id: `t-${now.toISOString().slice(0, 10).replace(/-/g, "")}-${randomBytes(4).toString("hex")}`,
    at: t.at ?? now.toISOString(),
    kind: t.kind, state: t.state,
    ...(t.case ? { case: t.case } : {}),
    ...(t.topic ? { topic: clean(t.topic, 120) } : {}),
    what: clean(t.what),
    ...(t.who ? { who: clean(t.who, 80) } : {}),
    place: t.place,
    ...(t.message ? { message: clean(t.message, 40) } : {}),
    ...(t.space ? { space: clean(t.space, 200) } : {}),
    ...(t.tracker ? { tracker: clean(t.tracker, 80) } : {}),
    ...(t.ref ? { ref: clean(t.ref, 200) } : {}),
    ...(outcome ? { outcome } : {}),
  };
  const dir = tracesDir(root);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  // One short line with O_APPEND: concurrent writers do not interleave. A writer that crashed mid-line left a torn tail:
  // the new line starts on a line of its own, so the torn one stays alone and is skipped when read.
  const file = join(dir, `${trace.at.slice(0, 7)}.jsonl`);
  appendFileSync(file, (endsTorn(file) ? "\n" : "") + JSON.stringify(trace) + "\n", { mode: 0o600 });
  return trace;
}

function endsTorn(file: string): boolean {
  if (!existsSync(file)) return false;
  const fd = openSync(file, "r");
  try {
    const size = fstatSync(fd).size;
    if (!size) return false;
    const last = Buffer.alloc(1);
    readSync(fd, last, 0, 1, size - 1);
    return last[0] !== 0x0a;
  } finally { closeSync(fd); }
}

const KINDS = new Set(["opened", "answer", "result", "delivered", "closed", "state", "tracker"]);
const STATES = new Set(["done", "waiting", "open"]);
const PLACES = new Set(["owner", "group", "person", "other"]);
/** A line is a trace only with every field it is read by: one bad line never breaks the others. */
function isTrace(t: unknown): t is Trace {
  const x = t as Trace;
  return Boolean(x) && typeof x === "object" && typeof x.id === "string" && typeof x.at === "string"
    && KINDS.has(x.kind) && STATES.has(x.state) && typeof x.what === "string"
    && Boolean(x.place) && typeof x.place.key === "string" && PLACES.has(x.place.kind)
    && ["case", "topic", "who", "message", "space", "tracker"].every(k => (x as unknown as Record<string, unknown>)[k] === undefined
      || typeof (x as unknown as Record<string, unknown>)[k] === "string");
}

/** Never let a trace break the event it follows: the case is the record, the trace is a pointer to it. */
export function tryTrace(root: string, t: Omit<Trace, "id" | "at">, now = new Date()): void {
  try { appendTrace(root, t, now); } catch { /* the doctor reports traces that are not written */ }
}

export function readTraces(root: string, since?: Date): Trace[] {
  const dir = tracesDir(root);
  if (!existsSync(dir)) return [];
  const month = since ? since.toISOString().slice(0, 7) : "";
  const out: Trace[] = [];
  for (const f of readdirSync(dir).filter(f => /^\d{4}-\d{2}\.jsonl$/.test(f) && f.slice(0, 7) >= month).sort()) {
    for (const line of readFileSync(join(dir, f), "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        const t: unknown = JSON.parse(line);
        if (isTrace(t) && (!since || t.at >= since.toISOString())) out.push(t.outcome === undefined ? t : { ...t, outcome: outcomeOf(t.outcome) });
      } catch { /* a torn last line of a crashed writer */ }
    }
  }
  return out;
}

/**
 * Who asks: the owner's conversation; a work place of the organization (a connected group, a person of the
 * organization) — or, with no organization, nothing but itself; any other place sees nothing of other places.
 */
export interface Viewer { key: string; kind: PlaceKind; work: boolean;
  outcomes?: boolean }  // may read the work results of other places (place-access.ts); the owner always may

/** What one place may see of a trace: everything, a marker without the text, or nothing. */
export interface Seen {
  at: string; state: TraceState; kind?: TraceKind; case?: string; topic?: string; space?: string;
  what?: string; who?: string; place?: string; message?: string;
  closed?: string;      // «есть в личке, здесь закрыто»
  from?: Origin;        // with `closed`: where it came from, the same thing `closed` says in words
  may?: string;         // with a done marker that still stands: what this place may answer
  outcome?: Outcome;    // the work result: this place may name it even when the rest is closed
  earlier?: boolean;    // a later outcome of the same case or task exists: on the same subject the later one stands
}

export const KIND_WORDS: Record<PlaceKind, string> = { owner: "в разговоре владельца", group: "в другой группе", person: "в личке", other: "в другом разговоре" };

/** Where a trace came from, one rule for every output: a tracker status is the tracker's, wherever it was written. */
export type Origin = PlaceKind | "tracker";
export const originOf = (t: Trace): Origin => t.kind === "tracker" ? "tracker" : t.place.kind;
export const ORIGIN_WORDS: Record<Origin, string> = { ...KIND_WORDS, tracker: "в трекере" };

export function view(t: Trace, v: Viewer): Seen | null {
  if (v.kind === "owner" || t.place.key === v.key) {
    return { at: t.at, kind: t.kind, state: t.state, ...(t.case ? { case: t.case } : {}), ...(t.topic ? { topic: t.topic } : {}),
      ...(t.space ? { space: t.space } : t.ref ? { space: t.ref } : {}), what: t.what, ...(t.who ? { who: t.who } : {}), place: t.place.key,
      ...(t.message ? { message: t.message } : {}), ...(t.outcome ? { outcome: t.outcome } : {}) };
  }
  if (v.outcomes && t.outcome) return { at: t.at, state: t.state, closed: `сам разговор ${ORIGIN_WORDS[originOf(t)]}, здесь закрыт`, from: originOf(t), outcome: t.outcome };
  if (!v.work) return null;
  // Another place's trace in a work place: its state, when, and where in words — nothing else. Not the text (the
  // agent's own words about a private chat may hold its details), not who, not the case, its title or id (an id holds
  // a part of the title), not the link. The asking place found it by its own case or its own link.
  return { at: t.at, state: t.state, closed: `есть ${ORIGIN_WORDS[originOf(t)]}, здесь закрыто`, from: originOf(t) };
}

const TASK_REF = /^[\p{L}][\p{L}\p{N}]{0,15}-\d+$/u;

/** The last segment of a link's path («https://t.example/items/70821?x#y» → «70821»), lower case. */
const lastSegment = (link: string) => link.replace(/[?#].*$/, "").replace(/\/+$/, "").split("/").at(-1) ?? "";

/**
 * One space named two ways — whole names only, never a part:
 * equal; a task reference («QRX-16») as a whole word of a link; a number («70821») as the whole last segment of a
 * link's path. An ordinary path word («board») ties nothing; «QRX-1» is not «QRX-16», «7082» is not «70821».
 */
export function sameSpace(a: string, b: string): boolean {
  const x = a.trim().toLowerCase(), y = b.trim().toLowerCase();
  if (!x || !y) return false;
  if (x === y) return true;
  const [short, long] = x.length < y.length ? [x, y] : [y, x];
  if (TASK_REF.test(short)) return long.split(/[^\p{L}\p{N}-]+/u).includes(short);
  if (/^\d+$/.test(short)) return long.includes("/") && lastSegment(long) === short;
  return false;
}

/** Does a case place name a tracker task: a bare task reference («QRX-16»)? An address — «…/manual/123», or a key in a
 * path of another site, «…/manual/TST-42» — is not told from a document's page, so it is not a task here. */
export function isTaskLink(place: string): boolean {
  return TASK_REF.test(place.trim());
}

/**
 * The tasks a text names, by the tracker's format: keys with the configured prefixes and addresses that begin as a
 * task address of the tracker. Nothing configured — nothing taken by itself («UTF-8», «GPT-4» are not tasks): a task
 * without a configured format gets into a case only as the agent names it (`--space`).
 */
/**
 * The task a text names first, as a key: keys and task addresses in the order they appear; when the first is an address
 * (it is not told which key it is), none — never the key that comes after it.
 */
export function firstTaskKey(text: string, fmt: { prefixes: string[]; links: string[] }): string | undefined {
  const blanked = text.replace(/https?:\/\/\S+/g, u => " ".repeat(u.length));
  const at = (r: string) => /^https?:\/\//.test(r)
    ? text.toLowerCase().indexOf(r.toLowerCase())
    : blanked.search(new RegExp(`(^|[^\\p{L}\\p{N}-])${r}(?=$|[^\\p{L}\\p{N}-])`, "iu"));
  const first = taskRefs(text, fmt).map(r => ({ r, i: at(r) })).filter(x => x.i >= 0).sort((a, b) => a.i - b.i)[0]?.r;
  return first && !/^https?:\/\//.test(first) ? first : undefined;
}

export function taskRefs(text: string, fmt: { prefixes: string[]; links: string[] } = { prefixes: [], links: [] }): string[] {
  const out: string[] = [];
  const add = (r: string) => { if (!out.some(o => o.toLowerCase() === r.toLowerCase())) out.push(r); };
  const prefixes = new Set(fmt.prefixes.map(p => p.toUpperCase()));
  // A key inside an address is a part of that address, not a task («…/manual/TST-42»): addresses are taken whole below.
  for (const w of text.replace(/https?:\/\/\S+/g, " ").split(/[^\p{L}\p{N}-]+/u)) {
    const m = /^([\p{L}][\p{L}\p{N}]{0,15})-(\d+)$/u.exec(w);
    if (!m) continue;
    if (prefixes.has(m[1].toUpperCase())) add(`${m[1].toUpperCase()}-${m[2]}`);
  }
  for (const u of text.match(/https?:\/\/\S+/g) ?? []) {
    const link = u.replace(/[).,;»"']+$/, "");
    if (fmt.links.some(l => link.toLowerCase().startsWith(l.toLowerCase()))) add(link);
  }
  return out;
}

/** The message a Telegram link points at: https://t.me/c/<chat>/<message> or …/<chat>/<topic>/<message>. */
export function messageOfLink(link: string): { chat: string; message: string } | null {
  const m = /t\.me\/c\/(\d+)\/(?:\d+\/)?(\d+)(?:[/?#]|$)/.exec(link.trim());
  return m ? { chat: m[1], message: m[2] } : null;
}

/** Is a link the asking message of a case: its chat (a group's id without «-» or «-100») and its message number. */
export function isMessageOf(link: string, chatKey: string, message: string): boolean {
  const m = messageOfLink(link);
  const chat = /^tg:(-?\d+):/.exec(chatKey)?.[1];
  if (!m || !chat || !message) return false;
  // A supergroup's id is -100 and ten or more digits, its link drops «-100»; an ordinary group's link drops «-».
  return chat.replace(/^-100(\d{10,})$/, "$1").replace(/^-/, "") === m.chat && m.message === message.trim();
}

const norm = (s: string) => s.toLowerCase().replace(/ё/g, "е");
/** Does a work result have a word of a question, whatever its ending («каталога» — «каталог», «Вера» — «с Верой»): the
 * beginning of a word of the text. Short words and task keys are looked for as they are. */
const hasWord = (hay: string, w: string) => /^\p{L}{4,}$/u.test(w)
  ? new RegExp(`(?<!\\p{L})${w.slice(0, w.length - (w.length > 5 ? 2 : 1))}`, "u").test(hay) : hay.includes(w);
/** Words that say nothing of a subject; any other short word («ТЗ», «21») counts, as a whole word. */
const EMPTY = new Set("а без бы в во вы да для до его ее если же за и из или им их к как ко кто ли мне мы на над нам нас не ни но о об он она от по под при про с со так то ты у уже что чем это я".split(" "));
const hits = (hay: string, w: string) => w.length > 3 ? hasWord(hay, w) : !EMPTY.has(w) && hay.split(/[^\p{L}\p{N}]+/u).includes(w);
/** Is a task named by the words of a work result themselves: a key or an address, never a bare number («21 января»). */
const namedIn = (o: Outcome, space: string) => [...o.decided.replace(/https?:\/\/\S+/g, " ").split(/[^\p{L}\p{N}-]+/u).filter(isTaskLink),
  ...(o.decided.match(/https?:\/\/\S+/g) ?? []).map(u => u.replace(/[).,;»"']+$/, ""))].some(w => sameSpace(w, space));
/** How many outcomes that match only some of the words are offered when none matches them all. */
const NEAR_MAX = 5;

/**
 * Traces a place may see that match the words (all of them) — in the fields it may see — newest last.
 * A closed marker («есть в личке, здесь закрыто») shows only when `markerAllowed` says this place may know of it:
 * its own case, or a tracker space it has the right to. Otherwise the trace is left out, exactly as if there were none.
 * A work result (`outcome`) needs no case: a place that may read outcomes finds it by its words; of one case or task the
 * earlier ones are marked and the latest comes with them: on the same subject the latest stands. The task it was
 * written for is closed with the rest: by a task it is found as a marker is, or when its own words name that task.
 */
export function findTraces(root: string, v: Viewer, words: string,
  opts: { since?: Date; caseId?: string; caseIds?: string[]; spaces?: string[]; limit?: number; markerAllowed?: (t: Trace) => boolean } = {}): Seen[] {
  const ws = norm(words).split(/\s+/).map(w => w.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "")).filter(Boolean);
  const spaces = (opts.spaces ?? []).filter(Boolean);
  const out: Seen[] = [], found = new Set<string>();
  const all = readTraces(root, opts.since);
  const standing = standingResults(all, v.key);
  const cases = [...(opts.caseId ? [opts.caseId] : []), ...(opts.caseIds ?? [])];
  const scoped = Boolean(cases.length || spaces.length);
  const near: { t: Trace; seen: Seen; hits: number }[] = [];
  const earlier = earlierOutcomes(all);
  const look = (t: Trace, brought = false): Seen | null => {
    const byCase = Boolean(t.case && cases.includes(t.case));
    const byWords = Boolean(t.outcome && (v.outcomes || t.place.key === v.key) && spaces.some(s => namedIn(t.outcome!, s)));
    if (scoped && !brought) {
      if (!byCase && !byWords && !(t.space && spaces.some(s => sameSpace(s, t.space!)))
        // A note of a trace with no case: found by its key by the owner only.
        && !(v.kind === "owner" && t.ref && spaces.some(s => sameSpace(s, t.ref!)))) return null;
    }
    const seen = seenBy(t, v, scoped, opts.markerAllowed);
    if (brought) return seen?.outcome ? seen : null;
    if (!seen || (scoped && seen.closed && seen.outcome && !byCase && !byWords && !opts.markerAllowed?.(t))) return null;
    if (seen.closed && seen.state === "done" && standing.has(t.id)) seen.may = mayAnswer(seen.from!, seen.at);
    // A result with no outcome written down (or none for this place): where to ask, instead of a guess.
    else if (seen.closed && !seen.outcome && RESULT_KINDS.has(t.kind)) seen.may = ASK_HERE;
    if (seen.outcome && earlier.has(t.id)) seen.earlier = true;
    return seen;
  };
  for (const t of all) {
    const seen = look(t);
    if (!seen) continue;
    const o = seen.outcome;
    const hay = norm([seen.case, seen.topic, seen.space, seen.what, seen.who, o?.decided, o?.with, o?.due].filter(Boolean).join(" "));
    if (ws.every(w => o ? hasWord(hay, w) : hay.includes(w))) { out.push(seen); found.add(t.id); }
    else if (o) { const n = ws.filter(w => hits(hay, w)).length; if (n) near.push({ t, seen, hits: n }); }
  }
  // The words of a question are rarely the words of the record: with no outcome that has them all, the closest ones.
  if (near.length && !out.some(s => s.outcome)) {
    const best = [...near].sort((a, b) => b.hits - a.hits || b.seen.at.localeCompare(a.seen.at)).slice(0, NEAR_MAX);
    for (const n of near) if (best.includes(n)) { out.push(n.seen); found.add(n.t.id); }
  }
  // An outdated result alone would mislead: the latest one of the same case comes with it.
  for (const last of new Set([...found].flatMap(id => earlier.get(id) ?? []))) {
    const seen = found.has(last.id) ? null : look(last, true);
    if (seen) out.push(seen);
  }
  out.sort((a, b) => a.at.localeCompare(b.at));
  return out.slice(-(opts.limit ?? 30));
}

/** Outcomes with a later one of the same case or task, and that later one: a moved date must not look as good as the new one, while another
 * decision of the same case (first the variant, then the date) is not lost. */
function earlierOutcomes(all: Trace[]): Map<string, Trace> {
  const old = new Map<string, Trace>(), later: Trace[] = [];
  for (const t of [...all].sort((a, b) => a.at.localeCompare(b.at)).reverse()) {
    if (!t.outcome) continue;
    const last = later.find(n => n.case || t.case ? n.case === t.case : Boolean(t.space && n.space && sameSpace(t.space, n.space)));
    if (last) old.set(t.id, last); else later.push(t);
  }
  return old;
}

/**
 * The one visibility of a trace for a place, shared by trace find and case show / check / close: its projection
 * (view), and a marker of another place only when the place asked by its own case or link and may know of it.
 */
export function seenBy(t: Trace, v: Viewer, scoped: boolean, markerAllowed?: (t: Trace) => boolean): Seen | null {
  const seen = view(t, v);
  if (!seen) return null;
  if (seen.closed && !seen.outcome && (!scoped || !markerAllowed?.(t))) return null;
  return seen;
}

const RESULT_KINDS = new Set<TraceKind>(["result", "answer", "tracker"]);
/** Results still standing: per case, the latest result of any place — this one too — when it is done and from
 * another place (a later «open» anywhere takes it back; a done of this place gives no ready answer here); a result of
 * another place without a case stands by itself. */
function standingResults(all: Trace[], here: string): Set<string> {
  const latest = new Map<string, Trace>();
  const out = new Set<string>();
  for (const t of all) {
    if (!RESULT_KINDS.has(t.kind)) continue;
    if (t.case) latest.set(t.case, t); else if (t.state === "done" && t.place.key !== here) out.add(t.id);
  }
  for (const t of latest.values()) if (t.state === "done" && t.place.key !== here) out.add(t.id);
  return out;
}

/**
 * The result of a case reached in another place, as this place may see it — through the same seenBy as trace find:
 * the latest result of any place, only when it is done and from another place. Where it came from and when; never what.
 */
export function receivedOf(root: string, v: Viewer, caseId: string, markerAllowed: (t: Trace) => boolean): { at: string; from: Origin } | undefined {
  const last = readTraces(root).filter(t => t.case === caseId && RESULT_KINDS.has(t.kind)).at(-1);
  if (!last || last.state !== "done" || last.place.key === v.key) return undefined;
  const seen = seenBy(last, v, true, markerAllowed);
  return seen ? { at: seen.at, from: seen.from ?? originOf(last) } : undefined;
}

/** The latest work result of a case written elsewhere than here and than where the case was given, as this place may see
 * it; `after` — what was written down there later; `taken` — the wait was taken off since: the agent has it; `reopened` — a later result of any place says the work is open again. */
export function caseOutcome(root: string, v: Viewer, c: { id: string; chat: string }):
  { at: string; from: Origin; outcome: Outcome; before: Outcome[]; after: Outcome[]; taken: boolean; reopened: boolean } | undefined {
  if (v.kind !== "owner" && !v.outcomes) return undefined;
  // Written within one millisecond, they keep the order they were written in.
  const all = readTraces(root).filter(t => t.case === c.id).sort((a, b) => a.at.localeCompare(b.at));
  const said = all.filter(t => t.outcome);
  const i = said.findLastIndex(t => t.place.key !== v.key && t.place.key !== c.chat), last = said[i];
  if (!last) return undefined;
  const later = all.slice(all.indexOf(last) + 1);
  return { at: last.at, from: originOf(last), outcome: last.outcome!, taken: later.some(t => t.kind === "answer"), before: said.slice(Math.max(0, i - 3), i).map(t => t.outcome!), after: said.slice(i + 1).slice(-3).map(t => t.outcome!),
    // «answer» is a wait taken off, not the work opened again.
    reopened: later.some(t => (t.kind === "result" || t.kind === "tracker") && t.state === "open" && !t.outcome) };
}

const STATE_WORDS: Record<TraceState, string> = { done: "сделано", waiting: "ждёт", open: "открыто" };

/** How a place where the content is closed may name where a result came from: the fact, never the content. */
const RECEIVED: Record<PlaceKind, string> = { person: "лично", group: "в другой группе", owner: "через владельца", other: "в другом разговоре" };
const at = (iso: string) => `${iso.slice(0, 16).replace("T", " ")} UTC`;

/**
 * What may be said here of a result reached in a place whose content is closed here: that it is done, how it came and
 * when — that is not private; what was said there is. Given as a ready action, so a check does not turn a closed
 * content into «не подтверждено» or «итога не вижу».
 */
export function mayAnswer(from: Origin, iso: string, closed = true): string {
  const how = from === "tracker" ? "отмечено в трекере" : `итог получен ${RECEIVED[from]}`;
  return `здесь можно ответить: «сделано, ${how} ${at(iso)}; содержание здесь не пересказываю». `
    + "Нет доступа к трекеру или к тому разговору — не повод говорить «не подтверждено»; закрывать дело словами «итога не вижу» нельзя." + (closed ? ` ${ASK_HERE}` : "");
}

/** A result whose content is not to be seen here: where to get it, instead of a guess. */
export const ASK_HERE = "Что именно решили, отсюда не видно: не додумывай, спроси об этом здесь того, кто ответил, или того, кто поручил";

/** What may be said of a result whose outcome is written down: the outcome itself, never the conversation. */
export function mayName({ outcome: o, from, at: iso, before, after, reopened }: NonNullable<ReturnType<typeof caseOutcome>>): string {
  return `${outcomeWords(o)} (${from === "tracker" ? "из трекера" : `получено ${RECEIVED[from]}`} ${at(iso)}). Это рабочий итог: назови его здесь — что решили, с кем, срок; `
    + `сам разговор не пересказывай и не цитируй${before.length ? `. Раньше по этому делу: ${before.map(outcomeWords).join(" | ")} — о том же предмете действует последний` : ""}${after.length ? `. Позже по этому делу записано: ${after.map(outcomeWords).join(" | ")} — о том же предмете действует более позднее, его и называй` : ""}${reopened ? ". После этого по делу отметили, что оно снова открыто: проверь, что итог в силе" : ""}`;
}


export function formatSeen(s: Seen): string {
  const when = s.at.slice(0, 16).replace("T", " ");
  if (s.closed && s.outcome) return `${when} · рабочий итог: ${outcomeWords(s.outcome)} — ${s.closed}${s.earlier ? "; раньше по тому же делу, о том же предмете действует более поздний" : ""}`;
  if (s.closed) return `${when} · ${STATE_WORDS[s.state]} — ${s.closed}${s.may ? `; ${s.may}` : ""}`;
  const head = [when, STATE_WORDS[s.state], s.case, s.topic && `«${s.topic}»`, s.space].filter(Boolean).join(" · ");
  return `${head} — ${s.what}${s.who ? ` (${s.who})` : ""}${s.outcome ? `; рабочий итог: ${outcomeWords(s.outcome)}` : ""} [${s.place}${s.message ? `#${s.message}` : ""}]`;
}

/** For the doctor: are traces written at all, and when last. */
export function tracesStatus(root: string | undefined): string {
  if (!root) return "traces: no installation folder";
  const dir = tracesDir(root);
  if (!existsSync(dir)) return `traces: none yet (${dir}) — written on case events and by trace add`;
  const files = readdirSync(dir).filter(f => /^\d{4}-\d{2}\.jsonl$/.test(f)).sort();
  const last = files.length ? readTraces(root, new Date(`${files.at(-1)!.slice(0, 7)}-01T00:00:00Z`)).at(-1) : undefined;
  return last ? `traces: written, last ${last.at} (${dir})` : `traces: folder exists, no lines yet (${dir})`;
}
