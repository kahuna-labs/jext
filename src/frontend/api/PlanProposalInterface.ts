import { SharedApiClient } from "./SharedApiClient";
import { RequestTransportError } from "./ApiResponseOutcomeInterpreter";
import { proposalReceiptMatchesIntent } from "./recoverableCommandContracts";
import type { ProposalCommandEnvelope } from "./recoverableCommandContracts";
import { isControl, parseWorkItem } from "./DeliveryScopeInterface";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type { OperationOutcomeTransportResponse, ProposalCommandTransportReceipt } from "./operationSchemas";
import type { WorkItemTransportProjection } from "./workSchemas";
import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";
import type { ClientResult } from "./ProductBacklogInterface";
import type { HandoffProjectsTransportResponse } from "./productContracts";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { CanonicalWorkItemBrowserProjection, CurrentStoryProposalBrowserProjection, ScopedControlAccessBrowserProjection } from "../models/browserProjections";

export type AvailableWorkRequest = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string | null;
  initiativeId?: string;
  epicId?: string;
  search: string;
  // The calendar interval belongs to the caller's local Plan scope, not the
  // available-work wire query (PlanningAvailableWorkQuery).
  startDate?: string;
  endDate?: string;
  filters?: Readonly<Record<string, BrowserJsonValue>>;
  collection?: string;
  pageSize?: number;
  continuation?: string;
}>;

export type AvailableWorkPage = Readonly<{
  entries: readonly Readonly<{
    item: CanonicalWorkItemBrowserProjection;
    proposalSources?: readonly Readonly<{ projectId: string; control: ScopedControlAccessBrowserProjection; projectControl: ScopedControlAccessBrowserProjection }>[];
    rank?: string | number | null;
    proposal?: (CurrentStoryProposalBrowserProjection & Readonly<{
      eligible: boolean | null;
      projectRevision?: number;
      sprintRevision?: number;
    }>) | null;
  }>[];
  complete: boolean;
  continuation: string | null;
}>;

class PlanningReadError extends Error {
  constructor(readonly status: number) {
    super(`Planning work read failed with HTTP ${status}`);
  }
}

type IdentityOrigin = Readonly<{ actorId: string; sessionId: string; workspaceId: string }>;

function assertPlanningIdentity(origin: IdentityOrigin): void {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (current === null || current.actorId !== origin.actorId ||
      current.sessionId !== origin.sessionId || current.workspaceId !== origin.workspaceId) {
    throw new Error("The planning identity is no longer current");
  }
}

function sameJson(left: unknown, right: unknown): boolean {
  if (Array.isArray(left) || Array.isArray(right)) {
    return Array.isArray(left) && Array.isArray(right) && left.length === right.length &&
      left.every((value, index) => sameJson(value, right[index]));
  }
  if (isRecord(left) || isRecord(right)) {
    return isRecord(left) && isRecord(right) && Object.keys(left).length === Object.keys(right).length &&
      Object.keys(left).every((key) => Object.hasOwn(right, key) && sameJson(left[key], right[key]));
  }
  return left === right;
}

export type HandoffProjectsInput = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  sourceType: Exclude<WorkItemTransportProjection["objectType"], "initiative">;
  sourceId: string;
}>;

type HandoffSprintOrigin = HandoffProjectsInput & Readonly<{
  projectId: string;
  continuation?: string;
}>;

/** The continuation belongs to this exact source, destination and read kind. */
export type HandoffSprintRequest =
  | (HandoffSprintOrigin & Readonly<{ kind: "sprints"; sprintId?: string }>)
  | (Omit<HandoffSprintOrigin, "sourceType"> & Readonly<{
      kind: "affectedStories"; sourceType: "epic"; sprintId: string;
    }>);

type HandoffSprintPageOrigin = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  sourceType: "epic" | "story" | "task";
  sourceId: string;
  sourceRevision: number;
  projectId: string;
  sprintId: string | null;
  requestContinuation: string | null;
  complete: boolean;
  continuation: string | null;
}>;

export type HandoffSprintChoices = HandoffSprintPageOrigin & (
  | Readonly<{
      kind: "sprints";
      sprints: readonly Readonly<{ id: string; name?: string; revision: number; eligible: boolean }>[];
    }>
  | Readonly<{
      kind: "affectedStories";
      sourceType: "epic";
      sprintId: string;
      sprintRevision: number;
      stories: readonly Readonly<{
        storyId: string;
        revision: number;
        eligible: boolean | null;
        // Omitted means undisclosed; null means the Story has no proposal.
        proposal?: Readonly<{ proposalId: string; projectId: string; sprintId: string; revision: number }> | null;
      }>[];
      provisionalTotal?: Readonly<{
        points: number | null;
        unestimatedStoryCount: number | null;
        complete: boolean;
      }>;
    }>
);

/** Wire keys for GET /api/workspaces/{workspace_id}/projects/{project_id}/handoff-sprints. */
export type HandoffSprintTransportQuery = Readonly<{
  productId: string;
  sourceType: "epic" | "story" | "task";
  sourceId: string;
  kind: "sprints" | "affectedStories";
  sprintId?: string;
  continuation?: string;
}>;

export type HandoffSprintHttpTransportContract = Readonly<{
  method: "GET";
  path: "/api/workspaces/{workspace_id}/projects/{project_id}/handoff-sprints";
  pathParams: Readonly<{ workspace_id: string; project_id: string }>;
  queryParams: HandoffSprintTransportQuery;
  requestBody: null;
  responseBody: HandoffSprintChoices;
}>;

function captureIdentity(origin: Readonly<{ actorId: string; workspaceId: string }>): IdentityOrigin {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (current === null || current.actorId !== origin.actorId || current.workspaceId !== origin.workspaceId) {
    throw new Error("The planning identity is no longer current");
  }
  return { actorId: current.actorId, sessionId: current.sessionId, workspaceId: current.workspaceId };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isJsonValue(value: unknown): value is BrowserJsonValue {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return true;
  }
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(isJsonValue);
  return isRecord(value) && Object.values(value).every(isJsonValue);
}

function isRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isIdentifier(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value;
}

function isHandoffSprintChoices(value: unknown, origin: HandoffSprintRequest): value is HandoffSprintChoices {
  if (!isRecord(value) || value.kind !== origin.kind || value.actorId !== origin.actorId ||
    value.workspaceId !== origin.workspaceId || value.productId !== origin.productId ||
    value.sourceType !== origin.sourceType || value.sourceId !== origin.sourceId ||
    value.projectId !== origin.projectId || value.sprintId !== (origin.sprintId ?? null) ||
    value.requestContinuation !== (origin.continuation ?? null) || !isRevision(value.sourceRevision) ||
    typeof value.complete !== "boolean" ||
    !(value.continuation === null || isIdentifier(value.continuation)) ||
    (value.complete && value.continuation !== null)) return false;

  if (value.kind === "sprints") {
    if (!Array.isArray(value.sprints)) return false;
    const ids = new Set<string>();
    return value.sprints.every((sprint: unknown) => {
      if (!isRecord(sprint) || !isIdentifier(sprint.id) || ids.has(sprint.id) ||
        !(sprint.name === undefined || typeof sprint.name === "string") ||
        !isRevision(sprint.revision) || typeof sprint.eligible !== "boolean") return false;
      ids.add(sprint.id);
      return true;
    });
  }

  if (value.kind !== "affectedStories" || value.sourceType !== "epic" ||
    !isIdentifier(value.sprintId) || !isRevision(value.sprintRevision) || !Array.isArray(value.stories)) return false;
  const ids = new Set<string>();
  if (!value.stories.every((story: unknown) => {
    if (!isRecord(story) || !isIdentifier(story.storyId) || ids.has(story.storyId) ||
      !isRevision(story.revision) || !(story.eligible === null || typeof story.eligible === "boolean")) return false;
    ids.add(story.storyId);
    if (story.proposal === undefined) return story.eligible !== true;
    if (story.proposal === null) return true;
    return isRecord(story.proposal) && isIdentifier(story.proposal.proposalId) &&
      isIdentifier(story.proposal.projectId) && isIdentifier(story.proposal.sprintId) &&
      isRevision(story.proposal.revision);
  })) return false;
  if (value.provisionalTotal === undefined) return true;
  const total = value.provisionalTotal;
  return isRecord(total) && (total.points === null || (typeof total.points === "number" && Number.isFinite(total.points))) &&
    (total.unestimatedStoryCount === null || isRevision(total.unestimatedStoryCount)) && typeof total.complete === "boolean";
}

function isHandoffProjectsResponse(
  value: unknown,
  origin: HandoffProjectsInput,
): value is HandoffProjectsTransportResponse {
  return (
    isRecord(value) &&
    value.actorId === origin.actorId &&
    value.workspaceId === origin.workspaceId &&
    value.productId === origin.productId &&
    value.sourceType === origin.sourceType &&
    value.sourceId === origin.sourceId &&
    typeof value.complete === "boolean" &&
    Array.isArray(value.projects) &&
    value.projects.every((project: unknown) =>
      isRecord(project) &&
      isIdentifier(project.projectId) &&
      (project.name === undefined || typeof project.name === "string") &&
      typeof project.revision === "number" && Number.isSafeInteger(project.revision) && project.revision >= 0 &&
      typeof project.eligible === "boolean" &&
      (project.proposalInfo === undefined || isJsonValue(project.proposalInfo)),
    )
  );
}

function isProposalReceipt(
  value: unknown,
): value is ProposalCommandTransportReceipt {
  if (
    !isRecord(value) ||
    typeof value.operationId !== "string" ||
    !Array.isArray(value.stories)
  ) {
    return false;
  }

  const storyIds = new Set<string>();
  return value.stories.length > 0 && value.stories.every((story: unknown) => {
    if (!isRecord(story)) {
      return false;
    }
    if (typeof story.storyId !== "string" || storyIds.has(story.storyId)) return false;
    storyIds.add(story.storyId);

    return (
      typeof story.storyId === "string" && story.storyId.length > 0 &&
      (typeof story.proposalId === "string" || story.proposalId === null) &&
      (typeof story.sprintId === "string" || story.sprintId === null) &&
      (story.proposalId === null) === (story.sprintId === null) &&
      (typeof story.formerSprintId === "string" || story.formerSprintId === null) &&
      (story.proposalId !== null || typeof story.formerSprintId === "string") &&
      typeof story.revision === "number" &&
      Number.isSafeInteger(story.revision) && story.revision >= 0
    );
  });
}

function validateRecoveryIdentity(command: RecoverableCommandBrowserValue): void {
  if (
    !command.actorId || !command.workspaceId || !command.operationId ||
    command.envelope.version !== 1 ||
    command.operationKind !== command.envelope.operationKind ||
    command.envelope.scope.actorId !== command.actorId ||
    command.envelope.scope.workspaceId !== command.workspaceId
  ) {
    throw new TypeError("The operation identity does not match its envelope");
  }

  if (!/^sha256=[0-9a-f]{64}$/.test(command.intentDigest)) {
    throw new TypeError("A recovery request requires the original SHA-256 digest");
  }
}

function proposalEnvelope(command: RecoverableCommandBrowserValue): ProposalCommandEnvelope {
  validateRecoveryIdentity(command);
  const envelope = command.envelope;
  switch (envelope.operationKind) {
    case "proposal.story.create":
    case "proposal.story.move":
    case "proposal.story.remove":
    case "proposal.epic.handoff":
      return envelope;
    default:
      throw new TypeError("The operation is not a proposal command");
  }
}

/** A received rejection is distinct from a possibly committed request. */
export class ProposalCommandError extends Error {
  constructor(readonly outcome: "rejected" | "failed" | "uncertain", readonly detail: unknown) {
    super(outcome === "rejected" ? "Proposal command was rejected" :
      outcome === "failed" ? "Proposal command could not be dispatched" : "Proposal command outcome is uncertain");
    this.name = "ProposalCommandError";
  }
}

/** An unavailable or malformed recovery read never resolves the retained command. */
export class ProposalRecoveryUnavailableError extends Error {
  constructor(readonly detail: unknown) {
    super("Proposal operation outcome is unavailable");
    this.name = "ProposalRecoveryUnavailableError";
  }
}

function matchesReceipt(value: unknown, command: RecoverableCommandBrowserValue): value is ProposalCommandTransportReceipt {
  if (!isProposalReceipt(value)) return false;
  try {
    return proposalReceiptMatchesIntent(proposalEnvelope(command), command.operationId, value);
  } catch {
    return false;
  }
}

export class PlanProposalInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  async readHandoffProjects(
    input: HandoffProjectsInput,
  ): Promise<ClientResult<HandoffProjectsTransportResponse>> {
    const origin = { ...input };
    const identity = captureIdentity(origin);
    if (!isIdentifier(origin.productId) || !isIdentifier(origin.sourceId) || !["epic", "story", "task"].includes(origin.sourceType)) {
      throw new TypeError("Invalid handoff source");
    }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
      `/products/${encodeURIComponent(origin.productId)}/handoff-projects`;
    const url = new URL(path, window.location.origin);
    url.searchParams.set("sourceType", origin.sourceType);
    url.searchParams.set("sourceId", origin.sourceId);
    const outcome = await this.client.request(new Request(url, { method: "GET" }));
    assertPlanningIdentity(identity);
    if (outcome.kind === "transport-error") {
      return { status: "unavailable", error: outcome.error };
    }
    if (!outcome.response.ok) {
      return {
        status: outcome.status >= 500 ? "unavailable" : "rejected",
        error: outcome.status,
      };
    }
    try {
      const body: unknown = await outcome.response.json();
      assertPlanningIdentity(identity);
      if (!isHandoffProjectsResponse(body, origin)) {
        return { status: "failed", error: "Handoff choices do not match their origin" };
      }
      return { status: "confirmed", data: body };
    } catch (error) {
      return { status: "failed", error };
    }
  }

  async readHandoffSprints(input: HandoffSprintRequest): Promise<ClientResult<HandoffSprintChoices>> {
    const origin = { ...input };
    const identity = captureIdentity(origin);
    if (!isIdentifier(origin.productId) || !isIdentifier(origin.sourceId) || !isIdentifier(origin.projectId) ||
      !["epic", "story", "task"].includes(origin.sourceType) ||
      !(origin.kind === "sprints" || origin.kind === "affectedStories") ||
      (origin.kind === "affectedStories" && (origin.sourceType !== "epic" || !isIdentifier(origin.sprintId))) ||
      (origin.sprintId !== undefined && !isIdentifier(origin.sprintId)) ||
      (origin.continuation !== undefined && !isIdentifier(origin.continuation))) {
      throw new TypeError("Invalid handoff Sprint selection");
    }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
      `/projects/${encodeURIComponent(origin.projectId)}/handoff-sprints`;
    const url = new URL(path, window.location.origin);
    url.searchParams.set("productId", origin.productId);
    url.searchParams.set("sourceType", origin.sourceType);
    url.searchParams.set("sourceId", origin.sourceId);
    url.searchParams.set("kind", origin.kind);
    if (origin.sprintId !== undefined) url.searchParams.set("sprintId", origin.sprintId);
    if (origin.continuation !== undefined) url.searchParams.set("continuation", origin.continuation);
    const result = await this.client.request(new Request(url, { method: "GET" }));
    assertPlanningIdentity(identity);
    if (result.kind === "transport-error") return { status: "unavailable", error: result.error };
    if (!result.response.ok) return { status: result.status >= 500 ? "unavailable" : "rejected", error: result.status };
    try {
      const body: unknown = await result.response.json();
      assertPlanningIdentity(identity);
      if (!isHandoffSprintChoices(body, origin)) return { status: "failed", error: "Handoff choices do not match their origin" };
      return { status: "confirmed", data: body };
    } catch (error) {
      return { status: "failed", error };
    }
  }

  async readAvailableWork(input: AvailableWorkRequest, signal?: AbortSignal): Promise<AvailableWorkPage> {
    const origin = { ...input, filters: structuredClone(input.filters ?? {}) };
    assertPlanningIdentity(origin);
    if (!isJsonValue(origin.filters) ||
      (origin.pageSize !== undefined && (!Number.isSafeInteger(origin.pageSize) || origin.pageSize <= 0))) {
      throw new TypeError("Invalid planning work selection");
    }
    const url = new URL(`/api/workspaces/${encodeURIComponent(origin.workspaceId)}/planning/available-work`, window.location.origin);
    if (origin.projectId !== null) url.searchParams.set("projectId", origin.projectId);
    if (origin.initiativeId !== undefined) url.searchParams.set("initiativeId", origin.initiativeId);
    if (origin.epicId !== undefined) url.searchParams.set("epicId", origin.epicId);
    if (input.filters !== undefined) url.searchParams.set("filters", JSON.stringify(origin.filters));
    url.searchParams.set("search", origin.search);
    if (origin.collection !== undefined) url.searchParams.set("collection", origin.collection);
    if (origin.pageSize !== undefined) url.searchParams.set("pageSize", String(origin.pageSize));
    if (origin.continuation !== undefined) url.searchParams.set("continuation", origin.continuation);
    const outcome = await this.client.request(new Request(url, { method: "GET", signal }));
    assertPlanningIdentity(origin);
    if (outcome.kind === "transport-error") throw outcome.error;
    if (!outcome.response.ok) throw new PlanningReadError(outcome.status);
    const body: unknown = await outcome.response.json();
    assertPlanningIdentity(origin);
    if (!isRecord(body) || body.actorId !== origin.actorId || body.workspaceId !== origin.workspaceId ||
      !isRecord(body.selection) || body.selection.projectId !== origin.projectId ||
      body.selection.initiativeId !== (origin.initiativeId ?? null) ||
      body.selection.epicId !== (origin.epicId ?? null) || body.selection.search !== origin.search ||
      body.selection.collection !== (origin.collection ?? null) ||
      body.selection.pageSize !== (origin.pageSize ?? 50) || !sameJson(body.selection.filters, origin.filters) ||
      !Array.isArray(body.entries) || typeof body.complete !== "boolean" ||
      !(body.continuation === null || (typeof body.continuation === "string" && body.continuation.length > 0)) ||
      (body.complete && body.continuation !== null)) {
      throw new TypeError("Planning work does not match its originating selection");
    }
    const entries = body.entries.map((entry: unknown) => {
      if (!isRecord(entry) || !(entry.rank === undefined || entry.rank === null ||
          typeof entry.rank === "string" || (typeof entry.rank === "number" && Number.isFinite(entry.rank)))) {
        throw new TypeError("Invalid planning work entry");
      }
      const item = parseWorkItem(entry.item);
      if (!(item.objectType === "initiative" || item.objectType === "epic" || item.objectType === "story") ||
        !item.id || !Number.isSafeInteger(item.revision) || item.revision < 0 ||
        !item.controls.every((control) => control.actorId === origin.actorId &&
          control.workspaceId === origin.workspaceId && control.resourceId === item.id)) {
        throw new TypeError("Planning card controls do not match its scope");
      }
      let proposalSources: AvailableWorkPage["entries"][number]["proposalSources"];
      if (entry.proposalSources !== undefined) {
        if ((item.objectType !== "story" && item.objectType !== "epic") || !Array.isArray(entry.proposalSources))
          throw new TypeError("Invalid planning proposal sources");
        const seen = new Set<string>();
        proposalSources = entry.proposalSources.map((source: unknown) => {
          if (!isRecord(source) || !isIdentifier(source.projectId) || seen.has(source.projectId))
            throw new TypeError("Invalid planning proposal Project");
          seen.add(source.projectId);
          if (!isControl(source.control) || !isControl(source.projectControl)) throw new TypeError("Invalid planning source controls");
          const parsed = source.control;
          if (parsed.actorId !== origin.actorId || parsed.workspaceId !== origin.workspaceId || parsed.resourceId !== item.id ||
              parsed.action !== "proposal_plan_source" || parsed.field !== null || parsed.relationship !== null ||
              (parsed.resourceRevision !== null && parsed.resourceRevision !== item.revision))
            throw new TypeError("Planning source decision does not match its Story and Project");
          const projectControl = source.projectControl;
          if (projectControl.actorId !== origin.actorId || projectControl.workspaceId !== origin.workspaceId ||
              projectControl.resourceId !== source.projectId || projectControl.action !== "sprint_plan" ||
              projectControl.field !== null || projectControl.relationship !== null ||
              (projectControl.resourceRevision !== null && !isRevision(projectControl.resourceRevision)))
            throw new TypeError("Planning Project decision does not match its source");
          return { projectId: source.projectId, control: parsed, projectControl };
        });
      }
      let proposal: NonNullable<AvailableWorkPage["entries"][number]["proposal"]> | null | undefined;
      if (entry.proposal === null) proposal = null;
      else if (entry.proposal !== undefined) {
        const value = entry.proposal;
        if (!isRecord(value) || item.objectType !== "story" || value.storyId !== item.id ||
          typeof value.proposalId !== "string" || typeof value.projectId !== "string" ||
          typeof value.sprintId !== "string" || typeof value.revision !== "number" ||
          !Number.isSafeInteger(value.revision) || value.revision < 0 ||
          !(value.projectRevision === undefined || (typeof value.projectRevision === "number" &&
            Number.isSafeInteger(value.projectRevision) && value.projectRevision >= 0)) ||
          !(value.sprintRevision === undefined || (typeof value.sprintRevision === "number" &&
            Number.isSafeInteger(value.sprintRevision) && value.sprintRevision >= 0)) ||
          !(value.eligible === null || typeof value.eligible === "boolean")) {
          throw new TypeError("Invalid planning proposal");
        }
        proposal = { workspaceId: origin.workspaceId, proposalId: value.proposalId,
          storyId: item.id, projectId: value.projectId, sprintId: value.sprintId, revision: value.revision,
          eligible: value.eligible,
          ...(value.projectRevision === undefined ? {} : { projectRevision: value.projectRevision as number }),
          ...(value.sprintRevision === undefined ? {} : { sprintRevision: value.sprintRevision as number }) };
      }
      return { item: { ...item, actorId: origin.actorId, workspaceId: origin.workspaceId },
        ...(proposalSources === undefined ? {} : { proposalSources }),
        ...(entry.rank === undefined ? {} : { rank: entry.rank as string | number | null }),
        ...(proposal === undefined ? {} : { proposal }) };
    });
    return { entries, complete: body.complete, continuation: body.continuation };
  }

  async proposal(command: RecoverableCommandBrowserValue): Promise<ProposalCommandTransportReceipt> {
    let origin: RecoverableCommandBrowserValue;
    let identity: IdentityOrigin;
    try {
      origin = structuredClone(command);
      proposalEnvelope(origin);
      identity = captureIdentity(origin);
    } catch (error) {
      throw new ProposalCommandError("failed", error);
    }
    const path =
      `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
      "/planning/proposal-commands";

    let response: Response;
    try {
      // The shared client validates and sends the original canonical envelope.
      response = await this.client.sendRecoverableCommand({ method: "POST", path, command: origin });
    } catch (error) {
      if (error instanceof RequestTransportError) throw new ProposalCommandError("uncertain", error);
      throw new ProposalCommandError("failed", error);
    }

    try {
      assertPlanningIdentity(identity);
    } catch (error) {
      throw new ProposalCommandError("uncertain", error);
    }
    if (!response.ok) {
      const rejected = [400, 401, 403, 404, 409, 422].includes(response.status);
      throw new ProposalCommandError(rejected ? "rejected" : "uncertain", response);
    }

    try {
      const body: unknown = await response.json();
      assertPlanningIdentity(identity);
      if (!matchesReceipt(body, origin)) throw new TypeError("Proposal receipt does not match the original intent");
      return body;
    } catch (error) {
      throw new ProposalCommandError("uncertain", error);
    }
  }

  async readOutcome(command: RecoverableCommandBrowserValue): Promise<OperationOutcomeTransportResponse> {
    const origin = structuredClone(command);
    proposalEnvelope(origin);
    const identity = captureIdentity(origin);

    const path =
      `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
      `/operation-outcomes/${encodeURIComponent(origin.operationKind)}` +
      `/${encodeURIComponent(origin.operationId)}`;
    const url = new URL(path, window.location.origin);
    const request = new Request(url, {
      method: "GET",
      headers: {
        "X-Operation-Intent-Digest": origin.intentDigest,
      },
    });

    try {
      const result = await this.client.request(request, { kind: "recovery" });
      assertPlanningIdentity(identity);
      if (result.kind === "transport-error") throw result.error;
      if (!result.response.ok) throw result.response;
      const body: unknown = await result.response.json();
      assertPlanningIdentity(identity);
      if (!isRecord(body) || body.operationKind !== origin.operationKind ||
        body.operationId !== origin.operationId || body.intentDigest !== origin.intentDigest) {
        throw new TypeError("Recovery outcome does not match the original operation");
      }
      if (body.state === "rejected" && body.receipt === null) {
        return { operationKind: origin.operationKind, operationId: origin.operationId,
          intentDigest: origin.intentDigest, state: "rejected", receipt: null };
      }
      if (body.state === "confirmed" && matchesReceipt(body.receipt, origin)) {
        return { operationKind: origin.operationKind, operationId: origin.operationId,
          intentDigest: origin.intentDigest, state: "confirmed", receipt: body.receipt };
      }
      throw new TypeError("Invalid proposal recovery state or receipt");
    } catch (error) {
      throw new ProposalRecoveryUnavailableError(error);
    }
  }
}

// 
