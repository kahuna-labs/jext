import type { AccessContextCoordinator } from "../coordinators/AccessContextCoordinator";
import type { AuditFilterTransportQuery } from "../api/reportingSchemas";
import type { BrowserJsonValue } from "../models/browserCategories";
import type {
  AcceptedDeliveryReportSelectionBrowserValue,
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  AuthenticatedSessionIdentityBrowserProjection,
} from "../models/browserProjections";

/** The browser context that initiated a session recheck. */
export type SessionRecheckOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
}>;

export type ConfirmedAccessContext = Readonly<{
  session: AuthenticatedSessionIdentityBrowserProjection;
  workspace: AcceptedWorkspaceDeliveryContextBrowserProjection | null;
}>;

export abstract class IAccessContextCoordinator {
  /** Ignore a supplied origin that no longer matches the current context. */
  abstract recheckSession(origin?: SessionRecheckOrigin): Promise<void>;
  /** Immediately publish the current confirmed context, then replacements and disposal. */
  abstract subscribeConfirmedContext(
    listener: (context: ConfirmedAccessContext | null) => void,
  ): () => void;
  abstract dispose(): void;
}

export type ProtectedReadScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  resourceId?: string;
  queryKey: readonly unknown[];
}>;

/** Local handoff from an endpoint adapter that established read denial; not a wire envelope. */
export type ConfirmedProtectedReadLoss = Readonly<{
  kind: "confirmed-read-loss";
  scope: ProtectedReadScope;
  liveResourceScope?: Readonly<Record<string, BrowserJsonValue>>;
  affectedScopes?: readonly ProtectedReadScope[];
}>;
export type ProtectedReadSettlement = "accepted" | "stale" | "read-access-lost" | "obsolete";
export type ConfirmedSessionReadLoss = Readonly<{ kind: "readAccessLost"; actorId: string; sessionId: string }>;

export abstract class IProtectedReadQuery {
  abstract subscribe(scope: ProtectedReadScope, result: unknown, error?: unknown): ProtectedReadSettlement;
  abstract reconcile(scope: ProtectedReadScope, result: unknown): ProtectedReadSettlement;
  /** The result must establish loss for this current session before cleanup. */
  abstract reconcileSessionLoss(scope: SessionRecheckOrigin, result: ConfirmedSessionReadLoss): void;
  abstract reconcileSessionLoss(
    session: AuthenticatedSessionIdentityBrowserProjection,
    workspaceId: string | null,
    result: unknown,
  ): void;
  abstract removeConfirmedSessionLoss(scope: SessionRecheckOrigin): void;
  abstract removeConfirmedWorkspaceLoss(scope: SessionRecheckOrigin): void;
  abstract removeConfirmedLoss(scope: ProtectedReadScope, liveResourceScope?: Readonly<Record<string, BrowserJsonValue>>): void;
  abstract subscribeAuditReadLoss(
    scope: SessionRecheckOrigin & Readonly<{ filters: Readonly<AuditFilterTransportQuery> }>,
    notify: () => void,
  ): () => void;
  abstract invalidateReportDecisions(selection: AcceptedDeliveryReportSelectionBrowserValue, affectedScope: Readonly<Record<string, BrowserJsonValue>>): void;
}

/** The selection is a browser-side correlation value, not an access grant. */
export type InspectionSelection = Readonly<{
  scopeKind: "workspace" | "project" | "team" | "item";
  scopeId: string;
  principalId: string;
  resourceKind: string;
  resourceId: string;
  action: string;
  field: string | null;
  relationship: string | null;
}>;

/** Capture this value when dispatching and compare every field on settlement. */
export type InspectionOrigin = Readonly<{
  actorId: string;
  workspaceId: string;
  mode: "inspect" | "simulate";
  selection: InspectionSelection;
}>;

export type InspectionRequestOrigin = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

export abstract class IAdministrationRolesAndPoliciesView {
  abstract isCurrentInspection(origin: InspectionOrigin): boolean;
  abstract displayInspection(result: unknown, origin: InspectionOrigin): void;
}

export abstract class ISecurityInspectionInterface {
  abstract candidates(scope: unknown): Promise<unknown>;
  abstract inspect(origin: InspectionRequestOrigin, selection: InspectionSelection): Promise<unknown>;
  abstract simulate(origin: InspectionRequestOrigin, selection: InspectionSelection): Promise<unknown>;
  abstract handleInspectionResponse(outcome: unknown, origin: InspectionOrigin): void;
}

export type SessionCoordinatorBinding = Readonly<{
  session: AuthenticatedSessionIdentityBrowserProjection;
  coordinator: AccessContextCoordinator;
}>;

export interface SessionCoordinatorBindingStore {
  getSnapshot(): SessionCoordinatorBinding | null;
  subscribe(listener: () => void): () => void;
  publish(binding: SessionCoordinatorBinding | null): void;
}

/** One binding per committed browser session, shared by its consumers. */
export const sessionCoordinatorBindingStore: SessionCoordinatorBindingStore = (() => {
  let current: SessionCoordinatorBinding | null = null;
  const listeners = new Set<() => void>();
  return {
    getSnapshot: () => current,
    subscribe(listener) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    publish(binding) {
      if (current === binding) return;
      current = binding;
      for (const listener of listeners) listener();
    },
  };
})();
