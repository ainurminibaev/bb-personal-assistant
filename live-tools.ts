import { z } from "zod";
import type { ToolRegistrar } from "./integrations/tools.ts";

type Definition = Parameters<ToolRegistrar["registerTool"]>[0];
type Context = Parameters<Definition["execute"]>[1];
type RpcContext = { experimental_caller?: { kind: string; pluginId?: string }; experimental_signal?: AbortSignal };
const threadId = z.string().regex(/^thr_[a-z0-9]+$/);
const name = z.string().regex(/^[A-Za-z0-9_-]+$/).max(128);
const argumentsSchema = z.record(z.string(), z.unknown());
export const liveToolRpc = {
  listLiveTools: {
    input: z.object({ threadId }).strict(),
    output: z.array(z.object({ name, description: z.string(), inputSchema: argumentsSchema })),
  },
  callLiveTool: {
    input: z.object({ threadId, name, arguments: argumentsSchema }).strict(),
    output: z.string(),
  },
};

/** Direct and catalog calls share the definition, validation, execution, and group policy. */
export function livePlatformTools(native: ToolRegistrar, canUse: (threadId: string) => Promise<boolean>) {
  const definitions = new Map<string, Definition>();
  const authorize = async (id: string | undefined) => {
    if (!id) throw new Error("caller_context_missing: BB threadId is required.");
    if (!await canUse(id)) throw new Error("working_tools_disabled: Working tools are off or conversation policy is unavailable.");
  };
  const invoke = async (def: Definition, args: Record<string, unknown>, ctx: Context) => {
    ctx.signal?.throwIfAborted();
    await authorize(ctx.threadId);
    ctx.signal?.throwIfAborted();
    // Do not echo raw values or schema issues into the model. Identity is never read from args.
    const parsed = await def.parameters.safeParseAsync(args);
    if (!parsed.success) throw new Error("invalid_tool_arguments: check the platform tool's input schema.");
    ctx.signal?.throwIfAborted();
    return def.execute(parsed.data as Record<string, unknown>, ctx);
  };
  const requireCatalog = (ctx: RpcContext) => {
    // This context is authenticated by BB, not an input field. CLI and Code Mode are not delegates.
    if (ctx.experimental_caller?.kind !== "plugin" || ctx.experimental_caller.pluginId !== "tool-catalog") {
      throw new Error("native_catalog_required: platform tools require the agent's native catalog tool.");
    }
  };
  return {
    registerTool(def: Definition) {
      native.registerTool({ ...def, execute: (args, ctx) => invoke(def, args, ctx) });
      definitions.set(def.name, def);
    },
    names: () => [...definitions.keys()],
    async listLiveTools(input: z.infer<typeof liveToolRpc.listLiveTools.input>, ctx: RpcContext) {
      requireCatalog(ctx);
      if (!await canUse(input.threadId)) return [];
      return [...definitions.values()].map(def => ({
        name: def.name, description: def.description,
        inputSchema: z.toJSONSchema(def.parameters, { io: "input" }) as Record<string, unknown>,
      }));
    },
    async callLiveTool(input: z.infer<typeof liveToolRpc.callLiveTool.input>, ctx: RpcContext) {
      requireCatalog(ctx);
      const def = definitions.get(input.name);
      if (!def) throw new Error("unknown_platform_tool: no such platform tool is registered.");
      return invoke(def, input.arguments, { threadId: input.threadId, signal: ctx.experimental_signal });
    },
  };
}
