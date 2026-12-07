import { SharedApiClient } from "./SharedApiClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
export type { ClientResult, ApiOutcome } from "./ApiResponseOutcomeInterpreter";
import type { ScopedControlAccessBrowserProjection } from "../models/browserProjections";

export type DateInterval = Readonly<{ startDate: string; endDate: string }>;
export type CapacityAvailabilityDto = Readonly<{
  startDate: string;
  endDate: string;
  percentage: number;
  weeklyAvailableHours: number | null;
  revision: number;
}>;
export type CapacityAllocationDto = Readonly<{
  id: string;
  projectId: string;
  startDate: string;
  endDate: string;
  weeklyRateUnit: "hours_per_week" | "percentage";
  weeklyRateValue: number;
}>;
export type CapacityMemberDto = Readonly<{
  accountId: string;
  name?: string;
  scheduledHours: number | null;
  availableHours: number | null;
  projectHours: readonly Readonly<{ projectId: string; name?: string; scheduledHours: number }>[] | null;
  availabilityPercentage?: number | null;
  defaultWeeklyHours: number | null;
  availabilityOverrides: readonly CapacityAvailabilityDto[] | null;
  allocations: readonly CapacityAllocationDto[] | null;
  allocationsComplete: boolean;
}>;
export type TeamCapacityDto = Readonly<{
  actorId: string;
  workspaceId: string;
  teamId: string;
  interval: DateInterval;
  scheduledHours: number | null;
  members: readonly CapacityMemberDto[];
  membersComplete: boolean;
  unresolvedInputs: readonly string[];
  teamRevision?: number;
  controls?: readonly ScopedControlAccessBrowserProjection[];
}>;
export type TeamCapacityScope = Readonly<{
  actorId: string;
  workspaceId: string;
  teamId: string;
  interval: DateInterval;
}>;
export type SprintCapacityDto = Readonly<{
  actorId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
  teamId: string;
  interval: DateInterval;
  teamScheduledHours: number | null;
  projectScheduledHours: number | null;
  percentage: number | null;
  unresolvedInputs: readonly string[];
}>;

export type MemberScope = Readonly<{
  actorId: string;
  workspaceId: string;
  accountId: string;
}>;
export type AvailabilityPeriodDto = Readonly<{
  id: string;
  accountId: string;
  startDate?: string;
  endDate?: string;
  availabilityPercentage?: number;
  revision?: number;
}>;

export type AvailabilityReadDto = MemberScope & Readonly<{
  periods: readonly AvailabilityPeriodDto[];
  complete: boolean;
  accountRevision?: number;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;

export type CapacityMutationOutcome<T> =
  | Readonly<{ classification: "confirmed"; receipt: T }>
  | Readonly<{ classification: "rejected" | "stale" | "uncertain" | "failed"; error: unknown }>;

export type AffectedCapacityReads = Readonly<{
  shares: readonly Readonly<{ teamId: string; projectId: string; startDate: string; endDate: string | null }>[];
  teamIntervals: readonly Readonly<{ teamId: string; startDate: string; endDate: string }>[];
  sprintHours: readonly Readonly<{ projectId: string; sprintId: string }>[];
}>;
export type ShareReceipt = Readonly<{
  auditEventId: string;
  workspaceId: string;
  teamId: string;
  startDate: string;
  endDate: string | null;
  shares: readonly Readonly<{ projectId: string; percentage: number; expectedRevision: number | null; revision: number }>[];
  expectedRevisions: readonly Readonly<{ projectId: string; validFrom: string; revision: number }>[];
  affected: AffectedCapacityReads;
}>;
export type AllocationReceipt = Readonly<{
  auditEventId: string;
  kind: "save" | "delete";
  workspaceId: string;
  teamId: string;
  allocationId: string;
  accountId: string;
  projectId: string;
  startDate: string;
  endDate: string;
  expectedRevision: number | null;
  allocation: Readonly<{
    weeklyRateUnit: "hours_per_week" | "percentage";
    weeklyRateValue: number;
    workType: "epic" | "story" | "task" | null;
    workId: string | null;
    revision: number;
  }> | null;
  affected: AffectedCapacityReads;
}>;
export type AvailabilityReceipt = Readonly<{
  auditEventId: string;
  kind: "save" | "delete";
  workspaceId: string;
  accountId: string;
  periodId: string;
  expectedRevision: number | null;
  period: Readonly<{ startDate: string; endDate: string; availabilityPercentage: number; revision: number }> | null;
  affectedIntervals: readonly DateInterval[];
  affected: AffectedCapacityReads;
}>;
export type WorkingWeekReceipt = Readonly<{
  auditEventId: string;
  workspaceId: string;
  standardWeekHours: number;
  expectedWorkspaceRevision: number;
  workspaceRevision: number;
  basisRevision: number;
  affected: AffectedCapacityReads;
}>;

export type WorkspaceCapacityScope = Readonly<{ actorId: string; workspaceId: string }>;
export type WorkingWeekReadDto = WorkspaceCapacityScope & Readonly<{
  standardWeekHours?: number;
  workspaceRevision?: number;
  basisRevision?: number;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;

export type CapacityReadOutcome<T, S> =
  | Readonly<{ classification: "allowed"; scope: S; value: T }>
  | Readonly<{ classification: "denied" | "unavailable" | "failed"; scope: S; error: unknown }>;
export type CapacityReadResult = CapacityReadOutcome<TeamCapacityDto, TeamCapacityScope>;
export type AllocationDetailScope = TeamIntervalScope & Readonly<{ allocationId: string }>;
export type AllocationDetailResult = CapacityReadOutcome<AllocationDetailDto, AllocationDetailScope>;
export type AllocationChoicesResult = CapacityReadOutcome<AllocationChoices, AllocationChoicesScope>;
export type ShareReadOutcome =
  | Readonly<{ classification: "confirmed"; scope: ShareScope; value: ShareReadDto }>
  | Readonly<{ classification: "denied" | "unavailable" | "failed"; scope: ShareScope; error: unknown }>;

export type TeamIntervalScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  teamId: string;
  interval: DateInterval;
}>;
export type AllocationDetailDto = Readonly<{
  actorId: string;
  workspaceId: string;
  teamId: string;
  interval: DateInterval;
  allocationId: string;
  accountId?: string;
  projectId?: string;
  startDate?: string;
  endDate?: string;
  weeklyRateUnit?: "hours_per_week" | "percentage";
  weeklyRateValue?: number;
  workType?: "epic" | "story" | "task" | null;
  workId?: string | null;
  revision?: number;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;

export type AllocationChoices = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  teamId: string;
  interval: DateInterval;
  allocationId: string | null;
  members: readonly Readonly<{ accountId: string; name: string }>[];
  projects: readonly Readonly<{ projectId: string; name: string }>[];
  work: readonly Readonly<{ type: "epic" | "story" | "task"; id: string; label: string; projectIds: readonly string[] }>[];
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;
export type AllocationChoicesScope = TeamIntervalScope & Readonly<{
  action: ScopedControlAccessBrowserProjection;
}>;

export type ShareScope = Readonly<{
  actorId: string;
  workspaceId: string;
  teamId: string;
  projectId?: string;
  interval?: Readonly<{ startDate: string; endDate: string | null }>;
}>;
export type EffectiveShareDto = Readonly<{
  projectId: string;
  percentage: number;
  validFrom: string;
  validTo: string | null;
  revision: number;
}>;
export type ShareReadDto = ShareScope & Readonly<{
  associations: readonly Readonly<{ teamId: string; projectId: string }>[];
  shares: readonly EffectiveShareDto[];
  complete: boolean;
  snapshotComplete: boolean;
  teamRevision?: number;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;
export type ShareChangeDto = Readonly<{
  validFrom: string;
  validTo: string | null;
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
export type AvailabilitySaveDto = Readonly<{
  periodId?: string;
  revision?: number;
  startDate: string;
  endDate: string;
  availabilityPercentage: number;
}>;
export type WorkAllocationSubmission = Readonly<{
  accountId: string;
  projectId: string;
  startDate: string;
  endDate: string;
  weeklyRateUnit: "hours_per_week" | "percentage";
  weeklyRateValue: number;
  workType: "epic" | "story" | "task" | null;
  workId: string | null;
}> &
  (
    | Readonly<{ allocationId?: never; revision?: never }>
    | Readonly<{ allocationId: string; revision: number }>
  );

function validateDate(value: string): void {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) {
    throw new TypeError("Expected an ISO calendar date");
  }
  const date = new Date(`${value}T00:00:00.000Z`);
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) {
    throw new TypeError("Invalid calendar date");
  }
}

function validateInterval(interval: DateInterval): void {
  validateDate(interval.startDate);
  validateDate(interval.endDate);
  if (interval.startDate > interval.endDate) {
    throw new TypeError("Start date must not follow end date");
  }
}

function validatePercentage(value: number): void {
  if (!Number.isFinite(value) || value < 0 || value > 100) {
    throw new TypeError("Percentage must be between 0 and 100");
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function validRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function validControl(value: unknown, actorId: string, workspaceId: string): value is ScopedControlAccessBrowserProjection {
  return record(value) && value.actorId === actorId && value.workspaceId === workspaceId &&
    typeof value.resourceId === "string" && value.resourceId.length > 0 &&
    typeof value.action === "string" && value.action.length > 0 &&
    (value.field === null || typeof value.field === "string") &&
    (value.relationship === null || typeof value.relationship === "string") &&
    (value.decision === "allowed" || value.decision === "denied" || value.decision === "unavailable") &&
    (value.resourceRevision === null || validRevision(value.resourceRevision)) &&
    (value.workflowRevision === null || validRevision(value.workflowRevision)) &&
    Array.isArray(value.permittedWorkflowDestinations) &&
    value.permittedWorkflowDestinations.every((item) =>
      item === "backlog" || item === "in_progress" || item === "review" || item === "done");
}

function nonnegative(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function validAuditEvent(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value === value.trim();
}

function nullableNumber(value: unknown): value is number | null {
  return value === null || nonnegative(value);
}

function validDateValue(value: unknown): value is string {
  if (typeof value !== "string") return false;
  try { validateDate(value); return true; } catch { return false; }
}

function validInterval(value: unknown): boolean {
  if (!record(value) || typeof value.startDate !== "string" || typeof value.endDate !== "string") return false;
  try {
    validateInterval({ startDate: value.startDate, endDate: value.endDate });
    return true;
  } catch {
    return false;
  }
}

function validAffected(value: unknown): value is AffectedCapacityReads {
  return record(value) && Array.isArray(value.shares) && value.shares.every((share) => {
    if (!record(share) || typeof share.teamId !== "string" || !share.teamId ||
        typeof share.projectId !== "string" || !share.projectId || typeof share.startDate !== "string" ||
        (share.endDate !== null && typeof share.endDate !== "string")) return false;
    try {
      validateDate(share.startDate);
      if (typeof share.endDate === "string") validateInterval({ startDate: share.startDate, endDate: share.endDate });
      return true;
    } catch { return false; }
  }) && Array.isArray(value.teamIntervals) && value.teamIntervals.every((item) =>
    record(item) && typeof item.teamId === "string" && !!item.teamId && validInterval(item)) &&
    Array.isArray(value.sprintHours) && value.sprintHours.every((item) =>
      record(item) && typeof item.projectId === "string" && !!item.projectId &&
      typeof item.sprintId === "string" && !!item.sprintId);
}

function validAvailability(value: unknown): value is CapacityAvailabilityDto {
  return record(value) && validInterval(value) && nonnegative(value.percentage) &&
    value.percentage <= 100 && nullableNumber(value.weeklyAvailableHours) &&
    typeof value.revision === "number" && Number.isSafeInteger(value.revision) && value.revision >= 0;
}

function validAllocation(value: unknown): value is CapacityAllocationDto {
  return record(value) && validInterval(value) && typeof value.id === "string" && !!value.id &&
    typeof value.projectId === "string" && !!value.projectId &&
    (value.weeklyRateUnit === "hours_per_week" || value.weeklyRateUnit === "percentage") &&
    nonnegative(value.weeklyRateValue);
}

function validMember(value: unknown): value is CapacityMemberDto {
  return record(value) && typeof value.accountId === "string" && !!value.accountId &&
    (value.name === undefined || typeof value.name === "string") &&
    (value.availabilityPercentage === undefined || value.availabilityPercentage === null ||
      (nonnegative(value.availabilityPercentage) && value.availabilityPercentage <= 100)) &&
    nullableNumber(value.scheduledHours) && nullableNumber(value.availableHours) && nullableNumber(value.defaultWeeklyHours) &&
    (value.projectHours === null || (Array.isArray(value.projectHours) && value.projectHours.every((item: unknown) =>
      record(item) && typeof item.projectId === "string" && !!item.projectId &&
      (item.name === undefined || typeof item.name === "string") && nonnegative(item.scheduledHours)))) &&
    (value.availabilityOverrides === null ||
      (Array.isArray(value.availabilityOverrides) && value.availabilityOverrides.every(validAvailability))) &&
    typeof value.allocationsComplete === "boolean" && (value.allocations === null ||
      (Array.isArray(value.allocations) && value.allocations.every(validAllocation)));
}

function validCommon(value: Record<string, unknown>): boolean {
  return typeof value.actorId === "string" && !!value.actorId &&
    typeof value.workspaceId === "string" && !!value.workspaceId &&
    typeof value.teamId === "string" && !!value.teamId && validInterval(value.interval) &&
    Array.isArray(value.unresolvedInputs) && value.unresolvedInputs.every((item) => typeof item === "string");
}

function validTeam(value: unknown): value is TeamCapacityDto {
  return record(value) && validCommon(value) && nullableNumber(value.scheduledHours) &&
    Array.isArray(value.members) && value.members.every(validMember) && typeof value.membersComplete === "boolean" &&
    (value.teamRevision === undefined || validRevision(value.teamRevision)) &&
    (value.controls === undefined || (Array.isArray(value.controls) &&
      value.controls.every((control) => validControl(control, value.actorId as string, value.workspaceId as string))));
}

function validSprint(value: unknown): value is SprintCapacityDto {
  return record(value) && validCommon(value) && typeof value.projectId === "string" && !!value.projectId &&
    typeof value.sprintId === "string" && !!value.sprintId && nullableNumber(value.teamScheduledHours) &&
    nullableNumber(value.projectScheduledHours) && nullableNumber(value.percentage);
}

export class CapacityHttpError extends Error {
  constructor(readonly status: number) {
    super(`Capacity request failed with HTTP ${status}`);
    this.name = "CapacityHttpError";
  }
}

export class CapacityInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  async readShares(scope: ShareScope): Promise<ShareReadOutcome> {
    const origin = { ...scope, ...(scope.interval === undefined ? {} : { interval: { ...scope.interval } }) };
    const query = new URLSearchParams();
    if (origin.projectId !== undefined) query.set("projectId", origin.projectId);
    if (origin.interval !== undefined) {
      validateDate(origin.interval.startDate);
      query.set("startDate", origin.interval.startDate);
      if (origin.interval.endDate !== null) {
        validateInterval({ startDate: origin.interval.startDate, endDate: origin.interval.endDate });
        query.set("endDate", origin.interval.endDate);
      }
    }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/teams/${encodeURIComponent(origin.teamId)}/project-shares${query.size ? `?${query}` : ""}`;
    const result = await this.readProjection(path, origin, (value) => {
      if (!record(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
          value.teamId !== origin.teamId || value.projectId !== origin.projectId ||
          (origin.interval === undefined ? value.interval !== undefined :
            !record(value.interval) || value.interval.startDate !== origin.interval.startDate ||
            value.interval.endDate !== origin.interval.endDate) ||
          typeof value.complete !== "boolean" || typeof value.snapshotComplete !== "boolean" ||
          (value.complete && !value.snapshotComplete) || (value.teamRevision !== undefined && !validRevision(value.teamRevision)) ||
          !Array.isArray(value.associations) || !value.associations.every((association) =>
            record(association) && association.teamId === origin.teamId &&
            typeof association.projectId === "string" && !!association.projectId) ||
          !Array.isArray(value.shares) || !value.shares.every((share) => {
            if (!record(share) || typeof share.projectId !== "string" || !share.projectId ||
                !nonnegative(share.percentage) || share.percentage > 100 ||
                typeof share.validFrom !== "string" || !validRevision(share.revision) ||
                (share.validTo !== null && typeof share.validTo !== "string")) return false;
            try {
              validateDate(share.validFrom);
              if (typeof share.validTo === "string") validateInterval({ startDate: share.validFrom, endDate: share.validTo });
              return true;
            } catch { return false; }
          }) || !Array.isArray(value.controls) ||
          !value.controls.every((control) => validControl(control, origin.actorId, origin.workspaceId) &&
            control.action === "capacity_share_update" && control.resourceId === origin.teamId &&
            (control.decision !== "allowed" || (value.teamRevision !== undefined && control.resourceRevision === value.teamRevision)))) return undefined;
      return value as ShareReadDto;
    });
    return result.classification === "allowed" ? { ...result, classification: "confirmed" } : result;
  }

  async share(
    scope: Omit<ShareScope, "interval">,
    change: ShareChangeDto,
  ): Promise<CapacityMutationOutcome<ShareReceipt>> {
    const origin = { ...scope };
    const snapshot = { ...change, shares: change.shares.map((item) => ({ ...item })),
      expectedRevisions: change.expectedRevisions.map((item) => ({ ...item })) };
    try {
      validateDate(snapshot.validFrom);
      if (snapshot.validTo !== null) validateInterval({ startDate: snapshot.validFrom, endDate: snapshot.validTo });
      const projectIds = new Set<string>();
      for (const share of snapshot.shares) {
        if (!share.projectId || projectIds.has(share.projectId)) throw new TypeError("Share Projects must be distinct");
        projectIds.add(share.projectId);
        validatePercentage(share.percentage);
      }
      if (projectIds.size === 0 || (origin.projectId !== undefined && !projectIds.has(origin.projectId))) {
        throw new TypeError("The selected Project must be in the share set");
      }
      const identities = new Set<string>();
      for (const expected of snapshot.expectedRevisions) {
        validateDate(expected.validFrom);
        if (!expected.projectId || !validRevision(expected.revision)) throw new TypeError("Invalid expected share revision");
        const identity = JSON.stringify([expected.projectId, expected.validFrom]);
        if (identities.has(identity)) throw new TypeError("Expected share identities must be distinct");
        identities.add(identity);
      }
    } catch (error) { return { classification: "rejected", error }; }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/teams/${encodeURIComponent(origin.teamId)}/project-shares`;
    return this.mutate(origin, path, "PUT", snapshot, (value) => {
      if (!record(value) || !validAuditEvent(value.auditEventId) || value.workspaceId !== origin.workspaceId || value.teamId !== origin.teamId ||
          value.startDate !== snapshot.validFrom || value.endDate !== snapshot.validTo ||
          !Array.isArray(value.expectedRevisions) || value.expectedRevisions.length !== snapshot.expectedRevisions.length ||
          !value.expectedRevisions.every((item) => record(item) && snapshot.expectedRevisions.some((expected) =>
            item.projectId === expected.projectId && item.validFrom === expected.validFrom && item.revision === expected.revision)) ||
          new Set(value.expectedRevisions.map((item) => JSON.stringify([item.projectId, item.validFrom]))).size !== snapshot.expectedRevisions.length ||
          !Array.isArray(value.shares) || value.shares.length !== snapshot.shares.length ||
          !value.shares.every((share) => record(share) && typeof share.projectId === "string" &&
            snapshot.shares.some((item) => item.projectId === share.projectId && item.percentage === share.percentage) &&
            validRevision(share.revision) && (() => {
              const expected = snapshot.expectedRevisions.filter((item) => item.projectId === share.projectId);
              return expected.length === 0 ? share.expectedRevision === null :
                validRevision(share.expectedRevision) &&
                expected.some((item) => item.revision === share.expectedRevision) && share.revision > share.expectedRevision;
            })()) ||
          new Set(value.shares.map((share) => share.projectId)).size !== snapshot.shares.length ||
          !validAffected(value.affected)) return undefined;
      return value as ShareReceipt;
    });
  }

  async readSprintCapacity(scope: {
    actorId: string;
    workspaceId: string;
    projectId: string;
    sprintId: string;
  }): Promise<SprintCapacityDto> {
    const origin = { ...scope };
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/projects/${encodeURIComponent(origin.projectId)}/sprints/${encodeURIComponent(origin.sprintId)}/scheduled-capacity`;
    const value = await this.readCapacity(path);
    if (!validSprint(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
        value.projectId !== origin.projectId || value.sprintId !== origin.sprintId) {
      throw new Error("Sprint capacity response does not match the requested scope");
    }
    return value;
  }

  private async readCapacity(path: string): Promise<unknown> {
    const outcome = await this.client.request(new Request(new URL(path, window.location.origin), {
      method: "GET", headers: { Accept: "application/json" },
    }));
    if (outcome.kind === "transport-error") throw new Error("Capacity request failed", { cause: outcome.error });
    if (!outcome.response.ok) throw new CapacityHttpError(outcome.status);
    return outcome.response.json() as Promise<unknown>;
  }

  private async readProjection<T, S>(
    path: string,
    scope: S,
    decode: (value: unknown) => T | undefined,
  ): Promise<CapacityReadOutcome<T, S>> {
    try {
      const outcome = await this.client.request(new Request(new URL(path, window.location.origin), {
        method: "GET", headers: { Accept: "application/json" },
      }));
      if (outcome.kind === "transport-error") {
        return { classification: "failed", scope, error: outcome.error };
      }
      if (!outcome.response.ok) {
        const classification = outcome.classification === "denied" ? "denied" :
          outcome.classification === "unavailable" ? "unavailable" : "failed";
        return { classification, scope, error: new CapacityHttpError(outcome.status) };
      }
      const value = decode(await outcome.response.json());
      return value === undefined
        ? { classification: "failed", scope, error: new Error("Invalid capacity response") }
        : { classification: "allowed", scope, value };
    } catch (error) {
      return { classification: "failed", scope, error };
    }
  }

  async readAvailability(scope: MemberScope): Promise<CapacityReadOutcome<AvailabilityReadDto, MemberScope>> {
    const origin = { ...scope };
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/accounts/${encodeURIComponent(origin.accountId)}/availability-periods`;
    return this.readProjection(path, origin, (value) => {
      if (!record(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
          value.accountId !== origin.accountId || typeof value.complete !== "boolean" ||
          (value.accountRevision !== undefined && !validRevision(value.accountRevision)) || !Array.isArray(value.periods) ||
          !value.periods.every((period) => record(period) && typeof period.id === "string" && !!period.id &&
            period.accountId === origin.accountId &&
            (period.startDate === undefined || validDateValue(period.startDate)) &&
            (period.endDate === undefined || validDateValue(period.endDate)) &&
            (period.startDate === undefined || period.endDate === undefined || validInterval(period)) &&
            (period.availabilityPercentage === undefined || (nonnegative(period.availabilityPercentage) && period.availabilityPercentage <= 100)) &&
            (period.revision === undefined || validRevision(period.revision))) ||
          (value.complete && value.periods.some((period) => !record(period) || period.startDate === undefined ||
            period.endDate === undefined || period.availabilityPercentage === undefined || period.revision === undefined)) ||
          new Set(value.periods.map((period) => record(period) ? period.id : null)).size !== value.periods.length ||
          !Array.isArray(value.controls) || !value.controls.every((control) => {
            if (!validControl(control, origin.actorId, origin.workspaceId)) return false;
            if (control.action === "capacity_availability_create") return control.resourceId === origin.accountId &&
              (control.decision !== "allowed" || (value.accountRevision !== undefined && control.resourceRevision === value.accountRevision));
            if (!["capacity_availability_update", "capacity_availability_delete"].includes(control.action) || !Array.isArray(value.periods)) return false;
            const period = value.periods.find((entry: unknown) => record(entry) && entry.id === control.resourceId);
            return record(period) && (control.decision !== "allowed" ||
              (period.revision !== undefined && control.resourceRevision === period.revision));
          })) return undefined;
      return value as AvailabilityReadDto;
    });
  }

  async saveAvailability(
    scope: MemberScope,
    change: AvailabilitySaveDto,
  ): Promise<CapacityMutationOutcome<AvailabilityReceipt>> {
    const origin = { ...scope };
    const snapshot = { ...change };
    try {
      validateInterval(snapshot);
      validatePercentage(snapshot.availabilityPercentage);
      if ((snapshot.periodId === undefined) !== (snapshot.revision === undefined) ||
          (snapshot.periodId !== undefined && (!snapshot.periodId || !validRevision(snapshot.revision)))) {
        throw new TypeError("An availability update requires both period ID and revision");
      }
    } catch (error) { return { classification: "rejected", error }; }
    const root = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/accounts/${encodeURIComponent(origin.accountId)}/availability-periods`;
    const path = snapshot.periodId === undefined ? root : `${root}/${encodeURIComponent(snapshot.periodId)}`;
    const body = {
      startDate: snapshot.startDate, endDate: snapshot.endDate,
      availabilityPercentage: snapshot.availabilityPercentage,
      ...(snapshot.revision === undefined ? {} : { revision: snapshot.revision }),
    };
    return this.mutate(origin, path, snapshot.periodId === undefined ? "POST" : "PATCH", body, (value) => {
      if (!this.validAvailabilityReceipt(value, origin, "save", snapshot.periodId, snapshot.revision ?? null) ||
          value.period === null || value.period.startDate !== snapshot.startDate || value.period.endDate !== snapshot.endDate ||
          value.period.availabilityPercentage !== snapshot.availabilityPercentage ||
          (snapshot.revision !== undefined && value.period.revision <= snapshot.revision) ||
          !value.affectedIntervals.some((interval) => interval.startDate <= snapshot.startDate && interval.endDate >= snapshot.endDate)) return undefined;
      return value;
    });
  }

  async deleteAvailability(
    scope: MemberScope,
    change: { periodId: string; revision: number },
  ): Promise<CapacityMutationOutcome<AvailabilityReceipt>> {
    const origin = { ...scope };
    const snapshot = { ...change };
    if (!snapshot.periodId || !validRevision(snapshot.revision)) {
      return { classification: "rejected", error: new TypeError("A period ID and revision are required") };
    }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/accounts/${encodeURIComponent(origin.accountId)}/availability-periods/${encodeURIComponent(snapshot.periodId)}`;
    return this.mutate(origin, path, "DELETE", { revision: snapshot.revision }, (value) =>
      this.validAvailabilityReceipt(value, origin, "delete", snapshot.periodId, snapshot.revision) && value.period === null
        ? value : undefined);
  }

  private validAvailabilityReceipt(
    value: unknown, origin: MemberScope, kind: "save" | "delete", periodId: string | undefined, revision: number | null,
  ): value is AvailabilityReceipt {
    return record(value) && validAuditEvent(value.auditEventId) && value.kind === kind && value.workspaceId === origin.workspaceId &&
      value.accountId === origin.accountId && typeof value.periodId === "string" && !!value.periodId &&
      (periodId === undefined || value.periodId === periodId) && value.expectedRevision === revision &&
      Array.isArray(value.affectedIntervals) && value.affectedIntervals.length > 0 && value.affectedIntervals.every(validInterval) &&
      validAffected(value.affected) && (value.period === null ||
        (record(value.period) && validInterval(value.period) && nonnegative(value.period.availabilityPercentage) &&
          value.period.availabilityPercentage <= 100 && validRevision(value.period.revision)));
  }

  async readWorkingWeek(scope: WorkspaceCapacityScope): Promise<CapacityReadOutcome<WorkingWeekReadDto, WorkspaceCapacityScope>> {
    const origin = { ...scope };
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/working-week`;
    return this.readProjection(path, origin, (value) => {
      if (!record(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
          !Array.isArray(value.controls) ||
          !value.controls.every((control) => validControl(control, origin.actorId, origin.workspaceId)) ||
          (value.standardWeekHours !== undefined && !nonnegative(value.standardWeekHours)) ||
          ((value.workspaceRevision !== undefined || value.basisRevision !== undefined) &&
            (!validRevision(value.workspaceRevision) || value.workspaceRevision !== value.basisRevision))) {
        return undefined;
      }
      return value as WorkingWeekReadDto;
    });
  }

  private async mutate<T>(
    scope: WorkspaceCapacityScope & Readonly<{ sessionId?: string }>,
    path: string,
    method: "POST" | "PUT" | "PATCH" | "DELETE",
    body: unknown,
    decode: (value: unknown) => T | undefined,
  ): Promise<CapacityMutationOutcome<T>> {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || context.actorId !== scope.actorId || context.workspaceId !== scope.workspaceId ||
        (scope.sessionId !== undefined && context.sessionId !== scope.sessionId) ||
        !this.client.isCurrentConfirmedContext(context)) {
      return { classification: "failed", error: new Error("Capacity change context is no longer current") };
    }
    let outcome: Awaited<ReturnType<SharedApiClient["request"]>>;
    try {
      const request = new Request(new URL(path, window.location.origin), {
        method, headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      outcome = await this.client.request(request);
    } catch (error) {
      return { classification: "failed", error };
    }
    if (outcome === null) return { classification: "failed", error: new Error("Request was not dispatched") };
    if (outcome.kind === "transport-error") return { classification: "uncertain", error: outcome.error };
    if (!outcome.response.ok) {
      const classification = outcome.classification === "conflict" ? "stale" :
        outcome.status >= 500 ? "uncertain" : outcome.status >= 400 && outcome.status < 500 ? "rejected" : "failed";
      return { classification, error: new CapacityHttpError(outcome.status) };
    }
    try {
      const value = decode(await outcome.response.json());
      if (value === undefined || !this.client.isCurrentConfirmedContext(context)) {
        return { classification: "uncertain", error: new Error("Capacity receipt or context could not be confirmed") };
      }
      return { classification: "confirmed", receipt: value };
    } catch (error) {
      return { classification: "uncertain", error };
    }
  }

  async saveWorkingWeek(
    scope: WorkspaceCapacityScope,
    change: { standardWeekHours: number; revision: number },
  ): Promise<CapacityMutationOutcome<WorkingWeekReceipt>> {
    const origin = { ...scope };
    const snapshot = { ...change };
    if (!nonnegative(snapshot.standardWeekHours) || !validRevision(snapshot.revision)) {
      return { classification: "rejected", error: new TypeError("Invalid working-week hours or revision") };
    }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/working-week`;
    return this.mutate(origin, path, "PUT", snapshot, (value) => {
      if (!record(value) || !validAuditEvent(value.auditEventId) || value.workspaceId !== origin.workspaceId ||
          value.standardWeekHours !== snapshot.standardWeekHours || value.expectedWorkspaceRevision !== snapshot.revision ||
          !validRevision(value.workspaceRevision) || value.workspaceRevision <= snapshot.revision ||
          value.basisRevision !== value.workspaceRevision || !validAffected(value.affected)) return undefined;
      return value as WorkingWeekReceipt;
    });
  }

  async readScheduledCapacity(scope: TeamCapacityScope): Promise<CapacityReadResult> {
    const origin = { ...scope, interval: { ...scope.interval } };
    validateInterval(origin.interval);
    const query = new URLSearchParams({ startDate: origin.interval.startDate, endDate: origin.interval.endDate });
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/teams/${encodeURIComponent(origin.teamId)}/scheduled-capacity?${query}`;
    return this.readProjection(path, origin, (value) =>
      validTeam(value) && value.actorId === origin.actorId && value.workspaceId === origin.workspaceId &&
      value.teamId === origin.teamId && value.interval.startDate === origin.interval.startDate &&
      value.interval.endDate === origin.interval.endDate ? value : undefined);
  }

  async readAllocation(
    scope: TeamIntervalScope,
    allocationId: string,
  ): Promise<AllocationDetailResult> {
    const origin = { ...scope, interval: { ...scope.interval }, allocationId };
    validateInterval(origin.interval);
    if (!allocationId) throw new TypeError("An allocation ID is required");
    if (!this.client.isCurrentConfirmedContext(origin)) {
      return { classification: "failed", scope: origin, error: new Error("Allocation context is no longer current") };
    }
    const query = new URLSearchParams(origin.interval);
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/teams/${encodeURIComponent(origin.teamId)}/allocations/${encodeURIComponent(allocationId)}?${query}`;
    const result = await this.readProjection(path, origin, (value) => {
      if (!record(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
          value.teamId !== origin.teamId || value.allocationId !== allocationId || !record(value.interval) ||
          value.interval.startDate !== origin.interval.startDate || value.interval.endDate !== origin.interval.endDate ||
          (value.accountId !== undefined && (typeof value.accountId !== "string" || !value.accountId)) ||
          (value.projectId !== undefined && (typeof value.projectId !== "string" || !value.projectId)) ||
          (value.startDate !== undefined && !validDateValue(value.startDate)) ||
          (value.endDate !== undefined && !validDateValue(value.endDate)) ||
          (value.startDate !== undefined && value.endDate !== undefined && !validInterval(value)) ||
          (value.weeklyRateUnit !== undefined && value.weeklyRateUnit !== "hours_per_week" && value.weeklyRateUnit !== "percentage") ||
          (value.weeklyRateValue !== undefined && !nonnegative(value.weeklyRateValue)) ||
          !((value.workType === undefined && value.workId === undefined) || (value.workType === null && value.workId === null) ||
            ((value.workType === "epic" || value.workType === "story" || value.workType === "task") &&
              typeof value.workId === "string" && !!value.workId)) ||
          (value.revision !== undefined && !validRevision(value.revision)) || !Array.isArray(value.controls) ||
          !value.controls.every((control) => validControl(control, origin.actorId, origin.workspaceId) &&
            control.resourceId === allocationId && ["capacity_allocation_update", "capacity_allocation_delete"].includes(control.action) &&
            (control.decision !== "allowed" || (value.revision !== undefined && control.resourceRevision === value.revision)))) return undefined;
      return value as AllocationDetailDto;
    });
    return this.client.isCurrentConfirmedContext(origin) ? result :
      { classification: "failed", scope: origin, error: new Error("Allocation context changed during the read") };
  }

  async readAllocationChoices(
    scope: TeamIntervalScope,
    action: ScopedControlAccessBrowserProjection,
  ): Promise<AllocationChoicesResult> {
    const origin = { ...scope, interval: { ...scope.interval }, action: { ...action,
      permittedWorkflowDestinations: Array.isArray(action.permittedWorkflowDestinations)
        ? [...action.permittedWorkflowDestinations] : action.permittedWorkflowDestinations } };
    try { validateInterval(origin.interval); }
    catch (error) { return { classification: "failed", scope: origin, error }; }
    if (!this.client.isCurrentConfirmedContext(origin)) {
      return { classification: "failed", scope: origin, error: new Error("Allocation context is no longer current") };
    }
    const sourceAction = origin.action;
    const create = sourceAction.action === "capacity_allocation_create" && sourceAction.resourceId === origin.teamId;
    const update = sourceAction.action === "capacity_allocation_update" && sourceAction.resourceId.length > 0;
    if (!validControl(sourceAction, origin.actorId, origin.workspaceId) || (!create && !update) ||
        sourceAction.field !== null || sourceAction.relationship !== null) {
      return { classification: "failed", scope: origin, error: new Error("Allocation action is invalid") };
    }
    if (sourceAction.decision !== "allowed") return { classification: sourceAction.decision, scope: origin,
      error: new Error("Allocation action is denied or unavailable") };
    if (!validRevision(sourceAction.resourceRevision)) return { classification: "failed", scope: origin,
      error: new Error("Allocation action revision is stale") };
    const query = new URLSearchParams(origin.interval);
    const allocationId = update ? sourceAction.resourceId : null;
    if (allocationId !== null) query.set("allocationId", allocationId);
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/teams/${encodeURIComponent(origin.teamId)}/allocation-choices?${query}`;
    const result = await this.readProjection(path, origin, (value) => {
      if (!record(value) || value.actorId !== origin.actorId || value.sessionId !== origin.sessionId ||
          value.workspaceId !== origin.workspaceId || value.teamId !== origin.teamId ||
          value.allocationId !== allocationId || !record(value.interval) ||
          value.interval.startDate !== origin.interval.startDate || value.interval.endDate !== origin.interval.endDate ||
          !Array.isArray(value.members) || !value.members.every((member) => record(member) &&
            typeof member.accountId === "string" && !!member.accountId && typeof member.name === "string") ||
          !Array.isArray(value.projects) || !value.projects.every((project) => record(project) &&
            typeof project.projectId === "string" && !!project.projectId && typeof project.name === "string") ||
          !Array.isArray(value.work) || !value.work.every((item) => record(item) &&
            typeof item.type === "string" && ["epic", "story", "task"].includes(item.type) && typeof item.id === "string" && !!item.id &&
            typeof item.label === "string" && Array.isArray(item.projectIds) && item.projectIds.length > 0 &&
            item.projectIds.every((projectId: unknown) => typeof projectId === "string" &&
              Array.isArray(value.projects) && value.projects.some((project: unknown) => record(project) && project.projectId === projectId))) ||
          new Set(value.members.map((member) => record(member) ? member.accountId : null)).size !== value.members.length ||
          new Set(value.projects.map((project) => record(project) ? project.projectId : null)).size !== value.projects.length ||
          new Set(value.work.map((item) => record(item) ? JSON.stringify([item.type, item.id]) : null)).size !== value.work.length ||
          !Array.isArray(value.controls) || !value.controls.every((control) => validControl(control, origin.actorId, origin.workspaceId) &&
            control.action === sourceAction.action && control.resourceId === sourceAction.resourceId &&
            control.relationship === null) ||
          value.controls.filter((control) => validControl(control, origin.actorId, origin.workspaceId) && control.field === null).length !== 1 ||
          new Set(value.controls.map((control) => validControl(control, origin.actorId, origin.workspaceId) ? control.field : undefined)).size !== value.controls.length) return undefined;
      return value as AllocationChoices;
    });
    if (!this.client.isCurrentConfirmedContext(origin)) return { classification: "failed", scope: origin,
      error: new Error("Allocation context changed during the read") };
    if (result.classification !== "allowed") return result;
    const control = result.value.controls.find(item => item.field === null);
    if (control === undefined) return { classification: "failed", scope: origin, error: new Error("Allocation action is missing") };
    if (control.decision !== "allowed") return { classification: control.decision, scope: origin,
      error: new Error("Allocation action is denied or unavailable") };
    if (result.value.controls.some(item => item.decision === "allowed" && item.resourceRevision !== sourceAction.resourceRevision))
      return { classification: "failed", scope: origin, error: new Error("Allocation action revision changed") };
    return result;
  }

  async saveWorkAllocation(
    scope: TeamIntervalScope,
    submission: WorkAllocationSubmission,
  ): Promise<CapacityMutationOutcome<AllocationReceipt>> {
    const origin = { ...scope, interval: { ...scope.interval } };
    const snapshot = { ...submission };
    try {
      validateInterval(origin.interval);
      validateInterval(snapshot);
      if (!snapshot.accountId || !snapshot.projectId || !nonnegative(snapshot.weeklyRateValue) ||
          (snapshot.weeklyRateUnit !== "hours_per_week" && snapshot.weeklyRateUnit !== "percentage") ||
          !((snapshot.workType === null && snapshot.workId === null) ||
            ((snapshot.workType === "epic" || snapshot.workType === "story" || snapshot.workType === "task") &&
              typeof snapshot.workId === "string" && !!snapshot.workId)) ||
          ((snapshot.allocationId === undefined) !== (snapshot.revision === undefined)) ||
          (snapshot.allocationId !== undefined && (!snapshot.allocationId || !validRevision(snapshot.revision)))) {
        throw new TypeError("Invalid allocation submission");
      }
    } catch (error) { return { classification: "rejected", error }; }
    const root = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/teams/${encodeURIComponent(origin.teamId)}/allocations`;
    const path = snapshot.allocationId === undefined ? root : `${root}/${encodeURIComponent(snapshot.allocationId)}`;
    const body = {
      accountId: snapshot.accountId, projectId: snapshot.projectId,
      startDate: snapshot.startDate, endDate: snapshot.endDate,
      weeklyRateUnit: snapshot.weeklyRateUnit, weeklyRateValue: snapshot.weeklyRateValue,
      workType: snapshot.workType, workId: snapshot.workId,
      ...(snapshot.revision === undefined ? {} : { revision: snapshot.revision }),
    };
    return this.mutate(origin, path, snapshot.allocationId === undefined ? "POST" : "PATCH", body, (value) => {
      if (!this.validAllocationReceipt(value, origin, "save", snapshot.allocationId, snapshot.revision ?? null) ||
          value.accountId !== snapshot.accountId || value.projectId !== snapshot.projectId ||
          value.startDate !== snapshot.startDate || value.endDate !== snapshot.endDate || value.allocation === null ||
          value.allocation.weeklyRateUnit !== snapshot.weeklyRateUnit || value.allocation.weeklyRateValue !== snapshot.weeklyRateValue ||
          value.allocation.workType !== snapshot.workType || value.allocation.workId !== snapshot.workId ||
          (snapshot.revision !== undefined && value.allocation.revision <= snapshot.revision)) return undefined;
      return value;
    });
  }

  async deleteWorkAllocation(
    scope: TeamIntervalScope,
    allocationId: string,
    revision: number,
  ): Promise<CapacityMutationOutcome<AllocationReceipt>> {
    const origin = { ...scope, interval: { ...scope.interval } };
    try {
      validateInterval(origin.interval);
      if (!allocationId || !validRevision(revision)) throw new TypeError("An allocation ID and revision are required");
    } catch (error) { return { classification: "rejected", error }; }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/teams/${encodeURIComponent(origin.teamId)}/allocations/${encodeURIComponent(allocationId)}`;
    return this.mutate(origin, path, "DELETE", { revision }, (value) =>
      this.validAllocationReceipt(value, origin, "delete", allocationId, revision) && value.allocation === null &&
      value.startDate <= origin.interval.endDate && origin.interval.startDate <= value.endDate ? value : undefined);
  }

  private validAllocationReceipt(
    value: unknown, origin: TeamIntervalScope, kind: "save" | "delete", allocationId: string | undefined, revision: number | null,
  ): value is AllocationReceipt {
    if (!record(value) || !validAuditEvent(value.auditEventId) || value.kind !== kind || value.workspaceId !== origin.workspaceId || value.teamId !== origin.teamId ||
        typeof value.allocationId !== "string" || !value.allocationId ||
        (allocationId !== undefined && value.allocationId !== allocationId) || value.expectedRevision !== revision ||
        typeof value.accountId !== "string" || !value.accountId || typeof value.projectId !== "string" || !value.projectId ||
        !validInterval(value) || !validAffected(value.affected)) return false;
    if (value.allocation === null) return true;
    const allocation = value.allocation;
    return record(allocation) && (allocation.weeklyRateUnit === "hours_per_week" || allocation.weeklyRateUnit === "percentage") &&
      nonnegative(allocation.weeklyRateValue) && validRevision(allocation.revision) &&
      ((allocation.workType === null && allocation.workId === null) ||
        ((allocation.workType === "epic" || allocation.workType === "story" || allocation.workType === "task") &&
          typeof allocation.workId === "string" && !!allocation.workId));
  }

}

// 
