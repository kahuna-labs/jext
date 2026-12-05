import { QueryClient } from "@tanstack/react-query";
import type { QueryFilters, QueryKey } from "@tanstack/react-query";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { AcceptedDeliveryReportSelectionBrowserValue, CanonicalDiscussionBrowserProjection } from "../models/browserProjections";
import type { TaskExecutionTransportReceipt, SecurityConfirmationTransportReceipt } from "../api/operationSchemas";
import type { ProductHierarchyTransportQuery, PlanningAvailableWorkQuery } from "../api/workSchemas";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import {
  hasValidInvalidationScope,
  liveInvalidationResourceFamilies,
  type LiveInvalidationResourceFamily,
  type LiveInvalidationTransportPayload,
  type SupportedLiveInvalidationTransportPayload,
} from "../live/liveInvalidationSchema";

// TanStack owns the cache. A key identifies an originating read, not a grant
// or a confirmed mutation. Infinite-query continuations are pageParams, not
// separate cache entries.
export { QueryClient };
export const queryClient = new QueryClient();

export type QueryIdentity = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
}>;
export type ProjectQueryIdentity = QueryIdentity & Readonly<{ projectId: string }>;
export type SprintQueryIdentity = ProjectQueryIdentity & Readonly<{ sprintId: string }>;
export type Interval = Readonly<{ startDate: string; endDate: string }>;

export const accountQueryKeys = {
  sessions: (actorId: string, accountId: string) => ["sessions", actorId, accountId] as const,
};

export const administrationQueryScopes = {
  accountChoices: (s: QueryIdentity) => [s.actorId, s.workspaceId, "account-choices", s.sessionId] as const,
  sessions: (s: QueryIdentity, accountId: string | null) => [s.actorId, s.workspaceId, "administration-sessions", accountId, s.sessionId] as const,
  availability: (s: QueryIdentity, accountId: string | null) => [s.actorId, s.workspaceId, "member-availability", accountId, s.sessionId] as const,
  workingWeek: (s: QueryIdentity) => [s.actorId, s.workspaceId, "working-week", s.sessionId] as const,
  productDirectory: (s: QueryIdentity) => ["administration-product-directory", s.actorId, s.sessionId, s.workspaceId] as const,
  productChoices: (s: QueryIdentity, productId: string | null) => ["administration-product-choices", s.actorId, s.sessionId, s.workspaceId, productId] as const,
  productOwners: (s: QueryIdentity, productId: string | null) => ["administration-product-owners", s.actorId, s.sessionId, s.workspaceId, productId] as const,
  productOwnerCandidates: (s: QueryIdentity, productId: string) => ["product-owner-candidates", s.actorId, s.sessionId, s.workspaceId, productId] as const,
  projectChoices: (s: QueryIdentity, resourceType?: string, resourceId?: string, productId?: string) => ["administration-projects-view-choices", s.actorId, s.sessionId, s.workspaceId, resourceType, resourceId, productId] as const,
  teamChoices: (s: QueryIdentity) => ["administration-teams-view", "choices", s.actorId, s.sessionId, s.workspaceId] as const,
  teamShares: (s: QueryIdentity, teamId: string | undefined) => ["administration-teams-view", "team-shares", s.actorId, s.sessionId, s.workspaceId, teamId] as const,
  projectShares: (s: QueryIdentity, teamId: string | undefined, projectId: string | undefined, startDate: string, endDate: string) => ["administration-teams-view", "project-shares", s.actorId, s.sessionId, s.workspaceId, teamId, projectId, startDate, endDate] as const,
  securityChoices: (s: QueryIdentity, projectId: string | null) => ["administration-roles-and-policies", "choices", s.actorId, s.sessionId, s.workspaceId, projectId] as const,
  audit: (s: QueryIdentity, filters: Readonly<{ actorId?: string; action?: string; resource?: string }>) => ["administration-audit", s.actorId, s.sessionId, s.workspaceId, filters.actorId, filters.action, filters.resource] as const,
};

export const deliveryQueryKeys = {
  boardWork: (s: SprintQueryIdentity) => ["board", "work", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.sprintId] as const,
  outlineWork: (s: SprintQueryIdentity) => ["outline", "work", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.sprintId, "outline"] as const,
  proposals: (s: SprintQueryIdentity) => ["outline", "proposed-work", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.sprintId] as const,
  sprintChoices: (view: "board" | "outline", s: ProjectQueryIdentity, search: string) => [view, "sprint-choices", s.actorId, s.sessionId, s.workspaceId, s.projectId, search] as const,
  forYou: (s: QueryIdentity) => ["for-you", s.actorId, s.sessionId, s.workspaceId] as const,
};
export const BoardWorkQueryKey = deliveryQueryKeys.boardWork;

export const productQueryKeys = {
  hierarchy: (s: QueryIdentity, productId: string | null) => ["product-backlog", "hierarchy", s.actorId, s.sessionId, s.workspaceId, productId] as const,
  branch: (s: QueryIdentity, productId: string, selection: Readonly<{
    branchType: ProductHierarchyTransportQuery["branchType"];
    branchId: string | null;
    filters: Readonly<Record<string, BrowserJsonValue>>;
    pageSize: number;
  }>) => ["product-backlog", "hierarchy", s.actorId, s.sessionId, s.workspaceId, productId, selection] as const,
  personas: (s: QueryIdentity, productId: string | null) => ["product-backlog", "personas", s.actorId, s.sessionId, s.workspaceId, productId] as const,
  persona: (s: QueryIdentity, productId: string | null, personaId: string | null) => ["product-backlog", "persona", s.actorId, s.sessionId, s.workspaceId, productId, personaId] as const,
};

export type PopupQueryOrigin = QueryIdentity & Readonly<{
  objectType: "initiative" | "epic" | "story" | "task";
  objectId: string;
  revision: number;
  productId?: string;
  projectId?: string;
  sprintId?: string;
  parentId?: string;
}>;

// The shared discussion identity excludes transient decision inputs; each
// popup still retains its own instance and selection for draft correlation.
export function discussionQueryKey(
  scope: Pick<CanonicalDiscussionBrowserProjection, "actorId" | "workspaceId" | "ownerType" | "ownerId">,
  context: Readonly<Record<string, BrowserJsonValue>>,
): readonly unknown[] {
  return ["discussion", scope.actorId, scope.workspaceId, scope.ownerType, scope.ownerId,
    context.sessionId, context.productId, context.projectId, context.sprintId] as const;
}

export const popupQueryKeys = {
  object: (instance: string, sequence: number, origin: PopupQueryOrigin) => ["shared-object-popup", instance, "object", sequence, origin] as const,
  discussion: (instance: string, sequence: number, origin: PopupQueryOrigin) => [
    "shared-object-popup", instance, "discussion", sequence, origin,
    origin.objectType === "epic" || origin.objectType === "task"
      ? discussionQueryKey({ actorId: origin.actorId, workspaceId: origin.workspaceId,
          ownerType: origin.objectType, ownerId: origin.objectId },
        { sessionId: origin.sessionId, ...(origin.productId !== undefined ? { productId: origin.productId } : {}),
          ...(origin.projectId !== undefined ? { projectId: origin.projectId } : {}),
          ...(origin.sprintId !== undefined ? { sprintId: origin.sprintId } : {}) })
      : null,
  ] as const,
};

export type PlanningIntervalScope = QueryIdentity & Interval & Readonly<{ projectId: string | null }>;
export const planningQueryKeys = {
  calendar: (s: PlanningIntervalScope) => ["plan-calendar", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.startDate, s.endDate] as const,
  work: (s: PlanningIntervalScope) => ["plan-work", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.startDate, s.endDate] as const,
  workSelection: (s: PlanningIntervalScope, selection: Readonly<{
    initiativeId?: string;
    epicId?: string;
    filters: Readonly<Record<string, BrowserJsonValue>>;
    search: string;
    collection?: PlanningAvailableWorkQuery["collection"];
    pageSize?: number;
  }>) => ["plan-work", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.startDate, s.endDate, selection] as const,
  epicStories: (s: PlanningIntervalScope, epicId: string | null) => ["plan-epic-stories", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.startDate, s.endDate, epicId] as const,
  sprintDetails: (s: SprintQueryIdentity) => ["plan-sprint-details", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.sprintId] as const,
  scheduledCapacity: (s: SprintQueryIdentity) => ["plan-sprint-scheduled-capacity", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.sprintId] as const,
  history: (s: SprintQueryIdentity) => ["plan-sprint-history", s.actorId, s.sessionId, s.workspaceId, s.projectId, s.sprintId] as const,
  timeline: (s: QueryIdentity, interval: Interval) => ["timeline", "calendar", s.actorId, s.sessionId, s.workspaceId, interval.startDate, interval.endDate] as const,
};

export const capacityQueryKeys = {
  people: (s: QueryIdentity, teamId: string, interval: Interval) => ["people-capacity", s.actorId, s.sessionId, s.workspaceId, teamId, interval.startDate, interval.endDate] as const,
  allocation: (s: QueryIdentity, teamId: string, interval: Interval, allocationId: string) => ["people-allocation", s.actorId, s.sessionId, s.workspaceId, teamId, interval.startDate, interval.endDate, allocationId] as const,
  sprint: planningQueryKeys.scheduledCapacity,
};

export const DeliveryReportQueryKeys = {
  report: (sessionId: string, selection: AcceptedDeliveryReportSelectionBrowserValue) => ["delivery-report", sessionId, selection] as const,
  decisions: (sessionId: string, selection: AcceptedDeliveryReportSelectionBrowserValue, affectedScope: Readonly<Record<string, BrowserJsonValue>>): readonly QueryKey[] => {
    if (typeof affectedScope.sessionId === "string" && affectedScope.sessionId !== sessionId) return [];
    if (!reportSelectionMatchesScope(selection, affectedScope)) return [];
    // Current report data carries its action decisions in the report itself.
    return [DeliveryReportQueryKeys.report(sessionId, selection)];
  },
};

function reportSelectionMatchesScope(selection: AcceptedDeliveryReportSelectionBrowserValue, scope: Readonly<Record<string, BrowserJsonValue>>): boolean {
  if (typeof scope.actorId === "string" && scope.actorId !== selection.actorId) return false;
  if (typeof scope.workspaceId === "string" && scope.workspaceId !== selection.workspaceId) return false;
  if (scope.principalKind === "account" && typeof scope.principalId === "string" && scope.principalId !== selection.actorId) return false;
  if (scope.kind === "workspace" && typeof scope.resourceId === "string" && scope.resourceId !== selection.workspaceId) return false;
  if (scope.kind === "project" && typeof scope.resourceId === "string" && selection.projectId !== null && scope.resourceId !== selection.projectId) return false;
  if (scope.kind === "team" && typeof scope.resourceId === "string" && selection.teamId !== null && scope.resourceId !== selection.teamId) return false;
  if (scope.kind === "sprint" && typeof scope.resourceId === "string" && selection.sprintIds.length > 0 && !selection.sprintIds.includes(scope.resourceId) && !selection.comparisonSprintIds?.includes(scope.resourceId)) return false;
  if (typeof scope.projectId === "string" && selection.projectId !== null && scope.projectId !== selection.projectId) return false;
  if (typeof scope.teamId === "string" && selection.teamId !== null && scope.teamId !== selection.teamId) return false;
  if (typeof scope.sprintId === "string" && selection.sprintIds.length > 0 && !selection.sprintIds.includes(scope.sprintId) && !selection.comparisonSprintIds?.includes(scope.sprintId)) return false;
  if (selection.dateRange !== null && typeof scope.startDate === "string" && scope.startDate > selection.dateRange.endUtcDate) return false;
  if (selection.dateRange !== null && typeof scope.endDate === "string" && scope.endDate < selection.dateRange.startUtcDate) return false;
  return true;
}

export interface ScopedCollectionObserverBinding {
  readonly observerId: string;
  readonly requestId: string;
  readonly queryKey: QueryKey;
  readonly actorId: string;
  readonly sessionId: string;
  readonly workspaceId: string;
  readonly resourceType?: string;
  readonly productId?: string;
  readonly projectId?: string;
  readonly sprintId?: string;
  readonly branchId?: string;
  readonly collection?: string;
  readonly filters?: Readonly<Record<string, BrowserJsonValue>>;
  readonly search?: string;
  readonly continuation: string | null;
}
export interface ScopedCollectionObserverBindings {
  current(observerId: string): ScopedCollectionObserverBinding | null;
}

// The request owner registers each new origin and releases only that origin,
// so a late completion cannot erase a newer request for the same observer.
export class ScopedCollectionObserverRegistry implements ScopedCollectionObserverBindings {
  private readonly bindings = new Map<string, ScopedCollectionObserverBinding>();
  current(observerId: string): ScopedCollectionObserverBinding | null {
    const binding = this.bindings.get(observerId);
    return binding === undefined ? null : structuredClone(binding);
  }
  bind(binding: ScopedCollectionObserverBinding): void {
    this.bindings.set(binding.observerId, structuredClone(binding));
  }
  release(observerId: string, requestId: string): void {
    if (this.bindings.get(observerId)?.requestId === requestId) this.bindings.delete(observerId);
  }
}

type IndexedRead = QueryIdentity & Readonly<{
  families: readonly LiveInvalidationResourceFamily[];
  productId?: string;
  personaId?: string;
  branchType?: string;
  branchId?: string;
  projectId?: string;
  sprintId?: string;
  teamId?: string;
  accountId?: string;
  allocationId?: string;
  objectType?: string;
  objectId?: string;
  startDate?: string;
  endDate?: string;
  reportSelection?: AcceptedDeliveryReportSelectionBrowserValue;
}>;

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function string(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function indexedRead(key: QueryKey): IndexedRead | null {
  let actorId: unknown;
  let sessionId: unknown;
  let workspaceId: unknown;
  let families: readonly LiveInvalidationResourceFamily[] = [];
  let productId: string | undefined;
  let personaId: string | undefined;
  let branchType: string | undefined;
  let branchId: string | undefined;
  let projectId: string | undefined;
  let sprintId: string | undefined;
  let teamId: string | undefined;
  let accountId: string | undefined;
  let allocationId: string | undefined;
  let objectType: string | undefined;
  let objectId: string | undefined;
  let startDate: string | undefined;
  let endDate: string | undefined;
  let reportSelection: AcceptedDeliveryReportSelectionBrowserValue | undefined;

  if (key[0] === "shared-object-popup" && record(key[4]) && (key[2] === "object" || key[2] === "discussion")) {
    const origin = key[4];
    ({ actorId, sessionId, workspaceId } = origin);
    productId = string(origin.productId); projectId = string(origin.projectId);
    sprintId = string(origin.sprintId); objectType = string(origin.objectType); objectId = string(origin.objectId);
    families = key[2] === "object" ? ["work-object", "activity"] : ["discussion"];
  } else if (key[0] === "popup-product-actions") {
    [, actorId, sessionId, workspaceId] = key;
    productId = string(key[4]); objectType = string(key[5]); objectId = string(key[6]);
    if (productId === undefined || objectType === undefined || objectId === undefined) return null;
    families = ["work-object", "product-hierarchy", "activity"];
  } else if (key[0] === "popup-handoff") {
    [, actorId, sessionId, workspaceId] = key;
    productId = string(key[4]); objectType = string(key[5]); objectId = string(key[6]);
    if (productId === undefined || objectType === undefined || objectId === undefined) return null;
    projectId = string(key[10]); sprintId = string(key[11]);
    families = ["work-object", "product-hierarchy", "participation", "planning-sprint", "sprint-proposals", "sprint-membership", "delivery-work"];
  } else if (key[0] === "popup-task-recipients") {
    [, actorId, sessionId, workspaceId] = key;
    projectId = string(key[4]); sprintId = string(key[5]); objectType = "task"; objectId = string(key[6]);
    if (projectId === undefined || sprintId === undefined || objectId === undefined) return null;
    families = ["work-object", "delivery-work", "participation", "administration-accounts"];
  } else if (key[0] === "plan-story-inspection") {
    [, actorId, sessionId, workspaceId] = key;
    projectId = string(key[4]); sprintId = string(key[5]); objectType = "story"; objectId = string(key[6]);
    if (projectId === undefined || sprintId === undefined || objectId === undefined) return null;
    families = ["work-object", "delivery-work", "sprint-proposals", "sprint-membership"];
  } else if (key[0] === "product-task-handoff") {
    [, actorId, sessionId, workspaceId] = key;
    productId = string(key[4]); objectType = "task"; objectId = string(key[5]);
    projectId = string(key[7]); sprintId = string(key[8]);
    if (productId === undefined || objectId === undefined || projectId === undefined || sprintId === undefined) return null;
    families = ["work-object", "delivery-work", "participation", "administration-accounts"];
  } else if (key[0] === "delivery-report" && record(key[2])) {
    const selection = key[2];
    if (!Array.isArray(selection.sprintIds) ||
      !(selection.comparisonSprintIds === null || Array.isArray(selection.comparisonSprintIds)) ||
      !(selection.dateRange === null || (record(selection.dateRange) && typeof selection.dateRange.startUtcDate === "string" && typeof selection.dateRange.endUtcDate === "string"))) return null;
    actorId = selection.actorId; sessionId = key[1]; workspaceId = selection.workspaceId;
    projectId = string(selection.projectId); teamId = string(selection.teamId);
    reportSelection = selection as unknown as AcceptedDeliveryReportSelectionBrowserValue;
    families = ["reporting"];
  } else if (key[0] === "board" || key[0] === "outline") {
    if (key[1] !== "work" && key[1] !== "proposed-work" && key[1] !== "sprint-choices") return null;
    [, , actorId, sessionId, workspaceId] = key;
    projectId = string(key[5]);
    if (key[1] !== "sprint-choices") sprintId = string(key[6]);
    families = key[1] === "proposed-work" ? ["sprint-proposals"] : key[1] === "work" ? ["delivery-work", "sprint-membership"] : ["planning-sprint"];
  } else if (key[0] === "product-backlog") {
    [, , actorId, sessionId, workspaceId] = key;
    productId = string(key[5]);
    if (key[1] === "hierarchy") {
      if (record(key[6])) { branchType = string(key[6].branchType); branchId = string(key[6].branchId); }
      families = ["product-hierarchy"];
    }
    else if (key[1] === "personas" || key[1] === "persona") {
      if (key[1] === "persona") personaId = string(key[6]);
      families = ["product-personas"];
    }
    else return null;
  } else if (key[0] === "timeline" && key[1] === "calendar") {
    [, , actorId, sessionId, workspaceId] = key;
    startDate = string(key[5]); endDate = string(key[6]); families = ["timeline"];
  } else if (key[0] === "timeline" && key[1] === "detail") {
    [, , actorId, sessionId, workspaceId] = key;
    projectId = string(key[5]); sprintId = string(key[6]);
    if (projectId === undefined || sprintId === undefined) return null;
    families = ["timeline"];
  } else if (key[0] === "access-context" && key[1] === "discovery") {
    [, , actorId, sessionId, workspaceId] = key; families = ["workspace-discovery"];
  } else if (key[0] === "administration-teams-view") {
    [, , actorId, sessionId, workspaceId] = key;
    teamId = string(key[5]); projectId = string(key[6]); startDate = string(key[7]); endDate = string(key[8]);
    if (key[1] === "choices" || key[1] === "team-members") families = ["administration-teams", "participation"];
    else if (key[1] === "team-shares" || key[1] === "project-shares") families = ["capacity-shares"];
    else return null;
  } else if (key[0] === "administration-roles-and-policies" && key[1] === "choices") {
    [, , actorId, sessionId, workspaceId] = key; projectId = string(key[5]);
    if (key[6] === "team") teamId = string(key[7]);
    families = ["workspace-discovery"];
  } else if (key[0] === "security-inspection") {
    [, , actorId, sessionId, workspaceId] = key;
    if (key[5] === "project") projectId = string(key[6]);
    if (key[5] === "team") teamId = string(key[6]);
    families = ["workspace-discovery"];
  } else if (typeof key[2] === "string" && ["account-choices", "administration-sessions", "member-availability", "working-week"].includes(key[2])) {
    actorId = key[0]; workspaceId = key[1];
    sessionId = key[key[2] === "account-choices" || key[2] === "working-week" ? 3 : 4];
    if (key[2] === "administration-sessions" || key[2] === "member-availability") accountId = string(key[3]);
    families = key[2] === "member-availability" ? ["capacity-availability"] : key[2] === "working-week" ? ["capacity-working-week"] : ["administration-accounts"];
  } else {
    [ , actorId, sessionId, workspaceId] = key;
    switch (key[0]) {
      case "for-you": families = ["for-you"]; break;
      case "people-team-choices": families = ["administration-teams", "participation", "workspace-discovery"]; break;
      case "administration-audit": families = ["audit"]; break;
      case "administration-product-directory": families = ["administration-products"]; break;
      case "administration-product-choices": case "administration-product-owners": case "product-owner-candidates":
        productId = string(key[4]); families = ["administration-products"]; break;
      case "administration-projects-view-choices":
        if (key[4] === "project") projectId = string(key[5]);
        if (key[4] === "team") teamId = string(key[5]);
        productId = string(key[6]); families = ["administration-projects", "participation"]; break;
      case "plan-calendar":
        projectId = string(key[4]); startDate = string(key[5]); endDate = string(key[6]); families = ["planning-sprint"]; break;
      case "plan-work": case "plan-epic-stories":
        if (key[0] === "plan-epic-stories") { branchType = "epic"; branchId = string(key[7]); }
        projectId = string(key[4]); startDate = string(key[5]); endDate = string(key[6]); families = ["planning-work", "sprint-proposals"]; break;
      case "plan-sprint-details": case "plan-sprint-history":
        projectId = string(key[4]); sprintId = string(key[5]); families = ["planning-sprint", "sprint-membership"]; break;
      case "plan-sprint-scheduled-capacity":
        projectId = string(key[4]); sprintId = string(key[5]); families = ["scheduled-capacity"]; break;
      case "people-capacity": case "people-allocation": case "people-allocation-choices":
        teamId = string(key[4]); startDate = string(key[5]); endDate = string(key[6]);
        if (key[0] !== "people-capacity") allocationId = string(key[7]);
        families = key[0] === "people-capacity" ? ["scheduled-capacity"] : key[0] === "people-allocation-choices"
          ? ["capacity-allocations", "participation", "product-hierarchy"] : ["capacity-allocations"]; break;
      default: return null;
    }
  }
  if (typeof actorId !== "string" || typeof sessionId !== "string" || typeof workspaceId !== "string" || !actorId || !sessionId || !workspaceId) return null;
  return { actorId, sessionId, workspaceId, families, productId, personaId, branchType, branchId, projectId, sprintId, teamId, accountId, allocationId, objectType, objectId, startDate, endDate, reportSelection };
}

function sameIdentity(read: IndexedRead, identity: QueryIdentity): boolean {
  return read.actorId === identity.actorId && read.sessionId === identity.sessionId && read.workspaceId === identity.workspaceId;
}

/** Match the originating protected query and, when supplied, its resource. */
export function matchesProtectedQueryScope(
  key: QueryKey,
  scope: QueryIdentity & Readonly<{ resourceId?: string }>,
): boolean {
  const read = indexedRead(key);
  if (read === null || !sameIdentity(read, scope)) return false;
  if (scope.resourceId === undefined) return true;
  return [read.productId, read.personaId, read.branchId, read.projectId, read.sprintId,
    read.teamId, read.accountId, read.allocationId, read.objectId].includes(scope.resourceId);
}

function scopeMatches(read: IndexedRead, scope: Readonly<Record<string, BrowserJsonValue>>): boolean {
  for (const field of ["productId", "personaId", "projectId", "sprintId", "teamId", "accountId", "allocationId"] as const) {
    const affected = scope[field];
    const known = read[field];
    if (typeof affected === "string" && known !== undefined && affected !== known) return false;
  }
  if (typeof scope.taskId === "string" && read.objectType === "task" && read.objectId !== scope.taskId) return false;
  if (typeof scope.storyId === "string" && read.objectType === "story" && read.objectId !== scope.storyId) return false;
  if (typeof scope.objectId === "string" && scope.objectType === read.objectType && read.objectId !== scope.objectId) return false;
  if (typeof scope.branchId === "string" && read.branchId !== undefined && scope.branchType === read.branchType && scope.branchId !== read.branchId) return false;
  if (typeof scope.startDate === "string" && read.endDate !== undefined && scope.startDate > read.endDate) return false;
  if (typeof scope.endDate === "string" && read.startDate !== undefined && scope.endDate < read.startDate) return false;
  if (read.reportSelection !== undefined && !reportSelectionMatchesScope(read.reportSelection, scope)) return false;
  return true;
}

function selectKeys(client: QueryClient, identity: QueryIdentity, families?: readonly LiveInvalidationResourceFamily[], scope: Readonly<Record<string, BrowserJsonValue>> = {}, activeOnly = false): readonly QueryKey[] {
  return client.getQueryCache().findAll(activeOnly ? { type: "active" } : {}).flatMap((query) => {
    const read = indexedRead(query.queryKey);
    return read !== null && sameIdentity(read, identity) &&
      (families === undefined || read.families.some((family) => families.includes(family))) && scopeMatches(read, scope)
      ? [query.queryKey] : [];
  });
}

/** Cache entries bound to a browser session, including inactive workspaces. */
export function selectSessionProtectedQueryKeys(
  client: QueryClient,
  identity: Readonly<{ actorId: string; sessionId: string }>,
): readonly QueryKey[] {
  return client.getQueryCache().getAll().flatMap(({ queryKey: key }) => {
    const read = indexedRead(key);
    if (read !== null && read.actorId === identity.actorId && read.sessionId === identity.sessionId) return [key];
    if (key[0] === "access-context" && (key[1] === "session" || key[1] === "workspace-choices") && key[2] === identity.actorId && key[3] === identity.sessionId) return [key];
    if ((key[0] === "profile" || key[0] === "sessions") && key[1] === identity.actorId && key[2] === identity.actorId) return [key];
    if (key[0] === "global-search-overlay" && key[3] === identity.actorId && key[4] === identity.sessionId) return [key];
    if (key[0] === "board" && key[1] === "personal-arrangement" && typeof key[2] === "string") {
      try {
        const parsed: unknown = JSON.parse(key[2]);
        if (Array.isArray(parsed) && record(parsed[0]) && parsed[0].accountId === identity.actorId && parsed[1] === identity.sessionId) return [key];
      } catch {
        // A malformed key does not establish ownership of a protected read.
      }
    }
    return [];
  });
}

/** Cached representations tied to one admitted workspace, including inactive views. */
export function selectWorkspaceProtectedQueryKeys(client: QueryClient, identity: QueryIdentity): readonly QueryKey[] {
  return client.getQueryCache().getAll().flatMap(({ queryKey: key }) => {
    const read = indexedRead(key);
    if (read !== null && sameIdentity(read, identity)) return [key];
    if (key.some((_, index) => key[index] === identity.actorId &&
        key[index + 1] === identity.sessionId && key[index + 2] === identity.workspaceId)) return [key];
    if (key[0] === "discussion" && key[1] === identity.actorId && key[2] === identity.workspaceId && key[5] === identity.sessionId) return [key];
    if (key[0] === "board" && key[1] === "personal-arrangement" && typeof key[2] === "string") {
      try {
        const parsed: unknown = JSON.parse(key[2]);
        if (Array.isArray(parsed) && record(parsed[0]) && parsed[0].accountId === identity.actorId &&
            parsed[0].workspaceId === identity.workspaceId && parsed[1] === identity.sessionId) return [key];
      } catch {
        // A malformed key does not establish its originating workspace.
      }
    }
    return [];
  });
}

export function selectActiveLiveQueryKeys(client: QueryClient, context: QueryIdentity): readonly QueryKey[] {
  return selectKeys(client, context, undefined, {}, true);
}

export function selectActiveCueQueryKeys(client: QueryClient, context: QueryIdentity, cue: LiveInvalidationTransportPayload, collection: "all" | "forYou"): readonly QueryKey[] {
  if (cue.workspaceId !== context.workspaceId || !hasValidInvalidationScope(cue)) return [];
  const families: readonly LiveInvalidationResourceFamily[] = liveInvalidationResourceFamilies[cue.kind];
  if (collection === "forYou" && !families.includes("for-you")) return [];
  return selectKeys(client, context, collection === "forYou" ? ["for-you"] : families, cue.scope, true);
}

function currentIdentity(scope: Readonly<{ actorId: string; sessionId?: string; workspaceId: string }>): QueryIdentity | null {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return current !== null && current.actorId === scope.actorId && current.workspaceId === scope.workspaceId && (scope.sessionId === undefined || scope.sessionId === current.sessionId)
    ? { actorId: current.actorId, sessionId: current.sessionId, workspaceId: current.workspaceId } : null;
}

function exactFilters(keys: readonly QueryKey[]): readonly QueryFilters[] {
  return keys.map((queryKey) => ({ queryKey, exact: true }));
}

// The mutation owner supplies these affected scopes only after validating its
// confirmation. These are scope values, not a capacity receipt wire schema.
export type CapacityChangeAffectedScope = Extract<SupportedLiveInvalidationTransportPayload,
  { kind: "capacity.share.changed" | "capacity.availability.changed" | "capacity.working_week.changed" | "capacity.allocation.changed" }> & Readonly<{ allocationId?: string }>;

export function capacityAffectedQueryFilters(client: QueryClient, identity: QueryIdentity, affected: readonly CapacityChangeAffectedScope[]): readonly QueryFilters[] {
  const current = currentIdentity(identity);
  if (current === null || current.sessionId !== identity.sessionId) return [];
  const keys = new Map<string, QueryKey>();
  for (const effect of affected) {
    if (effect.workspaceId !== identity.workspaceId || !hasValidInvalidationScope(effect)) continue;
    const families: readonly LiveInvalidationResourceFamily[] = liveInvalidationResourceFamilies[effect.kind];
    const scope = effect.kind === "capacity.allocation.changed" && effect.allocationId !== undefined
      ? { ...effect.scope, allocationId: effect.allocationId } : effect.scope;
    for (const key of selectKeys(client, identity, families, scope)) keys.set(JSON.stringify(key), key);
  }
  if (affected.some((effect) => effect.workspaceId === identity.workspaceId && hasValidInvalidationScope(effect))) {
    for (const key of selectKeys(client, identity, ["audit"])) keys.set(JSON.stringify(key), key);
  }
  return exactFilters([...keys.values()]);
}

export type TaskExecutionQueryScope = Readonly<{ actorId: string; sessionId?: string; workspaceId: string; projectId: string; sprintId: string; taskId: string }>;

export function reconcileTaskExecution(client: QueryClient, scope: TaskExecutionQueryScope, receipt: TaskExecutionTransportReceipt): void {
  const identity = currentIdentity(scope);
  if (identity === null || (scope.sessionId !== undefined && scope.sessionId !== identity.sessionId) || receipt.projectId !== scope.projectId || receipt.sprintId !== scope.sprintId || receipt.taskId !== scope.taskId) return;
  const cueScope = { projectId: scope.projectId, sprintId: scope.sprintId, taskId: scope.taskId };
  for (const key of selectKeys(client, identity, liveInvalidationResourceFamilies["task.execution.changed"], cueScope)) {
    void client.invalidateQueries({ queryKey: key, exact: true });
  }
}

export function collaborationInvalidationKeys(scope: TaskExecutionQueryScope, _operation: "setBlocker" | "resolveBlocker" | "handoff" | "handoffResponse" | "managedOwner", client: QueryClient = queryClient): readonly QueryKey[] {
  const identity = currentIdentity(scope);
  if (identity === null || (scope.sessionId !== undefined && scope.sessionId !== identity.sessionId)) return [];
  return selectKeys(client, identity, liveInvalidationResourceFamilies["task.handoff.changed"], { projectId: scope.projectId, sprintId: scope.sprintId, taskId: scope.taskId });
}

export type AdministrationChangeQueryScopes = Readonly<{
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  productIds: readonly string[];
  projectIds: readonly string[];
  teamIds: readonly string[];
  accountIds: readonly string[];
}>;

/** Keep concurrent account-choice refreshes from canceling one another. If a
 * read predates an invalidation, perform a trailing read after it settles. */
export async function invalidateAdministrationAccountChoices(client: QueryClient, queryKey: QueryKey): Promise<void> {
  const wasFetching = client.getQueryState(queryKey)?.fetchStatus === "fetching";
  const filters = { queryKey, exact: true } as const;
  await client.invalidateQueries(filters, { cancelRefetch: false });
  if (wasFetching && client.getQueryState(queryKey) !== undefined) {
    await client.invalidateQueries(filters, { cancelRefetch: false });
  }
}

export function administrationChangeQueryFilters(client: QueryClient, scopes: AdministrationChangeQueryScopes): readonly QueryFilters[] {
  // A later workspace selection must not discard the originating workspace's
  // cached reads, but a replaced browser session must never refresh them.
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (current === null || current.actorId !== scopes.actorId ||
      (scopes.sessionId !== undefined && current.sessionId !== scopes.sessionId)) return [];
  const identity = { actorId: scopes.actorId, sessionId: current.sessionId, workspaceId: scopes.workspaceId };
  const families = new Set<LiveInvalidationResourceFamily>(["workspace-discovery", "audit"]);
  if (scopes.productIds.length) ["administration-products", "administration-projects", "product-hierarchy", "planning-work"].forEach((family) => families.add(family as LiveInvalidationResourceFamily));
  if (scopes.projectIds.length) liveInvalidationResourceFamilies["administration.project.changed"].forEach((family) => families.add(family));
  if (scopes.teamIds.length) liveInvalidationResourceFamilies["administration.team.changed"].forEach((family) => families.add(family));
  if (scopes.accountIds.length) {
    liveInvalidationResourceFamilies["administration.account.changed"].forEach((family) => families.add(family));
    families.add("administration-products"); families.add("administration-teams");
  }
  const keys = selectKeys(client, identity, [...families]).filter((key) => {
    const read = indexedRead(key);
    if (read === null) return false;
    return ([
      [read.productId, scopes.productIds], [read.projectId, scopes.projectIds],
      [read.teamId, scopes.teamIds], [read.accountId, scopes.accountIds],
    ] as const).every(([value, ids]) => value === undefined || ids.length === 0 || ids.includes(value));
  });
  return exactFilters(keys);
}

export function securityChangeInvalidationFilters(
  origin: Readonly<{ actorId: string; sessionId?: string; workspaceId: string; reviewId: string }>,
  result: SecurityConfirmationTransportReceipt,
  client: QueryClient = queryClient,
): readonly QueryFilters[] {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (current === null || current.actorId !== origin.actorId ||
      (origin.sessionId !== undefined && current.sessionId !== origin.sessionId) ||
      result.reviewId !== origin.reviewId) return [];
  // Navigation may have moved to another workspace while this confirmation
  // was pending. Its originating workspace's cache still needs to go stale.
  const identity = { actorId: origin.actorId, sessionId: current.sessionId, workspaceId: origin.workspaceId };
  const affected = result.change.scope;
  if (affected.kind === "workspace" && affected.resourceId !== origin.workspaceId) return [];
  const scope: Readonly<Record<string, BrowserJsonValue>> = affected.kind === "project"
    ? { projectId: affected.resourceId }
    : affected.kind === "team" ? { teamId: affected.resourceId } : {};
  const families: readonly LiveInvalidationResourceFamily[] = [
    "workspace-discovery", "audit", "administration-products", "administration-projects",
    "administration-teams", "administration-accounts", "participation", "product-hierarchy", "product-personas",
    "planning-work", "planning-sprint", "sprint-proposals", "sprint-membership",
    "delivery-work", "for-you", "timeline", "reporting", "scheduled-capacity",
    "capacity-availability", "capacity-working-week", "capacity-shares", "capacity-allocations",
    "work-object", "discussion", "activity",
  ];
  let keys = selectKeys(client, identity, families, scope);
  if (result.change.kind === "binding" && result.change.principalKind === "account" && result.change.principalId !== identity.actorId) {
    // Another account's binding change can change the catalog and audit, but
    // does not establish a change to the current account's delivery access.
    keys = keys.filter((key) => key[0] === "administration-roles-and-policies" || key[0] === "administration-audit" || key[0] === "security-inspection");
  } else {
    // Workspace choices are session-scoped rather than workspace-scoped, and
    // therefore are not part of the indexed workspace reads above.
    const choicesKey = ["access-context", "workspace-choices", identity.actorId, identity.sessionId] as const;
    if (client.getQueryCache().find({ queryKey: choicesKey, exact: true })) keys = [...keys, choicesKey];
  }
  return exactFilters(keys);
}

export type ObjectSaveQueryScope = QueryIdentity & Readonly<{
  objectType: "initiative" | "epic" | "story" | "task";
  objectId: string;
  productId?: string;
  projectId?: string;
  sprintId?: string;
  parentId?: string;
}>;

/** Product-wide hierarchy pages may contain either affected branch; popup
 * activity is refreshed only for the affected work objects and parents. */
export function productOrganizationQueryKeys(client: QueryClient, scope: QueryIdentity & Readonly<{
  productId: string;
  sourceBranchIds: readonly string[];
  destinationBranchId: string;
  affectedObjectIds: readonly string[];
}>): Readonly<{ hierarchyQueryKeys: readonly QueryKey[]; activityQueryKeys: readonly QueryKey[] }> {
  if (currentIdentity(scope) === null) return { hierarchyQueryKeys: [], activityQueryKeys: [] };
  const affected = new Set([...scope.sourceBranchIds, scope.destinationBranchId, ...scope.affectedObjectIds]);
  const keys = selectKeys(client, scope, ["product-hierarchy", "activity"]);
  return {
    hierarchyQueryKeys: keys.filter((key) => {
      const read = indexedRead(key);
      return read?.productId === scope.productId && read.families.includes("product-hierarchy");
    }),
    activityQueryKeys: keys.filter((key) => {
      const read = indexedRead(key);
      return read?.productId === scope.productId && read.families.includes("activity") &&
        read.objectId !== undefined && affected.has(read.objectId);
    }),
  };
}

export function objectSaveQueryKeys(client: QueryClient, scope: ObjectSaveQueryScope, affectedScopes: readonly Readonly<Record<string, BrowserJsonValue>>[]): readonly QueryKey[] {
  const current = currentIdentity(scope);
  if (current === null || current.sessionId !== scope.sessionId) return [];
  const base: Readonly<Record<string, BrowserJsonValue>> = {
    objectType: scope.objectType, objectId: scope.objectId,
    ...(scope.productId === undefined ? {} : { productId: scope.productId }),
    ...(scope.projectId === undefined ? {} : { projectId: scope.projectId }),
    ...(scope.sprintId === undefined ? {} : { sprintId: scope.sprintId }),
  };
  const families = liveInvalidationResourceFamilies["product.content.changed"];
  const affected = [base, ...affectedScopes.map((value) => ({ ...base, ...value }))];
  const keys = selectKeys(client, scope, families);
  return keys.filter((key) => {
    const read = indexedRead(key);
    return read !== null && affected.some((item) => scopeMatches(read, item));
  });
}

/** A confirmed delivery Task creation affects its Story, Sprint work and totals. */
export function taskCreationQueryKeys(client: QueryClient, scope: ObjectSaveQueryScope & Readonly<{ parentId: string; projectId: string; sprintId: string }>): readonly QueryKey[] {
  const current = currentIdentity(scope);
  if (current === null || current.sessionId !== scope.sessionId) return [];
  const base: Readonly<Record<string, BrowserJsonValue>> = { projectId: scope.projectId, sprintId: scope.sprintId,
    ...(scope.productId === undefined ? {} : { productId: scope.productId }) };
  const families: readonly LiveInvalidationResourceFamily[] = ["product-hierarchy", "work-object", "planning-work",
    "planning-sprint", "sprint-proposals", "sprint-membership", "delivery-work"];
  return selectKeys(client, scope, families, base).filter((key) => {
    const read = indexedRead(key);
    if (read === null || (key[0] === "product-backlog" && scope.productId === undefined)) return false;
    if (read.objectType === "task" && read.objectId !== undefined && read.objectId !== scope.objectId) return false;
    if (read.objectType === "story" && read.objectId !== undefined && read.objectId !== scope.parentId) return false;
    return true;
  });
}

export type ProposalQueryScope = QueryIdentity & Readonly<{
  productId?: string;
  projectId?: string;
  sprintId?: string;
  formerDestinationsKnown: boolean;
}>;

export function proposalQueryKeys(client: QueryClient, scope: ProposalQueryScope): readonly QueryKey[] {
  const current = currentIdentity(scope);
  if (current === null || current.sessionId !== scope.sessionId) return [];
  const families: readonly LiveInvalidationResourceFamily[] = ["product-hierarchy", "work-object", "planning-work", "planning-sprint", "sprint-proposals", "sprint-membership", "delivery-work"];
  // When former destinations are unknown, a workspace-scoped reread is needed
  // to clear any old destination; it still stays within the originating session.
  const affected: Readonly<Record<string, BrowserJsonValue>> = scope.formerDestinationsKnown
    ? { ...(scope.productId === undefined ? {} : { productId: scope.productId }), ...(scope.projectId === undefined ? {} : { projectId: scope.projectId }), ...(scope.sprintId === undefined ? {} : { sprintId: scope.sprintId }) }
    : {};
  return selectKeys(client, scope, families, affected);
}
