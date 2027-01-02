import { carriedOn } from "./limit-return";
import { execFile } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { isAbsolute, join, resolve, sep } from "node:path";
import type { BbPluginApi } from "@bb/plugin-sdk";
import { z } from "zod";
import {
  acquireDeliveryLease, cardOfRow, together, unsignedNote, checkCases, closeCase, findCases, formatDeliveryTarget, listCases, lostCards, openHolder,
  normalizeDeliveryTarget, noteElsewhere, openCase, readCard, recordDelivery, recordDeliveryFailure,
  readIndex, recordCleanup, releaseDeliveryLease, setCase, workState,
  type Card, type DeliveryTarget, type IndexRow,
} from "./cases";
import { askMissing, overdueReport, raised, sayOnly, waitOver, type WaitView } from "./case-waits";
import { termOf } from "./case-term";
import { placeViewer } from "./place-access";
import { cleanUpCase, closerOf, writersOf, closerWords, closingRefusal, waitingRefusal, recordingOfThread, type Closer } from "./case-cleanup";
import { DAILY_ASK } from "./daily-ask";
import { programResults } from "./own-runs";
import { editLedger, endedLines, endWords, lostWords, messageOut, readLedger, settled, type PlaceMessage, type Rec, notResult, resultTurn } from "./assignment-ends";
import { organizationOf, parsePeople, parseSimpleYaml } from "./team";
import { appendTrace, tryTrace, findTraces, firstTaskKey, formatSeen, isMessageOf, isTaskLink, mayAnswer, taskRefs, KIND_WORDS, ORIGIN_WORDS, receivedOf, caseOutcome, mayName, outcomeOf, outcomeWords, placeOf, readTraces, sameSpace, type Outcome, type PlaceKind, type Trace, type Viewer } from "./traces";
import { taskFormat, employeeTrackers, trackerRights, type CatalogSource } from "./tracker-access";

/**
 * `bb personal-assistant case …` — the CLI over local/cases/.
 * Every call knows which conversation it came from (the thread's Telegram chat via the bridge, or the conversation's
 * root thread); a chat sees and changes only its own cases. Only the installation's coordinator thread may use `--all`.
 */

type Thread = { id: string; title?: string; parentThreadId?: string | null; sourceThreadId?: string | null };
const bridgeStatus = z.object({
  chatBindings: z.array(z.object({ topicId: z.number().nullish(), threadId: z.string().nullish() }).passthrough()).default([]),
}).passthrough();
const TELEGRAM_TITLE = /( — группа «|^группа «|^личка «)/;

const conversation = z.object({
  kind: z.enum(["owner", "group", "person"]).optional(),
  chatId: z.union([z.number(), z.string()]),
  topicId: z.number().nullish(),
}).passthrough().nullable();

export interface ChatContext {
  key: string;
  defaultDeliver: DeliveryTarget | null;
  kind?: PlaceKind;
  /** The bridge did not answer (an error, a restart, too long): which conversation this is, is not known. */
  silent?: boolean;
  /** The bridge did answer: another thread leads this conversation now (/new). `silent` stands too: nothing is written. */
  moved?: boolean;
}

const whose = z.object({ channel: z.string().optional(), rootThreadId: z.string() }).passthrough().nullable();
const archiveAnswer = z.object({ json: z.string() });
/** How long one command waits for the bridge, all its calls together: past it, the bridge «did not answer» — nothing
 * is linked on it. */
export const BRIDGE_WAIT_MS = 4000;
/** The moment a command stops waiting for the bridge: one for the whole command, every call gets only what is left. */
export const bridgeDeadline = () => Date.now() + BRIDGE_WAIT_MS;
export const LATE = Symbol("late");

/** A call raced against the command's deadline: LATE when the time is out, null when it failed. */
export async function within<T>(call: () => Promise<T>, until: number): Promise<T | null | typeof LATE> {
  const left = until - Date.now();
  if (left <= 0) return LATE;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<typeof LATE>(done => { timer = setTimeout(() => done(LATE), left); });
  return Promise.race([call().catch(() => null), late]).finally(() => clearTimeout(timer));
}

/** A read of the bridge's archive as a conversation may read it (the bridge checks rights and membership). */
async function archive(sdk: BbPluginApi["sdk"], input: Record<string, unknown>, until: number): Promise<unknown> {
  const r = await within(() => sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "searchArchive", input: input as never, outputSchema: archiveAnswer }), until);
  try { return r && r !== LATE ? JSON.parse(r.json) : null; } catch { return null; }
}

const people = z.array(z.object({ id: z.number() }).passthrough());

/**
 * Who of this installation is a person, by Telegram id: the organization's people and the bridge's list of people with
 * rights — without the organization's agent bots. The archive does not mark a bot: a sender is a person only when one of
 * these lists names them; anyone else (a bot, a stranger) is not taken for the one who asked.
 */
async function peopleOf(sdk: BbPluginApi["sdk"], installation: string | undefined, until: number): Promise<Set<string>> {
  const ids = new Set<string>();
  const org = organizationOf(installation);
  if (org) try { for (const p of parsePeople(readFileSync(join(org.clone, "organization.yml"), "utf8"))) if (p.telegram) ids.add(String(p.telegram)); } catch { /* none */ }
  const [rights, settings] = await Promise.all([
    within(() => sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "rightsAccess", input: null as never, outputSchema: people }), until),
    within(() => sdk.plugins.getSettings({ pluginId: "telegram-projects" }) as Promise<{ values?: Record<string, unknown> }>, until),
  ]);
  if (rights && rights !== LATE) for (const p of rights) ids.add(String(p.id));
  const bots = settings && settings !== LATE ? String(settings.values?.agentBots ?? "").split(/[\s,]+/).filter(Boolean) : [];
  for (const b of bots) ids.delete(b);
  return ids;
}

/**
 * The author of the asking message, from the bridge's archive: who gave the assignment, by id. Only a message of this
 * very chat and topic, written by a person (peopleOf); anything else — another topic, a bot, no answer — gives nobody.
 */
export async function authorOf(sdk: BbPluginApi["sdk"], threadId: string, message: number, chatKey: string,
  installation: string | undefined, until: number): Promise<{ name: string; id: string } | null> {
  const here = /^tg:(-?\d+):(\d+)$/.exec(chatKey);
  if (!here) return null;
  const [m, humans] = await Promise.all([
    archive(sdk, { threadId, message: { message } }, until) as Promise<{ chat?: number; topic?: number; author?: string; authorId?: number } | null>,
    peopleOf(sdk, installation, until),
  ]);
  if (!m || !Number.isSafeInteger(m.authorId) || Number(m.authorId) <= 0) return null;
  if (String(m.chat) !== here[1] || String(m.topic ?? 0) !== here[2]) return null;
  if (!humans.has(String(m.authorId))) return null;
  return { name: (m.author ?? "").trim(), id: String(m.authorId) };
}

/**
 * Is the person of this private conversation a member of a group: the bridge answers a search of that group made
 * as this conversation — it reads the group only for a member (Telegram's getChatMember, the same check as for the
 * search of the archive). No answer in time — not a member: nothing is linked on a guess.
 */
async function memberOf(sdk: BbPluginApi["sdk"], threadId: string, group: string, until: number): Promise<boolean> {
  const chat = /^tg:(-\d+):/.exec(group)?.[1];
  if (!chat) return false;
  const r = await archive(sdk, { threadId, chat, last: 1 }, until) as { coverage?: { complete?: boolean } } | null;
  return r?.coverage?.complete === true;
}

/** Case commands that only read: the coordinator thread may run them with a silent bridge, as the owner's view of all. */
const READING = new Set(["show", "list", "find", "check"]);
/** The one line a reading command of the coordinator thread adds when the bridge did not answer. */
export const BRIDGE_SILENT_OWNER = "мост не ответил: показаны все дела, место этого разговора не определено";

/** BB says so itself: there is no such plugin here, or it is too old for this question. Any other failure is a failure. */
const notThere = (e: unknown) => ["unknown_method", "unknown_plugin", "plugin_not_found"].includes(String((e as { code?: unknown })?.code ?? ""))
  || /has no rpc method|unknown plugin|^plugin_not_found/.test(e instanceof Error ? e.message : "");

/**
 * What the bridge says of a conversation: its answer (null is an answer too — no Telegram chat), "absent" when this BB
 * has nobody to ask, "moved" when another thread leads the conversation now, "silent" when it failed, is restarting, is
 * not running or did not answer in time.
 */
async function askBridge<T>(sdk: BbPluginApi["sdk"], method: string, threadId: string, outputSchema: z.ZodType<T, z.ZodTypeDef, unknown>,
  until: number): Promise<{ said: T } | "absent" | "moved" | "silent"> {
  const r = await within(async () => sdk.plugins.callRpc({ pluginId: "telegram-projects", method, input: { threadId }, outputSchema })
    .then(said => ({ said }), e => notThere(e) ? "absent" as const
      : /\bconversation_moved\b/.test(e instanceof Error ? e.message : "") ? "moved" as const : "silent" as const), until);
  return r === LATE || r === null ? "silent" : r;
}

const MOVED = "Этот разговор ведёт уже другой тред (его начали заново), отсюда его дела не видны и не записываются. "
  + "Повторять не нужно: отдай итог тому, кто поставил задачу, или попроси нынешний тред разговора записать это.";

export async function chatContextOf(sdk: BbPluginApi["sdk"], threadId: string, until = bridgeDeadline()): Promise<ChatContext> {
  // The place is not known: neither «a conversation without a chat» nor anybody else's. Nothing is written from here.
  const unknown: ChatContext = { key: `silent:${threadId}`, defaultDeliver: null, kind: "other", silent: true };
  // The bridge knows the Telegram chat and topic of a thread (or of its conversation, for a subthread): numbers do not
  // change when a topic or a group is renamed, and two people with one name are two chats.
  const place = await askBridge(sdk, "conversationOf", threadId, conversation, until);
  if (place === "moved") return { ...unknown, moved: true };
  if (place === "silent") return unknown;
  const conv = place === "absent" ? null : place.said;
  if (conv) {
    const key = `tg:${conv.chatId}:${conv.topicId ?? 0}`;
    let defaultDeliver: DeliveryTarget | null = null;
    if (conv.kind === "owner") defaultDeliver = { person: "owner" };
    else if (conv.kind === "person") defaultDeliver = { person: String(conv.chatId) };
    else if (conv.kind === "group" || Number(conv.chatId) < 0) {
      defaultDeliver = { chat: String(conv.chatId), ...(conv.topicId ? { topic: String(conv.topicId) } : {}) };
    } else if (conv.chatId !== undefined) {
      defaultDeliver = { person: String(conv.chatId) };
    }
    const kind: PlaceKind = conv.kind ?? (Number(conv.chatId) < 0 ? "group" : "person");
    return { key, defaultDeliver, kind };
  }
  // A conversation of another channel (Bitrix24, MAX): the bridge names no Telegram place for it. It has its own cases,
  // and its title — which people there can choose — never stands for a Telegram chat.
  const asked = await askBridge(sdk, "resolveThreadCaller", threadId, whose, until);
  if (asked === "silent" || asked === "moved") return unknown;
  const caller = asked === "absent" ? null : asked.said;
  if (caller?.channel) return { key: `thread:${caller.rootThreadId}`, defaultDeliver: null, kind: "other" };
  // The bridge knows the question and named no Telegram chat: neither the owner's chat nor a title stands for one.
  if (place !== "absent" && caller) return unknown;   // its two answers do not agree
  const named = place === "absent";
  // An older bridge without conversationOf: the binding of the owner's chat, then the conversation's title.
  const get = async (id: string) => (await sdk.threads.get({ threadId: id })) as unknown as Thread;
  let t = await get(threadId);
  for (let i = 0; i < 12 && t.parentThreadId; i++) t = await get(t.parentThreadId);
  const answer = await within(() => sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "status", input: null, outputSchema: bridgeStatus }), until);
  const status = answer === LATE ? null : answer;
  if (named && status?.chatBindings.some(b => b.threadId === t.id && (b.topicId ?? 0) === 0)) {
    return { key: "tg:owner", defaultDeliver: { person: "owner" }, kind: "owner" };
  }
  // A bridge that has other channels and could not say whose thread this is: it may be a channel's, so no title.
  const nameable = asked !== "absent" || (answer !== LATE && !(status && "channels" in status));
  if (named && nameable && t.title && TELEGRAM_TITLE.test(t.title)) return { key: `tg:${t.title.trim()}`, defaultDeliver: null, kind: "other" };
  for (let i = 0; i < 12 && t.sourceThreadId; i++) t = await get(t.sourceThreadId).catch(() => ({ id: t.sourceThreadId! }));
  return { key: `thread:${t.id}`, defaultDeliver: null, kind: "other" };
}

/**
 * Who reads traces (mycelium step 1). The owner's conversation, the coordinator and a terminal see everything. A work
 * place of the organization — a group connected to this employee (employee.yml groups) or a private chat of a person
 * of the organization (organization.yml people) — sees other places only as markers. Without an organization, and for
 * anyone else, a place sees only its own traces.
 */
/** The catalog's name for a conversation: owner, group:<chat>:<topic>, person:<id>. */
function catalogChat(chat: ChatContext): string | undefined {
  const m = /^tg:(-?\d+):(\d+)$/.exec(chat.key);
  if (chat.kind === "owner") return "owner";
  if (!m) return undefined;
  return Number(m[1]) < 0 ? `group:${m[1]}:${m[2]}` : `person:${m[1]}`;
}

const catalogRegistry = z.object({ sources: z.array(z.any()).default([]) }).passthrough();

/** Which tracker services this place has the right to (tracker-access.ts: the catalog's grant, else the employee's). */
async function rightsOf(bb: BbPluginApi, installation: string | undefined, ctx: { threadId?: string; projectId?: string },
  chat: ChatContext): Promise<(service: string) => boolean> {
  const reg = await bb.sdk.plugins.callRpc({ pluginId: "tool-catalog", method: "registry", input: null, outputSchema: catalogRegistry })
    .catch(() => null);
  const project = ctx.projectId ? await bb.sdk.projects.get({ projectId: ctx.projectId }).catch(() => undefined) as { name?: string } | undefined : undefined;
  return trackerRights((reg?.sources ?? null) as CatalogSource[] | null,
    { projectId: ctx.projectId, projectName: project?.name, threadId: ctx.threadId, chat: catalogChat(chat) }, installation);
}

/**
 * When a work place may see a closed marker of another place's trace: the trace is tied to a case of this very chat
 * (its id or the same task link), or it names a tracker service this place has the right to.
 * Not known — no marker: the place gets the same answer as for a task nobody touched.
 */
async function markerRule(bb: BbPluginApi, root: string, installation: string | undefined, ctx: { threadId?: string; projectId?: string },
  chat: ChatContext): Promise<(t: Trace) => boolean> {
  const own = listCases(root, chat.key, true).flatMap(r => { try { const c = readCard(root, r.id); return [{ id: c.id, places: c.places }]; } catch { return []; } });
  const rights = readTraces(root).some(t => t.tracker) ? await rightsOf(bb, installation, ctx, chat) : () => false;
  return t => own.some(c => t.case === c.id || Boolean(t.space && c.places.some(p => sameSpace(p, t.space!))))
    || Boolean(t.tracker && rights(t.tracker));
}

/** Is a tracker connected for this place: a tracker space of the employee this place has the right to. A guest place
 * (a group outside the employee, a person outside the organization) is never told, however the tracker is connected. */
async function trackerConnected(bb: BbPluginApi, installation: string | undefined, ctx: { threadId?: string; projectId?: string },
  chat: ChatContext, owner: boolean, work: () => Promise<Viewer>): Promise<boolean> {
  const services = employeeTrackers(installation);
  if (!services.length) return false;
  if (owner) return true;
  if (!(await work()).work) return false;
  const rights = await rightsOf(bb, installation, ctx, chat);
  return services.some(rights);
}

/**
 * A case whose link is a tracker task (a bare task reference, «QRX-16», with a tracker connected for this place) and no
 * tracker trace: the status in the tracker is not known here — say so at the moment it matters, in the tool's answer,
 * not as a standing rule. An address is not a task, even with a number or a key in its path: whose host is the tracker's
 * is not known here.
 */
export function trackerHint(root: string, places: string[], connected: boolean): string | null {
  if (!connected) return null;
  const tasks = places.filter(isTaskLink);
  if (!tasks.length) return null;
  const seen = readTraces(root).some(t => t.kind === "tracker" && t.space && tasks.some(p => sameSpace(p, t.space!)));
  return seen ? null : "статус в трекере не записан — сверь его в трекере, прежде чем отвечать «не сделано»";
}

/** The case's task by the last trace of the tracker: closed there, or its status is not known here. */
function taskState(root: string, places: string[], connected: boolean): "closed" | "unknown" | null {
  if (!connected) return null;
  const tasks = places.filter(isTaskLink);
  if (!tasks.length) return null;
  const last = tasks.map(p => readTraces(root).filter(t => t.kind === "tracker" && t.space && sameSpace(p, t.space)).at(-1));
  return last.some(t => !t) ? "unknown" : last.every(t => t!.state === "done") ? "closed" : null;
}

/** The people's time zone as the bridge has it; a silent bridge does not hold the command: undefined is Moscow's. */
export async function bridgeZone(sdk: BbPluginApi["sdk"], until: number): Promise<string | undefined> {
  const got = await within(() => sdk.plugins.getSettings({ pluginId: "telegram-projects" }) as Promise<{ values?: Record<string, unknown> }>, until);
  const zone = got === LATE ? undefined : got?.values?.timeZone;
  return typeof zone === "string" && zone ? zone : undefined;
}

export function viewerOf(installation: string | undefined, chat: ChatContext, everything: boolean): Viewer {
  if (everything || chat.kind === "owner") return { key: chat.key, kind: "owner", work: true };
  const kind = chat.kind ?? placeOf(chat.key).kind;
  return { key: chat.key, kind, work: Boolean(installation) && workPlace(installation!, chat.key, kind) };
}

/** `installation` is the employee's folder in the organization copy (employees/<name>), not where the cases are kept:
 * with no coordinator project in the settings the cases live in the plugin's data folder. */
function workPlace(installation: string, key: string, kind: PlaceKind): boolean {
  const org = organizationOf(installation);
  const m = /^tg:(-?\d+):/.exec(key);
  if (!org || !m) return false;
  try {
    if (kind === "person") {
      const text = readFileSync(join(org.clone, "organization.yml"), "utf8");
      return parsePeople(text).some(p => p.approved && p.telegram === Number(m[1]));
    }
    if (kind === "group") {
      const file = join(org.clone, "employees", org.me, "employee.yml");
      const groups = existsSync(file) ? parseSimpleYaml(readFileSync(file, "utf8")).groups : undefined;
      return (Array.isArray(groups) ? groups : groups ? [groups] : []).map(String).includes(m[1]);
    }
  } catch { /* unreadable configuration: fail closed */ }
  return false;
}

export async function chatOf(sdk: BbPluginApi["sdk"], threadId: string): Promise<string> {
  return (await chatContextOf(sdk, threadId)).key;
}

const automationsList = z.array(z.object({ id: z.string(), enabled: z.boolean(), lastRunStatus: z.string().nullish(), lastRunAt: z.number().nullish(),
  trigger: z.object({ triggerType: z.string().optional(), cron: z.string().nullish(), runAt: z.number().nullish() }).passthrough().nullish(),
  execution: z.object({ mode: z.string().optional() }).passthrough().nullish() }).passthrough());

/** С143: one day of one month: meant for once, it comes again in a year. */
export const yearly = (cron: string | null | undefined) => {
  const [, , day, month] = (cron ?? "").trim().split(/\s+/);
  return Boolean(month) && /^\d/.test(day) && /^(\d{1,2}|[a-z]{3})$/i.test(month);
};

/** Enabled schedules of every project of this BB: a case may be watched by one that lives in another project than its conversation. */
export async function liveSchedules(sdk: BbPluginApi["sdk"], waitMs = 15_000, carried: Record<string, number> = {}): Promise<{ live: Set<string>; failing: Set<string>; programs: Set<string>; yearly: Set<string>; asleep: Set<string>; partial: boolean }> {
  const projects = (await sdk.projects.list({ includePersonal: true })) as { id: string }[];
  // One project that does not answer leaves its schedules unknown, not missing: the rest of the check goes on.
  const lists = await Promise.all(projects.map(p => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    return Promise.race([
      sdk.plugins.callRpc({ pluginId: "automations", method: "automations_list", input: { projectId: p.id }, outputSchema: automationsList }),
      new Promise<undefined>(resolve => { timer = setTimeout(resolve, waitMs, undefined); }),
    ]).catch(() => undefined).finally(() => clearTimeout(timer));
  }));
  const all = lists.flatMap(l => l ?? []), live = all.filter(a => a.enabled);
  return { live: new Set(live.map(a => a.id)), failing: new Set(live.filter(a => a.lastRunStatus === "failed" &&
    !(carried[a.id] && (a.lastRunAt ?? 0) <= carried[a.id] + 180_000)).map(a => a.id)),   // С158: its repeat did the work
    programs: new Set(live.filter(a => a.execution?.mode === "script").map(a => a.id)),
    yearly: new Set(live.filter(a => yearly(a.trigger?.cron)).map(a => a.id)),
    asleep: new Set(all.filter(a => !a.enabled && a.trigger?.triggerType === "once" && (a.trigger.runAt ?? 0) > Date.now()).map(a => a.id)), partial: lists.some(l => !l) };
}

/** Environment for calling `bb telegram-projects send`: strictly the calling thread/project, never escalated. */
export function deliverEnv(base: NodeJS.ProcessEnv, ctx: { threadId?: string; projectId?: string }): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...base };
  delete env.BB_THREAD_ID;
  delete env.BB_PROJECT_ID;
  if (ctx.threadId) env.BB_THREAD_ID = ctx.threadId;
  if (ctx.projectId) env.BB_PROJECT_ID = ctx.projectId;
  if (!env.BB_SERVER_URL && env.BB_SERVER_PORT) env.BB_SERVER_URL = `http://127.0.0.1:${env.BB_SERVER_PORT}`;
  return env;
}

export interface BridgeSendResult {
  exitCode: number;
  stdout: string;
  stderr: string;
  timedOut?: boolean;
}

export type BridgeSender = (
  args: string[],
  ctx: { threadId?: string; projectId?: string },
) => Promise<BridgeSendResult>;

export function runBridge(args: string[], ctx: { threadId?: string; projectId?: string }, timeout = 60_000): Promise<BridgeSendResult> {
  const bin = process.env.BB_CLI || "bb";
  return new Promise(resolvePromise => {
    const child = execFile(bin, args, { timeout, maxBuffer: 4 * 1024 * 1024, env: deliverEnv(process.env, ctx) },
      (error, stdout, stderr) => {
        const err = error as (Error & { code?: unknown; killed?: boolean; signal?: string }) | null;
        const timedOut = Boolean(err && (err.killed || err.signal));
        const code = err ? (typeof err.code === "number" ? err.code : 1) : 0;
        const errText = String(stderr ?? "").trim() || (err ? err.message : "");
        resolvePromise({ exitCode: code, stdout: String(stdout ?? ""), stderr: errText, timedOut });
      });
    child.stdin?.end();
  });
}

type LostPlace = "gone" | "blocked" | "temporary" | "unknown";   // unknown — Telegram did not answer: it may have arrived
/** What `send` printed, a refusal too: `place` says whether the place itself is lost. An older bridge does not say. */
function answerOf(res: BridgeSendResult): { sent?: boolean; messageId?: number; note?: string; place?: LostPlace; schedule?: string } | null {
  for (const out of [res.stdout, res.stderr]) try { const a = JSON.parse(out.trim()); if (a && typeof a === "object") return a; } catch { /* words */ }
  return null;
}
/** The bridge's own words on what this turn still has to do (a schedule's run sent by a command): the last line, so that a cut output keeps them.
 * The case sends one result a term, hence the command for the rest. */
const restOf = (schedule: unknown, d: DeliveryTarget) => typeof schedule === "string" && schedule.trim()
  ? [`Дослать недостающее — только так: bb telegram-projects send ${addressOf(d).join(" ")} --text "…"; case второй раз не отправит.`, schedule.trim()] : [];
const SEEN = "--text увидят люди в чате: это и есть весь ответ, с вопросами и файлами (--file), а не запись о деле.";
/** A place as the bridge's calls take it: numbers, and «owner» for the owner's private chat. */
const bridgePlace = (d: DeliveryTarget) => d.person ? { person: Number(d.person) || d.person } : { chat: Number(d.chat) || d.chat, ...(Number(d.topic) ? { topic: Number(d.topic) } : {}) };
const addressOf = (d: DeliveryTarget) => d.person ? ["--person", d.person] : [...(d.chat ? ["--chat", d.chat] : []), ...(d.topic ? ["--topic", d.topic] : [])];

/** Check whether `targetPath` resolves strictly inside `baseDir` (following symlinks when present). */
function isInsideDir(baseDir: string, targetPath: string): boolean {
  try {
    const realBase = realpathSync(baseDir);
    const realTarget = realpathSync(targetPath);
    return realTarget === realBase || realTarget.startsWith(realBase + sep);
  } catch {
    const absBase = resolve(baseDir);
    const absTarget = resolve(targetPath);
    return absTarget === absBase || absTarget.startsWith(absBase + sep);
  }
}

/** Flags: `--name value` or `--name=value`, repeated ones collected; positionals separately. */
export function flags(argv: string[]): { pos: string[]; one: (k: string) => string | undefined; many: (k: string) => string[]; has: (k: string) => boolean; keys: string[] } {
  const pos: string[] = [], m = new Map<string, string[]>(), bare = new Set<string>();
  const BARE = new Set(["--here", "--all", "--closed", "--no-waiting", "--clear-deliver", "--force", "--done", "--waits", "--daily", "--ended", "--ask", "--nothing-yet"]);
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--") && BARE.has(a)) {
      bare.add(a);
    } else if (a.startsWith("--") && a.includes("=")) {
      const eq = a.indexOf("=");
      const k = a.slice(0, eq), v = a.slice(eq + 1);
      m.set(k, [...(m.get(k) ?? []), v]);
    } else if (a.startsWith("--")) {
      m.set(a, [...(m.get(a) ?? []), argv[i + 1] ?? ""]);
      i++;
    } else {
      pos.push(a);
    }
  }
  return { pos, one: k => m.get(k)?.at(-1), many: k => m.get(k) ?? [], has: k => bare.has(k), keys: [...m.keys()] };
}

/** --outcome, --with, --due: the work result a trace carries for the other work places. */
function outcomeFlags(f: ReturnType<typeof flags>): { outcome?: Outcome; error?: string } {
  const decided = f.one("--outcome")?.trim(), who = f.one("--with")?.trim(), due = f.one("--due")?.trim();
  if (!decided) return f.one("--outcome") !== undefined || who || due ? { error: "--outcome is what was decided, with its subject; --with and --due only add to it" } : {};
  return { outcome: outcomeOf({ decided, with: who, due }) };
}

/** The case's own work result, for the other work places: a trace, so a chat closed later stops seeing it at once.
 * The result a case command carries: its place is the conversation that wrote it (the owner's result on a group's case
 * came to the group from elsewhere). A terminal is a place of its own, as for `trace add`: the case's chat sees such a
 * result only by its data access. */
const traceOutcome = (root: string, c: Card, outcome: Outcome, from: ChatContext) => tryTrace(root, { kind: "result", state: workState(c.state), case: c.id, topic: c.title,
  what: outcome.decided, place: from.key ? placeOf(from.key, from.kind) : placeOf("terminal"), space: c.places[0], outcome });

const row = (r: IndexRow) => `${r.id} | ${r.state} | ${r.title} | ${r.next} | ${r.place} | ${r.by} | ${r.date}`;

export const CASE_USAGE = "bb personal-assistant case open --title … [--by …] [--place …] [--message …] [--thread …] [--next …] [--promise …] [--expect <what must come out; where it is seen>] [--schedule auto_…] [--space …] [--text <the assignment as given>] [--deliver-chat …] [--deliver-topic …] [--deliver-person …] [--deliver-reply-to …]\n"
  + "  | set <id> [--state open|waiting|decision|done_unverified|undelivered] [--next …] [--thread …] [--waiting-who …] [--waiting-what …] [--waiting-ask <question id>[@<chat>:<topic>]] [--waiting-back <ISO>] [--reminded <msgId>|--raised <msgId> [--nothing-yet]|--later <msgId>|--no-waiting] [--promise …] [--expect <what must come out; where it is seen>] [--schedule auto_…] [--unschedule auto_…] [--status-thread thr_…] [--space …] [--person …] [--deliver-chat …] [--deliver-topic …] [--deliver-person …] [--deliver-reply-to …] [--clear-deliver] [--note …] [--outcome <subject: what was decided> [--with …] [--due …]]\n"
  + "  | result <auto_…> [<auto_…>] (--text … | --text-file … | --message <number of what was already said>) [--next <what does it now>] [--ask --yes … --no …] [--force]: the result of an assignment that ended\n"
  + "  | deliver <id> (--text … | --text-file …) [--file …] [--reply-to …] [--force: a person asked to send it again]\n"
  + "  | close <id> [--text <the result, goes to who gave the case: all they will read, with its questions> | --text-file … | --message <number: the result already sent there, or the person's message that stopped it>] [--early <why a repeating assignment ends before its date>] [--result …] [--outcome … [--with …] [--due …]] (also deletes the schedules and archives the status thread recorded in the card) | show <id> | list [--here|--all] [--closed | --ended: assignments on a repeating schedule, now and ended within 90 days] | find <words> [--all] | check [--here|--all] [--waits] | check --daily (for a schedule: wakes the owner's conversation when there is something to go through, prints nothing otherwise)";

/** Keys passed on to the bridge, not advertised: who asked, when it is not this chat. */
const PASSED_ON = ["--asked-by", "--request"];
/** A key nobody reads was dropped with its value, and the command said «done»: now it is named and nothing is written. */
function strangeKeys(sub: string | undefined, argv: string[], usage: string): { exitCode: number; stderr: string } | null {
  if (!["open", "set", "result", "deliver", "close", "add"].includes(sub ?? "")) return null;   // a reading command loses nothing
  const known = new Set([...usage.match(/--[a-z][a-z-]+/g) ?? [], ...PASSED_ON]);
  const strange = flags(argv).keys.filter(k => !known.has(k));
  return strange.length ? { exitCode: 2, stderr: `Нет такого ключа: ${strange.join(", ")}. Ничего не записано. Команда: ${usage}` } : null;
}

const isPosInt = (v: string | undefined): boolean => Boolean(v && /^\d+$/.test(v.trim()) && Number(v.trim()) > 0);

function explicitDeliveryFromFlags(f: ReturnType<typeof flags>): { target?: DeliveryTarget; error?: string } {
  const chat = f.one("--deliver-chat");
  const topic = f.one("--deliver-topic");
  const person = f.one("--deliver-person");
  const replyTo = f.one("--deliver-reply-to");
  if (person !== undefined && (chat !== undefined || topic !== undefined)) {
    return { error: "cannot combine --deliver-person with --deliver-chat or --deliver-topic" };
  }
  if (replyTo !== undefined && replyTo.trim() !== "" && !isPosInt(replyTo)) {
    return { error: `--deliver-reply-to must be a positive integer message ID, got: ${replyTo}` };
  }
  if (chat === undefined && topic === undefined && person === undefined && replyTo === undefined) return {};
  return {
    target: {
      ...(chat !== undefined ? { chat } : {}),
      ...(topic !== undefined ? { topic } : {}),
      ...(person !== undefined ? { person } : {}),
      ...(replyTo !== undefined ? { replyTo } : {}),
    },
  };
}

async function callerProjectDir(sdk: BbPluginApi["sdk"], projectId?: string): Promise<string | undefined> {
  if (!projectId) return undefined;
  const proj = await sdk.projects.get({ projectId }).catch(() => undefined) as { sources?: { path?: string; isDefault?: boolean }[] } | undefined;
  const src = proj?.sources ?? [];
  return (src.find(s => s.isDefault) ?? src[0])?.path;
}

export async function runCase(
  bb: BbPluginApi,
  argv: string[],
  ctx: { threadId?: string; projectId?: string },
  root: string | undefined,
  coordinator: (threadId: string) => boolean,
  sendBridge: BridgeSender = runBridge,
  installation?: string,
  overdueWaits = false,   // С151: the installation works through overdue waits; off — `check` only lists them
  ownerThread?: string,   // С162: where the daily check goes
  toOwner?: (text: string) => Promise<unknown>,   // С181: the result has nowhere to go
  endsWatched = true,   // С181: off — nobody asks for results, so nothing waits for the question
): Promise<{ exitCode: number; stdout?: string; stderr?: string }> {
  const [sub, ...rest] = argv;
  if (!root) return { exitCode: 1, stderr: ctx.threadId
    ? "This thread has no installation folder (project source)."
    : "From a terminal: set projectId (the coordinator project) in the personal-assistant plugin settings — the cases live in its folder." };
  const f = flags(rest), strange = strangeKeys(sub, rest, CASE_USAGE);
  if (strange) return strange;
  // A terminal of the server (no thread) is a person with access to the account: it sees every chat's cases, like
  // the coordinator; a case is opened only from its conversation.
  const terminal = !ctx.threadId;
  if (terminal && sub === "open") return { exitCode: 1, stderr: "A case is opened from its conversation: the chat it belongs to is that conversation's." };
  // One wait for the bridge for the whole command (BRIDGE_WAIT_MS), the conversation's own lookup included.
  const until = bridgeDeadline();
  const chatCtx: ChatContext = terminal ? { key: "", defaultDeliver: null } : await chatContextOf(bb.sdk, ctx.threadId!, until);
  // The bridge did not answer. The configured coordinator thread (the owner's) still reads: the owner's view of
  // every case, the place of this conversation not assigned, one line saying so. Anything that writes needs the place.
  const ownerReads = Boolean(chatCtx.silent && coordinator(ctx.threadId!) && READING.has(sub));
  if (chatCtx.moved && !ownerReads) return { exitCode: 1, stderr: MOVED };
  if (chatCtx.silent && !ownerReads) return { exitCode: 1, stderr: "Мост не отвечает: чей это разговор, сейчас неизвестно, его дел отсюда не видно, и ничего не записано. "
    + "Это не «дел нет»: повтори команду через минуту." };
  const chat = chatCtx.key;
  const all = terminal || ownerReads || f.has("--all") || f.has("--daily");
  const owned = (out: string) => ownerReads ? `${out}\n${BRIDGE_SILENT_OWNER}` : out;
  if (!terminal && all && !coordinator(ctx.threadId!)) return { exitCode: 1, stderr: "--all is for the coordinator thread of this installation; here you see the cases of this chat." };
  const scope = all ? null : chat;
  const mine = (id: string) => {
    const wide = all || coordinator(ctx.threadId ?? "");
    let c;
    // One answer for a missing case and another chat's case: a chat does not learn which ids exist elsewhere.
    try { c = readCard(root, id); } catch (e) { if (wide) throw e; throw new Error(`no case ${id} in this chat`); }
    const sameSubthread = Boolean(ctx.threadId && c.thread && c.thread === ctx.threadId);
    if (!wide && c.chat !== chat && !sameSubthread) throw new Error(`no case ${id} in this chat`);
    return c;
  };
  try {
    // A case waiting for its result, seen in the place it was given in (not the owner's, who sees every chat): no result
    // is visible here — say what is not seen and whom to ask, not «не сделано»; and do not close it for that.
    const notSeenHere = (c: Card) => !all && chatCtx.kind !== "owner" && !coordinator(ctx.threadId ?? "") && c.chat === chatCtx.key
      && (c.state === "open" || c.state === "waiting")
      // Only a case that awaits a result: someone it waits for, a promise, or a scheduled check — not «отменить напоминание».
      && Boolean(c.waiting || c.promises.length || c.schedules.length)
      ? "итога здесь не видно; личные разговоры отсюда не видны — спроси человека или владельца, не говори «не сделано»; дело не закрывай, пока итога нет"
      : null;
    // A result reached in another place, as this place may see it: the same visibility as trace find gives a marker.
    let viewer: Promise<Viewer> | undefined;
    const place = () => viewer ??= placeViewer(bb.sdk, installation, chatCtx, ctx, all || coordinator(ctx.threadId ?? ""), until, sendBridge);
    const outcomeHere = async () => {
      const v = await place();
      return (c: Card) => caseOutcome(root, chatCtx.silent ? { ...v, key: c.chat } : v, c);
    };
    /** Does a result answer what the case waits for now: one older than the wait is about something else (a wait
     * reworded for the same person is the same wait). */
    const fresh = (c: Card, said: ReturnType<typeof caseOutcome>) => said && !(c.waiting?.since && said.at < c.waiting.since) ? said : undefined;
    const receivedHere = async () => {
      const v = await place();
      const rule = v.kind === "owner" ? () => true : await markerRule(bb, root, installation, ctx, chatCtx);
      // The place of this conversation is not known (a silent bridge): a result is «received» when it came from
      // elsewhere than where the case was given, not from elsewhere than an unknown key.
      return (id: string) => {
        if (!chatCtx.silent) return receivedOf(root, v, id, rule);
        try { return receivedOf(root, { ...v, key: readCard(root, id).chat }, id, rule); } catch { return undefined; }
      };
    };
    /** The text to send and its files, checked: the same for deliver, close and result. */
    const wordsToSend = async (): Promise<{ exitCode: number; stderr: string } | { text?: string; textFile?: string; files: string[]; cliReplyTo?: string }> => {
      const text = f.one("--text");
      const textFile = f.one("--text-file");
      const files = f.many("--file").filter(Boolean);
      const cliReplyTo = f.one("--reply-to");
      if (text !== undefined && textFile !== undefined) {
        return { exitCode: 2, stderr: "cannot combine --text and --text-file; pass one of them" };
      }
      if (textFile === "-") return { exitCode: 2, stderr: "--text-file cannot be stdin (-); pass an absolute file path or --text" };
      if (!text?.trim() && !textFile?.trim()) {
        return { exitCode: 2, stderr: "nothing to send: --text <TEXT> or --text-file <PATH>" };
      }
      if (cliReplyTo !== undefined && !isPosInt(cliReplyTo)) {
        return { exitCode: 2, stderr: `--reply-to must be a positive integer message ID, got: ${cliReplyTo}` };
      }
      // Require absolute paths for --text-file and --file so server cwd never alters path resolution.
      if (textFile && !isAbsolute(textFile)) {
        return { exitCode: 2, stderr: `--text-file must be an absolute path, got: ${textFile}` };
      }
      for (const fp of files) {
        if (!isAbsolute(fp)) return { exitCode: 2, stderr: `--file must be an absolute path, got: ${fp}` };
      }
      // Non-coordinator, non-terminal threads may only pass --text-file inside their own project folder.
      if (textFile && !terminal && !coordinator(ctx.threadId!)) {
        const projDir = await callerProjectDir(bb.sdk, ctx.projectId);
        if (!projDir || !isInsideDir(projDir, textFile)) {
          return { exitCode: 1, stderr: "text_file_outside_project: --text-file должен находиться внутри папки текущего разговора/проекта (или передай текст через --text)" };
        }
      }
      return { text, textFile, files, cliReplyTo };
    };
    /** What message N of this place is; a bridge that cannot tell confirms nothing. */
    const messageAt = async (place: DeliveryTarget, message: number, givenBy?: string): Promise<PlaceMessage | null> => {
      const { replyTo, ...to } = place;
      const got = await within(() => bb.sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "placeMessage",
        input: { place: bridgePlace(to), message, ...(givenBy && /^\d+$/.test(givenBy) && { givenBy: Number(givenBy) }) } as never, outputSchema: messageOut }), Date.now() + BRIDGE_WAIT_MS);
      return got === LATE ? null : got;
    };
    const UNSEEN = "Мост не подтвердил это сообщение: в этом месте такого нет, его написал не бот и не тот, кто вправе остановить, или мост не ответил.";
    /** Sends the result to the case's place, once per term; `final` — the last word of the case, after the results of its terms. */
    const deliverCase = async (id: string, final = false): Promise<{ exitCode: number; stdout?: string; stderr?: string; place?: LostPlace; message?: number; rest?: string[] }> => {
      const given = await wordsToSend();
      if ("exitCode" in given) return given;
      const { text, textFile, files, cliReplyTo } = given;
      // Atomically acquire an in-flight lease and validate closed / delivered / uncertain guards under withLock.
      const before = readCard(root, id);
      const term = before.delivered && !f.has("--force") ? await termOf(bb.sdk, before, ctx.threadId) : undefined;
      const acquired = acquireDeliveryLease(root, id, { force: f.has("--force"), final, byThread: ctx.threadId, term });
      if (!acquired.ok) return { exitCode: 1, stderr: acquired.message };

      const c = acquired.card;
      const d = c.deliver!;
      const targetText = formatDeliveryTarget(d);
      try {
        const sendArgs = ["telegram-projects", "send", ...addressOf(d)];
        const replyTo = (cliReplyTo ?? d.replyTo)?.trim();
        if (isPosInt(replyTo)) sendArgs.push("--reply-to", replyTo!);
        if (textFile?.trim()) sendArgs.push("--text-file", textFile);
        else if (text !== undefined) sendArgs.push("--text", text);
        for (const fp of files) sendArgs.push("--file", fp);

        const res = await sendBridge(sendArgs, ctx);
        const parsed = answerOf(res);

        // Case A: clean confirmed send.
        if (res.exitCode === 0 && parsed?.sent === true) {
          recordDelivery(root, c.id, {
            at: new Date().toISOString(),
            ...(typeof parsed.messageId === "number" ? { messageId: parsed.messageId } : {}),
            target: targetText,
            ...(ctx.threadId ? { byThread: ctx.threadId } : {}),
          });
          const msg = typeof parsed.messageId === "number" ? `, msg ${parsed.messageId}` : "";
          const note = parsed.note ? ` ${parsed.note}` : "";
          const lost = before.delivered?.uncertain && !f.has("--force") ? ` Прошлая отправка (${before.delivered.at}) так и не подтверждена: посмотри в чате, дошла ли она.` : "";
          return { exitCode: 0, stdout: `Доставлено по делу ${c.id} (${targetText}${msg}).${note}${lost}`, message: parsed.messageId, rest: restOf(parsed.schedule, d) };
        }

        const reason = (res.stderr || parsed?.note || res.stdout || "bridge_send_failed").trim();

        // Case B: partial/incomplete send where bridge already delivered part (sent:true with exitCode!=0).
        if (parsed?.sent === true) {
          recordDelivery(root, c.id, {
            at: new Date().toISOString(),
            ...(typeof parsed.messageId === "number" ? { messageId: parsed.messageId } : {}),
            target: targetText,
            ...(ctx.threadId ? { byThread: ctx.threadId } : {}),
            uncertain: true,
            note: reason,
          });
          return { exitCode: res.exitCode || 1, stderr: reason };
        }

        // Case C: uncertain outcome (send_outcome_unknown or execFile timeout) — block blind retries without --force.
        if (res.timedOut || parsed?.place === "unknown" || /send_outcome_unknown/i.test(reason)) {
          const uncertainReason = res.timedOut ? `send_timeout: ${reason || "превышено время ожидания моста — сообщение могло дойти"}` : reason;
          recordDelivery(root, c.id, {
            at: new Date().toISOString(),
            target: targetText,
            ...(ctx.threadId ? { byThread: ctx.threadId } : {}),
            uncertain: true,
            note: uncertainReason,
          });
          return { exitCode: res.exitCode || 1, stderr: uncertainReason };
        }

        // Case D: clean refusal/failure before send — do not mark delivered, keep card undelivered.
        recordDeliveryFailure(root, c.id, reason);
        // С181: a passing failure brings the agent back to it in an hour.
        const people = parsed?.place === "temporary" ? together(readCard(root, c.id).hands, await writersOf(bb.sdk, ctx.threadId)) : undefined;
        if (parsed?.place === "temporary") editLedger(root, l => { l.checks[c.id] = { back: Date.now() + 3_600_000, why: "undelivered", told: [], ...(people && { people }), ...(text && { text: text.slice(0, 3500) }) }; });
        return { exitCode: res.exitCode || 1, stderr: reason, place: parsed?.place };
      } finally {
        releaseDeliveryLease(root, c.id, acquired.lease.nonce);
      }
    };
    const assigned = (id: string) => !endsWatched ? [] : Object.values(readLedger(root).recs).filter(r => r.case === id && !r.status && !r.result);
    const goesOn = (r: Rec) => !r.ended && !(r.ends && r.ends <= Date.now());
    /**
     * С181: a case is closed when its giver has been told: the result goes out now (`--text`), or the bridge confirms the
     * number of the one sent before, or of the message by which a person stopped it. A place lost for good does not hold the
     * case open: the owner is told that there is nowhere to send, the text stays in the card.
     */
    const lastWord = async (c: Card, closer: Closer): Promise<{ refusal?: string; result?: string; line?: string; rest?: string[]; said?: Rec["result"] extends infer R ? Partial<NonNullable<R>> : never }> => {
      const giving = f.one("--text") !== undefined || f.one("--text-file") !== undefined;
      // A text given and not sent is said aloud: whoever closes would think it has reached the person.
      if (c.state === "closed") return giving ? { line: "Дело закрыто раньше, текст не отправлен." } : {};
      // An assignment that goes on is ended by a person or by its date. The agent's own turn, a run of the schedule above all,
      // would pass the run's message off as the result: it says in words that the work is done before its date.
      const number = f.one("--message"), early = f.one("--early")?.trim(), byPerson = typeof closer === "object" && (closer.owner || closer.people.length > 0);
      const recs = assigned(c.id), going = recs.find(goesOn);
      const asked = byPerson || terminal ? undefined : await resultTurn(bb, ctx.threadId, recs);
      const notYet = byPerson || terminal || !going && !asked?.wait || going && early ? undefined
        : closer === "unknown" ? `Не удалось узнать у моста, кто просит закрыть дело, а поручение «${(going ?? asked!.wait!).name || c.title}» ещё не закончено. Ничего не закрыто. Повтори команду через минуту.`
        : !going ? `Срок поручения «${asked!.wait!.name || c.title}» вышел, но этот ход начался раньше, чем платформа спросила итог: его сообщение — очередной выпуск. `
          + "Дело не закрывай, закончи ход: платформа разбудит тебя за итогом отдельно."
        : `Поручение «${going.name || c.title}» ещё идёт: очередное сообщение — не итог, дело не закрывай. `
          + `Отправь его как обычно и закончи ход; ${going.ends ? "в срок" : "когда поручение закончится,"} платформа сама разбудит тебя за итогом. `
          + `Цель достигнута раньше — case close ${c.id} --early "<почему раньше>" --text "<что просили, что вышло, почему закончил>". ${SEEN} Остановил человек — --message <номер его сообщения>.`;
      if (notYet && (number === undefined || !c.deliver)) return { refusal: notYet };
      if (!c.deliver) return giving ? { line: "Текст не отправлен: у дела нет адреса ответа." } : {};
      // From the server's terminal a case may be closed without a last word.
      if (terminal && number === undefined && !giving) return {};
      const repeats = recs.some(r => !settled(r));
      if (number !== undefined && giving) return { refusal: "Одно из двух: --text (итог уйдёт сейчас) или --message (номер уже отправленного)." };
      if (number !== undefined) {
        if (!isPosInt(number)) return { refusal: "--message — номер сообщения" };
        const n = Number(number), there = await messageAt(c.deliver, n, c.byId ?? undefined), since = new Date(c.opened).getTime();
        if (there?.from === "bot" && (notYet || asked && there.at && there.at < asked.since)) return { refusal: notYet ?? `${notResult(n)} Дело открыто. Отправь итог и закрой: case close ${c.id} --text "<что просили, что вышло, почему закончилось>". ${SEEN}` };
        if (there?.from === "bot" && !(there.at && there.at < since)) return { said: { message: n }, line: `Итог — сообщение ${n}.` };
        if (there?.from === "person" && there.mayStop && !(there.at && there.at < since)) return { result: `остановлено сообщением ${n}`, said: { message: n } };
        // The giver or the owner may stop it from another chat, where this command runs.
        const here = chatCtx.defaultDeliver && formatDeliveryTarget(chatCtx.defaultDeliver) !== formatDeliveryTarget({ ...c.deliver, replyTo: undefined })
          ? await messageAt(chatCtx.defaultDeliver, n, c.byId ?? undefined) : null;
        if (here?.from === "person" && here.mayStop && !(here.at && here.at < since)) return { result: `остановлено сообщением ${n} (${KIND_WORDS[chatCtx.kind ?? "other"]})`, said: { message: n } };
        return { refusal: `${UNSEEN} Дело открыто. Итог ещё не отправлен — отправь его здесь же: case close ${c.id} --text "…". ${SEEN}` };
      }
      // Sent already, and no schedule goes on: the last result was the last word.
      const term = c.delivered && !c.delivered.uncertain ? await termOf(bb.sdk, c, ctx.threadId) : null;
      const fresh = term && !(term.last != null && term.last > new Date(c.delivered!.started ?? c.delivered!.at).getTime());
      if (fresh && !repeats) return { line: giving ? "Итог уже отправлен раньше, второй раз не отправлен." : "", said: { message: c.delivered!.messageId } };
      if (!giving) return { refusal: `Итог по делу ${c.id} тому, кто поручил, ещё не отправлен — дело открыто. Отправь и закрой одной командой: case close ${c.id} --text "<что поручали, что вышло${repeats ? " за всё время, почему закончилось" : ""}, что дальше>". ${SEEN} `
        + `Итог уже ушёл или человек сам остановил — case close ${c.id} --message <номер того сообщения>.` };
      const sent = await deliverCase(c.id, true);
      if (!sent.exitCode) return { line: "Итог отправлен.", said: { message: sent.message }, rest: sent.rest };
      if (sent.place === "gone" || sent.place === "blocked") {
        const text = f.one("--text") ?? `текст в файле ${f.one("--text-file")}`;
        await toOwner?.(lostWords(`Дело «${c.title}» закончено`, "итог готов", sent.place));
        return { result: `отправить некуда (${sent.place === "gone" ? "чата нет" : "нет права писать"}), владельцу сказано. Текст итога: ${text}`, said: { lost: sent.place }, line: "Отправить итог некуда, владельцу об этом сказано; текст остался в карточке." };
      }
      return { refusal: `Итог не ушёл: ${sent.stderr} Дело открыто.${sent.place === "temporary" ? " Сбой временный: через час напомню, закрой тогда той же командой." : ""}` };
    };
    switch (sub) {
      case "open": {
        const exp = explicitDeliveryFromFlags(f);
        if (exp.error) return { exitCode: 2, stderr: exp.error };
        const explicit = exp.target;
        const msgRaw = f.one("--message")?.trim();
        const inferredReply = isPosInt(msgRaw) ? msgRaw : undefined;
        let deliver: DeliveryTarget | null = null;
        if (explicit && explicit.person) {
          // Explicit private-chat target: only inherit inferredReply if it matches current private chat.
          const sameAsCurrent = chatCtx.defaultDeliver?.person === explicit.person.trim();
          deliver = normalizeDeliveryTarget({
            person: explicit.person,
            replyTo: explicit.replyTo ?? (sameAsCurrent ? inferredReply : undefined),
          });
        } else if (explicit && (explicit.chat || explicit.topic)) {
          // Explicit group/topic target: inherit current group chat if only --deliver-topic was passed.
          const targetChat = explicit.chat ?? chatCtx.defaultDeliver?.chat;
          const sameChat = Boolean(targetChat && chatCtx.defaultDeliver?.chat === targetChat.trim());
          const sameTopic = !explicit.topic || chatCtx.defaultDeliver?.topic === explicit.topic.trim();
          deliver = normalizeDeliveryTarget({
            chat: targetChat,
            topic: explicit.topic,
            replyTo: explicit.replyTo ?? (sameChat && sameTopic ? inferredReply : undefined),
          });
        } else if (chatCtx.defaultDeliver) {
          deliver = normalizeDeliveryTarget({ ...chatCtx.defaultDeliver, replyTo: explicit?.replyTo ?? inferredReply });
        }
        // Who gave the assignment, by id: the person of a private chat; in a group — the author of the asking message
        // itself (--message, or the reply-to of the answer in this same chat), read from the archive. Never a guess.
        const replyHere = deliver?.chat && chatCtx.defaultDeliver?.chat === deliver.chat ? deliver.replyTo : undefined;
        const asking = Number(f.one("--message") ?? replyHere);
        const author = chatCtx.kind === "person" ? { name: "", id: /^tg:(\d+):/.exec(chatCtx.key)?.[1] ?? "" }
          : ctx.threadId && Number.isSafeInteger(asking) && asking > 0 ? await authorOf(bb.sdk, ctx.threadId, asking, chatCtx.key, installation, until) : null;
        // No message and no name given: the one person whose words are in this turn. Several, or another name — none is guessed.
        const now = author?.id || f.one("--by") || chatCtx.kind !== "group" || !ctx.threadId ? "unknown" : await closerOf(bb.sdk, ctx.threadId);
        const giver = typeof now === "object" && now.people.length === 1 ? String(now.people[0]) : undefined;
        const c = openCase(root, { title: f.one("--title") ?? "", chat, chatKind: chatCtx.kind, place: f.one("--place"),
          by: f.one("--by") || author?.name || undefined, byId: author?.id || giver, writers: await writersOf(bb.sdk, ctx.threadId), message: f.one("--message"),
          thread: f.one("--thread"), next: f.one("--next"), promise: f.one("--promise"), expect: f.one("--expect")?.trim() || undefined, schedule: f.one("--schedule"), space: f.one("--space"),
          deliver, refs: taskRefs([f.one("--title"), f.one("--text"), f.one("--next"), f.one("--promise")].filter(Boolean).join("\n"), taskFormat(installation)) });
        const dest = c.deliver ? ` Адрес ответа: ${formatDeliveryTarget(c.deliver)}.` : "";
        return { exitCode: 0, stdout: `${c.id}\nОткрыто дело «${c.title}».${dest} Расписание шага — с именем «${c.id}: <шаг>», затем case set ${c.id} --schedule <auto_…>.` };
      }
      case "set": {
        const id = f.pos[0]; const held = mine(id);
        const exp = explicitDeliveryFromFlags(f);
        if (exp.error) return { exitCode: 2, stderr: exp.error };
        const res = outcomeFlags(f);
        if (res.error) return { exitCode: 2, stderr: res.error };
        const nothing = f.has("--nothing-yet"), words = rest.map(k => k.split("=")[0]!).filter(k => k.startsWith("--") && !["--nothing-yet", "--raised", "--schedule", "--unschedule"].includes(k));
        if (nothing && (f.one("--raised") === undefined || words.length)) return { exitCode: 2, stderr: "С --nothing-yet слова в карточку пишет сама платформа. "
          + `Нужно ровно: case set ${id} --raised <номер отправленного сообщения> --nothing-yet${words.length ? `; убери ${[...new Set(words)].join(", ")}` : ""}.` };
        const worker = await recordingOfThread(bb.sdk, held, f.one("--thread"), terminal ? undefined : ctx.threadId);
        if (worker.refusal) return { exitCode: 1, stderr: worker.refusal };
        let unsaid = "";
        const c = setCase(root, id, { state: f.one("--state"), next: f.one("--next"), thread: f.one("--thread"), threadBy: worker.by, statusThread: f.one("--status-thread"),
          waitingAsk: f.one("--waiting-ask"), waitingWho: f.one("--waiting-who"), waitingWhat: f.one("--waiting-what"), waitingBack: f.one("--waiting-back"),
          writers: ["--next", "--waiting-who", "--waiting-what", "--waiting-back"].some(k => f.one(k) !== undefined) ? await writersOf(bb.sdk, ctx.threadId) : undefined,
          noWaiting: f.has("--no-waiting"), reminded: f.one("--reminded"), raised: f.one("--raised"), nothing, later: f.one("--later"), act: overdueWaits,
          progress: overdueWaits && Boolean(ctx.threadId) && held.thread === ctx.threadId && await closerOf(bb.sdk, ctx.threadId!) === "subthread", promise: f.one("--promise"), expect: f.one("--expect")?.trim() || undefined, scheduleAdd: f.many("--schedule"),
          scheduleRemove: f.many("--unschedule"), space: f.one("--space"), person: f.one("--person"),
          deliver: exp.target, clearDeliver: f.has("--clear-deliver"), note: f.one("--note"), onRefused: why => { unsaid = why; } });
        if (res.outcome) traceOutcome(root, c, res.outcome, chatCtx);
        const noAsk = askMissing(c, { waitingWho: f.one("--waiting-who"), waitingBack: f.one("--waiting-back") });
        return { exitCode: 0, stdout: `${c.id}: ${c.state}${c.next ? `; дальше: ${c.next}` : ""}${unsaid ? `\nРасписания, подтред и ссылки записаны, слова — нет. ${unsaid}` : ""}${sayOnly(c) ? `\n${sayOnly(c)}` : ""}${noAsk ? `\n${noAsk}` : ""}` };
      }
      case "deliver": {
        const id = f.pos[0];
        if (!id) return { exitCode: 2, stderr: `Usage: ${CASE_USAGE}` };
        mine(id);
        const { exitCode, stdout, stderr, rest = [] } = await deliverCase(id);
        return exitCode ? { exitCode, stderr } : { exitCode, stdout: [stdout, ...rest].join("\n") };
      }
      case "result": {
        const ids = f.pos, now = Date.now();
        if (!ids.length) return { exitCode: 2, stderr: `Usage: ${CASE_USAGE}` };
        const wide = all || coordinator(ctx.threadId ?? "");
        const recs: Rec[] = [];
        for (const id of ids) {
          const r = readLedger(root).recs[id];
          if (!r || !wide && r.chat !== chat && r.thread !== ctx.threadId) return { exitCode: 1, stderr: `В этом чате нет поручения ${id}: посмотри case list --here --ended.` };
          if (!r.ended) return { exitCode: 1, stderr: `${id} ещё работает: итог отправляется, когда поручение закончилось.` };
          if (r.result || r.ended.quiet) return { exitCode: 1, stderr: `По ${id} больше ничего не нужно: ${r.result?.message ? `итог уже отправлен, сообщение ${r.result.message}` : "итог уже учтён"}. Второй раз не отправляй.` };
          if (r.sending && now - r.sending < 120_000) return { exitCode: 1, stderr: `Итог по ${id} уже отправляется, дождись.` };
          recs.push(r);
        }
        // A run begun at the end date learns that the assignment is over; its message is a run's all the same.
        const turn = endsWatched && !terminal ? await resultTurn(bb, ctx.threadId, recs) : { since: 0 };
        if ("wait" in turn && turn.wait) {
          const who = await closerOf(bb.sdk, ctx.threadId!);
          if (typeof who !== "object" || !who.owner && !who.people.length) return { exitCode: 1, stderr: `Этот ход начался раньше, чем платформа спросила итог «${turn.wait.name}»: его сообщение — очередной выпуск. Закончи ход, платформа разбудит тебя за итогом отдельно.` };
        }
        const place = recs[0]!.place;
        if (!place) return { exitCode: 1, stderr: "Поручение дали не в Telegram: просто ответь в этом разговоре." };
        if (recs.some(r => formatDeliveryTarget({ ...r.place, replyTo: undefined }) !== formatDeliveryTarget({ ...place, replyTo: undefined }))) return { exitCode: 1, stderr: "У этих поручений разные места: отправь итог каждому отдельно." };
        const next = f.one("--next")?.trim(), write = (change: (r: Rec) => void) => editLedger(root, l => { for (const id of ids) if (l.recs[id]) change(l.recs[id]); });
        const finish = (result: NonNullable<Rec["result"]>, target: string) => {
          write(r => { r.result = result; delete r.sending; delete r.unsure; delete r.sent; if (next) r.next = next.slice(0, 200); });
          for (const r of recs) {
            const c = r.case ? cardOfRow(root, { id: r.case }) : null;
            if (!c || c.state === "closed") continue;
            if (result.message) recordDelivery(root, c.id, { at: new Date(now).toISOString(), messageId: result.message, target, ...(ctx.threadId ? { byThread: ctx.threadId } : {}) });
            setCase(root, c.id, { scheduleRemove: [r.id], quiet: true, note: `поручение ${r.id} ${endWords(r, now, "Europe/Moscow")}${next ? `; теперь: ${next}` : ""}` });
          }
          const open = recs.flatMap(r => r.case && cardOfRow(root, { id: r.case })?.state !== "closed" ? [r.case] : []);
          return open.length ? ` Дело ${[...new Set(open)].join(", ")} открыто: закончено всё — case close, продолжается — запиши следующий шаг.` : "";
        };
        const number = f.one("--message");
        if (number !== undefined) {
          const n = Number(number), m = isPosInt(number) ? await messageAt(place, n, recs[0]!.by ? String(recs[0]!.by) : undefined) : null;
          if (!m || m.from === "unknown" || m.from === "person" && !m.mayStop || m.at && m.at < Math.min(...recs.map(r => r.ended!.at)) - 86_400_000) return { exitCode: 1, stderr: `${UNSEEN} Отправь итог: --text "…"` };
          if (m.from === "bot" && m.at && m.at < turn.since) return { exitCode: 1, stderr: `${notResult(n)} Отправь итог: --text "…"` };
          return { exitCode: 0, stdout: `Записано: итог — сообщение ${n}.${finish({ at: now, message: n }, formatDeliveryTarget(place))}` };
        }
        if (recs.some(r => r.unsure) && !f.has("--force")) return { exitCode: 1, stderr: "Прошлая отправка не подтверждена. Посмотри историю чата: дошло — --message <номер>, точно не дошло — повтори с --force." };
        const given = await wordsToSend();
        if ("exitCode" in given) return given;
        if (!f.one("--text") && f.has("--ask")) return { exitCode: 2, stderr: "--ask goes with --text" };
        const ask = f.has("--ask") ? ["--ask", ...["--yes", "--no", "--request", "--asked-by"].flatMap(k => f.one(k) !== undefined ? [k, f.one(k)!] : []),
          ...(place.person === "owner" && !f.one("--request") && !f.one("--asked-by") ? ["--asked-by", `поручение «${recs[0]!.name}»`] : [])] : [];
        write(r => { r.sending = now; });
        const res = await sendBridge(["telegram-projects", "send", ...addressOf(place), ...(isPosInt(given.cliReplyTo) ? ["--reply-to", given.cliReplyTo!] : []),
          ...(given.textFile ? ["--text-file", given.textFile] : ["--text", given.text!]), ...given.files.flatMap(x => ["--file", x]), ...ask], ctx);
        const said = answerOf(res), reason = (res.stderr || said?.note || res.stdout || "bridge_send_failed").trim();
        if (said?.sent && typeof said.messageId === "number" && !res.exitCode) return { exitCode: 0, stdout: `Итог отправлен (${formatDeliveryTarget(place)}, msg ${said.messageId}).${said.note ? ` ${said.note}` : ""}${finish({ at: now, message: said.messageId }, formatDeliveryTarget(place))}${restOf(said.schedule, place).map(l => `\n${l}`).join("")}` };
        if (said?.sent || res.timedOut || said?.place === "unknown" || /send_outcome_unknown/i.test(reason)) {
          write(r => { r.unsure = now; delete r.sending; });
          return { exitCode: res.exitCode || 1, stderr: `${reason}. Могло дойти: посмотри историю чата и запиши --message <номер>; второй раз вслепую не отправляй.` };
        }
        write(r => { delete r.sending; });
        if (said?.place === "gone" || said?.place === "blocked") {
          for (const r of recs) await toOwner?.(lostWords(`Поручение «${r.name}» ${endWords(r, now, "Europe/Moscow")}`, "итог готов", said.place));
          write(r => { r.text = (given.text ?? "").slice(0, 3500); });
          return { exitCode: 0, stdout: `Отправить итог некуда, владельцу об этом сказано; текст сохранён. Другое место сам не выбирай.${finish({ at: now, lost: said.place }, "")}` };
        }
        return { exitCode: res.exitCode || 1, stderr: `${reason}. Итог не ушёл; напомню через час.` };
      }
      case "close": {
        const id = f.pos[0]; const asked = mine(id);
        const res = outcomeFlags(f);
        if (res.error) return { exitCode: 2, stderr: res.error };
        const closer: Closer = terminal ? "unknown" : await closerOf(bb.sdk, ctx.threadId!);
        const refusal = terminal ? null : closingRefusal(asked, closer, ctx.threadId!) ?? waitingRefusal(asked, closer);
        if (refusal) return { exitCode: 1, stderr: refusal };
        const by = terminal ? "из терминала сервера" : closerWords(asked, closer);
        // Not a refusal: the result line is the agent's words. Only a reminder of the mark the case has, as seen here.
        const done = (await receivedHere())(id);
        const before = f.one("--early")?.trim() && assigned(id).some(goesOn) ? `раньше срока: ${f.one("--early")!.trim()}` : undefined;
        const last = await lastWord(asked, closer);
        if (last.refusal) return { exitCode: 1, stderr: last.refusal };
        const closed = closeCase(root, id, [f.one("--result"), last.result, before].filter(Boolean).join(". "), by);
        if (last.said) editLedger(root, l => { for (const r of Object.values(l.recs)) if (r.case === id && !settled(r) && !r.result) r.result = { at: Date.now(), ...last.said }; delete l.checks[id]; });
        if (res.outcome) traceOutcome(root, closed, res.outcome, chatCtx);
        const cleaned = await cleanUpCase(bb.sdk, closed, ctx.threadId, async threadId => {
          const c = await chatContextOf(bb.sdk, threadId);
          return c.silent ? null : c.key;
        }, new Set(readIndex(root).flatMap(r => { try { return [readCard(root, r.id).thread]; } catch { return []; } }).filter(Boolean)),
          other => cardOfRow(root, { id: other }), schedule => openHolder(root, schedule, id));
        const card = recordCleanup(root, id, cleaned, by);
        const lines = [`${card.id}: закрыто.${last.line ? ` ${last.line}` : ""}`];
        if (done) lines.push(`У дела есть отметка итога (${ORIGIN_WORDS[done.from]}, `
          + `${done.at.slice(0, 16).replace("T", " ")} UTC): если в итоге закрытия написано «не получено» — исправь: case set ${card.id} --note …`);
        if (cleaned.schedules.length) lines.push(`Расписания дела сняты: ${cleaned.schedules.join(", ")}.`);
        if (cleaned.absent.length) lines.push(`Этих расписаний в BB уже нет: ${cleaned.absent.join(", ")}.`);
        if (cleaned.spent.length) lines.push(`Разовые расписания уже отработали: ${cleaned.spent.join(", ")}.`);
        if (cleaned.thread) lines.push("Тред статуса убран в архив.");
        for (const k of cleaned.kept) lines.push(`Расписание ${k.what} не снято, только отвязано: нужно ${k.by}.`);
        for (const l of cleaned.left) lines.push(`Не убрано: ${l.what} — ${l.why}. Записано в карточке; повтори case close ${card.id} или ${l.what.startsWith("auto_") ? `сними сам: bb automation delete ${l.what}` : "скажи владельцу: тред остался открытым"}.`);
        lines.push(`Найди и сними забытые: bb automation list --project ${ctx.projectId} — имена, начинающиеся с «${card.id}:»${cleaned.kept.length ? `, кроме ${cleaned.kept.map(k => k.what).join(", ")}: нужно другому делу` : ""}.`);
        if (card.thread) lines.push(`Отметка уборки: bb thread-cleanup task ${card.thread} closed`);
        return { exitCode: 0, stdout: [...lines, ...(last.rest ?? [])].join("\n") };
      }
      case "show": {
        const c = mine(f.pos[0]);
        // The case's traces from every place, as this place may see them: a result reached elsewhere is visible here.
        // The case is this place's own (mine() let it through): its markers are this place's to know.
        const traces = findTraces(root, await place(), "",
          { caseId: c.id, spaces: c.places, markerAllowed: () => true }).map(formatSeen);
        const tracker = c.state === "closed" ? null : trackerHint(root, c.places,
          await trackerConnected(bb, installation, ctx, chatCtx, all || chatCtx.kind === "owner" || coordinator(ctx.threadId ?? ""), place));
        // A result reached in a place closed here: the ready answer this place may give, not only a marker.
        const done = c.state === "closed" ? undefined : (await receivedHere())(c.id);
        // The work result itself, when it is written down and this place may read it (also of a case not yet done).
        const said = (await outcomeHere())(c);
        const received = said ? `Итог по делу есть: ${mayName(said)}` : done ? `Итог по делу есть: ${mayAnswer(done.from, done.at, (await place()).kind !== "owner")}` : undefined;
        const awaits = fresh(c, said) || done ? null : notSeenHere(c), unseen = said && awaits ? `итог в received старше этого ожидания: ${awaits}` : awaits;
        return { exitCode: 0, stdout: JSON.stringify({ ...c, ...(sayOnly(c) && { say: sayOnly(c) }), hands: undefined, ...(c.waiting && { waiting: { ...c.waiting, people: undefined } }), unsigned: unsignedNote(c), traces, ...(received ? { received } : {}), ...(unseen ? { notSeen: unseen } : {}),
          ...(tracker ? { tracker } : {}), ...(ownerReads ? { bridge: BRIDGE_SILENT_OWNER } : {}) }, null, 1) };
      }
      case "list": {
        if (f.has("--ended")) return { exitCode: 0, stdout: owned(endedLines(root, scope, Date.now(), await bridgeZone(bb.sdk, until) ?? "Europe/Moscow").join("\n") || "Поручений по расписанию здесь не было.") };
        const rows = listCases(root, scope, f.has("--closed"));
        return { exitCode: 0, stdout: owned(rows.map(row).join("\n") || "Открытых дел нет.") };
      }
      case "find": {
        const rows = findCases(root, scope, f.pos.join(" "));
        return { exitCode: 0, stdout: owned(rows.map(row).join("\n") || "Ничего не найдено.") };
      }
      case "check": {
        const connected = await trackerConnected(bb, installation, ctx, chatCtx, all || chatCtx.kind === "owner" || coordinator(ctx.threadId ?? ""), place);
        const today = new Date().toISOString().slice(0, 10);
        const cards = (chat: string | null) => listCases(root, chat, chat === null).filter(r => r.state !== "closed" || (r.date ?? "").includes(today)).flatMap(r => cardOfRow(root, r) ?? []);
        const waits: WaitView = { act: overdueWaits, list: f.has("--waits"), zone: overdueWaits || f.has("--waits") ? await bridgeZone(bb.sdk, until) : undefined,
          everywhere: () => cards(null), task: c => taskState(root, c.places, connected) };
        if (waits.list) return { exitCode: 0, stdout: owned([...lostCards(root, scope), ...overdueReport(cards(scope), new Date(), waits)].join("\n") || "Просроченных ожиданий нет.") };
        const received = await receivedHere(), saidOf = await outcomeHere();
        const schedules = await liveSchedules(bb.sdk, undefined, await carriedOn(bb.storage.kv));
        const problems = checkCases(root, scope, schedules.live, new Date(),
          (places: string[]) => trackerHint(root, places, connected), id => Boolean(received(id)),
          c => received(c.id) || fresh(c, saidOf(c)) ? null : notSeenHere(c),
          waits, schedules.partial, f.has("--daily") ? new Set() : schedules.failing, schedules);   // a failure has its own message and reminders
        // What the case waits for has come elsewhere: the result itself, until the agent takes the wait off or closes.
        for (const r of listCases(root, scope)) {
          const c = r.state === "closed" ? null : cardOfRow(root, r);
          const awaits = c && (c.waiting || c.state === "done_unverified" || notSeenHere(c));
          const said = awaits ? fresh(c, saidOf(c)) : undefined;
          if (said && (c!.waiting || !said.taken)) problems.push(`${c!.id} «${c!.title}»: итог получен — ${mayName(said)}. Ответь там, где поручили, и ${c!.waiting ? "сними ожидание или закрой" : "закрой, если всё сделано"}`);
        }
        // Nobody recorded who wrote it: the check of its date would come without the working tools until the step is written anew.
        for (const r of listCases(root, scope)) {
          const c = r.state === "closed" ? null : cardOfRow(root, r);
          if (c?.waiting?.back && !c.hands?.length && !(raised(c) && !waitOver(c, new Date())) && (c.chatKind === "group" || /^tg:-/.test(c.chat))) problems.push(`${c.id}: не записано, кто вёл дело: в срок проверка придёт без рабочих инструментов. Запиши шаг и ожидание заново сейчас, даже если срок впереди и шаг верен, — как сказано в unsigned у case show ${c.id}.`);
        }
        // С162: did the programs bring what they were set for? Once a day over all the cases, then the count begins anew.
        // A person at the terminal only looks: the count stays for the agent.
        const daily = f.has("--daily"), whole = scope === null && !terminal && !daily, open = listCases(root, scope).flatMap(r => r.state === "closed" ? [] : cardOfRow(root, r) ?? []);
        const results = await programResults(bb.storage.kv as never, open, schedules.programs, whole);
        if (daily) {
          if (!problems.length && !results.worked) return { exitCode: 0 };   // no output: BB records a quiet run, no turn
          if (!ownerThread) return { exitCode: 1, stderr: "Ежедневной сверке некуда идти: у владельца ещё нет разговора с агентом." };
          const provider = (await bb.sdk.threads.get({ threadId: ownerThread }) as { providerId?: string }).providerId;
          if (provider && results.resting.includes(provider)) return { exitCode: 0 };   // the limit is used up: tomorrow's check has it all
          await bb.sdk.threads.send({ threadId: ownerThread, mode: "queue-if-active", input: [{ type: "text", mentions: [], text: DAILY_ASK(problems.length, results.worked) }] } as never);
          return { exitCode: 0, stdout: `Сверка дел: замечаний ${problems.length}, программ с работой ${results.worked} — передано в разговор владельца.` };
        }
        const steps = problems.join("\n") || "У каждого открытого дела есть следующий шаг.";
        return { exitCode: 0, stdout: owned([steps, ...(results.lines.length ? ["", "Результаты программ:", ...results.lines] : [])].join("\n")) };
      }
      default:
        return { exitCode: 2, stderr: `Usage: ${CASE_USAGE}` };
    }
  } catch (e) {
    return { exitCode: 1, stderr: e instanceof Error ? e.message : String(e) };
  }
}

/** The names of the person whose private chat this is, from the organization's people (and the chat's own key). */
function personNames(installation: string | undefined, chat: ChatContext): string[] {
  const id = chat.kind === "person" || /^tg:\d+:/.test(chat.key) ? /^tg:(\d+):/.exec(chat.key)?.[1] : undefined;
  const org = organizationOf(installation);
  if (!id || !org) return [];
  try {
    return parsePeople(readFileSync(join(org.clone, "organization.yml"), "utf8")).filter(p => p.telegram === Number(id)).map(p => p.name);
  } catch { return []; }
}

/**
 * Was the case given by or to this person: by id — who asked, or the answer goes to them; by name only when a name of
 * the case is exactly the organization's record of this person. Never by the start of a name: «Вера» is not «Вера Т.».
 */
function personOf(c: Card, names: string[], chat: ChatContext): boolean {
  const n = (s: string) => s.trim().toLowerCase().replace(/ё/g, "е").replace(/\s+/g, " ");
  const id = /^tg:(\d+):/.exec(chat.key)?.[1];
  if (!id) return false;
  return c.byId === id || c.deliver?.person === id
    || [c.by, ...c.people, c.waiting?.who ?? ""].some(x => Boolean(n(x)) && names.some(m => n(x) === n(m)));
}

export const TRACE_USAGE = "bb personal-assistant trace add --what … [--outcome <subject: what was decided> [--with <person>] [--due <when>]] [--case <id>] [--space <task link>] [--kind tracker [--tracker <service>]] [--topic …] [--by …] [--message N] [--done]\n"
  + "  | find [words | <task key or link>] [--case <id>] [--space <task link>] [--from YYYY-MM-DD]\n"
  + "add links the result to its case by itself (the asking message's link, the task) or names the cases to choose from; "
  + "with no case it keeps the task key of its text as a note for the owner's search. find shows what this place may see; "
  + "nothing found is not «no». "
  + "--outcome is the work result every work place may read, in your own words: no quotes, nothing private, not what the person asked to keep to themselves.";

/**
 * `bb personal-assistant trace …` (mycelium step 1). `add` is the fallback for a result with no event of its own (case
 * events leave traces by themselves); the place, the time and the conversation are filled by code.
 * It may be called from any conversation, a guest's too: it only appends. A linked case of another chat gets a line
 * without the text. `find` shows traces as this place may see them.
 */
export async function runTrace(
  bb: BbPluginApi,
  argv: string[],
  ctx: { threadId?: string; projectId?: string },
  root: string | undefined,
  coordinator: (threadId: string) => boolean,
  installation?: string,
  placeUnknown = false,
): Promise<{ exitCode: number; stdout?: string; stderr?: string }> {
  const [sub, ...rest] = argv;
  if (!root) return { exitCode: 1, stderr: "This thread has no installation folder (project source)." };
  const f = flags(rest), strange = strangeKeys(sub, rest, TRACE_USAGE);
  if (strange) return strange;
  const terminal = !ctx.threadId;
  // One wait for the bridge for the whole command (BRIDGE_WAIT_MS): the conversation's lookup and every membership check
  // share it; what is late counts as «the bridge did not answer» — nothing is linked on it.
  const until = bridgeDeadline();
  const chatCtx: ChatContext = terminal ? { key: "terminal", defaultDeliver: null, kind: "other" } : await chatContextOf(bb.sdk, ctx.threadId!, until);
  // Writing needs no right to read results: only `find` asks the bridge who writes in this turn.
  const viewer = await placeViewer(bb.sdk, installation, chatCtx, ctx, terminal || coordinator(ctx.threadId ?? ""), until, sub === "find" ? undefined : null);
  // The bridge did not answer in the configured coordinator thread: it reads as the owner, writes nothing.
  const ownerSilent = Boolean(chatCtx.silent && !terminal && coordinator(ctx.threadId!));
  try {
    switch (sub) {
      case "add": {
        // A trace needs this conversation's place: with a silent bridge nothing is written, from the coordinator thread too.
        if (chatCtx.moved) return { exitCode: 1, stderr: MOVED };
        if (chatCtx.silent) return { exitCode: 1, stderr: "Мост не отвечает: место этого разговора не определено, след не записан. Повтори через минуту." };
        const res = outcomeFlags(f);
        if (res.error) return { exitCode: 2, stderr: res.error };
        const what = f.one("--what")?.trim() || res.outcome?.decided;
        if (!what) return { exitCode: 2, stderr: `--what is required. Usage: ${TRACE_USAGE}` };
        const kind = f.one("--kind") === "tracker" ? "tracker" as const : "result" as const;
        const tracker = kind === "tracker" ? f.one("--tracker")?.trim() || undefined : undefined;
        const space = f.one("--space")?.trim();
        const message = f.one("--message")?.trim();
        if (message && !/^\d+$/.test(message)) return { exitCode: 2, stderr: "--message is a message number" };
        const place = placeOf(chatCtx.key, chatCtx.kind);
        const named = f.one("--case")?.trim();
        // A place outside the organization's work places links only to its own chat's cases.
        const mayLink = (c: Card) => viewer.kind === "owner" || viewer.work || c.chat === chatCtx.key;
        let linked: Card[] = [], found = "", several: Card[] = [], asked: Card[] = [];
        const names = personNames(installation, chatCtx);
        // A case this place may know of by itself: its own chat's; given by or to this person (by id); a work group's
        // case for a member of that group (the bridge checks membership); the owner — all.
        const members = new Map<string, Promise<boolean>>();
        const member = (group: string) => {
          if (viewer.kind !== "person" || !ctx.threadId || !group.startsWith("tg:-")) return Promise.resolve(false);
          if (!members.has(group)) members.set(group, memberOf(bb.sdk, ctx.threadId, group, until));
          return members.get(group)!;
        };
        const knowsNow = (c: Card) => viewer.kind === "owner" || c.chat === chatCtx.key || personOf(c, names, chatCtx);
        const knows = async (c: Card) => knowsNow(c) || await member(c.chat);
        const fmt = taskFormat(installation);
        // The tasks the trace names: --space as given, and the configured tracker's keys and addresses in its text.
        const refs = [...(space ? [space] : []), ...taskRefs(`${space ?? ""}\n${what}`, fmt)];
        if (placeUnknown) { /* several employees and no project of the call: whose place this is cannot be told */ }
        else if (named) {
          try { const c = readCard(root, named); if (mayLink(c)) linked = [c]; } catch { /* a wrong id links nothing; the answer says so */ }
        } else {
          // The open cases it belongs to: the asking message linked (a work place may link it — the link is the proof);
          // the task by key or address — only a case this place may know of, otherwise as if there were none.
          const open = readIndex(root).filter(r => r.state !== "closed")
            .flatMap(r => { try { return [readCard(root, r.id)]; } catch { return []; } }).filter(mayLink);
          const byTask: Card[] = [];
          // Every group to ask about, asked at once: the places share the command's one wait, not one each.
          await Promise.all(open.filter(c => refs.some(r => c.places.some(p => sameSpace(p, r))) && !knowsNow(c)).map(c => member(c.chat)));
          for (const c of open) if (refs.some(r => c.places.some(p => sameSpace(p, r))) && await knows(c)) byTask.push(c);
          const tiers: [string, Card[]][] = [
            ["по ссылке на сообщение поручения", space ? open.filter(c => isMessageOf(space, c.chat, c.message)) : []],
            ["по задаче", byTask],
          ];
          const [how, hits] = tiers.find(([, cs]) => cs.length) ?? ["", []];
          if (hits.length === 1) { linked = hits; found = how; }
          else if (hits.length > 1) { for (const c of hits) if (await knows(c)) several.push(c); }
          // The person alone proves nothing: never linked, only asked about — and not when the trace names a task of
          // its own (it is another task then).
          else if (!refs.length && /^tg:\d+:/.test(chatCtx.key)) asked = open.filter(c => c.chat !== chatCtx.key && personOf(c, names, chatCtx));
        }
        const done = f.has("--done");
        const first = linked[0];
        // A trace that found no case keeps, as a note, the task key its text names first (not the text): the owner's
        // trace find <key> finds it. A note, not a result: no case gets «done» or a ready answer from it.
        const ref = first || space || placeUnknown ? undefined : firstTaskKey(what, fmt);
        const t = appendTrace(root, { kind, state: done ? "done" : "open", what, place, space, tracker, ...(ref ? { ref } : {}),
          ...(first ? { case: first.id, topic: first.title } : f.one("--topic") ? { topic: f.one("--topic") } : {}),
          ...(f.one("--by") ? { who: f.one("--by") } : {}), ...(message ? { message } : {}), ...(res.outcome ? { outcome: res.outcome } : {}) });
        if (placeUnknown) return { exitCode: 0, stdout: `ВНИМАНИЕ: рабочее место не определено (в этом BB несколько сотрудников, а у вызова нет проекта): `
          + `след ${t.id} записан локально и ни к какому делу не привязан. Вызови из разговора сотрудника.` };
        const lines = [`След записан: ${t.id}.${named && !linked.some(c => c.id === named) ? ` Дело ${named} не найдено или не связано с этим местом.` : ""}`];
        for (const c of linked) {
          const where = c.chat === chatCtx.key ? "здесь" : KIND_WORDS[place.kind];
          noteElsewhere(root, c.id, kind === "tracker" ? `в трекере изменена задача ${space} (${where})` : `итог получен ${where}`, done);
          // The case knows its task: a key or address of the configured tracker named by the linked result joins it.
          const added = taskRefs(`${space ?? ""}\n${what}`, fmt).filter(r => !c.places.some(p => sameSpace(p, r)));
          for (const r of added) setCase(root, c.id, { space: r, quiet: true });
          lines.push(`Дело ${c.id}${found ? ` (найдено само, ${found})` : ""}: отмечено в журнале${done ? ", состояние done_unverified — его проверка закроет дело" : ""}`
            + `${added.length ? `; задача ${added.join(", ")} добавлена в места дела` : ""}.`);
        }
        if (several.length) lines.push(`Подходит несколько дел, след ни к одному не привязан. Повтори с --case <id>: ${several.map(c => `${c.id} «${c.title}»`).join("; ")}.`);
        // Nothing linked, nothing to name: one neutral line — the same whether a case of another chat exists or not.
        if (!placeUnknown && !named && !linked.length && !several.length && !asked.length)
          lines.push("След записан и ни к какому делу не привязан. Если это итог по поручению из другого разговора — повтори с --case <id> или со ссылкой на сообщение поручения.");
        if (asked.length) lines.push(`След ни к какому делу не привязан. У этого человека ${asked.length === 1 ? "есть открытое дело" : "есть открытые дела"} `
          + `${asked.map(c => `${c.id} «${c.title}»`).join("; ")} — относится ли итог к ${asked.length === 1 ? "нему" : "одному из них"}? Если да, повтори с --case <id>.`);
        return { exitCode: 0, stdout: lines.join("\n") };
      }
      case "find": {
        if (chatCtx.moved && !ownerSilent) return { exitCode: 0, stdout: MOVED };
        if (chatCtx.silent && !ownerSilent) return { exitCode: 0, stdout: "Мост не отвечает: этот разговор не определён, следов отсюда не видно. "
          + "Это не значит «нет»: повтори через минуту." };
        const said = (out: string) => ownerSilent ? `${out}\n${BRIDGE_SILENT_OWNER}` : out;
        const from = f.one("--from");
        const since = from ? new Date(from) : undefined;
        if (since && Number.isNaN(since.getTime())) return { exitCode: 2, stderr: "--from is a date, YYYY-MM-DD" };
        const named = f.one("--case")?.trim();
        // A task key or address among the words is the same search as --space: «trace find TST-7» = «--space TST-7».
        const asSpace = f.pos.filter(w => isTaskLink(w) || /^https?:\/\//.test(w));
        const words = f.pos.filter(w => !asSpace.includes(w)).join(" ");
        const space = f.one("--space")?.trim() || asSpace[0];
        // Another chat's case is, for this place, no case at all: no id to filter by, no links of it.
        const card = named ? (() => { try { return readCard(root, named); } catch { return null; } })() : null;
        const ownCase = card && (viewer.kind === "owner" || card.chat === chatCtx.key) ? card : null;
        if (named && !ownCase && !space) return { exitCode: 0, stdout: said(viewer.kind === "owner" || viewer.work
          ? "Следов не найдено. Это не значит «нет»: проверь историю (search-history) и трекер, если он подключён."
          : "Здесь видны только следы этого разговора; их нет.") };
        const caseId = ownCase?.id;
        const spaces = [...(f.one("--space") ? [f.one("--space")!.trim()] : []), ...asSpace, ...(ownCase?.places ?? [])];
        // This place's own cases of that task: their traces are found too, with or without the task's key on them.
        const caseIds = spaces.length ? listCases(root, viewer.kind === "owner" ? null : chatCtx.key, true)
          .flatMap(r => { try { const c = readCard(root, r.id); return c.places.some(p => spaces.some(s => sameSpace(p, s))) ? [c.id] : []; } catch { return []; } })
          : [];
        const markerAllowed = viewer.kind === "owner" ? () => true : await markerRule(bb, root, installation, ctx, chatCtx);
        const found = findTraces(root, viewer, words, { since, caseId, caseIds, spaces, markerAllowed });
        if (!found.length) return { exitCode: 0, stdout: said(viewer.kind === "owner" || viewer.work
          ? "Следов не найдено. Это не значит «нет»: проверь историю (search-history) и трекер, если он подключён."
          : "Здесь видны только следы этого разговора; их нет.") };
        return { exitCode: 0, stdout: said(found.map(formatSeen).join("\n")) };
      }
      default:
        return { exitCode: 2, stderr: `Usage: ${TRACE_USAGE}` };
    }
  } catch (e) {
    return { exitCode: 1, stderr: e instanceof Error ? e.message : String(e) };
  }
}
