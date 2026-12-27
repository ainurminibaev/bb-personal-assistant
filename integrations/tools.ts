import type { ToolAnnotations } from "@modelcontextprotocol/sdk/types.js";
import { z } from "zod";
import { PlatformToolError } from "../live-tools.ts";
import type { BridgeCallerResolver, IntegrationResult, TrustedCaller } from "./provider.ts";
import { IntegrationRegistry, stripCallerSpoofing } from "./provider.ts";
import { UnixSocketClient, type SocketTransport } from "./socket-client.ts";
import { TelegramIntegrationProvider } from "./telegram-provider.ts";

type SourceMessage = { chat_id: number; message_id: number };
export type AttachmentRequest = { path: string } | { archive: SourceMessage };
export type BridgeHelpers = {
  resolveCaller: BridgeCallerResolver;
  publicOrigin?: () => string | undefined;
  readAttachment?: (threadId: string, input: AttachmentRequest) => Promise<{name: string; data: string} | null>;
  sendDm?: (telegramUserId: number, text: string) => Promise<{ ok: boolean; reason?: string }>;
};

export type ToolRegistrar = {
  registerTool(def: {
    name: string;
    description: string;
    mcpAnnotations?: ToolAnnotations;
    parameters: z.ZodTypeAny;
    execute: (args: Record<string, unknown>, ctx: { threadId?: string; signal?: AbortSignal }) => Promise<string>;
  }): void;
};

const modeSchema = z.enum(["personal", "shared"]).default("personal");

// Only fixed bridge reason codes can leave this boundary. Transport errors may contain the one-time URL.
const dmFailureMessages = {
  bridge_not_ready: "The Telegram bridge is not ready.",
  bridge_off: "Telegram chat delivery is disabled on this installation.",
  invalid_user_id: "The bridge rejected the recipient identity.",
  user_not_allowed: "The bridge denied delivery to this recipient.",
  empty_text: "The bridge rejected an empty delivery message.",
  send_unconfirmed: "Telegram did not confirm delivery.",
  rpc_unavailable: "The Telegram bridge could not confirm delivery (RPC unavailable).",
} as const;

function bridgeFailureReason(reason: unknown): keyof typeof dmFailureMessages {
  return typeof reason === "string" && Object.hasOwn(dmFailureMessages, reason)
    ? reason as keyof typeof dmFailureMessages : "send_unconfirmed";
}

async function requireCaller(resolve: BridgeCallerResolver, threadId: string | undefined): Promise<TrustedCaller> {
  if (!threadId) throw new PlatformToolError("caller_context_missing: BB threadId is required.");
  const caller = await resolve(threadId).catch(() => {
    throw new PlatformToolError("bridge_unavailable: the Telegram bridge does not answer now, nothing was done. Repeat in a minute.");
  });
  if (!caller) throw new PlatformToolError("caller_not_bound: this conversation is not bound to Telegram.");
  return caller;
}

function formatResult(res: IntegrationResult): string {
  return JSON.stringify(res);
}

/**
 * Registers Vallis Telegram integration tools on BB so Claude Code and Codex invoke them identically.
 * Caller identity always comes from telegram-projects RPC via ctx.threadId (never from model arguments).
 */
export function registerTelegramIntegrationTools(
  agents: ToolRegistrar,
  bridge: BridgeHelpers,
  transport: SocketTransport = new UnixSocketClient(),
): { registry: IntegrationRegistry; telegram: TelegramIntegrationProvider; toolNames: string[] } {
  const registry = new IntegrationRegistry();
  const telegram = new TelegramIntegrationProvider(transport);
  registry.register(telegram);
  const toolNames: string[] = [];
  const registerTool: ToolRegistrar["registerTool"] = def => {
    agents.registerTool(def);
    toolNames.push(def.name);
  };

  async function deliverSetup(caller: TrustedCaller, mode: "personal" | "shared"): Promise<IntegrationResult> {
    const failed = (delivery_reason: string, cause: string, mayNeedPrivateChat = false): IntegrationResult => {
      const alreadyPrivate = caller.chatKind === "owner" || caller.chatKind === "person";
      const next = alreadyPrivate ? " You are already in the bot's private chat."
        : mayNeedPrivateChat ? " If you have not started a private chat with the bot, open it and try again."
        : "";
      return { ok: false, error: {
        code: "setup_dm_not_delivered", message: `Setup link delivery failed: ${cause}${next}`,
        delivered_to_dm: false, delivery_reason,
      } };
    };
    if (!bridge.sendDm) return failed("dm_sender_unavailable", "Private delivery is unavailable on this installation.");
    if (!caller.telegramUserId) return failed("recipient_missing", "The bridge could not identify the recipient.");
    const res = await telegram.startConnect(caller, { mode });
    if (!res.ok) return res;
    const { url, expires_in_seconds } = res.result ?? {};
    try {
      if (typeof url !== "string") throw new Error("missing setup URL");
      const setup = new URL(url);
      if (setup.protocol !== "https:" || setup.username || setup.password) throw new Error("invalid setup URL");
      const origin = bridge.publicOrigin?.();
      if (origin && setup.origin !== origin) return failed("setup_url_origin_mismatch", "The setup URL does not match this installation.");
    } catch {
      return failed("setup_url_invalid", "The setup service did not return a usable HTTPS URL.");
    }
    try {
      const delivery = await bridge.sendDm(caller.telegramUserId,
        `Одноразовая ссылка для настройки Telegram (действует 15 минут):\n${url}`);
      if (delivery?.ok !== true) {
        const reason = bridgeFailureReason(delivery?.reason);
        return failed(reason, dmFailureMessages[reason], reason === "send_unconfirmed");
      }
    } catch {
      return failed("rpc_unavailable", dmFailureMessages.rpc_unavailable);
    }
    return { ok: true, result: { delivered_to_dm: true, mode, expires_in_seconds: Number(expires_in_seconds) || 900 } };
  }

  async function finishAction(caller: TrustedCaller, res: IntegrationResult): Promise<string> {
    if (!res.ok) {
      const { needs_setup, mode, can_setup } = res.error;
      if (needs_setup && can_setup && (mode === "personal" || mode === "shared")) {
        const delivery = await deliverSetup(caller, mode);
        return formatResult({ ok: false, error: {
          ...res.error, delivered_to_dm: delivery.ok,
          ...(!delivery.ok && {
            delivery_reason: delivery.error.delivery_reason ?? "setup_start_failed",
            delivery_message: delivery.error.delivery_reason ? delivery.error.message : "Could not create a setup link.",
          }),
        } });
      }
    }
    return formatResult(res);
  }

  registerTool({
    name: "tg_account_connect",
    mcpAnnotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: true },
    description:
      "Create a one-time 15-minute HTTPS setup link to connect a Telegram account or update per-chat permissions (С128). QR and 2FA stay strictly on the web page.",
    parameters: z.object({
      mode: z.enum(["personal", "shared"]).describe("Connection mode: 'personal' (caller's own account) or 'shared' (company account, admin only)."),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      const mode = modeSchema.parse(args.mode);
      return formatResult(await deliverSetup(caller, mode));
    },
  });

  registerTool({
    name: "tg_account_status",
    mcpAnnotations: { readOnlyHint: true, openWorldHint: true },
    description:
      "Check status of the caller's personal Telegram connection and/or the shared company connection, including permitted chats.",
    parameters: z.object({
      mode: z.enum(["personal", "shared"]).optional(),
      check_live: z.boolean().optional().describe("Verify live Telegram authorization via get_me()."),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      return formatResult(await telegram.status(caller, stripCallerSpoofing(args)));
    },
  });

  registerTool({
    name: "tg_account_permissions",
    mcpAnnotations: { readOnlyHint: false, openWorldHint: true },
    description:
      "Set per-chat Telegram permissions (read, write, download; default-deny). Allowed only for the connection owner (personal) or admin (shared). Confirm the change with the user in conversation first.",
    parameters: z.object({
      mode: modeSchema.optional(),
      chat_id: z.number().int().optional(),
      chat_query: z.string().max(120).optional(),
      read: z.boolean().optional(),
      write: z.boolean().optional(),
      download: z.boolean().optional(),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      return finishAction(caller, await telegram.setPermissions(caller, stripCallerSpoofing(args)));
    },
  });

  registerTool({
    name: "tg_account_read",
    mcpAnnotations: { readOnlyHint: false, openWorldHint: true },
    description:
      "Read permitted Telegram chats: list_chats, list_topics, read_history, search_messages, dump_messages, reactions_check (dry-run), or prepare_digest. Returns needs_setup=true when Telegram is not connected or the chat lacks read permission. " +
      "A message that answers a selected fragment has reply_quote: words of the original message, not of the sender. " +
      "Waiting for a person's answer: do not re-read on a schedule — subscribe with `bb personal-assistant watch add --chat <id> --until <when>`; one message per batch of answers comes to the thread, read it with `watch read` (skill people-messages).",
    parameters: z.object({
      operation: z.enum([
        "list_chats",
        "list_topics",
        "read_history",
        "search_messages",
        "dump_messages",
        "reactions_check",
        "prepare_digest",
      ]),
      mode: modeSchema.optional(),
      chat_id: z.number().int().optional(),
      topic_id: z.number().int().positive().optional(),
      query: z.string().max(200).optional(),
      since: z.string().max(64).optional(),
      until: z.string().max(64).optional(),
      limit: z.number().int().min(1).max(200).optional(),
      ids: z.array(z.number().int().positive()).max(100).optional(),
      after_id: z.number().int().min(0).optional().describe("read_history: only messages newer than this id"),
      before_id: z.number().int().positive().optional().describe("read_history: only messages older than this id (paging back)"),
      from_me: z.boolean().optional().describe("read_history: only the account's own messages (how the owner writes here); `limit` counts them. `complete: false` in the answer — older ones were not looked through: nothing found is not «did not write»"),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      const clean = stripCallerSpoofing(args);
      const op = String(clean.operation);
      return finishAction(caller, await telegram.callAction(caller, op, clean));
    },
  });

  registerTool({
    name: "tg_account_download",
    mcpAnnotations: { readOnlyHint: false, openWorldHint: true },
    description:
      "Download an attachment from a message in a Telegram chat that has both 'read' and 'download' permissions enabled. Returns needs_setup=true if permission is missing.",
    parameters: z.object({
      mode: modeSchema.optional(),
      chat_id: z.number().int(),
      message_id: z.number().int().positive(),
      topic_id: z.number().int().positive().optional(),
      max_size_bytes: z.number().int().positive().optional(),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      return finishAction(caller, await telegram.callAction(caller, "download_media", stripCallerSpoofing(args)));
    },
  });

  registerTool({
    name: "tg_account_send",
    mcpAnnotations: { readOnlyHint: false, openWorldHint: true },
    description:
      "Execute an agreed Telegram write action (send_message, edit_message — new text and/or, with file_path, another photo or file in the account's own message: its number stays, without text the caption and its links stay, as_media=true for a photo or video; a message without a file gets one added, in an album only the item with this number changes; forward_message, click_button, mark_reactions_read, delete_messages — own messages only). In personal mode allowed only from the connection owner's DM; always requires write permission on target chat. Returns needs_setup=true if not connected or write permission is missing. " +
      "A message to a person: write it in the style of that chat (as the account owner writes there: address, length, greetings), short, without lists or officialese, never revealing an AI unless the owner asked; then, if an answer is awaited, subscribe to it (`bb personal-assistant watch add`, skill people-messages).",
    parameters: z.object({
      mode: modeSchema.optional(),
      action_kind: z.enum(["send_message", "edit_message", "forward_message", "click_button", "mark_reactions_read",
        "delete_messages"]).default("send_message"),
      message_ids: z.array(z.number().int().positive()).min(1).max(100).optional()
        .describe("delete_messages: ids of the account's own messages in chat_id"),
      chat_id: z.number().int(),
      topic_id: z.number().int().positive().optional(),
      source_chat_id: z.number().int().optional(),
      message_id: z.number().int().positive().optional(),
      text: z.string().max(4096).optional(),
      file_path: z.string().min(1).max(512).optional().describe("Path under outputs/ in this BB thread’s own storage ($BB_THREAD_STORAGE), not the checkout."),
      archive_attachment: z.object({ chat_id: z.number().int(), message_id: z.number().int().positive() }).optional(),
      connection_attachment: z.object({ chat_id: z.number().int(), message_id: z.number().int().positive() }).optional(),
      voice: z.boolean().optional(),
      as_media: z.boolean().optional(),
      no_preview: z.boolean().optional(),
      button_text: z.string().max(128).optional(),
      button_index: z.number().int().nonnegative().optional(),
      kinds: z.array(z.enum(["reactions", "mentions"])).optional(),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      const clean = stripCallerSpoofing(args);
      delete clean.attachment;
      delete clean.attachment_source;
      const {file_path, archive_attachment, connection_attachment} = clean;
      delete clean.file_path;
      delete clean.archive_attachment;
      delete clean.connection_attachment;
      if (caller.chatKind === "group" && clean.mode !== "shared") {
        return finishAction(caller, {ok: false, error: {
          code: "personal_dm_only", message: "Continue with the bot in your private chat.",
          ...(caller.telegramUserId && caller.hasBotAccess && {needs_setup: true, mode: "personal", can_setup: true}),
        }});
      }
      if ([file_path, archive_attachment, connection_attachment].filter(value => value !== undefined).length > 1 ||
          ((archive_attachment || connection_attachment) && (clean.action_kind ?? "send_message") !== "send_message") ||
          (file_path && !["send_message", "edit_message"].includes(String(clean.action_kind ?? "send_message")))) {
        return formatResult({ok: false, error: {code: "invalid_attachment", message: "Choose one attachment source for send_message; edit_message takes file_path only."}});
      }
      if (file_path || archive_attachment) {
        if (!caller.telegramUserId || !caller.hasBotAccess) {
          return formatResult({ok: false, error: {code: "access_denied", message: "No authorized Telegram caller."}});
        }
        const input = typeof file_path === "string" ? {path: file_path} : {archive: archive_attachment as SourceMessage};
        const file = await bridge.readAttachment?.(caller.threadId, input).catch(() => null);
        if (!file) return formatResult({ok: false, error: {code: "attachment_unavailable", message: "File must be under outputs/ in this thread's own storage ($BB_THREAD_STORAGE), or from an archive message you may read."}});
        clean.attachment = file;
      } else if (connection_attachment) {
        clean.attachment_source = connection_attachment;
      }
      return finishAction(caller, await telegram.callAction(caller, "execute_write", clean));
    },
  });

  registerTool({
    name: "tg_account_delete",
    mcpAnnotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: true },
    description:
      "Delete the account's own messages in one named chat (С140): private chats, groups, supergroups and channels alike, for everyone. " +
      "The service first checks that every id is in this chat and was sent by the account; otherwise nothing is deleted " +
      "(message_not_in_chat / not_own_message). Every answer names each id: deleted_ids, not_found_ids (not in this chat), " +
      "not_own_ids, and not_deleted_ids if Telegram took fewer. Someone else's messages are never deleted. Needs write permission on the chat; " +
      "in personal mode only from the connection owner's private chat. Do this only on the owner's request.",
    parameters: z.object({
      mode: modeSchema.optional(),
      chat_id: z.number().int(),
      message_ids: z.array(z.number().int().positive()).min(1).max(100).describe("Ids of the account's own messages in chat_id"),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      const clean = stripCallerSpoofing(args);
      if (caller.chatKind === "group" && clean.mode !== "shared") {
        return finishAction(caller, {ok: false, error: {
          code: "personal_dm_only", message: "Continue with the bot in your private chat.",
          ...(caller.telegramUserId && caller.hasBotAccess && {needs_setup: true, mode: "personal", can_setup: true}),
        }});
      }
      return finishAction(caller, await telegram.callAction(caller, "execute_write",
        {...clean, action_kind: "delete_messages"}));
    },
  });

  registerTool({
    name: "tg_account_raw_call",
    mcpAnnotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: true },
    description:
      "Last resort: any Telegram (MTProto) method by name over the owner's own connection — only when no tg_account_* action does it. " +
      "Owner's personal account open to every chat (the installation's own session), from the owner's own conversation only. Chats are given by numeric id (or \"me\"); nested types as {\"_\": \"TypeName\", ...}. " +
      "Reading methods (Get/Search/Resolve/Check…) go freely unless some chat is closed for reading; " +
      "methods that change something need write in every chat they name and must name one; each is journaled. " +
      "Sign-in/out, sessions, account deletion, password/phone/e-mail, key or token export and money are refused. " +
      "Answer is JSON; binary fields come as their length (files: tg_account_download). FLOOD_WAIT comes back as flood_wait with retry_after.",
    parameters: z.object({
      method: z.string().min(3).max(120).describe("Telethon name, e.g. messages.GetHistory or channels.GetFullChannel"),
      params: z.record(z.string(), z.unknown()).optional().describe("The method's parameters by their Telethon names"),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      const clean = stripCallerSpoofing(args);
      if (caller.chatKind !== "owner") {
        return formatResult({ok: false, error: {code: "raw_call_owner_only",
          message: "raw_call works only for the owner's own Telegram, from the owner's private conversation."}});
      }
      return finishAction(caller, await telegram.callAction(caller, "raw_call",
        {method: clean.method, params: clean.params ?? {}, mode: "personal"}));
    },
  });

  registerTool({
    name: "tg_account_disconnect",
    mcpAnnotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: true },
    description:
      "Disconnect a personal (owner) or shared (admin) Telegram connection: revoke session, cancel active links, delete encrypted file, and remind user to check Telegram → Devices.",
    parameters: z.object({
      mode: modeSchema.optional(),
    }),
    async execute(args, ctx) {
      const caller = await requireCaller(bridge.resolveCaller, ctx.threadId);
      return formatResult(await telegram.disconnect(caller, stripCallerSpoofing(args)));
    },
  });

  return { registry, telegram, toolNames };
}
