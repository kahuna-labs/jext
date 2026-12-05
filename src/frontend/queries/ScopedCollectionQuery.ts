import type { InfiniteData, UseInfiniteQueryResult } from "@tanstack/react-query";
import type { DeliverySprintChoicesTransportPage, DeliverySprintContextTransportResponse } from "../api/deliverySprintSchemas";
import type { CurrentSprintResolution, DeliveryScopeInterface } from "../api/DeliveryScopeInterface";
import type {
  ProductHierarchyTransportPage,
  WorkItemTransportProjection,
} from "../api/workSchemas";
import type { BrowserJsonValue } from "../models/browserCategories";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import {
  matchesProtectedQueryScope,
  QueryClient,
  type ScopedCollectionObserverBindings,
} from "./QueryClient";

type CollectionScope = Readonly<{
  actorId: string;
  workspaceId: string;
  queryKey: readonly unknown[];
  sessionId?: string;
  productId?: string;
  projectId?: string;
  sprintId?: string;
  branchId?: string;
  collection?: string;
  resourceId?: string;
  resourceType?: string;
  teamId?: string;
  startDate?: string;
  endDate?: string;
  filters?: Readonly<Record<string, BrowserJsonValue>>;
  search?: string;
  continuation?: ProductHierarchyTransportPage["continuation"];
  observerId?: string;
  requestId?: string;
}>;

type AppendScope = Omit<CollectionScope, "continuation">;

type SubscriptionScope = CollectionScope;

type SprintChoicesScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
  search: string;
  queryKey: readonly unknown[];
  continuation?: DeliverySprintChoicesTransportPage["continuation"];
  observerId?: string;
  requestId?: string;
}>;

type DeliveryContextScope = CurrentSprintResolution;

const workflowStatuses: readonly string[] = [
  "backlog",
  "in_progress",
  "review",
  "done",
];

const horizons: readonly string[] = ["now", "next", "later", "done"];
const objectTypes: readonly string[] = ["initiative", "epic", "story", "task"];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function sameJson(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (Array.isArray(left) || Array.isArray(right)) {
    return Array.isArray(left) && Array.isArray(right) &&
      left.length === right.length && left.every((value, index) => sameJson(value, right[index]));
  }
  if (!isRecord(left) || !isRecord(right)) return false;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length &&
    keys.every((key) => Object.hasOwn(right, key) && sameJson(left[key], right[key]));
}

/** Extra selection fields must be carried by the originating query key. */
function matchesSelection(scope: CollectionScope): boolean {
  const key = scope.queryKey;
  let productId: unknown;
  let projectId: unknown;
  let sprintId: unknown;
  let branchId: unknown;
  let collection: unknown;
  let resourceType: unknown;
  let teamId: unknown;
  let startDate: unknown;
  let endDate: unknown;
  let filters: unknown;
  let search: unknown;
  if (key[0] === "product-backlog" && key[1] === "hierarchy") {
    productId = key[5];
    if (isRecord(key[6])) {
      branchId = key[6].branchId;
      resourceType = key[6].branchType;
      filters = key[6].filters;
      if (isRecord(filters)) search = filters.search;
    }
  } else if ((key[0] === "board" || key[0] === "outline") &&
      (key[1] === "work" || key[1] === "proposed-work" || key[1] === "sprint-choices")) {
    projectId = key[5];
    if (key[1] === "sprint-choices") search = key[6];
    else {
      sprintId = key[6];
      collection = key[1] === "proposed-work" ? "proposed" : key[0];
    }
  } else if (key[0] === "plan-work" || key[0] === "plan-epic-stories") {
    projectId = key[4];
    startDate = key[5];
    endDate = key[6];
    if (key[0] === "plan-epic-stories") branchId = key[7];
    if (isRecord(key[7])) {
      branchId = key[7].epicId ?? key[7].initiativeId;
      collection = key[7].collection;
      filters = key[7].filters;
      search = key[7].search;
    }
  } else if (key[0] === "timeline" && key[1] === "calendar") {
    startDate = key[5];
    endDate = key[6];
  } else if (key[0] === "people-capacity" || key[0] === "people-allocation") {
    teamId = key[4];
    startDate = key[5];
    endDate = key[6];
  } else if (key[0] === "administration-audit") {
    filters = {
      ...(key[4] === undefined ? {} : { actorId: key[4] }),
      ...(key[5] === undefined ? {} : { action: key[5] }),
      ...(key[6] === undefined ? {} : { resource: key[6] }),
    };
  } else if (key[0] === "administration-product-owners" ||
      key[0] === "product-owner-candidates" || key[0] === "administration-product-choices") {
    productId = key[4];
    resourceType = "product";
  } else if (key[0] === "shared-object-popup" && isRecord(key[4])) {
    productId = key[4].productId;
    projectId = key[4].projectId;
    sprintId = key[4].sprintId;
    resourceType = key[4].objectType;
  } else if (key[0] === "for-you") {
    collection = "for-you";
  }
  return (scope.productId === undefined || scope.productId === productId) &&
    (scope.projectId === undefined || scope.projectId === projectId) &&
    (scope.sprintId === undefined || scope.sprintId === sprintId) &&
    (scope.branchId === undefined || scope.branchId === branchId) &&
    (scope.collection === undefined || scope.collection === collection) &&
    (scope.resourceType === undefined || scope.resourceType === resourceType) &&
    (scope.teamId === undefined || scope.teamId === teamId) &&
    (scope.startDate === undefined || scope.startDate === startDate) &&
    (scope.endDate === undefined || scope.endDate === endDate) &&
    (scope.filters === undefined || sameJson(scope.filters, filters)) &&
    (scope.search === undefined || scope.search === search);
}

function isOptional(
  value: unknown,
  validate: (candidate: unknown) => boolean,
): boolean {
  return value === undefined || validate(value);
}

function isString(value: unknown): boolean {
  return typeof value === "string";
}

function isNumber(value: unknown): boolean {
  return typeof value === "number" && Number.isFinite(value);
}

function isRevision(value: unknown): boolean {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isBoolean(value: unknown): boolean {
  return typeof value === "boolean";
}

function isNullableString(value: unknown): boolean {
  return value === null || isString(value);
}

function isNullableNumber(value: unknown): boolean {
  return value === null || isNumber(value);
}

function isWorkflowStatus(value: unknown): boolean {
  return typeof value === "string" && workflowStatuses.includes(value);
}

function isControl(value: unknown): boolean {
  if (!isRecord(value)) return false;
  if (!Array.isArray(value.permittedWorkflowDestinations)) return false;

  const destinations: readonly unknown[] = value.permittedWorkflowDestinations;
  return (
    typeof value.actorId === "string" &&
    typeof value.workspaceId === "string" &&
    typeof value.resourceId === "string" &&
    typeof value.action === "string" &&
    isNullableString(value.field) &&
    isNullableString(value.relationship) &&
    (value.decision === "allowed" ||
      value.decision === "denied" ||
      value.decision === "unavailable") &&
    (value.resourceRevision === null || isRevision(value.resourceRevision)) &&
    (value.workflowRevision === null || isRevision(value.workflowRevision)) &&
    destinations.every(isWorkflowStatus)
  );
}

function isDerivedTaskPoints(value: unknown): boolean {
  return (
    isRecord(value) &&
    isNullableNumber(value.points) &&
    isRevision(value.unestimatedTaskCount) &&
    typeof value.complete === "boolean"
  );
}

function isWorkItem(value: unknown): value is WorkItemTransportProjection {
  if (!isRecord(value) || !Array.isArray(value.controls)) return false;

  const controls: readonly unknown[] = value.controls;
  const proposal = value.proposal;
  return (
    typeof value.objectType === "string" &&
    objectTypes.includes(value.objectType) &&
    typeof value.id === "string" &&
    isRevision(value.revision) &&
    (value.admissions === undefined || (value.objectType === "story" &&
      Array.isArray(value.admissions) && value.admissions.every((admission: unknown) =>
        isRecord(admission) && admission.storyId === value.id &&
        (admission.projectId === undefined || (typeof admission.projectId === "string" && admission.projectId.length > 0)) &&
        (admission.sprintId === undefined || (typeof admission.sprintId === "string" && admission.sprintId.length > 0))))) &&
    isOptional(value.parentId, isString) &&
    isOptional(value.workKey, isString) &&
    isOptional(value.title, isString) &&
    ["description", "notes", "businessValue", "narrative", "acceptanceCriteria", "completionCriteria"]
      .every((field) => isOptional(value[field], isString)) &&
    isOptional(value.personaId, isNullableString) &&
    isOptional(value.defaultProjectId, isNullableString) &&
    isOptional(value.productComplete, isBoolean) &&
    (value.epic === undefined || (isRecord(value.epic) &&
      isString(value.epic.id) && isOptional(value.epic.workKey, isString) &&
      isOptional(value.epic.title, isString))) &&
    (value.rank === undefined || value.rank === null || typeof value.rank === "string" ||
      (typeof value.rank === "number" && Number.isFinite(value.rank))) &&
    (proposal === undefined || proposal === null || (value.objectType === "story" &&
      isRecord(proposal) && proposal.storyId === value.id &&
      typeof proposal.proposalId === "string" && proposal.proposalId.length > 0 &&
      typeof proposal.projectId === "string" && proposal.projectId.length > 0 &&
      typeof proposal.sprintId === "string" && proposal.sprintId.length > 0 && isRevision(proposal.revision) &&
      isOptional(proposal.projectRevision, isRevision) && isOptional(proposal.sprintRevision, isRevision) &&
      (proposal.eligible === null || isBoolean(proposal.eligible)))) &&
    isOptional(
      value.horizon,
      (candidate) =>
        typeof candidate === "string" && horizons.includes(candidate),
    ) &&
    isOptional(value.ownerId, isNullableString) &&
    isOptional(value.workflowStatus, isWorkflowStatus) &&
    isOptional(value.completionPercentage, isNumber) &&
    isOptional(value.completed, isBoolean) &&
    isOptional(value.blocked, isBoolean) &&
    isOptional(value.reassignmentPending, isBoolean) &&
    isOptional(value.taskPoints, isNullableNumber) &&
    isOptional(value.provisionalStoryPoints, isNullableNumber) &&
    isOptional(value.derivedTaskPoints, isDerivedTaskPoints) &&
    (value.restrictions === undefined || (Array.isArray(value.restrictions) &&
      value.restrictions.every((entry: unknown) => isRecord(entry) &&
        isString(entry.action) && isNullableString(entry.field) &&
        isNullableString(entry.relationship) && Array.isArray(entry.restrictions) &&
        entry.restrictions.every(isString)))) &&
    controls.every(isControl)
  );
}

function enrichWorkPage(
  page: unknown,
  actorId: string,
  workspaceId: string,
): unknown {
  if (!isRecord(page)) return page;
  const entries = Array.isArray(page.entries) ? page.entries : undefined;
  const items: readonly unknown[] | undefined = Array.isArray(page.items)
    ? page.items
    : entries?.map((entry: unknown) => isRecord(entry) ? entry.item : undefined);
  if (items === undefined) return page;
  const hasWorkItem = items.some(
    (item) =>
      isRecord(item) &&
      typeof item.objectType === "string" &&
      objectTypes.includes(item.objectType) &&
      typeof item.id === "string",
  );
  if (!hasWorkItem) return page;
  if (("actorId" in page && page.actorId !== actorId) ||
      ("workspaceId" in page && page.workspaceId !== workspaceId)) {
    throw new Error("Collection page does not match its originating scope");
  }

  if (
    !(page.continuation === null || typeof page.continuation === "string") ||
    !items.every(isWorkItem)
  ) {
    throw new Error("Invalid work collection page");
  }

  let changed = false;
  const enriched = items.map((item) => {
    if ("actorId" in item && item.actorId !== actorId) {
      throw new Error("Work item actor does not match its originating scope");
    }
    if ("workspaceId" in item && item.workspaceId !== workspaceId) {
      throw new Error("Work item workspace does not match its originating scope");
    }
    if (!item.controls.every((control) => control.actorId === actorId &&
        control.workspaceId === workspaceId && control.resourceId === item.id)) {
      throw new Error("Work item controls do not match their originating scope");
    }
    if (!("actorId" in item) || !("workspaceId" in item)) {
      changed = true;
    }
    return { ...item, actorId, workspaceId };
  });

  if (!changed) return page;
  if (entries !== undefined && !Array.isArray(page.items)) {
    return { ...page, entries: entries.map((entry: unknown, index: number) =>
      isRecord(entry) ? { ...entry, item: enriched[index] } : entry) };
  }
  return { ...page, items: enriched };
}

function pageMatchesScope(scope: CollectionScope, page: unknown): boolean {
  if (!isRecord(page) || !(page.continuation === null || typeof page.continuation === "string")) return false;
  if ("actorId" in page && page.actorId !== scope.actorId) return false;
  if ("workspaceId" in page && page.workspaceId !== scope.workspaceId) return false;
  if ("origin" in page && !isRecord(page.origin)) return false;
  if (isRecord(page.origin) &&
      (page.origin.actorId !== scope.actorId || page.origin.workspaceId !== scope.workspaceId ||
       ("sessionId" in page.origin && page.origin.sessionId !== scope.sessionId))) return false;
  if (scope.filters !== undefined && "filters" in page && !sameJson(scope.filters, page.filters)) return false;
  if (("requestedContinuation" in page || (Array.isArray(page.events) && isRecord(page.origin))) &&
      (page.requestedContinuation ?? null) !== (scope.continuation ?? null)) return false;
  if (scope.productId !== undefined && "productId" in page && page.productId !== scope.productId) return false;
  if (scope.projectId !== undefined && "projectId" in page && page.projectId !== scope.projectId) return false;
  if (scope.sprintId !== undefined && "sprintId" in page && page.sprintId !== scope.sprintId) return false;
  if (scope.projectId !== undefined && Array.isArray(page.sprints) &&
      !page.sprints.every((sprint: unknown) => isRecord(sprint) && sprint.projectId === scope.projectId)) return false;
  if (isRecord(page.selection)) {
    if (scope.projectId !== undefined && "projectId" in page.selection &&
        page.selection.projectId !== scope.projectId) return false;
    if (scope.branchId !== undefined && page.selection.branchId !== scope.branchId &&
        page.selection.initiativeId !== scope.branchId && page.selection.epicId !== scope.branchId) return false;
    if (scope.filters !== undefined && !sameJson(scope.filters, page.selection.filters)) return false;
    if (scope.search !== undefined && page.selection.search !== scope.search &&
        !(isRecord(page.selection.filters) && page.selection.filters.search === scope.search)) return false;
  }
  return true;
}

function valueMatchesScope(scope: CollectionScope, value: unknown): boolean {
  if (!isRecord(value)) return false;
  if ("actorId" in value && value.actorId !== scope.actorId) return false;
  if ("workspaceId" in value && value.workspaceId !== scope.workspaceId) return false;
  if (scope.projectId !== undefined && "projectId" in value && value.projectId !== scope.projectId) return false;
  if (scope.sprintId !== undefined && "sprintId" in value && value.sprintId !== scope.sprintId) return false;
  if (scope.teamId !== undefined && value.teamId !== scope.teamId) return false;
  if (scope.startDate !== undefined || scope.endDate !== undefined) {
    if (!isRecord(value.interval) ||
        (scope.startDate !== undefined && value.interval.startDate !== scope.startDate) ||
        (scope.endDate !== undefined && value.interval.endDate !== scope.endDate)) return false;
  }
  return true;
}

export class ScopedCollectionQuery {
  constructor(
    private readonly queryClient: QueryClient,
    private readonly observers?: ScopedCollectionObserverBindings,
  ) {}

  /** A request owner binds this origin before dispatch and releases it on settlement. */
  private matchesRequest(scope: CollectionScope): boolean {
    if (scope.observerId === undefined || !scope.observerId.trim() ||
        scope.requestId === undefined || !scope.requestId.trim() ||
        scope.sessionId === undefined || !scope.sessionId.trim()) return false;
    const current = this.observers?.current(scope.observerId);
    return current !== undefined && current !== null &&
      current.observerId === scope.observerId && current.requestId === scope.requestId &&
      current.actorId === scope.actorId && current.sessionId === scope.sessionId &&
      current.workspaceId === scope.workspaceId && sameJson(current.queryKey, scope.queryKey) &&
      current.resourceType === scope.resourceType && current.productId === scope.productId &&
      current.projectId === scope.projectId && current.sprintId === scope.sprintId &&
      current.branchId === scope.branchId && current.collection === scope.collection &&
      sameJson(current.filters, scope.filters) && current.search === scope.search &&
      current.continuation === (scope.continuation ?? null);
  }

  private currentQuery(scope: CollectionScope) {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      context === null ||
      context.actorId !== scope.actorId ||
      context.workspaceId !== scope.workspaceId ||
      (scope.sessionId !== undefined && context.sessionId !== scope.sessionId)
    ) {
      return undefined;
    }

    if (!matchesProtectedQueryScope(scope.queryKey, {
      actorId: scope.actorId,
      sessionId: context.sessionId,
      workspaceId: scope.workspaceId,
      resourceId: scope.resourceId,
    }) || !matchesSelection(scope)) return undefined;
    if ((scope.observerId !== undefined || scope.requestId !== undefined) &&
        !this.matchesRequest(scope)) return undefined;

    const query = this.queryClient.getQueryCache().find({
      queryKey: scope.queryKey,
      exact: true,
    });
    return query?.isActive() ? query : undefined;
  }

  isCurrentRequest(scope: CollectionScope): boolean {
    return this.matchesRequest(scope) && this.currentQuery(scope) !== undefined;
  }

  reconcile<TPage>(
    scope: CollectionScope,
    page: TPage,
    error?: unknown,
  ): void {
    const query = this.currentQuery(scope);
    if (query === undefined) return;

    if (error !== undefined && error !== null) {
      if (query.state.error !== error && !this.matchesRequest(scope)) return;
      if (!query.state.isInvalidated) {
        void this.queryClient.invalidateQueries({
          queryKey: scope.queryKey,
          exact: true,
          refetchType: "none",
        });
      }
      return;
    }

    const cached: unknown = this.queryClient.getQueryData(scope.queryKey);
    const infinite = isRecord(cached) && Array.isArray(cached.pages) && Array.isArray(cached.pageParams);
    const pageResult = isRecord(page) && "continuation" in page;
    if (!infinite && !pageResult) {
      if ((scope.continuation ?? null) !== null || !valueMatchesScope(scope, page)) return;
      if (cached === page) return;
      if (!this.matchesRequest(scope)) return;
      this.queryClient.setQueryData(scope.queryKey, () =>
        this.isCurrentRequest(scope) ? page : undefined,
      );
      return;
    }
    if (cached !== undefined && !infinite) return;
    const data = cached as InfiniteData<unknown, ProductHierarchyTransportPage["continuation"]> | undefined;
    const continuation = scope.continuation ?? null;
    const index = data?.pageParams.findIndex(
      (parameter, pageIndex) =>
        (parameter ?? null) === continuation && data.pages[pageIndex] === page,
    );

    const committed = data !== undefined && index !== undefined && index >= 0;
    if (!committed && !this.matchesRequest(scope)) return;
    if (!pageMatchesScope(scope, page)) return;
    const enriched = enrichWorkPage(page, scope.actorId, scope.workspaceId);
    if (!committed) {
      // Independent callbacks can write only while the originating observer's
      // request is still registered. TanStack-owned fetches already commit
      // their pages and take the identity-checked path below.
      this.queryClient.setQueryData<
        InfiniteData<unknown, ProductHierarchyTransportPage["continuation"]>
      >(scope.queryKey, (current) => {
        if (this.currentQuery(scope) === undefined || !this.matchesRequest(scope)) return undefined;
        if (continuation === null) return { pages: [enriched], pageParams: [null] };
        if (current === undefined || current.pageParams.some((parameter) => parameter === continuation)) return undefined;
        const previous = current.pages[current.pages.length - 1];
        if (!isRecord(previous) || previous.continuation !== continuation) return undefined;
        return {
          ...current,
          pages: [...current.pages, enriched],
          pageParams: [...current.pageParams, continuation],
        };
      });
      return;
    }

    // Rewriting a retained stale page would clear TanStack's error/invalidation
    // state and could make stale controls appear current.
    if (enriched === page || query.state.error !== null || query.state.isInvalidated) return;

    this.queryClient.setQueryData<
      InfiniteData<unknown, ProductHierarchyTransportPage["continuation"]>
    >(scope.queryKey, (current) => {
      if (
        current === undefined ||
        (current.pageParams[index!] ?? null) !== continuation ||
        current.pages[index!] !== page
      ) {
        return undefined;
      }
      return {
        ...current,
        pages: current.pages.map((item, pageIndex) =>
          pageIndex === index ? enriched : item,
        ),
      };
    });
  }

  appendPage<TPage>(
    scope: AppendScope,
    continuation: string,
    page: TPage,
  ): void {
    this.reconcile({ ...scope, continuation }, page);
  }

  applyPage(
    scope: SprintChoicesScope,
    page: DeliverySprintChoicesTransportPage,
    error?: unknown,
  ): void;
  applyPage<TPage>(scope: CollectionScope, page: TPage, error?: unknown): void;
  applyPage<TPage>(
    scope: CollectionScope,
    page: TPage,
    error?: unknown,
  ): void {
    this.reconcile(scope, page, error);
  }

  subscribe<TPage>(
    scope: SubscriptionScope,
    query: UseInfiniteQueryResult<
      InfiniteData<TPage, ProductHierarchyTransportPage["continuation"]>,
      Error
    >,
  ): void {
    const current = this.currentQuery(scope);
    if (current === undefined) return;

    if (query.error !== null) {
      if (current.state.error !== query.error) return;
      if (!current.state.isInvalidated) {
        void this.queryClient.invalidateQueries({
          queryKey: scope.queryKey,
          exact: true,
          refetchType: "none",
        });
      }
      return;
    }

    const data = query.data;
    if (data === undefined || current.state.data !== data) return;

    // 
    // 
    // TanStack has already committed these pages to the originating query.
    data.pages.forEach((page, index) => {
      this.reconcile(
        { ...scope, continuation: data.pageParams[index] },
        page,
      );
    });
  }

  applyDeliveryContext(
    scope: DeliveryContextScope,
    result: DeliverySprintContextTransportResponse,
    delivery: DeliveryScopeInterface,
  ): void {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      context === null ||
      context.actorId !== scope.actorId ||
      context.sessionId !== scope.sessionId ||
      context.workspaceId !== scope.workspaceId ||
      result.projectId !== scope.projectId ||
      result.sprintId !== scope.sprintId
    ) {
      return;
    }

    const currentRequest = delivery.getCurrentSprintResolution();
    if (currentRequest === null) return;
    delivery.reconcileSprintContext(scope, currentRequest, context, result);
  }
}

// 
