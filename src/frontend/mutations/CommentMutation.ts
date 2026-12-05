import { CollaborationInterface } from "../api/CollaborationInterface";
import { ApiResponseOutcomeInterpreter } from "../api/ApiResponseOutcomeInterpreter";
import { SharedApiClient } from "../api/SharedApiClient";
import type {
  WorkCommentTransportRequest,
  WorkMessageTransportResponse,
} from "../api/collaborationSchemas";
import type { BrowserJsonValue, TaskWorkflowBrowserCategory } from "../models/browserCategories";
import type {
  CanonicalDiscussionBrowserProjection,
  CanonicalWorkItemBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../models/browserProjections";
import { deliveryQueryKeys, discussionQueryKey, queryClient, type QueryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type DiscussionScope = Pick<
  CanonicalDiscussionBrowserProjection,
  "actorId" | "workspaceId" | "ownerType" | "ownerId"
>;

export type CommentSubmissionContext = Readonly<Record<string, BrowserJsonValue>> & Readonly<{
  sessionId: string;
  currentResourceRevision: number | null;
  currentWorkflowRevision: number | null;
  currentTaskWorkflowStatus: TaskWorkflowBrowserCategory | null;
}>;
type DiscussionContext = CommentSubmissionContext;

function matchesDiscussionKey(value: unknown, scope: DiscussionScope, context: DiscussionContext): boolean {
  const expected = discussionQueryKey(scope, context);
  return Array.isArray(value) && value.length === expected.length &&
    expected.every((part, index) => value[index] === part);
}

type Submission = Readonly<{
  composerId: string;
  scope: DiscussionScope;
  context: DiscussionContext;
  draft: WorkCommentTransportRequest;
}>;

function matchesSubmission(
  submission: Submission,
  message: WorkMessageTransportResponse,
): boolean {
  return (
    typeof message.id === "string" &&
    message.id.length > 0 &&
    typeof message.createdAtUtc === "string" &&
    message.createdAtUtc.length > 0 &&
    message.ownerType === submission.scope.ownerType &&
    message.ownerId === submission.scope.ownerId &&
    message.authorId === submission.scope.actorId &&
    message.body === submission.draft.body &&
    message.flag === submission.draft.flag
  );
}

export class CommentMutation {
  private readonly pending = new Map<string, Submission>();
  private settlementOrigin: Submission | null = null;

  constructor(
    private readonly collaboration = new CollaborationInterface(),
    private readonly interpreter = new ApiResponseOutcomeInterpreter(),
    private readonly queries: QueryClient = queryClient,
    private readonly api = new SharedApiClient(),
  ) {}

  refreshConfirmedMessage(
    scope: DiscussionScope,
    context: DiscussionContext,
  ): void {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      current === null || current.actorId !== scope.actorId ||
      current.workspaceId !== scope.workspaceId ||
      typeof context.sessionId !== "string" || context.sessionId !== current.sessionId
    ) return;

    const validId = (value: BrowserJsonValue | undefined): value is string =>
      typeof value === "string" && value.length > 0 && value.trim() === value;
    const productContext = validId(context.productId) &&
      context.projectId === undefined && context.sprintId === undefined;
    const deliveryContext = scope.ownerType === "task" && context.productId === undefined &&
      validId(context.projectId) && validId(context.sprintId);
    if (!productContext && !deliveryContext) return;

    // Popup query keys retain their instance and selection sequence, so find
    // every matching discussion rather than invalidating a guessed prefix.
    for (const { queryKey } of this.queries.getQueryCache().getAll()) {
      const origin = queryKey[4];
      if (
        queryKey[0] !== "shared-object-popup" || queryKey[2] !== "discussion" ||
        !matchesDiscussionKey(queryKey[5], scope, context) ||
        typeof origin !== "object" || origin === null || Array.isArray(origin)
      ) continue;
      const read = origin as Record<string, unknown>;
      if (
        read.actorId === scope.actorId && read.sessionId === context.sessionId &&
        read.workspaceId === scope.workspaceId && read.objectType === scope.ownerType &&
        read.objectId === scope.ownerId && read.productId === context.productId &&
        read.projectId === context.projectId && read.sprintId === context.sprintId
      ) void this.queries.invalidateQueries({ queryKey, exact: true });
    }

    if (scope.ownerType === "task") {
      void this.queries.invalidateQueries({
        queryKey: deliveryQueryKeys.forYou(current), exact: true,
      });
    }
  }

  canSubmit(
    composerId: string,
    scope: DiscussionScope,
    context: DiscussionContext,
    access: ScopedControlAccessBrowserProjection,
    draft: WorkCommentTransportRequest,
  ): boolean {
    try {
      this.validateSubmission(composerId, scope, context, access, draft);
      return true;
    } catch {
      return false;
    }
  }

  canCompose(
    composerId: string,
    scope: DiscussionScope,
    context: DiscussionContext,
    access: ScopedControlAccessBrowserProjection,
    draft: WorkCommentTransportRequest,
  ): boolean {
    try {
      this.validateSubmission(composerId, scope, context, access, draft, false);
      return true;
    } catch {
      return false;
    }
  }

  async submit(
    composerId: string,
    scope: DiscussionScope,
    context: DiscussionContext,
    access: ScopedControlAccessBrowserProjection,
    draft: WorkCommentTransportRequest,
  ): Promise<void> {
    this.validateSubmission(composerId, scope, context, access, draft);

    const submission: Submission = {
      composerId,
      scope: {
        actorId: scope.actorId,
        workspaceId: scope.workspaceId,
        ownerType: scope.ownerType,
        ownerId: scope.ownerId,
      },
      context: structuredClone(context),
      draft: {
        body: draft.body,
        flag: draft.flag,
        revision: draft.revision,
        context: { ...draft.context },
      },
    };
    this.pending.set(composerId, submission);

    try {
      let message: WorkMessageTransportResponse;
      try {
        message = await this.collaboration.comment(
          submission.scope,
          submission.draft,
        );
      } catch (error) {
        this.settleOrigin(submission, undefined, error);
        return;
      }
      this.settleOrigin(submission, message, null);
    } finally {
      if (this.pending.get(composerId) === submission) {
        this.pending.delete(composerId);
      }
    }
  }

  private validateSubmission(
    composerId: string,
    scope: DiscussionScope,
    context: DiscussionContext,
    access: ScopedControlAccessBrowserProjection,
    draft: WorkCommentTransportRequest,
    requireBody = true,
  ): void {
    if (this.pending.has(composerId)) {
      throw new Error("A comment submission is already pending for this composer");
    }
    if (scope.ownerType !== "epic" && scope.ownerType !== "task") {
      throw new TypeError("Comments are available only for Epics and Tasks");
    }
    if (requireBody && draft.body.trim().length === 0) {
      throw new TypeError("A comment body must not be blank");
    }
    if (draft.flag !== null && draft.flag !== "review") {
      throw new TypeError("Invalid comment flag");
    }
    if (draft.flag === "review" && scope.ownerType !== "task") {
      throw new TypeError("A Review flag requires a Task in Review");
    }
    if (!Number.isSafeInteger(draft.revision) || draft.revision < 0) {
      throw new TypeError("A comment requires a current object revision");
    }
    const validId = (value: unknown): value is string =>
      typeof value === "string" && value.length > 0 && value.trim() === value;
    if (
      !validId(composerId) || !validId(scope.actorId) ||
      !validId(scope.workspaceId) || !validId(scope.ownerId) ||
      !validId(context.sessionId) ||
      !this.api.isCurrentConfirmedContext({
        actorId: scope.actorId, workspaceId: scope.workspaceId, sessionId: context.sessionId,
      })
    ) {
      throw new Error("The comment session or workspace is no longer current");
    }
    if (
      (draft.context.productId !== undefined &&
        (!validId(draft.context.productId) || context.productId !== draft.context.productId ||
          context.projectId !== undefined || context.sprintId !== undefined)) ||
      (draft.context.productId === undefined &&
        (scope.ownerType !== "task" || context.productId !== undefined ||
          !validId(draft.context.projectId) || !validId(draft.context.sprintId) ||
          context.projectId !== draft.context.projectId ||
          context.sprintId !== draft.context.sprintId))
    ) {
      throw new Error("Comment context does not match its originating selection");
    }
    if (access.resourceRevision !== draft.revision) {
      throw new Error("Comment control does not match the object revision");
    }

    const item = this.requireCurrentObject(composerId, scope, context, draft.revision);
    if (context.currentResourceRevision !== item.revision ||
        context.currentTaskWorkflowStatus !== (item.objectType === "task" ? item.workflowStatus ?? null : null) ||
        access.workflowRevision !== context.currentWorkflowRevision) {
      throw new Error("The comment decision basis is stale or unavailable");
    }
    if (draft.flag === "review") this.requireCurrentReviewState(item);
    this.requireCurrentCommentDecision(composerId, scope, context, access);
  }

  settle(
    composerId: string,
    message: WorkMessageTransportResponse | null,
    error: unknown,
  ): void {
    const submission = this.pending.get(composerId);
    if (submission === undefined) {
      throw new Error("No pending comment submission for this composer");
    }

    try {
      if (error !== null && error !== undefined) {
        this.reconcileFailure(composerId, error);
        return;
      }
      if (message === null || !matchesSubmission(submission, message)) {
        this.reconcileFailure(
          composerId,
          new Error("The comment result does not match its submission"),
        );
        return;
      }

      this.reconcileConfirmed(composerId, message);
    } finally {
      if (this.pending.get(composerId) === submission) {
        this.pending.delete(composerId);
      }
    }
  }

  onSettled(
    data: WorkMessageTransportResponse | undefined,
    error: unknown,
  ): void {
    const submission = this.settlementOrigin;
    if (
      submission === null ||
      this.pending.get(submission.composerId) !== submission
    ) {
      throw new Error("Comment settlement has no matching submission origin");
    }
    this.settle(submission.composerId, data === undefined ? null : data, error);
  }

  reconcileConfirmed(
    composerId: string,
    message: WorkMessageTransportResponse,
  ): void {
    const submission = this.pending.get(composerId);
    if (submission === undefined || !matchesSubmission(submission, message)) {
      throw new Error("The confirmed comment does not match its submission");
    }

    this.refreshConfirmedMessage(submission.scope, submission.context);
    // A fulfilled submit is the confirmation for the popup, which owns the
    // draft and must compare it with the submitted snapshot before clearing.
  }

  reconcileFailure(composerId: string, error: unknown): void {
    if (!this.pending.has(composerId)) {
      throw new Error("No pending comment submission for this composer");
    }

    // The original draft remains owned by the popup. Propagate the actual
    // response or error rather than representing settlement as confirmation.
    const outcome = this.interpreter.interpret(error);
    if (outcome.kind === "http") {
      throw outcome.response;
    }
    throw outcome.error;
  }

  private settleOrigin(
    submission: Submission,
    data: WorkMessageTransportResponse | undefined,
    error: unknown,
  ): void {
    if (this.pending.get(submission.composerId) !== submission) {
      throw new Error("Obsolete comment settlement");
    }

    const previousOrigin = this.settlementOrigin;
    this.settlementOrigin = submission;
    try {
      this.onSettled(data, error);
    } finally {
      this.settlementOrigin = previousOrigin;
    }
  }

  private requireCurrentCommentDecision(
    composerId: string,
    scope: DiscussionScope,
    context: DiscussionContext,
    access: ScopedControlAccessBrowserProjection,
  ): void {
    if (
      access.actorId !== scope.actorId ||
      access.workspaceId !== scope.workspaceId ||
      access.resourceId !== scope.ownerId ||
      access.action !== "comment_create" || access.field !== null || access.relationship !== null ||
      access.decision !== "allowed"
    ) {
      throw new Error("Comment access is denied, unavailable, or mismatched");
    }

    const discussion = this.currentPopupRead(
      composerId, scope, context, "discussion",
    )?.data as CanonicalDiscussionBrowserProjection | undefined;
    const current = discussion?.postingControl;
    if (
      discussion?.actorId !== scope.actorId || discussion.workspaceId !== scope.workspaceId ||
      discussion.ownerType !== scope.ownerType || discussion.ownerId !== scope.ownerId ||
      current === null || current === undefined ||
      current.actorId !== access.actorId || current.workspaceId !== access.workspaceId ||
      current.resourceId !== access.resourceId || current.action !== access.action ||
      current.field !== access.field || current.relationship !== access.relationship ||
      current.decision !== access.decision || current.resourceRevision !== access.resourceRevision ||
      current.workflowRevision !== access.workflowRevision ||
      current.permittedWorkflowDestinations.length !== access.permittedWorkflowDestinations.length ||
      current.permittedWorkflowDestinations.some((status, i) => status !== access.permittedWorkflowDestinations[i])
    ) {
      throw new Error("Comment control is not the current scoped posting decision");
    }

    // The matched posting control includes the independent body disclosure decision.
    // The server also checks any Review flag and current Task state on commit.
  }

  private requireCurrentObject(
    composerId: string,
    scope: DiscussionScope,
    context: DiscussionContext,
    revision: number,
  ): CanonicalWorkItemBrowserProjection {
    const item = this.currentPopupRead(composerId, scope, context, "object")
      ?.data as CanonicalWorkItemBrowserProjection | undefined;
    if (item?.actorId !== scope.actorId || item.workspaceId !== scope.workspaceId ||
        item.objectType !== scope.ownerType || item.id !== scope.ownerId || item.revision !== revision) {
      throw new Error("A current comment owner projection is required");
    }
    return item;
  }

  private requireCurrentReviewState(task: CanonicalWorkItemBrowserProjection): void {
    // The comment request's Task revision covers its workflow state.
    if (task.objectType !== "task" || task.workflowStatus !== "review") {
      throw new Error("A current Task in Review is required");
    }
  }

  private currentPopupRead(
    composerId: string,
    scope: DiscussionScope,
    context: DiscussionContext,
    kind: "object" | "discussion",
  ): { data: unknown } | undefined {
    const query = this.queries.getQueryCache().findAll({ type: "active" }).find((entry) => {
      const key = entry.queryKey;
      const origin = key[4];
      if (key[0] !== "shared-object-popup" || key[1] !== composerId || key[2] !== kind ||
          (kind === "discussion" && !matchesDiscussionKey(key[5], scope, context)) ||
          typeof origin !== "object" || origin === null || Array.isArray(origin) ||
          entry.state.status !== "success" || entry.state.fetchStatus !== "idle" || entry.state.isInvalidated) return false;
      const read = origin as Record<string, unknown>;
      return read.actorId === scope.actorId && read.sessionId === context.sessionId &&
        read.workspaceId === scope.workspaceId && read.objectType === scope.ownerType &&
        read.objectId === scope.ownerId && read.productId === context.productId &&
        read.projectId === context.projectId && read.sprintId === context.sprintId;
    });
    return query === undefined ? undefined : { data: query.state.data };
  }
}

// 
