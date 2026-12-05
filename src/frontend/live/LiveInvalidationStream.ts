import { RemoteCallCoordinationGuard } from "../api/RemoteCallCoordinationGuard";
import type { AccessContextCoordinator } from "../coordinators/AccessContextCoordinator";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { LiveRefreshQuery } from "../queries/LiveRefreshQuery";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type { LiveInvalidationSseTransportContract } from "./liveInvalidationContract";
import type { LiveInvalidationTransportPayload } from "./liveInvalidationSchema";
import { hasValidInvalidationScope } from "./liveInvalidationSchema";

type LiveContext = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
}>;

type LiveLossScope = LiveContext &
  Readonly<{
    resourceScope: Readonly<Record<string, BrowserJsonValue>>;
  }>;

type ActiveSource = {
  readonly context: LiveContext;
  readonly source: EventSource;
  active: boolean;
  hasOpened: boolean;
  recovering: boolean;
  openedAfterError: boolean;
};

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isJsonValue(value: unknown): value is BrowserJsonValue {
  if (
    value === null ||
    typeof value === "boolean" ||
    typeof value === "number" ||
    typeof value === "string"
  ) {
    return true;
  }
  if (Array.isArray(value)) {
    return value.every(isJsonValue);
  }
  return isObject(value) && Object.values(value).every(isJsonValue);
}

function isUsableCue(value: unknown): value is LiveInvalidationTransportPayload {
  return (
    isObject(value) &&
    typeof value.workspaceId === "string" &&
    value.workspaceId.trim().length > 0 &&
    typeof value.kind === "string" &&
    value.kind.trim().length > 0 &&
    isObject(value.scope) &&
    Object.values(value.scope).every(isJsonValue) &&
    hasValidInvalidationScope(value as unknown as LiveInvalidationTransportPayload)
  );
}

function sameContext(left: LiveContext, right: LiveContext): boolean {
  return (
    left.actorId === right.actorId &&
    left.sessionId === right.sessionId &&
    left.workspaceId === right.workspaceId
  );
}

function guardContextId(context: LiveContext): string {
  return JSON.stringify([context.actorId, context.sessionId]);
}

function guardRequestId(action: string, context: LiveContext): string {
  return JSON.stringify([action, context.workspaceId]);
}

export class LiveInvalidationStream {
  private activeSource: ActiveSource | null = null;

  constructor(
    private readonly liveRefreshQuery: LiveRefreshQuery,
    private readonly accessContextCoordinator: AccessContextCoordinator,
    private readonly guard = new RemoteCallCoordinationGuard(),
    private readonly feedback: (context: LiveContext, status: "connected" | "reconnecting" | "unavailable") => void = () => {},
    private readonly sessionGuardContextId?: string,
  ) {}

  private guardContextId(context: LiveContext): string {
    return this.sessionGuardContextId ?? guardContextId(context);
  }

  private matchesAcceptedContext(context: LiveContext): boolean {
    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    return accepted !== null && sameContext(accepted, context);
  }

  private hasConfirmedContext(context: LiveContext): boolean {
    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    if (accepted === null || !sameContext(accepted, context)) {
      return false;
    }

    return this.accessContextCoordinator.currentDiscovery(accepted) !== undefined;
  }

  private isActive(entry: ActiveSource): boolean {
    return (
      entry.active &&
      this.activeSource === entry &&
      this.matchesAcceptedContext(entry.context) &&
      this.accessContextCoordinator.isCurrentCommittedSession(entry.context)
    );
  }

  open(context: LiveContext): () => void {
    const origin: LiveContext = {
      actorId: context.actorId,
      sessionId: context.sessionId,
      workspaceId: context.workspaceId,
    };

    if (!this.hasConfirmedContext(origin)) {
      // An obsolete activation must not close a source belonging to the
      // current context, nor treat temporarily stale discovery as access loss.
      throw new Error("A matching confirmed protected context is required");
    }

    const release = this.guard.tryBeginAutomatic(
      this.guardContextId(origin),
      guardRequestId("live-invalidation-open", origin),
    );
    if (release === null) {
      // No source was opened by this call; let the activation owner report
      // unavailable instead of treating a no-op cleanup as a subscription.
      throw new Error("An equivalent live subscription setup is already in progress");
    }

    try {
      this.cleanup();

      const path: LiveInvalidationSseTransportContract["path"] =
        "/api/workspaces/{workspace_id}/live/invalidations";
      const source = new EventSource(
        path.replace("{workspace_id}", encodeURIComponent(origin.workspaceId)),
      );
      const entry: ActiveSource = {
        context: origin,
        source,
        active: true,
        hasOpened: false,
        recovering: false,
        openedAfterError: false,
      };
      this.activeSource = entry;

      source.onmessage = (event) => {
        if (this.isActive(entry)) {
          this.message(event);
        }
      };
      source.onerror = (event) => {
        if (this.isActive(entry)) {
          this.error(event);
        }
      };
      source.onopen = (event) => {
        if (!this.isActive(entry)) {
          return;
        }
        if (!entry.hasOpened) {
          entry.hasOpened = true;
          if (!entry.recovering) {
            this.feedback(entry.context, "connected");
            return;
          }
        }
        if (entry.recovering) {
          this.reconnected(event);
        }
      };

      return () => this.disposeSource(entry);
    } finally {
      release();
    }
  }

  // 
  message(event: MessageEvent<string>): void {
    const entry = this.activeSource;
    if (entry === null || !this.isActive(entry)) {
      return;
    }

    let parsed: unknown;
    try {
      parsed = JSON.parse(event.data);
    } catch (error) {
      if (error instanceof SyntaxError) {
        return;
      }
      throw error;
    }

    if (!isUsableCue(parsed) || parsed.workspaceId !== entry.context.workspaceId) {
      return;
    }

    this.liveRefreshQuery.invalidate(parsed);
  }

  // 
  error(_event: Event): void {
    const entry = this.activeSource;
    if (entry === null || !this.isActive(entry)) {
      return;
    }

    entry.recovering = true;
    entry.openedAfterError = false;

    this.feedback(entry.context, entry.source.readyState === EventSource.CLOSED ? "unavailable" : "reconnecting");

    const pending = this.guard.dispatchAutomatic(
      this.guardContextId(entry.context),
      guardRequestId("live-invalidation-session-recheck", entry.context),
      () => this.accessContextCoordinator.recheckSession(entry.context),
    );
    if (pending !== null) {
      void pending.then(
        () => this.completeRecovery(entry),
        () => this.completeRecovery(entry),
      );
    }
  }

  // 
  reconnected(_event: Event): void {
    const entry = this.activeSource;
    if (
      entry === null ||
      !this.isActive(entry) ||
      !entry.hasOpened ||
      !entry.recovering
    ) {
      return;
    }

    entry.openedAfterError = true;
    this.completeRecovery(entry);
  }

  private completeRecovery(entry: ActiveSource): void {
    if (
      !this.isActive(entry) ||
      !entry.recovering ||
      !entry.openedAfterError
    ) {
      return;
    }

    const release = this.guard.tryBeginAutomatic(
      this.guardContextId(entry.context),
      guardRequestId("live-invalidation-resynchronize", entry.context),
    );
    if (release === null) {
      return;
    }

    try {
      this.liveRefreshQuery.resynchronize(entry.context);
      entry.recovering = false;
      entry.openedAfterError = false;
      this.feedback(entry.context, "connected");
    } finally {
      release();
    }
  }

  // 
  closeScope(scope: LiveLossScope): void {
    const entry = this.activeSource;
    if (entry === null || !entry.active || !sameContext(entry.context, scope)) {
      return;
    }

    // ProtectedReadQuery calls this only after confirming that resourceScope
    // affects this workspace-wide live delivery.
    this.disposeSource(entry);
  }

  // 
  cleanup(): void {
    const entry = this.activeSource;
    if (entry !== null) {
      this.disposeSource(entry);
    }
  }

  private disposeSource(entry: ActiveSource): void {
    if (!entry.active) {
      return;
    }

    entry.active = false;
    if (this.activeSource === entry) {
      this.activeSource = null;
    }
    entry.source.onmessage = null;
    entry.source.onerror = null;
    entry.source.onopen = null;
    entry.source.close();
  }
}

// 
