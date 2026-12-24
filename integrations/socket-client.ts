import { createConnection } from "node:net";
import { telegramClientConfig } from "./client-config.ts";
import type { IntegrationResult, TrustedCaller } from "./provider.ts";
import { stripCallerSpoofing } from "./provider.ts";

export interface SocketTransport {
  call(action: string, caller: TrustedCaller | null, params?: Record<string, unknown>): Promise<IntegrationResult>;
}

export class UnixSocketClient implements SocketTransport {
  private readonly socketPath: string | (() => string);
  private readonly timeoutMs: number;
  private readonly fileTimeoutMs: number;

  constructor(
    socketPath: string | (() => string) = () => telegramClientConfig().socketPath,
    timeoutMs: number = 15_000,
    fileTimeoutMs: number = 120_000,
  ) {
    this.socketPath = socketPath;
    this.timeoutMs = timeoutMs;
    this.fileTimeoutMs = fileTimeoutMs;
  }

  async call(
    action: string,
    caller: TrustedCaller | null,
    params: Record<string, unknown> = {},
  ): Promise<IntegrationResult> {
    let path: string;
    try {
      path = typeof this.socketPath === "string" ? this.socketPath : this.socketPath();
    } catch {
      return { ok: false, error: { code: "service_unavailable", message: "Check the My Telegram installation configuration." } };
    }
    const cleanParams = stripCallerSpoofing(params);
    const payload = JSON.stringify({ action, caller, params: cleanParams }) + "\n";

    // A file is uploaded to Telegram within the call; and a write that was not answered in time may still have been done.
    const withFile = ["attachment", "attachments", "attachment_source"].some((key) => cleanParams[key] !== undefined);
    const late = action === "execute_write"
      ? "Integration service timed out. The action may still have been done: look at the chat before repeating it."
      : "Integration service timed out.";

    return await new Promise<IntegrationResult>((resolve) => {
      let settled = false;
      const done = (res: IntegrationResult) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(res);
      };

      const socket = createConnection({ path });
      const timer = setTimeout(() => {
        socket.destroy();
        done({ ok: false, error: { code: "timeout", message: late } });
      }, withFile ? this.fileTimeoutMs : this.timeoutMs);

      let buf = "";
      socket.on("connect", () => {
        socket.write(payload);
      });
      socket.on("data", (chunk) => {
        buf += chunk.toString("utf8");
        const nl = buf.indexOf("\n");
        if (nl >= 0) {
          const line = buf.slice(0, nl);
          socket.end();
          try {
            done(JSON.parse(line) as IntegrationResult);
          } catch {
            done({ ok: false, error: { code: "invalid_response", message: "Malformed service response." } });
          }
        }
      });
      socket.on("error", (err) => {
        done({
          ok: false,
          error: { code: "service_unavailable", message: `Integration service unavailable: ${err.message}` },
        });
      });
      socket.on("close", () => {
        if (!settled) {
          done({ ok: false, error: { code: "connection_closed", message: "Service closed connection early." } });
        }
      });
    });
  }
}
