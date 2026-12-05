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
 * Who sees what is decided when reading, by the place that asks (see view()).
 */

export type PlaceKind = "owner" | "group" | "person" | "other";
export type TraceKind = "opened" | "answer" | "result" | "delivered" | "closed" | "state" | "tracker";
export type TraceState = "done" | "waiting" | "open";

export interface Place { key: string; kind: PlaceKind }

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
}

const WHAT_MAX = 200;
export const tracesDir = (root: string) => join(root, "local", "traces");
const clean = (s: string | undefined, max = WHAT_MAX) => (s ?? "").replace(/[\r\n]+/g, " ").trim().slice(0, max);

/** The place of a conversation key from case-command's chatContextOf: tg:<chat>:<topic>, tg:owner, thread:… */
export function placeOf(key: string, kind?: PlaceKind): Place {
  if (kind) return { key, kind };
  if (key === "tg:owner") return { key, kind: "owner" };
  const m = /^tg:(-?\d+):/.exec(key);
  if (m) return { key, kind: Number(m[1]) < 0 ? "group" : "person" };
  return { key, kind: "other" };
}

export function appendTrace(root: string, t: Omit<Trace, "id" | "at"> & { at?: string }, now = new Date()): Trace {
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
        if (isTrace(t) && (!since || t.at >= since.toISOString())) out.push(t);
      } catch { /* a torn last line of a crashed writer */ }
    }
  }
  return out;
}

/**
 * Who asks: the owner's conversation; a work place of the organization (a connected group, a person of the
 * organization) — or, with no organization, nothing but itself; any other place sees nothing of other places.
 */
export interface Viewer { key: string; kind: PlaceKind; work: boolean }

/** What one place may see of a trace: everything, a marker without the text, or nothing. */
export interface Seen {
  at: string; state: TraceState; kind?: TraceKind; case?: string; topic?: string; space?: string;
  what?: string; who?: string; place?: string; message?: string;
  closed?: string;      // «есть в личке, здесь закрыто»
  from?: Origin;        // with `closed`: where it came from, the same thing `closed` says in words
  may?: string;         // with a done marker that still stands: what this place may answer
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
      ...(t.message ? { message: t.message } : {}) };
  }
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

/**
 * Traces a place may see that match the words (all of them) — in the fields it may see — newest last.
 * A closed marker («есть в личке, здесь закрыто») shows only when `markerAllowed` says this place may know of it:
 * its own case, or a tracker space it has the right to. Otherwise the trace is left out, exactly as if there were none.
 */
export function findTraces(root: string, v: Viewer, words: string,
  opts: { since?: Date; caseId?: string; caseIds?: string[]; spaces?: string[]; limit?: number; markerAllowed?: (t: Trace) => boolean } = {}): Seen[] {
  const ws = norm(words).split(/\s+/).filter(Boolean);
  const spaces = (opts.spaces ?? []).filter(Boolean);
  const out: Seen[] = [];
  const all = readTraces(root, opts.since);
  const standing = standingResults(all, v.key);
  const cases = [...(opts.caseId ? [opts.caseId] : []), ...(opts.caseIds ?? [])];
  const scoped = Boolean(cases.length || spaces.length);
  for (const t of all) {
    if (scoped) {
      if (!(t.case && cases.includes(t.case)) && !(t.space && spaces.some(s => sameSpace(s, t.space!)))
        // A note of a trace with no case: found by its key by the owner only.
        && !(v.kind === "owner" && t.ref && spaces.some(s => sameSpace(s, t.ref!)))) continue;
    }
    const seen = seenBy(t, v, scoped, opts.markerAllowed);
    if (!seen) continue;
    if (seen.closed && seen.state === "done" && standing.has(t.id)) seen.may = mayAnswer(seen.from!, seen.at);
    const hay = norm([seen.case, seen.topic, seen.space, seen.what, seen.who].filter(Boolean).join(" "));
    if (ws.every(w => hay.includes(w))) out.push(seen);
  }
  return out.slice(-(opts.limit ?? 30));
}

/**
 * The one visibility of a trace for a place, shared by trace find and case show / check / close: its projection
 * (view), and a marker of another place only when the place asked by its own case or link and may know of it.
 */
export function seenBy(t: Trace, v: Viewer, scoped: boolean, markerAllowed?: (t: Trace) => boolean): Seen | null {
  const seen = view(t, v);
  if (!seen) return null;
  if (seen.closed && (!scoped || !markerAllowed?.(t))) return null;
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

const STATE_WORDS: Record<TraceState, string> = { done: "сделано", waiting: "ждёт", open: "открыто" };

/** How a place where the content is closed may name where a result came from: the fact, never the content. */
const RECEIVED: Record<PlaceKind, string> = { person: "лично", group: "в другой группе", owner: "через владельца", other: "в другом разговоре" };
const at = (iso: string) => `${iso.slice(0, 16).replace("T", " ")} UTC`;

/**
 * What may be said here of a result reached in a place whose content is closed here: that it is done, how it came and
 * when — that is not private; what was said there is. Given as a ready action, so a check does not turn a closed
 * content into «не подтверждено» or «итога не вижу».
 */
export function mayAnswer(from: Origin, iso: string): string {
  const how = from === "tracker" ? "отмечено в трекере" : `итог получен ${RECEIVED[from]}`;
  return `здесь можно ответить: «сделано, ${how} ${at(iso)}; содержание здесь не пересказываю». `
    + "Нет доступа к трекеру или к тому разговору — не повод говорить «не подтверждено»; закрывать дело словами «итога не вижу» нельзя";
}


export function formatSeen(s: Seen): string {
  const when = s.at.slice(0, 16).replace("T", " ");
  if (s.closed) return `${when} · ${STATE_WORDS[s.state]} — ${s.closed}${s.may ? `; ${s.may}` : ""}`;
  const head = [when, STATE_WORDS[s.state], s.case, s.topic && `«${s.topic}»`, s.space].filter(Boolean).join(" · ");
  return `${head} — ${s.what}${s.who ? ` (${s.who})` : ""} [${s.place}${s.message ? `#${s.message}` : ""}]`;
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
