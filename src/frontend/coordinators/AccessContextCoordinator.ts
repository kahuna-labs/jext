import { AccountSessionInterface } from "../api/AccountSessionInterface";
import { DeliveryScopeInterface } from "../api/DeliveryScopeInterface";
import { acceptConfirmedSessionCsrf, clearConfirmedSessionCsrf } from "../api/SharedApiClient";
import { RemoteCallCoordinationGuard } from "../api/RemoteCallCoordinationGuard";
import { WorkspaceContextInterface, type WorkspaceDiscoveryOutcome } from "../api/WorkspaceContextInterface";
import {
  IAccessContextCoordinator,
  type ConfirmedAccessContext,
  type IProtectedReadQuery,
  type SessionRecheckOrigin,
} from "../contracts/dependencyInjection";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  AuthenticatedSessionIdentityBrowserProjection,
} from "../models/browserProjections";
import { ProtectedReadQuery } from "../queries/ProtectedReadQuery";
import { getCommittedSession } from "../mutations/AccountSignInMutation";
import type { QueryClient } from "../queries/QueryClient";
import { clearSavedSelection, isCurrentDeliverySprint, readSavedSelection, rememberSelection, withResolvedSprint } from "../state/deliverySelection";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type DiscoveryRequest = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId?: string;
}>;

type SessionScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  queryKey: readonly unknown[];
}>;

function sameSession(
  left: AuthenticatedSessionIdentityBrowserProjection,
  right: AuthenticatedSessionIdentityBrowserProjection,
): boolean {
  return (
    left.accountId === right.accountId &&
    left.sessionId === right.sessionId &&
    left.originatingAttemptId === right.originatingAttemptId
  );
}

function sessionQueryKey(
  session: AuthenticatedSessionIdentityBrowserProjection,
): readonly unknown[] {
  return ["access-context", "session", session.accountId, session.sessionId];
}

function discoveryQueryKey(
  context: Pick<
    AcceptedWorkspaceDeliveryContextBrowserProjection,
    "actorId" | "sessionId" | "workspaceId"
  >,
): readonly unknown[] {
  return [
    "access-context",
    "discovery",
    context.actorId,
    context.sessionId,
    context.workspaceId,
  ];
}

export function sessionGuardContextId(
  session: AuthenticatedSessionIdentityBrowserProjection,
): string {
  return JSON.stringify([
    session.accountId,
    session.sessionId,
    session.originatingAttemptId,
  ]);
}

export class AccessContextCoordinator extends IAccessContextCoordinator {
  private disposed = false;
  private discoveryGeneration = 0;
  private discoveryOrigin: Pick<AcceptedWorkspaceDeliveryContextBrowserProjection,
    "actorId" | "sessionId" | "workspaceId" | "projectId"> | null = null;
  private readonly contextListeners = new Set<
    (context: ConfirmedAccessContext | null) => void
  >();
  private unsubscribeWorkspace: (() => void) | null = null;

  private committedSession: AuthenticatedSessionIdentityBrowserProjection | null =
    null;

  private confirmedSession: AuthenticatedSessionIdentityBrowserProjection | null =
    null;

  private contextAtActivation: AcceptedWorkspaceDeliveryContextBrowserProjection | null =
    null;

  private readonly protectedRead: IProtectedReadQuery;

  constructor(
    private readonly queryClient: QueryClient,
    protectedRead?: IProtectedReadQuery,
    private readonly accountSession = new AccountSessionInterface(),
    private readonly workspaceContext = new WorkspaceContextInterface(),
    private readonly guard = new RemoteCallCoordinationGuard(),
  ) {
    super();
    this.protectedRead = protectedRead ?? new ProtectedReadQuery(queryClient);
    queryClient.setQueryDefaults(["access-context"], { gcTime: Infinity });
  }

  private confirmedContext(): ConfirmedAccessContext | null {
    const session = this.confirmedSession;
    if (this.disposed || session === null || !this.isCommitted(session)) return null;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      current !== null &&
      (current.actorId !== session.accountId || current.sessionId !== session.sessionId)
    ) return null;
    return { session, workspace: current };
  }

  private publishConfirmedContext(): void {
    const context = this.confirmedContext();
    if (context?.workspace && UseWorkspaceUiStore.getState().restoringSelectionSessionId !== context.session.sessionId) {
      rememberSelection(context.workspace);
    }
    for (const listener of this.contextListeners) listener(context);
  }

  subscribeConfirmedContext(
    listener: (context: ConfirmedAccessContext | null) => void,
  ): () => void {
    if (this.disposed) {
      listener(null);
      return () => {};
    }
    this.contextListeners.add(listener);
    if (this.unsubscribeWorkspace === null) {
      this.unsubscribeWorkspace = UseWorkspaceUiStore.subscribe((state, previous) => {
        if (state.acceptedContext !== previous.acceptedContext) {
          if (state.acceptedContext === null && previous.acceptedContext !== null && this.confirmedSession !== null &&
              previous.acceptedContext.sessionId === this.confirmedSession.sessionId &&
              previous.acceptedContext.actorId === this.confirmedSession.accountId) clearSavedSelection(this.confirmedSession);
          this.publishConfirmedContext();
        }
      });
    }
    listener(this.confirmedContext());
    return () => {
      this.contextListeners.delete(listener);
      if (this.contextListeners.size === 0) {
        this.unsubscribeWorkspace?.();
        this.unsubscribeWorkspace = null;
      }
    };
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.discoveryGeneration += 1;
    const current = getCommittedSession();
    if (this.committedSession !== null && (
      current === null || current.sessionId !== this.committedSession.sessionId ||
      sameSession(current, this.committedSession)
    )) clearConfirmedSessionCsrf(this.committedSession.sessionId);
    if (this.committedSession !== null && (
      current === null || current.sessionId !== this.committedSession.sessionId ||
      sameSession(current, this.committedSession)
    )) {
      const { accountId, sessionId } = this.committedSession;
      this.queryClient.removeQueries({ queryKey: ["access-context", "session", accountId, sessionId], exact: true });
      this.queryClient.removeQueries({ queryKey: ["access-context", "workspace-choices", accountId, sessionId], exact: true });
      this.queryClient.removeQueries({ queryKey: ["access-context", "discovery", accountId, sessionId] });
    }
    if (this.committedSession !== null) {
      this.guard.clearContext(sessionGuardContextId(this.committedSession));
      UseWorkspaceUiStore.getState().setSelectionRestore(this.committedSession.sessionId, false);
    }
    this.committedSession = null;
    this.confirmedSession = null;
    this.contextAtActivation = null;
    this.publishConfirmedContext();
    this.contextListeners.clear();
    this.unsubscribeWorkspace?.();
    this.unsubscribeWorkspace = null;
  }

  private client(): QueryClient {
    return this.queryClient;
  }

  private reconciler(): IProtectedReadQuery {
    return this.protectedRead;
  }

  /** Session identity remains available even when workspace discovery is stale. */
  currentConfirmedSession(): AuthenticatedSessionIdentityBrowserProjection | null {
    const session = this.confirmedSession;
    return session !== null && this.isCommitted(session) ? { ...session } : null;
  }

  /** Correlate an established workspace with the current session, independent of discovery freshness. */
  isCurrentCommittedSession(context: Readonly<{ actorId: string; sessionId: string; workspaceId: string }>): boolean {
    const session = this.currentConfirmedSession();
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    return session !== null && current !== null && session.accountId === context.actorId &&
      session.sessionId === context.sessionId && current.actorId === context.actorId &&
      current.sessionId === context.sessionId && current.workspaceId === context.workspaceId;
  }

  private isCommitted(
    session: AuthenticatedSessionIdentityBrowserProjection,
  ): boolean {
    const current = getCommittedSession();
    return (
      !this.disposed && current !== null && sameSession(current, session) &&
      this.committedSession !== null &&
      sameSession(this.committedSession, session)
    );
  }

  private sessionScope(
    session: AuthenticatedSessionIdentityBrowserProjection,
  ): SessionScope | null {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      context === null ||
      context.actorId !== session.accountId ||
      context.sessionId !== session.sessionId
    ) {
      return null;
    }
    return {
      actorId: context.actorId,
      sessionId: context.sessionId,
      workspaceId: context.workspaceId,
      queryKey: sessionQueryKey(session),
    };
  }

  private matchesDiscoveryOrigin(
    request: Pick<DiscoveryRequest, "actorId" | "sessionId">,
  ): boolean {
    const session = this.confirmedSession;
    if (
      session === null ||
      !this.isCommitted(session) ||
      session.accountId !== request.actorId ||
      session.sessionId !== request.sessionId
    ) {
      return false;
    }

    const current = UseWorkspaceUiStore.getState().acceptedContext;
    return (
      current === null ||
      (current.actorId === request.actorId &&
        current.sessionId === request.sessionId) ||
      current === this.contextAtActivation
    );
  }

  private async readMatchingSession(
    origin: AuthenticatedSessionIdentityBrowserProjection,
    requireWorkspaceMatch = false,
  ): Promise<AuthenticatedSessionIdentityBrowserProjection | null> {
    const scope = this.sessionScope(origin);
    const stillCurrent = (): boolean => {
      if (!this.isCommitted(origin)) return false;
      if (!requireWorkspaceMatch) return true;
      if (scope === null) return this.sessionScope(origin) === null;
      const current = this.sessionScope(origin);
      return current !== null && current.workspaceId === scope.workspaceId;
    };
    try {
      const outcome = await this.accountSession.readSession();
      if (!stillCurrent()) return null;
      if (outcome.outcome.kind === "confirmed-access-loss") {
        clearConfirmedSessionCsrf(origin.sessionId);
        if (this.confirmedSession !== null && sameSession(this.confirmedSession, origin)) {
          this.confirmedSession = null;
          this.publishConfirmedContext();
        }
        const lossScope = this.sessionScope(origin);
        const current = UseWorkspaceUiStore.getState().acceptedContext;
        if (lossScope === null && current !== null && current === this.contextAtActivation &&
            (current.actorId !== origin.accountId || current.sessionId !== origin.sessionId)) {
          UseWorkspaceUiStore.getState().clearSession();
        }
        this.reconciler().reconcileSessionLoss(origin, lossScope?.workspaceId ?? null, outcome);
        return null;
      }
      if (outcome.outcome.kind !== "confirmed") throw new Error("Session read is unavailable");
      const { session: result, csrfEvidence } = outcome.outcome;
      if (!sameSession(origin, result)) throw new Error("Session read does not match the committed identity");
      acceptConfirmedSessionCsrf({ accountId: result.accountId, sessionId: result.sessionId, csrfToken: csrfEvidence });
      return {
        accountId: result.accountId,
        sessionId: result.sessionId,
        originatingAttemptId: result.originatingAttemptId,
      };
    } catch (error) {
      const currentScope = this.sessionScope(origin);
      if (
        this.isCommitted(origin) &&
        scope !== null &&
        currentScope !== null &&
        currentScope.workspaceId === scope.workspaceId
      ) {
        this.reconciler().subscribe(scope, null, error);
      }
      throw error;
    }
  }

  // 
  async onCommittedSession(
    session: AuthenticatedSessionIdentityBrowserProjection,
  ): Promise<void> {
    await this.activateCommittedSession(session);
  }

  async activateCommittedSession(
    context: AuthenticatedSessionIdentityBrowserProjection,
  ): Promise<void> {
    const current = getCommittedSession();
    if (this.disposed || current === null || !sameSession(current, context)) return;
    if (
      this.committedSession === null ||
      !sameSession(this.committedSession, context)
    ) {
      if (this.committedSession !== null) {
        clearConfirmedSessionCsrf(this.committedSession.sessionId);
        this.guard.clearContext(sessionGuardContextId(this.committedSession));
      }
      this.committedSession = { ...context };
      this.confirmedSession = null;
      this.publishConfirmedContext();
      this.contextAtActivation =
        UseWorkspaceUiStore.getState().acceptedContext;
    }
    await this.bootstrap();
  }

  async bootstrap(): Promise<void> {
    const origin = this.committedSession;
    if (origin === null) {
      throw new Error("A committed session is required for bootstrap");
    }

    const release = this.guard.tryBeginAutomatic(
      sessionGuardContextId(origin),
      "session-bootstrap",
    );
    if (release === null) {
      return;
    }

    try {
      const confirmed = await this.readMatchingSession(origin);
      if (confirmed === null || !this.isCommitted(origin)) {
        return;
      }

      this.client().setQueryData(sessionQueryKey(confirmed), confirmed);
      const oldContext = UseWorkspaceUiStore.getState().acceptedContext;
      if (oldContext !== null && oldContext === this.contextAtActivation &&
          (oldContext.actorId !== confirmed.accountId || oldContext.sessionId !== confirmed.sessionId)) {
        UseWorkspaceUiStore.getState().clearSession();
      }
      this.confirmedSession = confirmed;
      this.publishConfirmedContext();
      await this.discover();
    } finally {
      release();
    }
  }

  // 
  async discover(): Promise<void> {
    const session = this.confirmedSession;
    if (session === null || !this.isCommitted(session)) {
      throw new Error("A matching confirmed session is required for discovery");
    }

    const before = UseWorkspaceUiStore.getState().acceptedContext;
    const release = this.guard.tryBeginAutomatic(
      sessionGuardContextId(session),
      "workspace-discovery",
    );
    if (release === null) {
      return;
    }
    const generation = this.beginDiscoverySelection();

    try {
      const choices = await this.workspaceContext.discover({
        actorId: session.accountId,
        sessionId: session.sessionId,
      });

      const current = UseWorkspaceUiStore.getState().acceptedContext;
      if (
        generation !== this.discoveryGeneration || !this.isCommitted(session) ||
        (before === null
          ? current !== null
          : current === null ||
            current.actorId !== before.actorId ||
            current.sessionId !== before.sessionId ||
            current.workspaceId !== before.workspaceId)
      ) {
        return;
      }

      const key = ["access-context", "workspace-choices", session.accountId, session.sessionId] as const;
      if (choices.kind !== "confirmed" || choices.scope.workspaceId !== null ||
          choices.scope.projectId !== null || choices.selectedWorkspaceId !== null ||
          choices.selectedProjectId !== null || choices.scope.actorId !== session.accountId ||
          choices.scope.sessionId !== session.sessionId) {
        this.client().removeQueries({ queryKey: key, exact: true });
        if (before !== null && before.actorId === session.accountId && before.sessionId === session.sessionId) {
          this.client().removeQueries({ queryKey: discoveryQueryKey(before), exact: true });
        }
        throw new Error("Workspace choices are unavailable or denied");
      }
      this.client().setQueryData(key, choices.workspaceChoices);
      if (before === null) {
        const saved = readSavedSelection(session);
        if (saved !== null && choices.workspaceChoices.some((choice) => choice.id === saved.workspaceId)) {
          await this.restoreSelection(session, saved, generation);
        } else if (saved !== null) {
          clearSavedSelection(session);
        }
        return;
      }
      if (before.actorId !== session.accountId || before.sessionId !== session.sessionId) return;
      if (!choices.workspaceChoices.some((choice) => choice.id === before.workspaceId)) {
        // Absence from discovery alone may mean only discovery authority was
        // lost. The scoped endpoint's 401 independently confirms that this
        // session is no longer admitted to the workspace.
        const scoped = await this.workspaceContext.discover({
          actorId: session.accountId, sessionId: session.sessionId, workspaceId: before.workspaceId,
        });
        if (generation !== this.discoveryGeneration || !this.isCommitted(session) ||
            UseWorkspaceUiStore.getState().acceptedContext !== before) return;
        if (scoped.kind === "denied" && scoped.status === 401 &&
            scoped.scope.actorId === before.actorId && scoped.scope.sessionId === before.sessionId &&
            scoped.scope.workspaceId === before.workspaceId && scoped.scope.projectId === null) {
          this.reconciler().removeConfirmedWorkspaceLoss({
            actorId: before.actorId, sessionId: before.sessionId, workspaceId: before.workspaceId,
          });
          return;
        }
        this.client().removeQueries({ queryKey: discoveryQueryKey(before), exact: true });
        throw new Error("The selected workspace is no longer available in discovery");
      }
      const request: DiscoveryRequest = {
        actorId: session.accountId, sessionId: session.sessionId, workspaceId: before.workspaceId,
        ...(before.projectId === null ? {} : { projectId: before.projectId }),
      };
      const result = await this.workspaceContext.discover(request);
      if (generation === this.discoveryGeneration && this.isCommitted(session) &&
          UseWorkspaceUiStore.getState().acceptedContext === before) {
        if (result.kind === "denied" && result.status === 401 &&
            result.scope.actorId === before.actorId && result.scope.sessionId === before.sessionId &&
            result.scope.workspaceId === before.workspaceId && result.scope.projectId === (request.projectId ?? null)) {
          this.reconciler().removeConfirmedWorkspaceLoss({
            actorId: before.actorId, sessionId: before.sessionId, workspaceId: before.workspaceId,
          });
          return;
        }
        if (result.kind !== "confirmed") {
          this.client().removeQueries({ queryKey: discoveryQueryKey(before), exact: true });
          throw new Error("The workspace discovery is unavailable or denied");
        }
        this.reconcileDiscovery(result, request, generation);
        const accepted = UseWorkspaceUiStore.getState().acceptedContext;
        if (accepted === before || accepted === null || this.currentDiscovery(accepted) === undefined) {
          throw new Error("The workspace discovery could not be confirmed");
        }
      }
    } finally {
      release();
    }
  }

  private async restoreSelection(session: AuthenticatedSessionIdentityBrowserProjection,
    saved: NonNullable<ReturnType<typeof readSavedSelection>>, generation: number): Promise<void> {
    const workspace = { actorId: session.accountId, sessionId: session.sessionId, workspaceId: saved.workspaceId };
    let request: DiscoveryRequest = saved.projectId === null ? workspace : { ...workspace, projectId: saved.projectId };
    let result = await this.workspaceContext.discover(request);
    if (!this.isCurrentDiscoverySelection(generation, request)) return;
    if (result.kind === "denied" && request.projectId !== undefined) {
      request = workspace;
      result = await this.workspaceContext.discover(request);
      if (!this.isCurrentDiscoverySelection(generation, request)) return;
    }
    if (result.kind !== "confirmed") {
      if (result.kind === "denied") clearSavedSelection(session);
      return;
    }
    if (request.projectId === undefined || saved.sprintId === null) {
      this.commitDiscovery(result, request, saved.perspective);
      return;
    }

    const store = UseWorkspaceUiStore.getState();
    store.setSelectionRestore(session.sessionId, true);
    let restored = false;
    try {
      this.commitDiscovery(result, request, saved.perspective);
      await this.selectProjectSprint({ ...workspace, projectId: request.projectId }, generation, saved.sprintId);
      restored = true;
    } catch (error) {
      if (generation === this.discoveryGeneration && this.isCommitted(session)) throw error;
    } finally {
      store.setSelectionRestore(session.sessionId, false);
      const current = this.confirmedContext()?.workspace;
      if (current && this.isCommitted(session) && (restored || generation !== this.discoveryGeneration)) rememberSelection(current);
    }
  }

  async selectProjectSprint(scope: DiscoveryRequest & { projectId: string }, generation: number,
    savedSprintId?: string): Promise<void> {
    const currentScope = () => {
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      if (generation !== this.discoveryGeneration || !this.matchesDiscoveryOrigin(scope) || current === null ||
          current.actorId !== scope.actorId || current.sessionId !== scope.sessionId || current.workspaceId !== scope.workspaceId ||
          current.projectId !== scope.projectId || current.sprint !== null) return null;
      const canView = this.currentDiscovery(current)?.value.perspectives.some((entry) =>
        (entry.perspective === "Board" || entry.perspective === "Outline") && entry.decision === "allowed" && entry.posture !== "HIDDEN");
      return canView ? current : null;
    };
    if (currentScope() === null) return;
    const delivery = new DeliveryScopeInterface();
    let sprintId = savedSprintId;
    if (sprintId === undefined) {
      const today = new Date().toISOString().slice(0, 10);
      const cursors = new Set<string>();
      let continuation: string | null = null;
      do {
        const page = await delivery.discoverSprints(scope, continuation === null ? {} : { continuation });
        if (currentScope() === null) return;
        sprintId = page.sprints.find((sprint) => isCurrentDeliverySprint(sprint, today))?.sprintId;
        // Current Sprints precede historical ones in every continuation.
        if (page.sprints.length > 0) break;
        continuation = page.continuation;
        if (continuation === null || cursors.has(continuation)) break;
        cursors.add(continuation);
      } while (true);
    }
    if (sprintId === undefined || currentScope() === null) return;
    let sprint;
    try {
      sprint = await delivery.resolveSprint({ ...scope, sprintId, requestId: crypto.randomUUID() });
    } catch (error) {
      if (savedSprintId !== undefined && error instanceof Error && "status" in error &&
          (error.status === 403 || error.status === 404)) return;
      throw error;
    }
    const current = currentScope();
    if (current !== null) UseWorkspaceUiStore.getState().applyResolvedContext(withResolvedSprint(current, sprint));
  }

  // 
  beginDiscoverySelection(): number {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    this.discoveryOrigin = current === null ? null : {
      actorId: current.actorId, sessionId: current.sessionId,
      workspaceId: current.workspaceId, projectId: current.projectId,
    };
    return ++this.discoveryGeneration;
  }

  /** A multi-step navigation must not commit after a newer selection. */
  isCurrentDiscoverySelection(
    generation: number,
    request: DiscoveryRequest,
  ): boolean {
    if (generation !== this.discoveryGeneration || !this.matchesDiscoveryOrigin(request)) return false;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const origin = this.discoveryOrigin;
    if (origin === null || current === null) return origin === null && current === null;
    return current.actorId === origin.actorId && current.sessionId === origin.sessionId &&
      current.workspaceId === origin.workspaceId &&
      (current.projectId === origin.projectId ||
        (request.projectId !== undefined && current.projectId === request.projectId));
  }

  currentWorkspaceChoices(): readonly Readonly<{ id: string; label: string; revision: number }>[] | undefined {
    const session = this.confirmedSession;
    if (session === null || !this.isCommitted(session)) return undefined;
    const query = this.client().getQueryCache().find({
      queryKey: ["access-context", "workspace-choices", session.accountId, session.sessionId], exact: true,
    });
    if (query === undefined || query.state.status !== "success" || query.isStale()) return undefined;
    return query.state.data as readonly Readonly<{ id: string; label: string; revision: number }>[];
  }

  reconcileDiscovery(result: WorkspaceDiscoveryOutcome, request: DiscoveryRequest, generation: number): void {
    if (!this.isCurrentDiscoverySelection(generation, request)) {
      return;
    }

    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      request.projectId !== undefined &&
      (current === null ||
        current.actorId !== request.actorId ||
        current.sessionId !== request.sessionId ||
        current.workspaceId !== request.workspaceId)
    ) {
      return;
    }

    this.commitDiscovery(result, request);
  }

  applyDiscovery(
    result: WorkspaceDiscoveryOutcome,
    origin: Readonly<{
      actorId: string;
      sessionId: string;
      workspaceId: string;
      projectId?: string;
    }>,
  ): void {
    // A direct refresh is tied to the retained selection. Navigation to a
    // different selection must use reconcileDiscovery's generation check.
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current === null || current.actorId !== origin.actorId ||
        current.sessionId !== origin.sessionId || current.workspaceId !== origin.workspaceId ||
        current.projectId !== (origin.projectId ?? null)) return;
    this.commitDiscovery(result, origin);
  }

  private commitDiscovery(result: WorkspaceDiscoveryOutcome, origin: DiscoveryRequest, preferredPerspective?: string): void {
    if (!this.matchesDiscoveryOrigin(origin)) return;

    if (result.kind !== "confirmed" || result.scope.actorId !== origin.actorId ||
        result.scope.sessionId !== origin.sessionId || result.scope.workspaceId !== origin.workspaceId ||
        result.scope.projectId !== (origin.projectId ?? null) ||
        result.selectedWorkspaceId !== origin.workspaceId ||
        result.selectedProjectId !== (origin.projectId ?? null)) return;
    const previous = UseWorkspaceUiStore.getState().acceptedContext;
    const sameWorkspace = previous !== null && previous.actorId === origin.actorId &&
      previous.sessionId === origin.sessionId && previous.workspaceId === origin.workspaceId;
    const sameProject = sameWorkspace && previous.projectId === (origin.projectId ?? null);
    const supportedPerspectives = new Set([
      "For You", "Product Backlog", "Plan", "Outline", "Board", "People", "Timeline", "Pulse", "Administration", "Account",
    ]);
    const permitted = result.value.perspectives.filter((entry) =>
      supportedPerspectives.has(entry.perspective) && entry.decision === "allowed" && entry.posture !== "HIDDEN");
    const preferred = preferredPerspective ?? (sameWorkspace ? previous.perspective : undefined);
    const perspective = permitted.find((entry) => entry.perspective === preferred)?.perspective ?? permitted[0]?.perspective ?? "";
    const project = result.value.projects.find((entry) => entry.id === origin.projectId);
    const next: AcceptedWorkspaceDeliveryContextBrowserProjection = {
      actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
      perspective, projectId: origin.projectId ?? null,
      ...(project === undefined ? {} : { projectName: project.name }),
      teamId: sameProject ? previous.teamId : null,
      sprint: sameProject ? previous.sprint : null,
      interval: sameWorkspace ? previous.interval : null,
    };
    this.client().setQueryData(discoveryQueryKey(next), result);
    if (origin.projectId !== undefined) UseWorkspaceUiStore.getState().acceptProject(next);
    else UseWorkspaceUiStore.getState().acceptWorkspace(next);
  }

  // 
  currentDiscovery(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): Extract<WorkspaceDiscoveryOutcome, { kind: "confirmed" }> | undefined {
    const session = this.confirmedSession;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      session === null ||
      !this.isCommitted(session) ||
      current === null ||
      session.accountId !== context.actorId ||
      session.sessionId !== context.sessionId ||
      current.actorId !== context.actorId ||
      current.sessionId !== context.sessionId ||
      current.workspaceId !== context.workspaceId ||
      current.projectId !== context.projectId
    ) {
      return undefined;
    }

    const client = this.client();
    const query = client.getQueryCache().find({
      queryKey: discoveryQueryKey(context),
      exact: true,
    });
    if (
      query === undefined ||
      query.state.status !== "success" ||
      query.isStale()
    ) {
      return undefined;
    }
    const result = query.state.data as WorkspaceDiscoveryOutcome | undefined;
    return result?.kind === "confirmed" && result.scope.actorId === context.actorId &&
      result.scope.sessionId === context.sessionId && result.scope.workspaceId === context.workspaceId &&
      result.scope.projectId === context.projectId ? result : undefined;
  }

  // 
  async recheckSession(origin?: SessionRecheckOrigin): Promise<void> {
    if (this.disposed) return;
    const session = this.confirmedSession ?? this.committedSession;
    if (session === null) {
      if (origin !== undefined) return;
      throw new Error("A committed session is required for recheck");
    }

    const scope = this.sessionScope(session);
    if (
      origin !== undefined &&
      (scope === null ||
        origin.actorId !== scope.actorId ||
        origin.sessionId !== scope.sessionId ||
        origin.workspaceId !== scope.workspaceId)
    ) {
      return;
    }
    const confirmed = await this.readMatchingSession(session, origin !== undefined);
    if (confirmed === null || !this.isCommitted(session)) {
      return;
    }

    const currentScope = this.sessionScope(confirmed);
    if (
      origin !== undefined &&
      (currentScope === null ||
        origin.actorId !== currentScope.actorId ||
        origin.sessionId !== currentScope.sessionId ||
        origin.workspaceId !== currentScope.workspaceId)
    ) {
      return;
    }

    this.client().setQueryData(sessionQueryKey(confirmed), confirmed);
    this.confirmedSession = confirmed;
    this.publishConfirmedContext();

    if (
      scope !== null &&
      currentScope !== null &&
      scope.workspaceId === currentScope.workspaceId
    ) {
      this.reconciler().reconcile(scope, confirmed);
    }

    await this.discover();
  }
}

// 
