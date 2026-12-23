import type { BbPluginApi } from "@bb/plugin-sdk";
import { z } from "zod";
import type { Card } from "./cases";

/**
 * Clean-up is a part of `case close`: the schedules recorded in the card are deleted and the status thread recorded
 * there is archived by the command itself, so it also works in a turn no person started (the outcome of a subthread).
 * Only what the card records, what belongs to this very conversation and what is named after the case («<case id>: …»)
 * is touched. The name matters: a card is written by the agent, and renaming a bound schedule is guarded — so a
 * schedule of another purpose cannot be put into a card to be deleted by closing it. Within these limits closing a case
 * does more than the guard lets the agent do by hand in the same turn: whoever may have the case closed ends it whole.
 */
export interface Cleanup {
  schedules: string[];              // deleted now
  absent: string[];                 // no such schedule in any project of this BB, the personal one included
  spent: string[];                  // one-off schedules that have run: BB only switches them off, nothing to delete
  thread: boolean;                  // the status thread is archived (now or before)
  left: { what: string; why: string }[];
  names: Record<string, string>;    // what the removed things were called, for the card
}

const turnAuthor = z.object({ by: z.number(), role: z.enum(["owner", "access", "member"]) }).passthrough().nullable();
/** Whose message this turn answers: one person, nobody the bridge can name, or the bridge did not say. */
export type Closer = { by: number; owner: boolean } | "nobody" | "unknown";

export async function closerOf(sdk: BbPluginApi["sdk"], threadId: string): Promise<Closer> {
  try {
    const a = await timed(sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "turnAuthor", input: { threadId }, outputSchema: turnAuthor }));
    return a ? { by: a.by, owner: a.role === "owner" } : "nobody";
  } catch { return "unknown"; }
}

/**
 * Closing a case removes its schedules, so a participant may have closed only a case they gave themselves; the owner —
 * any. A turn of no person (the outcome of a subthread, a schedule) is the agent finishing its own work.
 */
export function closingRefusal(card: Card, closer: Closer): string | null {
  if (closer === "nobody") return null;
  if (closer === "unknown") return card.chatKind === "group" || card.chatKind === "person"
    ? "Мост не ответил, кто просит закрыть дело: ничего не закрыто и не снято. Повтори команду через минуту." : null;
  if (closer.owner || card.byId === String(closer.by) || card.chat.startsWith(`tg:${closer.by}:`)) return null;
  return `Дело ${card.id} поручил ${card.by || "другой человек"}, а сейчас просит не он: закрыть его может поручивший или владелец. `
    + `Ничего не закрыто и не снято. Работа сделана — запиши итог: case set ${card.id} --state done_unverified --note "<итог>"; закроешь в ходе проверки по расписанию или по слову поручившего.`;
}

/** The closer in words, for the card's journal. */
export function closerWords(card: Card, closer: Closer): string {
  if (closer === "nobody") return "без просьбы человека: итог подтреда, расписание или ход нескольких людей";
  if (closer === "unknown") return "кто просил, мост не сообщил";
  if (closer.owner) return "просил владелец";
  return `просил ${card.by || `участник ${closer.by}`}`;   // only the one who gave the case gets this far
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
const words = (e: unknown) => (e instanceof Error ? e.message : String(e)).replace(/\s+/g, " ").slice(0, 160);
const absent = (e: unknown) => /not[ _-]?found|\b404\b/i.test(words(e));
const named = (name: string | null | undefined, id: string) => String(name ?? "").replace(/^\P{L}+/u, "").startsWith(`${id}:`);

async function timed<T>(call: Promise<T>): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, no) => { timer = setTimeout(() => no(new Error("BB не ответил вовремя")), CALL_MS); });
  return Promise.race([call, late]).finally(() => clearTimeout(timer));
}

/** Every schedule of this BB: one may be stored in another project than the conversation's present one, or in the
 * personal project, which BB lists only when asked. */
async function allSchedules(sdk: BbPluginApi["sdk"]): Promise<Map<string, Automation>> {
  const projects = await sdk.projects.list({ includePersonal: true }) as { id: string }[];
  const lists = await Promise.all(projects.map(async p => (await sdk.plugins.callRpc({
    pluginId: "automations", method: "automations_list", input: { projectId: p.id }, outputSchema: automations,
  })).map(a => ({ ...a, projectId: a.projectId ?? p.id }))));
  return new Map(lists.flat().map(a => [a.id, a]));
}

export async function cleanUpCase(
  sdk: BbPluginApi["sdk"], card: Card, callerThread: string | undefined,
  conversationOf: (threadId: string) => Promise<string | null>, workThreads: ReadonlySet<string>,
): Promise<Cleanup> {
  const out: Cleanup = { schedules: [], absent: [], spent: [], thread: false, left: [], names: {} };
  const ours = async (threadId: string | null | undefined) =>
    Boolean(threadId) && await conversationOf(threadId!).catch(() => null) === card.chat;

  if (card.schedules.length) {
    let live: Map<string, Automation> | null = null;
    try { live = await timed(allSchedules(sdk)); } catch (e) {
      for (const id of card.schedules) out.left.push({ what: id, why: `список расписаний не получен: ${words(e)}` });
    }
    if (live) for (const id of card.schedules) {
      const a = live.get(id);
      if (!a) { out.absent.push(id); continue; }
      out.names[id] = a.name;
      // Only a one-off one whose time has passed: a paused schedule has no next run either, and can be switched on again.
      if (a.trigger?.triggerType === "once" && a.enabled === false && !a.nextRunAt && (a.trigger.runAt ?? Infinity) <= Date.now()) { out.spent.push(id); continue; }
      // A conversation moved to a new thread keeps its schedules on it, while their creator is a thread no longer its own.
      if (!await ours(a.createdByThreadId) && !await ours(a.execution?.targetThreadId)) { out.left.push({ what: id, why: "создано не этим разговором" }); continue; }
      if (!named(a.name, card.id)) { out.left.push({ what: id, why: `имя не начинается с «${card.id}:»` }); continue; }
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
      out.names[id] = t.title ?? "";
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
