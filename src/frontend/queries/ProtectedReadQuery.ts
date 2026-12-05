import {
  IProtectedReadQuery,
  type ConfirmedProtectedReadLoss,
  type ConfirmedSessionReadLoss,
  type SessionRecheckOrigin,
  type ProtectedReadScope,
  type ProtectedReadSettlement,
} from "../contracts/dependencyInjection";
import { hashKey } from "@tanstack/react-query";
import type { ScopedControlAccessBrowserProjection } from "../models/browserProjections";
import type { AuthenticatedSessionIdentityBrowserProjection } from "../models/browserProjections";
import type { AcceptedDeliveryReportSelectionBrowserValue } from "../models/browserProjections";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { AuditFilterTransportQuery } from "../api/reportingSchemas";
import { clearCommittedSessionForConfirmedLoss, getCommittedSession } from "../mutations/AccountSignInMutation";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import { administrationQueryScopes, DeliveryReportQueryKeys, matchesProtectedQueryScope, selectSessionProtectedQueryKeys, selectWorkspaceProtectedQueryKeys, type QueryClient } from "./QueryClient";

type Identity = Readonly<{ actorId: string; sessionId: string; workspaceId: string }>;
export type AuditReadLossScope = Identity & Readonly<{ filters: Readonly<AuditFilterTransportQuery> }>;
type LiveLossScope = Identity & Readonly<{ resourceScope: Readonly<Record<string, BrowserJsonValue>> }>;
type AuditListener = Readonly<{ scope: AuditReadLossScope; notify: () => void }>;
type Bindings = { audit: Set<AuditListener>; live: Set<(scope: LiveLossScope) => void> };
const bindingsByClient = new WeakMap<QueryClient, Bindings>();
const establishedLosses = new WeakMap<object, ConfirmedProtectedReadLoss>();
type ConfirmedReadEvidence = Readonly<{ scope: ProtectedReadScope; controls: readonly ScopedControlAccessBrowserProjection[]; revisionBasis: Readonly<Record<string, number>> | null }>;
const establishedReads = new WeakMap<object, ConfirmedReadEvidence>();
const actionEvidence = new WeakMap<QueryClient, Map<string, ConfirmedReadEvidence>>();

/** Endpoint adapters create this only after decoding a successful protected read. */
export function confirmedProtectedRead(scope: ProtectedReadScope, controls: readonly ScopedControlAccessBrowserProjection[] = [],
  revisionBasis: Readonly<Record<string, number>> | null = null): object {
  const evidence = Object.freeze({ kind: "confirmed-protected-read" });
  establishedReads.set(evidence, structuredClone({ scope, controls, revisionBasis }));
  return evidence;
}

/** Endpoint adapters call this only after interpreting a confirmed read denial. */
export function confirmedProtectedReadLoss(
  scope: ProtectedReadScope,
  liveResourceScope?: Readonly<Record<string, BrowserJsonValue>>,
  affectedScopes?: readonly ProtectedReadScope[],
): ConfirmedProtectedReadLoss {
  const result: ConfirmedProtectedReadLoss = {
    kind: "confirmed-read-loss",
    scope: structuredClone(scope),
    ...(liveResourceScope === undefined ? {} : { liveResourceScope: structuredClone(liveResourceScope) }),
    ...(affectedScopes === undefined ? {} : { affectedScopes: structuredClone(affectedScopes) }),
  };
  establishedLosses.set(result, structuredClone(result));
  return result;
}

function bindings(client: QueryClient): Bindings {
  let current = bindingsByClient.get(client);
  if (current === undefined) {
    current = { audit: new Set(), live: new Set() };
    bindingsByClient.set(client, current);
  }
  return current;
}

function sameIdentity(left: Identity, right: Identity): boolean {
  return left.actorId === right.actorId && left.sessionId === right.sessionId && left.workspaceId === right.workspaceId;
}

function isSessionIdentity(
  value: unknown,
): value is AuthenticatedSessionIdentityBrowserProjection {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }

  const record = value as Record<string, unknown>;
  return (
    typeof record.accountId === "string" &&
    typeof record.sessionId === "string" &&
    typeof record.originatingAttemptId === "string"
  );
}

function isSessionQuery(scope: ProtectedReadScope): boolean {
  const key = scope.queryKey;
  return (
    scope.resourceId === undefined &&
    key.length === 4 &&
    key[0] === "access-context" &&
    key[1] === "session" &&
    key[2] === scope.actorId &&
    key[3] === scope.sessionId
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function sameQueryKey(left: readonly unknown[], right: readonly unknown[]): boolean {
  try { return hashKey(left) === hashKey(right); } catch { return false; }
}

function isJson(value: unknown, ancestors = new Set<object>()): value is BrowserJsonValue {
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (typeof value !== "object" || ancestors.has(value)) return false;
  ancestors.add(value);
  try {
    if (Array.isArray(value)) return value.every((item) => isJson(item, ancestors));
    return isRecord(value) && Object.values(value).every((item) => isJson(item, ancestors));
  } finally {
    ancestors.delete(value);
  }
}

// The session endpoint is the only current provider that identifies a 401 as
// confirmed session loss. Other endpoint errors are not session decisions.
function isConfirmedSessionLoss(value: unknown, actorId: string, sessionId: string): boolean {
  if (!isRecord(value)) return false;
  if (value.kind === "readAccessLost") return value.actorId === actorId && value.sessionId === sessionId;
  if (value.kind === "confirmed-access-loss") return true;
  return value.kind === "http" && value.status === 401 &&
    isRecord(value.outcome) && value.outcome.kind === "confirmed-access-loss";
}

export class ProtectedReadQuery extends IProtectedReadQuery {
  private readonly reportOrigin: Identity | undefined;

  constructor(private readonly queryClient: QueryClient, reportOrigin?: Identity) {
    super();
    this.reportOrigin = reportOrigin === undefined ? undefined : { ...reportOrigin };
  }

  /** Listeners share the client and are removed with their owning view. */
  subscribeAuditReadLoss(scope: AuditReadLossScope, notify: () => void): () => void {
    const entry: AuditListener = { scope: { ...scope, filters: { ...scope.filters } }, notify };
    const listeners = bindings(this.queryClient).audit;
    listeners.add(entry);
    return () => { listeners.delete(entry); };
  }

  /** The session bootstrap owns this binding and releases it with the stream. */
  bindLiveScopeCleanup(closeScope: (scope: LiveLossScope) => void): () => void {
    const listeners = bindings(this.queryClient).live;
    listeners.add(closeScope);
    return () => { listeners.delete(closeScope); };
  }

  invalidateReportDecisions(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
    affectedScope: Readonly<Record<string, BrowserJsonValue>>,
  ): void {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const origin = this.reportOrigin;
    if (origin === undefined || current === null || !sameIdentity(current, origin) || origin.actorId !== selection.actorId || origin.workspaceId !== selection.workspaceId) return;
    for (const queryKey of DeliveryReportQueryKeys.decisions(origin.sessionId, selection, affectedScope)) {
      actionEvidence.get(this.queryClient)?.delete(hashKey(queryKey));
      void this.queryClient.invalidateQueries({ queryKey, exact: true });
    }
  }

  private matchesCurrentContext(scope: ProtectedReadScope): boolean {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    return (
      current !== null &&
      current.actorId === scope.actorId &&
      current.sessionId === scope.sessionId &&
      current.workspaceId === scope.workspaceId
    );
  }

  private markStale(scope: ProtectedReadScope): void {
    if (!isSessionQuery(scope) && !matchesProtectedQueryScope(scope.queryKey, scope)) return;
    actionEvidence.get(this.queryClient)?.delete(hashKey(scope.queryKey));
    void this.queryClient.invalidateQueries({
      queryKey: scope.queryKey,
      exact: true,
      refetchType: "none",
    });
  }

  /** A control is presentation evidence, scoped to its originating read and revision. */
  actionDecision(scope: ProtectedReadScope, action: string, resourceId: string, revision: number | null,
                 revisionBasis: Readonly<Record<string, number>> | null = null): "allowed" | "denied" | "unavailable" {
    if (!this.matchesCurrentContext(scope) || !matchesProtectedQueryScope(scope.queryKey, scope)) return "unavailable";
    const evidence = actionEvidence.get(this.queryClient)?.get(hashKey(scope.queryKey));
    if (evidence === undefined || !sameIdentity(evidence.scope, scope) || evidence.scope.resourceId !== scope.resourceId ||
        JSON.stringify(Object.entries(evidence.revisionBasis ?? {}).sort()) !==
        JSON.stringify(Object.entries(revisionBasis ?? {}).sort()) || (evidence.revisionBasis === null) !== (revisionBasis === null)) return "unavailable";
    const match = evidence.controls.find(control => control.action === action && control.resourceId === resourceId && control.field === null && control.relationship === null);
    if (match === undefined || match.resourceRevision !== revision) return "unavailable";
    return match.decision;
  }

  subscribe(
    scope: ProtectedReadScope,
    result: unknown,
    error?: unknown,
  ): ProtectedReadSettlement {
    if (!this.matchesCurrentContext(scope)) {
      return "obsolete";
    }
    if (!isSessionQuery(scope) && !matchesProtectedQueryScope(scope.queryKey, scope)) return "obsolete";

    // 
    // A failed check retains the originating query and does not establish loss.
    if (error !== undefined && error !== null) {
      if (isRecord(error) && establishedLosses.has(error)) return this.subscribe(scope, error);
      this.markStale(scope);
      return "stale";
    }

    if (isSessionQuery(scope)) {
      return this.reconcile(scope, result);
    }
    const confirmedLoss = isRecord(result) ? establishedLosses.get(result) : undefined;
    if (confirmedLoss !== undefined) {
      const origin = confirmedLoss.scope;
      if (origin.actorId !== scope.actorId || origin.sessionId !== scope.sessionId ||
          origin.workspaceId !== scope.workspaceId || origin.resourceId !== scope.resourceId ||
          !Array.isArray(origin.queryKey) || !sameQueryKey(origin.queryKey, scope.queryKey)) return "obsolete";
      const live = confirmedLoss.liveResourceScope;
      // A provider supplies this only when the confirmed loss also affects the
      // workspace-wide live delivery, not merely the selected resource.
      if (live !== undefined && (!isRecord(live) || !isJson(live))) return "obsolete";
      const affected = confirmedLoss.affectedScopes ?? [];
      if (!Array.isArray(affected) || affected.some(item => !sameIdentity(item, scope) ||
          !Array.isArray(item.queryKey) || !matchesProtectedQueryScope(item.queryKey, item))) return "obsolete";
      this.removeConfirmedLoss(scope, live as Readonly<Record<string, BrowserJsonValue>> | undefined);
      for (const item of affected) this.removeConfirmedLoss(item);
      return "read-access-lost";
    }
    // A successful page is not itself an access decision. Failed or
    // unavailable checks must retain the originating data as stale.
    if (isRecord(result) && (result.kind === "unavailable" || result.kind === "denied" || result.kind === "stale")) {
      this.markStale(scope);
      return "stale";
    }
    const confirmed = isRecord(result) ? establishedReads.get(result) : undefined;
    if (confirmed === undefined) { this.markStale(scope); return "stale"; }
    if (!sameIdentity(confirmed.scope, scope) || confirmed.scope.resourceId !== scope.resourceId ||
        !sameQueryKey(confirmed.scope.queryKey, scope.queryKey)) return "obsolete";
    const validControl = (control: ScopedControlAccessBrowserProjection): boolean =>
      isRecord(control) && control.actorId === scope.actorId && control.workspaceId === scope.workspaceId &&
      typeof control.resourceId === "string" && control.resourceId.length > 0 && typeof control.action === "string" && control.action.length > 0 &&
      (control.field === null || typeof control.field === "string") && (control.relationship === null || typeof control.relationship === "string") &&
      (control.decision === "allowed" || control.decision === "denied" || control.decision === "unavailable") &&
      (control.resourceRevision === null || Number.isSafeInteger(control.resourceRevision) && control.resourceRevision >= 0) &&
      (control.workflowRevision === null || Number.isSafeInteger(control.workflowRevision) && control.workflowRevision >= 0) &&
      Array.isArray(control.permittedWorkflowDestinations) && control.permittedWorkflowDestinations.every(item => ["backlog", "in_progress", "review", "done"].includes(item));
    if (!Array.isArray(confirmed.controls) || !confirmed.controls.every(validControl) ||
        new Set(confirmed.controls.map(control => JSON.stringify([control.action, control.resourceId, control.field, control.relationship]))).size !== confirmed.controls.length ||
        confirmed.revisionBasis !== null && (!isRecord(confirmed.revisionBasis) || Object.entries(confirmed.revisionBasis).some(([key, value]) =>
          !key || !Number.isSafeInteger(value) || value < 0))) { this.markStale(scope); return "stale"; }
    let evidence = actionEvidence.get(this.queryClient);
    if (evidence === undefined) { evidence = new Map(); actionEvidence.set(this.queryClient, evidence); }
    evidence.set(hashKey(scope.queryKey), confirmed);
    return "accepted";
  }

  reconcile(scope: ProtectedReadScope, sessionResult: unknown): ProtectedReadSettlement {
    if (!this.matchesCurrentContext(scope)) {
      return "obsolete";
    }

    if (isSessionQuery(scope)) {
      const committed = getCommittedSession();
      if (committed === null || committed.accountId !== scope.actorId || committed.sessionId !== scope.sessionId) return "obsolete";
      if (isSessionIdentity(sessionResult) && sessionResult.originatingAttemptId !== committed.originatingAttemptId) return "obsolete";
    }

    if (isSessionQuery(scope) && isSessionIdentity(sessionResult)) {
      if (
        sessionResult.accountId !== scope.actorId ||
        sessionResult.sessionId !== scope.sessionId
      ) {
        return "obsolete";
      }
      return "accepted";
    }

    if (isSessionQuery(scope) && isConfirmedSessionLoss(sessionResult, scope.actorId, scope.sessionId)) {
      this.removeConfirmedSessionLoss(scope);
      return "read-access-lost";
    } else if (isSessionQuery(scope)) {
      this.markStale(scope);
      return "stale";
    } else {
      return this.subscribe(scope, sessionResult);
    }
  }

  reconcileSessionLoss(scope: SessionRecheckOrigin, result: ConfirmedSessionReadLoss): void;
  reconcileSessionLoss(
    session: AuthenticatedSessionIdentityBrowserProjection,
    workspaceId: string | null,
    result: unknown,
  ): void;
  reconcileSessionLoss(
    origin: AuthenticatedSessionIdentityBrowserProjection | SessionRecheckOrigin,
    workspaceOrResult: string | null | ConfirmedSessionReadLoss,
    response?: unknown,
  ): void {
    const session = "accountId" in origin ? { actorId: origin.accountId, sessionId: origin.sessionId } : origin;
    const workspaceId = "accountId" in origin ? workspaceOrResult as string | null : origin.workspaceId;
    const result = "accountId" in origin ? response : workspaceOrResult;
    if (!isConfirmedSessionLoss(result, session.actorId, session.sessionId)) return;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (workspaceId === null) {
      if (current !== null) return;
      this.removeSessionData(session.actorId, session.sessionId);
      return;
    }
    if (typeof workspaceId !== "string") return;
    this.removeConfirmedSessionLoss({ actorId: session.actorId, sessionId: session.sessionId, workspaceId });
  }

  removeConfirmedSessionLoss(scope: Readonly<{ actorId: string; sessionId: string; workspaceId: string }>): void {
    if (!this.matchesCurrentContext({ ...scope, queryKey: [] })) return;
    this.removeSessionData(scope.actorId, scope.sessionId);
  }

  removeConfirmedWorkspaceLoss(scope: Readonly<{ actorId: string; sessionId: string; workspaceId: string }>): void {
    if (!this.matchesCurrentContext({ ...scope, queryKey: [] })) return;
    for (const listener of bindings(this.queryClient).audit) {
      if (sameIdentity(listener.scope, scope)) listener.notify();
    }
    for (const close of bindings(this.queryClient).live) close({ ...scope, resourceScope: {} });
    for (const queryKey of selectWorkspaceProtectedQueryKeys(this.queryClient, scope)) {
      actionEvidence.get(this.queryClient)?.delete(hashKey(queryKey));
      this.queryClient.removeQueries({ queryKey, exact: true });
    }
    // The authenticated session may still be valid in another workspace.
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current !== null && sameIdentity(current, scope)) UseWorkspaceUiStore.getState().clearWorkspace(scope);
  }

  private removeSessionData(actorId: string, sessionId: string): void {
    const committed = getCommittedSession();
    if (committed === null || committed.accountId !== actorId || committed.sessionId !== sessionId) return;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    for (const listener of bindings(this.queryClient).audit) {
      if (listener.scope.actorId === actorId && listener.scope.sessionId === sessionId) listener.notify();
    }
    if (current !== null && current.actorId === actorId && current.sessionId === sessionId) {
      for (const close of bindings(this.queryClient).live) close({ actorId, sessionId, workspaceId: current.workspaceId, resourceScope: {} });
    }
    for (const queryKey of selectSessionProtectedQueryKeys(this.queryClient, { actorId, sessionId })) {
      actionEvidence.get(this.queryClient)?.delete(hashKey(queryKey));
      this.queryClient.removeQueries({ queryKey, exact: true });
    }
    clearCommittedSessionForConfirmedLoss({ actorId, sessionId });
    const afterCleanup = UseWorkspaceUiStore.getState().acceptedContext;
    if (afterCleanup !== null && afterCleanup.actorId === actorId && afterCleanup.sessionId === sessionId) {
      UseWorkspaceUiStore.getState().clearSession();
    }
  }

  removeConfirmedLoss(scope: ProtectedReadScope, liveResourceScope?: Readonly<Record<string, BrowserJsonValue>>): void {
    if (!this.matchesCurrentContext(scope)) {
      return;
    }

    // 
    // The caller must have established confirmed loss for this exact scope.
    if (scope.resourceId === undefined && isSessionQuery(scope)) {
      this.removeConfirmedSessionLoss(scope);
      return;
    }
    if (!matchesProtectedQueryScope(scope.queryKey, scope)) return;
    for (const listener of bindings(this.queryClient).audit) {
      if (!sameIdentity(listener.scope, scope)) continue;
      const key = administrationQueryScopes.audit(listener.scope, listener.scope.filters);
      if (key.length === scope.queryKey.length && key.every((value, index) => value === scope.queryKey[index])) listener.notify();
    }
    if (liveResourceScope !== undefined) {
      for (const close of bindings(this.queryClient).live) close({ ...scope, resourceScope: liveResourceScope });
    }
    actionEvidence.get(this.queryClient)?.delete(hashKey(scope.queryKey));
    this.queryClient.removeQueries({ queryKey: scope.queryKey, exact: true });
  }
}

// 
