import {
  ProductBacklogInterface,
  type ClientResult,
  type ProductContentReceipt,
  type ProductContentSubmission,
} from "../api/ProductBacklogInterface";
import { DeliveryScopeInterface } from "../api/DeliveryScopeInterface";
import type { TaskContentFields, TaskContentTransportResponse } from "../api/workSchemas";
import type { BrowserJsonValue } from "../models/browserCategories";
import type {
  CanonicalWorkItemBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../models/browserProjections";
import { objectSaveQueryKeys, queryClient, type QueryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type SaveFields = Readonly<Record<string, BrowserJsonValue>>;

type SaveOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  fields: SaveFields;
  submittedDraft: SaveFields;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;

export type ObjectSaveSubmission =
  | (SaveOrigin &
      Readonly<{
        kind: "product";
        productId: string;
        objectType: CanonicalWorkItemBrowserProjection["objectType"];
        objectId?: string;
        parentId?: string;
        parentRevision?: number;
        expectedRevision?: number;
        operationId?: string;
      }>)
  | (SaveOrigin &
      Readonly<{
        kind: "delivery";
        projectId: string;
        sprintId: string;
        objectType: "task";
        objectId: string;
        expectedRevision: number;
      }>);

export type MutationOutcome = ClientResult<ProductContentReceipt | TaskContentTransportResponse>;

// The popup owns the draft and must return null if its originating selection
// has been replaced. Marking a field confirmed must not change its value.
export interface ObjectSaveDraftAdapter {
  read(submission: ObjectSaveSubmission): SaveFields | null;
  confirm(
    submission: ObjectSaveSubmission,
    result: Readonly<{ objectId: string; revision: number; unchangedFields: SaveFields }>,
  ): void;
}

type SavePhase =
  | "idle"
  | "pending"
  | "confirmed"
  | "rejected"
  | "failed"
  | "unavailable"
  | "uncertain";

class ReceiptMismatchError extends Error {}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isJsonValue(value: unknown): value is BrowserJsonValue {
  if (
    value === null ||
    typeof value === "string" ||
    typeof value === "boolean"
  ) {
    return true;
  }
  if (typeof value === "number") {
    return Number.isFinite(value);
  }
  if (Array.isArray(value)) {
    return value.every(isJsonValue);
  }
  return isRecord(value) && Object.values(value).every(isJsonValue);
}

function isJsonRecord(
  value: unknown,
): value is Readonly<Record<string, BrowserJsonValue>> {
  return isRecord(value) && Object.values(value).every(isJsonValue);
}

function sameJson(left: BrowserJsonValue, right: BrowserJsonValue): boolean {
  if (left === right) return true;
  if (Array.isArray(left) && Array.isArray(right)) {
    return left.length === right.length && left.every((value, index) => sameJson(value, right[index]));
  }
  if (!isRecord(left) || !isRecord(right) || Array.isArray(left) || Array.isArray(right)) return false;
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every((key) =>
    Object.hasOwn(right, key) && sameJson(left[key] as BrowserJsonValue, right[key] as BrowserJsonValue));
}

function isProductReceipt(value: unknown): value is ProductContentReceipt {
  if (!isRecord(value)) {
    return false;
  }
  return (
    (value.objectType === "initiative" ||
      value.objectType === "epic" ||
      value.objectType === "story" ||
      value.objectType === "task") &&
    typeof value.objectId === "string" && value.objectId.length > 0 &&
    typeof value.productId === "string" && value.productId.length > 0 &&
    (value.parentId === null || (typeof value.parentId === "string" && value.parentId.length > 0)) &&
    Array.isArray(value.changedFields) &&
    value.changedFields.every((field: unknown) => typeof field === "string" && field.length > 0) &&
    new Set(value.changedFields).size === value.changedFields.length &&
    isRevision(value.revision) &&
    typeof value.created === "boolean" &&
    Array.isArray(value.affectedScopes) &&
    value.affectedScopes.every(isJsonRecord) &&
    (value.activityId === null || (typeof value.activityId === "string" && value.activityId.length > 0))
  );
}

function isRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isTaskContentFields(value: unknown, allowEmpty = false): value is TaskContentFields {
  if (!isRecord(value)) return false;
  const keys = Object.keys(value);
  return (allowEmpty || keys.length > 0) && keys.every((key) =>
    (key === "title" || key === "description" || key === "completionCriteria") &&
    typeof value[key] === "string");
}

function isTaskContentReceipt(value: unknown): value is TaskContentTransportResponse {
  return isRecord(value) &&
    typeof value.taskId === "string" && value.taskId.length > 0 &&
    typeof value.projectId === "string" && value.projectId.length > 0 &&
    typeof value.sprintId === "string" && value.sprintId.length > 0 &&
    isRevision(value.revision) && typeof value.activityId === "string" && value.activityId.length > 0 &&
    isTaskContentFields(value.changedFields, true);
}

function isMutationOutcome(value: unknown): value is MutationOutcome {
  if (!isRecord(value)) {
    return false;
  }
  if (value.status === "confirmed") {
    return isProductReceipt(value.data) || isTaskContentReceipt(value.data);
  }
  return (
    value.status === "rejected" ||
    value.status === "failed" ||
    value.status === "uncertain" ||
    value.status === "unavailable"
  );
}

function requireCurrentIdentity(submission: ObjectSaveSubmission): void {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (
    current === null ||
    current.actorId !== submission.actorId ||
    current.sessionId !== submission.sessionId ||
    current.workspaceId !== submission.workspaceId
  ) {
    throw new Error("The object-save identity is no longer current");
  }
}

function productScopeKey(
  actorId: string,
  workspaceId: string,
  productId: string,
): string {
  return JSON.stringify([actorId, workspaceId, productId]);
}

export class ObjectSaveMutation {
  private activeSubmission: ObjectSaveSubmission | null = null;
  private dispatchStarted = false;
  private uncertainSubmission: ObjectSaveSubmission | null = null;
  private currentPhase: SavePhase = "idle";
  private currentError: unknown;
  private readonly pausedProducts = new Set<string>();

  constructor(
    private readonly draft: ObjectSaveDraftAdapter,
    private readonly productBacklog = new ProductBacklogInterface(),
    private readonly deliveryScope = new DeliveryScopeInterface(),
    private readonly cache: QueryClient = queryClient,
  ) {}

  get pending(): boolean {
    return this.activeSubmission !== null;
  }

  get phase(): SavePhase {
    return this.currentPhase;
  }

  get error(): unknown {
    return this.currentError;
  }

  get recoverySubmission(): ObjectSaveSubmission | null {
    return this.uncertainSubmission === null ? null : structuredClone(this.uncertainSubmission);
  }

  isProductEditingPaused(
    actorId: string,
    workspaceId: string,
    productId: string,
  ): boolean {
    return this.pausedProducts.has(
      productScopeKey(actorId, workspaceId, productId),
    );
  }

  // A protected reread restores a current view; it does not confirm the
  // outcome of the earlier command. The caller retains the user's draft.
  resumeProductAfterRefresh(origin: Readonly<{ actorId: string; sessionId: string; workspaceId: string; productId: string }>): void {
    if (this.activeSubmission !== null) throw new Error("An object save is still pending");
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current === null || current.actorId !== origin.actorId || current.sessionId !== origin.sessionId ||
        current.workspaceId !== origin.workspaceId) throw new Error("The Product session changed");
    const pending = this.uncertainSubmission;
    if (pending !== null) {
      if (pending.kind !== "product" || pending.actorId !== origin.actorId || pending.sessionId !== origin.sessionId ||
          pending.workspaceId !== origin.workspaceId || pending.productId !== origin.productId) {
        throw new Error("The uncertain save belongs to another context");
      }
      this.uncertainSubmission = null;
    }
    this.pausedProducts.delete(productScopeKey(origin.actorId, origin.workspaceId, origin.productId));
    this.currentPhase = "idle";
    this.currentError = undefined;
  }

  // 
  async submit(submission: ObjectSaveSubmission): Promise<void> {
    if (this.activeSubmission !== null || this.uncertainSubmission !== null) {
      throw new Error("An object save is pending or awaiting recovery in this popup");
    }

    const snapshot = structuredClone(submission);
    requireCurrentIdentity(snapshot);

    if (
      snapshot.kind === "product" &&
      this.isProductEditingPaused(
        snapshot.actorId,
        snapshot.workspaceId,
        snapshot.productId,
      )
    ) {
      throw new Error("Product editing is paused pending recovery");
    }

    this.activeSubmission = snapshot;
    this.dispatchStarted = false;
    this.currentPhase = "pending";
    this.currentError = undefined;

    let outcome: MutationOutcome;
    try {
      outcome = await this.dispatch(snapshot);
    } catch (error) {
      this.onSettled(undefined, error);
      throw error;
    }

    this.onSettled(outcome);
    if (outcome.status !== "confirmed") {
      throw new Error(`Object save was ${outcome.status}`);
    }
  }

  reconcile(
    outcome: MutationOutcome,
    submission: ObjectSaveSubmission,
  ): void {
    if (outcome.status !== "confirmed") {
      return;
    }
    this.reconcileConfirmed(outcome, submission);
  }

  // 
  onSettled(data?: unknown, error?: unknown): void {
    const submission = this.activeSubmission;
    if (submission === null) {
      throw new Error("Object-save settlement has no pending submission");
    }

    try {
      if (error !== undefined && error !== null) {
        this.currentError = error;
        this.currentPhase = this.dispatchStarted ? "uncertain" : "failed";
        if (this.dispatchStarted && submission.kind === "product") {
          this.pauseProduct(submission);
        }
        return;
      }

      if (!isMutationOutcome(data)) {
        const contractError = new Error("The object-save outcome contract is unavailable");
        this.currentError = contractError;
        this.currentPhase = this.dispatchStarted ? "uncertain" : "unavailable";
        if (this.dispatchStarted && submission.kind === "product") this.pauseProduct(submission);
        throw contractError;
      }

      const outcome = data;
      if (outcome.status !== "confirmed") {
        this.currentPhase = outcome.status;
        this.currentError = outcome.error;
        if (outcome.status === "uncertain" && submission.kind === "product") {
          this.pauseProduct(submission);
        }
        return;
      }

      try {
        this.reconcile(outcome, submission);
      } catch (reconciliationError) {
        this.currentPhase = "uncertain";
        this.currentError = reconciliationError;
        if (submission.kind === "product") {
          this.pauseProduct(submission);
        }
        throw reconciliationError;
      }
      this.currentPhase = "confirmed";
    } finally {
      if (this.currentPhase === "uncertain") this.uncertainSubmission = submission;
      this.activeSubmission = null;
      this.dispatchStarted = false;
    }
  }

  reconcileConfirmed(
    outcome: MutationOutcome,
    submission: ObjectSaveSubmission,
  ): void {
    if (outcome.status !== "confirmed") {
      throw new Error("Object-save reconciliation requires confirmation");
    }
    const receipt = outcome.data;
    let objectId: string;
    let revision: number;
    let changedFields: readonly string[];
    let affectedScopes: readonly Readonly<Record<string, BrowserJsonValue>>[] = [];
    if (submission.kind === "product") {
      if (!isProductReceipt(receipt) || receipt.productId !== submission.productId ||
          receipt.objectType !== submission.objectType ||
          receipt.created !== (submission.objectId === undefined) ||
          (submission.objectId === undefined && !submission.parentId) ||
          (submission.objectId !== undefined && receipt.objectId !== submission.objectId) ||
          (submission.parentId !== undefined && receipt.parentId !== submission.parentId) ||
          (submission.objectId !== undefined &&
            (!isRevision(submission.expectedRevision) || receipt.revision <= submission.expectedRevision)) ||
          receipt.changedFields.some((field) => !Object.hasOwn(submission.fields, field)) ||
          receipt.affectedScopes.some((scope) =>
            (scope.workspaceId !== undefined && scope.workspaceId !== submission.workspaceId) ||
            (scope.actorId !== undefined && scope.actorId !== submission.actorId) ||
            (scope.sessionId !== undefined && scope.sessionId !== submission.sessionId) ||
            (scope.productId !== undefined && scope.productId !== submission.productId))) {
        throw new ReceiptMismatchError("The Product content receipt does not match its origin");
      }
      objectId = receipt.objectId;
      revision = receipt.revision;
      changedFields = receipt.changedFields;
      affectedScopes = receipt.affectedScopes;
    } else {
      if (!isTaskContentReceipt(receipt) || receipt.taskId !== submission.objectId ||
          receipt.projectId !== submission.projectId || receipt.sprintId !== submission.sprintId ||
          !isRevision(submission.expectedRevision) || receipt.revision <= submission.expectedRevision ||
          Object.entries(receipt.changedFields).some(([field, value]) =>
            !Object.hasOwn(submission.fields, field) || submission.fields[field] !== value)) {
        throw new ReceiptMismatchError("The delivery Task content receipt does not match its origin");
      }
      objectId = receipt.taskId;
      revision = receipt.revision;
      changedFields = Object.keys(receipt.changedFields);
    }

    // A late confirmation may settle its own request, but must not modify a
    // replacement session's cache or popup.
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current === null || current.actorId !== submission.actorId ||
        current.sessionId !== submission.sessionId || current.workspaceId !== submission.workspaceId) return;

    const scope = {
      actorId: submission.actorId, sessionId: submission.sessionId,
      workspaceId: submission.workspaceId, objectType: submission.objectType, objectId,
      ...(submission.kind === "product" ? { productId: submission.productId } :
        { projectId: submission.projectId, sprintId: submission.sprintId }),
      ...(submission.kind === "product" && submission.parentId !== undefined ? { parentId: submission.parentId } : {}),
    };
    for (const key of objectSaveQueryKeys(this.cache, scope, affectedScopes)) {
      void this.cache.invalidateQueries({ queryKey: key, exact: true });
    }

    const currentDraft = this.draft.read(submission);
    if (currentDraft !== null) {
      const unchangedFields: Record<string, BrowserJsonValue> = Object.create(null);
      for (const field of changedFields) {
        if (Object.hasOwn(currentDraft, field) && Object.hasOwn(submission.submittedDraft, field) &&
            Object.hasOwn(submission.fields, field) &&
            sameJson(currentDraft[field], submission.submittedDraft[field]) &&
            sameJson(submission.fields[field], submission.submittedDraft[field])) {
          unchangedFields[field] = currentDraft[field];
        }
      }
      this.draft.confirm(submission, { objectId, revision, unchangedFields });
    }
  }

  private async dispatch(
    submission: ObjectSaveSubmission,
  ): Promise<MutationOutcome> {
    if (!isJsonRecord(submission.fields) || !isJsonRecord(submission.submittedDraft) ||
        Object.keys(submission.fields).length === 0 ||
        Object.keys(submission.fields).some((field) => !Object.hasOwn(submission.submittedDraft, field) ||
          !sameJson(submission.fields[field], submission.submittedDraft[field]))) {
      throw new Error("Object-save fields require a matching submitted draft");
    }
    if (submission.kind === "product" && Object.keys(submission.fields).some((field) =>
      ["workflowStatus", "completionPercentage", "completed", "blocked", "ownerId",
        "reassignmentPending", "taskPoints"].includes(field))) {
      throw new Error("Task execution, ownership and estimates use separate operations");
    }
    this.requireFieldControls(submission);
    requireCurrentIdentity(submission);

    if (submission.kind === "delivery") {
      if (!isRevision(submission.expectedRevision) || !isTaskContentFields(submission.fields)) {
        throw new Error("Invalid delivery Task content or revision");
      }
      this.dispatchStarted = true;
      try {
        const data = await this.deliveryScope.PATCH(
          {
            actorId: submission.actorId,
            sessionId: submission.sessionId,
            workspaceId: submission.workspaceId,
            projectId: submission.projectId,
            sprintId: submission.sprintId,
            taskId: submission.objectId,
          },
          { fields: submission.fields, expectedRevision: submission.expectedRevision },
        );
        return { status: "confirmed", data };
      } catch (error) {
        if (error instanceof Error && error.name === "DeliveryHttpError" && "status" in error &&
            typeof error.status === "number" && error.status >= 400 &&
            error.status < 500 && error.status !== 408) {
          return { status: "rejected", error };
        }
        return { status: "uncertain", error };
      }
    }

    const input: ProductContentSubmission = {
      actorId: submission.actorId,
      workspaceId: submission.workspaceId,
      productId: submission.productId,
      objectType: submission.objectType,
      fields: submission.fields,
      submittedDraft: submission.submittedDraft,
      ...(submission.objectId !== undefined
        ? { objectId: submission.objectId }
        : {}),
      ...(submission.parentId !== undefined
        ? { parentId: submission.parentId }
        : {}),
      ...(submission.expectedRevision !== undefined
        ? { expectedRevision: submission.expectedRevision }
        : {}),
      ...(submission.operationId !== undefined
        ? { operationId: submission.operationId }
        : {}),
    };

    // 
    if (submission.objectId !== undefined) {
      if (submission.expectedRevision === undefined) {
        throw new Error("An object revision is required for editing");
      }
      this.dispatchStarted = true;
      return this.productBacklog.saveObject({
        ...input,
        objectId: submission.objectId,
        expectedRevision: submission.expectedRevision,
      });
    }

    if (submission.parentId === undefined) {
      throw new Error("A parent is required for Product object creation");
    }
    this.dispatchStarted = true;
    return this.productBacklog.saveContent(input);
  }

  private requireFieldControls(submission: ObjectSaveSubmission): void {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const draft = this.draft.read(submission);
    if (current === null || draft === null || !isJsonRecord(draft) ||
        Object.keys(submission.fields).some(field => !Object.hasOwn(draft, field) ||
          !sameJson(draft[field], submission.submittedDraft[field]))) {
      throw new Error("The object or submitted draft is no longer current");
    }
    const creating = submission.kind === "product" && submission.objectId === undefined;
    const resourceId = creating ? submission.parentId : submission.objectId;
    const revision = creating ? submission.parentRevision : submission.expectedRevision;
    const action = submission.kind === "delivery" ? "delivery_task_content" :
      creating ? "product_content_create" : "product_content_update";
    if (typeof resourceId !== "string" || !resourceId || resourceId !== resourceId.trim() || !isRevision(revision) ||
        submission.kind === "product" && (!submission.productId || submission.productId !== submission.productId.trim() ||
          creating && submission.objectType === "initiative" && resourceId !== submission.productId) ||
        submission.kind === "delivery" && (!submission.projectId || !submission.sprintId)) throw new Error("The object-save scope or revision is unavailable");
    if (!Array.isArray(submission.controls)) throw new Error("Object-save controls are unavailable");
    for (const field of [null, ...Object.keys(submission.fields)]) {
      const matching = submission.controls.filter(control => control.actorId === submission.actorId &&
        control.workspaceId === submission.workspaceId && control.resourceId === resourceId && control.action === action &&
        control.field === field && control.relationship === null && control.resourceRevision === revision);
      if (matching.length !== 1 || matching[0]?.decision !== "allowed") throw new Error("The object-save action or field is unavailable");
    }
  }

  private pauseProduct(
    submission: Extract<ObjectSaveSubmission, { kind: "product" }>,
  ): void {
    this.pausedProducts.add(
      productScopeKey(
        submission.actorId,
        submission.workspaceId,
        submission.productId,
      ),
    );
  }
}

/*  */
