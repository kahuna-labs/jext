import { MutationObserver } from "@tanstack/react-query";
import {
  ProductBacklogInterface,
  type ClientResult,
} from "../api/ProductBacklogInterface";
import type {
  InitiativeLaneOrderTransportResponse,
  ProductHierarchyTransportPage,
  ProductPlacementTransportRequest,
  ProductPlacementTransportResponse,
  WorkItemTransportProjection,
} from "../api/workSchemas";
import { productOrganizationActions } from "../api/productContracts";
import type { ProductHorizonBrowserCategory } from "../models/browserCategories";
import type { ProductPlacementQueueBrowserLedger } from "../state/operationCoordination";
import { QueryClient, productOrganizationQueryKeys } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type ProductScope = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
}>;

export type ProductMoveSubmission = Parameters<
  ProductBacklogInterface["move"]
>[0] &
  Readonly<{
    visibleTraversalIds: readonly string[];
  }>;

export type LaneOrderSubmission = Parameters<ProductBacklogInterface["orderInitiativeLane"]>[0];

export type MutationOutcome =
  | Readonly<{ status: "confirmed"; data: unknown }>
  | Readonly<{
      status: "rejected" | "failed" | "unavailable" | "uncertain" | "conflict";
      error?: unknown;
    }>;

export type ProductOrganizationOrigin =
  | Readonly<{ kind: "move"; input: ProductMoveSubmission }>
  | Readonly<{ kind: "lane"; input: LaneOrderSubmission }>;

type LoadedCell = Readonly<{
  objectType: "epic" | "story";
  parentId: string;
  horizon: ProductHorizonBrowserCategory;
  objectIds: readonly string[];
}>;

export type ProductMoveSnapshot = Readonly<{
  scope: ProductScope | null;
  pages: readonly ProductHierarchyTransportPage[];
  loadedCells: readonly LoadedCell[];
  provisionalComplete: boolean;
  initiativeOrder: readonly string[];
  ledger: ProductPlacementQueueBrowserLedger | null;
  lanePending: boolean;
  lastOutcome: MutationOutcome | null;
  refreshError: unknown | null;
}>;

type QueueEntry = {
  origin: ProductOrganizationOrigin;
  settled: MutationOutcome | null;
  resolve: () => void;
  reject: (reason: unknown) => void;
};

type OrganizationResult =
  | ClientResult<ProductPlacementTransportResponse>
  | ClientResult<InitiativeLaneOrderTransportResponse>;

function sameScope(left: ProductScope, right: ProductScope): boolean {
  return (
    left.actorId === right.actorId &&
    left.workspaceId === right.workspaceId &&
    left.productId === right.productId
  );
}

function sameHierarchySelection(
  left: ProductHierarchyTransportPage["selection"],
  right: ProductHierarchyTransportPage["selection"],
): boolean {
  return left.branchType === right.branchType && left.branchId === right.branchId &&
    left.pageSize === right.pageSize && left.filters.horizon === right.filters.horizon &&
    left.filters.search === right.filters.search;
}

function isHorizon(value: unknown): value is ProductHorizonBrowserCategory {
  return value === "now" || value === "next" || value === "later" || value === "done";
}

function isPlacementResponse(value: unknown): value is ProductPlacementTransportResponse {
  if (
    typeof value !== "object" || value === null || !("items" in value) ||
    !("groups" in value) || !("activityId" in value) ||
    typeof value.activityId !== "string" || value.activityId.length === 0 ||
    !("affectedObjectIds" in value) || !Array.isArray(value.affectedObjectIds) ||
    !value.affectedObjectIds.every((id: unknown) => typeof id === "string" && id.length > 0) ||
    !Array.isArray(value.groups) ||
    !value.groups.every((group: unknown) =>
      typeof group === "object" && group !== null &&
      "parentId" in group && typeof group.parentId === "string" &&
      "horizon" in group && isHorizon(group.horizon) &&
      "role" in group && (group.role === "source" || group.role === "destination" || group.role === "source_and_destination"),
    )
  ) {
    return false;
  }
  const items = value.items;
  return (
    Array.isArray(items) &&
    items.every(
      (item: unknown) =>
        typeof item === "object" &&
        item !== null &&
        "id" in item &&
        typeof item.id === "string" &&
        "parentId" in item &&
        typeof item.parentId === "string" &&
        "horizon" in item &&
        isHorizon(item.horizon) &&
        "rank" in item &&
        (item.rank === null || typeof item.rank === "string" ||
          (typeof item.rank === "number" && Number.isFinite(item.rank))) &&
        (!("defaultProjectId" in item) || item.defaultProjectId === null || typeof item.defaultProjectId === "string") &&
        "revision" in item &&
        typeof item.revision === "number" &&
        Number.isFinite(item.revision),
    )
  );
}

function isLaneResponse(value: unknown): value is InitiativeLaneOrderTransportResponse {
  if (
    typeof value !== "object" ||
    value === null ||
    !("direction" in value) ||
    (value.direction !== "up" && value.direction !== "down") ||
    !("initiatives" in value) ||
    !("activityId" in value) || typeof value.activityId !== "string" || value.activityId.length === 0 ||
    !("affectedObjectIds" in value) || !Array.isArray(value.affectedObjectIds) ||
    !value.affectedObjectIds.every((id: unknown) => typeof id === "string" && id.length > 0)
  ) {
    return false;
  }
  const initiatives = value.initiatives;
  return (
    Array.isArray(initiatives) &&
    initiatives.every(
      (item: unknown) =>
        typeof item === "object" &&
        item !== null &&
        "id" in item &&
        typeof item.id === "string" &&
        "revision" in item &&
        typeof item.revision === "number" &&
        Number.isFinite(item.revision),
    )
  );
}

function unique(values: readonly string[]): boolean {
  return new Set(values).size === values.length;
}

function outcomeError(outcome: Exclude<MutationOutcome, { status: "confirmed" }>): unknown {
  return outcome.error === undefined
    ? new Error(`Product organization ${outcome.status}`)
    : outcome.error;
}

function copyMove(input: ProductMoveSubmission): ProductMoveSubmission {
  return {
    ...input,
    sourceBranchIds: [...input.sourceBranchIds],
    visibleTraversalIds: [...input.visibleTraversalIds],
    command: {
      ...input.command,
      objectIds: [...input.command.objectIds],
      expectedRevisions: input.command.expectedRevisions.map((revision) => ({
        ...revision,
      })),
    },
  };
}

function copyLane(input: LaneOrderSubmission): LaneOrderSubmission {
  return {
    ...input,
    command: { ...input.command, expectedSibling: { ...input.command.expectedSibling } },
  };
}

export class ProductMoveMutation {
  private readonly observer: MutationObserver<
    OrganizationResult,
    unknown,
    ProductOrganizationOrigin,
    unknown
  >;

  private scope: ProductScope | null = null;
  private sessionId: string | null = null;
  private pages: readonly ProductHierarchyTransportPage[] = [];
  private initiativeOrder: readonly string[] = [];
  private queue: QueueEntry[] = [];
  private active: QueueEntry | null = null;
  private running = false;
  private stale = false;
  private lastOutcome: MutationOutcome | null = null;
  private refreshError: unknown | null = null;
  private readonly listeners = new Set<() => void>();

  private snapshot: ProductMoveSnapshot = {
    scope: null,
    pages: [],
    loadedCells: [],
    provisionalComplete: true,
    initiativeOrder: [],
    ledger: null,
    lanePending: false,
    lastOutcome: null,
    refreshError: null,
  };

  constructor(
    private readonly productBacklog = new ProductBacklogInterface(),
    private readonly queryClient = new QueryClient(),
  ) {
    this.observer = new MutationObserver<
      OrganizationResult,
      unknown,
      ProductOrganizationOrigin,
      unknown
    >(this.queryClient, {
      mutationFn: (origin) =>
        origin.kind === "move"
          ? this.productBacklog.move(origin.input)
          : this.productBacklog.orderInitiativeLane(origin.input),
      onSettled: (data, error) => this.onSettled(data, error),
    });
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): ProductMoveSnapshot => this.snapshot;

  /**
   * Bind accepted, authorized hierarchy pages before submitting commands.
   * This instance remains bound to one actor and Product.
   */
  bindHierarchy(scope: ProductScope, pages: readonly ProductHierarchyTransportPage[]): void {
    if (pages.length === 0) {
      throw new Error("An accepted hierarchy page is required");
    }
    if (this.scope !== null && !sameScope(this.scope, scope)) {
      throw new Error("Product organization instance belongs to another scope");
    }
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current === null || current.actorId !== scope.actorId || current.workspaceId !== scope.workspaceId ||
        (this.sessionId !== null && current.sessionId !== this.sessionId)) {
      throw new Error("Product organization session no longer matches the hierarchy");
    }
    if (this.active !== null || this.queue.length !== 0 || this.stale) {
      throw new Error("Cannot replace hierarchy during pending or stale organization");
    }
    if (pages.some((page) => page.actorId !== scope.actorId ||
      page.workspaceId !== scope.workspaceId || page.productId !== scope.productId)) {
      throw new Error("Hierarchy page does not match its Product scope");
    }
    const selection = pages[0].selection;
    if (pages.some((page) => !sameHierarchySelection(page.selection, selection))) {
      throw new Error("Hierarchy pages do not share the same selection");
    }
    this.scope = { ...scope };
    this.sessionId = current.sessionId;
    this.pages = pages.map((page) => ({
      ...page,
      items: [...page.items],
    }));
    this.initiativeOrder = this.readInitiativeOrder(this.pages);
    this.publish();
  }

  // 
  enqueueMove(input: ProductMoveSubmission): Promise<void> {
    const captured = copyMove(input);
    this.validateMove(captured);
    const pendingIds = new Set(
      this.pendingEntries()
        .filter((entry) => entry.origin.kind === "move")
        .flatMap((entry) =>
          entry.origin.kind === "move" ? entry.origin.input.command.objectIds : [],
        ),
    );
    if (captured.command.objectIds.some((id) => pendingIds.has(id))) {
      return Promise.reject(new Error("A selected object already has a pending move"));
    }
    return this.enqueue({ kind: "move", input: captured });
  }

  // 
  submit(input: ProductMoveSubmission): Promise<void> {
    return this.enqueueMove({
      ...input,
      command: { ...input.command, beforeObjectId: null,
        expectedRevisions: input.command.expectedRevisions.filter((entry) => entry.objectId !== input.command.beforeObjectId) },
    });
  }

  // 
  enqueueLaneOrder(input: LaneOrderSubmission): Promise<void> {
    const captured = copyLane(input);
    this.validateLane(captured);
    if (this.active !== null || this.queue.length !== 0) {
      return Promise.reject(new Error("Product organization is busy"));
    }
    return this.enqueue({ kind: "lane", input: captured });
  }

  settleMove(input: ProductMoveSubmission, outcome: MutationOutcome): void {
    this.settleOrigin({ kind: "move", input }, outcome);
  }

  settle(input: ProductMoveSubmission, outcome: MutationOutcome): void {
    this.settleMove(input, outcome);
  }

  settleLaneOrder(input: LaneOrderSubmission, outcome: MutationOutcome): void {
    this.settleOrigin({ kind: "lane", input }, outcome);
  }

  // 
  onSettled(data?: unknown, error?: unknown): void {
    const entry = this.active;
    if (entry === null || entry.settled !== null) {
      throw new Error("No matching Product organization command is pending");
    }

    let outcome: MutationOutcome;
    if (error !== undefined && error !== null) {
      outcome = { status: "uncertain", error };
    } else if (typeof data === "object" && data !== null && "status" in data) {
      if (data.status === "confirmed" && "data" in data) {
        outcome = { status: "confirmed", data: data.data };
      } else if (
        data.status === "rejected" ||
        data.status === "failed" ||
        data.status === "unavailable" ||
        data.status === "uncertain"
      ) {
        outcome = data.status === "rejected" && "error" in data && data.error === 409
          ? { status: "conflict", error: data.error }
          : "error" in data
            ? { status: data.status, error: data.error }
            : { status: data.status };
      } else {
        outcome = {
          status: "uncertain",
          error: new Error("Invalid Product organization outcome"),
        };
      }
    } else {
      outcome = {
        status: "uncertain",
        error: new Error("Missing Product organization outcome"),
      };
    }

    this.settleOrigin(entry.origin, outcome);
  }

  reconcileConfirmed(outcome: MutationOutcome, origin: ProductOrganizationOrigin): void {
    if (outcome.status !== "confirmed") {
      throw new Error("A confirmed outcome is required");
    }
    this.requireActiveOrigin(origin);

    let affectedObjectIds: readonly string[];
    if (origin.kind === "move") {
      if (
        !isPlacementResponse(outcome.data) ||
        !this.matchesPlacement(origin.input, outcome.data)
      ) {
        this.reconcileFailure(
          { status: "uncertain", error: new Error("Move receipt does not match its origin") },
          origin,
        );
        return;
      }
      const response = outcome.data;
      affectedObjectIds = response.affectedObjectIds;
      const changes = new Map(response.items.map((item) => [item.id, item]));
      this.pages = this.pages.map((page) => ({
        ...page,
        items: page.items.map((item) => {
          const change = changes.get(item.id);
          return change === undefined
            ? item
            : {
                ...item,
                parentId: change.parentId,
                horizon: change.horizon,
                rank: change.rank,
                revision: change.revision,
                ...(change.defaultProjectId === undefined
                  ? {}
                  : { defaultProjectId: change.defaultProjectId }),
              };
        }),
      }));
      this.advanceRevisions(response.items);
    } else {
      if (!isLaneResponse(outcome.data) || !this.matchesLane(origin.input, outcome.data)) {
        this.reconcileFailure(
          { status: "uncertain", error: new Error("Lane receipt does not match its origin") },
          origin,
        );
        return;
      }
      const response = outcome.data;
      affectedObjectIds = response.affectedObjectIds;
      const revisions = new Map(response.initiatives.map((item) => [item.id, item.revision]));
      this.pages = this.pages.map((page) => ({
        ...page,
        items: page.items.map((item) => {
          const revision = revisions.get(item.id);
          return revision === undefined ? item : { ...item, revision };
        }),
      }));
      const returnedIds = response.initiatives.map((item) => item.id);
      if (returnedIds.every((id) => this.initiativeOrder.includes(id))) {
        const affected = new Set(returnedIds);
        let index = 0;
        this.initiativeOrder = this.initiativeOrder.map((id) => {
          if (!affected.has(id)) {
            return id;
          }
          const replacement = returnedIds[index];
          index += 1;
          if (replacement === undefined) {
            throw new Error("Invalid Initiative order response");
          }
          return replacement;
        });
      }
      this.advanceRevisions(response.initiatives);
    }

    const entry = this.requireActiveOrigin(origin);
    entry.settled = outcome;
    this.lastOutcome = outcome;
    // The response does not establish authoritative card order.
    this.stale = true;
    this.publish();
    if (this.sessionId !== null) {
      const input = origin.input;
      const scopes = productOrganizationQueryKeys(this.queryClient, {
        actorId: input.actorId, sessionId: this.sessionId, workspaceId: input.workspaceId,
        productId: input.productId,
        sourceBranchIds: origin.kind === "move" ? origin.input.sourceBranchIds : [input.productId],
        destinationBranchId: origin.kind === "move" ? origin.input.destinationBranchId : input.productId,
        affectedObjectIds,
      });
      for (const queryKey of [...scopes.hierarchyQueryKeys, ...scopes.activityQueryKeys]) {
        void this.queryClient.invalidateQueries({ queryKey, exact: true });
      }
    }
  }

  reconcileFailure(outcome: MutationOutcome, origin: ProductOrganizationOrigin): void {
    if (outcome.status === "confirmed") {
      throw new Error("A failure outcome is required");
    }
    const entry = this.requireActiveOrigin(origin);
    entry.settled = outcome;
    this.lastOutcome = outcome;
    this.stale = true;
    this.publish();
  }

  // 
  async reloadView(): Promise<void> {
    if (this.active !== null || this.queue.length !== 0) {
      throw new Error("Cannot reload while Product organization is pending");
    }
    await this.refreshHierarchy();
  }

  private enqueue(origin: ProductOrganizationOrigin): Promise<void> {
    return new Promise<void>((resolve, reject) => {
      this.queue.push({ origin, settled: null, resolve, reject });
      this.publish();
      void this.drain();
    });
  }

  private async drain(): Promise<void> {
    if (this.running) {
      return;
    }
    this.running = true;
    try {
      while (this.queue.length > 0 && !this.stale) {
        const entry = this.queue.shift();
        if (entry === undefined) {
          throw new Error("Missing queued Product organization command");
        }

        try {
          if (entry.origin.kind === "move") {
            this.validateMove(entry.origin.input);
          } else {
            this.validateLane(entry.origin.input);
          }
        } catch (error) {
          entry.reject(error);
          this.publish();
          continue;
        }

        this.active = entry;
        this.publish();
        let dispatchError: unknown;
        try {
          await this.observer.mutate(entry.origin);
        } catch (error) {
          dispatchError = error;
        }

        const outcome = entry.settled;
        this.active = null;
        if (outcome === null) {
          this.stale = true;
          const error = new Error("Product organization settled without an outcome");
          this.lastOutcome = { status: "uncertain", error };
          entry.reject(dispatchError === undefined ? error : dispatchError);
          this.rejectQueued(error);
          this.publish();
          break;
        }

        if (outcome.status !== "uncertain") {
          try {
            await this.refreshHierarchy();
          } catch (error) {
            // The confirmed command and the failed refresh remain distinct.
            this.refreshError = error;
            this.stale = true;
            this.publish();
          }
        }

        if (outcome.status === "confirmed") {
          entry.resolve();
        } else {
          entry.reject(
            dispatchError === undefined ? outcomeError(outcome) : dispatchError,
          );
        }

        if (this.stale) {
          this.rejectQueued(new Error("Product editing is paused until hierarchy reload"));
        }
        this.publish();
      }
    } finally {
      this.running = false;
    }
  }

  private settleOrigin(origin: ProductOrganizationOrigin, outcome: MutationOutcome): void {
    this.requireActiveOrigin(origin);
    if (outcome.status === "confirmed") {
      this.reconcileConfirmed(outcome, origin);
    } else {
      this.reconcileFailure(outcome, origin);
    }
  }

  private requireActiveOrigin(origin: ProductOrganizationOrigin): QueueEntry {
    const entry = this.active;
    if (
      entry === null ||
      entry.settled !== null ||
      entry.origin.kind !== origin.kind ||
      entry.origin.input !== origin.input
    ) {
      throw new Error("Product organization outcome has no matching origin");
    }
    return entry;
  }

  private requireScope(scope: ProductScope): ProductScope {
    const accepted = this.scope;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (accepted === null || !sameScope(accepted, scope)) {
      throw new Error("Product hierarchy does not match the command scope");
    }
    if (current === null || current.actorId !== scope.actorId || current.workspaceId !== scope.workspaceId ||
        current.sessionId !== this.sessionId) {
      throw new Error("Product organization session is no longer current");
    }
    if (this.stale) {
      throw new Error("Product hierarchy is stale");
    }
    return accepted;
  }

  private findItem(id: string): WorkItemTransportProjection {
    const matches = this.pages.flatMap((page) =>
      page.items.filter((item) => item.id === id),
    );
    if (matches.length !== 1) {
      throw new Error(`The current hierarchy does not uniquely contain ${id}`);
    }
    const item = matches[0];
    if (item === undefined) {
      throw new Error(`The current hierarchy does not contain ${id}`);
    }
    return item;
  }

  private requireDecision(
    scope: ProductScope,
    item: WorkItemTransportProjection,
    action: string,
    field: string | null = null,
  ): void {
    const allowed = item.controls.some(
      (control) =>
        control.actorId === scope.actorId &&
        control.workspaceId === scope.workspaceId &&
        control.resourceId === item.id &&
        control.action === action &&
        control.resourceRevision === item.revision &&
        control.field === field && control.relationship === null &&
        control.decision === "allowed",
    );
    if (!allowed) {
      throw new Error(`Current ${action} decision is not available for ${item.id}`);
    }
  }

  private validateMove(input: ProductMoveSubmission): void {
    const scope = this.requireScope(input);
    const command = input.command;
    if (
      command.objectIds.length === 0 ||
      !unique(command.objectIds) ||
      !unique(input.visibleTraversalIds) ||
      !unique(command.expectedRevisions.map((revision) => revision.objectId)) ||
      command.expectedRevisions.length !== command.objectIds.length + 1 + (command.beforeObjectId === null ? 0 : 1) ||
      !isHorizon(command.horizon)
    ) {
      throw new Error("Invalid Product move");
    }
    const selected = new Set(command.objectIds);
    const traversal = input.visibleTraversalIds.filter((id) => selected.has(id));
    if (
      traversal.length !== command.objectIds.length ||
      traversal.some((id, index) => id !== command.objectIds[index])
    ) {
      throw new Error("Moved objects do not follow the displayed traversal order");
    }

    const firstId = command.objectIds[0];
    if (firstId === undefined) {
      throw new Error("A move requires an object");
    }
    const first = this.findItem(firstId);
    if (first.objectType !== "epic" && first.objectType !== "story") {
      throw new Error("Only Epics and Stories can be moved");
    }
    const objectType = first.objectType;
    const destination = this.findItem(command.destinationParentId);
    if (
      (objectType === "epic" && destination.objectType !== "initiative") ||
      (objectType === "story" && destination.objectType !== "epic")
    ) {
      throw new Error("The destination is not a valid parent");
    }

    this.requireDecision(scope, destination, productOrganizationActions.moveDestination);
    if (command.expectedRevisions.find((entry) => entry.objectId === destination.id)?.revision !== destination.revision) {
      throw new Error("The destination revision is stale");
    }
    for (const id of command.objectIds) {
      const item = this.findItem(id);
      const expected = command.expectedRevisions.find((revision) => revision.objectId === id);
      if (
        item.objectType !== objectType ||
        item.parentId === undefined ||
        item.horizon === undefined ||
        expected === undefined ||
        expected.revision !== item.revision
      ) {
        throw new Error(`Move source ${id} is stale or ineligible`);
      }
      this.requireDecision(scope, item, productOrganizationActions.moveSource);
      if (item.horizon !== command.horizon) this.requireDecision(scope, item, productOrganizationActions.moveSource, "horizon");
      if (item.parentId !== command.destinationParentId) this.requireDecision(scope, item, productOrganizationActions.moveSource,
        item.objectType === "epic" ? "initiativeId" : "epicId");
    }

    if (command.beforeObjectId !== null) {
      if (selected.has(command.beforeObjectId)) {
        throw new Error("An insertion target cannot be a moved object");
      }
      const before = this.findItem(command.beforeObjectId);
      if (
        before.objectType !== objectType ||
        before.parentId !== command.destinationParentId ||
        before.horizon !== command.horizon ||
        command.expectedRevisions.find((entry) => entry.objectId === before.id)?.revision !== before.revision
      ) {
        throw new Error("Insertion target is outside the destination cell");
      }
    }
  }

  private validateLane(input: LaneOrderSubmission): void {
    const scope = this.requireScope(input);
    const initiative = this.findItem(input.initiativeId);
    if (
      initiative.objectType !== "initiative" ||
      initiative.revision !== input.command.revision
    ) {
      throw new Error("Initiative order is stale");
    }
    this.requireDecision(scope, initiative, productOrganizationActions.rankInitiative);
    this.requireDecision(scope, initiative, productOrganizationActions.rankInitiative, "rank");
    const index = this.initiativeOrder.indexOf(initiative.id);
    const siblingIndex = input.command.direction === "up" ? index - 1 : index + 1;
    const siblingId = this.initiativeOrder[siblingIndex];
    if (index < 0 || siblingId === undefined) {
      throw new Error("There is no eligible Initiative sibling in that direction");
    }
    const sibling = this.findItem(siblingId);
    if (
      sibling.objectType !== "initiative" ||
      sibling.id !== input.command.expectedSibling.objectId ||
      sibling.revision !== input.command.expectedSibling.revision
    ) {
      throw new Error("The Initiative sibling is invalid");
    }
    this.requireDecision(scope, sibling, productOrganizationActions.rankInitiative);
    this.requireDecision(scope, sibling, productOrganizationActions.rankInitiative, "rank");
  }

  private matchesPlacement(
    input: ProductMoveSubmission,
    response: ProductPlacementTransportResponse,
  ): boolean {
    const ids = response.items.map((item) => item.id);
    const destination = response.groups.some(
      (group) => group.parentId === input.command.destinationParentId &&
        group.horizon === input.command.horizon &&
        (group.role === "destination" || group.role === "source_and_destination"),
    );
    return (
      unique(ids) &&
      unique(response.affectedObjectIds) &&
      response.affectedObjectIds.length === ids.length &&
      response.affectedObjectIds.every((id) => ids.includes(id)) &&
      destination &&
      input.command.objectIds.every((id) => {
        const item = response.items.find((candidate) => candidate.id === id);
        const source = this.pages.flatMap((page) => page.items).find((candidate) => candidate.id === id);
        return (
          item !== undefined &&
          item.parentId === input.command.destinationParentId &&
          item.horizon === input.command.horizon &&
          source !== undefined &&
          response.groups.some((group) =>
            group.parentId === source.parentId && group.horizon === source.horizon &&
            (group.role === "source" || group.role === "source_and_destination"),
          )
        );
      })
    );
  }

  private matchesLane(
    input: LaneOrderSubmission,
    response: InitiativeLaneOrderTransportResponse,
  ): boolean {
    const ids = response.initiatives.map((item) => item.id);
    return (
      response.direction === input.command.direction &&
      unique(ids) &&
      ids.includes(input.initiativeId) &&
      unique(response.affectedObjectIds) &&
      response.affectedObjectIds.includes(input.initiativeId) &&
      response.affectedObjectIds.includes(input.command.expectedSibling.objectId) &&
      response.affectedObjectIds.every((id) => ids.includes(id))
    );
  }

  private advanceRevisions(changes: readonly Readonly<{ id: string; revision: number }>[]): void {
    const revisions = new Map(changes.map((change) => [change.id, change.revision]));
    for (const entry of this.queue) {
      if (entry.origin.kind === "move") {
        const input = entry.origin.input;
        const expectedRevisions = input.command.expectedRevisions.map((expected) => {
          const revision = revisions.get(expected.objectId);
          return revision === undefined ? expected : { ...expected, revision };
        });
        entry.origin = {
          kind: "move",
          input: {
            ...input,
            command: { ...input.command, expectedRevisions },
          },
        };
      } else {
        const input = entry.origin.input;
        const revision = revisions.get(input.initiativeId);
        const siblingRevision = revisions.get(input.command.expectedSibling.objectId);
        if (revision !== undefined || siblingRevision !== undefined) {
          entry.origin = {
            kind: "lane",
            input: {
              ...input,
              command: {
                ...input.command,
                revision: revision ?? input.command.revision,
                expectedSibling: {
                  ...input.command.expectedSibling,
                  revision: siblingRevision ?? input.command.expectedSibling.revision,
                },
              },
            },
          };
        }
      }
    }
  }

  private async refreshHierarchy(): Promise<void> {
    const scope = this.scope;
    if (scope === null || this.pages.length === 0) {
      throw new Error("No accepted Product hierarchy is available to reload");
    }

    const refreshed: ProductHierarchyTransportPage[] = [];
    const originIsCurrent = () => {
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      return current !== null && current.actorId === scope.actorId && current.workspaceId === scope.workspaceId &&
        current.sessionId === this.sessionId;
    };
    const selection = this.pages[0].selection;
    const filters = {
      ...(selection.filters.horizon === undefined ? {} : { horizon: selection.filters.horizon }),
      ...(selection.filters.search === undefined ? {} : { search: selection.filters.search }),
    };
    const request = {
      ...scope,
      ...(selection.branchType === null ? {} : { branchType: selection.branchType }),
      ...(selection.branchId === null ? {} : { branchId: selection.branchId }),
      filters,
      pageSize: selection.pageSize,
    };
    let continuation: string | null = null;
    try {
      for (let index = 0; index < this.pages.length; index += 1) {
        if (!originIsCurrent()) throw new Error("Product hierarchy origin is no longer current");
        const result: ClientResult<ProductHierarchyTransportPage> =
          continuation === null
            ? await this.productBacklog.readHierarchy(request)
            : await this.productBacklog.readHierarchy({ ...request, continuation });
        if (!originIsCurrent()) throw new Error("Product hierarchy origin is no longer current");
        if (result.status !== "confirmed") {
          throw outcomeError(result);
        }
        const page: ProductHierarchyTransportPage = result.data;
        refreshed.push(page);
        continuation = page.continuation;
        if (continuation === null) {
          break;
        }
      }
    } catch (error) {
      this.stale = true;
      this.refreshError = error;
      this.publish();
      throw error;
    }

    this.pages = refreshed;
    this.initiativeOrder = this.readInitiativeOrder(refreshed);
    this.stale = false;
    this.refreshError = null;
    this.publish();
  }

  private readInitiativeOrder(pages: readonly ProductHierarchyTransportPage[]): readonly string[] {
    return pages.flatMap((page) =>
      page.items.filter((item) => item.objectType === "initiative").map((item) => item.id),
    );
  }

  private pendingEntries(): readonly QueueEntry[] {
    return this.active === null || this.active.settled !== null
      ? this.queue
      : [this.active, ...this.queue];
  }

  private rejectQueued(error: unknown): void {
    const queued = this.queue;
    this.queue = [];
    for (const entry of queued) {
      entry.reject(error);
    }
  }

  private projectCells(
    moves: readonly ProductPlacementTransportRequest[],
  ): Readonly<{ cells: readonly LoadedCell[]; complete: boolean }> {
    const cells: Array<{
      objectType: "epic" | "story";
      parentId: string;
      horizon: ProductHorizonBrowserCategory;
      objectIds: string[];
    }> = [];

    for (const page of this.pages) {
      for (const item of page.items) {
        if (
          (item.objectType !== "epic" && item.objectType !== "story") ||
          item.parentId === undefined ||
          item.horizon === undefined
        ) {
          continue;
        }
        let cell = cells.find(
          (candidate) =>
            candidate.objectType === item.objectType &&
            candidate.parentId === item.parentId &&
            candidate.horizon === item.horizon,
        );
        if (cell === undefined) {
          cell = {
            objectType: item.objectType,
            parentId: item.parentId,
            horizon: item.horizon,
            objectIds: [],
          };
          cells.push(cell);
        }
        cell.objectIds.push(item.id);
      }
    }

    let complete = true;
    for (const move of moves) {
      const sourceCells = move.objectIds.map((id) =>
        cells.find((cell) => cell.objectIds.includes(id)),
      );
      const first = sourceCells[0];
      if (
        first === undefined ||
        sourceCells.some((cell) => cell === undefined || cell.objectType !== first.objectType)
      ) {
        complete = false;
        continue;
      }
      let destination = cells.find(
        (cell) =>
          cell.objectType === first.objectType &&
          cell.parentId === move.destinationParentId &&
          cell.horizon === move.horizon,
      );
      if (destination === undefined) {
        destination = {
          objectType: first.objectType,
          parentId: move.destinationParentId,
          horizon: move.horizon,
          objectIds: [],
        };
        cells.push(destination);
      }
      const insertion =
        move.beforeObjectId === null
          ? destination.objectIds.length
          : destination.objectIds.indexOf(move.beforeObjectId);
      if (insertion < 0) {
        complete = false;
        continue;
      }
      const moved = new Set(move.objectIds);
      for (const cell of cells) {
        cell.objectIds = cell.objectIds.filter((id) => !moved.has(id));
      }
      const position =
        move.beforeObjectId === null
          ? destination.objectIds.length
          : destination.objectIds.indexOf(move.beforeObjectId);
      destination.objectIds.splice(position, 0, ...move.objectIds);
    }

    return { cells, complete };
  }

  private publish(): void {
    const pending = this.pendingEntries();
    const moves = pending.flatMap((entry) =>
      entry.origin.kind === "move" ? [entry.origin.input.command] : [],
    );
    const projection = this.projectCells(moves);
    const scope = this.scope;
    this.snapshot = {
      scope,
      pages: this.pages,
      loadedCells: projection.cells,
      provisionalComplete: projection.complete,
      initiativeOrder: this.initiativeOrder,
      ledger:
        scope === null
          ? null
          : {
              workspaceId: scope.workspaceId,
              productId: scope.productId,
              pendingMoves: moves,
              editingPausedForStaleView: this.stale,
            },
      lanePending: pending.some((entry) => entry.origin.kind === "lane"),
      lastOutcome: this.lastOutcome,
      refreshError: this.refreshError,
    };
    for (const listener of this.listeners) {
      listener();
    }
  }
}
