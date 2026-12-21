import { readFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";

const LEGACY_SOCKET = "/run/vallis-integrations/telegram.sock";
const CLIENT_DIR = "/etc/vallis-integrations-clients";

/** Tests point this at an empty folder, so a host with a real binding does not leak into them. */
function clientDirectory(): string {
  return process.env.VALLIS_TG_CLIENT_DIR || CLIENT_DIR;
}

/** Host setup binds one root-owned, secret-free descriptor to the UID running BB. */
export function telegramClientConfig(uid = process.getuid?.(), directory = clientDirectory()): {
  socketPath: string; publicOrigin?: string;
} {
  if (uid !== undefined) {
    try {
      const config = JSON.parse(readFileSync(join(directory, `${uid}.json`), "utf8"));
      // publicOrigin is null for an installation without a sign-in page (its session was moved in).
      const signIn = config?.publicOrigin !== null && config?.publicOrigin !== undefined;
      if (typeof config?.socketPath !== "string" || !isAbsolute(config.socketPath) || config.socketPath.includes("\0") ||
          (signIn && (typeof config.publicOrigin !== "string" || config.publicOrigin !== new URL(config.publicOrigin).origin ||
            !config.publicOrigin.startsWith("https://")))) {
        throw new Error("Invalid My Telegram client configuration.");
      }
      return signIn ? { socketPath: config.socketPath, publicOrigin: config.publicOrigin } : { socketPath: config.socketPath };
    } catch (error) {
      // A broken binding must not silently route requests to a different instance.
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }
  return { socketPath: process.env.VALLIS_TG_SOCKET || LEGACY_SOCKET };
}
