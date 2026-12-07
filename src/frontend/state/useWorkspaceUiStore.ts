import { create } from "zustand";
import type { PersonalArrangementTransportResponse } from "../api/personalArrangementSchemas";
import type { TaskWorkflowBrowserCategory } from "../models/browserCategories";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  PersonalBoardArrangementBrowserProjection,
} from "../models/browserProjections";
import type { WorkspaceNavigationRuntimeStore } from "./workspaceContracts";

type ArrangementContext = Pick<
  PersonalBoardArrangementBrowserProjection,
  "workspaceId" | "accountId" | "personalContext"
>;

type WorkspaceUiState = Readonly<{
  acceptedContext: AcceptedWorkspaceDeliveryContextBrowserProjection | null;
  restoringSelectionSessionId: string | null;
  personalArrangements: readonly PersonalBoardArrangementBrowserProjection[];
  liveDeliveryFeedback: Readonly<{ actorId: string; sessionId: string; workspaceId: string; status: "connected" | "reconnecting" | "unavailable" }> | null;
}> &
  WorkspaceNavigationRuntimeStore & {
    acceptContext(context: AcceptedWorkspaceDeliveryContextBrowserProjection): void;
    acceptDeliveryContext(
      context: AcceptedWorkspaceDeliveryContextBrowserProjection,
    ): void;
    applyDiscovery(result: unknown): void;
    acceptPersonalArrangement(
      response: PersonalArrangementTransportResponse,
    ): void;
    confirmPersonalArrangement(
      response: PersonalArrangementTransportResponse,
    ): void;
    clearSession(): void;
    clearWorkspace(context: Readonly<{ actorId: string; sessionId: string; workspaceId: string }>): void;
    setSelectionRestore(sessionId: string, restoring: boolean): void;
    setLiveDeliveryFeedback(context: Readonly<{ actorId: string; sessionId: string; workspaceId: string }>, status: "connected" | "reconnecting" | "unavailable"): void;
  };

const workflowColumns: readonly TaskWorkflowBrowserCategory[] = [
  "backlog",
  "in_progress",
  "review",
  "done",
];

function arrangementKey(context: ArrangementContext): string {
  return JSON.stringify([
    context.workspaceId,
    context.accountId,
    context.personalContext,
  ]);
}

function sameArrangement(
  left: ArrangementContext,
  right: ArrangementContext,
): boolean {
  return (
    left.workspaceId === right.workspaceId &&
    left.accountId === right.accountId &&
    left.personalContext === right.personalContext
  );
}

function replaceArrangement(
  arrangements: readonly PersonalBoardArrangementBrowserProjection[],
  next: PersonalBoardArrangementBrowserProjection,
): readonly PersonalBoardArrangementBrowserProjection[] {
  if (arrangements.some((item) => sameArrangement(item, next))) {
    return arrangements.map((item) =>
      sameArrangement(item, next) ? next : item,
    );
  }
  return [...arrangements, next];
}

function copyContext(
  context: AcceptedWorkspaceDeliveryContextBrowserProjection,
): AcceptedWorkspaceDeliveryContextBrowserProjection {
  return {
    ...context,
    sprint: context.sprint === null ? null : { ...context.sprint },
    interval: context.interval === null ? null : { ...context.interval },
  };
}

function arrangementFromResponse(
  response: PersonalArrangementTransportResponse,
): PersonalBoardArrangementBrowserProjection {
  return {
    workspaceId: response.workspaceId,
    accountId: response.accountId,
    personalContext: response.personalContext,
    collapsedColumns: [...response.collapsedColumns],
    confirmedRevision: response.revision,
  };
}

export const UseWorkspaceUiStore = create<WorkspaceUiState>()((set) => {
  const dirtyColumns = new Map<string, Set<TaskWorkflowBrowserCategory>>();

  const commitContext = (
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void => {
    const accepted = copyContext(context);
    set((state) => {
      const previous = state.acceptedContext;
      if (
        previous !== null &&
        (previous.actorId !== accepted.actorId ||
          previous.sessionId !== accepted.sessionId)
      ) {
        dirtyColumns.clear();
        return { acceptedContext: accepted, personalArrangements: [], liveDeliveryFeedback: null };
      }
      return { acceptedContext: accepted, ...(previous?.workspaceId !== accepted.workspaceId ? { liveDeliveryFeedback: null } : {}) };
    });
  };

  return {
    acceptedContext: null,
    restoringSelectionSessionId: null,
    personalArrangements: [],
    liveDeliveryFeedback: null,

    setSelectionRestore(sessionId, restoring) {
      set((state) => restoring ? { restoringSelectionSessionId: sessionId }
        : state.restoringSelectionSessionId === sessionId ? { restoringSelectionSessionId: null } : state);
    },

    setLiveDeliveryFeedback(context, status) {
      set((state) => {
        const current = state.acceptedContext;
        if (current === null || current.actorId !== context.actorId || current.sessionId !== context.sessionId ||
            current.workspaceId !== context.workspaceId) return state;
        return { liveDeliveryFeedback: { ...context, status } };
      });
    },

    // Callers supply only confirmed, current contexts and permitted postures.
    // 
    acceptWorkspace(context) {
      commitContext(context);
    },

    // 
    acceptProject(context) {
      commitContext(context);
    },

    // 
    acceptPerspective(perspective, context) {
      commitContext({ ...context, perspective });
    },

    // 
    acceptSprint(context) {
      commitContext(context);
    },

    // 
    applyResolvedContext(context) {
      commitContext(context);
    },

    // 
    applyDeliveryContext(context) {
      commitContext(context);
    },

    // 
    acceptContext(context) {
      commitContext(context);
    },

    // 
    acceptDeliveryContext(context) {
      commitContext(context);
    },

    applyDiscovery(_result) {
      throw new Error(
        "AccessContextCoordinator must provide a normalized, confirmed discovery result before discovery can be applied.",
      );
    },

    // 
    toggleColumn(context, column) {
      const key = arrangementKey(context);
      const changed = dirtyColumns.get(key) ?? new Set<TaskWorkflowBrowserCategory>();
      changed.add(column);
      dirtyColumns.set(key, changed);

      set((state) => {
        const previous = state.personalArrangements.find((item) =>
          sameArrangement(item, context),
        );
        const columns = previous === undefined ? [] : previous.collapsedColumns;
        const collapsedColumns = columns.includes(column)
          ? columns.filter((item) => item !== column)
          : [...columns, column];

        const next: PersonalBoardArrangementBrowserProjection = {
          workspaceId: context.workspaceId,
          accountId: context.accountId,
          personalContext: context.personalContext,
          collapsedColumns,
          confirmedRevision:
            previous === undefined ? null : previous.confirmedRevision,
        };
        return {
          personalArrangements: replaceArrangement(state.personalArrangements, next),
        };
      });
    },

    acceptPersonalArrangement(response) {
      const confirmed = arrangementFromResponse(response);
      const key = arrangementKey(confirmed);

      set((state) => {
        const previous = state.personalArrangements.find((item) =>
          sameArrangement(item, confirmed),
        );
        const changed = dirtyColumns.get(key);

        if (previous === undefined || changed === undefined) {
          dirtyColumns.delete(key);
          return {
            personalArrangements: replaceArrangement(
              state.personalArrangements,
              confirmed,
            ),
          };
        }

        const collapsedColumns = confirmed.collapsedColumns.filter(
          (column) =>
            !changed.has(column) || previous.collapsedColumns.includes(column),
        );
        for (const column of previous.collapsedColumns) {
          if (changed.has(column) && !collapsedColumns.includes(column)) {
            collapsedColumns.push(column);
          }
        }

        const remaining = new Set(
          workflowColumns.filter(
            (column) =>
              collapsedColumns.includes(column) !==
              confirmed.collapsedColumns.includes(column),
          ),
        );
        if (remaining.size === 0) {
          dirtyColumns.delete(key);
        } else {
          dirtyColumns.set(key, remaining);
        }

        return {
          personalArrangements: replaceArrangement(state.personalArrangements, {
            ...confirmed,
            collapsedColumns,
          }),
        };
      });
    },

    confirmPersonalArrangement(response) {
      const confirmed = arrangementFromResponse(response);
      const key = arrangementKey(confirmed);

      set((state) => {
        const previous = state.personalArrangements.find((item) =>
          sameArrangement(item, confirmed),
        );
        if (previous === undefined) {
          dirtyColumns.delete(key);
          return {
            personalArrangements: replaceArrangement(
              state.personalArrangements,
              confirmed,
            ),
          };
        }

        const remaining = new Set(
          workflowColumns.filter(
            (column) =>
              previous.collapsedColumns.includes(column) !==
              confirmed.collapsedColumns.includes(column),
          ),
        );
        if (remaining.size === 0) {
          dirtyColumns.delete(key);
        } else {
          dirtyColumns.set(key, remaining);
        }

        return {
          personalArrangements: replaceArrangement(state.personalArrangements, {
            ...previous,
            confirmedRevision: confirmed.confirmedRevision,
          }),
        };
      });
    },

    clearWorkspace(context) {
      set((state) => {
        const current = state.acceptedContext;
        if (current === null || current.actorId !== context.actorId || current.sessionId !== context.sessionId ||
            current.workspaceId !== context.workspaceId) return state;
        const removed = state.personalArrangements.filter(item => item.accountId === context.actorId && item.workspaceId === context.workspaceId);
        for (const item of removed) dirtyColumns.delete(arrangementKey(item));
        return { acceptedContext: null, liveDeliveryFeedback: null,
          personalArrangements: state.personalArrangements.filter(item => !removed.includes(item)) };
      });
    },

    clearSession() {
      dirtyColumns.clear();
      set({ acceptedContext: null, restoringSelectionSessionId: null, personalArrangements: [], liveDeliveryFeedback: null });
    },
  };
});

// 
