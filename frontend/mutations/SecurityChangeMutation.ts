import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { MutationFunctionContext } from "@tanstack/react-query";
import { SecurityAdministrationInterface, SecurityConfirmationFailure, validConfirmationReceipt } from "../api/SecurityAdministrationInterface";
import type { BoundaryOutcome, SecurityReviewProjection, SecurityCatalogProjection, SecurityCatalogControl } from "../api/SecurityAdministrationInterface";
import type { SecurityConfirmationTransportReceipt } from "../api/operationSchemas";
import { SharedApiClient } from "../api/SharedApiClient";
import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";
import { queryClient, securityChangeInvalidationFilters, type QueryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type SecurityConfirmationResult = Readonly<{ receipt: SecurityConfirmationTransportReceipt; command: RecoverableCommandBrowserValue }>;
const confirmedResults = new WeakMap<object, Readonly<{ origin: SecurityReviewOrigin; result: SecurityConfirmationResult }>>();
const matchedResults = new WeakSet<object>();
const settledResults = new WeakSet<object>();
function sameJson(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (Array.isArray(left) || Array.isArray(right)) return Array.isArray(left) && Array.isArray(right) &&
    left.length === right.length && left.every((item, index) => sameJson(item, right[index]));
  if (left === null || right === null || typeof left !== "object" || typeof right !== "object") return false;
  const a = left as Record<string, unknown>, b = right as Record<string, unknown>;
  return Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(key => Object.hasOwn(b, key) && sameJson(a[key], b[key]));
}

type SecurityReviewOrigin = SecurityReviewProjection & Readonly<{
  catalog: SecurityCatalogProjection;
  control: SecurityCatalogControl;
}>;

function reviewKey(origin: SecurityReviewOrigin): string {
  return JSON.stringify([origin.actorId, origin.workspaceId, origin.reviewId]);
}

// A review remains guarded across separate observers of the same workspace.
const pendingReviews = new Set<string>();

export class SecurityChangeMutation {
  constructor(
    private readonly administration = new SecurityAdministrationInterface(),
    private readonly client = new SharedApiClient(),
    private readonly queryClient: QueryClient = queryClient,
  ) {}

  // 
  async confirm(origin: SecurityReviewOrigin): Promise<void> {
    const captured = structuredClone(origin);
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || context.actorId !== captured.actorId ||
        context.workspaceId !== captured.workspaceId ||
        (captured.sessionId !== undefined && captured.sessionId !== context.sessionId)) {
      throw new SecurityConfirmationFailure("stale", "The review's workspace or session has changed.");
    }
    const snapshot = { ...captured, sessionId: context.sessionId };
    const expiry = Date.parse(snapshot.validUntilUtc);

    if (!Number.isFinite(expiry) || expiry <= Date.now()) {
      throw new SecurityConfirmationFailure("stale", "The security review is invalid or expired.");
    }

    const key = reviewKey(snapshot);
    if (pendingReviews.has(key)) {
      throw new Error("Confirmation of this security review is already pending.");
    }

    pendingReviews.add(key);
    try {
      const result = await this.submitConfirmation(snapshot);
      this.reconcile(snapshot, result);
    } finally {
      pendingReviews.delete(key);
    }
  }

  async recover(origin: SecurityReviewOrigin, command: RecoverableCommandBrowserValue): Promise<"confirmed" | "rejected"> {
    const captured = structuredClone(origin);
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || context.actorId !== captured.actorId || context.sessionId !== captured.sessionId ||
        context.workspaceId !== captured.workspaceId) throw new SecurityConfirmationFailure("stale", "The review session changed.", command);
    const key = reviewKey(captured);
    if (pendingReviews.has(key)) throw new SecurityConfirmationFailure("unavailable", "Recovery is already pending.", command);
    pendingReviews.add(key);
    try {
      const { catalog: _catalog, control: _control, ...review } = captured;
      const outcome = await this.administration.recoverConfirmation({ actorId: context.actorId, sessionId: context.sessionId,
        workspaceId: context.workspaceId }, review, command);
      if (outcome.kind !== "confirmed") throw new SecurityConfirmationFailure("uncertain", "The confirmation outcome remains unavailable.", command);
      if (outcome.value.state === "rejected") return "rejected";
      const result: SecurityConfirmationResult = { receipt: outcome.value.receipt, command };
      confirmedResults.set(result, structuredClone({ origin: captured, result }));
      this.reconcile(captured, result);
      return "confirmed";
    } finally { pendingReviews.delete(key); }
  }

  private async submitConfirmation(origin: SecurityReviewOrigin): Promise<SecurityConfirmationResult> {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || context.actorId !== origin.actorId ||
        context.workspaceId !== origin.workspaceId ||
        (origin.sessionId !== undefined && context.sessionId !== origin.sessionId)) {
      throw new SecurityConfirmationFailure("stale", "The review's workspace or session has changed.");
    }
    const requestOrigin = {
      actorId: context.actorId,
      sessionId: context.sessionId,
      workspaceId: context.workspaceId,
    };
    if (!this.client.isCurrentConfirmedContext(requestOrigin)) {
      throw new SecurityConfirmationFailure("unavailable", "The current session could not be confirmed.");
    }
    // The boundary must still validate current action and review-basis evidence;
    // neither the retained review nor the accepted context is an authorization.
    const { catalog, control, ...review } = origin;
    const outcome: BoundaryOutcome<SecurityConfirmationTransportReceipt> =
      await this.administration.confirmReview(requestOrigin, { review, catalog, control });
    if (outcome.origin.actorId !== requestOrigin.actorId ||
        outcome.origin.sessionId !== requestOrigin.sessionId ||
        outcome.origin.workspaceId !== requestOrigin.workspaceId) {
      throw new SecurityConfirmationFailure("stale", "The confirmation belongs to a different origin.");
    }
    if (outcome.kind !== "confirmed") {
      throw new SecurityConfirmationFailure(outcome.kind, `Security confirmation ${outcome.kind}.`, outcome.command);
    }
    if (outcome.command === undefined) throw new SecurityConfirmationFailure("uncertain", "The confirmed operation identity is unavailable.");
    const result: SecurityConfirmationResult = { receipt: outcome.value, command: outcome.command };
    confirmedResults.set(result, structuredClone({ origin, result }));
    return result;
  }

  private matches(origin: SecurityReviewOrigin, result: SecurityConfirmationResult): boolean {
    const proof = confirmedResults.get(result);
    if (proof === undefined || !sameJson(proof.origin, origin) || !sameJson(proof.result, result)) return false;
    const command = result.command, envelope = command.envelope;
    const { catalog: _catalog, control: _control, ...review } = origin;
    return command.actorId === origin.actorId && command.workspaceId === origin.workspaceId &&
      command.operationKind === "security.review.confirm" && envelope.version === 1 && envelope.operationKind === command.operationKind &&
      sameJson(envelope.scope, { actorId: origin.actorId, workspaceId: origin.workspaceId, reviewId: origin.reviewId }) &&
      sameJson(envelope.intent, origin.intent) && sameJson(envelope.expectedRevisions, origin.basisRevisions) &&
      /^sha256=[0-9a-f]{64}$/.test(command.intentDigest) && validConfirmationReceipt(result.receipt, review, command);
  }

  reconcile(origin: SecurityReviewOrigin, result: SecurityConfirmationResult): void {
    if (settledResults.has(result)) return;
    if (!this.matches(origin, result)) throw new SecurityConfirmationFailure("uncertain", "The confirmation receipt does not match its review and operation.");
    matchedResults.add(result);
    this.reconcileConfirmed(origin, result);
  }

  async onSettled(
    data: SecurityConfirmationResult | undefined,
    error: Error | null,
    variables: SecurityReviewOrigin,
    _onMutateResult: unknown,
    _context: MutationFunctionContext,
  ): Promise<void> {
    // confirm releases its originating guard in finally, before settlement.
    if (error !== null) {
      return;
    }
    // confirm reconciles its receipt before returning void. A caller that
    // settles a receipt directly can still provide it here.
    if (data !== undefined) this.reconcile(variables, data);
  }

  reconcileConfirmed(origin: SecurityReviewOrigin, result: SecurityConfirmationResult): void {
    if (!matchedResults.has(result) || !this.matches(origin, result)) {
      throw new SecurityConfirmationFailure("uncertain", "The confirmation receipt has not been matched.");
    }
    matchedResults.delete(result);
    settledResults.add(result);
    for (const filter of securityChangeInvalidationFilters(origin, result.receipt, this.queryClient)) {
      void this.queryClient.invalidateQueries(filter);
    }
  }
}

export function useSecurityChangeMutation() {
  const client = useQueryClient();
  const [coordinator] = useState(() => new SecurityChangeMutation(undefined, undefined, client));

  return useMutation<void, Error, SecurityReviewOrigin>({
    mutationFn: (origin) => coordinator.confirm(origin),
    retry: false,
    onSettled: async (_data, error, variables, onMutateResult, context) =>
      coordinator.onSettled(undefined, error, variables, onMutateResult, context),
  });
}

// 
