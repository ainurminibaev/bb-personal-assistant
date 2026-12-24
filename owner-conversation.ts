import type { BbPluginApi } from "@get-bb/plugin-sdk";
import { z } from "zod";

/**
 * The owner's conversation with the assistant (С141): the thread that leads the owner's private chat right now.
 *
 * The bridge knows it: after /new in the owner's private chat the conversation moves to a new thread, while the
 * plugin's threadId setting keeps the old one (20.12 an employee's digest of commitments did not go out until the
 * setting was changed by hand). So the bridge is asked first (`ownerConversation`, bridge 0.9.106+); an older bridge,
 * an error or no answer — the setting, as before.
 *
 * BB asks for a thread's agent settings synchronously, so the last answer is kept in memory and refreshed in the
 * background when it is older than `ttlMs`; commands wait for a fresh one.
 */
export type OwnerPair = { projectId?: string; threadId?: string };
export type BridgeOwner = { threadId: string | null; projectId: string | null } | null;

const answer = z.object({ threadId: z.string().nullish(), projectId: z.string().nullish() }).passthrough();

/** The bridge's answer, or null: the bridge is older, off, removed, or the owner's private chat is not paired. */
/** A silent bridge must not hold a command: past `waitMs` the setting is used. */
export async function readOwnerConversation(sdk: BbPluginApi["sdk"], waitMs = 2_000): Promise<BridgeOwner> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const call = Promise.resolve().then(() => sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "ownerConversation", input: null, outputSchema: answer } as never)) as Promise<z.infer<typeof answer>>;
    const silent = new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), waitMs); });
    const r = await Promise.race([call, silent]);
    if (r === null) return null;
    return { threadId: r?.threadId || null, projectId: r?.projectId || null };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** The bridge's thread when it names one; otherwise the setting. A missing project in the answer — the setting's. */
export function ownerPair(bridge: BridgeOwner, setting: OwnerPair): OwnerPair {
  if (bridge?.threadId) return { threadId: bridge.threadId, projectId: bridge.projectId || setting.projectId || undefined };
  return { projectId: setting.projectId || undefined, threadId: setting.threadId || undefined };
}

export function ownerConversation(read: () => Promise<BridgeOwner>, setting: () => OwnerPair, ttlMs = 15_000, now = Date.now) {
  let bridge: BridgeOwner = null;
  let at = -Infinity;
  let running: Promise<OwnerPair> | null = null;
  const refresh = () => running ??= Promise.resolve().then(read)
    .then(b => { bridge = b; at = now(); return ownerPair(bridge, setting()); })
    .catch(() => { bridge = null; at = now(); return ownerPair(bridge, setting()); })
    .finally(() => { running = null; });
  const stale = () => now() - at > ttlMs;
  return {
    refresh,
    /** The last known pair at once; an old answer is refreshed in the background. */
    current(): OwnerPair {
      if (stale()) void refresh();
      return ownerPair(bridge, setting());
    },
    /** A pair no older than ttlMs: for commands, which may wait. */
    async fresh(): Promise<OwnerPair> {
      if (stale()) await refresh();
      return ownerPair(bridge, setting());
    },
  };
}

export function isOwner(pair: OwnerPair, project?: string, thread?: string): boolean {
  return Boolean(pair.projectId && pair.threadId && pair.projectId === project && pair.threadId === thread);
}

/** С44: whether the owner alone began this conversation's current turn. The bridge knows who wrote; no answer means no. */
export async function askedByOwner(sdk: { plugins: { callRpc: (call: never) => Promise<unknown> } }, threadId?: string): Promise<boolean> {
  if (!threadId) return false;
  const by = await sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "turnAuthor", input: { threadId },
    outputSchema: z.object({ role: z.string() }).nullable() } as never).catch(() => null) as { role?: string } | null;
  return by?.role === "owner";
}
