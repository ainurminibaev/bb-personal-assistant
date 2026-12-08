import type { IntegrationMode, IntegrationProvider, IntegrationResult, TrustedCaller } from "./provider.ts";
import { stripCallerSpoofing } from "./provider.ts";
import type { SocketTransport } from "./socket-client.ts";

/**
 * First Integration Catalog provider: personal & shared Telegram user-account integration (С128).
 */
export class TelegramIntegrationProvider implements IntegrationProvider {
  readonly id = "telegram";
  readonly displayName = "Мой Telegram";
  readonly modes: readonly IntegrationMode[] = ["personal", "shared"];
  private readonly transport: SocketTransport;

  constructor(transport: SocketTransport) {
    this.transport = transport;
  }

  startConnect(caller: TrustedCaller, params: Record<string, unknown>): Promise<IntegrationResult> {
    return this.transport.call("start_connect", caller, stripCallerSpoofing(params));
  }

  status(caller: TrustedCaller, params: Record<string, unknown> = {}): Promise<IntegrationResult> {
    return this.transport.call("status", caller, stripCallerSpoofing(params));
  }

  setPermissions(caller: TrustedCaller, params: Record<string, unknown>): Promise<IntegrationResult> {
    return this.transport.call("set_permissions", caller, stripCallerSpoofing(params));
  }

  disconnect(caller: TrustedCaller, params: Record<string, unknown> = {}): Promise<IntegrationResult> {
    return this.transport.call("disconnect", caller, stripCallerSpoofing(params));
  }

  healthCheck(): Promise<IntegrationResult> {
    return this.transport.call("health", null, {});
  }

  /** Invoke a Telegram-specific integration action over the verified caller envelope. */
  callAction(
    caller: TrustedCaller,
    action: string,
    params: Record<string, unknown> = {},
  ): Promise<IntegrationResult> {
    return this.transport.call(action, caller, stripCallerSpoofing(params));
  }
}
