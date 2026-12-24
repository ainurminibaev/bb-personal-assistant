import type { BbPluginApi } from "@bb/plugin-sdk";
import { z } from "zod";
import { runBridge, viewerOf, within, LATE, type ChatContext } from "./case-command";
import type { Viewer } from "./traces";

/**
 * What a conversation may read of the agent's other conversations (С122, С136). A group's right is the owner's one
 * choice in the bridge, «Доступ к данным в этом чате», not a second list here:
 *   internal — a work place, reads work results; insiders — the same while everyone writing in the turn has access (the
 *   bridge says so); chat or not chosen — no work results, markers of its own cases by employee.yml groups as before.
 * A private chat reads them when its person is of the organization. No answer of the bridge — no work results. For
 * `insiders` the bridge vouches only for a turn a person started in the chat's own thread: its subthreads and scheduled
 * runs get none. `bridge` null — the caller only writes: who writes in the turn is not asked.
 */
export async function placeViewer(sdk: BbPluginApi["sdk"], installation: string | undefined, chat: ChatContext,
  ctx: { threadId?: string; projectId?: string }, everything: boolean, until: number, bridge: BridgeAsk | null = runBridge): Promise<Viewer> {
  const base = viewerOf(installation, chat, everything);
  if (base.kind === "owner") return { ...base, outcomes: true };
  if (chat.silent) return base;
  if (base.kind === "person") return { ...base, outcomes: base.work };
  const id = /^tg:(-\d+):/.exec(chat.key)?.[1];
  if (base.kind !== "group" || !id) return base;
  const got = await within(() => sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "rightsGroup",
    input: { chatId: Number(id) } as never, outputSchema: groupRights }), until);
  const data = got && got !== LATE ? got.data : undefined;
  const open = data === "internal" || (data === "insiders" && Boolean(bridge && ctx.threadId)
    && await within(async () => (await bridge!(["telegram-projects", "check-data-access"], ctx, Math.max(1, until - Date.now()))).exitCode === 0, until) === true);
  return open ? { ...base, work: true, outcomes: true } : base;
}
type BridgeAsk = (args: string[], ctx: { threadId?: string; projectId?: string }, timeout?: number) => Promise<{ exitCode: number }>;
const groupRights = z.object({ data: z.enum(["internal", "insiders", "chat"]).optional().catch(undefined) }).passthrough().nullable();
