import type { BbPluginApi } from "@bb/plugin-sdk";
import { z } from "zod";
import type { Card } from "./cases";
import { allSchedules, timed, words } from "./case-cleanup";

const runs = z.object({ runs: z.array(z.object({
  status: z.string(), trigger: z.string(), scheduledFor: z.number(),
}).passthrough()) }).passthrough();

/** When the case's schedules last came due and come due next (ms); `unknown` — BB did not say, in words. */
export interface Term { last: number | null; next: number | null; unknown?: string }

/**
 * A result is delivered once per term of the case's schedule: a daily report is a new result every day, a turn repeated
 * after a break is not. The term is BB's own record of the run — never the agent's words, or it would be another
 * `--force`. A run started by hand and a skipped one are not a term. A run in progress counts as soon as BB started it.
 */
export async function termOf(sdk: BbPluginApi["sdk"], card: Card): Promise<Term> {
  const out: Term = { last: null, next: null };
  if (!card.schedules.length) return out;
  try {
    const live = await timed(allSchedules(sdk));
    for (const id of card.schedules) {
      const a = live.get(id);
      if (!a) continue;   // deleted: no new term can come from it
      if (a.enabled !== false && a.nextRunAt) out.next = Math.min(out.next ?? Infinity, a.nextRunAt);
      const got = await timed(sdk.plugins.callRpc({ pluginId: "automations", method: "automations_runs",
        input: { projectId: a.projectId, automationId: id }, outputSchema: runs }));
      for (const r of got.runs) if (r.trigger === "schedule" && r.status !== "skipped") out.last = Math.max(out.last ?? 0, r.scheduledFor);
    }
  } catch (e) { return { ...out, unknown: words(e) }; }
  return out;
}
