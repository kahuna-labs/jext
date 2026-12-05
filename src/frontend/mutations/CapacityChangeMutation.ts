import { CapacityInterface } from "../api/CapacityInterface";
import type { AffectedCapacityReads, AllocationReceipt, AvailabilityReceipt, CapacityMutationOutcome, ShareReceipt, WorkingWeekReceipt } from "../api/CapacityInterface";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { queryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type DateInterval = Readonly<{
  startDate: string;
  endDate: string;
}>;

type ShareOrigin = Readonly<{
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  teamId: string;
  projectId: string;
  startDate: string;
  endDate: string | null;
  shares: readonly Readonly<{
    projectId: string;
    percentage: number;
  }>[];
  expectedRevisions: readonly Readonly<{
    projectId: string;
    validFrom: string;
    revision: number;
  }>[];
}>;

type AvailabilitySaveOrigin = Readonly<{
  kind: "save";
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  accountId: string;
  snapshot: Readonly<{
    periodId?: string;
    startDate: string;
    endDate: string;
    availabilityPercentage: number;
    revision?: number;
  }>;
}>;

type AvailabilityDeleteOrigin = Readonly<{
  kind: "delete";
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  accountId: string;
  snapshot: Readonly<{
    periodId: string;
    revision: number;
  }>;
}>;

type AvailabilitySettlementOrigin = Readonly<{
  kind: "save" | "delete";
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  accountId: string;
  snapshot: Readonly<{
    periodId?: string;
    revision?: number;
    startDate?: string;
    endDate?: string;
    availabilityPercentage?: number;
  }>;
}>;

type WorkingWeekSubmission = Readonly<{
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  hours: number;
  revision: number;
}>;

type CapacityOrigin = Readonly<{
  actorId: string;
  sessionId?: string;
  workspaceId: string;
  teamId?: string;
  projectId?: string;
  accountId?: string;
  allocationId?: string;
  interval?: DateInterval;
  revision?: number;
  snapshot?: Readonly<Record<string, BrowserJsonValue>>;
}>;

type AllocationSubmission = Readonly<{
  origin: CapacityOrigin;
  snapshot: Readonly<Record<string, BrowserJsonValue>>;
}>;

type MutationOutcome = Readonly<{
  classification: "confirmed" | "rejected" | "stale" | "uncertain" | "failed";
  value?: unknown;
}>;

type CapacityOperation = "share" | "availability" | "workingWeek" | "allocation";
type Unconfirmed = Exclude<MutationOutcome["classification"], "confirmed">;

export class CapacityChangeError extends Error {
  constructor(readonly classification: Unconfirmed, readonly detail?: unknown) {
    super(`Capacity change ${classification}${detail instanceof Error ? `: ${detail.message}` : ""}`);
    this.name = "CapacityChangeError";
  }
}

type AllocationScope = Parameters<CapacityInterface["saveWorkAllocation"]>[0];
type AllocationChange = Parameters<CapacityInterface["saveWorkAllocation"]>[1];

function copyOrigin(origin: CapacityOrigin): CapacityOrigin {
  return {
    ...origin,
    ...(origin.interval === undefined
      ? {}
      : { interval: { ...origin.interval } }),
    ...(origin.snapshot === undefined
      ? {}
      : { snapshot: structuredClone(origin.snapshot) }),
  };
}

function requiredString(value: BrowserJsonValue | undefined, name: string): string {
  if (typeof value !== "string") {
    throw new TypeError(`${name} must be a string`);
  }
  return value;
}

function allocationScope(origin: CapacityOrigin): AllocationScope {
  const { actorId, sessionId, workspaceId, teamId, interval } = origin;
  if (sessionId === undefined || teamId === undefined || interval === undefined) {
    throw new TypeError("Allocation origin requires a session, Team and interval");
  }
  return {
    actorId,
    sessionId,
    workspaceId,
    teamId,
    interval: { ...interval },
  };
}

function allocationFields(
  origin: CapacityOrigin,
  snapshot: Readonly<Record<string, BrowserJsonValue>>,
): AllocationChange {
  const accountId = requiredString(snapshot.accountId, "accountId");
  const projectId = requiredString(snapshot.projectId, "projectId");
  const startDate = requiredString(snapshot.startDate, "startDate");
  const endDate = requiredString(snapshot.endDate, "endDate");
  const weeklyRateUnit = snapshot.weeklyRateUnit;
  const weeklyRateValue = snapshot.weeklyRateValue;
  const workType = snapshot.workType;
  const workId = snapshot.workId;

  if (origin.accountId !== accountId || origin.projectId !== projectId) {
    throw new TypeError("Allocation fields do not match their origin");
  }
  if (weeklyRateUnit !== "hours_per_week" && weeklyRateUnit !== "percentage") {
    throw new TypeError("Invalid allocation rate unit");
  }
  if (typeof weeklyRateValue !== "number" || !Number.isFinite(weeklyRateValue)) {
    throw new TypeError("Allocation rate must be a finite number");
  }
  if (
    workType !== null &&
    workType !== "epic" &&
    workType !== "story" &&
    workType !== "task"
  ) {
    throw new TypeError("Invalid allocation work type");
  }
  if (workId !== null && typeof workId !== "string") {
    throw new TypeError("Allocation work ID must be a string or null");
  }

  const fields: Omit<AllocationChange, "allocationId" | "revision"> = {
    accountId,
    projectId,
    startDate,
    endDate,
    weeklyRateUnit,
    weeklyRateValue,
    workType,
    workId,
  };

  if (origin.allocationId === undefined) {
    if (origin.revision !== undefined) {
      throw new TypeError("A new allocation cannot carry an allocation revision");
    }
    return fields;
  }
  if (origin.revision === undefined) {
    throw new TypeError("An allocation update requires a revision");
  }
  return {
    ...fields,
    allocationId: origin.allocationId,
    revision: origin.revision,
  };
}

function allocationGuardKey(origin: CapacityOrigin): string {
  if (origin.allocationId !== undefined) {
    return JSON.stringify([
      "allocation",
      origin.actorId,
      origin.sessionId,
      origin.workspaceId,
      origin.teamId,
      ["allocation", origin.allocationId],
    ]);
  }
  return JSON.stringify([
    "allocation",
    origin.actorId,
    origin.sessionId,
    origin.workspaceId,
    origin.teamId,
    ["new", origin.accountId, origin.projectId, origin.interval],
  ]);
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function revision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function date(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) return false;
  const parsed = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

function interval(value: unknown): value is Record<string, unknown> & DateInterval {
  return record(value) && date(value.startDate) && date(value.endDate) && value.startDate <= value.endDate;
}

function identifier(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function affectedReads(value: unknown): value is AffectedCapacityReads {
  return record(value) && Array.isArray(value.shares) && value.shares.every((share) =>
    record(share) && identifier(share.teamId) && identifier(share.projectId) && date(share.startDate) &&
    (share.endDate === null || (date(share.endDate) && share.startDate <= share.endDate))) &&
    Array.isArray(value.teamIntervals) && value.teamIntervals.every((item) =>
      record(item) && identifier(item.teamId) && interval(item)) &&
    Array.isArray(value.sprintHours) && value.sprintHours.every((item) =>
      record(item) && identifier(item.projectId) && identifier(item.sprintId));
}

function overlaps(start: string, end: string | null, readStart: unknown, readEnd: unknown): boolean {
  // An unbounded or unselected read can include the affected interval.
  return (!date(readEnd) || start <= readEnd) && (end === null || !date(readStart) || readStart <= end);
}

function sameRevisions(value: unknown, expected: unknown): boolean {
  if (!Array.isArray(value) || !Array.isArray(expected) || value.length !== expected.length) return false;
  const identity = (item: unknown): string | null => record(item) && identifier(item.projectId) && date(item.validFrom) && revision(item.revision)
    ? JSON.stringify([item.projectId, item.validFrom, item.revision]) : null;
  const submitted = expected.map(identity);
  const returned = value.map(identity);
  return !submitted.includes(null) && !returned.includes(null) && new Set(submitted).size === submitted.length &&
    new Set(returned).size === returned.length && submitted.every((item) => returned.includes(item));
}

function receiptMatches(operation: CapacityOperation, origin: CapacityOrigin, value: unknown): boolean {
  if (!record(value) || typeof value.auditEventId !== "string" || !value.auditEventId ||
      value.auditEventId !== value.auditEventId.trim() || value.workspaceId !== origin.workspaceId ||
      !affectedReads(value.affected)) return false;
  const snapshot = origin.snapshot;
  if (snapshot === undefined) return false;
  if (operation === "share") {
    if (!identifier(origin.teamId) || !identifier(origin.projectId) || !date(snapshot.startDate) ||
        !(snapshot.endDate === null || (date(snapshot.endDate) && snapshot.startDate <= snapshot.endDate)) ||
        value.teamId !== origin.teamId || value.startDate !== snapshot.startDate || value.endDate !== snapshot.endDate ||
        !sameRevisions(value.expectedRevisions, snapshot.expectedRevisions) ||
        !Array.isArray(value.shares) || !Array.isArray(snapshot.shares) || value.shares.length === 0 ||
        value.shares.length !== snapshot.shares.length) return false;
    const expected = snapshot.expectedRevisions;
    if (!Array.isArray(expected)) return false;
    const ids = new Set<string>();
    for (const share of value.shares) {
      if (!record(share) || !identifier(share.projectId) || ids.has(share.projectId) || !revision(share.revision) ||
          typeof share.percentage !== "number" || !Number.isFinite(share.percentage) || share.percentage < 0 || share.percentage > 100 ||
          !snapshot.shares.some((item) => record(item) && item.projectId === share.projectId && item.percentage === share.percentage)) return false;
      const prior = expected.filter((item) => record(item) && item.projectId === share.projectId);
      if (prior.length === 0 ? share.expectedRevision !== null :
        !revision(share.expectedRevision) || !prior.some((item) => record(item) && item.revision === share.expectedRevision) || share.revision <= share.expectedRevision) return false;
      ids.add(share.projectId);
    }
    return ids.has(origin.projectId) && value.affected.shares.every((item) => item.teamId === origin.teamId &&
      (ids.has(item.projectId) || expected.some((prior) => record(prior) && prior.projectId === item.projectId)));
  }
  if (operation === "availability") {
    if (!identifier(origin.accountId) || (snapshot.kind !== "save" && snapshot.kind !== "delete") ||
        value.kind !== snapshot.kind || value.accountId !== origin.accountId ||
        ((snapshot.periodId === undefined) !== (snapshot.revision === undefined)) ||
        (snapshot.periodId !== undefined && (!identifier(snapshot.periodId) || !revision(snapshot.revision))) ||
        !identifier(value.periodId) || (snapshot.periodId !== undefined && value.periodId !== snapshot.periodId) ||
        value.expectedRevision !== (snapshot.revision ?? null) || !Array.isArray(value.affectedIntervals) ||
        value.affectedIntervals.length === 0 || !value.affectedIntervals.every(interval)) return false;
    if (snapshot.kind === "delete") return identifier(snapshot.periodId) && revision(snapshot.revision) && value.period === null;
    if (!record(value.period) || !interval(value.period) || !revision(value.period.revision) ||
        value.period.startDate !== snapshot.startDate || value.period.endDate !== snapshot.endDate ||
        value.period.availabilityPercentage !== snapshot.availabilityPercentage ||
        typeof value.period.availabilityPercentage !== "number" || !Number.isFinite(value.period.availabilityPercentage) ||
        value.period.availabilityPercentage < 0 || value.period.availabilityPercentage > 100 ||
        (snapshot.revision !== undefined && (!revision(snapshot.revision) || value.period.revision <= snapshot.revision))) return false;
    const period = value.period;
    return value.affectedIntervals.some((item) => interval(item) && item.startDate <= period.startDate && item.endDate >= period.endDate);
  }
  if (operation === "workingWeek") {
    return typeof snapshot.hours === "number" && Number.isFinite(snapshot.hours) && snapshot.hours >= 0 && revision(origin.revision) &&
      value.standardWeekHours === snapshot.hours && value.expectedWorkspaceRevision === origin.revision &&
      revision(value.workspaceRevision) && value.workspaceRevision > origin.revision && value.basisRevision === value.workspaceRevision;
  }
  if (!identifier(origin.teamId) || !identifier(origin.accountId) || !identifier(origin.projectId) ||
      (snapshot.kind !== "save" && snapshot.kind !== "delete") || value.kind !== snapshot.kind || value.teamId !== origin.teamId ||
      ((origin.allocationId === undefined) !== (origin.revision === undefined)) ||
      (origin.allocationId !== undefined && (!identifier(origin.allocationId) || !revision(origin.revision))) ||
      value.accountId !== origin.accountId || value.projectId !== origin.projectId || !identifier(value.allocationId) ||
      (origin.allocationId !== undefined && value.allocationId !== origin.allocationId) ||
      value.expectedRevision !== (origin.revision ?? null) || !interval(value) || !interval(origin.interval)) return false;
  if (snapshot.kind === "delete") {
    return identifier(origin.allocationId) && revision(origin.revision) && value.allocation === null &&
      overlaps(value.startDate, value.endDate, origin.interval.startDate, origin.interval.endDate);
  }
  if (!record(value.allocation) || !revision(value.allocation.revision) ||
      (origin.revision !== undefined && (!revision(origin.revision) || value.allocation.revision <= origin.revision))) return false;
  return value.startDate === snapshot.startDate && value.endDate === snapshot.endDate &&
    (snapshot.weeklyRateUnit === "hours_per_week" || snapshot.weeklyRateUnit === "percentage") &&
    typeof snapshot.weeklyRateValue === "number" && Number.isFinite(snapshot.weeklyRateValue) && snapshot.weeklyRateValue >= 0 &&
    value.allocation.weeklyRateUnit === snapshot.weeklyRateUnit && value.allocation.weeklyRateValue === snapshot.weeklyRateValue &&
    ((snapshot.workType === null && snapshot.workId === null) ||
      ((snapshot.workType === "epic" || snapshot.workType === "story" || snapshot.workType === "task") && identifier(snapshot.workId))) &&
    value.allocation.workType === snapshot.workType && value.allocation.workId === snapshot.workId;
}

type ShareFormOrigin = Readonly<{
  actorId: string; sessionId?: string; workspaceId: string; teamId: string; projectId: string;
  validFrom: string; validTo: string | null;
}>;
type ShareFormChange = Readonly<{
  validFrom: string; validTo: string | null;
  shares: readonly Readonly<{ projectId: string; percentage: number; revision?: number }>[];
  expectedRevisions?: ShareOrigin["expectedRevisions"];
}>;

export class CapacityChangeMutation {
  private readonly pending = new Map<string, symbol>();

  constructor(
    private readonly capacityInterface = new CapacityInterface(),
    private readonly queries: QueryClient = queryClient,
  ) {}

  private capture(origin: CapacityOrigin): CapacityOrigin {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current === null || current.actorId !== origin.actorId || current.workspaceId !== origin.workspaceId ||
        (origin.sessionId !== undefined && current.sessionId !== origin.sessionId)) {
      throw new CapacityChangeError("failed", new Error("Capacity change context is no longer current"));
    }
    return { ...copyOrigin(origin), sessionId: current.sessionId };
  }

  private key(origin: CapacityOrigin, operation: CapacityOperation): string {
    if (operation === "allocation") return allocationGuardKey(origin);
    if (operation === "availability") {
      return JSON.stringify([operation, origin.actorId, origin.sessionId, origin.workspaceId, origin.accountId,
        origin.snapshot?.periodId ?? "new"]);
    }
    return JSON.stringify([operation, origin.actorId, origin.sessionId, origin.workspaceId,
      ...(operation === "share" ? [origin.teamId] : [])]);
  }

  private async guarded(origin: CapacityOrigin, operation: CapacityOperation, run: (token: symbol) => Promise<void>): Promise<void> {
    const key = this.key(origin, operation);
    if (this.pending.has(key)) throw new CapacityChangeError("failed", new Error("A capacity change for this draft or record is already pending"));
    const token = Symbol();
    this.pending.set(key, token);
    try {
      await run(token);
    } finally {
      if (this.pending.get(key) === token) this.pending.delete(key);
    }
  }

  // Each callback owns its immutable origin and the particular guard token it saw.
  createOnSettled(origin: CapacityOrigin, operation: CapacityOperation): (data?: unknown, error?: unknown) => void {
    return this.bindSettlement(origin, operation);
  }

  private bindSettlement(origin: CapacityOrigin, operation: CapacityOperation, token?: symbol): (data?: unknown, error?: unknown) => void {
    const captured = this.capture(origin);
    const key = this.key(captured, operation);
    let settled = false;
    return (data, error) => {
      if (settled) return;
      settled = true;
      try {
        if (error !== undefined && error !== null) {
          this.reconcileFailure({ classification: error instanceof CapacityChangeError ? error.classification : "uncertain", value: error }, captured);
        }
        if (!record(data) || (data.classification !== "confirmed" && data.classification !== "rejected" &&
            data.classification !== "stale" && data.classification !== "failed" && data.classification !== "uncertain")) {
          this.reconcileFailure({ classification: "uncertain", value: new Error("Capacity outcome is missing or invalid") }, captured);
        } else if (data.classification === "confirmed") {
          this.reconcileConfirmed({ classification: "confirmed", value: data.receipt }, captured, operation);
        } else {
          this.reconcileFailure({ classification: data.classification, value: data.error }, captured);
        }
      } finally {
        if (token !== undefined && this.pending.get(key) === token) this.pending.delete(key);
      }
    };
  }

  private async dispatch<T>(origin: CapacityOrigin, operation: CapacityOperation, send: () => Promise<CapacityMutationOutcome<T>>): Promise<void> {
    await this.guarded(origin, operation, async (token) => {
      const settle = this.bindSettlement(origin, operation, token);
      let result: CapacityMutationOutcome<T>;
      try {
        result = await send();
      } catch (error) {
        settle(undefined, error);
        return;
      }
      settle(result, null);
    });
  }

  async submit(origin: ShareOrigin): Promise<void>;
  async submit(origin: ShareFormOrigin, change: ShareFormChange): Promise<void>;
  async submit(origin: ShareOrigin | ShareFormOrigin, change?: ShareFormChange): Promise<void> {
    let input: ShareOrigin;
    if ("startDate" in origin) {
      input = origin;
    } else {
      if (change === undefined || origin.validFrom !== change.validFrom || origin.validTo !== change.validTo) {
        throw new CapacityChangeError("rejected", new Error("Share interval does not match its origin"));
      }
      if (change.expectedRevisions !== undefined && change.shares.some((share) => share.revision !== undefined &&
          !change.expectedRevisions!.some((expected) => expected.projectId === share.projectId && expected.revision === share.revision))) {
        throw new CapacityChangeError("rejected", new Error("Share revisions do not match the submitted revision set"));
      }
      input = {
        ...origin, startDate: change.validFrom, endDate: change.validTo,
        shares: change.shares.map(({ projectId, percentage }) => ({ projectId, percentage })),
        expectedRevisions: change.expectedRevisions ?? change.shares.flatMap((item) => item.revision === undefined ? [] :
          [{ projectId: item.projectId, validFrom: change.validFrom, revision: item.revision }]),
      };
    }
    const captured = this.capture({
      actorId: input.actorId, sessionId: input.sessionId, workspaceId: input.workspaceId,
      teamId: input.teamId, projectId: input.projectId,
      snapshot: { startDate: input.startDate, endDate: input.endDate,
        shares: input.shares.map((item) => ({ ...item })),
        expectedRevisions: input.expectedRevisions.map((item) => ({ ...item })) },
    });
    const snapshot = structuredClone(input);
    await this.dispatch(captured, "share", () => this.capacityInterface.share(
      { actorId: captured.actorId, workspaceId: captured.workspaceId, teamId: snapshot.teamId, projectId: snapshot.projectId },
      { validFrom: snapshot.startDate, validTo: snapshot.endDate, shares: snapshot.shares, expectedRevisions: snapshot.expectedRevisions },
    ));
  }

  reconcile(origin: ShareOrigin, result: CapacityMutationOutcome<ShareReceipt>): void {
    const captured = this.capture({ actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
      teamId: origin.teamId, projectId: origin.projectId, snapshot: { startDate: origin.startDate, endDate: origin.endDate,
        shares: origin.shares.map((item) => ({ ...item })), expectedRevisions: origin.expectedRevisions.map((item) => ({ ...item })) } });
    this.createOnSettled(captured, "share")(result, null);
  }

  private availabilityOrigin(origin: AvailabilitySettlementOrigin): CapacityOrigin {
    return this.capture({ actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
      accountId: origin.accountId, snapshot: { kind: origin.kind, ...origin.snapshot } as Readonly<Record<string, BrowserJsonValue>> });
  }

  async saveAvailability(origin: AvailabilitySaveOrigin): Promise<void> {
    const input = structuredClone(origin);
    const captured = this.availabilityOrigin(input);
    await this.dispatch(captured, "availability", () => this.capacityInterface.saveAvailability(
      { actorId: captured.actorId, workspaceId: captured.workspaceId, accountId: input.accountId }, input.snapshot));
  }

  async deleteAvailability(origin: AvailabilityDeleteOrigin): Promise<void> {
    const input = structuredClone(origin);
    const captured = this.availabilityOrigin(input);
    await this.dispatch(captured, "availability", () => this.capacityInterface.deleteAvailability(
      { actorId: captured.actorId, workspaceId: captured.workspaceId, accountId: input.accountId }, input.snapshot));
  }

  settleAvailability(origin: AvailabilitySettlementOrigin, data: CapacityMutationOutcome<AvailabilityReceipt> | undefined, error: Error | null): void {
    this.createOnSettled(this.availabilityOrigin(origin), "availability")(data, error);
  }

  async saveWorkingWeek(input: WorkingWeekSubmission): Promise<void> {
    const submitted = { ...input };
    const captured = this.capture({ actorId: submitted.actorId, sessionId: submitted.sessionId, workspaceId: submitted.workspaceId,
      revision: submitted.revision, snapshot: { hours: submitted.hours } });
    await this.dispatch(captured, "workingWeek", () => this.capacityInterface.saveWorkingWeek(
      { actorId: captured.actorId, workspaceId: captured.workspaceId },
      { standardWeekHours: submitted.hours, revision: submitted.revision }));
  }

  settleWorkingWeek(origin: WorkingWeekSubmission, outcome: MutationOutcome): void {
    const captured = this.capture({ actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
      revision: origin.revision, snapshot: { hours: origin.hours } });
    if (outcome.classification === "confirmed") this.reconcileConfirmed(outcome, captured, "workingWeek");
    else this.reconcileFailure(outcome, captured);
  }

  async saveAllocation(input: AllocationSubmission): Promise<void> {
    let captured = this.capture({ ...copyOrigin(input.origin), snapshot: structuredClone(input.snapshot) });
    let scope: AllocationScope;
    let fields: AllocationChange;
    try {
      scope = allocationScope(captured);
      fields = allocationFields(captured, captured.snapshot!);
    } catch (error) {
      throw new CapacityChangeError("rejected", error);
    }
    captured = { ...captured, snapshot: { ...captured.snapshot, kind: "save" } };
    await this.dispatch(captured, "allocation", () => this.capacityInterface.saveWorkAllocation(scope, fields));
  }

  async deleteAllocation(origin: CapacityOrigin): Promise<void> {
    let captured = this.capture(origin);
    let scope: AllocationScope;
    try {
      scope = allocationScope(captured);
      if (!identifier(captured.allocationId) || !revision(captured.revision) ||
          !identifier(captured.accountId) || !identifier(captured.projectId)) {
        throw new TypeError("Allocation deletion requires its ID, revision, member and Project");
      }
    } catch (error) {
      throw new CapacityChangeError("rejected", error);
    }
    const allocationId = captured.allocationId!;
    const expectedRevision = captured.revision!;
    captured = { ...captured, snapshot: { ...captured.snapshot, kind: "delete" } };
    await this.dispatch(captured, "allocation", () => this.capacityInterface.deleteWorkAllocation(scope, allocationId, expectedRevision));
  }

  settleAllocation(origin: CapacityOrigin, outcome: MutationOutcome): void {
    const captured = this.capture(origin);
    if (outcome.classification !== "confirmed") return this.reconcileFailure(outcome, captured);
    const kind = captured.snapshot?.kind ?? (captured.snapshot?.weeklyRateUnit === undefined ? "delete" : "save");
    this.reconcileConfirmed(outcome, { ...captured, snapshot: { ...captured.snapshot, kind } }, "allocation");
  }

  reconcileConfirmed(outcome: MutationOutcome, origin: CapacityOrigin, operation?: CapacityOperation): void {
    if (outcome.classification !== "confirmed") throw new TypeError("Expected a confirmed capacity outcome");
    let captured: CapacityOrigin;
    try {
      captured = this.capture(origin);
    } catch (error) {
      throw new CapacityChangeError("uncertain", error);
    }
    const selected = operation ?? (Array.isArray(captured.snapshot?.shares) ? "share" :
      captured.snapshot?.hours !== undefined ? "workingWeek" : captured.teamId !== undefined ? "allocation" : "availability");
    if (!receiptMatches(selected, captured, outcome.value)) {
      throw new CapacityChangeError("uncertain", new Error("Capacity receipt does not match its originating change"));
    }
    this.refresh(captured, selected, outcome.value as ShareReceipt | AvailabilityReceipt | WorkingWeekReceipt | AllocationReceipt);
  }

  reconcileFailure(outcome: MutationOutcome, _origin: CapacityOrigin): never {
    if (outcome.classification === "confirmed") throw new TypeError("Expected an unconfirmed capacity outcome");
    throw new CapacityChangeError(outcome.classification, outcome.value);
  }

  private refresh(origin: CapacityOrigin, operation: CapacityOperation, receipt: ShareReceipt | AvailabilityReceipt | WorkingWeekReceipt | AllocationReceipt): void {
    const sessionId = origin.sessionId!;
    // Update only a projection still at the revision this command was based on.
    // Drafts are owned by the views and are never replaced here.
    if (operation === "workingWeek") {
      const confirmed = receipt as WorkingWeekReceipt;
      const key = [origin.actorId, origin.workspaceId, "working-week", sessionId] as const;
      this.queries.setQueryData<unknown>(key, (previous: unknown) =>
        record(previous) && previous.actorId === origin.actorId && previous.workspaceId === origin.workspaceId &&
        previous.workspaceRevision === origin.revision && previous.basisRevision === origin.revision
          ? { ...previous, standardWeekHours: confirmed.standardWeekHours, workspaceRevision: confirmed.workspaceRevision, basisRevision: confirmed.basisRevision }
          : previous);
    } else if (operation === "availability") {
      const confirmed = receipt as AvailabilityReceipt;
      const key = [origin.actorId, origin.workspaceId, "member-availability", origin.accountId, sessionId] as const;
      this.queries.setQueryData<unknown>(key, (previous: unknown) => {
        if (!record(previous) || previous.actorId !== origin.actorId || previous.workspaceId !== origin.workspaceId ||
            previous.accountId !== origin.accountId || !Array.isArray(previous.periods)) return previous;
        const index = previous.periods.findIndex((item) => record(item) && item.id === confirmed.periodId);
        if (confirmed.expectedRevision === null ? index !== -1 : index === -1 ||
            !record(previous.periods[index]) || previous.periods[index].revision !== confirmed.expectedRevision) return previous;
        const periods = previous.periods.slice();
        if (confirmed.period === null) periods.splice(index, 1);
        else {
          const next = { id: confirmed.periodId, accountId: confirmed.accountId, ...confirmed.period };
          if (index === -1) periods.push(next); else periods[index] = next;
        }
        return { ...previous, periods };
      });
    }
    const identity = (key: QueryKey, offset: number): boolean =>
      key[offset] === origin.actorId && key[offset + 1] === sessionId && key[offset + 2] === origin.workspaceId;
    const affected = receipt.affected;
    const shares = [...affected.shares];
    if (operation === "share") {
      const submitted = origin.snapshot!;
      for (const item of (submitted.shares as readonly Readonly<{ projectId: string }>[])) {
        shares.push({ teamId: origin.teamId!, projectId: item.projectId, startDate: submitted.startDate as string, endDate: submitted.endDate as string | null });
      }
      for (const item of (submitted.expectedRevisions as readonly Readonly<{ projectId: string }>[])) {
        shares.push({ teamId: origin.teamId!, projectId: item.projectId, startDate: submitted.startDate as string, endDate: submitted.endDate as string | null });
      }
    }
    const teams: { teamId: string; startDate: string; endDate: string | null }[] = [...affected.teamIntervals];
    if (operation === "allocation" && origin.teamId && origin.interval) {
      const confirmed = receipt as AllocationReceipt;
      teams.push({ teamId: origin.teamId, ...origin.interval },
        { teamId: origin.teamId, startDate: confirmed.startDate, endDate: confirmed.endDate });
    }
    if (operation === "share") teams.push({ teamId: origin.teamId!, startDate: origin.snapshot!.startDate as string,
      endDate: origin.snapshot!.endDate as string | null });
    const allocationId = operation === "allocation" ? (receipt as AllocationReceipt).allocationId : undefined;
    for (const { queryKey: key } of this.queries.getQueryCache().getAll()) {
      let match = false;
      if (key[0] === "administration-audit" && identity(key, 1)) match = true;
      else if (key[0] === "administration-teams-view" && identity(key, 2) && (key[1] === "team-shares" || key[1] === "project-shares")) {
        match = shares.some((item) => key[5] === item.teamId &&
          (key[1] === "team-shares" || (key[6] === item.projectId && overlaps(item.startDate, item.endDate, key[7], key[8]))));
      } else if (key[0] === "people-capacity" && identity(key, 1)) {
        match = teams.some((item) => key[4] === item.teamId && overlaps(item.startDate, item.endDate, key[5], key[6]));
      } else if (key[0] === "people-allocation" && identity(key, 1) && allocationId !== undefined) {
        match = key[4] === origin.teamId && key[7] === allocationId;
      } else if (key[0] === "plan-sprint-scheduled-capacity" && identity(key, 1)) {
        match = affected.sprintHours.some((item) => key[4] === item.projectId && key[5] === item.sprintId);
      } else if (key[0] === origin.actorId && key[1] === origin.workspaceId) {
        match = operation === "availability" && key[2] === "member-availability" && key[3] === origin.accountId && key[4] === sessionId ||
          operation === "workingWeek" && key[2] === "working-week" && key[3] === sessionId;
      }
      if (match) void this.queries.invalidateQueries({ queryKey: key, exact: true });
    }
  }
}
