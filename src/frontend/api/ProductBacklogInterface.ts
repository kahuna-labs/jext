import { RemoteCallCoordinationGuard } from "./RemoteCallCoordinationGuard";
import { MissingSessionCsrfError, SharedApiClient } from "./SharedApiClient";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { ScopedControlAccessBrowserProjection } from "../models/browserProjections";
import type { CanonicalWorkItemBrowserProjection } from "../models/browserProjections";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type {
  InitiativeLaneOrderTransportRequest,
  InitiativeLaneOrderTransportResponse,
  ProductHierarchyTransportPage,
  ProductHierarchyTransportQuery,
  ProductPlacementTransportRequest,
  ProductPlacementTransportResponse,
  WorkItemTransportProjection,
} from "./workSchemas";
import type {
  ProductContentCreateTransportRequest,
  ProductContentTransportResponse,
  ProductContentUpdateTransportRequest,
  ProductDeleteTransportRequest,
  ProductDeleteTransportResponse,
  ProductPersonaCreateTransportRequest,
  ProductPersonaReadTransportResponse,
  ProductPersonaSaveTransportResponse,
  ProductPersonaTransportFields,
  ProductPersonaUpdateTransportRequest,
  ProductSplitTransportRequest,
  ProductSplitTransportResponse,
} from "./productContracts";

export type ClientResult<T> =
  | Readonly<{ status: "confirmed"; data: T }>
  | Readonly<{
      status: "rejected" | "failed" | "uncertain" | "unavailable";
      error?: unknown;
    }>;

type DraftFields = Readonly<Record<string, BrowserJsonValue>>;

export type ProductContentSubmission = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  objectType: WorkItemTransportProjection["objectType"];
  objectId?: string;
  parentId?: string;
  fields: DraftFields;
  expectedRevision?: number;
  operationId?: string;
  submittedDraft: DraftFields;
}>;

export type ProductContentReceipt = Readonly<{
  objectType: WorkItemTransportProjection["objectType"];
  objectId: string;
  productId: string;
  parentId: string | null;
  changedFields: readonly string[];
  revision: number;
  created: boolean;
  affectedScopes: readonly Readonly<Record<string, BrowserJsonValue>>[];
  activityId: string | null;
}>;

export type SplitSubmission = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  objectType: "story" | "task";
  objectId: string;
  parentId: string;
  expectedRevision: number;
  results: readonly Readonly<{
    title: string;
    fields: DraftFields;
  }>[];
}>;

export type ProductSplitReceipt = Readonly<{
  objectType: "story" | "task";
  objectId: string;
  parentId: string;
  replacementIds: readonly string[];
  firstReplacementTaskIds?: readonly string[];
}>;

export type ProductDeleteReceipt = Readonly<{
  objectType: WorkItemTransportProjection["objectType"];
  objectId: string;
  parentId: string;
}>;

export type PersonaRequest = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  action: "list" | "read" | "create" | "update";
  personaId?: string;
  fields?: DraftFields;
  expectedRevision?: number;
  submittedDraft?: DraftFields;
}>;

export type PersonaResult = Readonly<{
  personas: readonly Readonly<{
    id: string;
    name?: string;
    description?: string;
    attributes?: Readonly<Record<string, BrowserJsonValue>>;
    revision: number;
    controls: readonly ScopedControlAccessBrowserProjection[];
  }>[];
  saved?: Readonly<{
    id: string;
    changedFields: readonly string[];
    revision: number;
  }>;
}>;

type ProductObjectRead = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  objectType: WorkItemTransportProjection["objectType"];
  objectId: string;
}>;

export type ProductInspectionRead = ProductObjectRead & Readonly<{ sessionId: string }>;
export type ProductInspectionSelection = ProductObjectRead & Readonly<{ context: "product" }>;
export type ProductActivityEntry = Readonly<{
  id: string;
  actorId: string;
  action: string;
  recordedAtUtc: string;
  before?: Readonly<Record<string, BrowserJsonValue>> | null;
  after?: Readonly<Record<string, BrowserJsonValue>> | null;
}>;
export type ProductAttachmentMetadata = Readonly<{
  id: string;
  metadata: Readonly<Record<string, BrowserJsonValue>>;
}>;
export type ProductActivityResult = Readonly<{
  outcome: "allowed";
  selection: ProductInspectionSelection;
  activities: readonly ProductActivityEntry[];
}>;
export type ProductAttachmentResult = Readonly<{
  outcome: "allowed";
  selection: ProductInspectionSelection;
  attachments: readonly ProductAttachmentMetadata[];
}>;

type ProductHierarchyRead = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  branchId?: string;
  branchType?: ProductHierarchyTransportQuery["branchType"];
  filters?: Readonly<Record<string, BrowserJsonValue>>;
  pageSize?: number;
  continuation?: string;
}>;

function productUrl(workspaceId: string, productId: string): URL {
  const path = `/api/workspaces/${encodeURIComponent(workspaceId)}/products/${encodeURIComponent(productId)}`;
  return new URL(path, window.location.origin);
}

function objectUrl(input: ProductObjectRead): URL {
  const url = productUrl(input.workspaceId, input.productId);
  url.pathname += `/objects/${encodeURIComponent(input.objectType)}/${encodeURIComponent(input.objectId)}`;
  return url;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value === value.trim();
}

type ProductOrigin = Readonly<{ actorId: string; workspaceId: string; productId: string }>;

/** Keep the originating session even if the UI later returns to the same workspace. */
function captureOrigin(origin: ProductOrigin): {
  sessionId: string;
  isCurrent: () => boolean;
  release: () => void;
} | null {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (!isId(origin.actorId) || !isId(origin.workspaceId) || !isId(origin.productId) ||
      current === null || current.actorId !== origin.actorId || current.workspaceId !== origin.workspaceId ||
      !isId(current.sessionId)) return null;
  const sessionId = current.sessionId;
  let obsolete = false;
  const matches = (context: typeof current | null): boolean => context !== null &&
    context.actorId === origin.actorId && context.workspaceId === origin.workspaceId && context.sessionId === sessionId;
  const release = UseWorkspaceUiStore.subscribe((state) => {
    if (!matches(state.acceptedContext)) obsolete = true;
  });
  return { sessionId, isCurrent: () => !obsolete && matches(UseWorkspaceUiStore.getState().acceptedContext), release };
}

function isIds(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(isId);
}

function isHorizon(value: unknown): value is ProductPlacementTransportRequest["horizon"] {
  return value === "now" || value === "next" || value === "later" || value === "done";
}

function isSplitResponse(value: unknown): value is ProductSplitTransportResponse {
  if (!isRecord(value) || !isId(value.sourceId) || !isId(value.parentId) ||
      !isIds(value.replacementIds)) return false;
  return value.sourceType === "story"
    ? value.parentType === "epic" && isIds(value.taskIds)
    : value.sourceType === "task" && value.parentType === "story";
}

function isDeleteResponse(value: unknown): value is ProductDeleteTransportResponse {
  if (!isRecord(value) || !isId(value.sourceId) || !isId(value.productId) ||
      !isId(value.parentId)) return false;
  return (value.sourceType === "initiative" && value.parentType === "product") ||
    (value.sourceType === "epic" && value.parentType === "initiative") ||
    (value.sourceType === "story" && value.parentType === "epic") ||
    (value.sourceType === "task" && value.parentType === "story");
}

function isJsonValue(value: unknown): value is BrowserJsonValue {
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(isJsonValue);
  return isRecord(value) && Object.values(value).every(isJsonValue);
}

function isRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isUtcTimestamp(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|\+00:00)$/.exec(value);
  if (match === null) return false;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 19) === `${match[1]}T${match[2]}:${match[3]}:${match[4]}`;
}

const contentFields: Record<WorkItemTransportProjection["objectType"], readonly string[]> = {
  initiative: ["title", "description", "notes"],
  epic: ["workKey", "title", "description", "businessValue", "defaultProjectId", "horizon"],
  story: ["workKey", "title", "narrative", "description", "acceptanceCriteria", "defaultProjectId", "personaId", "productComplete", "provisionalStoryPoints", "horizon"],
  task: ["workKey", "title", "description", "completionCriteria"],
};

function validContentFields(type: WorkItemTransportProjection["objectType"], fields: unknown, creating: boolean, allowEmpty = false): fields is DraftFields {
  if (!isRecord(fields) || !isJsonValue(fields) || (!allowEmpty && Object.keys(fields).length === 0)) return false;
  return Object.entries(fields).every(([key, value]) => {
    if (!contentFields[type].includes(key) || (!creating && key === "horizon")) return false;
    if (key === "defaultProjectId" || key === "personaId") return value === null || isId(value);
    if (key === "productComplete") return typeof value === "boolean";
    if (key === "provisionalStoryPoints") return value === null || (typeof value === "number" && Number.isFinite(value) && value >= 0);
    if (key === "horizon") return isHorizon(value);
    return typeof value === "string";
  });
}

function isContentResponse(value: unknown): value is ProductContentTransportResponse {
  return isRecord(value) &&
    (value.objectType === "initiative" || value.objectType === "epic" ||
      value.objectType === "story" || value.objectType === "task") &&
    isId(value.objectId) && isId(value.productId) &&
    (value.parentId === null || isId(value.parentId)) &&
    Array.isArray(value.changedFields) && value.changedFields.every(isId) &&
    isRevision(value.revision) && typeof value.created === "boolean" &&
    Array.isArray(value.affectedScopes) && value.affectedScopes.every(
      (scope: unknown) => isRecord(scope) && isJsonValue(scope),
    ) && (value.activityId === null || isId(value.activityId));
}

function isPersonaControl(value: unknown, input: PersonaRequest, personaId: string): boolean {
  if (!isRecord(value) || value.actorId !== input.actorId ||
      value.workspaceId !== input.workspaceId ||
      (value.resourceId !== personaId && value.resourceId !== input.productId) ||
      !isId(value.action)) return false;
  return (value.decision === "allowed" || value.decision === "denied" || value.decision === "unavailable") &&
    (value.field === null || typeof value.field === "string") &&
    (value.relationship === null || typeof value.relationship === "string") &&
    (value.resourceRevision === null || isRevision(value.resourceRevision)) &&
    (value.workflowRevision === null || isRevision(value.workflowRevision)) &&
    Array.isArray(value.permittedWorkflowDestinations) &&
    value.permittedWorkflowDestinations.every((item: unknown) =>
      item === "backlog" || item === "in_progress" || item === "review" || item === "done");
}

function isPersonaReadResponse(value: unknown, input: PersonaRequest): value is ProductPersonaReadTransportResponse {
  return isRecord(value) && Array.isArray(value.personas) &&
    value.personas.every((persona: unknown) =>
      isRecord(persona) && isId(persona.id) && isRevision(persona.revision) &&
      (persona.name === undefined || typeof persona.name === "string") &&
      (persona.description === undefined || typeof persona.description === "string") &&
      (persona.attributes === undefined || (isRecord(persona.attributes) && isJsonValue(persona.attributes))) &&
      Array.isArray(persona.controls) && persona.controls.every((control: unknown) => isPersonaControl(control, input, persona.id as string)));
}

function personaFields(fields: DraftFields): Partial<ProductPersonaTransportFields> | null {
  if (Object.keys(fields).length === 0 || Object.keys(fields).some(
    (name) => name !== "name" && name !== "description" && name !== "attributes",
  )) return null;
  const result: { name?: string; description?: string; attributes?: Readonly<Record<string, BrowserJsonValue>> } = {};
  if ("name" in fields) {
    if (typeof fields.name !== "string") return null;
    result.name = fields.name;
  }
  if ("description" in fields) {
    if (typeof fields.description !== "string") return null;
    result.description = fields.description;
  }
  if ("attributes" in fields) {
    if (!isRecord(fields.attributes) || !isJsonValue(fields.attributes)) return null;
    result.attributes = fields.attributes as Readonly<Record<string, BrowserJsonValue>>;
  }
  return result;
}

function isPersonaSaveResponse(value: unknown): value is ProductPersonaSaveTransportResponse {
  return isRecord(value) && isId(value.id) && isId(value.productId) &&
    isRevision(value.revision) && Array.isArray(value.changedFields) &&
    value.changedFields.every((field: unknown) =>
      field === "name" || field === "description" || field === "attributes");
}

function isHierarchyControl(value: unknown, origin: ProductHierarchyRead, resourceId: string): boolean {
  if (!isRecord(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
      value.resourceId !== resourceId || !isId(value.action) ||
      !(value.field === null || typeof value.field === "string") ||
      !(value.relationship === null || typeof value.relationship === "string") ||
      !(value.decision === "allowed" || value.decision === "denied" || value.decision === "unavailable") ||
      !(value.resourceRevision === null || isRevision(value.resourceRevision)) ||
      !(value.workflowRevision === null || isRevision(value.workflowRevision)) ||
      !Array.isArray(value.permittedWorkflowDestinations)) return false;
  return value.permittedWorkflowDestinations.every((item: unknown) =>
    item === "backlog" || item === "in_progress" || item === "review" || item === "done");
}

function isHierarchyItem(value: unknown, origin: ProductHierarchyRead): value is WorkItemTransportProjection {
  if (!isRecord(value) || !isId(value.id) || !isRevision(value.revision) ||
      !(value.objectType === "initiative" || value.objectType === "epic" ||
        value.objectType === "story" || value.objectType === "task") ||
      !Array.isArray(value.controls) ||
      !value.controls.every((control: unknown) => isHierarchyControl(control, origin, value.id as string))) return false;
  if (value.personaChoicesControl !== undefined &&
      (!isHierarchyControl(value.personaChoicesControl, origin, origin.productId) ||
       !isRecord(value.personaChoicesControl) || value.personaChoicesControl.action !== "persona_read" ||
       value.personaChoicesControl.field !== null || value.personaChoicesControl.relationship !== null)) return false;
  const strings = ["parentId", "workKey", "title", "description", "notes", "businessValue",
    "narrative", "acceptanceCriteria", "completionCriteria"];
  const nullableStrings = ["personaId", "defaultProjectId", "ownerId"];
  if (!strings.every((key) => value[key] === undefined || typeof value[key] === "string") ||
      !nullableStrings.every((key) => value[key] === undefined || value[key] === null || typeof value[key] === "string") ||
      !["productComplete", "completed", "blocked", "reassignmentPending"].every((key) =>
        value[key] === undefined || typeof value[key] === "boolean")) return false;
  if (!(value.rank === undefined || value.rank === null || typeof value.rank === "string" ||
        (typeof value.rank === "number" && Number.isFinite(value.rank))) ||
      !(value.horizon === undefined || value.horizon === "now" || value.horizon === "next" ||
        value.horizon === "later" || value.horizon === "done") ||
      !(value.workflowStatus === undefined || value.workflowStatus === "backlog" ||
        value.workflowStatus === "in_progress" || value.workflowStatus === "review" || value.workflowStatus === "done")) return false;
  for (const key of ["taskPoints", "provisionalStoryPoints", "completionPercentage"]) {
    if (!(value[key] === undefined || (key !== "completionPercentage" && value[key] === null) ||
      (typeof value[key] === "number" && Number.isFinite(value[key])))) return false;
  }
  if (value.derivedTaskPoints !== undefined && !isHierarchyTotal(value.derivedTaskPoints)) return false;
  if (value.epic !== undefined && (!isRecord(value.epic) || !isId(value.epic.id) ||
      !(value.epic.workKey === undefined || typeof value.epic.workKey === "string") ||
      !(value.epic.title === undefined || typeof value.epic.title === "string"))) return false;
  if (value.proposal !== undefined && value.proposal !== null && (value.objectType !== "story" || !isRecord(value.proposal) || !isId(value.proposal.proposalId) ||
      value.proposal.storyId !== value.id || !isId(value.proposal.projectId) || !isId(value.proposal.sprintId) ||
      !isRevision(value.proposal.revision) ||
      !(value.proposal.projectRevision === undefined || isRevision(value.proposal.projectRevision)) ||
      !(value.proposal.sprintRevision === undefined || isRevision(value.proposal.sprintRevision)) ||
      !(value.proposal.eligible === null || typeof value.proposal.eligible === "boolean"))) return false;
  if (value.admissions !== undefined && (value.objectType !== "story" ||
      !Array.isArray(value.admissions) || !value.admissions.every((admission: unknown) =>
        isRecord(admission) && admission.storyId === value.id &&
        (admission.projectId === undefined || isId(admission.projectId)) &&
        (admission.sprintId === undefined || isId(admission.sprintId))))) return false;
  return value.restrictions === undefined || (Array.isArray(value.restrictions) &&
    value.restrictions.every((entry: unknown) => isRecord(entry) && isId(entry.action) &&
      (entry.field === null || typeof entry.field === "string") &&
      (entry.relationship === null || typeof entry.relationship === "string") &&
      Array.isArray(entry.restrictions) && entry.restrictions.every((item: unknown) => typeof item === "string")));
}

function isHierarchyTotal(value: unknown): boolean {
  return isRecord(value) && (value.points === null ||
    (typeof value.points === "number" && Number.isFinite(value.points))) &&
    isRevision(value.unestimatedTaskCount) && typeof value.complete === "boolean";
}

function isHierarchyPage(value: unknown, origin: ProductHierarchyRead): value is ProductHierarchyTransportPage {
  if (!isRecord(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
      value.productId !== origin.productId || !isRecord(value.selection) ||
      value.selection.branchId !== (origin.branchId ?? null) ||
      value.selection.branchType !== (origin.branchType ?? null) ||
      value.selection.pageSize !== (origin.pageSize ?? 50) || !isRecord(value.selection.filters)) return false;
  const filters = origin.filters ?? {};
  const selectionFilters = value.selection.filters;
  if (Object.keys(selectionFilters).length !== Object.keys(filters).length ||
      Object.keys(filters).some((key) => selectionFilters[key] !== filters[key])) return false;
  const product = value.product;
  if (product !== undefined && (!isRecord(product) ||
      !["name", "goal", "summary"].every((key) =>
        product[key] === undefined || typeof product[key] === "string") ||
      (product.revision !== undefined && !isRevision(product.revision)) ||
      (product.controls !== undefined && (!isRevision(product.revision) || !Array.isArray(product.controls) ||
        !product.controls.every((control: unknown) => isHierarchyControl(control, origin, origin.productId)))))) return false;
  const personaOrigin: PersonaRequest = { actorId: origin.actorId, workspaceId: origin.workspaceId,
    productId: origin.productId, action: "list" };
  return Array.isArray(value.items) && value.items.every((item: unknown) => isHierarchyItem(item, origin)) &&
    (value.personas === undefined || isPersonaReadResponse({ personas: value.personas }, personaOrigin)) &&
    isHierarchyTotal(value.derivedTaskPoints) && typeof value.complete === "boolean" &&
    (value.continuation === null || typeof value.continuation === "string");
}

export class ProductBacklogInterface {
  private readonly pendingCommands = new Set<string>();
  constructor(
    private readonly client = new SharedApiClient(),
    private readonly guard = new RemoteCallCoordinationGuard(),
  ) {}

  async readObject(
    input: ProductObjectRead,
  ): Promise<ClientResult<CanonicalWorkItemBrowserProjection>> {
    const origin = structuredClone(input);
    if (!isId(origin.objectId) || !["initiative", "epic", "story", "task"].includes(origin.objectType)) {
      return { status: "rejected", error: "Invalid or obsolete Product object origin" };
    }
    const scope = captureOrigin(origin);
    if (scope === null) return { status: "rejected", error: "Invalid or obsolete Product object origin" };
    try {
      const request = new Request(objectUrl(origin), { method: "GET" });
      const outcome = await this.client.request(request);
      if (!scope.isCurrent()) return { status: "failed", error: "Product object origin is obsolete" };
      if (outcome.kind === "transport-error") return { status: "failed", error: outcome.error };
      if (!outcome.response.ok) return {
        status: outcome.status === 401 || outcome.status === 403 ? "rejected" :
          outcome.status >= 500 ? "unavailable" : "failed",
        error: outcome.status,
      };
      const item: unknown = await outcome.response.json();
      if (!scope.isCurrent()) return { status: "failed", error: "Product object origin is obsolete" };
      if (!isHierarchyItem(item, origin) || item.objectType !== origin.objectType || item.id !== origin.objectId) {
        return { status: "failed", error: "Product object does not match its origin" };
      }
      return { status: "confirmed", data: { ...item, actorId: origin.actorId, workspaceId: origin.workspaceId } };
    } catch (error) {
      return { status: "failed", error: scope.isCurrent() ? error : "Product object origin is obsolete" };
    } finally {
      scope.release();
    }
  }

  async readHierarchy(
    input: ProductHierarchyRead,
  ): Promise<ClientResult<ProductHierarchyTransportPage>> {
    input = structuredClone(input);
    const filters = input.filters ?? {};
    if (!isId(input.actorId) || !isId(input.workspaceId) || !isId(input.productId) ||
      (input.branchId !== undefined && !isId(input.branchId)) ||
      (input.branchType !== undefined && input.branchId === undefined) ||
      (input.branchType !== undefined && !["product", "initiative", "epic", "story", "task"].includes(input.branchType)) ||
      (input.branchType === "product" && input.branchId !== input.productId) ||
      (input.pageSize !== undefined && (!Number.isSafeInteger(input.pageSize) || input.pageSize <= 0)) ||
      (input.continuation !== undefined && !isId(input.continuation)) ||
      Object.keys(filters).some((key) => key !== "horizon" && key !== "search") ||
      (filters.horizon !== undefined && filters.horizon !== "now" && filters.horizon !== "next" &&
        filters.horizon !== "later" && filters.horizon !== "done") ||
      (filters.search !== undefined && typeof filters.search !== "string")) {
      return { status: "rejected", error: "Invalid hierarchy selection" };
    }

    const url = productUrl(input.workspaceId, input.productId);
    url.pathname += "/hierarchy";
    if (input.branchType !== undefined) url.searchParams.set("branchType", input.branchType);
    if (input.branchId !== undefined) url.searchParams.set("branchId", input.branchId);
    if (input.filters !== undefined) url.searchParams.set("filters", JSON.stringify(filters));
    if (input.pageSize !== undefined) url.searchParams.set("pageSize", String(input.pageSize));
    if (input.continuation !== undefined) {
      url.searchParams.set("continuation", input.continuation);
    }

    const request = new Request(url, { method: "GET" });
    if (input.continuation === undefined) {
      return this.readHierarchyPage(request, input);
    }

    const contextId = JSON.stringify([
      input.actorId,
      input.workspaceId,
      input.productId,
      input.branchType ?? null,
      input.branchId ?? null,
      filters,
      input.pageSize ?? 50,
    ]);
    const requestIdentity = JSON.stringify(["hierarchy", input.continuation]);
    const release = this.guard.tryBeginAutomatic(contextId, requestIdentity);
    if (release === null) {
      return {
        status: "failed",
        error: "The same hierarchy continuation is already pending",
      };
    }

    try {
      return await this.readHierarchyPage(request, input);
    } finally {
      release();
    }
  }

  private async readHierarchyPage(
    request: Request,
    origin: ProductHierarchyRead,
  ): Promise<ClientResult<ProductHierarchyTransportPage>> {
    const scope = captureOrigin(origin);
    if (scope === null) return { status: "rejected", error: "Invalid or obsolete hierarchy origin" };
    try {
      const outcome = await this.client.request(request);
      if (!scope.isCurrent()) return { status: "failed", error: "Hierarchy origin is obsolete" };
      if (outcome.kind === "transport-error") return { status: "failed", error: outcome.error };
      if (!outcome.response.ok) return {
        status: outcome.status === 401 || outcome.status === 403 ? "rejected" :
          outcome.status >= 500 ? "unavailable" : "failed",
        error: outcome.status,
      };
      const page: unknown = await outcome.response.json();
      if (!scope.isCurrent()) return { status: "failed", error: "Hierarchy origin is obsolete" };
      if (!isHierarchyPage(page, origin)) {
        return { status: "failed", error: "Hierarchy page does not match its origin" };
      }
      return { status: "confirmed", data: page };
    } catch (error) {
      return { status: "failed", error };
    } finally {
      scope.release();
    }
  }

  async readActivity(input: ProductInspectionRead): Promise<ClientResult<ProductActivityResult>> {
    return this.readInspectionDetail(input, "activity");
  }

  async readAttachments(input: ProductInspectionRead): Promise<ClientResult<ProductAttachmentResult>> {
    return this.readInspectionDetail(input, "attachments");
  }

  private async readInspectionDetail(
    input: ProductInspectionRead, detail: "activity",
  ): Promise<ClientResult<ProductActivityResult>>;
  private async readInspectionDetail(
    input: ProductInspectionRead, detail: "attachments",
  ): Promise<ClientResult<ProductAttachmentResult>>;
  private async readInspectionDetail(
    input: ProductInspectionRead, detail: "activity" | "attachments",
  ): Promise<ClientResult<ProductActivityResult | ProductAttachmentResult>> {
    const origin = structuredClone(input);
    if (!isId(origin.objectId) || !isId(origin.sessionId) || !Object.hasOwn(contentFields, origin.objectType)) {
      return { status: "rejected", error: "Invalid inspection origin" };
    }
    const scope = captureOrigin(origin);
    if (scope === null || scope.sessionId !== origin.sessionId) {
      scope?.release();
      return { status: "rejected", error: "Invalid or obsolete inspection session" };
    }
    const url = new URL(`/api/workspaces/${encodeURIComponent(origin.workspaceId)}/work/${encodeURIComponent(origin.objectType)}/${encodeURIComponent(origin.objectId)}/${detail}`, window.location.origin);
    url.searchParams.set("context", "product");
    url.searchParams.set("productId", origin.productId);
    try {
      const outcome = await this.client.request(new Request(url, { method: "GET" }));
      if (!scope.isCurrent()) return { status: "failed", error: "Inspection origin is obsolete" };
      if (outcome.kind === "transport-error") return { status: "unavailable", error: outcome.error };
      if (!outcome.response.ok) return {
        status: outcome.status === 401 || outcome.status === 403 ? "rejected" :
          outcome.status >= 500 ? "unavailable" : "failed",
        error: outcome.status,
      };
      const value: unknown = await outcome.response.json();
      if (!scope.isCurrent()) return { status: "failed", error: "Inspection origin is obsolete" };
      if (!isRecord(value) || !isRecord(value.selection) || value.selection.context !== "product" ||
          value.selection.actorId !== origin.actorId || value.selection.workspaceId !== origin.workspaceId ||
          value.selection.productId !== origin.productId || value.selection.objectType !== origin.objectType ||
          value.selection.objectId !== origin.objectId) {
        return { status: "failed", error: "Inspection selection does not match its origin" };
      }
      if (value.outcome === "denied") return { status: "rejected", error: "Inspection denied" };
      if (value.outcome === "unavailable") return { status: "unavailable", error: "Inspection unavailable" };
      if (value.outcome !== "allowed") return { status: "failed", error: "Invalid inspection outcome" };
      const selection: ProductInspectionSelection = {
        actorId: origin.actorId, workspaceId: origin.workspaceId, productId: origin.productId,
        objectType: origin.objectType, objectId: origin.objectId, context: "product",
      };
      if (detail === "activity") {
        if (!Array.isArray(value.activities) || !value.activities.every((entry: unknown) =>
          isRecord(entry) && isId(entry.id) && isId(entry.actorId) && isId(entry.action) &&
          isUtcTimestamp(entry.recordedAtUtc) &&
          [entry.before, entry.after].every((change) => change === undefined || change === null ||
            (isRecord(change) && isJsonValue(change))))) {
          return { status: "failed", error: "Invalid activity response" };
        }
        return { status: "confirmed", data: { outcome: "allowed", selection, activities: value.activities as ProductActivityEntry[] } };
      }
      if (!Array.isArray(value.attachments) || !value.attachments.every((entry: unknown) =>
        isRecord(entry) && isId(entry.id) && isRecord(entry.metadata) && isJsonValue(entry.metadata))) {
        return { status: "failed", error: "Invalid attachment metadata response" };
      }
      return { status: "confirmed", data: { outcome: "allowed", selection, attachments: value.attachments as ProductAttachmentMetadata[] } };
    } catch (error) {
      return { status: "failed", error };
    } finally {
      scope.release();
    }
  }

  async saveObject(
    input: ProductContentSubmission &
      Readonly<{ objectId: string; expectedRevision: number }>,
  ): Promise<ClientResult<ProductContentReceipt>> {
    return this.saveContent(input);
  }

  async saveContent(
    input: ProductContentSubmission,
  ): Promise<ClientResult<ProductContentReceipt>> {
    input = structuredClone(input);
    if (input.objectId === undefined && input.parentId === undefined) {
      return { status: "rejected", error: "A parent is required for creation" };
    }
    if (input.objectId !== undefined && input.expectedRevision === undefined) {
      return { status: "rejected", error: "A revision is required for editing" };
    }
    const creating = input.objectId === undefined;
    if (!isId(input.actorId) || !isId(input.workspaceId) || !isId(input.productId) ||
        !Object.hasOwn(contentFields, input.objectType) ||
        (creating ? !isId(input.parentId) : !isId(input.objectId) || !isRevision(input.expectedRevision)) ||
        (input.parentId !== undefined && !isId(input.parentId)) ||
        (creating && input.objectType === "initiative" && input.parentId !== input.productId) ||
        (input.operationId !== undefined && !isId(input.operationId)) ||
        !validContentFields(input.objectType, input.fields, creating)) {
      return { status: "rejected", error: "Invalid Product content submission" };
    }
    const url = productUrl(input.workspaceId, input.productId);
    url.pathname += `/objects/${encodeURIComponent(input.objectType)}`;
    let body: ProductContentCreateTransportRequest | ProductContentUpdateTransportRequest;
    if (creating) {
      if (input.parentId === undefined) return { status: "rejected", error: "A parent is required for creation" };
      body = { parentId: input.parentId, fields: input.fields, ...(input.operationId !== undefined ? { operationId: input.operationId } : {}) };
    } else {
      if (input.objectId === undefined || input.expectedRevision === undefined) {
        return { status: "rejected", error: "An object identity and revision are required for editing" };
      }
      url.pathname += `/${encodeURIComponent(input.objectId)}`;
      body = { fields: input.fields, expectedRevision: input.expectedRevision, ...(input.operationId !== undefined ? { operationId: input.operationId } : {}) };
    }
    return this.write(
      input,
      JSON.stringify([input.actorId, input.workspaceId, input.productId, input.objectType, input.objectId ?? `new:${input.parentId}`]),
      new Request(url, {
        method: creating ? "POST" : "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
      (response, sessionId): ProductContentReceipt | null => {
        if (!isContentResponse(response) || response.productId !== input.productId ||
            response.objectType !== input.objectType || response.created !== creating ||
            (input.objectId !== undefined && response.objectId !== input.objectId) ||
            (input.parentId !== undefined && response.parentId !== input.parentId) ||
            (input.expectedRevision !== undefined && !creating && response.revision <= input.expectedRevision) ||
            response.changedFields.some((field) => !Object.hasOwn(input.fields, field)) ||
            response.affectedScopes.some((scope) =>
              (scope.actorId !== undefined && scope.actorId !== input.actorId) ||
              (scope.sessionId !== undefined && scope.sessionId !== sessionId) ||
              (scope.workspaceId !== undefined && scope.workspaceId !== input.workspaceId) ||
              (scope.productId !== undefined && scope.productId !== input.productId))) return null;
        return response;
      },
    );
  }

  async orderInitiativeLane(
    input: Readonly<{
      actorId: string;
      workspaceId: string;
      productId: string;
      initiativeId: string;
      command: InitiativeLaneOrderTransportRequest;
    }>,
  ): Promise<ClientResult<InitiativeLaneOrderTransportResponse>> {
    input = structuredClone(input);
    const { command } = input;
    if (!isId(input.actorId) || !isId(input.workspaceId) || !isId(input.productId) ||
        !isId(input.initiativeId) ||
        (command.direction !== "up" && command.direction !== "down") ||
        !isRevision(command.revision) || !isRecord(command.expectedSibling) ||
        !isId(command.expectedSibling.objectId) || command.expectedSibling.objectId === input.initiativeId ||
        !isRevision(command.expectedSibling.revision)) {
      return { status: "rejected", error: "Invalid Initiative lane order" };
    }
    const url = productUrl(input.workspaceId, input.productId);
    url.pathname += `/initiatives/${encodeURIComponent(input.initiativeId)}/lane-order`;
    const body: InitiativeLaneOrderTransportRequest = {
      direction: command.direction,
      revision: command.revision,
      expectedSibling: {
        objectId: command.expectedSibling.objectId,
        revision: command.expectedSibling.revision,
      },
    };
    return this.write(
      input,
      JSON.stringify([input.actorId, input.workspaceId, input.productId, "organization"]),
      new Request(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
      (value): InitiativeLaneOrderTransportResponse | null => {
        if (!isRecord(value) || value.direction !== body.direction || !isId(value.activityId) ||
            !Array.isArray(value.initiatives) || !Array.isArray(value.affectedObjectIds) ||
            !value.initiatives.every((item: unknown) => isRecord(item) && isId(item.id) && isRevision(item.revision)) ||
            !value.affectedObjectIds.every(isId)) return null;
        const ids = value.initiatives.map((item: { id: string }) => item.id);
        const affected: string[] = value.affectedObjectIds;
        if (new Set(ids).size !== ids.length || new Set(affected).size !== affected.length ||
            !ids.includes(input.initiativeId) || !ids.includes(body.expectedSibling.objectId) ||
            ids.indexOf(input.initiativeId) - ids.indexOf(body.expectedSibling.objectId) !==
              (body.direction === "up" ? -1 : 1) ||
            !affected.includes(input.initiativeId) || !affected.includes(body.expectedSibling.objectId) ||
            !affected.every((id) => ids.includes(id))) return null;
        return value as unknown as InitiativeLaneOrderTransportResponse;
      },
    );
  }

  async move(
    input: Readonly<{
      actorId: string;
      workspaceId: string;
      productId: string;
      sourceBranchIds: readonly string[];
      destinationBranchId: string;
      command: ProductPlacementTransportRequest;
    }>,
  ): Promise<ClientResult<ProductPlacementTransportResponse>> {
    input = structuredClone(input);
    const { command } = input;
    const revisionIds = command.expectedRevisions.map((entry) => entry.objectId);
    if (!isId(input.actorId) || !isId(input.workspaceId) || !isId(input.productId) ||
        !isId(input.destinationBranchId) || !input.sourceBranchIds.every(isId) ||
        !isIds(command.objectIds) || command.objectIds.length === 0 ||
        new Set(command.objectIds).size !== command.objectIds.length ||
        !isId(command.destinationParentId) || !isHorizon(command.horizon) ||
        !(command.beforeObjectId === null || isId(command.beforeObjectId)) ||
        (command.beforeObjectId !== null && command.objectIds.includes(command.beforeObjectId)) ||
        !command.expectedRevisions.every((entry) => isId(entry.objectId) && isRevision(entry.revision)) ||
        new Set(revisionIds).size !== revisionIds.length ||
        !command.objectIds.every((id) => revisionIds.includes(id)) ||
        !revisionIds.includes(command.destinationParentId) ||
        (command.beforeObjectId !== null && !revisionIds.includes(command.beforeObjectId))) {
      return { status: "rejected", error: "Invalid Product placement" };
    }
    const body: ProductPlacementTransportRequest = {
      objectIds: [...command.objectIds],
      destinationParentId: command.destinationParentId,
      horizon: command.horizon,
      beforeObjectId: command.beforeObjectId,
      expectedRevisions: command.expectedRevisions.map((entry) => ({
        objectId: entry.objectId,
        revision: entry.revision,
      })),
    };
    const url = productUrl(input.workspaceId, input.productId);
    url.pathname += "/moves";
    return this.write(
      input,
      JSON.stringify([input.actorId, input.workspaceId, input.productId, "organization"]),
      new Request(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
      (value): ProductPlacementTransportResponse | null => {
        if (!isRecord(value) || !isId(value.activityId) || !isIds(value.affectedObjectIds) ||
            !Array.isArray(value.items) || !Array.isArray(value.groups) ||
            !value.items.every((item: unknown) => isRecord(item) && isId(item.id) &&
              isId(item.parentId) && isHorizon(item.horizon) && isRevision(item.revision) &&
              (item.rank === null || typeof item.rank === "string" ||
                (typeof item.rank === "number" && Number.isFinite(item.rank))) &&
              (item.defaultProjectId === undefined || item.defaultProjectId === null || isId(item.defaultProjectId))) ||
            !value.groups.every((group: unknown) => isRecord(group) && isId(group.parentId) &&
              isHorizon(group.horizon) && (group.role === "source" || group.role === "destination" ||
                group.role === "source_and_destination"))) return null;
        const items = value.items;
        const groups = value.groups;
        const ids = items.map((item: { id: string }) => item.id);
        const affected = value.affectedObjectIds;
        if (new Set(ids).size !== ids.length || new Set(affected).size !== affected.length ||
            affected.length !== ids.length || !affected.every((id) => ids.includes(id)) ||
            !body.objectIds.every((id) => items.some((item: { id: string; parentId: string; horizon: string }) =>
              item.id === id && item.parentId === body.destinationParentId && item.horizon === body.horizon)) ||
            !groups.some((group: { parentId: string; horizon: string; role: string }) =>
              group.parentId === body.destinationParentId && group.horizon === body.horizon &&
              (group.role === "destination" || group.role === "source_and_destination")) ||
            !groups.some((group: { role: string }) => group.role === "source" || group.role === "source_and_destination")) return null;
        return value as unknown as ProductPlacementTransportResponse;
      },
    );
  }

  async split(
    input: SplitSubmission,
  ): Promise<ClientResult<ProductSplitReceipt>> {
    input = structuredClone(input);
    if (!isId(input.actorId) || !isId(input.workspaceId) || !isId(input.productId) ||
        !isId(input.objectId) || !isId(input.parentId) || !isRevision(input.expectedRevision) ||
        (input.objectType !== "story" && input.objectType !== "task")) {
      return { status: "rejected", error: "Invalid split origin or revision" };
    }
    if (input.results.length < 2 || input.results.length > 50) {
      return {
        status: "rejected",
        error: "A split requires between two and 50 results",
      };
    }
    if (input.results.some((result) => typeof result.title !== "string" || result.title.trim().length === 0 ||
      !validContentFields(input.objectType, result.fields, true, true) ||
      ("title" in result.fields && result.fields.title !== result.title))) {
      return { status: "rejected", error: "Invalid split result fields or name" };
    }

    const url = objectUrl(input);
    url.pathname += "/split";
    const body: ProductSplitTransportRequest = {
      expectedRevision: input.expectedRevision,
      results: input.results,
    };
    return this.write(
      input,
      JSON.stringify([input.actorId, input.workspaceId, input.productId, input.objectType, input.objectId]),
      new Request(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
      (response): ProductSplitReceipt | null => {
        if (!isSplitResponse(response) || response.sourceType !== input.objectType ||
            response.sourceId !== input.objectId || response.parentId !== input.parentId ||
            response.replacementIds.length !== input.results.length ||
            new Set(response.replacementIds).size !== response.replacementIds.length ||
            response.replacementIds.includes(input.objectId)) return null;
        return {
          objectType: response.sourceType,
          objectId: response.sourceId,
          parentId: response.parentId,
          replacementIds: response.replacementIds,
          ...(response.sourceType === "story"
            ? { firstReplacementTaskIds: response.taskIds }
            : {}),
        };
      },
    );
  }

  async delete(
    input: Readonly<{
      actorId: string;
      workspaceId: string;
      productId: string;
      objectType: WorkItemTransportProjection["objectType"];
      objectId: string;
      parentId: string;
      expectedRevision: number;
    }>,
  ): Promise<ClientResult<ProductDeleteReceipt>> {
    input = structuredClone(input);
    if (!isId(input.actorId) || !isId(input.workspaceId) || !isId(input.productId) ||
        !isId(input.objectId) || !isId(input.parentId) || !isRevision(input.expectedRevision) ||
        !Object.hasOwn(contentFields, input.objectType) ||
        (input.objectType === "initiative" && input.parentId !== input.productId)) {
      return { status: "rejected", error: "Invalid deletion origin or revision" };
    }
    const body: ProductDeleteTransportRequest = { expectedRevision: input.expectedRevision };
    return this.write(
      input,
      JSON.stringify([input.actorId, input.workspaceId, input.productId, input.objectType, input.objectId]),
      new Request(objectUrl(input), {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
      (response): ProductDeleteReceipt | null => {
        if (!isDeleteResponse(response) || response.sourceType !== input.objectType ||
            response.sourceId !== input.objectId || response.parentId !== input.parentId ||
            response.productId !== input.productId) return null;
        return { objectType: response.sourceType, objectId: response.sourceId, parentId: response.parentId };
      },
    );
  }

  async persona(input: PersonaRequest): Promise<ClientResult<PersonaResult>> {
    input = structuredClone(input);
    if (!isId(input.actorId) || !isId(input.workspaceId) || !isId(input.productId) ||
        !["list", "read", "create", "update"].includes(input.action) ||
        (input.personaId !== undefined && !isId(input.personaId)) ||
        (input.expectedRevision !== undefined && !isRevision(input.expectedRevision))) {
      return { status: "rejected", error: "Invalid Persona origin or revision" };
    }
    if (
      (input.action === "read" || input.action === "update") &&
      input.personaId === undefined
    ) {
      return { status: "rejected", error: "A Persona identity is required" };
    }
    if (
      (input.action === "create" || input.action === "update") &&
      (input.fields === undefined || input.submittedDraft === undefined)
    ) {
      return { status: "rejected", error: "A submitted Persona draft is required" };
    }
    if (input.action === "update" && input.expectedRevision === undefined) {
      return { status: "rejected", error: "A Persona revision is required" };
    }

    if (input.action === "list" || input.action === "read") {
      const url = productUrl(input.workspaceId, input.productId);
      url.pathname += "/personas";
      if (input.action === "read") {
        const personaId = input.personaId;
        if (personaId === undefined) {
          return { status: "rejected", error: "A Persona identity is required" };
        }
        url.pathname += `/${encodeURIComponent(personaId)}`;
      }
      const scope = captureOrigin(input);
      if (scope === null) return { status: "rejected", error: "Invalid or obsolete Persona origin" };
      try {
        const outcome = await this.client.request(new Request(url, { method: "GET" }));
        if (!scope.isCurrent()) return { status: "failed", error: "Persona origin is obsolete" };
        if (outcome.kind === "transport-error") return { status: "unavailable", error: outcome.error };
        if (!outcome.response.ok) return {
          status: outcome.status >= 500 ? "unavailable" : "rejected",
          error: outcome.status,
        };
        const data: unknown = await outcome.response.json();
        if (!scope.isCurrent()) return { status: "failed", error: "Persona origin is obsolete" };
        if (!isPersonaReadResponse(data, input) ||
            (input.action === "read" &&
              (data.personas.length !== 1 || data.personas[0].id !== input.personaId))) {
          return { status: "failed", error: "Persona results do not match their origin" };
        }
        return { status: "confirmed", data };
      } catch (error) {
        return { status: "unavailable", error };
      } finally {
        scope.release();
      }
    }

    const fields = input.fields === undefined ? null : personaFields(input.fields);
    if (fields === null) return { status: "rejected", error: "Invalid Persona fields" };
    const url = productUrl(input.workspaceId, input.productId);
    url.pathname += "/personas";
    let body: ProductPersonaCreateTransportRequest | ProductPersonaUpdateTransportRequest;
    if (input.action === "create") {
      if (fields.name === undefined || fields.description === undefined || fields.attributes === undefined) {
        return { status: "rejected", error: "Persona creation requires name, description and attributes" };
      }
      body = { fields: { name: fields.name, description: fields.description, attributes: fields.attributes } };
    } else {
      if (input.personaId === undefined || input.expectedRevision === undefined) {
        return { status: "rejected", error: "A Persona identity and revision are required" };
      }
      url.pathname += `/${encodeURIComponent(input.personaId)}`;
      body = { fields, expectedRevision: input.expectedRevision };
    }
    return this.write(
      input,
      JSON.stringify([input.actorId, input.workspaceId, input.productId, "persona", input.personaId ?? "new"]),
      new Request(url, {
        method: input.action === "create" ? "POST" : "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
      (response): PersonaResult | null => {
        if (!isPersonaSaveResponse(response) || response.productId !== input.productId ||
            (input.action === "update" && response.id !== input.personaId) ||
            (input.action === "update" && input.expectedRevision !== undefined && response.revision <= input.expectedRevision) ||
            response.changedFields.some((field) => !(field in fields))) return null;
        return { personas: [], saved: { id: response.id, changedFields: response.changedFields, revision: response.revision } };
      },
    );
  }

  private async write<T>(
    origin: ProductOrigin,
    key: string,
    request: Request,
    decode: (value: unknown, sessionId: string) => T | null,
  ): Promise<ClientResult<T>> {
    if (this.pendingCommands.has(key)) {
      return { status: "failed", error: "A matching Product command is already pending" };
    }
    const scope = captureOrigin(origin);
    if (scope === null || !this.client.isCurrentConfirmedContext({
      actorId: origin.actorId, workspaceId: origin.workspaceId, sessionId: scope.sessionId,
    })) {
      scope?.release();
      return { status: "rejected", error: "Product command has no matching confirmed session" };
    }
    this.pendingCommands.add(key);
    const confirmedOrigin = { actorId: origin.actorId, workspaceId: origin.workspaceId, sessionId: scope.sessionId };
    try {
      const outcome = await this.client.request(request);
      if (!scope.isCurrent() || !this.client.isCurrentConfirmedContext(confirmedOrigin)) return { status: "uncertain", error: "Product command origin changed after dispatch" };
      if (outcome.kind === "transport-error") {
        return { status: "uncertain", error: outcome.error };
      }
      if (!outcome.response.ok) {
        return {
          status: outcome.status === 408 || outcome.status >= 500 ? "uncertain" : "rejected",
          error: outcome.status,
        };
      }
      const body: unknown = await outcome.response.json();
      if (!scope.isCurrent() || !this.client.isCurrentConfirmedContext(confirmedOrigin)) return { status: "uncertain", error: "Product command origin changed after dispatch" };
      const result = decode(body, scope.sessionId);
      return result === null
        ? { status: "uncertain", error: "The Product receipt does not match its origin" }
        : { status: "confirmed", data: result };
    } catch (error) {
      return { status: error instanceof MissingSessionCsrfError ? "rejected" : "uncertain", error };
    } finally {
      this.pendingCommands.delete(key);
      scope.release();
    }
  }
}

// 
