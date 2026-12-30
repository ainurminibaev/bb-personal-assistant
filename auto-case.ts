import type { BbPluginApi } from "@get-bb/plugin-sdk";
import { z } from "zod";
import { timed } from "./case-cleanup";
import { chatContextOf } from "./case-command";
import { cardOfRow, inList, openCase, readCard, readIndex, setCase } from "./cases";
import { taskRefs } from "./traces";
import { taskFormat } from "./tracker-access";

/**
 * A case opens without the agent's will (С65, coordinator 25.11). Once a minute the platform plugin looks at the
 * schedules created in the last day: one created by a Telegram conversation (or its subthread) that no case card holds
 * becomes a case — opened by the plugin, the schedule recorded in it, and the creating thread told the case's id.
 * A schedule named «<case id>: <step>» joins that case. Schedules not made from a Telegram chat (the installation's own:
 * cleanup, checks) stay as they are. Nothing runs a model.
 */
const automations = z.array(z.object({ id: z.string(), name: z.string().optional(), enabled: z.boolean().optional(),
  createdByThreadId: z.string().nullish(), createdAt: z.number().nullish(), nextRunAt: z.number().nullish(),
  trigger: z.object({ triggerType: z.string().optional(), runAt: z.number().nullish() }).passthrough().optional() }).passthrough());

const setBy = z.array(z.object({ automation: z.string(), by: z.number().nullish() }).passthrough()).nullable();
const SEEN = "auto-case:seen";
const DAY = 86_400_000;

const when = (t: number | null | undefined) => t
  ? new Date(t).toLocaleString("ru-RU", { timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) + " МСК"
  : "по расписанию";

export async function autoCases(bb: BbPluginApi, root: string | undefined, now = Date.now()): Promise<string[]> {
  if (!root) return [];
  const seen = new Set((await bb.storage.kv.get<string[]>(SEEN)) ?? []);
  const held = new Set(readIndex(root).flatMap(r => { try { return readCard(root, r.id).schedules; } catch { return []; } }));
  const opened: string[] = [];
  let terms: Promise<z.infer<typeof setBy>> | undefined;   // asked once a pass, only when a case is opened
  const projects = (await bb.sdk.projects.list({})) as { id: string }[];
  for (const p of projects) {
    const list = await bb.sdk.plugins.callRpc({ pluginId: "automations", method: "automations_list", input: { projectId: p.id },
      outputSchema: automations }).catch(() => []);
    for (const a of list) {
      if (seen.has(a.id) || a.enabled === false || !a.createdByThreadId || (a.createdAt ?? now) < now - DAY) continue;
      seen.add(a.id);
      if (held.has(a.id)) continue;
      const chatCtx = await chatContextOf(bb.sdk, a.createdByThreadId).catch(() => ({ key: "", defaultDeliver: null, kind: undefined, silent: true }));
      const chat = chatCtx.key;
      // The bridge did not answer: the schedule's chat is not known yet — look at it again next time.
      if (chatCtx.silent) { seen.delete(a.id); continue; }
      if (!chat.startsWith("tg:")) continue;   // not made from a Telegram chat: the installation's own schedule
      const named = /^(c-\d{8}-[a-z0-9-]+):/.exec(a.name ?? "")?.[1];
      let id: string;
      const card = named ? cardOfRow(root, { id: named }) : null;
      // The card of that case is lost: no new one is made up; the schedule is looked at again, the card may come back.
      if (named && !card && inList(root, named)) { seen.delete(a.id); continue; }
      if (named && card) {
        setCase(root, named, { scheduleAdd: [a.id], note: `расписание «${a.name}» привязано само`, quiet: true });
        id = named;
      } else {
        // Who gave it, by id: only the person of a private chat. A schedule does not say which message of a group it
        // answers, so in a group nobody is guessed («the last one who wrote» may be another topic, another person);
        // a result still finds the case by its task and the group's membership.
        const author = chatCtx.kind === "person" ? { name: "", id: /^tg:(\d+):/.exec(chat)?.[1] ?? "", message: "" } : null;
        // С181: its title is the schedule's name, so its writer is whoever set the schedule — as the bridge knows it, or nobody.
        const by = (await (terms ??= timed(bb.sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "scheduleTerms", input: null as never, outputSchema: setBy })).catch(() => null)))
          ?.find(t => t.automation === a.id)?.by;
        const card = openCase(root, { ...(by && { writers: [by] }), title: (a.name ?? "Поручение").replace(/^c-[^:]+:\s*/, "").slice(0, 120), chat, chatKind: chatCtx.kind,
          ...(author?.id ? { byId: author.id, ...(author.name ? { by: author.name } : {}), ...(author.message ? { message: author.message } : {}) } : {}),
          thread: a.createdByThreadId, schedule: a.id, next: `запуск ${when(a.nextRunAt ?? a.trigger?.runAt)}`, deliver: chatCtx.defaultDeliver,
          // The case knows its task: the keys and task addresses the schedule's name and prompt name.
          refs: taskRefs(`${a.name ?? ""}\n${typeof a.prompt === "string" ? a.prompt : ""}`, taskFormat(root)) });
        id = card.id;
      }
      opened.push(id);
      // Only into the turn that is running (it made the schedule), so the note can never become a message to a person. BB
      // starts a turn for a steer to an idle thread — a turn nobody asked for, whose words in the case would be nobody's too:
      // that thread learns the case from `case list --here`.
      const thread = await bb.sdk.threads.get({ threadId: a.createdByThreadId }).catch(() => null) as { status?: string } | null;
      if (thread?.status !== "active") continue;
      void bb.sdk.threads.send({ threadId: a.createdByThreadId, mode: "steer", input: [{ type: "text", visibility: "agent-only", mentions: [],
        text: `Расписание «${a.name ?? a.id}» привязано к делу ${id} (открыто само). Веди его: \`bb personal-assistant case show ${id}\`, `
          + `\`case set ${id} …\` при каждом событии, \`case close ${id} --result …\` когда итог доставлен. Это служебная пометка: людям о ней не пиши, отвечай им как собирался.` }] } as never)
        .catch(() => {});
    }
  }
  await bb.storage.kv.set(SEEN, [...seen].slice(-2000));
  return opened;
}
