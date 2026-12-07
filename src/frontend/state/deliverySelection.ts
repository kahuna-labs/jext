import type { DeliverySprintContextTransportResponse } from "../api/deliverySprintSchemas";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  AuthenticatedSessionIdentityBrowserProjection,
} from "../models/browserProjections";

const storageKey = "jext.workspace-selection";

type SavedSelection = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string | null;
  sprintId: string | null;
  perspective: string;
}>;

export function readSavedSelection(session: AuthenticatedSessionIdentityBrowserProjection): SavedSelection | null {
  try {
    const raw = window.sessionStorage.getItem(storageKey);
    if (raw === null) return null;
    const value: Partial<SavedSelection> | null = JSON.parse(raw);
    if (value === null || value.actorId !== session.accountId || value.sessionId !== session.sessionId ||
        typeof value.workspaceId !== "string" || !value.workspaceId || typeof value.perspective !== "string" ||
        !(value.projectId === null || typeof value.projectId === "string" && Boolean(value.projectId)) ||
        !(value.sprintId === null || typeof value.sprintId === "string" && Boolean(value.sprintId) && value.projectId !== null)) return null;
    return { actorId: session.accountId, sessionId: session.sessionId, workspaceId: value.workspaceId,
      projectId: value.projectId, sprintId: value.sprintId, perspective: value.perspective };
  } catch {
    return null;
  }
}

export function rememberSelection(context: AcceptedWorkspaceDeliveryContextBrowserProjection): void {
  const saved: SavedSelection = {
    actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
    projectId: context.projectId, sprintId: context.sprint?.id ?? null, perspective: context.perspective,
  };
  try {
    window.sessionStorage.setItem(storageKey, JSON.stringify(saved));
  } catch {
    // Workspace navigation remains usable when browser storage is unavailable.
  }
}

export function clearSavedSelection(session: AuthenticatedSessionIdentityBrowserProjection): void {
  try {
    if (readSavedSelection(session) !== null) window.sessionStorage.removeItem(storageKey);
  } catch {
    // Only the remembered navigation is affected.
  }
}

export function isCurrentDeliverySprint(sprint: Pick<DeliverySprintContextTransportResponse, "startDate" | "endDate">, today: string): boolean {
  return sprint.startDate <= today && today <= sprint.endDate;
}

export function withResolvedSprint(context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  sprint: DeliverySprintContextTransportResponse): AcceptedWorkspaceDeliveryContextBrowserProjection {
  return {
    ...context,
    projectId: sprint.projectId,
    projectName: sprint.projectName,
    teamId: sprint.teamId,
    sprint: { id: sprint.sprintId, projectId: sprint.projectId, teamId: sprint.teamId, name: sprint.name,
      goal: sprint.goal, state: sprint.state, startDate: sprint.startDate, endDate: sprint.endDate },
  };
}
