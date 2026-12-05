import type { MutationFunctionContext } from "@tanstack/react-query";
import { AccountAdministrationInterface } from "../api/AccountAdministrationInterface";
import type { AdministrationChangeConfirmation, AdministrationChangeOutcome, AdministrationDeactivationConfirmation } from "../api/AccountAdministrationInterface";
import { AccountSessionInterface } from "../api/AccountSessionInterface";
import { sessionCoordinatorBindingStore } from "../contracts/dependencyInjection";
import type { BrowserJsonValue } from "../models/browserCategories";
import { administrationChangeQueryFilters, invalidateAdministrationAccountChoices, queryClient } from "../queries/QueryClient";
import type { QueryClient } from "@tanstack/react-query";

type AdministrationOrigin = Readonly<{
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  originKey: string;
  intent: Readonly<Record<string, BrowserJsonValue>>;
}>;

const pendingOrigins = new Set<string>();

function sameValue(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (Array.isArray(left) || Array.isArray(right)) {
    return Array.isArray(left) && Array.isArray(right) && left.length === right.length &&
      left.every((value, index) => sameValue(value, right[index]));
  }
  if (typeof left !== "object" || left === null || typeof right !== "object" || right === null) return false;
  const a = left as Record<string, unknown>;
  const b = right as Record<string, unknown>;
  return Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every((key) => Object.hasOwn(b, key) && sameValue(a[key], b[key]));
}

function jsonRecord(value: BrowserJsonValue | undefined): value is Readonly<Record<string, BrowserJsonValue>> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function guardKey(origin: AdministrationOrigin): string {
  const intent = origin.intent;
  const operation = intent.operation;
  let target: readonly string[] = ["form", typeof operation === "string" ? operation : "", origin.originKey];
  if (typeof operation === "string") {
    if (operation === "project_team_replace" && jsonRecord(intent.project) && typeof intent.project.id === "string") {
      target = ["project", intent.project.id];
    } else if (operation.startsWith("project_") && operation !== "project_create" && typeof intent.projectId === "string") {
      target = ["project", intent.projectId];
    } else if (operation.startsWith("product_") && operation !== "product_create" && typeof intent.productId === "string") {
      target = ["product", intent.productId];
    } else if (operation.startsWith("team_") && operation !== "team_create" && typeof intent.teamId === "string") {
      target = ["team", intent.teamId];
    }
  }
  return JSON.stringify([origin.actorId, origin.workspaceId, ...target]);
}

export class AccountAdministrationChangeMutation {
  private readonly settlementOrigins = new WeakMap<object, AdministrationOrigin>();

  constructor(
    private readonly administration = new AccountAdministrationInterface(),
    private readonly queries: QueryClient = queryClient,
    private readonly accountSession = new AccountSessionInterface(),
  ) {}

  async submit(origin: AdministrationOrigin): Promise<AdministrationChangeOutcome> {
    const snapshot = structuredClone(origin);
    const key = guardKey(snapshot);

    if (pendingOrigins.has(key)) {
      throw new Error("An administration change is already pending for this origin");
    }

    pendingOrigins.add(key);
    try {
      const { outcome: sessionOutcome } = await this.accountSession.readSession();
      if (sessionOutcome.kind !== "confirmed") {
        throw new Error("The current session could not be confirmed");
      }
      const session = sessionOutcome.session;
      if (session.accountId !== snapshot.actorId ||
          (snapshot.sessionId !== undefined && session.sessionId !== snapshot.sessionId)) {
        throw new Error("The current session does not match the originating context");
      }

      const outcome = await this.administration.change(
        {
          actorId: snapshot.actorId,
          sessionId: session.sessionId,
          workspaceId: snapshot.workspaceId,
        },
        snapshot.intent,
      );
      this.settlementOrigins.set(outcome, { ...snapshot, sessionId: session.sessionId });
      return outcome;
    } finally {
      pendingOrigins.delete(key);
    }
  }

  async reconcile(origin: AdministrationOrigin, result: AdministrationChangeOutcome): Promise<void> {
    const captured = this.settlementOrigins.get(result) ?? origin;
    this.settlementOrigins.delete(result);
    const confirmed = this.matchingConfirmation(captured, result);
    if (confirmed !== null) await this.reconcileConfirmed(captured, confirmed);
    const deactivation = this.matchingDeactivation(captured, result);
    if (deactivation !== null) await this.reconcileDeactivation(deactivation);
  }

  async onSettled(
    data: AdministrationChangeOutcome | undefined,
    error: Error | null,
    variables: AdministrationOrigin,
    _onMutateResult: unknown,
    _context: MutationFunctionContext,
  ): Promise<void> {
    if (error === null && data !== undefined) {
      const origin = this.settlementOrigins.get(data) ?? variables;
      this.settlementOrigins.delete(data);
      await this.reconcile(origin, data);
    }
  }

  async reconcileConfirmed(
    origin: AdministrationOrigin,
    result: AdministrationChangeConfirmation,
  ): Promise<void> {
    const confirmed = this.matchingConfirmation(origin, result);
    if (confirmed === null) return;
    const filters = administrationChangeQueryFilters(this.queries, {
      actorId: confirmed.actorId, sessionId: confirmed.sessionId, workspaceId: confirmed.workspaceId,
      productIds: confirmed.affectedProductIds, projectIds: confirmed.affectedProjectIds,
      teamIds: confirmed.affectedTeamIds, accountIds: confirmed.affectedAccountIds,
    });
    await Promise.all(filters.map((filter) =>
      filter.queryKey?.[0] === "administration-product-directory" ||
      filter.queryKey?.[0] === "administration-product-choices" ||
      filter.queryKey?.[0] === "administration-product-owners" ||
      filter.queryKey?.[0] === "product-owner-candidates"
        ? invalidateAdministrationAccountChoices(this.queries, filter.queryKey)
        : this.queries.invalidateQueries(filter)));
  }

  async reconcileParticipation(
    origin: AdministrationOrigin,
    result: AdministrationChangeConfirmation,
  ): Promise<void> {
    if (result.changeKind === "project" || result.changeKind === "membership" || result.changeKind === "team") {
      await this.reconcileConfirmed(origin, result);
    }
  }

  private matchingConfirmation(
    origin: AdministrationOrigin,
    result: AdministrationChangeOutcome,
  ): AdministrationChangeConfirmation | null {
    return result.kind === "confirmed" && result.state === "confirmed" && result.changeKind !== "deactivation" &&
      result.actorId === origin.actorId && result.workspaceId === origin.workspaceId &&
      (origin.sessionId === undefined || result.sessionId === origin.sessionId) &&
      result.operation === origin.intent.operation && sameValue(result.intent, origin.intent) &&
      sameValue(result.value, {
        operation: result.operation, intent: result.intent, changeKind: result.changeKind,
        affectedProductIds: result.affectedProductIds, affectedProjectIds: result.affectedProjectIds,
        affectedTeamIds: result.affectedTeamIds, affectedAccountIds: result.affectedAccountIds,
        revisions: result.revisions, ownerAssociationId: result.ownerAssociationId,
        previousProductId: result.previousProductId, previousTeamId: result.previousTeamId,
        replacementTeamId: result.replacementTeamId, changedFields: result.changedFields,
        confirmedFields: result.confirmedFields, auditEventId: result.auditEventId,
      }) ? result : null;
  }

  private matchingDeactivation(
    origin: AdministrationOrigin,
    result: AdministrationChangeOutcome,
  ): AdministrationDeactivationConfirmation | null {
    if (result.kind !== "confirmed" || result.state !== "confirmed" || result.changeKind !== "deactivation" ||
        result.actorId !== origin.actorId || result.workspaceId !== origin.workspaceId ||
        (origin.sessionId !== undefined && result.sessionId !== origin.sessionId) ||
        !sameValue(result.intent, origin.intent) || result.operation !== "account_deactivate" ||
        result.intent.accountId !== result.accountId || result.accountId.length === 0 || result.active !== false ||
        !Number.isSafeInteger(result.intent.revision) || result.intent.revision < 0 ||
        !Number.isSafeInteger(result.revision) || result.revision !== result.intent.revision + 1 ||
        !sameValue(result.value, { accountId: result.accountId, active: false, revision: result.revision }) ||
        !sameValue(result.affectedAccountIds, [result.accountId])) return null;
    return result;
  }

  private async reconcileDeactivation(result: AdministrationDeactivationConfirmation): Promise<void> {
    const filters = administrationChangeQueryFilters(this.queries, {
      actorId: result.actorId, sessionId: result.sessionId, workspaceId: result.workspaceId,
      productIds: [], projectIds: [], teamIds: [], accountIds: result.affectedAccountIds,
    });
    const work: Promise<unknown>[] = filters.map((filter) => this.queries.invalidateQueries(filter));
    const binding = sessionCoordinatorBindingStore.getSnapshot();
    const session = binding?.coordinator.currentConfirmedSession();
    if (binding !== null && session !== null && session !== undefined &&
        binding.session.accountId === result.actorId && binding.session.sessionId === result.sessionId &&
        session.accountId === result.actorId && session.sessionId === result.sessionId &&
        session.originatingAttemptId === binding.session.originatingAttemptId) {
      work.push(binding.coordinator.recheckSession());
    }
    const settled = await Promise.allSettled(work);
    const failed = settled.find((item): item is PromiseRejectedResult => item.status === "rejected");
    if (failed !== undefined) throw failed.reason;
  }
}
