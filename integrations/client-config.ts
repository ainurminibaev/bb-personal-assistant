import { readFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";

const LEGACY_SOCKET = "/run/vallis-integrations/telegram.sock";
const CLIENT_DIR = "/etc/vallis-integrations-clients";

/** Host setup binds one root-owned, secret-free descriptor to the UID running BB. */
export function telegramClientConfig(uid = process.getuid?.(), directory = CLIENT_DIR): {
  socketPath: string; publicOrigin?: string;
} {
  if (uid !== undefined) {
    try {
      const config = JSON.parse(readFileSync(join(directory, `${uid}.json`), "utf8"));
      if (typeof config?.socketPath !== "string" || !isAbsolute(config.socketPath) || config.socketPath.includes("\0") ||
          typeof config.publicOrigin !== "string" || config.publicOrigin !== new URL(config.publicOrigin).origin ||
          !config.publicOrigin.startsWith("https://")) {
        throw new Error("Invalid My Telegram client configuration.");
      }
      return { socketPath: config.socketPath, publicOrigin: config.publicOrigin };
    } catch (error) {
      // A broken binding must not silently route requests to a different instance.
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }
  return { socketPath: process.env.VALLIS_TG_SOCKET || LEGACY_SOCKET };
}
