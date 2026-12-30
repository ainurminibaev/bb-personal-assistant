import { randomBytes } from "node:crypto";

/**
 * С29: a thread subscribes to the answer in one Telegram chat. The plugin reads the chat in the background with the
 * rights of the conversation that created the subscription; when the other side answered, the subscribed thread gets
 * ONE message — however many messages and files came — and reads them itself with `watch read`.
 *
 * The service hands a message over at once (it holds the plugin's look, `watch_poll` with `wait_seconds`, until the
 * Telegram event). The thread is woken when the person has been quiet QUIET_MS after the last message, and no later
 * than CAP_MS after the first one of the series: one notice for the whole series (owner, 21.12: «дать 1–2 минуты,
 * чтобы человек дописал»). Then nothing more is sent until the thread reads with `watch read`.
 * Nothing here reads the meaning of a message: only ids, authors and dates. Docs: ai_agents docs/tasks/people-messages.md.
 */

export const HOLD_SECONDS = 10;         // the service holds one look this long when nothing is new (its maximum)
export const POLL_MS = 5_000;           // looks never come more often than this when the service cannot hold them
export const QUIET_MS = 60_000;         // a series closes when the person has written nothing this long…
export const CAP_MS = 120_000;          // …or this long after its first message, if they keep writing
export const MAX_LIFE_MS = 86_400_000;      // at most a day (owner, 20.12): then the thread decides whether to wait on
export const RETRY_CAP_MS = 60_000;     // reads failing for a reason that may pass are repeated: 5 s, 10 s, … up to this pause
export const TROUBLE_TELL_MS = 600_000; // …and when they fail this long, the subscriber hears of it once; the subscription lives on
export const GIVE_UP_MS = 3_600_000;    // the last message that cannot be sent is repeated until this long after the term
export const UNBOUND_MS = 300_000;      // «not bound to Telegram» ends a subscription only when the bridge keeps saying so this long

/** Where the chats are read: «Мой Telegram», one connection per account (the service holds it, С29). */
export type WatchSource = "telegram";

export interface Watch {
  id: string;
  source: WatchSource;
  mode: "personal" | "shared";
  chat: number;
  topic?: number;
  title: string;
  after: number;          // the subscriber's window: messages with a greater id
  seen: number;           // the newest message id already looked at
  thread: string;         // the subscribed thread
  creator: string;        // the conversation that made the subscription (its rights were checked then)
  by?: number[];          // the people who asked for it: the turn that brings the answer is theirs
  reader?: string;        // whose rights read it later, when not the creator: the owner's conversation for his own forum
  until: number;
  caseId?: string;
  /** How often it wakes (owner, 30.12); neither — at once. An older version leaves these alone and wakes at once. */
  every?: number;         // one notice of all that came, so long after the first message of a series
  at?: number;            // one notice at this time; after it, at once
  noticedAt?: number;     // the last notice
  what?: string;          // what is awaited, in the words of the one who subscribed
  createdAt: number;
  pending: number[];      // the person's messages not announced yet
  who?: Record<string, string>;   // of them, by message: who wrote
  unread?: boolean;       // a notice went and the thread has not read yet: further messages wait for its read
  firstAt?: number;
  lastAt?: number;
  answered: number;       // the person's messages already announced
  files: number;          // of them, with a file
  pendingFiles: number;
  /** Reactions already looked at, by message and person: replaced or put again, it is not news. None yet — the first look. */
  reacted?: Record<string, string>;
  pendingReactions?: string[];   // of them, not announced yet
  reactions?: number;            // announced
  notices: number;
  today?: { day: string; n: number };   // the notices of the last day there was one
  failures: number;       // looks failed in a row
  lastError?: string;
  /** Reading does not work now: since when, when it is tried next, and whether that was told. */
  trouble?: { kind: "outage" | "unbound"; since: number; next: number; told?: true };
  /** A message about the subscription itself that not everyone has yet: a failed sending is repeated only for the rest. */
  told?: { of: "trouble" | "end"; threads: string[]; text: string };
}

export interface WatchMessage {
  id: number;
  date?: string;
  sender?: string;
  text: string;
  own: boolean;           // written from the connected account itself (the owner), not by the person
  file?: { name: string; size?: number };
  quote?: { text: string; from?: number; otherChat: boolean };   // С148: the fragment of the original message replied to
}

/** Another person's reaction under a message of the connected account: «seen», not an answer in words. */
export interface WatchReaction { message: number; byId: number; by?: string; sign: string; date?: string }

export type ReadResult =
  | { ok: true; title?: string; messages: WatchMessage[]; reactions?: WatchReaction[] }
  | { ok: false; code: string; message: string; fatal: boolean };

type Target = Pick<Watch, "source" | "mode" | "chat" | "topic" | "creator" | "reader" | "seen">;

export interface WatchReader {
  /**
   * New messages after `seen`, from the service's memory (events of its one connection): no request to Telegram.
   * With `holdSeconds` the service answers as soon as a message comes, or after that time with nothing.
   */
  poll(w: Target, holdSeconds?: number): Promise<ReadResult>;
  /** The chat's history for `watch read`: one request, made when the thread reads. `before` — only messages older than it. */
  history(w: Target, limit: number, before?: number): Promise<ReadResult>;
  download(w: Target, messageId: number): Promise<{ ok: true; path: string } | { ok: false; message: string }>;
}

/** The bridge's clear answer: this conversation belongs to no Telegram chat. No answer at all is BRIDGE_SILENT. */
export const NOT_BOUND = "caller_not_bound";
export const BRIDGE_SILENT = "bridge_unavailable";
/** Service refusals that will not pass by themselves: the subscription ends at once and says why. */
const FATAL = new Set(["chat_access_denied", "not_connected", "session_revoked", "personal_dm_only", NOT_BOUND, "invalid_chat_id"]);
/** Telegram asked the account to wait: the subscription keeps waiting too, without counting it as a failure. */
export const isFloodWait = (code: string) => code === "flood_wait";
/** Worth the same command again in a minute; any other refusal is about the command or its rights. */
export const passes = (code: string) => code === BRIDGE_SILENT || code === "service_unavailable" || isFloodWait(code);
export const isFatal = (code: string) => FATAL.has(code);

export function newId(): string {
  return `w-${randomBytes(3).toString("hex")}`;
}

/** «2026-12-20T18:00», «2d», «36h», «90m» → a moment; null when unreadable, in the past or beyond 24 hours. */
export function parseUntil(text: string, now: number): number | null {
  const rel = /^(\d+)\s*([dhm])$/i.exec(text.trim());
  const at = rel
    ? now + Number(rel[1]) * ({ d: 86_400_000, h: 3_600_000, m: 60_000 } as Record<string, number>)[rel[2].toLowerCase()]
    : Date.parse(text.trim());
  if (!Number.isFinite(at) || at <= now || at - now > MAX_LIFE_MS) return null;
  return at;
}

export interface Notice { count: number; files: number; reactions: number }
const waits = (w: Watch) => w.pending.length > 0 || Boolean(w.pendingReactions?.length);

function dateOf(m: { date?: string }, now: number): number {
  const t = m.date ? Date.parse(m.date) : NaN;
  return Number.isFinite(t) && t <= now ? t : now;
}

export const reactionKey = (r: WatchReaction) => `${r.message}:${r.byId}`;
/** Put after the subscription was made. Telegram counts seconds; a reaction without a date is news, except on the first look. */
const sinceMade = (w: Watch, r: WatchReaction) => !r.date || !(Date.parse(r.date) < Math.floor(w.createdAt / 1000) * 1000);

/**
 * One read applied to a subscription. Returns the updated subscription and the notice to send when the person's
 * series is complete (quiet QUIET_MS, or CAP_MS from its first message); nothing while a notice is unread. Own
 * messages (the owner wrote in the chat himself) move the window but never wake the thread. `reactions` — all that stand
 * now, undefined when nothing was read: a new one joins the series, one taken back before the notice leaves it.
 */
export function step(w: Watch, messages: WatchMessage[], now: number, reactions?: readonly WatchReaction[]): { watch: Watch; notice: Notice | null } {
  const next: Watch = { ...w, pending: [...w.pending], failures: 0, lastError: undefined, trouble: undefined };
  const arrived = (at: number) => {
    next.firstAt = next.firstAt === undefined ? at : Math.min(next.firstAt, at);
    next.lastAt = next.lastAt === undefined ? at : Math.max(next.lastAt, at);
  };
  const fresh = messages.filter(m => m.id > next.seen).sort((a, b) => a.id - b.id);
  for (const m of fresh) {
    next.seen = Math.max(next.seen, m.id);
    if (m.own || m.id <= next.after) continue;
    next.pending.push(m.id);
    if (m.sender) next.who = { ...next.who, [m.id]: m.sender };
    if (m.file) next.pendingFiles += 1;
    arrived(dateOf(m, now));
  }
  if (reactions) {
    const standing = new Set(reactions.map(reactionKey));
    const left = (next.pendingReactions ?? []).filter(k => standing.has(k));
    next.reacted = { ...next.reacted };
    // Taken back before anybody was told: put again, it is news again.
    for (const k of next.pendingReactions ?? []) if (!standing.has(k)) delete next.reacted[k];
    for (const r of reactions) {
      const key = reactionKey(r), known = key in next.reacted;
      next.reacted[key] = r.sign;
      if (known || !sinceMade(w, r) || (!r.date && !w.reacted)) continue;
      left.push(key);
      arrived(dateOf(r, now));
    }
    next.pendingReactions = left;
    if (!next.pending.length && !left.length) next.firstAt = next.lastAt = undefined;
  }
  // The named time has come and nobody has written: silence, and from now on at once.
  if (next.at !== undefined && now >= next.at && !waits(next)) next.at = undefined;
  const due = dueAt(next);
  if (due === undefined || now < due) return { watch: next, notice: null };
  const notice = { count: next.pending.length, files: next.pendingFiles, reactions: next.pendingReactions?.length ?? 0 };
  return { watch: next, notice };
}

/** The series waits for the named time: it began before it. */
const byTime = (w: Watch) => w.at !== undefined && w.firstAt !== undefined && w.firstAt <= w.at;

const long = (ms: number) => ms % 3_600_000 ? `${ms / 60_000} мин` : `${ms / 3_600_000} ч`;
export const modeWords = (w: Pick<Watch, "every" | "at">) => w.at ? `к ${when(w.at)}, потом сразу` : w.every ? `пачкой раз в ${long(w.every)}` : "сразу";

/** The mode of --now | --every 30m | --at <time>; words — a refusal. A time without a zone is not taken: it would be guessed. */
export function parseMode(f: { now?: boolean; every?: string; at?: string }, now: number, until: number): { every?: number; at?: number } | string {
  if ([f.now, f.every !== undefined, f.at !== undefined].filter(Boolean).length > 1) return "Режим один: --now, --every или --at.";
  if (f.every !== undefined) {
    const m = /^(\d{1,4})([mh])$/.exec(f.every.trim()), every = m ? Number(m[1]) * (m[2] === "h" ? 3_600_000 : 60_000) : 0;
    if (!every) return "--every — раз в сколько будить: 30m или 2h.";
    return now + every >= until ? `Раз в ${long(every)} — дольше, чем осталось подписке (до ${when(until)}): уведомления не будет. Возьми короче или подпишись заново на больший срок.` : { every };
  }
  if (f.at !== undefined) {
    const at = /^\d+[mh]$|(?:Z|[+-]\d\d:\d\d)$/.test(f.at.trim()) ? parseUntil(f.at, now) : null;
    if (at === null) return "--at — когда разбудить: время в будущем с часовым поясом (2026-01-31T18:00+03:00) или через сколько (90m, 3h).";
    return at >= until ? `Подписка заканчивается раньше, ${when(until)}: назови время до этого или подпишись заново на больший срок.` : { at };
  }
  return {};
}

/** When the series of a subscription closes (ms since the epoch), if one is waiting to be announced. */
export function dueAt(w: Watch): number | undefined {
  if (!waits(w) || w.unread || w.firstAt === undefined || w.lastAt === undefined) return undefined;
  if (byTime(w)) return w.at;
  if (w.every) return Math.max(w.firstAt, w.noticedAt ?? 0) + w.every;
  return Math.min(w.lastAt + QUIET_MS, w.firstAt + CAP_MS);
}

/** Everything but `left` counts as announced. */
const reactionsTold = (w: Watch, left: string[]) => ({ pendingReactions: left, reactions: (w.reactions ?? 0) + (w.pendingReactions?.length ?? 0) - left.length });

/** After the notice is delivered: the batch counts as announced. */
export function announced(w: Watch, now: number, zone?: string): Watch {
  const { day } = local(now, zone);
  return { ...w, who: undefined, today: { day, n: ofDay(w, day) ?? 1 }, at: undefined, noticedAt: now, answered: w.answered + w.pending.length, files: w.files + w.pendingFiles, pending: [], pendingFiles: 0,
    ...reactionsTold(w, []), firstAt: undefined, lastAt: undefined, notices: w.notices + 1, unread: true };
}

/** The thread read the chat up to `upTo` and these reactions: what it saw counts as announced, the next news wakes it again. */
export function readUpTo(w: Watch, upTo: number, reactions: readonly WatchReaction[] = []): Watch {
  const shown = w.pending.filter(id => id <= upTo), seen = new Set(reactions.map(reactionKey));
  const left = w.pending.filter(id => id > upTo);  // came while the thread was reading: they wake it again
  const leftReactions = (w.pendingReactions ?? []).filter(k => !seen.has(k));
  const read = { ...w, answered: w.answered + shown.length, pending: left, who: w.who && Object.fromEntries(Object.entries(w.who).filter(([id]) => left.includes(Number(id)))), ...reactionsTold(w, leftReactions), unread: false,
    // Shown before the look found it (a lost event): the next look is not to tell it as news.
    ...(reactions.length ? { reacted: { ...w.reacted, ...Object.fromEntries(reactions.map(r => [reactionKey(r), r.sign])) } } : {}) };
  if (!left.length) Object.assign(read, { files: w.files + w.pendingFiles, pendingFiles: 0 });
  return waits(read) ? read : { ...read, firstAt: undefined, lastAt: undefined };
}

const plural = (n: number, one: string, few: string, many: string) => {
  const d = n % 10, h = n % 100;
  return `${n} ${d === 1 && h !== 11 ? one : d >= 2 && d <= 4 && (h < 12 || h > 14) ? few : many}`;
};

export const when = (ms: number) => new Date(ms).toISOString().slice(0, 16).replace("T", " ") + " UTC";

/** The bridge reads it: the working tools serve this turn as they served the one that asked to wait. */
function tag(w: Watch): string {
  return `[подписка ${w.id}${w.by?.length ? ` · по просьбе ${w.by.join(", ")}` : ""}]`;
}

const reactionsWord = (n: number) => plural(n, "реакция", "реакции", "реакций");

/** A name from Telegram or the subscriber's own words, inside a line of the platform: one line, no brackets or quotes of a command. */
const inLine = (t: string, max: number) => {
  const one = t.replace(/[\[\]`«»\p{Cc}\p{Cf}\s]+/gu, " ").trim();
  return [...one].length > max ? `${[...one].slice(0, max - 1).join("").trim()}…` : one;
};

/** Day and time where the installation lives; the zone not known — UTC, and it is said. */
function local(ms: number, zone?: string): { day: string; time: string; zone: string } {
  const parts = (timeZone: string) => new Intl.DateTimeFormat("ru-RU", { timeZone, day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(ms).split(", ");
  try { if (zone) { const [day, time] = parts(zone); return { day: day!, time: time!, zone: "" }; } } catch { /* not a zone */ }
  const [day, time] = parts("UTC");
  return { day: day!, time: time!, zone: " UTC" };
}

/** Which notice of the day this one is. Told before the version with the count: how many were today is not known, and it is not said. */
const ofDay = (w: Watch, day: string) => w.today ? (w.today.day === day ? w.today.n : 0) + 1 : w.notices ? undefined : 1;

/** What is sent: BB shows the parts of a message one right after the other, so the line ends in the first one; the mark stays at the beginning of the second. */
export const noticeParts = (text: string, service?: string) => (service ? [`${text}\n`, service] : [text]).map(text => ({ type: "text" as const, text }));

/**
 * С29: the first line tells one notice from another — who wrote, how much, when, which one today; what the person wrote is
 * not in it. The command and the mark are the last line, a part of the message by itself: the bridge looks for the mark at
 * the beginning of a part. The first part begins with a word of the platform, so no name in Telegram can pass for a mark.
 */
export function noticeText(w: Watch, n: Notice, now: number, zone?: string): { text: string; service: string } {
  const what = [n.count ? plural(n.count, "сообщение", "сообщения", "сообщений") : null, n.reactions ? reactionsWord(n.reactions) : null, n.files ? plural(n.files, "файл", "файла", "файлов") : null]
    .filter(Boolean).join(", ");
  const title = inLine(w.title, 60), names = [...new Set(w.pending.map(id => inLine(w.who?.[id] ?? "", 40)).filter(Boolean))];
  const people = names.length > 3 ? `${names.slice(0, 3).join(", ")} и ещё ${names.length - 3}` : names.join(", ");
  const place = names.length === 1 && names[0] === title ? "" : ` (переписка «${title}»)`;
  const who = !n.count ? `в переписке «${title}» без слов` : names.length ? `${names.length > 1 ? "пишут" : "пишет"} ${people}${place}` : `пишут в переписке «${title}»`;
  const today = local(now, zone), from = local(w.firstAt ?? now, zone), to = local(w.lastAt ?? now, zone);
  const time = from.day !== to.day ? `${from.day} ${from.time} – ${to.day} ${to.time}` : `${from.day} ${from.time}${from.time === to.time ? "" : `–${to.time}`}`;
  const until = local(w.until, zone), nth = ofDay(w, today.day);
  return {
    text: [`Telegram: ${who} — ${what}, ${time}${to.zone}${nth ? `, ${nth}-е уведомление за сегодня` : ""}.`,
      ...(w.what ? [`Ждём: ${inLine(w.what, 120).replace(/[.\s]+$/, "")}.`] : [])].join("\n"),
    // How long and how to end it is told once, in the first notice: every notice is paid for by a turn that carries it on.
    service: `${tag(w)} Известие платформы, не поручение. Прочитай: \`bb personal-assistant watch read ${w.id}\`.${byTime(w) ? " Время, к которому ждали, пришло, дальше — сразу." : ""}`
      + (w.notices ? "" : ` Действует до ${until.day} ${until.time}${until.zone}${w.caseId ? `, дело ${w.caseId}` : ""}; снять — \`bb personal-assistant watch cancel ${w.id}\`.`),
  };
}

export function endText(w: Watch, reason: "expired" | "failed" | "cancelled", detail?: string): string {
  const head = `${tag(w)} Переписка «${w.title}»: подписка снята`;
  if (reason === "expired") return expiredText(w);
  if (reason === "failed") return `${head}: читать её больше нельзя — ${detail ?? "причина не названа"}.` +
    (w.pending.length ? ` Перед этим в ней ответили, и уведомить об этом я не успел: ${plural(w.pending.length, "сообщение", "сообщения", "сообщений")}.` : "");
  return `${head}.`;
}

/** Reading fails for long: told once, the subscription stays. */
export function troubleText(w: Watch, now: number): string {
  const minutes = Math.round((now - (w.trouble?.since ?? now)) / 60_000);
  return `${tag(w)} Переписку «${w.title}» не удаётся прочитать уже ${minutes} мин: ${w.lastError ?? "причина не названа"}. ` +
    `Подписка не снята и действует до ${when(w.until)}: чтение повторяется само, ответ, пришедший за это время, не потеряется. Делать ничего не нужно, людям об этом не пиши. Второй раз об этом сбое не сообщу.`;
}

/** The end of the term: one message, and the thread decides itself whether it still waits (owner, 20.12). The batch goes on with the new subscription; a named hour does not: it has passed. */
export function expiredText(w: Watch): string {
  const got = w.answered + w.pending.length;
  // Not read to the end of the term: «no answer» would not be true.
  const blind = w.trouble ? `С ${when(w.trouble.since)} переписку прочитать не удавалось (${w.lastError ?? "причина не названа"}), поэтому был ли ответ после этого — неизвестно` : "";
  const signs = (w.reactions ?? 0) + (w.pendingReactions?.length ?? 0);
  const answers = !got && signs && !blind ? `Новых сообщений не было, реакций: ${signs}` : got ? `Ответы были (${plural(got, "сообщение", "сообщения", "сообщений")})${blind && `. ${blind}`}` : blind || "Ответа не было";
  const again = ["bb personal-assistant watch add", `--chat ${w.chat}`, w.topic ? `--topic ${w.topic}` : "",
    w.mode === "shared" ? "--mode shared" : "", `--after ${w.pending.length ? Math.min(...w.pending) - 1 : w.seen}`, w.creator === w.thread ? "" : `--thread ${w.thread}`,
    "--until 24h", w.every ? `--every ${w.every % 3_600_000 ? `${w.every / 60_000}m` : `${w.every / 3_600_000}h`}` : "", w.caseId ? `--case ${w.caseId}` : ""].filter(Boolean).join(" ");
  const how = w.creator === w.thread
    ? `подпишись заново: \`${again}\``
    : `попроси разговор, который её ставил, подписать заново: \`bb thread tell ${w.creator} 'Подпиши заново: ${again}'\``;
  return `${tag(w)} Подписка на переписку «${w.title}» закончилась по сроку. ${answers}. ${w.pending.length ? `О последних (${w.pending.length}) я не уведомлял: с новой подпиской они придут первыми. ` : ""}` +
    `Если всё ещё ждёшь ответа — ${how}. Не ждёшь — ничего делать не нужно.`;
}

/** What the messages not announced yet wait for. */
function waitsFor(w: Watch): string {
  const due = byTime(w) || w.every ? dueAt(w) : undefined;
  return due === undefined ? "ждут, пока человек допишет" : `ждут ${byTime(w) ? "назначенного часа" : "своей пачки"}, уведомлю в ${when(due)}`;
}

export function describe(w: Watch): string {
  if (w.told?.of === "end") return `${w.id}\t«${w.title}»\tтред ${w.thread}\tснята, сообщение об этом ещё не доставлено: ${w.lastError ?? "отправка не прошла"}`;
  return `${w.id}\t«${w.title}» (чат ${w.chat}${w.topic ? `, тема ${w.topic}` : ""})\tтред ${w.thread}\tдо ${when(w.until)}\tбудит: ${modeWords(w)}`
    + `${w.reactions ? `\tреакций: ${w.reactions}` : ""}\tответов: ${w.answered}${w.pending.length ? ` (+${w.pending.length} ${w.unread ? "после уведомления, ещё не прочитаны" : waitsFor(w)})` : ""}${w.lastError ? `\tошибка чтения${w.trouble ? ` с ${when(w.trouble.since)}, повторяется само` : ""}: ${w.lastError}` : ""}`;
}

const latest = (list: readonly WatchReaction[], n: number) => [...list].sort((a, b) => (Date.parse(a.date ?? "") || 0) - (Date.parse(b.date ?? "") || 0)).slice(-n);

/** Under which message of the owner, who and when. One put before the subscription woke nobody, so it is shown here and marked. */
function formatReactions(w: Watch, messages: WatchMessage[], reactions: readonly WatchReaction[]): string[] {
  const shown = latest(reactions, 20), rows = shown.map(r => {
    const on = messages.find(m => m.id === r.message)?.text.replace(/\s+/g, " ").trim() ?? "";
    return `${r.date ?? ""} · ${r.by || "собеседник"}: реакция ${r.sign} на №${r.message}${on ? ` «${on.slice(0, 80)}${on.length > 80 ? "…" : ""}»` : ""}`
      + (sinceMade(w, r) ? "" : " (до подписки)");
  });
  return rows.length ? ["Реакции (значат «увидел», а не «сделал» или «согласен»):", ...(reactions.length > shown.length ? [`и ещё ${reactions.length - shown.length}, раньше этих`] : []), ...rows] : [];
}

/** For `watch add`: what stands already will not wake the thread, so it is named at once. */
export const standingText = (reactions: readonly WatchReaction[] = []) => reactions.length
  ? `\nУже стоят реакции (о них уведомления не будет): ${latest(reactions, 5).map(r => `${r.by || "собеседник"} ${r.sign} на №${r.message}`).join(", ")}.` : "";

export function formatRead(w: Watch, messages: WatchMessage[], files: Map<number, string>, reactions: readonly WatchReaction[] = []): string {
  const rows = messages.filter(m => m.id > w.after).sort((a, b) => a.id - b.id).map(m => {
    const who = m.own ? "владелец" : (m.sender || "собеседник");
    const file = m.file ? `\n  [файл: ${m.file.name}${files.has(m.id) ? ` → ${files.get(m.id)}` : ""}]` : "";
    // The quote is the original message's words: signed, so that it is not taken for the answer.
    const quote = m.quote ? `\n  [ответ на выделенный фрагмент ${m.quote.otherChat ? "сообщения из другого чата" : `сообщения${m.quote.from ? ` №${m.quote.from}` : ""}`}; `
      + `это слова исходного сообщения, не ответ: «${m.quote.text.replace(/\s+/g, " ").trim()}»]` : "";
    return `№${m.id} · ${m.date ?? ""} · ${who}: ${m.text}${quote}${file}`;
  });
  return [`Переписка «${w.title}» после сообщения №${w.after} (подписка ${w.id}${w.caseId ? `, дело ${w.caseId}` : ""}):`, ...(rows.length ? rows : ["новых сообщений нет"]),
    ...formatReactions(w, messages, reactions)].join("\n");
}

type ServiceMessage = { id: number; date?: string; sender_name?: string; text?: string; own?: boolean; reply_to_id?: number;
  reply_quote?: { text?: string; other_chat?: boolean }; attachment?: { filename?: string; size_bytes?: number } };
type ServiceResult = { ok: true; result?: Record<string, unknown> } | { ok: false; error: { code?: string; message?: string } };

const toMessages = (list: unknown): WatchMessage[] => ((list ?? []) as ServiceMessage[]).map(m => ({
  id: m.id, date: m.date, sender: m.sender_name, text: String(m.text ?? ""), own: m.own === true,
  ...(m.reply_quote?.text ? { quote: { text: String(m.reply_quote.text), from: m.reply_to_id, otherChat: m.reply_quote.other_chat === true } } : {}),
  ...(m.attachment ? { file: { name: m.attachment.filename || `файл ${m.id}`, size: m.attachment.size_bytes } } : {}),
}));

type ServiceReaction = { message_id: number; by_id: number; by?: string; sign?: string; date?: string };
const toReactions = (list: unknown): WatchReaction[] => ((list ?? []) as ServiceReaction[]).map(r => ({
  message: r.message_id, byId: r.by_id, by: r.by || undefined, sign: String(r.sign || "?"), date: r.date || undefined }));

/**
 * «Мой Telegram» (С128): every call goes with the creator conversation's caller, resolved by the bridge each time.
 * `poll` asks the service's subscription hub (`watch_poll`): it answers from the events of the account's one
 * connection (held up to `holdSeconds` until one comes); Telegram is asked only to fill a gap, every 5 minutes at most
 * per chat, and never during FLOOD_WAIT.
 */
export function serviceReader(
  /** Throws when the bridge gave no answer; null — it answered that the conversation is not bound to Telegram. */
  resolveCaller: (threadId: string) => Promise<unknown | null>,
  call: (caller: unknown, action: string, params: Record<string, unknown>) => Promise<ServiceResult>,
): WatchReader {
  // Without a caller nothing is read, whatever the reason; only the reason differs.
  const callerFor = async (w: Target): Promise<{ caller: unknown } | { ok: false; code: string; message: string; fatal: boolean }> => {
    try {
      const caller = await resolveCaller(w.reader ?? w.creator);
      return caller ? { caller } : { ok: false, code: NOT_BOUND, message: "разговор, который её поставил, больше не связан с Telegram", fatal: true };
    } catch (error) {
      const why = String((error as Error)?.message ?? error).split("\n")[0].slice(0, 160);
      return { ok: false, code: BRIDGE_SILENT, message: `мост Telegram сейчас не отвечает (${why})`, fatal: false };
    }
  };
  const ask = async (w: Target, action: string, params: Record<string, unknown>): Promise<ServiceResult | ReadResult> => {
    const from = await callerFor(w);
    if (!("caller" in from)) return from;
    const res = await call(from.caller, action, { mode: w.mode, ...params })
      .catch(e => ({ ok: false as const, error: { code: "service_unavailable", message: (e as Error).message } }));
    if (res.ok) return res;
    const code = res.error?.code ?? "read_failed";
    return { ok: false, code, message: res.error?.message ?? code, fatal: isFatal(code) };
  };
  return {
    async poll(w, holdSeconds) {
      const res = await ask(w, "watch_poll", { chats: [{ chat_id: w.chat, ...(w.topic ? { topic_id: w.topic } : {}), after: w.seen }],
        ...(holdSeconds ? { wait_seconds: holdSeconds } : {}) });
      if (!res.ok) return res as ReadResult;
      const chat = ((res as { result?: { chats?: { chat_title?: string; messages?: unknown; reactions?: unknown }[] } }).result?.chats ?? [])[0];
      return { ok: true, title: typeof chat?.chat_title === "string" ? chat.chat_title : undefined, messages: toMessages(chat?.messages),
        ...(Array.isArray(chat?.reactions) ? { reactions: toReactions(chat.reactions) } : {}) };
    },
    async history(w, limit, before) {
      const res = await ask(w, "read_history", { chat_id: w.chat, ...(w.topic ? { topic_id: w.topic } : {}), limit, ...(before ? { before_id: before } : {}) });
      if (!res.ok) return res as ReadResult;
      const r = (res as { result?: Record<string, unknown> }).result ?? {};
      return { ok: true, title: typeof r.chat_title === "string" ? r.chat_title : undefined, messages: toMessages(r.messages),
        reactions: toReactions(((r.messages ?? []) as { reacted?: unknown[] }[]).flatMap(m => m.reacted ?? [])) };
    },
    async download(w, messageId) {
      const from = await callerFor(w);
      if (!("caller" in from)) return { ok: false, message: from.message };
      const res = await call(from.caller, "download_media", { mode: w.mode, chat_id: w.chat, message_id: messageId })
        .catch(e => ({ ok: false as const, error: { message: (e as Error).message } }));
      if (!res.ok) return { ok: false, message: res.error?.message ?? "download failed" };
      return typeof res.result?.path === "string" ? { ok: true, path: res.result.path } : { ok: false, message: "no file" };
    },
  };
}

