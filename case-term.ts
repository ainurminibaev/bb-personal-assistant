import type { BbPluginApi } from "@bb/plugin-sdk";
import { z } from "zod";
import type { Card } from "./cases";
import { allSchedules, timed, words } from "./case-cleanup";

const runs = z.object({ runs: z.array(z.object({
  status: z.string(), trigger: z.string(), scheduledFor: z.number(), startedAt: z.number(), threadId: z.string().nullish(),
}).passthrough()) }).passthrough();

/** When the run of the case's last term began and when the next one is due (ms); `unknown` — BB did not say, in words. */
export interface Term { last: number | null; next: number | null; unknown?: string }

const MINUTE = 60_000;

/**
 * A result is delivered once per term of the case's schedule: a daily report is a new result every day, a turn repeated
 * after a break is not. The term is BB's own record of the run — never the agent's words, or it would be another
 * `--force`. It counts only for a repeating schedule run in the calling thread or, for a working subthread, in its
 * parent: the statuses of a long task run in a thread of their own and say nothing about its result. A run by hand and
 * a skipped one are not a term; neither is BB's quick repeat after a failure, which is due «now + 30 s» while a cron is
 * always due on a whole minute. The moment is the start of the run, not its due time: a run that waited for the previous
 * one to end is due before that one's result went out.
 */
export async function termOf(sdk: BbPluginApi["sdk"], card: Card, threadId: string | undefined): Promise<Term> {
  const out: Term = { last: null, next: null };
  if (!card.schedules.length || !threadId) return out;
  try {
    const threads = new Set([threadId, (await timed(sdk.threads.get({ threadId }))).parentThreadId]);
    const live = await timed(allSchedules(sdk));
    for (const id of card.schedules) {
      const a = live.get(id);
      if (a?.trigger?.triggerType !== "schedule") continue;   // deleted or one-off
      const got = await timed(sdk.plugins.callRpc({ pluginId: "automations", method: "automations_runs",
        input: { projectId: a.projectId, automationId: id }, outputSchema: runs }));
      const terms = got.runs.filter(r => threads.has(r.threadId ?? a.execution?.targetThreadId ?? "") && r.trigger === "schedule"
        && r.status !== "skipped" && r.scheduledFor % MINUTE === 0);
      if (!terms.length) continue;
      out.last = Math.max(out.last ?? 0, ...terms.map(r => r.startedAt));
      if (a.enabled !== false && a.nextRunAt) out.next = Math.min(out.next ?? Infinity, a.nextRunAt);
    }
  } catch (e) { return { ...out, unknown: words(e) }; }
  return out;
}
