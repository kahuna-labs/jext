import { MutationObserver, type MutationFunctionContext } from "@tanstack/react-query";
import {
  AccountSessionInterface,
  type AccountOutcome,
  type SessionScope,
} from "../api/AccountSessionInterface";
import type { AccountSessionRevocationTransportResponse, AccountSessionTransportRow } from "../api/accountSchemas";
import { AccessContextCoordinator } from "../coordinators/AccessContextCoordinator";
import { accountQueryKeys, administrationQueryScopes, type QueryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import { sessionCoordinatorBindingStore } from "../contracts/dependencyInjection";
import { getCommittedSession } from "./AccountSignInMutation";

type SessionActionOrigin = Readonly<{
  actorId: string;
  accountId: string;
  sessionId: string;
  listKind: "own" | "administration" | "logout";
  workspaceId?: string;
  browserSessionId?: string;
}>;

type SessionActionSnapshot = SessionActionOrigin & Readonly<{
  browserSessionId: string;
  originatingAttemptId: string;
}>;

type SessionActionFailureKind = Exclude<AccountOutcome<never>["kind"], "confirmed">;

/** A request that did not establish a matching revocation. */
export class SessionActionFailure extends Error {
  constructor(readonly kind: SessionActionFailureKind) {
    super(`Session revocation ${kind}`);
    this.name = "SessionActionFailure";
  }
}

/** The revocation is confirmed even if a subsequent refresh or recheck fails. */
export class SessionReconciliationError extends Error {
  constructor(readonly listRefreshFailed: boolean, readonly identityRecheckFailed: boolean) {
    super("Session revocation confirmed, but reconciliation failed");
    this.name = "SessionReconciliationError";
  }
}

export function sessionActionFailureMessage(error: unknown, action = "Session revocation"): string {
  if (error instanceof SessionReconciliationError) {
    const unavailable = [
      error.listRefreshFailed ? "the session list refresh" : null,
      error.identityRecheckFailed ? "the identity recheck" : null,
    ].filter((item): item is string => item !== null).join(" and ");
    return `${action} confirmed, but ${unavailable} was unavailable.`;
  }
  const kind = error instanceof SessionActionFailure ? error.kind : "uncertain";
  switch (kind) {
    case "denied": return `${action} was denied.`;
    case "unavailable": return `${action} is unavailable.`;
    case "rejected": return `${action} was rejected.`;
    case "conflict": return `${action} conflicted with another change.`;
    case "uncertain": return `${action} outcome is uncertain.`;
  }
}

const pendingTargets = new Map<string, symbol>();

function targetKey(origin: SessionActionOrigin): string {
  return JSON.stringify([origin.actorId, origin.accountId, origin.sessionId]);
}

export class AccountSessionActionMutation {
  constructor(
    private readonly queryClient: QueryClient,
    private readonly accessContextCoordinator: AccessContextCoordinator,
    private readonly accountSession = new AccountSessionInterface(),
  ) {}

  private scopeFor(origin: SessionActionOrigin): SessionScope {
    if (!origin.actorId.trim() || !origin.accountId.trim() || !origin.sessionId.trim()) {
      throw new SessionActionFailure("unavailable");
    }
    if (origin.listKind === "administration") {
      if (!origin.workspaceId?.trim()) throw new SessionActionFailure("unavailable");
      return { kind: "administrative", actorId: origin.actorId,
        workspaceId: origin.workspaceId, accountId: origin.accountId };
    }
    if (origin.actorId !== origin.accountId) throw new SessionActionFailure("unavailable");
    return { kind: "own", actorId: origin.actorId, accountId: origin.accountId };
  }

  private matchesBrowserSession(origin: SessionActionSnapshot): boolean {
    const binding = sessionCoordinatorBindingStore.getSnapshot();
    const session = getCommittedSession();
    return binding?.coordinator === this.accessContextCoordinator && session !== null &&
      session.accountId === origin.actorId && session.sessionId === origin.browserSessionId &&
      session.originatingAttemptId === origin.originatingAttemptId &&
      binding.session.accountId === session.accountId && binding.session.sessionId === session.sessionId &&
      binding.session.originatingAttemptId === session.originatingAttemptId;
  }

  private requireEligibleTarget(origin: SessionActionSnapshot): void {
    const confirmed = this.accessContextCoordinator.currentConfirmedSession();
    if (!this.matchesBrowserSession(origin) || confirmed === null ||
        confirmed.accountId !== origin.actorId || confirmed.sessionId !== origin.browserSessionId ||
        confirmed.originatingAttemptId !== origin.originatingAttemptId) {
      throw new SessionActionFailure("unavailable");
    }
    if (origin.listKind === "logout") {
      if (origin.actorId !== origin.accountId || origin.sessionId !== origin.browserSessionId) {
        throw new SessionActionFailure("unavailable");
      }
      return;
    }

    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || context.actorId !== origin.actorId || context.sessionId !== origin.browserSessionId ||
        (origin.listKind === "administration" && context.workspaceId !== origin.workspaceId)) {
      throw new SessionActionFailure("unavailable");
    }

    const query = this.queryClient.getQueryCache().find({
      queryKey: origin.listKind === "administration"
        ? administrationQueryScopes.sessions(context, origin.accountId)
        : accountQueryKeys.sessions(origin.actorId, origin.accountId),
      exact: true,
    });
    const rows: unknown = query?.state.data;
    if (query === undefined || query.getObserversCount() === 0 || query.state.status !== "success" ||
        query.state.fetchStatus !== "idle" || query.state.isInvalidated || !Array.isArray(rows)) {
      throw new SessionActionFailure("unavailable");
    }
    const target = (rows as AccountSessionTransportRow[]).find((row) => row?.sessionId === origin.sessionId);
    if (target?.revocationDecision === "denied") throw new SessionActionFailure("denied");
    if (target === undefined || target.revoked !== false || target.revocationDecision !== "allowed") {
      throw new SessionActionFailure("unavailable");
    }
  }

  private confirmedRevocation(
    result: Awaited<ReturnType<AccountSessionInterface["revokeSession"]>>,
    origin: SessionActionSnapshot,
  ): AccountSessionRevocationTransportResponse {
    if (result.outcome.kind !== "confirmed") throw new SessionActionFailure(result.outcome.kind);
    const value = result.outcome.value;
    if (value.sessionId !== origin.sessionId || value.revoked !== true) {
      throw new SessionActionFailure("uncertain");
    }
    return value;
  }

  private invalidateOriginatingList(client: QueryClient, origin: SessionActionSnapshot): Promise<void> {
    if (origin.listKind === "administration") {
      if (origin.workspaceId === undefined) return Promise.resolve();
      const scope = { actorId: origin.actorId, sessionId: origin.browserSessionId, workspaceId: origin.workspaceId };
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      const canRefresh = this.matchesBrowserSession(origin) && current !== null &&
        current.actorId === origin.actorId && current.sessionId === origin.browserSessionId &&
        current.workspaceId === origin.workspaceId;
      return client.invalidateQueries({ queryKey: administrationQueryScopes.sessions(scope, origin.accountId), exact: true,
        refetchType: canRefresh ? "active" : "none" },
        { throwOnError: true });
    }
    // Own-list keys do not include the browser session; do not invalidate a replacement login's list.
    if (!this.matchesBrowserSession(origin)) return Promise.resolve();
    return client.invalidateQueries({ queryKey: accountQueryKeys.sessions(origin.actorId, origin.accountId), exact: true },
      { throwOnError: true });
  }

  private async recheckOriginatingSession(origin: SessionActionSnapshot): Promise<void> {
    if (this.matchesBrowserSession(origin)) {
      // The browser identity remains the same even if its workspace changed.
      await this.accessContextCoordinator.recheckSession();
    }
  }

  async revoke(origin: SessionActionOrigin): Promise<void> {
    const session = getCommittedSession();
    if (session === null || session.accountId !== origin.actorId ||
        (origin.browserSessionId !== undefined && origin.browserSessionId !== session.sessionId)) {
      throw new SessionActionFailure("unavailable");
    }
    const snapshot: SessionActionSnapshot = {
      ...origin,
      browserSessionId: session.sessionId,
      originatingAttemptId: session.originatingAttemptId,
    };
    const scope = this.scopeFor(snapshot);
    const key = targetKey(snapshot);
    if (pendingTargets.has(key)) throw new SessionActionFailure("unavailable");

    const token = Symbol("session-revocation");
    const observer = new MutationObserver<AccountSessionRevocationTransportResponse, Error, SessionActionSnapshot, symbol>(
      this.queryClient, {
        retry: false,
        onMutate: () => token,
        mutationFn: async (variables) => {
          this.requireEligibleTarget(variables);
          let result: Awaited<ReturnType<AccountSessionInterface["revokeSession"]>>;
          try {
            result = await this.accountSession.revokeSession(scope, variables.sessionId);
          } catch {
            throw new SessionActionFailure("uncertain");
          }
          return this.confirmedRevocation(result, variables);
        },
        onSettled: (data, error, variables, onMutateResult, context) =>
          this.onSettled(data, error, variables, onMutateResult, context),
      },
    );
    pendingTargets.set(key, token);
    try {
      await observer.mutate(snapshot);
    } finally {
      // Also release if TanStack fails before invoking this mutation's onMutate.
      if (pendingTargets.get(key) === token) pendingTargets.delete(key);
    }
  }

  async onSettled(
    data: AccountSessionRevocationTransportResponse | undefined,
    error: Error | null,
    variables: SessionActionOrigin,
    onMutateResult: unknown,
    context: MutationFunctionContext,
  ): Promise<void> {
    const key = targetKey(variables);
    try {
      if (error !== null) return;
      if (data === undefined || data.sessionId !== variables.sessionId || data.revoked !== true) {
        throw new SessionActionFailure("uncertain");
      }
      const snapshot = variables as Partial<SessionActionSnapshot>;
      if (!snapshot.browserSessionId || !snapshot.originatingAttemptId) {
        throw new SessionActionFailure("uncertain");
      }
      const origin = variables as SessionActionSnapshot;
      try {
        this.scopeFor(origin);
      } catch {
        throw new SessionActionFailure("uncertain");
      }
      if (origin.listKind === "logout" && origin.sessionId !== origin.browserSessionId) {
        throw new SessionActionFailure("uncertain");
      }
      let listRefreshFailed = false;
      let identityRecheckFailed = false;
      try {
        await this.invalidateOriginatingList(context.client, origin);
      } catch {
        listRefreshFailed = true;
      }
      try {
        await this.recheckOriginatingSession(origin);
      } catch {
        identityRecheckFailed = true;
      }
      if (listRefreshFailed || identityRecheckFailed) {
        throw new SessionReconciliationError(listRefreshFailed, identityRecheckFailed);
      }
    } finally {
      if (pendingTargets.get(key) === onMutateResult) pendingTargets.delete(key);
    }
  }
}
