import type { BrowserJsonValue } from "../models/browserCategories";

export interface LiveInvalidationTransportPayload {
  workspaceId: string;
  scope: Readonly<Record<string, BrowserJsonValue>>;
  kind: string;
}

type ProductBranchType = "product" | "initiative" | "epic" | "story";
type ProductBranchScope = Readonly<{
  productId: string;
  branchType: ProductBranchType;
  branchId: string;
}>;
type ProductContentScope = Readonly<{
  productId: string;
  branchId: string;
  objectId: string;
}> & (
  | Readonly<{ branchType: "product"; objectType: "initiative" }>
  | Readonly<{ branchType: "initiative"; objectType: "epic" }>
  | Readonly<{ branchType: "epic"; objectType: "story" }>
  | Readonly<{ branchType: "story"; objectType: "task" }>
);
type TaskScope = Readonly<{ projectId: string; sprintId: string; taskId: string }>;
type FiniteInterval = Readonly<{ startDate: string; endDate: string }>;
type EmptyScope = Readonly<Record<string, never>>;

// IDs are nonblank; dates are canonical inclusive calendar dates. Validation
// also checks parentage, date order and the exact keys at the wire boundary.
export interface LiveInvalidationScopeByKind {
  "product.content.changed": ProductContentScope;
  "product.persona.changed": Readonly<{ productId: string; personaId: string }>;
  "product.branch.changed": ProductBranchScope;
  "proposal.product.changed": Readonly<{ productId: string; storyId: string }>;
  "proposal.sprint.changed": Readonly<{ projectId: string; sprintId: string }>;
  "sprint.changed": Readonly<{ projectId: string; sprintId: string }>;
  "sprint.membership.changed": Readonly<{ projectId: string; sprintId: string }>;
  "task.handoff.changed": TaskScope;
  "task.collaboration.changed": TaskScope;
  "task.execution.changed": TaskScope;
  "capacity.share.changed": Readonly<{
    teamId: string; projectId: string; startDate: string; endDate: string | null;
  }>;
  "capacity.availability.changed": Readonly<{ accountId: string }> & FiniteInterval;
  "capacity.working_week.changed": EmptyScope;
  "capacity.allocation.changed": Readonly<{
    teamId: string; accountId: string; projectId: string;
  }> & FiniteInterval;
  "administration.product.changed": Readonly<{ productId: string }>;
  "administration.project.changed": Readonly<{ projectId: string }>;
  "administration.team.changed": Readonly<{ teamId: string }>;
  "administration.account.changed": Readonly<{ accountId: string }>;
  "administration.workspace.changed": EmptyScope;
  "administration.audit.changed": EmptyScope;
}

export type LiveInvalidationKind = keyof LiveInvalidationScopeByKind;
export type SupportedLiveInvalidationTransportPayload = {
  [K in LiveInvalidationKind]: Readonly<{
    workspaceId: string;
    kind: K;
    scope: LiveInvalidationScopeByKind[K];
  }>;
}[LiveInvalidationKind];

export type TaskExecutionInvalidationTransportPayload = Extract<
  SupportedLiveInvalidationTransportPayload,
  { kind: "task.execution.changed" }
>;

// Families identify candidate protected reads, not query keys or access grants.
// Consumers must match the active actor, session, workspace and available scope;
// where a relationship cannot be determined, reread the relevant workspace
// family instead of inventing a Product, destination, member or interval.
export type LiveInvalidationResourceFamily =
  | "workspace-discovery"
  | "administration-products"
  | "administration-projects"
  | "administration-teams"
  | "administration-accounts"
  | "participation"
  | "product-hierarchy"
  | "product-personas"
  | "work-object"
  | "planning-work"
  | "planning-sprint"
  | "sprint-proposals"
  | "sprint-membership"
  | "delivery-work"
  | "for-you"
  | "timeline"
  | "reporting"
  | "discussion"
  | "activity"
  | "capacity-shares"
  | "capacity-availability"
  | "capacity-working-week"
  | "capacity-allocations"
  | "scheduled-capacity"
  | "audit";

export const liveInvalidationResourceFamilies = {
  "product.content.changed": [
    "product-hierarchy",
    "work-object",
    "activity",
    "planning-work",
    "planning-sprint",
    "sprint-proposals",
    "sprint-membership",
    "delivery-work",
    "for-you",
    "timeline",
    "reporting",
  ],
  "product.persona.changed": ["product-personas", "product-hierarchy"],
  "product.branch.changed": [
    "product-hierarchy",
    "work-object",
    "discussion",
    "activity",
    "planning-work",
    "planning-sprint",
    "sprint-proposals",
    "sprint-membership",
    "delivery-work",
    "for-you",
    "timeline",
    "reporting",
  ],
  "proposal.product.changed": [
    "product-hierarchy",
    "work-object",
    "planning-work",
    "planning-sprint",
    "sprint-proposals",
  ],
  "proposal.sprint.changed": [
    "product-hierarchy",
    "work-object",
    "planning-work",
    "planning-sprint",
    "sprint-proposals",
    "sprint-membership",
    "delivery-work",
  ],
  "sprint.changed": [
    "workspace-discovery", "work-object", "activity", "planning-sprint", "sprint-proposals", "sprint-membership",
    "delivery-work", "for-you", "timeline", "reporting", "scheduled-capacity",
  ],
  "sprint.membership.changed": [
    "planning-sprint", "sprint-proposals", "sprint-membership", "delivery-work",
    "work-object", "for-you", "timeline", "reporting", "scheduled-capacity",
  ],
  "task.handoff.changed": [
    "product-hierarchy",
    "work-object",
    "planning-work",
    "planning-sprint",
    "delivery-work",
    "discussion",
    "activity",
    "for-you",
  ],
  "task.collaboration.changed": [
    "product-hierarchy", "work-object", "planning-work", "planning-sprint", "delivery-work", "discussion", "activity", "for-you",
  ],
  "task.execution.changed": [
    "product-hierarchy",
    "work-object",
    "planning-work",
    "planning-sprint",
    "sprint-membership",
    "delivery-work",
    "for-you",
    "timeline",
    "reporting",
  ],
  "capacity.share.changed": ["capacity-shares", "scheduled-capacity"],
  "capacity.availability.changed": ["capacity-availability", "scheduled-capacity"],
  "capacity.working_week.changed": ["capacity-working-week", "scheduled-capacity"],
  "capacity.allocation.changed": ["capacity-allocations", "scheduled-capacity"],
  "administration.product.changed": [
    "administration-products",
    "workspace-discovery",
    "product-hierarchy",
    "planning-work",
  ],
  "administration.project.changed": [
    "administration-projects",
    "workspace-discovery",
    "participation",
    "planning-work",
    "planning-sprint",
    "sprint-proposals",
    "sprint-membership",
    "delivery-work",
    "for-you",
    "timeline",
    "reporting",
    "capacity-shares",
    "scheduled-capacity",
  ],
  "administration.team.changed": [
    "administration-teams",
    "workspace-discovery",
    "participation",
    "planning-sprint",
    "delivery-work",
    "for-you",
    "capacity-shares",
    "capacity-allocations",
    "scheduled-capacity",
  ],
  "administration.account.changed": [
    "administration-accounts",
    "workspace-discovery",
    "participation",
    "delivery-work",
    "for-you",
    "capacity-availability",
    "scheduled-capacity",
  ],
  "administration.workspace.changed": [
    "workspace-discovery",
    "administration-products",
    "administration-projects",
    "administration-teams",
    "administration-accounts",
    "participation",
    "product-hierarchy",
    "product-personas",
    "work-object",
    "planning-work",
    "planning-sprint",
    "sprint-proposals",
    "sprint-membership",
    "delivery-work",
    "for-you",
    "timeline",
    "reporting",
    "discussion",
    "activity",
    "capacity-shares",
    "capacity-availability",
    "capacity-working-week",
    "capacity-allocations",
    "scheduled-capacity",
  ],
  "administration.audit.changed": ["audit"],
} as const satisfies Readonly<Record<LiveInvalidationKind, readonly LiveInvalidationResourceFamily[]>>;

const scopeKeys = {
  "product.content.changed": ["productId", "branchType", "branchId", "objectType", "objectId"],
  "product.persona.changed": ["productId", "personaId"],
  "product.branch.changed": ["productId", "branchType", "branchId"],
  "proposal.product.changed": ["productId", "storyId"],
  "proposal.sprint.changed": ["projectId", "sprintId"],
  "sprint.changed": ["projectId", "sprintId"],
  "sprint.membership.changed": ["projectId", "sprintId"],
  "task.handoff.changed": ["projectId", "sprintId", "taskId"],
  "task.collaboration.changed": ["projectId", "sprintId", "taskId"],
  "task.execution.changed": ["projectId", "sprintId", "taskId"],
  "capacity.share.changed": ["teamId", "projectId", "startDate", "endDate"],
  "capacity.availability.changed": ["accountId", "startDate", "endDate"],
  "capacity.working_week.changed": [],
  "capacity.allocation.changed": ["teamId", "accountId", "projectId", "startDate", "endDate"],
  "administration.product.changed": ["productId"],
  "administration.project.changed": ["projectId"],
  "administration.team.changed": ["teamId"],
  "administration.account.changed": ["accountId"],
  "administration.workspace.changed": [],
  "administration.audit.changed": [],
} as const satisfies { readonly [K in LiveInvalidationKind]: readonly (keyof LiveInvalidationScopeByKind[K])[] };

function isCalendarDate(value: BrowserJsonValue): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) return false;
  const date = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

// Validation is not recipient authorization; the server checks that separately.
export function hasValidInvalidationScope(
  cue: LiveInvalidationTransportPayload,
): cue is SupportedLiveInvalidationTransportPayload {
  if (typeof cue?.workspaceId !== "string" || cue.workspaceId.length === 0 || cue.workspaceId.trim() !== cue.workspaceId ||
      typeof cue.kind !== "string" || typeof cue.scope !== "object" ||
      cue.scope === null || Array.isArray(cue.scope)) return false;
  if (!Object.prototype.hasOwnProperty.call(scopeKeys, cue.kind)) return false;
  const keys: readonly string[] = scopeKeys[cue.kind as LiveInvalidationKind];
  if (Object.keys(cue.scope).length !== keys.length ||
      !keys.every((key) => Object.prototype.hasOwnProperty.call(cue.scope, key))) return false;
  for (const key of keys) {
    if (["branchType", "objectType", "startDate", "endDate"].includes(key)) continue;
    const value = cue.scope[key];
    if (typeof value !== "string" || value.length === 0 || value.trim() !== value) return false;
  }
  if ("branchType" in cue.scope) {
    const branch = cue.scope.branchType;
    if (!["product", "initiative", "epic", "story"].includes(branch as string) ||
        (branch === "product" && cue.scope.branchId !== cue.scope.productId)) return false;
  }
  if ("objectType" in cue.scope) {
    const parents: Readonly<Record<string, string>> = {
      initiative: "product", epic: "initiative", story: "epic", task: "story",
    };
    const objectType = cue.scope.objectType;
    if (typeof objectType !== "string" || parents[objectType] === undefined ||
        parents[objectType] !== cue.scope.branchType) return false;
  }
  if ("startDate" in cue.scope) {
    const start = cue.scope.startDate;
    const end = cue.scope.endDate;
    if (!isCalendarDate(start) ||
        (end === null ? cue.kind !== "capacity.share.changed" : !isCalendarDate(end) || end < start)) return false;
  }
  return true;
}

// Kept for callers that only need to validate the published execution variant.
export function hasValidTaskExecutionScope(
  cue: LiveInvalidationTransportPayload,
): boolean {
  if (cue.kind !== "task.execution.changed") return true;
  return hasValidInvalidationScope(cue);
}
