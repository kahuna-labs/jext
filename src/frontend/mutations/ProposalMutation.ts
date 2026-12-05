import { PlanProposalInterface, ProposalCommandError } from "../api/PlanProposalInterface";
import type { HandoffSprintChoices } from "../api/PlanProposalInterface";
import { digestRecoverableEnvelope } from "../api/SharedApiClient";
import { MutationObserver } from "@tanstack/react-query";
import { proposalReceiptMatchesIntent } from "../api/recoverableCommandContracts";
import type { ProposalCommandEnvelope } from "../api/recoverableCommandContracts";
import { proposalQueryKeys, queryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import { getCommittedSession } from "./AccountSignInMutation";
import type {
  OperationOutcomeTransportResponse,
  ProposalCommandTransportReceipt,
} from "../api/operationSchemas";
import type { AuthenticatedSessionIdentityBrowserProjection, CurrentStoryProposalBrowserProjection } from "../models/browserProjections";
import type {
  RecoverableCommandBrowserValue,
  RecoverableOperationBrowserState,
  StoryProposalCoordinationBrowserLedger,
} from "../state/operationCoordination";

export type ProposalOrigin = Readonly<{
  actorId: string;
  workspaceId: string;
  sourceType: "epic" | "story" | "task";
  sourceId: string;
  affectedStoryIds: readonly string[];
  productId?: string;
  projectId?: string;
  sprintId?: string;
  formerDestinations: readonly CurrentStoryProposalBrowserProjection[];
}>;

export type ProposalSubmission = Readonly<{
  origin: ProposalOrigin;
  command: RecoverableCommandBrowserValue;
  /** All origin-bound affected-Story pages, in continuation order, for an Epic. */
  affectedStoryPages?: readonly HandoffSprintChoices[];
}>;

type ProposalCommandInput<E = ProposalCommandEnvelope> = E extends ProposalCommandEnvelope
  ? Pick<E, "operationKind" | "intent" | "expectedRevisions"> : never;

/** The caller supplies captured intent and revisions; the mutation creates the wire identity. */
export type ProposalDraft = Readonly<{
  origin: ProposalOrigin;
  proposal: ProposalCommandInput;
  operationId?: string;
  affectedStoryPages?: readonly HandoffSprintChoices[];
}>;

export type MutationOutcome =
  | Readonly<{
      kind: "confirmed";
      receipt: ProposalCommandTransportReceipt;
    }>
  | Readonly<{
      kind: "recovered";
      outcome: OperationOutcomeTransportResponse;
    }>
  | Readonly<{ kind: "rejected" }>
  | Readonly<{ kind: "uncertain" }>;

type PendingEntry = {
  readonly submission: ProposalSubmission;
  readonly sessionId: string;
  operation: RecoverableOperationBrowserState;
};

type SettlementContext = Readonly<{
  submission: ProposalSubmission;
  recovery: boolean;
  failed: boolean;
}>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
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

function isProposalOutcome(
  value: unknown,
): value is OperationOutcomeTransportResponse & {
  receipt: ProposalCommandTransportReceipt | null;
} {
  return (
    isRecord(value) &&
    typeof value.operationKind === "string" &&
    typeof value.operationId === "string" &&
    typeof value.intentDigest === "string" &&
    (value.state === "confirmed" || value.state === "rejected") &&
    ((value.state === "confirmed") === (value.receipt !== null)) &&
    (value.receipt === null || isProposalReceipt(value.receipt))
  );
}

function sameValue(left: unknown, right: unknown): boolean {
  if (left === right) {
    return true;
  }

  if (Array.isArray(left) && Array.isArray(right)) {
    return (
      left.length === right.length &&
      left.every((value, index) => sameValue(value, right[index]))
    );
  }

  if (!isRecord(left) || !isRecord(right)) {
    return false;
  }

  const leftKeys = Object.keys(left);
  const rightKeys = Object.keys(right);
  return (
    leftKeys.length === rightKeys.length &&
    leftKeys.every(
      (key) =>
        Object.prototype.hasOwnProperty.call(right, key) &&
        sameValue(left[key], right[key]),
    )
  );
}

function validateSubmission(input: ProposalSubmission): void {
  const { origin, command } = input;

  if (
    origin.actorId !== command.actorId ||
    origin.workspaceId !== command.workspaceId ||
    command.envelope.version !== 1 ||
    command.operationKind !== command.envelope.operationKind ||
    !command.operationId || command.operationId.trim() !== command.operationId ||
    !/^sha256=[0-9a-f]{64}$/.test(command.intentDigest)
  ) {
    throw new TypeError("Proposal origin and command identity do not match");
  }

  if (
    origin.affectedStoryIds.length === 0 ||
    new Set(origin.affectedStoryIds).size !== origin.affectedStoryIds.length
  ) {
    throw new TypeError("A proposal requires distinct affected Stories");
  }

  if (
    origin.sourceType === "story" &&
    (origin.affectedStoryIds.length !== 1 ||
      origin.affectedStoryIds[0] !== origin.sourceId)
  ) {
    throw new TypeError("The Story source does not match the affected Story");
  }

  const revisionResources = new Set<string>();
  for (const revision of command.envelope.expectedRevisions) {
    const key = JSON.stringify([revision.resourceType, revision.resourceId]);
    if (!revision.resourceId || !Number.isSafeInteger(revision.revision) || revision.revision < 0 || revisionResources.has(key)) {
      throw new TypeError("Invalid or duplicate expected revision resource");
    }
    revisionResources.add(key);
  }

  const formerStoryIds = new Set<string>();
  for (const proposal of origin.formerDestinations) {
    if (
      proposal.workspaceId !== origin.workspaceId ||
      !origin.affectedStoryIds.includes(proposal.storyId) ||
      formerStoryIds.has(proposal.storyId)
    ) {
      throw new TypeError("Former proposal does not match the proposal origin");
    }
    formerStoryIds.add(proposal.storyId);
  }

  const envelope = proposalEnvelope(command);
  const intent = envelope.intent;
  if (envelope.scope.actorId !== origin.actorId || envelope.scope.workspaceId !== origin.workspaceId ||
    (origin.productId !== undefined && origin.productId !== intent.productId)) {
    throw new TypeError("Proposal intent does not match its origin");
  }
  const revisionFor = (type: string, id: string) => envelope.expectedRevisions.find(
    (revision) => revision.resourceType === type && revision.resourceId === id,
  )?.revision;
  if (!intent.productId || (envelope.operationKind !== "proposal.story.remove" &&
      (!envelope.intent.destinationProjectId || !envelope.intent.destinationSprintId ||
       revisionFor("sprint", envelope.intent.destinationSprintId) === undefined))) {
    throw new TypeError("Proposal destination and revision are required");
  }
  if (envelope.operationKind === "proposal.epic.handoff") {
    if (origin.sourceType !== "epic" || origin.sourceId !== envelope.intent.epicId ||
      (origin.projectId !== undefined && origin.projectId !== envelope.intent.destinationProjectId) ||
      (origin.sprintId !== undefined && origin.sprintId !== envelope.intent.destinationSprintId) ||
      !sameValue(origin.affectedStoryIds, envelope.intent.affectedStories.map((story) => story.storyId))) {
      throw new TypeError("Epic proposal intent does not match its origin");
    }
    if (revisionFor("epic", envelope.intent.epicId) === undefined ||
      !envelope.intent.affectedStories.every((story) => revisionFor("story", story.storyId) === story.storyRevision &&
        (story.formerProposalId === null
          ? story.formerProposalRevision === null && story.formerSprintId === null
          : Boolean(story.formerProposalId && story.formerSprintId) && story.formerProposalRevision !== null &&
            revisionFor("story_proposal", story.formerProposalId) === story.formerProposalRevision))) {
      throw new TypeError("Epic Story and proposal revisions are required");
    }
    validateEpicPages(input, envelope);
  } else if (origin.sourceType !== "story" || origin.sourceId !== envelope.intent.storyId ||
    (envelope.operationKind !== "proposal.story.remove" &&
      ((origin.projectId !== undefined && origin.projectId !== envelope.intent.destinationProjectId) ||
       (origin.sprintId !== undefined && origin.sprintId !== envelope.intent.destinationSprintId)))) {
    throw new TypeError("Story proposal intent does not match its origin");
  }
  if (envelope.operationKind !== "proposal.epic.handoff" &&
    (!envelope.intent.storyId || revisionFor("story", envelope.intent.storyId) === undefined ||
      (envelope.operationKind !== "proposal.story.create" &&
        (!envelope.intent.formerProposalId || !envelope.intent.formerSprintId ||
          revisionFor("story_proposal", envelope.intent.formerProposalId) === undefined)))) {
    throw new TypeError("Story and former proposal revisions are required");
  }
  for (const proposal of origin.formerDestinations) {
    const former = envelope.operationKind === "proposal.epic.handoff"
      ? envelope.intent.affectedStories.find((story) => story.storyId === proposal.storyId)
      : envelope.operationKind === "proposal.story.create" ? undefined : envelope.intent;
    if (former === undefined || former.formerProposalId !== proposal.proposalId ||
      former.formerSprintId !== proposal.sprintId ||
      !command.envelope.expectedRevisions.some((revision) => revision.resourceType === "story_proposal" &&
        revision.resourceId === proposal.proposalId && revision.revision === proposal.revision)) {
      throw new TypeError("Former proposal does not match the retained intent and revision");
    }
  }
}

function proposalEnvelope(command: RecoverableCommandBrowserValue): ProposalCommandEnvelope {
  const envelope = command.envelope;
  switch (envelope.operationKind) {
    case "proposal.story.create":
    case "proposal.story.move":
    case "proposal.story.remove":
    case "proposal.epic.handoff":
      return envelope;
    default:
      throw new TypeError("A proposal command is required");
  }
}

function validateEpicPages(
  input: ProposalSubmission,
  envelope: Extract<ProposalCommandEnvelope, { operationKind: "proposal.epic.handoff" }>,
): void {
  const pages = input.affectedStoryPages;
  if (pages === undefined || pages.length === 0) throw new TypeError("Complete Epic choice pages are required");
  const revisions = envelope.expectedRevisions;
  const epicRevision = revisions.find((entry) => entry.resourceType === "epic" && entry.resourceId === envelope.intent.epicId)?.revision;
  const sprintRevision = revisions.find((entry) => entry.resourceType === "sprint" && entry.resourceId === envelope.intent.destinationSprintId)?.revision;
  let continuation: string | null = null;
  const eligible: typeof envelope.intent.affectedStories[number][] = [];
  const seen = new Set<string>();
  const continuations = new Set<string>();
  for (const [index, page] of pages.entries()) {
    if (page.kind !== "affectedStories" || page.actorId !== input.origin.actorId ||
      page.workspaceId !== input.origin.workspaceId || page.productId !== envelope.intent.productId ||
      page.sourceType !== "epic" || page.sourceId !== envelope.intent.epicId ||
      page.projectId !== envelope.intent.destinationProjectId || page.sprintId !== envelope.intent.destinationSprintId ||
      page.sourceRevision !== epicRevision || page.sprintRevision !== sprintRevision ||
      page.requestContinuation !== continuation ||
      (index < pages.length - 1 && (page.complete || page.continuation === null)) ||
      (index === pages.length - 1 && (!page.complete || page.continuation !== null))) {
      throw new TypeError("Epic choice page does not match the original handoff");
    }
    if (page.continuation !== null) {
      if (continuations.has(page.continuation)) throw new TypeError("Epic choice continuation repeats");
      continuations.add(page.continuation);
    }
    continuation = page.continuation;
    for (const story of page.stories) {
      if (seen.has(story.storyId) || story.eligible === null) throw new TypeError("Epic choices are incomplete");
      seen.add(story.storyId);
      if (!story.eligible) continue;
      if (story.proposal === undefined) throw new TypeError("Epic proposal evidence is undisclosed");
      eligible.push(story.proposal === null
        ? { storyId: story.storyId, storyRevision: story.revision,
            formerProposalId: null, formerProposalRevision: null, formerSprintId: null }
        : { storyId: story.storyId, storyRevision: story.revision,
            formerProposalId: story.proposal.proposalId, formerProposalRevision: story.proposal.revision,
            formerSprintId: story.proposal.sprintId });
    }
  }
  if (eligible.length === 0 || !sameValue(eligible, envelope.intent.affectedStories)) {
    throw new TypeError("The complete eligible Epic Story set does not match the proposal intent");
  }
}

function validateReceipt(
  input: ProposalSubmission,
  receipt: ProposalCommandTransportReceipt,
): void {
  if (receipt.operationId !== input.command.operationId) {
    throw new TypeError("Proposal receipt does not match the operation");
  }

  const expected = new Set(input.origin.affectedStoryIds);
  const received = new Set<string>();
  for (const story of receipt.stories) {
    if (!expected.has(story.storyId) || received.has(story.storyId)) {
      throw new TypeError("Proposal receipt contains an unexpected Story");
    }
    received.add(story.storyId);
  }

  if (received.size !== expected.size) {
    throw new TypeError("Proposal receipt does not cover every affected Story");
  }
  if (!proposalReceiptMatchesIntent(proposalEnvelope(input.command), input.command.operationId, receipt)) {
    throw new TypeError("Proposal receipt does not match the retained intent");
  }
}

function receiptRecord(receipt: ProposalCommandTransportReceipt): NonNullable<RecoverableOperationBrowserState["receipt"]> {
  return { operationId: receipt.operationId, stories: receipt.stories.map((story) => ({ ...story })) };
}

export class ProposalMutation {
  private readonly entries = new Map<string, PendingEntry>();
  private readonly listeners = new Set<() => void>();
  private ledger: StoryProposalCoordinationBrowserLedger = { entries: [] };
  private settlementContext: SettlementContext | null = null;
  private disposed = false;

  constructor(
    private readonly planProposal = new PlanProposalInterface(),
    private readonly session?: AuthenticatedSessionIdentityBrowserProjection,
  ) {}

  private isActive(): boolean {
    const current = getCommittedSession();
    return !this.disposed && (this.session === undefined || (
      current !== null && current.accountId === this.session.accountId &&
      current.sessionId === this.session.sessionId &&
      current.originatingAttemptId === this.session.originatingAttemptId
    ));
  }

  dispose(): void {
    this.disposed = true;
    this.entries.clear();
    this.listeners.clear();
    this.ledger = { entries: [] };
  }

  readonly getLedger = (): StoryProposalCoordinationBrowserLedger =>
    this.ledger;

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  isBlocked(workspaceId: string, storyId: string): boolean {
    return this.entries.has(this.storyKey(workspaceId, storyId));
  }

  /** Return the retained origin and command, including Epic pages, for Retry on any screen. */
  getSubmission(workspaceId: string, storyId: string): ProposalSubmission | null {
    if (!this.isActive()) return null;
    const entry = this.entries.get(this.storyKey(workspaceId, storyId));
    return entry === undefined ? null : structuredClone(entry.submission);
  }

  async prepareSubmission(input: ProposalDraft): Promise<ProposalSubmission> {
    if (!this.isActive()) throw new Error("The proposal session is no longer current");
    const draft = structuredClone(input);
    if (this.session !== undefined && draft.origin.actorId !== this.session.accountId) {
      throw new Error("The proposal actor does not match the session");
    }
    const envelope = {
      version: 1,
      operationKind: draft.proposal.operationKind,
      scope: { actorId: draft.origin.actorId, workspaceId: draft.origin.workspaceId },
      intent: draft.proposal.intent,
      expectedRevisions: draft.proposal.expectedRevisions,
    } as ProposalCommandEnvelope;
    const operationId = draft.operationId ?? globalThis.crypto.randomUUID();
    const intentDigest = await digestRecoverableEnvelope(envelope);
    if (!this.isActive()) throw new Error("The proposal session is no longer current");
    const command = { actorId: draft.origin.actorId, workspaceId: draft.origin.workspaceId,
      operationKind: envelope.operationKind, operationId, envelope, intentDigest,
    } as RecoverableCommandBrowserValue<ProposalCommandEnvelope>;
    const submission: ProposalSubmission = { origin: draft.origin, command,
      ...(draft.affectedStoryPages === undefined ? {} : { affectedStoryPages: draft.affectedStoryPages }) };
    validateSubmission(submission);
    return submission;
  }

  async submit(input: ProposalSubmission | ProposalDraft): Promise<void> {
    if (!this.isActive()) throw new Error("The proposal session is no longer current");
    if (this.session !== undefined && input.origin.actorId !== this.session.accountId) {
      throw new Error("The proposal actor does not match the session");
    }
    const submission = "command" in input ? input : await this.prepareSubmission(input);
    validateSubmission(submission);
    const entry = this.begin(submission);
    let settlementError: unknown;
    const observer = new MutationObserver<ProposalCommandTransportReceipt, unknown, void>(queryClient, {
      mutationFn: () => this.planProposal.proposal(entry.submission.command),
      onSettled: (data, error) => {
        if (!this.isActive()) return;
        try {
          this.forwardSettlement(entry.submission, false, error !== null, data, error);
        } catch (caught) {
          settlementError = caught;
        }
      },
    });
    await observer.mutate();
    if (!this.isActive()) throw new Error("The proposal session is no longer current");
    if (settlementError !== undefined) throw settlementError;
  }

  async remove(input: ProposalSubmission | ProposalDraft): Promise<void> {
    if (!this.isActive()) throw new Error("The proposal session is no longer current");
    if (this.session !== undefined && input.origin.actorId !== this.session.accountId) {
      throw new Error("The proposal actor does not match the session");
    }
    const submission = "command" in input ? input : await this.prepareSubmission(input);
    validateSubmission(submission);
    if (submission.origin.affectedStoryIds.length !== 1) {
      throw new TypeError("Proposal removal requires one affected Story");
    }

    if (submission.command.envelope.operationKind !== "proposal.story.remove") {
      throw new TypeError("A proposal removal command is required");
    }
    await this.submit(submission);
  }

  settle(input: ProposalSubmission, outcome: MutationOutcome): void {
    const entry = this.requireEntry(input);
    if (outcome.kind !== "uncertain") this.requireCurrentContext(entry);

    switch (outcome.kind) {
      case "confirmed":
        this.reconcileConfirmed(entry.submission, outcome);
        return;
      case "recovered":
        this.reconcileOutcome(entry.submission, outcome);
        return;
      case "rejected":
        this.updatePhase(entry, "rejected");
        this.refreshAndRelease(entry);
        return;
      case "uncertain":
        this.updatePhase(entry, "uncertain");
        return;
    }
  }

  settleRemoval(input: ProposalSubmission, outcome: MutationOutcome): void {
    this.settle(input, outcome);
  }

  // 
  async recover(input: ProposalSubmission): Promise<void> {
    const entry = this.requireEntry(input);
    if (entry.operation.phase !== "uncertain") {
      throw new Error("Only an unresolved proposal can be recovered");
    }
    if (!this.matchesCurrentContext(entry)) throw new Error("The proposal context is no longer current");
    this.updatePhase(entry, "pending");

    let data: unknown;
    try {
      data = await this.planProposal.readOutcome(entry.submission.command);
    } catch (error) {
      this.forwardSettlement(entry.submission, true, true, undefined, error);
      throw error;
    }

    this.forwardSettlement(entry.submission, true, false, data, undefined);
  }

  async recoverOutcome(input: ProposalSubmission): Promise<void> {
    await this.recover(input);
  }

  /** Retry an unresolved command with its original identity and envelope. */
  async retry(input: ProposalSubmission): Promise<void> {
    const entry = this.requireEntry(input);
    if (entry.operation.phase !== "uncertain" || !this.matchesCurrentContext(entry)) {
      throw new Error("Only a current unresolved proposal can be retried");
    }
    this.updatePhase(entry, "pending");
    try {
      const receipt = await this.planProposal.proposal(entry.submission.command);
      if (!this.isActive()) throw new Error("The proposal session is no longer current");
      this.reconcileConfirmed(entry.submission, { kind: "confirmed", receipt });
    } catch (error) {
      // A failed replay is not evidence that the original command failed.
      if (this.isActive()) this.updatePhase(entry, "uncertain");
      throw error;
    }
  }

  // 
  reconcileOutcome(input: ProposalSubmission, outcome: MutationOutcome): void {
    const entry = this.requireEntry(input);
    if (outcome.kind !== "recovered") {
      throw new TypeError("A recovery outcome is required");
    }

    this.requireCurrentContext(entry);
    try {
      const recovered = outcome.outcome;
      const command = entry.submission.command;
      if (!isProposalOutcome(recovered) ||
        recovered.operationKind !== command.operationKind ||
        recovered.operationId !== command.operationId ||
        recovered.intentDigest !== command.intentDigest) {
        throw new TypeError("Recovery outcome does not match the original command");
      }
      if (recovered.state === "confirmed") {
        if (recovered.receipt === null) throw new TypeError("A proposal receipt is required");
        validateReceipt(entry.submission, recovered.receipt);
        this.updatePhase(entry, "confirmed", receiptRecord(recovered.receipt));
      } else {
        this.updatePhase(entry, "rejected");
      }
    } catch (error) {
      this.updatePhase(entry, "uncertain");
      throw error;
    }
    this.refreshAndRelease(entry);
  }

  reconcileConfirmed(input: ProposalSubmission, outcome: MutationOutcome): void {
    if (outcome.kind === "recovered") {
      this.reconcileOutcome(input, outcome);
      return;
    }
    const entry = this.requireEntry(input);
    if (outcome.kind !== "confirmed") {
      throw new TypeError("A direct proposal receipt is required");
    }

    this.requireCurrentContext(entry);
    try {
      if (!isProposalReceipt(outcome.receipt)) throw new TypeError("Invalid proposal receipt");
      validateReceipt(entry.submission, outcome.receipt);
    } catch (error) {
      this.updatePhase(entry, "uncertain");
      throw error;
    }
    this.updatePhase(entry, "confirmed", receiptRecord(outcome.receipt));
    this.refreshAndRelease(entry);
  }

  // 
  onSettled(data?: unknown, error?: unknown): void {
    const context = this.settlementContext;
    if (context === null) {
      throw new Error("Proposal settlement origin is unavailable");
    }

    const entry = this.requireEntry(context.submission);
    if (!this.matchesCurrentContext(entry)) {
      this.updatePhase(entry, "uncertain");
      return;
    }

    if (context.failed) {
      this.settle(context.submission, { kind: !context.recovery && error instanceof ProposalCommandError && error.outcome !== "uncertain" ? "rejected" : "uncertain" });
      return;
    }

    if (context.recovery) {
      if (!isProposalOutcome(data)) {
        this.settle(context.submission, { kind: "uncertain" });
        throw new TypeError("Invalid proposal recovery outcome");
      }
      this.settle(context.submission, { kind: "recovered", outcome: data });
      return;
    }

    if (!isProposalReceipt(data)) {
      this.settle(context.submission, { kind: "uncertain" });
      throw new TypeError("Invalid proposal receipt");
    }
    this.settle(context.submission, { kind: "confirmed", receipt: data });
  }

  private begin(input: ProposalSubmission): PendingEntry {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || context.actorId !== input.origin.actorId ||
      context.workspaceId !== input.origin.workspaceId ||
      (this.session !== undefined && context.sessionId !== this.session.sessionId)) {
      throw new Error("A matching proposal context is required");
    }
    for (const storyId of input.origin.affectedStoryIds) {
      if (this.isBlocked(input.origin.workspaceId, storyId)) {
        throw new Error("An affected Story already has a guarded proposal");
      }
    }

    const submission = structuredClone(input);
    const entry: PendingEntry = {
      submission,
      sessionId: context.sessionId,
      operation: {
        command: submission.command,
        phase: "pending",
        receipt: null,
      },
    };

    for (const storyId of submission.origin.affectedStoryIds) {
      this.entries.set(this.storyKey(submission.origin.workspaceId, storyId), entry);
    }
    this.publish();
    return entry;
  }

  private matchesCurrentContext(entry: PendingEntry): boolean {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    return context !== null && context.actorId === entry.submission.origin.actorId &&
      context.workspaceId === entry.submission.origin.workspaceId && context.sessionId === entry.sessionId;
  }

  private requireCurrentContext(entry: PendingEntry): void {
    if (!this.matchesCurrentContext(entry)) {
      this.updatePhase(entry, "uncertain");
      throw new Error("The proposal context changed; its outcome is uncertain");
    }
  }

  private requireEntry(input: ProposalSubmission): PendingEntry {
    if (!this.isActive()) throw new Error("The proposal session is no longer current");
    const firstStoryId = input.origin.affectedStoryIds[0];
    if (firstStoryId === undefined) {
      throw new TypeError("A proposal requires an affected Story");
    }

    const entry = this.entries.get(
      this.storyKey(input.origin.workspaceId, firstStoryId),
    );
    if (entry === undefined || !sameValue(entry.submission, input)) {
      throw new Error("Proposal submission does not match a retained operation");
    }

    for (const storyId of entry.submission.origin.affectedStoryIds) {
      if (
        this.entries.get(
          this.storyKey(entry.submission.origin.workspaceId, storyId),
        ) !== entry
      ) {
        throw new Error("Proposal Story guards do not match the retained operation");
      }
    }

    return entry;
  }

  private updatePhase(
    entry: PendingEntry,
    phase: RecoverableOperationBrowserState["phase"],
    receipt: RecoverableOperationBrowserState["receipt"] = entry.operation.receipt,
  ): void {
    entry.operation = {
      command: entry.submission.command,
      phase,
      receipt,
    };
    this.publish();
  }

  private forwardSettlement(
    submission: ProposalSubmission,
    recovery: boolean,
    failed: boolean,
    data: unknown,
    error: unknown,
  ): void {
    if (!this.isActive()) throw new Error("The proposal session is no longer current");
    const previous = this.settlementContext;
    this.settlementContext = { submission, recovery, failed };
    try {
      this.onSettled(data, error);
    } finally {
      this.settlementContext = previous;
    }
  }

  private refreshAndRelease(entry: PendingEntry): void {
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    const origin = entry.submission.origin;
    if (context !== null && context.actorId === origin.actorId && context.workspaceId === origin.workspaceId &&
      context.sessionId === entry.sessionId) {
      const identity = { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId };
      const all = proposalQueryKeys(queryClient, { ...identity, formerDestinationsKnown: false });
      const keys = new Map<string, readonly unknown[]>();
      const add = (key: readonly unknown[]) => keys.set(JSON.stringify(key), key);
      if (entry.operation.phase !== "confirmed") {
        // A rejected command can reflect a conflict, so reload the originating workspace.
        all.forEach(add);
      } else {
        const envelope = proposalEnvelope(entry.submission.command);
        // Available-work pages, hierarchy and popup reads can span Sprint destinations.
        all.filter((key) => ["plan-work", "plan-epic-stories", "product-backlog", "shared-object-popup"].includes(String(key[0]))).forEach(add);
        const scopes: Array<{ projectId?: string; sprintId: string }> = [];
        if (envelope.operationKind !== "proposal.story.remove") {
          scopes.push({ projectId: envelope.intent.destinationProjectId, sprintId: envelope.intent.destinationSprintId });
        }
        const former = envelope.operationKind === "proposal.epic.handoff"
          ? envelope.intent.affectedStories.map((story) => ({ storyId: story.storyId, sprintId: story.formerSprintId }))
          : envelope.operationKind === "proposal.story.create" ? []
            : [{ storyId: envelope.intent.storyId, sprintId: envelope.intent.formerSprintId }];
        for (const destination of former) {
          if (destination.sprintId === null) continue;
          // The intent binds the former Sprint; its Project is not part of the command.
          scopes.push({ sprintId: destination.sprintId });
        }
        for (const scope of scopes) {
          proposalQueryKeys(queryClient, { ...identity, ...scope, formerDestinationsKnown: true }).forEach(add);
        }
      }
      for (const key of keys.values()) void queryClient.invalidateQueries({ queryKey: key, exact: true });
    }
    for (const storyId of origin.affectedStoryIds) {
      this.entries.delete(this.storyKey(origin.workspaceId, storyId));
    }
    this.publish();
  }

  private publish(): void {
    const entries: StoryProposalCoordinationBrowserLedger["entries"][number][] =
      [];
    for (const entry of new Set(this.entries.values())) {
      for (const storyId of entry.submission.origin.affectedStoryIds) {
        entries.push({
          workspaceId: entry.submission.origin.workspaceId,
          storyId,
          operation: structuredClone(entry.operation),
        });
      }
    }
    this.ledger = { entries };
    for (const listener of this.listeners) {
      listener();
    }
  }

  private storyKey(workspaceId: string, storyId: string): string {
    return JSON.stringify([workspaceId, storyId]);
  }
}

// 
