import { QueryClient } from "@tanstack/react-query";
import { ApiResponseOutcomeInterpreter } from "../api/ApiResponseOutcomeInterpreter";
import { SharedApiClient } from "../api/SharedApiClient";
import {
  WorkspaceContextInterface,
  type PersonalArrangementCall,
} from "../api/WorkspaceContextInterface";
import type {
  PersonalArrangementTransportRequest,
  PersonalArrangementTransportResponse,
} from "../api/personalArrangementSchemas";
import type { TaskWorkflowBrowserCategory } from "../models/browserCategories";
import type { PersonalBoardArrangementBrowserProjection } from "../models/browserProjections";
import type { PersonalArrangementSaveBrowserLedger } from "../state/operationCoordination";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type ArrangementContext = Pick<
  PersonalBoardArrangementBrowserProjection,
  "workspaceId" | "accountId" | "personalContext"
>;

type PreferenceStatus =
  | "loading"
  | "saving"
  | "confirmed"
  | "denied"
  | "rejected"
  | "conflict"
  | "unavailable"
  | "uncertain"
  | "stale";

type PreferenceSnapshot = Readonly<{
  ledger: PersonalArrangementSaveBrowserLedger;
  status: PreferenceStatus;
}>;

type InFlight =
  | { kind: "read"; token: symbol }
  | {
      kind: "write";
      token: symbol;
      columns: readonly TaskWorkflowBrowserCategory[];
      expectedRevision: number;
      receipt: PersonalArrangementTransportResponse | null;
    };

type Entry = {
  sessionId: string;
  snapshot: PreferenceSnapshot;
  inFlight: InFlight | null;
};

type SettlementOrigin = Readonly<{
  context: ArrangementContext;
  entry: Entry;
  token: symbol;
}>;

class ArrangementFailure extends Error {
  constructor(
    readonly status: Exclude<PreferenceStatus, "loading" | "saving" | "confirmed">,
  ) {
    super(`Personal arrangement ${status}`);
    this.name = "ArrangementFailure";
  }
}

const entries = new Map<string, Entry>();
const listeners = new Set<() => void>();
const mutationClient = new QueryClient();
const sessionEvidence = new SharedApiClient();

function keyOf(context: ArrangementContext): string {
  return JSON.stringify([
    context.workspaceId,
    context.accountId,
    context.personalContext,
  ]);
}

function copyContext(context: ArrangementContext): ArrangementContext {
  return {
    workspaceId: context.workspaceId,
    accountId: context.accountId,
    personalContext: context.personalContext,
  };
}

function notify(): void {
  for (const listener of listeners) {
    listener();
  }
}

function update(
  entry: Entry,
  ledger: PersonalArrangementSaveBrowserLedger,
  status: PreferenceStatus,
): void {
  entry.snapshot = { ledger, status };
  notify();
}

function isCurrent(context: ArrangementContext, sessionId: string): boolean {
  const accepted = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    accepted !== null &&
    accepted.actorId === context.accountId &&
    accepted.sessionId === sessionId &&
    accepted.workspaceId === context.workspaceId
  );
}

function currentArrangement(
  context: ArrangementContext,
): PersonalBoardArrangementBrowserProjection {
  const arrangement = UseWorkspaceUiStore.getState().personalArrangements.find(
    (item) =>
      item.workspaceId === context.workspaceId &&
      item.accountId === context.accountId &&
      item.personalContext === context.personalContext,
  );
  if (arrangement === undefined) {
    throw new Error("The personal arrangement is not present in the UI store");
  }
  return arrangement;
}

function sameColumns(
  left: readonly TaskWorkflowBrowserCategory[],
  right: readonly TaskWorkflowBrowserCategory[],
): boolean {
  const leftSet = new Set(left);
  const rightSet = new Set(right);
  return (
    leftSet.size === rightSet.size &&
    [...leftSet].every (column => rightSet.has(column))
  );
}

function isColumn(value: unknown): value is TaskWorkflowBrowserCategory {
  return (
    value === "backlog" ||
    value === "in_progress" ||
    value === "review" ||
    value === "done"
  );
}

function isRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= -1;
}

function parseArrangement(
  value: unknown,
): PersonalArrangementTransportResponse {
  if (
    typeof value !== "object" ||
    value === null ||
    !("workspaceId" in value) ||
    typeof value.workspaceId !== "string" ||
    !("accountId" in value) ||
    typeof value.accountId !== "string" ||
    !("personalContext" in value) ||
    typeof value.personalContext !== "string" ||
    !("revision" in value) ||
    !isRevision(value.revision) ||
    !("collapsedColumns" in value) ||
    !Array.isArray(value.collapsedColumns)
  ) {
    throw new Error("Invalid personal arrangement response");
  }

  const columns: TaskWorkflowBrowserCategory[] = [];
  for (const column of value.collapsedColumns) {
    if (!isColumn(column)) {
      throw new Error("Invalid personal arrangement column");
    }
    columns.push(column);
  }
  if (value.revision === -1 && columns.length !== 0) {
    throw new Error("An absent personal arrangement must be empty");
  }

  return {
    workspaceId: value.workspaceId,
    accountId: value.accountId,
    personalContext: value.personalContext,
    collapsedColumns: columns,
    revision: value.revision,
  };
}

function matches(
  context: ArrangementContext,
  response: PersonalArrangementTransportResponse,
): boolean {
  return (
    response.workspaceId === context.workspaceId &&
    response.accountId === context.accountId &&
    response.personalContext === context.personalContext
  );
}

function failureForHttp(
  response: Response,
  isWrite: boolean,
): ArrangementFailure {
  if (response.status === 401 || response.status === 403) {
    return new ArrangementFailure("denied");
  }
  if (response.status === 409) {
    return new ArrangementFailure("conflict");
  }
  if (response.status === 408 || response.status >= 500) {
    return new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
  }
  if (response.status >= 400 && response.status < 500) {
    return new ArrangementFailure("rejected");
  }
  return new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
}

UseWorkspaceUiStore.subscribe((state, previous) => {
  const oldContext = previous.acceptedContext;
  const nextContext = state.acceptedContext;
  if (
    oldContext !== null &&
    (nextContext === null ||
      nextContext.actorId !== oldContext.actorId ||
      nextContext.sessionId !== oldContext.sessionId)
  ) {
    entries.clear();
    notify();
  }
});

export class PersonalArrangementMutation {
  private readonly interpreter = new ApiResponseOutcomeInterpreter();
  private settlementOrigin: SettlementOrigin | null = null;

  constructor(
    private readonly workspaceContext = new WorkspaceContextInterface(),
  ) {}

  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }

  getSnapshot(context: ArrangementContext): PreferenceSnapshot | null {
    const entry = entries.get(keyOf(context));
    return entry === undefined ? null : entry.snapshot;
  }

  // A failed Board read cannot be used as a basis for later automatic saves.
  // A later confirmed operation can supersede an earlier read; pending toggles cannot.
  noteReadFailure(
    context: ArrangementContext,
    sessionId: string,
    status: "denied" | "unavailable",
  ): void {
    if (!isCurrent(context, sessionId)) return;
    const key = keyOf(context);
    let entry = entries.get(key);
    if (entry === undefined) {
      entry = {
        sessionId,
        inFlight: null,
        snapshot: {
          ledger: {
            ...copyContext(context),
            confirmedRevision: null,
            savePending: false,
            queuedCollapsedColumns: null,
            automaticSavesStopped: true,
          },
          status,
        },
      };
      entries.set(key, entry);
      notify();
      return;
    }
    if (entry.sessionId !== sessionId) return;
    update(entry, { ...entry.snapshot.ledger, automaticSavesStopped: true }, status);
  }

  // 
  async save(
    arrangement: PersonalBoardArrangementBrowserProjection,
  ): Promise<void> {
    const context = copyContext(arrangement);
    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      accepted === null ||
      accepted.actorId !== context.accountId ||
      accepted.workspaceId !== context.workspaceId
    ) {
      throw new Error("Personal arrangement scope is not current");
    }

    const local = currentArrangement(context);
    const columns = [...local.collapsedColumns];
    const localRevision = isRevision(local.confirmedRevision)
      ? local.confirmedRevision
      : null;
    const key = keyOf(context);
    let entry = entries.get(key);

    if (entry === undefined) {
      entry = {
        sessionId: accepted.sessionId,
        inFlight: null,
        snapshot: {
          ledger: {
            ...context,
            confirmedRevision: localRevision,
            savePending: false,
            queuedCollapsedColumns: columns,
            automaticSavesStopped: false,
          },
          status: localRevision === null ? "loading" : "saving",
        },
      };
      entries.set(key, entry);
      notify();
    } else {
      if (entry.sessionId !== accepted.sessionId) {
        throw new Error("Personal arrangement belongs to a different session");
      }
      update(
        entry,
        {
          ...entry.snapshot.ledger,
          // An independent confirmed Board read may have refreshed the store
          // since the previous queue completed. Never replace an in-flight basis.
          confirmedRevision:
            entry.inFlight === null && !entry.snapshot.ledger.automaticSavesStopped
              ? localRevision
              : entry.snapshot.ledger.confirmedRevision,
          queuedCollapsedColumns: columns,
        },
        entry.snapshot.status,
      );
    }

    if (entry.snapshot.ledger.automaticSavesStopped || entry.inFlight !== null) {
      return;
    }

    if (entry.snapshot.ledger.confirmedRevision === null) {
      await this.readRevision(context, entry);
      return;
    }

    await this.advanceQueue(context);
  }

  // 
  settle(
    context: ArrangementContext,
    result: PersonalArrangementTransportResponse | null,
    error: unknown,
  ): void {
    const entry = entries.get(keyOf(context));
    if (entry === undefined || entry.inFlight?.kind !== "write") {
      return;
    }

    const operation = entry.inFlight;
    entry.inFlight = null;
    const ledger = { ...entry.snapshot.ledger, savePending: false };

    if (!isCurrent(context, entry.sessionId)) {
      update(entry, { ...ledger, automaticSavesStopped: true }, "stale");
      return;
    }

    if (error !== null && error !== undefined) {
      let status: PreferenceStatus;
      if (error instanceof ArrangementFailure) {
        status = error.status;
      } else {
        const interpreted = this.interpreter.interpret(error);
        status =
          interpreted.kind === "http"
            ? failureForHttp(interpreted.response, true).status
            : "uncertain";
      }
      update(entry, { ...ledger, automaticSavesStopped: true }, status);
      return;
    }

    if (
      result === null ||
      operation.receipt !== result ||
      !matches(context, result) ||
      result.revision !== operation.expectedRevision + 1 ||
      !sameColumns(operation.columns, result.collapsedColumns)
    ) {
      update(entry, { ...ledger, automaticSavesStopped: true }, "uncertain");
      return;
    }

    UseWorkspaceUiStore.getState().confirmPersonalArrangement(result);
    const local = currentArrangement(context);
    const queued = sameColumns(local.collapsedColumns, result.collapsedColumns)
      ? null
      : [...local.collapsedColumns];
    const stopped = ledger.automaticSavesStopped;
    update(
      entry,
      {
        ...ledger,
        confirmedRevision: result.revision,
        queuedCollapsedColumns: queued,
      },
      stopped ? entry.snapshot.status : queued === null ? "confirmed" : "saving",
    );

    if (!stopped && queued !== null) {
      void this.advanceQueue(context);
    }
  }

  onSettled(
    data: PersonalArrangementTransportResponse | undefined,
    error: unknown,
  ): void {
    const origin = this.settlementOrigin;
    if (origin === null) {
      throw new Error("Personal arrangement settlement has no originating scope");
    }

    const current = entries.get(keyOf(origin.context));
    if (
      current !== origin.entry ||
      current.inFlight?.kind !== "write" ||
      current.inFlight.token !== origin.token
    ) {
      return;
    }
    this.settle(origin.context, data === undefined ? null : data, error);
  }

  async advanceQueue(context: ArrangementContext): Promise<void> {
    const originContext = copyContext(context);
    const entry = entries.get(keyOf(originContext));
    if (entry === undefined) {
      return;
    }

    const ledger = entry.snapshot.ledger;
    if (
      ledger.automaticSavesStopped ||
      entry.inFlight !== null ||
      ledger.savePending ||
      ledger.queuedCollapsedColumns === null ||
      ledger.confirmedRevision === null
    ) {
      return;
    }
    if (!isCurrent(originContext, entry.sessionId)) {
      update(entry, { ...ledger, automaticSavesStopped: true }, "stale");
      return;
    }
    if (!isRevision(ledger.confirmedRevision) ||
        !Number.isSafeInteger(ledger.confirmedRevision + 1)) {
      update(entry, { ...ledger, automaticSavesStopped: true }, "unavailable");
      return;
    }

    const local = currentArrangement(originContext);
    const columns = [...local.collapsedColumns];
    const request: PersonalArrangementTransportRequest = {
      collapsedColumns: columns,
      revision: ledger.confirmedRevision,
    };
    const token = Symbol("personal-arrangement-save");
    const operation: Extract<InFlight, { kind: "write" }> = {
      kind: "write",
      token,
      columns,
      expectedRevision: request.revision,
      receipt: null,
    };
    entry.inFlight = operation;
    update(
      entry,
      { ...ledger, savePending: true, queuedCollapsedColumns: null },
      "saving",
    );

    const callbackOwner = new PersonalArrangementMutation(this.workspaceContext);
    callbackOwner.settlementOrigin = { context: originContext, entry, token };
    const mutation = mutationClient.getMutationCache().build<
      PersonalArrangementTransportResponse,
      unknown,
      PersonalArrangementTransportRequest,
      unknown
    >(mutationClient, {
      retry: false,
      mutationFn: async (body) => {
        // TanStack may defer mutationFn, so recheck the captured session and
        // its CSRF evidence immediately before dispatching the protected PUT.
        if (
          entries.get(keyOf(originContext)) !== entry ||
          entry.inFlight?.kind !== "write" ||
          entry.inFlight.token !== token ||
          !isCurrent(originContext, entry.sessionId)
        ) {
          throw new ArrangementFailure("stale");
        }
        if (!sessionEvidence.isCurrentConfirmedContext({
          actorId: originContext.accountId,
          sessionId: entry.sessionId,
          workspaceId: originContext.workspaceId,
        })) {
          throw new ArrangementFailure("unavailable");
        }
        const response = await this.requestArrangement(
          {
            method: "PUT",
            ...originContext,
            requestBody: body,
          },
          originContext,
        );
        if (
          response.revision !== body.revision + 1 ||
          !sameColumns(columns, response.collapsedColumns)
        ) {
          throw new ArrangementFailure("uncertain");
        }
        operation.receipt = response;
        return response;
      },
      onSettled: (data, error) => callbackOwner.onSettled(data, error),
    });

    try {
      await mutation.execute(request);
    } catch (error) {
      if (!(error instanceof ArrangementFailure)) {
        throw error;
      }
      // The scoped settlement has already published this failure.
    }
  }

  private async readRevision(
    context: ArrangementContext,
    entry: Entry,
  ): Promise<void> {
    const token = Symbol("personal-arrangement-read");
    entry.inFlight = { kind: "read", token };
    update(entry, entry.snapshot.ledger, "loading");

    let response: PersonalArrangementTransportResponse;
    try {
      response = await this.requestArrangement(
        { method: "GET", ...context },
        context,
      );
    } catch (error) {
      if (!(error instanceof ArrangementFailure)) {
        throw error;
      }
      if (
        entries.get(keyOf(context)) !== entry ||
        entry.inFlight?.token !== token
      ) {
        return;
      }
      entry.inFlight = null;
      const status = isCurrent(context, entry.sessionId)
        ? error.status
        : "stale";
      update(
        entry,
        { ...entry.snapshot.ledger, automaticSavesStopped: true },
        status,
      );
      return;
    }

    if (
      entries.get(keyOf(context)) !== entry ||
      entry.inFlight?.token !== token
    ) {
      return;
    }
    entry.inFlight = null;
    if (!isCurrent(context, entry.sessionId)) {
      update(
        entry,
        { ...entry.snapshot.ledger, automaticSavesStopped: true },
        "stale",
      );
      return;
    }

    UseWorkspaceUiStore.getState().acceptPersonalArrangement(response);
    const local = currentArrangement(context);
    const queued = sameColumns(local.collapsedColumns, response.collapsedColumns)
      ? null
      : [...local.collapsedColumns];
    const stopped = entry.snapshot.ledger.automaticSavesStopped;
    update(
      entry,
      {
        ...entry.snapshot.ledger,
        confirmedRevision: response.revision,
        queuedCollapsedColumns: queued,
      },
      stopped ? entry.snapshot.status : queued === null ? "confirmed" : "saving",
    );
    if (!stopped && queued !== null) {
      await this.advanceQueue(context);
    }
  }

  private async requestArrangement(
    call: PersonalArrangementCall,
    context: ArrangementContext,
  ): Promise<PersonalArrangementTransportResponse> {
    const isWrite = call.method === "PUT";
    let outcome: unknown;
    try {
      outcome = await this.workspaceContext.personalArrangement(call);
    } catch {
      throw new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
    }

    if (
      typeof outcome !== "object" ||
      outcome === null ||
      !("kind" in outcome)
    ) {
      throw new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
    }
    if (outcome.kind === "transport-error" && "error" in outcome) {
      this.interpreter.interpret(outcome.error);
      throw new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
    }
    if (
      outcome.kind !== "http" ||
      !("response" in outcome) ||
      !(outcome.response instanceof Response)
    ) {
      throw new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
    }

    const interpreted = this.interpreter.interpret(outcome.response);
    if (interpreted.kind !== "http") {
      throw new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
    }
    const response = interpreted.response;
    if (!response.ok) {
      throw failureForHttp(response, isWrite);
    }

    let result: PersonalArrangementTransportResponse;
    try {
      const body: unknown = await response.json();
      result = parseArrangement(body);
    } catch {
      throw new ArrangementFailure(isWrite ? "uncertain" : "unavailable");
    }
    if (!matches(context, result)) {
      throw new ArrangementFailure(isWrite ? "uncertain" : "stale");
    }
    return result;
  }
}

// 
