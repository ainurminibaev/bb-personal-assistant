/**
 * Common Integration Catalog contract for Vallis (С128).
 * Telegram is the first provider; Composio and future integrations implement the same interface.
 */

export type IntegrationMode = "personal" | "shared";

export type TrustedCaller = {
  threadId: string;
  rootThreadId: string;
  chatKind: "owner" | "person" | "group";
  chatId: number;
  topicId: number;
  telegramUserId: number | null;
  askedBy?: number[];   // whose request the turn is, a subthread's too; the bridge tells
  isOwner: boolean;
  isAdmin: boolean;
  hasBotAccess: boolean;
  installKind: "assistant" | "employee";
};

export type IntegrationResult<T = Record<string, unknown>> =
  | { ok: true; result: T }
  | { ok: false; error: { code: string; message: string; needs_setup?: boolean; mode?: IntegrationMode; can_setup?: boolean; delivered_to_dm?: boolean; delivery_reason?: string; delivery_message?: string } };

export interface IntegrationProvider {
  readonly id: string;
  readonly displayName: string;
  readonly modes: readonly IntegrationMode[];
  startConnect(caller: TrustedCaller, params: Record<string, unknown>): Promise<IntegrationResult>;
  status(caller: TrustedCaller, params?: Record<string, unknown>): Promise<IntegrationResult>;
  setPermissions(caller: TrustedCaller, params: Record<string, unknown>): Promise<IntegrationResult>;
  disconnect(caller: TrustedCaller, params?: Record<string, unknown>): Promise<IntegrationResult>;
  healthCheck(): Promise<IntegrationResult>;
}

const SPOOFABLE_KEYS = new Set([
  "caller",
  "telegram_user_id",
  "telegramUserId",
  "user_id",
  "userId",
  "owner_id",
  "ownerId",
  "owner_user_id",
  "ownerUserId",
  "actor_id",
  "actorId",
  "is_admin",
  "isAdmin",
  "is_owner",
  "isOwner",
  "has_bot_access",
  "hasBotAccess",
]);

/** Remove any identity-spoofing fields that a model could attempt to pass in tool arguments. */
export function stripCallerSpoofing(params: Record<string, unknown> | undefined): Record<string, unknown> {
  if (!params || typeof params !== "object") return {};
  const clean: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(params)) {
    if (!SPOOFABLE_KEYS.has(k)) clean[k] = v;
  }
  return clean;
}

export type BridgeCallerResolver = (threadId: string) => Promise<TrustedCaller | null>;

export class IntegrationRegistry {
  private readonly providers = new Map<string, IntegrationProvider>();

  register(provider: IntegrationProvider): void {
    if (this.providers.has(provider.id)) {
      throw new Error(`Integration provider already registered: ${provider.id}`);
    }
    this.providers.set(provider.id, provider);
  }

  get(id: string): IntegrationProvider | undefined {
    return this.providers.get(id);
  }

  list(): IntegrationProvider[] {
    return [...this.providers.values()];
  }
}
