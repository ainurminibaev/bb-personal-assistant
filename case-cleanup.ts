import type { BbPluginApi } from "@bb/plugin-sdk";
import { z } from "zod";
import type { Card } from "./cases";
import { isDailyAsk } from "./daily-ask";

/**
 * Clean-up is a part of `case close`: the schedules recorded in the card are deleted and the status thread recorded
 * there is archived by the command itself, so it also works in a turn no person started (the outcome of a subthread).
 * Only what the card records, what belongs to this very conversation and what is named after the case («<case id>: …»)
 * is touched. The name matters: a card is written by the agent, and renaming a bound schedule is guarded — so a
 * schedule of another purpose cannot be put into a card to be deleted by closing it. Within these limits closing a case
 * does more than the guard lets the agent do by hand in the same turn: whoever may have the case closed ends it whole.
 * A schedule another open case also records is not deleted but let go; a closed case remembers it in «handed», and the
 * last open case that shares it removes it by that record.
 */
export interface Cleanup {
  schedules: string[];              // deleted now
  absent: string[];                 // no such schedule in any project of this BB, the personal one included
  spent: string[];                  // one-off schedules that have run: BB only switches them off, nothing to delete
  thread: boolean;                  // the status thread is archived (now or before)
  kept: { what: string; by: string }[];   // another open case needs it: this case only lets it go; by — in words
  left: { what: string; why: string }[];
  names: Record<string, string>;    // what the removed things were called, for the card
}

const turnPeople = z.object({ conversation: z.boolean(), people: z.array(z.number()), owner: z.boolean(), asked: z.array(z.number()).nullish() }).passthrough().nullable();
/** Whose words are in this turn: people (none — the agent's own work), a subthread, or the bridge did not say. */
export type Closer = { people: number[]; owner: boolean } | "subthread" | "unknown";

export async function closerOf(sdk: BbPluginApi["sdk"], threadId: string): Promise<Closer> {
  try {
    const a = await timed(sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "turnPeople", input: { threadId }, outputSchema: turnPeople }));
    return !a ? "unknown" : a.conversation ? { people: a.people, owner: a.owner } : "subthread";
  } catch { return "unknown"; }
}

/** Everybody at whose request the turn goes, for what it writes to be done with their rights; undefined — not all are known. */
export async function writersOf(sdk: BbPluginApi["sdk"], threadId: string | undefined): Promise<number[] | undefined> {
  if (!threadId) return undefined;
  try {
    const a = await timed(sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "turnPeople", input: { threadId }, outputSchema: turnPeople }));
    // Nobody's words is not «nobody»: a schedule's turn goes at the request of whoever set it. `asked` names them all,
    // for a subthread by its parent; null — not all are known, whoever wrote besides. A bridge without it tells only the words.
    if (a?.conversation && !a.people.length && a.asked === null) { const owner = await reviewedFor(sdk, threadId); return owner ? [owner] : undefined; }
    if (!a || a.asked === null || a.asked === undefined && !a.conversation) return undefined;
    const all = [...new Set([...a.people, ...a.asked ?? []])];
    return all.length ? all : undefined;
  } catch { return undefined; }
}

const BRIDGE_NOTE = "[bb-telegram-promise-note]";
const where = z.object({ chatId: z.number(), kind: z.string().optional() }).passthrough().nullable();
interface Row { type: string; seq: number; scope?: { kind?: string; turnId?: string };
  data?: { requestId?: string; clientRequestId?: string; originPluginId?: string | null; senderThreadId?: string | null; retryOfRequestId?: string | null; input?: { type?: string; text?: string; visibility?: string }[] } }

/**
 * The owner, when this very turn is the daily review and nothing else: the installation starts it with its own message, so the
 * bridge names nobody. It goes in the owner's conversation, with the owner's rights; this only records whose turn wrote.
 * For writersOf alone. To be removed once the bridge names who the review goes for.
 */
async function reviewedFor(sdk: BbPluginApi["sdk"], threadId: string): Promise<number | undefined> {
  const list = (o: object) => timed((sdk.threads.events as unknown as { list(a: object): Promise<Row[]> }).list({ threadId, ...o }));
  const turn = async () => {
    const [last, before] = await list({ order: "desc", limit: "2", types: ["turn/started", "turn/completed"] });
    return last?.type === "turn/started" && last.scope?.turnId ? { id: last.scope.turnId, after: before?.type === "turn/completed" ? before.seq : undefined } : undefined;
  };
  const bridge = { pluginId: "telegram-projects", input: { threadId } };
  const now = await turn();
  if (!now) return undefined;
  const place = await timed(sdk.plugins.callRpc({ ...bridge, method: "conversationOf", outputSchema: where })), a = await timed(sdk.plugins.callRpc({ ...bridge, method: "turnPeople", outputSchema: turnPeople }));
  if (place?.kind !== "owner" || !Number.isSafeInteger(place.chatId) || place.chatId <= 0 || !a?.conversation || a.people.length || a.asked !== null) return undefined;
  const taken = await list({ order: "asc", limit: "100", types: ["turn/input/accepted"], ...(now.after !== undefined && { afterSeq: String(now.after) }) });
  const ids = taken.filter(e => e.scope?.turnId === now.id).map(e => e.data?.clientRequestId);
  if (taken.length >= 100 || !ids.length || ids.some(id => !id)) return undefined;
  const asked = await list({ order: "desc", limit: "50", types: ["client/turn/requested"] });
  const kind = (id?: string) => {
    const d = asked.find(e => e.data?.requestId === id)?.data, part = d?.input?.[0];
    if (!d || d.senderThreadId || d.retryOfRequestId || d.input!.length !== 1 || part?.type !== "text") return undefined;
    if (d.originPluginId === "personal-assistant") return isDailyAsk(part.text) ? "review" : undefined;
    // The bridge adds its own note, seen by the agent only, to the turns of the owner's conversation: nobody's words.
    return d.originPluginId === "telegram-projects" && part.visibility === "agent-only" && part.text?.startsWith(BRIDGE_NOTE) ? "note" : undefined;
  };
  const kinds = ids.map(kind);
  return kinds.every(Boolean) && kinds.includes("review") && (await turn())?.id === now.id ? place.chatId : undefined;
}

/** The person among the turn's people who gave the case: by the recorded id, or by being this private chat's person. */
const giver = (card: Card, people: number[]) =>
  people.find(id => card.byId === String(id)) ?? people.find(id => card.chat.startsWith(`tg:${id}:`));

/** The name in a card is the agent's words, the id is Telegram's: both are shown, neither is passed off as the other. */
const inCard = (card: Card) => `${card.byId}${card.by ? ` (в карточке: ${card.by})` : ""}`;
const INSTEAD = (card: Card) => `Работа сделана и проверена — запиши итог: case set ${card.id} --state done_unverified --note "<итог>"; закроет поручивший или владелец своим сообщением. `
  + "Просят отменить или прекратить — спроси поручившего или владельца.";

/** The case's subthread may close it, so one recorded at another person's request may not, nor may it replace the recorded one. */
export async function recordingOfThread(sdk: BbPluginApi["sdk"], card: Card, thread: string | undefined, callerId: string | undefined): Promise<{ refusal?: string; by?: "other" }> {
  if (!thread || !callerId || (thread === card.thread && card.threadBy !== "other")) return {};
  const closer = await closerOf(sdk, callerId);
  if (!closingRefusal(card, closer, callerId)) return {};
  // A case opened by its schedule names the conversation itself: no working subthread yet.
  const none = !card.thread || (card.thread === callerId && closer !== "subthread");
  if (none || thread === card.thread) return { by: "other" };
  return { refusal: `В деле ${card.id} уже записан рабочий подтред ${card.thread}. Заменить его можно по просьбе того, кто поручил дело, или владельца; сейчас просит не он, или узнать это не удалось. Ничего не изменено.` };
}

/**
 * Closing a case removes its schedules, so a participant may have closed only a case they gave themselves; the owner —
 * any. A turn with no person's words (a subthread's outcome, a schedule) is the agent finishing its own work, and so is
 * the case's own working subthread. Only a chat with other people in it is asked about: the owner's chat and a plain
 * thread have none.
 */
export function closingRefusal(card: Card, closer: Closer, threadId: string): string | null {
  if (!card.chat.startsWith("tg:") || card.chatKind === "owner") return null;
  const nothing = "Ничего не закрыто и не снято.";
  if (closer === "unknown") return `Не удалось узнать у моста, кто просит закрыть дело. ${nothing} Повтори команду через минуту; ответит так же — пусть о закрытии напишет поручивший или владелец.`;
  if (closer === "subthread") return card.thread === threadId && card.threadBy !== "other" ? null
    : card.thread === threadId ? `Этот подтред записан в дело ${card.id} по просьбе не того, кто его поручил: закрыть дело он не может. ${nothing} ${INSTEAD(card)}`
    : `Закрыть дело ${card.id} может его рабочий подтред${card.thread ? ` ${card.thread}` : ""} или сам разговор. ${nothing}`;
  if (!closer.people.length || closer.owner || giver(card, closer.people) !== undefined) return null;
  return (card.byId ? `Дело ${card.id} поручил участник ${inCard(card)}, а сейчас просит не он: закрыть его может поручивший или владелец.`
    : `В деле ${card.id} не записано, кто его поручил: по просьбе участника закрыть его может только владелец.`)
    + ` ${nothing} ${INSTEAD(card)}`;
}

/**
 * «No answer yet» is not a result. While the card says somebody or some date is waited for, a turn with no person's request
 * seen in it (a check, the working subthread) does not close the case: the wait is ended by a word of its own, with what came of it.
 */
export function waitingRefusal(card: Card, closer: Closer): string | null {
  if (!card.waiting || card.state === "closed" || (typeof closer === "object" && closer.people.length)) return null;
  const { who, back } = card.waiting, what = [who, back && `до ${back}`].filter(Boolean).join(", ");
  return `В деле ${card.id} ещё стоит ожидание${what ? ` (${what})` : ""}, а просьбы человека закрыть его в этом ходе не видно. Ничего не закрыто и не снято. `
    + `Рабочего итога нет — ответа ещё нет или сообщить пока нечего — дело остаётся открытым и ждёт молча: запиши номер сообщения, которое об этом уже ушло поручившему: case set ${card.id} --raised <номер>. `
    + `«Закрой» в задании проверки — твои слова, а не просьба человека. `
    + `Итог есть, поручивший сказал «хватит» или вопрос потерял смысл — case set ${card.id} --no-waiting --note "<что вышло или почему>", потом закрой.`;
}

/** The closer in words, for the card's journal. */
export function closerWords(card: Card, closer: Closer): string {
  if (closer === "subthread") return "закрыл рабочий подтред";
  if (closer === "unknown" || !closer.people.length) return "без просьбы в Telegram";
  const id = giver(card, closer.people), who = closer.owner ? "владелец" : `поручивший, участник ${card.byId === String(id) ? inCard(card) : id}`;
  // Which of several people asked cannot be known: all of them are named.
  return closer.people.length === 1 ? `просил ${who}` : `в ходе писали участники ${closer.people.join(", ")}; среди них ${who}`;
}

const automations = z.array(z.object({
  id: z.string(), projectId: z.string().optional(), name: z.string().default(""), createdByThreadId: z.string().nullish(),
  enabled: z.boolean().optional(), nextRunAt: z.number().nullish(),
  trigger: z.object({ triggerType: z.string(), runAt: z.number().nullish() }).passthrough().nullish(),
  execution: z.object({ targetThreadId: z.string().nullish() }).passthrough().nullish(),
}).passthrough());
type Automation = z.infer<typeof automations>[number] & { projectId: string };
type StatusThread = { title?: string | null; parentThreadId?: string | null; archivedAt?: unknown };

const CALL_MS = 10_000;
export const words = (e: unknown) => (e instanceof Error ? e.message : String(e)).replace(/\s+/g, " ").slice(0, 160);
const absent = (e: unknown) => /not[ _-]?found|\b404\b/i.test(words(e));
const named = (name: string | null | undefined, id: string) => String(name ?? "").replace(/^\P{L}+/u, "").startsWith(`${id}:`);

export class LateAnswer extends Error {}
export async function timed<T>(call: Promise<T>): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, no) => { timer = setTimeout(() => no(new LateAnswer("BB не ответил вовремя")), CALL_MS); });
  return Promise.race([call, late]).finally(() => clearTimeout(timer));
}

/** Every schedule of this BB: one may be stored in another project than the conversation's present one, or in the
 * personal project, which BB lists only when asked. */
export async function allSchedules(sdk: BbPluginApi["sdk"]): Promise<Map<string, Automation>> {
  const projects = await sdk.projects.list({ includePersonal: true }) as { id: string }[];
  const lists = await Promise.all(projects.map(async p => (await sdk.plugins.callRpc({
    pluginId: "automations", method: "automations_list", input: { projectId: p.id }, outputSchema: automations,
  })).map(a => ({ ...a, projectId: a.projectId ?? p.id }))));
  return new Map(lists.flat().map(a => [a.id, a]));
}

export async function cleanUpCase(
  sdk: BbPluginApi["sdk"], card: Card, callerThread: string | undefined,
  conversationOf: (threadId: string) => Promise<string | null>, workThreads: ReadonlySet<string>,
  cardOf: (id: string) => Card | null, holder: (schedule: string) => { id: string; chat: string } | null,   // an open case that records it, as of now
): Promise<Cleanup> {
  const out: Cleanup = { schedules: [], absent: [], spent: [], thread: false, kept: [], left: [], names: {} };
  const ours = async (threadId: string | null | undefined, chat = card.chat) =>
    Boolean(threadId) && await conversationOf(threadId!).catch(() => null) === chat;

  const recorded = [...new Set([...card.schedules, ...card.handed ?? []])];
  // A chat does not learn which cases another one has.
  const keptFor = (id: string): boolean => {
    const needs = holder(id);
    if (needs) out.kept.push({ what: id, by: needs.chat === card.chat ? `открытому делу ${needs.id}` : "другому открытому делу" });
    return Boolean(needs);
  };
  if (recorded.length) {
    let live: Map<string, Automation> | null = null;
    try { live = await timed(allSchedules(sdk)); } catch (e) {
      // What another case needs is not for the agent to delete by hand either.
      for (const id of recorded) if (!keptFor(id)) out.left.push({ what: id, why: `список расписаний не получен: ${words(e)}` });
    }
    if (live) for (const id of recorded) {
      const a = live.get(id);
      if (!a) { out.absent.push(id); continue; }
      const first = named(a.name, card.id) ? null : cardOf(/^\P{L}*(c-\d{8}-[a-z0-9-]+):/u.exec(a.name ?? "")?.[1] ?? "");
      // The name goes into the journal, which this chat reads: only one known to be of this chat, by the case it begins with.
      if (named(a.name, card.id) || first?.chat === card.chat) out.names[id] = a.name;
      // Only a one-off one whose time has passed: a paused schedule has no next run either, and can be switched on again.
      if (a.trigger?.triggerType === "once" && a.enabled === false && !a.nextRunAt && (a.trigger.runAt ?? Infinity) <= Date.now()) { out.spent.push(id); continue; }
      // Named after this case, or after a closed one that left it to the cases sharing it: then it is that one's chat.
      const owner = named(a.name, card.id) ? card : first?.state === "closed" && [...first.handed ?? [], ...first.schedules].includes(id) ? first : null;
      const chat = owner?.chat;
      // A conversation moved to a new thread keeps its schedules on it, while their creator is a thread no longer its own.
      const here = await ours(a.createdByThreadId, chat) || await ours(a.execution?.targetThreadId, chat);
      // Asked after the last wait, right before the removal: a case may have recorded it meanwhile.
      if (keptFor(id)) continue;
      if (!here) { out.left.push({ what: id, why: "создано не этим разговором" }); continue; }
      if (!owner) { out.left.push({ what: id, why: `имя не начинается с «${card.id}:»` }); continue; }
      try {
        await timed(sdk.plugins.callRpc({ pluginId: "automations", method: "automations_delete",
          input: { projectId: a.projectId, automationId: id }, outputSchema: z.object({ ok: z.literal(true) }).passthrough() }));
        out.schedules.push(id);
      } catch (e) {
        if (absent(e)) out.absent.push(id);
        else out.left.push({ what: id, why: words(e) });
      }
    }
  }

  const id = card.statusThread;
  if (id) {
    try {
      const t = await timed(sdk.threads.get({ threadId: id })) as unknown as StatusThread;
      if (named(t.title, card.id)) out.names[id] = t.title!;
      if (t.archivedAt) out.thread = true;
      else if (!t.parentThreadId || !await ours(id)) out.left.push({ what: id, why: "тред заведён не этим разговором" });
      else if (!named(t.title, card.id)) out.left.push({ what: id, why: `название не начинается с «${card.id}:»` });
      else if (workThreads.has(id)) out.left.push({ what: id, why: "это рабочий подтред дела, а не тред статуса" });
      // Archiving the thread this very command runs in would cut its own turn.
      else if (id === callerThread) out.left.push({ what: id, why: "команда запущена в нём самом: повтори закрытие из разговора" });
      // BB archives the children along with a thread: a status thread has none.
      else if ((await timed(sdk.threads.list({ parentThreadId: id, archived: false, includeHidden: true, limit: 1 }))).length)
        out.left.push({ what: id, why: "у треда есть свои подтреды: это не тред статуса" });
      else { await timed(sdk.threads.archive({ threadId: id })); out.thread = true; }
    } catch (e) {
      if (absent(e)) out.thread = true;
      else out.left.push({ what: id, why: words(e) });
    }
  }
  return out;
}
