import type { QueryClient } from "@tanstack/react-query";
import { DeliveryScopeInterface } from "../api/DeliveryScopeInterface";
import { digestRecoverableEnvelope } from "../api/SharedApiClient";
import type { StoryMembershipCommandEnvelope } from "../api/recoverableCommandContracts";
import type { StoryMembershipTransportReceipt } from "../api/operationSchemas";
import type { MembershipRevision } from "../api/workSchemas";
import type { AuthenticatedSessionIdentityBrowserProjection } from "../models/browserProjections";
import { deliveryQueryKeys, proposalQueryKeys } from "../queries/QueryClient";
import type { RecoverableCommandBrowserValue, RecoverableOperationBrowserState, StorySprintMembershipCoordinationBrowserLedger } from "../state/operationCoordination";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import { getCommittedSession } from "./AccountSignInMutation";

export type MembershipOrigin = Readonly<{
  actorId: string; sessionId: string; workspaceId: string; projectId: string; sprintId: string; storyId: string;
}>;
type Entry = { origin: MembershipOrigin; operation: RecoverableOperationBrowserState };

/** Both admission and removal retain their original command under the same session guard. */
export class StoryMembershipMutation {
  private entries = new Map<string, Entry>();
  private listeners = new Set<() => void>();
  private ledger: StorySprintMembershipCoordinationBrowserLedger = { entries: [] };
  private disposed = false;
  constructor(private readonly queryClient: QueryClient, private readonly session: AuthenticatedSessionIdentityBrowserProjection,
    private readonly delivery = new DeliveryScopeInterface()) {}
  private key(origin: MembershipOrigin): string { return JSON.stringify([origin.workspaceId, origin.projectId, origin.sprintId, origin.storyId]); }
  private active(origin: MembershipOrigin): boolean {
    const session = getCommittedSession();
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    return !this.disposed && session !== null && session.accountId === this.session.accountId &&
      session.sessionId === this.session.sessionId && session.originatingAttemptId === this.session.originatingAttemptId &&
      context !== null && context.actorId === origin.actorId && context.sessionId === origin.sessionId &&
      context.workspaceId === origin.workspaceId && origin.actorId === this.session.accountId && origin.sessionId === this.session.sessionId;
  }
  readonly getLedger = (): StorySprintMembershipCoordinationBrowserLedger => this.ledger;
  readonly subscribe = (listener: () => void): (() => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  dispose(): void { this.disposed = true; this.entries.clear(); this.listeners.clear(); this.ledger = { entries: [] }; }
  private publish(): void {
    this.ledger = { entries: [...this.entries.values()].map(({ origin, operation }) => ({ workspaceId: origin.workspaceId,
      projectId: origin.projectId, sprintId: origin.sprintId, storyId: origin.storyId, operation })) };
    this.listeners.forEach((listener) => listener());
  }
  private phase(entry: Entry, phase: RecoverableOperationBrowserState["phase"]): void {
    entry.operation = { ...entry.operation, phase }; this.publish();
  }
  private release(entry: Entry): void { this.entries.delete(this.key(entry.origin)); this.publish(); }
  private reject(entry: Entry): void {
    // A rejected request may have observed stale input. Mark only its source read
    // stale; do not refresh shared projections as if it had committed.
    const key = entry.operation.command.operationKind === "story.membership.admit"
      ? deliveryQueryKeys.proposals(entry.origin) : deliveryQueryKeys.outlineWork(entry.origin);
    void this.queryClient.invalidateQueries({ queryKey: key, exact: true, refetchType: "none" });
    this.release(entry);
  }
  private confirmed(entry: Entry, receipt: StoryMembershipTransportReceipt): void {
    if (!this.active(entry.origin)) { this.phase(entry, "uncertain"); return; }
    const { origin } = entry;
    const keys = new Map<string, readonly unknown[]>();
    const add = (key: readonly unknown[]) => keys.set(JSON.stringify(key), key);
    proposalQueryKeys(this.queryClient, { ...origin, formerDestinationsKnown: true }).forEach(add);
    add(deliveryQueryKeys.outlineWork(origin)); add(deliveryQueryKeys.proposals(origin));
    add(deliveryQueryKeys.boardWork(origin)); add(deliveryQueryKeys.forYou(origin));
    const former = receipt.proposalEffect?.formerSprintId;
    if (former && former !== origin.sprintId) {
      proposalQueryKeys(this.queryClient, { actorId: origin.actorId, sessionId: origin.sessionId,
        workspaceId: origin.workspaceId, sprintId: former, formerDestinationsKnown: true }).forEach(add);
    }
    keys.forEach((key) => { void this.queryClient.invalidateQueries({ queryKey: key, exact: true }); });
    this.release(entry);
  }
  async submit(origin: MembershipOrigin, action: "admit" | "remove", revisions: readonly MembershipRevision[], stillCurrent: () => boolean): Promise<"confirmed" | "rejected" | "uncertain"> {
    if (!this.active(origin) || !stillCurrent() || this.entries.has(this.key(origin))) throw new Error("Membership operation is already guarded or its session changed");
    const copy = structuredClone(revisions);
    if (!copy.some((r) => r.resourceType === "story" && r.resourceId === origin.storyId) ||
        !copy.some((r) => r.resourceType === "sprint" && r.resourceId === origin.sprintId)) throw new Error("Membership revision basis is incomplete");
    const operationKind = action === "admit" ? "story.membership.admit" : "story.membership.remove";
    const envelope = { version: 1, operationKind, scope: { actorId: origin.actorId, workspaceId: origin.workspaceId,
      projectId: origin.projectId, sprintId: origin.sprintId }, intent: { storyId: origin.storyId }, expectedRevisions: copy } as StoryMembershipCommandEnvelope;
    const command = { actorId: origin.actorId, workspaceId: origin.workspaceId, operationKind,
      operationId: crypto.randomUUID(), envelope, intentDigest: await digestRecoverableEnvelope(envelope) } as RecoverableCommandBrowserValue;
    if (!this.active(origin) || !stillCurrent() || this.entries.has(this.key(origin))) throw new Error("Membership operation is already guarded or its session changed");
    const entry: Entry = { origin: structuredClone(origin), operation: { command, phase: "pending", receipt: null } };
    this.entries.set(this.key(origin), entry); this.publish();
    try {
      if (action === "admit") {
        const receipt = await this.delivery.admitStory(origin, command);
        this.confirmed(entry, receipt);
        return this.entries.has(this.key(origin)) ? "uncertain" : "confirmed";
      }
      const result = await this.delivery.removeFromSprint(command, origin);
      if (result.kind === "success") {
        this.confirmed(entry, result.data);
        return this.entries.has(this.key(origin)) ? "uncertain" : "confirmed";
      }
      if (result.kind === "httpFailure" && result.status >= 400 && result.status < 500 && result.status !== 408) {
        this.reject(entry); return "rejected";
      }
    } catch (error) {
      if (error instanceof Error && "status" in error && typeof error.status === "number" &&
          error.status >= 400 && error.status < 500 && error.status !== 408) {
        this.reject(entry); return "rejected";
      }
    }
    if (!this.disposed) this.phase(entry, "uncertain");
    return "uncertain";
  }
  async recover(origin: MembershipOrigin): Promise<"confirmed" | "rejected" | "uncertain"> {
    const entry = this.entries.get(this.key(origin));
    if (!entry || entry.operation.phase !== "uncertain" || !this.active(entry.origin)) throw new Error("No current uncertain membership operation");
    this.phase(entry, "pending");
    let result: Awaited<ReturnType<DeliveryScopeInterface["readMembershipOutcome"]>>;
    try { result = await this.delivery.readMembershipOutcome(entry.operation.command, entry.origin); }
    catch { if (!this.disposed) this.phase(entry, "uncertain"); return "uncertain"; }
    if (result.kind === "success" && this.active(entry.origin)) {
      if (result.data.state === "rejected") { this.reject(entry); return "rejected"; }
      // The interface validates the outcome's original digest and membership receipt.
      this.confirmed(entry, result.data.receipt as StoryMembershipTransportReceipt);
      return "confirmed";
    }
    if (!this.disposed) this.phase(entry, "uncertain");
    return "uncertain";
  }
}
