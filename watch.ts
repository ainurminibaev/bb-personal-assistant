import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";

/**
 * С29: a thread subscribes to the answer in one Telegram chat. The plugin reads the chat in the background with the
 * rights of the conversation that created the subscription; when the other side answered, the subscribed thread gets
 * ONE message — however many messages and files came — and reads them itself with `watch read`.
 *
 * Like the reception of the agents' list: a batch is held until the person goes quiet (or a cap passes), one short
 * signal is sent, the contents are read on demand. Nothing here reads the meaning of a message: only ids, authors and
 * dates. Docs: ai_agents docs/tasks/people-messages.md.
 */

export const POLL_MS = 30_000;          // one read of each live subscription
export const QUIET_MS = 25_000;         // a batch closes when the person has written nothing this long…
export const CAP_MS = 180_000;          // …or this long after its first message, if they keep writing
export const MAX_LIFE_MS = 14 * 86_400_000;
export const FAILURES_TO_STOP = 20;     // ~10 minutes of reads failing for a reason that may pass
const READ_LIMIT = 50;

export type WatchSource = "telegram" | "command";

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
  creator: string;        // the conversation whose rights read the chat
  until: number;
  caseId?: string;
  createdAt: number;
  pending: number[];      // the person's messages not announced yet
  firstAt?: number;
  lastAt?: number;
  answered: number;       // the person's messages already announced
  files: number;          // of them, with a file
  pendingFiles: number;
  notices: number;
  failures: number;
  lastError?: string;
}

export interface WatchMessage {
  id: number;
  date?: string;
  sender?: string;
  text: string;
  own: boolean;           // written from the connected account itself (the owner), not by the person
  file?: { name: string; size?: number };
}

export type ReadResult =
  | { ok: true; title?: string; messages: WatchMessage[] }
  | { ok: false; code: string; message: string; fatal: boolean };

export interface WatchReader {
  read(w: Pick<Watch, "source" | "mode" | "chat" | "topic" | "creator">, limit: number): Promise<ReadResult>;
  download(w: Pick<Watch, "source" | "mode" | "chat" | "topic" | "creator">, messageId: number): Promise<{ ok: true; path: string } | { ok: false; message: string }>;
}

/** Service refusals that will not pass by themselves: the subscription ends at once and says why. */
const FATAL = new Set(["chat_access_denied", "not_connected", "session_revoked", "personal_dm_only", "caller_not_bound", "invalid_chat_id", "reader_missing"]);
export const isFatal = (code: string) => FATAL.has(code);

export function newId(): string {
  return `w-${randomBytes(3).toString("hex")}`;
}

/** «2026-12-20T18:00», «2d», «36h», «90m» → a moment; null when unreadable, in the past or beyond 14 days. */
export function parseUntil(text: string, now: number): number | null {
  const rel = /^(\d+)\s*([dhm])$/i.exec(text.trim());
  const at = rel
    ? now + Number(rel[1]) * ({ d: 86_400_000, h: 3_600_000, m: 60_000 } as Record<string, number>)[rel[2].toLowerCase()]
    : Date.parse(text.trim());
  if (!Number.isFinite(at) || at <= now || at - now > MAX_LIFE_MS) return null;
  return at;
}

function dateOf(m: WatchMessage, now: number): number {
  const t = m.date ? Date.parse(m.date) : NaN;
  return Number.isFinite(t) && t <= now ? t : now;
}

/**
 * One read applied to a subscription. Returns the updated subscription and, when a batch is complete, the notice
 * to send. Own messages (the owner wrote in the chat himself) move the window but never wake the thread.
 */
export function step(w: Watch, messages: WatchMessage[], now: number): { watch: Watch; notice: { count: number; files: number } | null } {
  const next: Watch = { ...w, pending: [...w.pending], failures: 0, lastError: undefined };
  const fresh = messages.filter(m => m.id > next.seen).sort((a, b) => a.id - b.id);
  for (const m of fresh) {
    next.seen = Math.max(next.seen, m.id);
    if (m.own || m.id <= next.after) continue;
    const at = dateOf(m, now);
    next.pending.push(m.id);
    if (m.file) next.pendingFiles += 1;
    next.firstAt = next.firstAt === undefined ? at : Math.min(next.firstAt, at);
    next.lastAt = next.lastAt === undefined ? at : Math.max(next.lastAt, at);
  }
  if (!next.pending.length || next.firstAt === undefined || next.lastAt === undefined) return { watch: next, notice: null };
  if (now - next.lastAt < QUIET_MS && now - next.firstAt < CAP_MS) return { watch: next, notice: null };
  const notice = { count: next.pending.length, files: next.pendingFiles };
  return { watch: next, notice };
}

/** After the notice is delivered: the batch counts as announced. */
export function announced(w: Watch): Watch {
  return { ...w, answered: w.answered + w.pending.length, files: w.files + w.pendingFiles, pending: [], pendingFiles: 0,
    firstAt: undefined, lastAt: undefined, notices: w.notices + 1 };
}

const plural = (n: number, one: string, few: string, many: string) => {
  const d = n % 10, h = n % 100;
  return `${n} ${d === 1 && h !== 11 ? one : d >= 2 && d <= 4 && (h < 12 || h > 14) ? few : many}`;
};

export const when = (ms: number) => new Date(ms).toISOString().slice(0, 16).replace("T", " ") + " UTC";

export function noticeText(w: Watch, n: { count: number; files: number }): string {
  const what = [plural(n.count, "сообщение", "сообщения", "сообщений"), n.files ? plural(n.files, "файл", "файла", "файлов") : null]
    .filter(Boolean).join(", ");
  return [
    `[подписка ${w.id}] Ответили в переписке «${w.title}»: ${what}.`,
    `Прочитай всё с файлами: \`bb personal-assistant watch read ${w.id}\`.`,
    `Подписка действует до ${when(w.until)}${w.caseId ? `, дело ${w.caseId}` : ""}; снять — \`bb personal-assistant watch cancel ${w.id}\`.`,
  ].join("\n");
}

export function endText(w: Watch, reason: "expired" | "failed" | "cancelled", detail?: string): string {
  const head = `[подписка ${w.id}] Переписка «${w.title}»: подписка снята`;
  if (reason === "expired")
    return `${head} по сроку. ${w.answered || w.pending.length ? `Ответ был (${plural(w.answered + w.pending.length, "сообщение", "сообщения", "сообщений")}).` : "Ответа не было."}`;
  if (reason === "failed") return `${head}: читать её больше нельзя — ${detail ?? "причина не названа"}.`;
  return `${head}.`;
}

export function describe(w: Watch): string {
  return `${w.id}\t«${w.title}» (чат ${w.chat}${w.topic ? `, тема ${w.topic}` : ""})\tтред ${w.thread}\tдо ${when(w.until)}`
    + `\tответов: ${w.answered}${w.pending.length ? ` (+${w.pending.length} ждут тишины)` : ""}${w.lastError ? `\tошибка чтения: ${w.lastError}` : ""}`;
}

export function formatRead(w: Watch, messages: WatchMessage[], files: Map<number, string>): string {
  const rows = messages.filter(m => m.id > w.after).sort((a, b) => a.id - b.id).map(m => {
    const who = m.own ? "владелец" : (m.sender || "собеседник");
    const file = m.file ? `\n  [файл: ${m.file.name}${files.has(m.id) ? ` → ${files.get(m.id)}` : ""}]` : "";
    return `№${m.id} · ${m.date ?? ""} · ${who}: ${m.text}${file}`;
  });
  return [`Переписка «${w.title}» после сообщения №${w.after} (подписка ${w.id}):`, ...(rows.length ? rows : ["новых сообщений нет"])].join("\n");
}

/** The installation's own reading command (setting `watchReader`): `read` and `download`, JSON on stdout. */
export function commandReader(path: () => string): Pick<WatchReader, "read" | "download"> {
  const run = (args: string[]) => new Promise<unknown>((resolve, reject) => {
    const cmd = path();
    if (!cmd) return reject(Object.assign(new Error("no reading command is set for subscriptions"), { code: "reader_missing" }));
    execFile(cmd, args, { timeout: 60_000, maxBuffer: 8 << 20 }, (err, stdout) => {
      if (err) return reject(err);
      try { resolve(JSON.parse(stdout)); } catch (e) { reject(e); }
    });
  });
  return {
    async read(w, limit) {
      try {
        const out = await run(["read", "--chat", String(w.chat), ...(w.topic ? ["--topic", String(w.topic)] : []), "--limit", String(limit)]) as
          { title?: string; messages?: WatchMessage[]; error?: { code?: string; message?: string } };
        if (out?.error) return { ok: false, code: out.error.code ?? "read_failed", message: out.error.message ?? "read failed", fatal: isFatal(out.error.code ?? "") };
        return { ok: true, title: out?.title, messages: (out?.messages ?? []).map(m => ({ ...m, own: Boolean(m.own), text: String(m.text ?? "") })) };
      } catch (e) {
        const code = (e as { code?: unknown }).code === "reader_missing" ? "reader_missing" : "read_failed";
        return { ok: false, code, message: (e as Error).message, fatal: isFatal(code) };
      }
    },
    async download(w, messageId) {
      try {
        const out = await run(["download", "--chat", String(w.chat), "--message", String(messageId)]) as { path?: string; error?: { message?: string } };
        return out?.path ? { ok: true, path: out.path } : { ok: false, message: out?.error?.message ?? "no file" };
      } catch (e) { return { ok: false, message: (e as Error).message }; }
    },
  };
}

type ServiceMessage = { id: number; date?: string; sender_name?: string; text?: string; own?: boolean; attachment?: { filename?: string; size_bytes?: number } };
type ServiceResult = { ok: true; result?: Record<string, unknown> } | { ok: false; error: { code?: string; message?: string } };

/** «Мой Telegram» (С128): every read goes with the creator conversation's caller, resolved by the bridge each time. */
export function serviceReader(
  resolveCaller: (threadId: string) => Promise<unknown | null>,
  call: (caller: unknown, action: string, params: Record<string, unknown>) => Promise<ServiceResult>,
): Pick<WatchReader, "read" | "download"> {
  return {
    async read(w, limit) {
      const caller = await resolveCaller(w.creator).catch(() => null);
      if (!caller) return { ok: false, code: "caller_not_bound", message: "the conversation that made the subscription is no longer bound to Telegram", fatal: true };
      const res = await call(caller, "read_history", { mode: w.mode, chat_id: w.chat, ...(w.topic ? { topic_id: w.topic } : {}), limit })
        .catch(e => ({ ok: false as const, error: { code: "service_unavailable", message: (e as Error).message } }));
      if (!res.ok) {
        const code = res.error?.code ?? "read_failed";
        return { ok: false, code, message: res.error?.message ?? code, fatal: isFatal(code) };
      }
      const r = res.result ?? {};
      return {
        ok: true,
        title: typeof r.chat_title === "string" ? r.chat_title : undefined,
        messages: ((r.messages ?? []) as ServiceMessage[]).map(m => ({
          id: m.id, date: m.date, sender: m.sender_name, text: String(m.text ?? ""), own: m.own === true,
          ...(m.attachment ? { file: { name: m.attachment.filename || `файл ${m.id}`, size: m.attachment.size_bytes } } : {}),
        })),
      };
    },
    async download(w, messageId) {
      const caller = await resolveCaller(w.creator).catch(() => null);
      if (!caller) return { ok: false, message: "the conversation that made the subscription is no longer bound to Telegram" };
      const res = await call(caller, "download_media", { mode: w.mode, chat_id: w.chat, message_id: messageId })
        .catch(e => ({ ok: false as const, error: { message: (e as Error).message } }));
      if (!res.ok) return { ok: false, message: res.error?.message ?? "download failed" };
      return typeof res.result?.path === "string" ? { ok: true, path: res.result.path } : { ok: false, message: "no file" };
    },
  };
}

export { READ_LIMIT };
