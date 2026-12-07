import { QueryObserver } from "@tanstack/react-query";
import type { UseQueryResult } from "@tanstack/react-query";
import {
  DeliveryReportingInterface,
  type ReportDispatchOrigin,
  validateReportSelection,
} from "../api/DeliveryReportingInterface";
import type { ContributorSelection, DeliveryReportTransportResponse } from "../api/reportingSchemas";
import type { BrowserJsonValue } from "../models/browserCategories";
import type {
  AcceptedDeliveryReportSelectionBrowserValue,
  AcceptedWorkspaceDeliveryContextBrowserProjection,
} from "../models/browserProjections";
import { DeliveryReportQueryKeys, type QueryClient } from "./QueryClient";
import { confirmedProtectedRead, ProtectedReadQuery } from "./ProtectedReadQuery";
import type { ClientResult } from "../api/ApiResponseOutcomeInterpreter";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type ReportSelection = AcceptedDeliveryReportSelectionBrowserValue &
  Readonly<{
    metric?: string;
    inspection?: ContributorSelection;
  }>;

type ReportContext = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

type ResultOrigin = Readonly<{
  selectionKey: string;
  generation: number;
  requestNumber: number;
}>;

/** A suppressed automatic dispatch is neither a report nor an access failure. */
export class ReportReadSuppressedError extends Error {
  constructor() {
    super("The equivalent automatic report read is already pending");
    this.name = "ReportReadSuppressedError";
  }
}

function confirmedReport(outcome: ClientResult<DeliveryReportTransportResponse>): DeliveryReportTransportResponse {
  if (outcome.kind !== "confirmed") throw new Error("Report read could not be confirmed", { cause: outcome });
  return outcome.value;
}

function snapshotSelection(
  selection: AcceptedDeliveryReportSelectionBrowserValue,
): AcceptedDeliveryReportSelectionBrowserValue {
  return structuredClone({
    actorId: selection.actorId,
    workspaceId: selection.workspaceId,
    projectId: selection.projectId,
    teamId: selection.teamId,
    fieldFilters: selection.fieldFilters,
    dateRange: selection.dateRange,
    sprintIds: selection.sprintIds,
    comparisonSprintIds: selection.comparisonSprintIds,
    cutoff: selection.cutoff,
  });
}

function selectionKey(
  selection: AcceptedDeliveryReportSelectionBrowserValue,
): string {
  return canonicalKey(selection);
}

function canonicalKey(value: unknown): string {
  const serialized = JSON.stringify(value, (_key, value: unknown) => {
    if (value !== null && typeof value === "object" && !Array.isArray(value)) {
      const sorted: Record<string, unknown> = {};
      for (const key of Object.keys(value).sort()) {
        sorted[key] = (value as Record<string, unknown>)[key];
      }
      return sorted;
    }
    return value;
  });

  if (serialized === undefined) {
    throw new TypeError("Report selection cannot be serialized");
  }
  return serialized;
}

export class DeliveryReportQuery {
  private readonly context: ReportContext | undefined;
  private readonly reporting: DeliveryReportingInterface;
  private readonly origins = new WeakMap<
    DeliveryReportTransportResponse,
    ResultOrigin
  >();
  private readonly contributorOrigins = new WeakMap<DeliveryReportTransportResponse, Readonly<{
    selectionKey: string;
    generation: number;
    requestNumber: number;
    contributor: ContributorSelection;
  }>>();

  private currentSelection: AcceptedDeliveryReportSelectionBrowserValue | null =
    null;
  private currentSelectionKey: string | null = null;
  private currentMetric: string | undefined;
  private generation = 0;
  private latestRequestNumber = 0;
  private latestContributorRequest = 0;
  private automaticCycle = 0;
  private unsubscribe: (() => void) | undefined;

  constructor(
    private readonly queryClient?: QueryClient,
    context?: ReportContext,
    reporting: DeliveryReportingInterface = new DeliveryReportingInterface(),
  ) {
    this.context = context === undefined ? undefined : structuredClone(context);
    this.reporting = reporting;
  }

  async request(
    selection: ReportSelection,
    dispatch: ReportDispatchOrigin = { kind: "explicit" },
  ): Promise<DeliveryReportTransportResponse> {
    const scope = snapshotSelection(selection);
    validateReportSelection(scope);
    const context = this.requireContext(scope);
    if (selection.inspection !== undefined) {
      if (selection.metric !== undefined && selection.metric !== selection.inspection.metric) {
        throw new Error("Report inspection does not match the selected metric");
      }
      if (selectionKey(scope) !== this.currentSelectionKey) {
        throw new Error("Report selection is obsolete");
      }
      this.currentMetric = selection.metric ?? selection.inspection.metric;
      return this.requestContributor(scope, selection.inspection);
    }

    this.acceptScope(scope);
    if (selection.metric !== undefined) this.currentMetric = selection.metric;

    const originKey = selectionKey(scope);
    const generation = this.generation;
    const protectedRead = new ProtectedReadQuery(this.requireQueryClient());
    const readScope = { ...context, queryKey: this.queryKey(scope) };
    let pending: ReturnType<DeliveryReportingInterface["readReport"]>;
    try {
      pending = this.reporting.readReport({ sessionId: context.sessionId, selection: scope }, undefined, dispatch);
    } catch (error) {
      protectedRead.subscribe(readScope, null, error);
      throw error;
    }
    if ("kind" in pending) throw new ReportReadSuppressedError();

    const requestNumber = ++this.latestRequestNumber;
    this.invalidateContributor();
    let result: DeliveryReportTransportResponse;
    try {
      result = confirmedReport(await pending);
      if (selectionKey(result.selection) !== originKey || result.contributorSelection !== null) {
        throw new Error("Report response does not match its request");
      }
    } catch (error) {
      if (generation === this.generation && originKey === this.currentSelectionKey && requestNumber === this.latestRequestNumber) {
        protectedRead.subscribe(readScope, null, error);
      }
      throw error;
    }

    if (
      generation !== this.generation ||
      originKey !== this.currentSelectionKey ||
      requestNumber !== this.latestRequestNumber
    ) {
      throw new Error("Report response belongs to an obsolete request");
    }

    const settlement = protectedRead.subscribe(readScope, confirmedProtectedRead(readScope, result.exportDecision === null ? [] : [result.exportDecision.access], result.currentRevisionBasis?.revisions ?? null));
    if (settlement !== "accepted") {
      throw new Error("The report read is no longer available");
    }

    this.origins.set(result, {
      selectionKey: originKey,
      generation,
      requestNumber,
    });
    return result;
  }

  /** Contributor reads stay separate from the shared report cache. */
  async requestContributor(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
    contributor: ContributorSelection,
  ): Promise<DeliveryReportTransportResponse> {
    const scope = snapshotSelection(selection);
    const constraint = structuredClone(contributor);
    validateReportSelection(scope);
    const context = this.requireContext(scope);
    const key = selectionKey(scope);
    if (key !== this.currentSelectionKey) throw new Error("Report selection is obsolete");
    this.currentMetric = constraint.metric;
    const generation = this.generation;
    const requestNumber = ++this.latestContributorRequest;
    const pending = this.reporting.readReport({ sessionId: context.sessionId, selection: scope }, constraint, { kind: "explicit" });
    const result = confirmedReport(await pending);
    if (generation !== this.generation || key !== this.currentSelectionKey ||
        requestNumber !== this.latestContributorRequest ||
        selectionKey(result.selection) !== key ||
        canonicalKey(result.contributorSelection) !== canonicalKey(constraint)) {
      throw new Error("Report contributor response is obsolete");
    }
    const settlement = new ProtectedReadQuery(this.requireQueryClient()).subscribe(
      { ...context, queryKey: this.queryKey(scope) },
      confirmedProtectedRead({ ...context, queryKey: this.queryKey(scope) }, result.exportDecision === null ? [] : [result.exportDecision.access], result.exportDecision?.revisionBasis ?? null),
    );
    if (settlement !== "accepted") throw new Error("Report contributors are no longer available");
    this.contributorOrigins.set(result, { selectionKey: key, generation, requestNumber, contributor: constraint });
    return result;
  }

  invalidateContributor(): void {
    this.latestContributorRequest += 1;
  }

  hasMatchingOrigin(selection: AcceptedDeliveryReportSelectionBrowserValue, result: DeliveryReportTransportResponse): boolean {
    const key = selectionKey(snapshotSelection(selection));
    const origin = this.origins.get(result);
    return this.hasCurrentContext() && origin !== undefined && key === this.currentSelectionKey && origin.selectionKey === key &&
      origin.generation === this.generation && selectionKey(result.selection) === key &&
      result.contributorSelection === null;
  }

  isCurrentResult(selection: AcceptedDeliveryReportSelectionBrowserValue, result: DeliveryReportTransportResponse): boolean {
    return this.hasMatchingOrigin(selection, result) && this.origins.get(result)?.requestNumber === this.latestRequestNumber;
  }

  applyResult(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
    result: DeliveryReportTransportResponse,
  ): void {
    const scope = snapshotSelection(selection);
    const key = selectionKey(scope);
    if (!this.hasCurrentContext() || key !== this.currentSelectionKey || selectionKey(result.selection) !== key ||
        result.contributorSelection !== null) {
      return;
    }

    const origin = this.origins.get(result);
    if (origin === undefined) return;
    if (
      origin.selectionKey !== key ||
      origin.generation !== this.generation ||
      origin.requestNumber !== this.latestRequestNumber
    ) {
      return;
    }

    const client = this.requireQueryClient();
    const queryKey = this.queryKey(scope);
    if (client.getQueryData<DeliveryReportTransportResponse>(queryKey) !== result) {
      client.setQueryData<DeliveryReportTransportResponse>(queryKey, result);
    }
  }

  apply(selection: ReportSelection, result: DeliveryReportTransportResponse): boolean {
    const scope = snapshotSelection(selection);
    if (selectionKey(scope) !== this.currentSelectionKey) {
      return false;
    }
    if (
      selection.metric !== undefined &&
      selection.metric !== this.currentMetric
    ) {
      return false;
    }
    if (selection.inspection !== undefined) {
      return this.matchesContributor(scope, selection.inspection, result);
    }
    this.applyResult(scope, result);
    return this.isCurrentResult(scope, result);
  }

  private matchesContributor(scope: AcceptedDeliveryReportSelectionBrowserValue, contributor: ContributorSelection, result: DeliveryReportTransportResponse): boolean {
    const origin = this.contributorOrigins.get(result);
    const key = selectionKey(scope);
    return this.hasCurrentContext() && origin !== undefined && origin.selectionKey === key && key === this.currentSelectionKey &&
      origin.generation === this.generation && origin.requestNumber === this.latestContributorRequest &&
      this.currentMetric === contributor.metric &&
      canonicalKey(origin.contributor) === canonicalKey(contributor) &&
      canonicalKey(result.contributorSelection) === canonicalKey(contributor) && selectionKey(result.selection) === key;
  }

  // 
  subscribe(selection: AcceptedDeliveryReportSelectionBrowserValue): void {
    const scope = snapshotSelection(selection);
    validateReportSelection(scope);
    this.requireContext(scope);
    const client = this.requireQueryClient();
    const changed = this.acceptScope(scope);

    if (!changed && this.unsubscribe !== undefined) {
      return;
    }

    const generation = this.generation;
    const key = selectionKey(scope);
    const observer = new QueryObserver<DeliveryReportTransportResponse, Error>(
      client,
      {
        queryKey: this.queryKey(scope),
        queryFn: () => {
          if (
            generation !== this.generation ||
            key !== this.currentSelectionKey
          ) {
            throw new Error("Report query belongs to an obsolete selection");
          }
          return this.request(scope, {
            kind: "automatic",
            contextId: JSON.stringify([scope.actorId, this.requireContext(scope).sessionId, scope.workspaceId]),
            requestIdentity: JSON.stringify(["delivery-report", key, generation, ++this.automaticCycle]),
          });
        },
        retry: false,
        structuralSharing: false,
      },
    );

    this.unsubscribe = observer.subscribe((result) => {
      this.reconcile(scope, result);
    });
  }

  // 
  reconcile(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
    result: UseQueryResult<DeliveryReportTransportResponse, Error>,
  ): void {
    const scope = snapshotSelection(selection);
    if (selectionKey(scope) !== this.currentSelectionKey) {
      return;
    }

    if (result.isError || result.data === undefined) {
      return;
    }

    const client = this.requireQueryClient();
    if (
      client.getQueryData<DeliveryReportTransportResponse>(this.queryKey(scope)) ===
      result.data
    ) {
      return;
    }
    this.applyResult(scope, result.data);
  }

  reconcileReport(
    origin: Readonly<{
      selection: AcceptedDeliveryReportSelectionBrowserValue;
      contributor: ContributorSelection | null;
    }>,
    response: DeliveryReportTransportResponse,
  ): boolean {
    const scope = snapshotSelection(origin.selection);
    if (selectionKey(scope) !== this.currentSelectionKey) {
      return false;
    }
    if (origin.contributor !== null) {
      return this.matchesContributor(scope, origin.contributor, response);
    }
    this.applyResult(scope, response);
    return this.isCurrentResult(scope, response);
  }

  invalidateDecisions(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
    affectedScope: Readonly<Record<string, BrowserJsonValue>>,
  ): void {
    if (!this.hasCurrentContext() || selectionKey(snapshotSelection(selection)) !== this.currentSelectionKey) {
      return;
    }

    const context = this.requireContext(selection);
    const client = this.requireQueryClient();
    if (DeliveryReportQueryKeys.decisions(context.sessionId, selection, affectedScope).length === 0) return;

    // A pending response predating this authority change cannot restore an old
    // action decision. The readable report stays cached while it is rechecked.
    this.latestRequestNumber += 1;
    this.invalidateContributor();
    void client.cancelQueries({ queryKey: this.queryKey(selection), exact: true });
    new ProtectedReadQuery(client, context).invalidateReportDecisions(selection, affectedScope);
  }

  dispose(): void {
    this.detachObserver();
    this.currentSelection = null;
    this.currentSelectionKey = null;
    this.currentMetric = undefined;
    this.latestContributorRequest += 1;
    this.generation += 1;
  }

  private acceptScope(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
  ): boolean {
    const key = selectionKey(selection);
    if (key === this.currentSelectionKey) {
      return false;
    }

    this.detachObserver();
    this.currentSelection = selection;
    this.currentSelectionKey = key;
    this.currentMetric = undefined;
    this.latestContributorRequest += 1;
    this.generation += 1;

    return true;
  }

  private detachObserver(): void {
    if (this.unsubscribe !== undefined) {
      this.unsubscribe();
      this.unsubscribe = undefined;
    }
  }

  private requireContext(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
  ): ReportContext {
    const context = this.context;
    if (context === undefined) {
      throw new Error("Confirmed report session context is unavailable");
    }
    if (
      context.actorId !== selection.actorId ||
      context.workspaceId !== selection.workspaceId
    ) {
      throw new Error("Report selection does not match the confirmed context");
    }
    return context;
  }

  private hasCurrentContext(): boolean {
    const context = this.context;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    return context !== undefined && current !== null &&
      current.actorId === context.actorId && current.sessionId === context.sessionId &&
      current.workspaceId === context.workspaceId;
  }

  private requireQueryClient(): QueryClient {
    const client = this.queryClient;
    if (client === undefined) {
      throw new Error("Shared report query client is unavailable");
    }
    return client;
  }

  private queryKey(
    selection: AcceptedDeliveryReportSelectionBrowserValue,
  ): readonly ["delivery-report", string, AcceptedDeliveryReportSelectionBrowserValue] {
    const context = this.requireContext(selection);
    return DeliveryReportQueryKeys.report(context.sessionId, selection);
  }
}

// 
