import type { BbPluginApi } from "@get-bb/plugin-sdk";
import { z } from "zod";
import { allSchedules, timed } from "./case-cleanup";

/**
 * A scheduled program works for the conversation that made its schedule, by the rights of that conversation at this very run
 * (the browser asks here before it opens a page). Everything is read from BB and the bridge: the program names only its schedule and run.
 */
export interface Asks {
  schedule(id: string): Promise<{ projectId: string; createdByThreadId?: string | null; execution?: { mode?: string } | null } | undefined>;
  runs(id: string, projectId: string): Promise<{ id: string; status: string }[]>;
  kind(thread: string): Promise<"owner" | "guest" | null>;
  tools(thread: string): Promise<boolean>;
  rights(id: string, thread: string): Promise<{ ok: boolean; reason?: string; author?: string }>;
}

const AGAIN = "Make the schedule again from the conversation it works for: a person with access asks there, and the agent creates it.";
export const REFUSED = {
  usage: "Usage: bb personal-assistant program-conversation --automation <id> --run <id>",
  not_running: "The browser is given only to a program BB is running on a schedule right now; this run is not one.",
  author_unknown: `It is not recorded who made this program's schedule, so there is no one whose rights it could use. ${AGAIN}`,
  gone: `The conversation that made this program's schedule is not there any more, or is no chat of a person or a group. ${AGAIN}`,
  no_access: "Whoever made this program's schedule has no working tools in that conversation now. The owner gives the access back, or the "
    + "schedule is made again by a person who has it.",
  unanswered: "Whose program this is and what it may do cannot be told now, so the browser is not opened. The next run asks again; if this "
    + "repeats, check that the Telegram bridge is running and is not older than the platform needs.",
} as const;

const ID = /^[A-Za-z0-9_-]{1,140}$/;

export async function programConversation(argv: string[], ask: Asks): Promise<{ exitCode: number; stdout?: string; stderr?: string }> {
  const no = (why: keyof typeof REFUSED, code = 1) => ({ exitCode: code, stderr: `${why}: ${REFUSED[why]}` });
  const [a, automation, r, run] = argv;
  if (argv.length !== 4 || a !== "--automation" || r !== "--run" || !ID.test(automation) || !ID.test(run)) return no("usage", 2);
  try {
    const schedule = await ask.schedule(automation);
    if (schedule?.execution?.mode !== "script") return no("not_running");
    const now = (await ask.runs(automation, schedule.projectId)).find(one => one.id === run);
    if (now?.status !== "running") return no("not_running");
    const thread = schedule.createdByThreadId;
    if (!thread) return no("author_unknown");
    const kind = await ask.kind(thread);
    if (!kind) return no("gone");
    if (kind === "guest" && !await ask.tools(thread)) return no("no_access");
    const right = await ask.rights(automation, thread);
    if (!right.ok) return no(right.reason === "author_unknown" || right.reason === "no_access" ? right.reason
      : right.reason === "unknown_conversation" ? "gone" : "unanswered");
    // Made in the owner's conversation for another person: that person's rights, not the owner's.
    const owners = kind === "owner" && (right.author === "none" || right.author === "owner");
    return { exitCode: 0, stdout: `${JSON.stringify({ thread, kind: owners ? "owner" : "guest" })}\n` };
  } catch { return no("unanswered"); }
}

const runsOut = z.object({ runs: z.array(z.object({ id: z.string(), status: z.string() }).passthrough()) }).passthrough();
const rightsOut = z.object({ ok: z.boolean(), reason: z.string().optional(), author: z.string().optional() }).passthrough();

export function asksOf(bb: BbPluginApi, o: Pick<Asks, "kind" | "tools">): Asks {
  const call = <T>(pluginId: string, method: string, input: object, outputSchema: z.ZodType<T>) =>
    timed(bb.sdk.plugins.callRpc({ pluginId, method, input, outputSchema })) as Promise<T>;
  return {
    ...o,
    schedule: async id => (await timed(allSchedules(bb.sdk))).get(id) as Awaited<ReturnType<Asks["schedule"]>>,
    runs: async (automationId, projectId) => (await call("automations", "automations_runs", { projectId, automationId, limit: 5 }, runsOut)).runs,
    rights: (automationId, threadId) => call("telegram-projects", "scheduleRights", { automationId, threadId }, rightsOut),
  };
}
