import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import type { BbPluginApi } from "@get-bb/plugin-sdk";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { WebStandardStreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/webStandardStreamableHttp.js";
import { CallToolRequestSchema, ListToolsRequestSchema, type Tool } from "@modelcontextprotocol/sdk/types.js";
import { PlatformToolError, type livePlatformTools } from "./live-tools.ts";

const serverName = "vallis";
export const codexGuestServerName = "vallis_guest_platform";
const route = "/mcp";
const header = "x-vallis-thread-key";
const threadIdPattern = /^thr_[a-z0-9]{1,96}$/;
const tokenPattern = /^(thr_[a-z0-9]{1,96})\.([0-9a-f]{64})$/;
const maxBodyBytes = 256 * 1024;

type Registry = Pick<ReturnType<typeof livePlatformTools>, "listForThread" | "callForThread">;

function installationSecret(bb: BbPluginApi) {
  const db = bb.storage.database();
  db.exec(`CREATE TABLE IF NOT EXISTS live_mcp_key (id INTEGER PRIMARY KEY CHECK (id = 1), secret TEXT NOT NULL)`);
  db.prepare("INSERT OR IGNORE INTO live_mcp_key (id, secret) VALUES (1, ?)").run(randomBytes(32).toString("hex"));
  const row = db.prepare("SELECT secret FROM live_mcp_key WHERE id = 1").get() as { secret: string } | undefined;
  if (!row || !/^[0-9a-f]{64}$/.test(row.secret)) throw new Error("Vallis MCP signing key unavailable");
  return Buffer.from(row.secret, "hex");
}

class BodyTooLarge extends Error {}

async function jsonBody(request: Request) {
  if (Number(request.headers.get("content-length")) > maxBodyBytes) throw new BodyTooLarge();
  const reader = request.body?.getReader();
  if (!reader) throw new SyntaxError("Missing body");
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let bytes = 0, text = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > maxBodyBytes) throw new BodyTooLarge();
      text += decoder.decode(value, { stream: true });
    }
    return JSON.parse(text + decoder.decode());
  } catch (error) {
    void reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }
}

function mcpError(status: number, code: number, message: string, headers?: HeadersInit) {
  return Response.json({ jsonrpc: "2.0", id: null, error: { code, message } }, { status, headers });
}

/** One server/transport per request. No MCP session or tool-supplied identity. */
export function platformMcp(secret: Buffer, tools: Registry, isActive: (id: string) => Promise<boolean>) {
  const sign = (id: string) => createHmac("sha256", secret).update(`vallis-mcp-v1\0${id}`).digest();
  const keyFor = (id: string) => `${id}.${sign(id).toString("hex")}`;
  return {
    keyFor,
    async serve(request: Request) {
      const match = tokenPattern.exec(request.headers.get(header) ?? "");
      if (!match || !timingSafeEqual(sign(match[1]), Buffer.from(match[2], "hex"))) {
        return mcpError(401, -32000, "Vallis MCP thread authentication required");
      }
      if (request.method !== "POST") {
        return mcpError(405, -32000, "Vallis MCP is stateless; use POST", { Allow: "POST" });
      }
      const id = match[1];
      let body: unknown;
      try {
        body = await jsonBody(request);
      } catch (error) {
        return error instanceof BodyTooLarge
          ? mcpError(413, -32600, "Vallis MCP request too large")
          : mcpError(400, -32700, "Invalid JSON");
      }

      const server = new Server({ name: serverName, version: "1.0.0" }, { capabilities: { tools: {} } });
      const transport = new WebStandardStreamableHTTPServerTransport({ enableJsonResponse: true, sessionIdGenerator: undefined });
      server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: (await tools.listForThread(id)) as Tool[] }));
      server.setRequestHandler(CallToolRequestSchema, async ({ params }, { signal }) => {
        try {
          const callSignal = AbortSignal.any([signal, request.signal]);
          callSignal.throwIfAborted();
          if (!await isActive(id)) throw new PlatformToolError("caller_turn_inactive: no active BB turn for this thread.");
          const text = await tools.callForThread(id, params.name, params.arguments ?? {}, callSignal);
          return { content: [{ type: "text" as const, text }] };
        } catch (error) {
          const text = error instanceof PlatformToolError ? error.message : "platform_tool_failed: Vallis could not complete this call.";
          return { isError: true, content: [{ type: "text" as const, text }] };
        }
      });
      try {
        await server.connect(transport);
        return await transport.handleRequest(request, { parsedBody: body });
      } finally {
        // JSON responses are complete here; there is no SSE connection or retained session.
        await server.close();
      }
    },
  };
}

/** On older BB or other providers keep selecting the registered native tools. */
export function registerPlatformMcp(bb: BbPluginApi, tools: Registry, isGuest: (projectId: string, threadId: string) => boolean = () => false) {
  if (!bb.agents.experimental_contributeMcpServers || !bb.http?.route) return () => false;
  const mcp = platformMcp(installationSecret(bb), tools, async threadId => {
    const thread = await bb.sdk.threads.get({ threadId }).catch(() => undefined);
    return thread?.status === "active" && !thread.archivedAt && !thread.deletedAt;
  });
  const usesMcp = (providerId: string | undefined, id: string) =>
    (providerId === "codex" || providerId === "claude-code") && threadIdPattern.test(id);
  for (const method of ["POST", "GET", "DELETE"] as const) {
    bb.http.route(method, route, ctx => mcp.serve(ctx.req.raw), { auth: "local" });
  }
  bb.agents.experimental_contributeMcpServers(({ provider, project, thread }) => usesMcp(provider.id, thread.id)
    ? [{ name: provider.id === "codex" && isGuest(project.id, thread.id) ? codexGuestServerName : serverName, route, headers: { [header]: mcp.keyFor(thread.id) } }]
    : null);
  return usesMcp;
}
