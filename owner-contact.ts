import type { BbPluginApi } from "@get-bb/plugin-sdk";
import { z } from "zod";

/**
 * How any thread of the assistant's BB reaches the owner in Telegram: through the conversation of the
 * personal assistant that is active right now (the bridge's private chat, topic 0).
 *
 * BB asks for the instruction synchronously at thread start, so the thread ID is kept in memory only:
 * read from the bridge at load and refreshed in the background; nothing is written to disk. If a `tell`
 * misses after a switch of the pair, `bb personal-assistant owner-thread` asks the bridge at that moment.
 */
const bridgeStatus = z.object({
  chatBindings: z.array(z.object({ topicId: z.number().optional(), threadId: z.string().nullish() }).passthrough()),
}).passthrough();

/** `subscriptions`: «Мой Telegram» is connected here, so the assistant can subscribe a thread to an answer (С29). */
export function ownerContactText(threadId: string, subscriptions = true): string {
  return [
    "Как связаться с владельцем: нужно сообщить ему что-то или спросить его в Telegram — передай это действующему",
    `разговору личного помощника: \`bb thread tell ${threadId}\`. Первая строка — «Владельцу в Telegram от <проект и`,
    "тред>», один вопрос на сообщение. Ответ придёт в твой тред. Если tell не прошёл, свежий адрес даёт",
    "`bb personal-assistant owner-thread`.",
    "У помощника — личный Telegram владельца: он отправляет людям сообщения от имени владельца, даёт стиль чата и правила",
    subscriptions
      ? "владельца для таких сообщений, проверяет черновик и подписывает тред на ответ человека (одно уведомление, когда человек дописал, без частых проверок)."
      : "владельца для таких сообщений и проверяет черновик; об ответе человека он сообщит в твой тред.",
    subscriptions
      ? "Готовишь сообщение человеку или ждёшь его ответа — навык people-messages: черновик пишешь"
      : "Готовишь сообщение человеку — навык people-messages: черновик пишешь",
    "сам после карточки стиля, правишь по замечаниям помощника, вопрос не меняешь.",
  ].join(" ");
}

/** The active assistant conversation, or null: not an assistant installation, no bridge, no private chat. */
export async function readOwnerThread(sdk: BbPluginApi["sdk"]): Promise<string | null> {
  try {
    const settings = await sdk.plugins.getSettings({ pluginId: "telegram-projects" }) as { values?: Record<string, unknown> };
    if ((settings.values?.installKind ?? "assistant") !== "assistant") return null;
    const status = await sdk.plugins.callRpc({ pluginId: "telegram-projects", method: "status", input: null, outputSchema: bridgeStatus });
    return status.chatBindings.find(b => b.topicId === 0 && b.threadId)?.threadId ?? null;
  } catch {
    return null; // the bridge is disabled, removed or not ready: no instruction
  }
}

export function ownerContact(bb: BbPluginApi, enabled: () => boolean, everyMs = 60_000, subscriptions: () => boolean = () => true) {
  let current: string | null = null;
  let running: Promise<string | null> | null = null;
  // A reloaded plugin's old handle throws on `bb.sdk` synchronously: read it inside the promise, never outside.
  const refresh = () => running ??= Promise.resolve().then(() => readOwnerThread(bb.sdk))
    .then(id => (current = enabled() ? id : null))
    .catch(() => current)
    .finally(() => { running = null; });
  // The plugin's own background service: BB stops it when the plugin is reloaded, disabled or removed
  // (a bare timer outlived reloads and fired on a stale handle every minute).
  bb.background.service("owner-contact", {
    async start(signal: AbortSignal) {
      while (!signal.aborted) {
        await refresh();
        await new Promise<void>(resolve => {
          const timer = setTimeout(done, everyMs);
          function done() { clearTimeout(timer); signal.removeEventListener("abort", done); resolve(); }
          signal.addEventListener("abort", done, { once: true });
        });
      }
    },
  });
  return {
    refresh,
    /** The instruction for one thread at its start; the assistant's own conversation gets none. */
    instructions(threadId: string): string | null {
      void refresh();
      return enabled() && current && current !== threadId ? ownerContactText(current, subscriptions()) : null;
    },
  };
}
