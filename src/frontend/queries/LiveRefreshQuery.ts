import { invalidateAdministrationAccountChoices, selectActiveCueQueryKeys, selectActiveLiveQueryKeys, type QueryClient, type ScopedCollectionObserverBindings } from "./QueryClient";
import { ScopedCollectionQuery } from "./ScopedCollectionQuery";
import type { LiveInvalidationTransportPayload } from "../live/liveInvalidationSchema";
import { hasValidInvalidationScope, liveInvalidationResourceFamilies, type LiveInvalidationResourceFamily } from "../live/liveInvalidationSchema";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { ProductHierarchyTransportPage } from "../api/workSchemas";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type LiveContext = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
}>;

type ResultScope = Readonly<{
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  queryKey: readonly unknown[];
  resourceId?: string;
  productId?: string;
  projectId?: string;
  sprintId?: string;
  branchId?: string;
  collection?: string;
  filters?: Readonly<Record<string, BrowserJsonValue>>;
  resourceType?: string;
  search?: string;
  continuation?: ProductHierarchyTransportPage["continuation"];
  observerId?: string;
  requestId?: string;
}>;

type SubscriptionScope = ResultScope;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isJsonValue(value: unknown): value is BrowserJsonValue {
  if (
    value === null ||
    typeof value === "boolean" ||
    typeof value === "number" ||
    typeof value === "string"
  ) {
    return true;
  }
  if (Array.isArray(value)) {
    return value.every(isJsonValue);
  }
  return isRecord(value) && Object.values(value).every(isJsonValue);
}

function isUsableCue(cue: LiveInvalidationTransportPayload): boolean {
  return (
    isRecord(cue) &&
    typeof cue.workspaceId === "string" &&
    cue.workspaceId.trim().length > 0 &&
    typeof cue.kind === "string" &&
    cue.kind.trim().length > 0 &&
    isRecord(cue.scope) &&
    Object.values(cue.scope).every(isJsonValue) &&
    hasValidInvalidationScope(cue)
  );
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
    keys.every((key) => Object.prototype.hasOwnProperty.call(right, key) && sameJson(left[key], right[key]));
}

// The additional scope fields must be represented by the key; a page response
// or an old callback cannot establish which selection is currently observed.
function matchesReadScope(scope: ResultScope, key: readonly unknown[]): boolean {
  let productId: unknown;
  let projectId: unknown;
  let sprintId: unknown;
  let branchId: unknown;
  let collection: unknown;
  let filters: unknown;
  let objectId: unknown;
  if (key[0] === "product-backlog" && key[1] === "hierarchy") {
    productId = key[5];
    if (isRecord(key[6])) {
      branchId = key[6].branchId;
      filters = key[6].filters;
    }
  } else if ((key[0] === "board" || key[0] === "outline") &&
             (key[1] === "work" || key[1] === "proposed-work")) {
    projectId = key[5];
    sprintId = key[6];
    collection = key[1] === "proposed-work" ? "proposed" : key[0];
  } else if (key[0] === "shared-object-popup" && isRecord(key[4])) {
    ({ productId, projectId, sprintId, objectId } = key[4]);
  } else if (key[0] === "for-you") {
    collection = "for-you";
  }
  if ((scope.productId !== undefined && scope.productId !== productId) ||
      (scope.projectId !== undefined && scope.projectId !== projectId) ||
      (scope.sprintId !== undefined && scope.sprintId !== sprintId) ||
      (scope.branchId !== undefined && scope.branchId !== branchId) ||
      (scope.collection !== undefined && scope.collection !== collection) ||
      (scope.filters !== undefined && !sameJson(scope.filters, filters))) return false;
  return scope.resourceId === undefined ||
    [productId, projectId, sprintId, branchId, objectId].includes(scope.resourceId);
}

export class LiveRefreshQuery {
  private readonly collections: ScopedCollectionQuery;

  constructor(private readonly queryClient: QueryClient, observers?: ScopedCollectionObserverBindings,
    private readonly deferCue: (cue: LiveInvalidationTransportPayload) => boolean = () => false,
    private readonly refreshDiscovery: (scope: LiveContext) => void = () => {}) {
    this.collections = new ScopedCollectionQuery(queryClient, observers);
  }

  subscribe(
    scope: SubscriptionScope,
    result: unknown,
    error?: unknown,
  ): void {
    if (error !== undefined && error !== null) {
      this.retainStaleResult(scope, error);
      return;
    }
    this.applyMatchingResult(scope, result);
  }

  applyMatchingResult<T>(scope: ResultScope, result: T): void {
    if (scope.observerId !== undefined || scope.requestId !== undefined) {
      this.collections.reconcile(scope, result);
      return;
    }
    const query = this.currentQuery(scope);
    if (query === undefined || query.state.status !== "success") return;

    const data = query.state.data;
    if (data === result && scope.continuation === undefined) return;
    if (!isRecord(data) || !Array.isArray(data.pages) || !Array.isArray(data.pageParams)) return;
    const pages = data.pages;
    const continuation = scope.continuation ?? null;
    const index = data.pageParams.findIndex((parameter, pageIndex) =>
      (parameter ?? null) === continuation && pages[pageIndex] === result,
    );
    if (index < 0) return;

    // TanStack has already committed the matching authorized page. Keep its
    // complete payload and page order; re-setting it would falsely make an
    // invalidated query fresh or overwrite a newer fetch.
  }

  retainStaleResult(scope: ResultScope, error: unknown): void {
    if (scope.observerId !== undefined || scope.requestId !== undefined) {
      this.collections.reconcile(scope, undefined, error);
      return;
    }
    const query = this.currentQuery(scope);
    if (query === undefined || query.state.error !== error) return;
    if (!query.state.isInvalidated) {
      void this.queryClient.invalidateQueries({
        queryKey: query.queryKey,
        exact: true,
        refetchType: "none",
      });
    }
  }

  resynchronize(scope: LiveContext): void {
    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      accepted === null ||
      accepted.actorId !== scope.actorId ||
      accepted.sessionId !== scope.sessionId ||
      accepted.workspaceId !== scope.workspaceId
    ) {
      return;
    }

    for (const queryKey of selectActiveLiveQueryKeys(this.queryClient, scope)) {
      this.invalidateKey(queryKey);
    }
    this.refreshDiscovery(scope);
  }

  invalidate(cue: LiveInvalidationTransportPayload): void {
    this.invalidateMappedCue(cue, false);
  }

  handleCue(cue: LiveInvalidationTransportPayload): void {
    this.invalidate(cue);
  }

  invalidateCue(cue: LiveInvalidationTransportPayload): void {
    this.invalidate(cue);
  }

  invalidateForYou(cue: LiveInvalidationTransportPayload): void {
    this.invalidateMappedCue(cue, true);
  }

  refreshLiveScopes(scope: LiveContext): void {
    this.resynchronize(scope);
  }

  refreshAfterReconnect(scope: LiveContext): void {
    this.resynchronize(scope);
  }

  private currentQuery(scope: ResultScope) {
    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    if (accepted === null || accepted.actorId !== scope.actorId ||
        accepted.workspaceId !== scope.workspaceId ||
        (scope.sessionId !== undefined && accepted.sessionId !== scope.sessionId)) return undefined;
    const query = this.queryClient.getQueryCache().find({
      queryKey: scope.queryKey, exact: true, type: "active",
    });
    if (query === undefined || !matchesReadScope(scope, query.queryKey)) return undefined;
    // The key, not a late callback, supplies the originating session identity.
    return selectActiveLiveQueryKeys(this.queryClient, accepted).some((key) => key === query.queryKey)
      ? query : undefined;
  }

  private invalidateMappedCue(
    cue: LiveInvalidationTransportPayload,
    forYouOnly: boolean,
  ): void {
    if (!isUsableCue(cue) || this.deferCue(cue)) {
      return;
    }

    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    if (accepted === null || accepted.workspaceId !== cue.workspaceId) {
      return;
    }

    const context = { actorId: accepted.actorId, sessionId: accepted.sessionId, workspaceId: accepted.workspaceId };
    for (const queryKey of selectActiveCueQueryKeys(this.queryClient, context, cue, forYouOnly ? "forYou" : "all")) {
      this.invalidateKey(queryKey);
    }
    if (!forYouOnly && hasValidInvalidationScope(cue)) {
      const families: readonly LiveInvalidationResourceFamily[] = liveInvalidationResourceFamilies[cue.kind];
      if (families.includes("workspace-discovery")) this.refreshDiscovery(context);
    }
  }

  private invalidateKey(queryKey: readonly unknown[]): void {
    if (queryKey[2] === "account-choices" || queryKey[0] === "administration-product-directory" ||
        queryKey[0] === "administration-product-choices" || queryKey[0] === "administration-product-owners" ||
        queryKey[0] === "product-owner-candidates") {
      void invalidateAdministrationAccountChoices(this.queryClient, queryKey);
      return;
    }
    // A report's initial in-flight fetch otherwise survives invalidation and
    // can make a response from before the cue appear fresh.
    if (queryKey[0] === "delivery-report") {
      void this.queryClient.cancelQueries({ queryKey, exact: true });
    }
    void this.queryClient.invalidateQueries({ queryKey, exact: true });
  }
}
