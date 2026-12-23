import { execFile } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { isAbsolute, join, resolve, sep } from "node:path";
import type { BbPluginApi } from "@bb/plugin-sdk";
import { z } from "zod";
import {
  acquireDeliveryLease, checkCases, closeCase, findCases, formatDeliveryTarget, listCases,
  normalizeDeliveryTarget, noteElsewhere, openCase, readCard, recordDelivery, recordDeliveryFailure, recordHandover,
  readIndex, releaseDeliveryLease, setCase,
  type Card, type DeliveryRecord, type DeliveryTarget, type IndexRow,
} from "./cases";
import { organizationOf, parsePeople, parseSimpleYaml } from "./team";
import { appendTrace, findTraces, firstTaskKey, formatSeen, isMessageOf, isTaskLink, mayAnswer, taskRefs, KIND_WORDS, ORIGIN_WORDS, receivedOf, placeOf, readTraces, sameSpace, type PlaceKind, type Trace, type Viewer } from "./traces";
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
  /** The bridge did not answer in time: which conversation this is, is not known. */
  silent?: boolean;
}

const archiveAnswer = z.object({ json: z.string() });
/** How long one command waits for the bridge, all its calls together: past it, the bridge «did not answer» — nothing
 * is linked on it. */
export const BRIDGE_WAIT_MS = 4000;
/** The moment a command stops waiting for the bridge: one for the whole command, every call gets only what is left. */
export const bridgeDeadline = () => Date.now() + BRIDGE_WAIT_MS;
const LATE = Symbol("late");

/** A call raced against the command's deadline: LATE when the time is out, null when it failed. */
async function within<T>(call: () => Promise<T>, until: number): Promise<T | null | typeof LATE> {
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
/** The one line a reading command of the coordinator thread adds when the bridge did not answer in time. */
export const BRIDGE_SILENT_OWNER = "мост не ответил: показаны все дела, место этого разговора не определено";

export async function chatContextOf(sdk: BbPluginApi["sdk"], threadId: string, until = bridgeDeadline()): Promise<ChatContext> {
  // The bridge knows the Telegram chat and topic of a thread (or of its conversation, for a subthread): numbers do not
  // change when a topic or a group is renamed, and two people with one name are two chats.
  const conv = await within(() => sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "conversationOf", input: { threadId }, outputSchema: conversation }), until);
  // The bridge did not answer in time: the conversation is not known — a place that sees only itself, marked as such.
  if (conv === LATE) return { key: `silent:${threadId}`, defaultDeliver: null, kind: "other", silent: true };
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
  // An older bridge without conversationOf: the binding of the owner's chat, then the conversation's title.
  const get = async (id: string) => (await sdk.threads.get({ threadId: id })) as unknown as Thread;
  let t = await get(threadId);
  for (let i = 0; i < 12 && t.parentThreadId; i++) t = await get(t.parentThreadId);
  const answer = await within(() => sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "status", input: null, outputSchema: bridgeStatus }), until);
  const status = answer === LATE ? null : answer;
  if (status?.chatBindings.some(b => b.threadId === t.id && (b.topicId ?? 0) === 0)) {
    return { key: "tg:owner", defaultDeliver: { person: "owner" }, kind: "owner" };
  }
  if (t.title && TELEGRAM_TITLE.test(t.title)) return { key: `tg:${t.title.trim()}`, defaultDeliver: null, kind: "other" };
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
  chat: ChatContext, owner: boolean): Promise<boolean> {
  const services = employeeTrackers(installation);
  if (!services.length) return false;
  if (owner) return true;
  if (!viewerOf(installation, chat, false).work) return false;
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

const automationsList = z.array(z.object({ id: z.string(), enabled: z.boolean() }).passthrough());

/** Enabled schedules of the project, or of every project of this BB when there is none (a terminal). */
async function liveSchedules(sdk: BbPluginApi["sdk"], projectId?: string): Promise<Set<string>> {
  const ids = projectId ? [projectId] : ((await sdk.projects.list({})) as { id: string }[]).map(p => p.id);
  const out = new Set<string>();
  for (const id of ids) {
    const list = await sdk.plugins.callRpc({ pluginId: "automations", method: "automations_list", input: { projectId: id }, outputSchema: automationsList });
    for (const a of list) if (a.enabled) out.add(a.id);
  }
  return out;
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

function defaultBridgeSender(args: string[], ctx: { threadId?: string; projectId?: string }): Promise<BridgeSendResult> {
  const bin = process.env.BB_CLI || "bb";
  return new Promise(resolvePromise => {
    const child = execFile(bin, args, { timeout: 60_000, maxBuffer: 4 * 1024 * 1024, env: deliverEnv(process.env, ctx) },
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

interface RunOutcome { run?: string; at?: string; state?: string; text?: string;
  places?: { place?: string; state?: string; messageIds?: number[]; at?: string; reason?: string }[] }

/**
 * С147: a scheduled run handed the result to the bridge, which sends it after the turn. Reads what came of it and writes
 * it into the card. Returns null when the card has the outcome, else why it is not known yet (`pending`: the bridge is
 * still at it; otherwise the bridge could not say).
 */
export async function settleHandover(root: string, id: string, ctx: { threadId?: string; projectId?: string },
  sendBridge: BridgeSender): Promise<{ pending: boolean; why: string } | null> {
  const h = readCard(root, id).handed;
  if (!h) return null;
  const res = await sendBridge(["telegram-projects", "bind-schedule", "--automation", h.automationId, "--show", "--run", h.run], ctx);
  let runs: RunOutcome[] | undefined;
  try { runs = (JSON.parse(res.stdout) as { runs?: RunOutcome[] }).runs; } catch { /* below */ }
  if (res.exitCode !== 0 || !Array.isArray(runs))
    return { pending: false, why: `исход доставки мостом узнать не удалось: ${(res.stderr || "непонятный ответ моста").trim().slice(0, 200)}` };
  const receipt = (extra: Partial<DeliveryRecord>): DeliveryRecord =>
    ({ at: new Date().toISOString(), target: h.target, ...(h.byThread ? { byThread: h.byThread } : {}), ...extra });
  const uncertain = (note: string) => { recordDelivery(root, id, receipt({ uncertain: true, note }), new Date(), h.run); return null; };
  const run = runs.find(r => r.run === h.run);
  if (!run) return uncertain("мост больше не помнит этот запуск");
  const places = run.places ?? [];
  const came = (s?: string) => s === "delivered" || s === "with_answer";
  const words = places.filter(p => !came(p.state)).map(p => `${p.place ?? "место"}: ${p.reason || p.state}`).join("; ");
  switch (run.state) {
    case "running": case "waiting":
      return { pending: true, why: "итог у моста, ещё не отправлен" };
    case "delivered": case "with_answer": {
      if (places.some(p => !came(p.state))) return uncertain(`дошло не везде — ${words}`);
      const messageId = places.length === 1 ? places[0].messageIds?.[0] : undefined;
      recordDelivery(root, id, receipt({ at: places[0]?.at ?? run.at ?? new Date().toISOString(),
        ...(typeof messageId === "number" ? { messageId } : {}), ...(run.text ? { note: run.text } : {}) }), new Date(), h.run);
      return null;
    }
    case "unknown":
      return uncertain(words || "мог дойти, мост не уверен");
    case "failed": case "no_right": case "no_place": case "silent": case "self_send":
      // Several places and one of them has it: a second send would double it there.
      if (places.some(p => came(p.state) || p.state === "unknown")) return uncertain(`дошло не везде — ${words}`);
      recordDeliveryFailure(root, id, run.state === "silent" ? "ход закончился без итога (NO_REPLY или пусто)" : words || run.state, new Date(), h.run);
      return null;
    default:
      return { pending: false, why: `мост назвал незнакомый исход: ${run.state}` };
  }
}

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
export function flags(argv: string[]): { pos: string[]; one: (k: string) => string | undefined; many: (k: string) => string[]; has: (k: string) => boolean } {
  const pos: string[] = [], m = new Map<string, string[]>(), bare = new Set<string>();
  const BARE = new Set(["--here", "--all", "--closed", "--no-waiting", "--clear-deliver", "--force", "--done"]);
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
  return { pos, one: k => m.get(k)?.at(-1), many: k => m.get(k) ?? [], has: k => bare.has(k) };
}

const row = (r: IndexRow) => `${r.id} | ${r.state} | ${r.title} | ${r.next} | ${r.place} | ${r.by} | ${r.date}`;

export const CASE_USAGE = "bb personal-assistant case open --title … [--by …] [--place …] [--message …] [--thread …] [--next …] [--promise …] [--schedule auto_…] [--space …] [--text <the assignment as given>] [--deliver-chat …] [--deliver-topic …] [--deliver-person …] [--deliver-reply-to …]\n"
  + "  | set <id> [--state open|waiting|decision|done_unverified|undelivered] [--next …] [--thread …] [--waiting-who …] [--waiting-what …] [--waiting-back <ISO>] [--no-waiting] [--promise …] [--schedule auto_…] [--unschedule auto_…] [--space …] [--person …] [--deliver-chat …] [--deliver-topic …] [--deliver-person …] [--deliver-reply-to …] [--clear-deliver] [--note …]\n"
  + "  | deliver <id> (--text … | --text-file …) [--file …] [--reply-to …] [--force]\n"
  + "  | close <id> [--result …] | show <id> | list [--here|--all] [--closed] | find <words> [--all] | check [--here|--all]";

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
  sendBridge: BridgeSender = defaultBridgeSender,
  installation?: string,
): Promise<{ exitCode: number; stdout?: string; stderr?: string }> {
  const [sub, ...rest] = argv;
  if (!root) return { exitCode: 1, stderr: ctx.threadId
    ? "This thread has no installation folder (project source)."
    : "From a terminal: set projectId (the coordinator project) in the personal-assistant plugin settings — the cases live in its folder." };
  const f = flags(rest);
  // A terminal of the server (no thread) is a person with access to the account: it sees every chat's cases, like
  // the coordinator; a case is opened only from its conversation.
  const terminal = !ctx.threadId;
  if (terminal && sub === "open") return { exitCode: 1, stderr: "A case is opened from its conversation: the chat it belongs to is that conversation's." };
  // One wait for the bridge for the whole command (BRIDGE_WAIT_MS), the conversation's own lookup included.
  const until = bridgeDeadline();
  const chatCtx: ChatContext = terminal ? { key: "", defaultDeliver: null } : await chatContextOf(bb.sdk, ctx.threadId!, until);
  // The bridge did not answer in time. The configured coordinator thread (the owner's) still reads: the owner's view of
  // every case, the place of this conversation not assigned, one line saying so. Anything that writes needs the place.
  const ownerReads = Boolean(chatCtx.silent && coordinator(ctx.threadId!) && READING.has(sub));
  if (chatCtx.silent && !ownerReads) return { exitCode: 1, stderr: "Мост не ответил вовремя: этот разговор не определён, его дел отсюда не видно. "
    + "Это не «дел нет»: повтори команду через минуту." };
  const chat = chatCtx.key;
  const all = terminal || ownerReads || f.has("--all");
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
    const receivedHere = async () => {
      const v = viewerOf(installation, chatCtx, all || coordinator(ctx.threadId ?? ""));
      const rule = v.kind === "owner" ? () => true : await markerRule(bb, root, installation, ctx, chatCtx);
      // The place of this conversation is not known (a silent bridge): a result is «received» when it came from
      // elsewhere than where the case was given, not from elsewhere than an unknown key.
      return (id: string) => {
        if (!chatCtx.silent) return receivedOf(root, v, id, rule);
        try { return receivedOf(root, { ...v, key: readCard(root, id).chat }, id, rule); } catch { return undefined; }
      };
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
        const c = openCase(root, { title: f.one("--title") ?? "", chat, chatKind: chatCtx.kind, place: f.one("--place"),
          by: f.one("--by") || author?.name || undefined, byId: author?.id || undefined, message: f.one("--message"),
          thread: f.one("--thread"), next: f.one("--next"), promise: f.one("--promise"), schedule: f.one("--schedule"), space: f.one("--space"),
          deliver, refs: taskRefs([f.one("--title"), f.one("--text"), f.one("--next"), f.one("--promise")].filter(Boolean).join("\n"), taskFormat(installation)) });
        const dest = c.deliver ? ` Адрес ответа: ${formatDeliveryTarget(c.deliver)}.` : "";
        return { exitCode: 0, stdout: `${c.id}\nОткрыто дело «${c.title}».${dest} Расписание шага — с именем «${c.id}: <шаг>», затем case set ${c.id} --schedule <auto_…>.` };
      }
      case "set": {
        const id = f.pos[0]; mine(id);
        const exp = explicitDeliveryFromFlags(f);
        if (exp.error) return { exitCode: 2, stderr: exp.error };
        const c = setCase(root, id, { state: f.one("--state"), next: f.one("--next"), thread: f.one("--thread"),
          waitingWho: f.one("--waiting-who"), waitingWhat: f.one("--waiting-what"), waitingBack: f.one("--waiting-back"),
          noWaiting: f.has("--no-waiting"), promise: f.one("--promise"), scheduleAdd: f.many("--schedule"),
          scheduleRemove: f.many("--unschedule"), space: f.one("--space"), person: f.one("--person"),
          deliver: exp.target, clearDeliver: f.has("--clear-deliver"), note: f.one("--note") });
        return { exitCode: 0, stdout: `${c.id}: ${c.state}${c.next ? `; дальше: ${c.next}` : ""}` };
      }
      case "deliver": {
        const id = f.pos[0];
        if (!id) return { exitCode: 2, stderr: `Usage: ${CASE_USAGE}` };
        mine(id);
        const text = f.one("--text");
        const textFile = f.one("--text-file");
        const files = f.many("--file").filter(Boolean);
        const cliReplyTo = f.one("--reply-to");
        if (text !== undefined && textFile !== undefined) {
          return { exitCode: 2, stderr: "cannot combine --text and --text-file; pass one of them" };
        }
        if (textFile === "-") return { exitCode: 2, stderr: "--text-file cannot be stdin (-); pass an absolute file path or --text" };
        if (!text?.trim() && !textFile?.trim()) {
          return { exitCode: 2, stderr: "deliver requires --text <TEXT> or --text-file <PATH>" };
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

        // A result handed to the bridge by an earlier run: its outcome first, a new send only after it.
        const held = await settleHandover(root, id, ctx, sendBridge);
        if (held && !f.has("--force")) return { exitCode: 1, stderr: `delivery_by_bridge: ${held.why}. Не отправляй второй раз; проверь следующим ходом: case show ${id}.` };

        // Atomically acquire an in-flight lease and validate closed / delivered / uncertain guards under withLock.
        const acquired = acquireDeliveryLease(root, id, { force: f.has("--force"), byThread: ctx.threadId });
        if (!acquired.ok) return { exitCode: 1, stderr: acquired.message };

        const c = acquired.card;
        const d = c.deliver!;
        const targetText = formatDeliveryTarget(d);
        try {
          const sendArgs = ["telegram-projects", "send"];
          if (d.person) {
            sendArgs.push("--person", d.person);
          } else {
            if (d.chat) sendArgs.push("--chat", d.chat);
            if (d.topic) sendArgs.push("--topic", d.topic);
          }
          const replyTo = (cliReplyTo ?? d.replyTo)?.trim();
          if (isPosInt(replyTo)) sendArgs.push("--reply-to", replyTo!);
          if (textFile?.trim()) sendArgs.push("--text-file", textFile);
          else if (text !== undefined) sendArgs.push("--text", text);
          for (const fp of files) sendArgs.push("--file", fp);

          const res = await sendBridge(sendArgs, ctx);
          let parsed: { sent?: boolean; messageId?: number; note?: string; code?: string; automationId?: string; run?: string } | null = null;
          try { parsed = res.stdout.trim() ? JSON.parse(res.stdout.trim()) : null; } catch { parsed = null; }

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
            return { exitCode: 0, stdout: `Доставлено по делу ${c.id} (${targetText}${msg}).${note}` };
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
          if (res.timedOut || /send_outcome_unknown/i.test(reason)) {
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

          // Case E (С147): a scheduled run writing to its schedule's own place. Not a failure: the bridge sends the turn's last message.
          if (parsed?.code === "schedule_result_by_bridge" && parsed.automationId && parsed.run) {
            recordHandover(root, c.id, { at: new Date().toISOString(), automationId: parsed.automationId, run: parsed.run,
              target: targetText, ...(ctx.threadId ? { byThread: ctx.threadId } : {}) });
            return { exitCode: 0, stdout: `Ещё не отправлено: итог по делу ${c.id} (${targetText}) доставит мост. Напиши этот же текст последним `
              + `сообщением хода, не NO_REPLY${files.length ? "; файл приложи в нём ссылкой" : ""}. Дело не закрывай: дошло ли, покажет case show ${c.id} следующим ходом.` };
          }

          // Case D: clean refusal/failure before send — do not mark delivered, keep card undelivered.
          recordDeliveryFailure(root, c.id, reason);
          return { exitCode: res.exitCode || 1, stderr: reason };
        } finally {
          releaseDeliveryLease(root, c.id, acquired.lease.nonce);
        }
      }
      case "close": {
        const id = f.pos[0];
        const before = mine(id);
        const held = await settleHandover(root, id, ctx, sendBridge);
        if (held?.pending) return { exitCode: 1, stderr: `${id}: ${held.why} — закрой следующим ходом, когда дойдёт. Расписание не удаляй: `
          + "в плановом ходе перенеси его на 10 минут вперёд (bb automation update <id> --at …)." };
        if (before.handed && !held && readCard(root, id).state === "undelivered")
          return { exitCode: 1, stderr: `${id}: итог не доставлен или не подтверждён — ${readCard(root, id).journal.at(-1)}. Разберись, потом закрывай.` };
        // Not a refusal: the result line is the agent's words. Only a reminder of the mark the case has, as seen here.
        const done = (await receivedHere())(id);
        const { card, schedules } = closeCase(root, id, f.one("--result") ?? "");
        const lines = [`${card.id}: закрыто.`];
        if (held) lines.push(`Внимание: ${held.why}.`);
        if (done) lines.push(`У дела есть отметка итога (${ORIGIN_WORDS[done.from]}, `
          + `${done.at.slice(0, 16).replace("T", " ")} UTC): если в итоге закрытия написано «не получено» — исправь: case set ${card.id} --note …`);
        if (schedules.length) lines.push(`Сними расписания дела: ${schedules.map(s => `bb automation delete ${s}`).join("; ")}`);
        lines.push(`Найди и сними забытые: bb automation list --project ${ctx.projectId} — имена, начинающиеся с «${card.id}:».`);
        if (card.thread) lines.push(`Отметка уборки: bb thread-cleanup task ${card.thread} closed`);
        return { exitCode: 0, stdout: lines.join("\n") };
      }
      case "show": {
        mine(f.pos[0]);
        const held = chatCtx.silent ? null : await settleHandover(root, f.pos[0], ctx, sendBridge);
        const c = readCard(root, f.pos[0]);
        // The case's traces from every place, as this place may see them: a result reached elsewhere is visible here.
        // The case is this place's own (mine() let it through): its markers are this place's to know.
        const traces = findTraces(root, viewerOf(installation, chatCtx, all || coordinator(ctx.threadId ?? "")), "",
          { caseId: c.id, spaces: c.places, markerAllowed: () => true }).map(formatSeen);
        const tracker = c.state === "closed" ? null : trackerHint(root, c.places,
          await trackerConnected(bb, installation, ctx, chatCtx, all || chatCtx.kind === "owner" || coordinator(ctx.threadId ?? "")));
        // A result reached in a place closed here: the ready answer this place may give, not only a marker.
        const done = c.state === "closed" ? undefined : (await receivedHere())(c.id);
        const received = done ? `Итог по делу есть: ${mayAnswer(done.from, done.at)}` : undefined;
        const unseen = done ? null : notSeenHere(c);
        return { exitCode: 0, stdout: JSON.stringify({ ...c, traces, ...(held ? { delivery: held.why } : {}), ...(received ? { received } : {}), ...(unseen ? { notSeen: unseen } : {}),
          ...(tracker ? { tracker } : {}), ...(ownerReads ? { bridge: BRIDGE_SILENT_OWNER } : {}) }, null, 1) };
      }
      case "list": {
        const rows = listCases(root, scope, f.has("--closed"));
        return { exitCode: 0, stdout: owned(rows.map(row).join("\n") || "Открытых дел нет.") };
      }
      case "find": {
        const rows = findCases(root, scope, f.pos.join(" "));
        return { exitCode: 0, stdout: owned(rows.map(row).join("\n") || "Ничего не найдено.") };
      }
      case "check": {
        const connected = await trackerConnected(bb, installation, ctx, chatCtx, all || chatCtx.kind === "owner" || coordinator(ctx.threadId ?? ""));
        const received = await receivedHere();
        if (!chatCtx.silent) for (const r of listCases(root, scope)) await settleHandover(root, r.id, ctx, sendBridge);
        const problems = checkCases(root, scope, await liveSchedules(bb.sdk, ctx.projectId), new Date(),
          (places: string[]) => trackerHint(root, places, connected), id => Boolean(received(id)),
          c => received(c.id) ? null : notSeenHere(c));
        return { exitCode: 0, stdout: owned(problems.join("\n") || "У каждого открытого дела есть следующий шаг.") };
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

export const TRACE_USAGE = "bb personal-assistant trace add --what … [--case <id>] [--space <task link>] [--kind tracker [--tracker <service>]] [--topic …] [--by …] [--message N] [--done]\n"
  + "  | find [words | <task key or link>] [--case <id>] [--space <task link>] [--from YYYY-MM-DD]\n"
  + "add links the result to its case by itself (the asking message's link, the task) or names the cases to choose from; "
  + "with no case it keeps the task key of its text as a note for the owner's search. find shows what this place may see; "
  + "nothing found is not «no».";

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
  const f = flags(rest);
  const terminal = !ctx.threadId;
  // One wait for the bridge for the whole command (BRIDGE_WAIT_MS): the conversation's lookup and every membership check
  // share it; what is late counts as «the bridge did not answer» — nothing is linked on it.
  const until = bridgeDeadline();
  const chatCtx: ChatContext = terminal ? { key: "terminal", defaultDeliver: null, kind: "other" } : await chatContextOf(bb.sdk, ctx.threadId!, until);
  const viewer = viewerOf(installation, chatCtx, terminal || coordinator(ctx.threadId ?? ""));
  // The bridge did not answer in time in the configured coordinator thread: it reads as the owner, writes nothing.
  const ownerSilent = Boolean(chatCtx.silent && !terminal && coordinator(ctx.threadId!));
  try {
    switch (sub) {
      case "add": {
        // The coordinator thread with a silent bridge: a trace needs this conversation's place — nothing is written.
        if (ownerSilent) return { exitCode: 1, stderr: "Мост не ответил вовремя: место этого разговора не определено, след не записан. Повтори через минуту." };
        const what = f.one("--what")?.trim();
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
          ...(f.one("--by") ? { who: f.one("--by") } : {}), ...(message ? { message } : {}) });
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
        if (chatCtx.silent && !ownerSilent) return { exitCode: 0, stdout: "Мост не ответил вовремя: этот разговор не определён, следов отсюда не видно. "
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
