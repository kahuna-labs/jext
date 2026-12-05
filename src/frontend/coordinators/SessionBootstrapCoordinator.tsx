import { useCallback, useEffect, useSyncExternalStore } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { sessionCoordinatorBindingStore, type ConfirmedAccessContext } from "../contracts/dependencyInjection";
import { LiveInvalidationStream } from "../live/LiveInvalidationStream";
import type { AuthenticatedSessionIdentityBrowserProjection } from "../models/browserProjections";
import { getCommittedSession, useCommittedSession } from "../mutations/AccountSignInMutation";
import { ProposalMutation } from "../mutations/ProposalMutation";
import { TaskExecutionMutation } from "../mutations/TaskExecutionMutation";
import { CollaborationMutation } from "../mutations/CollaborationMutation";
import { StoryMembershipMutation } from "../mutations/StoryMembershipMutation";
import { LiveRefreshQuery } from "../queries/LiveRefreshQuery";
import { ProtectedReadQuery } from "../queries/ProtectedReadQuery";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type { StoryProposalCoordinationBrowserLedger, TaskExecutionCoordinationBrowserLedger } from "../state/operationCoordination";
import type { TaskDeliveryTransportPathParams } from "../api/collaborationSchemas";
import {
  AccessContextCoordinator,
  sessionGuardContextId,
} from "./AccessContextCoordinator";
import type { ActiveGuardContext } from "./GuardContextCleanupCoordinator";

type SessionWorkBinding = Readonly<{
  session: AuthenticatedSessionIdentityBrowserProjection;
  proposal: ProposalMutation;
  taskExecution: TaskExecutionMutation;
  collaboration: CollaborationMutation;
  membership: StoryMembershipMutation;
}>;

let workBinding: SessionWorkBinding | null = null;
const workBindingListeners = new Set<() => void>();

function publishWorkBinding(binding: SessionWorkBinding | null): void {
  if (workBinding === binding) return;
  workBinding = binding;
  for (const listener of workBindingListeners) listener();
}

function subscribeWorkBinding(listener: () => void): () => void {
  workBindingListeners.add(listener);
  return () => { workBindingListeners.delete(listener); };
}

function useSessionWorkBinding(): SessionWorkBinding | null {
  const session = useCommittedSession();
  const context = UseWorkspaceUiStore((state) => state.acceptedContext);
  const binding = useSyncExternalStore(subscribeWorkBinding, () => workBinding, () => null);
  return session !== null && binding !== null &&
    (context === null || (context.actorId === session.accountId && context.sessionId === session.sessionId)) &&
    session.accountId === binding.session.accountId &&
    session.sessionId === binding.session.sessionId &&
    session.originatingAttemptId === binding.session.originatingAttemptId
    ? binding : null;
}

export function useProposalMutation(): ProposalMutation | null {
  return useSessionWorkBinding()?.proposal ?? null;
}

export function useStoryMembershipMutation(): StoryMembershipMutation | null {
  return useSessionWorkBinding()?.membership ?? null;
}

export function useStoryMembershipLedger() {
  const mutation = useStoryMembershipMutation();
  const subscribe = useCallback((listener: () => void) => mutation?.subscribe(listener) ?? (() => {}), [mutation]);
  const snapshot = useCallback(() => mutation?.getLedger() ?? null, [mutation]);
  return useSyncExternalStore(subscribe, snapshot, () => null);
}

/** Subscribe to the same per-session guards from every proposal perspective. */
export function useProposalLedger() {
  const mutation = useProposalMutation();
  const subscribe = useCallback(
    (listener: () => void) => mutation?.subscribe(listener) ?? (() => {}),
    [mutation],
  );
  const getSnapshot = useCallback(() => mutation?.getLedger() ?? null, [mutation]);
  return useSyncExternalStore(subscribe, getSnapshot, () => null);
}

export function proposalGuardStatus(
  ledger: StoryProposalCoordinationBrowserLedger | null,
  workspaceId: string,
  storyId: string,
): "pending" | "uncertain" | null {
  const phase = ledger?.entries.find((entry) =>
    entry.workspaceId === workspaceId && entry.storyId === storyId,
  )?.operation.phase;
  return phase === "pending" || phase === "uncertain" ? phase : null;
}

export function useOptionalTaskExecutionMutation(): TaskExecutionMutation | null {
  return useSessionWorkBinding()?.taskExecution ?? null;
}

export function useTaskExecutionMutation(): TaskExecutionMutation {
  const mutation = useOptionalTaskExecutionMutation();
  if (mutation === null) throw new Error("A confirmed session is required for Task execution");
  return mutation;
}

export function useTaskExecutionLedger() {
  const mutation = useOptionalTaskExecutionMutation();
  const subscribe = useCallback(
    (listener: () => void) => mutation?.subscribe(listener) ?? (() => {}),
    [mutation],
  );
  const getSnapshot = useCallback(() => mutation?.getLedger() ?? null, [mutation]);
  return useSyncExternalStore(subscribe, getSnapshot, () => null);
}

/** Both Task surfaces observe the same session-owned ledger and feedback. */
export function useCollaborationMutation(): CollaborationMutation | null {
  const mutation = useSessionWorkBinding()?.collaboration ?? null;
  const subscribe = useCallback((listener: () => void) => mutation?.subscribe(listener) ?? (() => {}), [mutation]);
  const snapshot = useCallback(() => mutation?.getVersion() ?? 0, [mutation]);
  useSyncExternalStore(subscribe, snapshot, () => 0);
  return mutation;
}

export function collaborationFeedback(
  mutation: CollaborationMutation | null, actorId: string, path: TaskDeliveryTransportPathParams,
): readonly string[] {
  if (mutation === null) return [];
  const families = [
    ["blocker", "Blocker", "blockerPending"], ["handoff", "Handoff", "handoffPending"],
    ["handoffResponse", "Handoff response", "handoffResponsePending"], ["managedOwner", "Owner change", "managedOwnerPending"],
  ] as const;
  const entry = mutation.getLedger().entries.find((item) => item.workspaceId === path.workspace_id &&
    item.projectId === path.project_id && item.sprintId === path.sprint_id && item.taskId === path.task_id);
  return families.flatMap(([family, label, pendingKey]) => {
    const feedback = mutation.getFeedback(actorId, path, family);
    return feedback?.phase === "uncertain" ? [`${label}: outcome uncertain`] :
      entry?.[pendingKey] ? [`${label}: pending`] :
      feedback === undefined ? [] : [`${label}: ${feedback.phase}`];
  });
}

export function taskExecutionGuardStatus(
  ledger: TaskExecutionCoordinationBrowserLedger | null,
  path: TaskDeliveryTransportPathParams,
): "pending" | "uncertain" | null {
  const phase = ledger?.entries.find((entry) =>
    entry.workspaceId === path.workspace_id && entry.projectId === path.project_id &&
    entry.sprintId === path.sprint_id && entry.taskId === path.task_id,
  )?.operation.phase;
  return phase === "pending" || phase === "uncertain" ? phase : null;
}

export function SessionBootstrapCoordinator({
  guardContext,
  onFailure,
}: {
  guardContext: ActiveGuardContext | null;
  onFailure: (session: AuthenticatedSessionIdentityBrowserProjection) => void;
}): null {
  const session = useCommittedSession();
  const queryClient = useQueryClient();
  const accountId = session === null ? null : session.accountId;
  const sessionId = session === null ? null : session.sessionId;
  const originatingAttemptId =
    session === null ? null : session.originatingAttemptId;

  useEffect(() => {
    if (
      accountId === null ||
      sessionId === null ||
      originatingAttemptId === null ||
      guardContext === null ||
      guardContext.contextId !==
        sessionGuardContextId({ accountId, sessionId, originatingAttemptId })
    ) {
      return;
    }

    const committedSession: AuthenticatedSessionIdentityBrowserProjection = {
      accountId,
      sessionId,
      originatingAttemptId,
    };
    const protectedRead = new ProtectedReadQuery(queryClient);
    const coordinator = new AccessContextCoordinator(
      queryClient,
      protectedRead,
      undefined,
      undefined,
      guardContext.guard,
    );
    const binding = { session: committedSession, coordinator };
    const mutations: SessionWorkBinding = {
      session: committedSession,
      proposal: new ProposalMutation(undefined, committedSession),
      taskExecution: new TaskExecutionMutation(undefined, queryClient, committedSession),
      collaboration: new CollaborationMutation(queryClient, undefined, committedSession),
      membership: new StoryMembershipMutation(queryClient, committedSession),
    };

    const stream = new LiveInvalidationStream(
      new LiveRefreshQuery(queryClient, undefined, (cue) => {
        if (cue.kind !== "task.collaboration.changed" && cue.kind !== "task.handoff.changed") return false;
        const { projectId, sprintId, taskId } = cue.scope;
        if (typeof projectId !== "string" || typeof sprintId !== "string" || typeof taskId !== "string") return false;
        const path = { workspace_id: cue.workspaceId, project_id: projectId, sprint_id: sprintId, task_id: taskId };
        const entry = mutations.collaboration.getLedger().entries.find(value => value.workspaceId === cue.workspaceId &&
          value.projectId === projectId && value.sprintId === sprintId && value.taskId === taskId);
        return entry !== undefined && (entry.blockerPending || entry.handoffPending || entry.handoffResponsePending || entry.managedOwnerPending) ||
          (["blocker", "handoff", "handoffResponse", "managedOwner"] as const).some(family =>
            mutations.collaboration.getFeedback(accountId, path, family)?.phase === "uncertain");
      }, (scope) => {
        if (coordinator.isCurrentCommittedSession(scope)) void coordinator.discover().catch(() => {});
      }), coordinator, guardContext.guard,
      (context, status) => UseWorkspaceUiStore.getState().setLiveDeliveryFeedback(context, status),
      guardContext.contextId,
    );
    const unbindLiveCleanup = protectedRead.bindLiveScopeCleanup((scope) => stream.closeScope(scope));
    let confirmed: ConfirmedAccessContext | null = null;
    let openedKey: string | null = null;
    let closeStream: (() => void) | null = null;
    const isCurrentSession = () => {
      const current = getCommittedSession();
      return current !== null && current.accountId === accountId &&
        current.sessionId === sessionId && current.originatingAttemptId === originatingAttemptId;
    };
    const syncStream = () => {
      const workspace = confirmed?.workspace;
      const session = confirmed?.session;
      const matchingSession = isCurrentSession() && workspace !== null && workspace !== undefined && session !== undefined &&
        session.accountId === workspace.actorId && session.sessionId === workspace.sessionId &&
        coordinator.isCurrentCommittedSession(workspace);
      const canOpen = matchingSession && coordinator.currentDiscovery(workspace) !== undefined;
      const nextKey = matchingSession
        ? JSON.stringify([workspace.actorId, workspace.sessionId, workspace.workspaceId])
        : null;
      if (nextKey !== openedKey) {
        closeStream?.();
        closeStream = null;
        openedKey = null;
        if (!canOpen && workspace !== null && workspace !== undefined && isCurrentSession()) {
          UseWorkspaceUiStore.getState().setLiveDeliveryFeedback(workspace, "unavailable");
        }
      }
      if (canOpen && openedKey === null) {
        try {
          UseWorkspaceUiStore.getState().setLiveDeliveryFeedback(workspace, "reconnecting");
          closeStream = stream.open({
            actorId: workspace.actorId,
            sessionId: workspace.sessionId,
            workspaceId: workspace.workspaceId,
          });
          openedKey = nextKey;
        } catch {
          UseWorkspaceUiStore.getState().setLiveDeliveryFeedback(workspace, "unavailable");
          openedKey = nextKey;
        }
      }
    };
    const unsubscribeCache = queryClient.getQueryCache().subscribe(syncStream);
    const unsubscribeContext = coordinator.subscribeConfirmedContext((context) => {
      confirmed = context;
      if (
        isCurrentSession() && context !== null &&
        context.session.accountId === accountId &&
        context.session.sessionId === sessionId &&
        context.session.originatingAttemptId === originatingAttemptId
      ) {
        publishWorkBinding(mutations);
        sessionCoordinatorBindingStore.publish(binding);
      } else {
        if (sessionCoordinatorBindingStore.getSnapshot() === binding) {
          sessionCoordinatorBindingStore.publish(null);
        }
        if (workBinding === mutations) publishWorkBinding(null);
      }
      syncStream();
    });

    let active = true;
    // A failed recheck or discovery cannot establish a successful bootstrap.
    void coordinator.onCommittedSession(committedSession).catch(() => {
      if (active && isCurrentSession()) onFailure(committedSession);
    });
    return () => {
      active = false;
      unsubscribeContext();
      unsubscribeCache();
      unbindLiveCleanup();
      closeStream?.();
      if (workBinding === mutations) publishWorkBinding(null);
      mutations.proposal.dispose();
      mutations.taskExecution.dispose();
      mutations.collaboration.dispose();
      mutations.membership.dispose();
      if (sessionCoordinatorBindingStore.getSnapshot() === binding) {
        sessionCoordinatorBindingStore.publish(null);
      }
      coordinator.dispose();
    };
  }, [accountId, sessionId, originatingAttemptId, queryClient, guardContext, onFailure]);

  return null;
}
