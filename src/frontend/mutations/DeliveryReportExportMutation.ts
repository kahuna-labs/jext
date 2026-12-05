import { useCallback, useLayoutEffect, useReducer, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  DeliveryReportingInterface,
  type ReportExportContext,
} from "../api/DeliveryReportingInterface";
import { ArtifactDownloadAdapter } from "../api/ArtifactDownloadAdapter";
import { SharedApiClient } from "../api/SharedApiClient";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { AcceptedDeliveryReportSelectionBrowserValue } from "../models/browserProjections";
import type { ClientResult } from "../api/ApiResponseOutcomeInterpreter";

type Selection = AcceptedDeliveryReportSelectionBrowserValue;

type ExportFeedback =
  | { phase: "idle" }
  | { phase: "pending" }
  | { phase: "presenting" }
  | { phase: "confirmed" }
  | { phase: "denied" }
  | { phase: "unavailable" }
  | { phase: "http-error"; response: Response }
  | { phase: "error"; error: unknown };

type FeedbackEntry = Readonly<{
  key: string;
  contextKey: string;
  epoch: number;
  value: ExportFeedback;
}>;

type Attempt = Readonly<{
  key: string;
  contextKey: string;
  epoch: number;
  serial: number;
  context: ReportExportContext;
  selectionGuard?: (selection: Selection) => boolean;
}>;

function stringify(value: unknown): string {
  const result = JSON.stringify(value);
  if (result === undefined) {
    throw new TypeError("The report selection is not JSON serializable.");
  }
  return result;
}

function canonicalJson(value: BrowserJsonValue): string {
  if (typeof value === "number" && !Number.isFinite(value)) {
    throw new TypeError("Report filters must contain finite JSON numbers.");
  }
  if (value === null || typeof value !== "object") {
    return stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map(canonicalJson).join(",")}]`;
  }
  const entries = Object.entries(value).sort(([left], [right]) =>
    left < right ? -1 : left > right ? 1 : 0,
  );
  return `{${entries
    .map(([key, child]) => `${stringify(key)}:${canonicalJson(child)}`)
    .join(",")}}`;
}

function selectionKey(selection: Selection): string {
  const cutoff =
    selection.cutoff === null
      ? null
      : selection.cutoff.kind === "utcTime"
        ? ["utcTime", selection.cutoff.utcTime]
        : ["recordedEvent", selection.cutoff.eventId];

  return stringify([
    selection.actorId,
    selection.workspaceId,
    selection.projectId,
    selection.teamId,
    canonicalJson(selection.fieldFilters),
    selection.dateRange === null
      ? null
      : [selection.dateRange.startUtcDate, selection.dateRange.endUtcDate],
    selection.sprintIds,
    selection.comparisonSprintIds,
    cutoff,
  ]);
}

function contextKey(context: ReportExportContext): string {
  const decision = context.exportDecision;
  const access = decision.access;
  return stringify([
    context.sessionId,
    selectionKey(context.selection),
    selectionKey(decision.selection),
    canonicalJson(decision.selection.contributor ?? null),
    canonicalJson(decision.revisionBasis),
    context.currentRevisionBasis == null ? null : [
      selectionKey(context.currentRevisionBasis.selection),
      canonicalJson(context.currentRevisionBasis.revisions),
    ],
    access.actorId,
    access.workspaceId,
    access.resourceId,
    access.action,
    access.field,
    access.relationship,
    access.decision,
    access.resourceRevision,
    access.workflowRevision,
    access.permittedWorkflowDestinations,
  ]);
}

function validRevisionBasis(revisions: Readonly<Record<string, number>>): boolean {
  return Object.values(revisions).every(
    (revision) => Number.isSafeInteger(revision) && revision >= 0,
  );
}

function useDeliveryReportExportMutation(
  context: ReportExportContext | null,
  isCurrentSelection?: (selection: Selection) => boolean,
) {
  const [reporting] = useState(() => new DeliveryReportingInterface());
  const [downloads] = useState(() => new ArtifactDownloadAdapter());
  const [client] = useState(() => new SharedApiClient());
  const [feedback, setFeedback] = useState<FeedbackEntry | null>(null);
  const [, publishPendingChange] = useReducer((value: number) => value + 1, 0);

  const mounted = useRef(false);
  const currentContext = useRef<ReportExportContext | null>(null);
  const currentContextKey = useRef<string | null>(null);
  const epoch = useRef(0);
  const nextSerial = useRef(0);
  const pending = useRef(new Map<string, Attempt>());
  const latest = useRef(new Map<string, number>());
  const selectionGuard = useRef(isCurrentSelection);

  const renderedContextKey = context === null ? null : contextKey(context);
  const renderedSelectionKey =
    context === null ? null : selectionKey(context.selection);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      currentContext.current = null;
      currentContextKey.current = null;
      epoch.current += 1;
    };
  }, []);

  useLayoutEffect(() => {
    selectionGuard.current = isCurrentSelection;
  }, [isCurrentSelection]);

  useLayoutEffect(() => {
    if (currentContextKey.current !== renderedContextKey) {
      epoch.current += 1;
    }
    currentContextKey.current = renderedContextKey;
    currentContext.current = context === null ? null : structuredClone(context);
  }, [context, renderedContextKey]);

  const isCurrentAttempt = useCallback((attempt: Attempt): boolean => {
    const current = currentContext.current;
    return (
      mounted.current &&
      current !== null &&
      epoch.current === attempt.epoch &&
      currentContextKey.current === attempt.contextKey &&
      selectionKey(current.selection) === attempt.key &&
      client.isCurrentConfirmedContext({
        ...attempt.context.selection,
        sessionId: attempt.context.sessionId,
      }) &&
      (attempt.selectionGuard?.(attempt.context.selection) ?? true) &&
      (selectionGuard.current?.(attempt.context.selection) ?? true) &&
      latest.current.get(attempt.key) === attempt.serial
    );
  }, [client]);

  const publish = useCallback((attempt: Attempt, value: ExportFeedback): void => {
    setFeedback({ key: attempt.key, contextKey: attempt.contextKey, epoch: attempt.epoch, value });
  }, []);

  // 
  const onSettled = useCallback(
    (data: ClientResult<Response> | undefined, error: Error | null, variables: Selection): void => {
      const key = selectionKey(variables);
      const attempt = pending.current.get(key);
      if (attempt === undefined) {
        throw new Error("The originating report export is not pending.");
      }

      pending.current.delete(key);
      if (mounted.current) {
        publishPendingChange();
      }
      if (!isCurrentAttempt(attempt)) {
        return;
      }

      if (error !== null) {
        publish(attempt, { phase: "error", error });
        return;
      }

      if (data === undefined) {
        publish(attempt, {
          phase: "error",
          error: new Error("The report export response is unavailable."),
        });
        return;
      }

      if (data.kind === "http-error") {
        if (data.classification === "denied" || data.classification === "unavailable") publish(attempt, { phase: data.classification });
        else publish(attempt, { phase: "http-error", response: data.response });
        return;
      }
      if (data.kind === "transport-error" || data.kind === "invalid-response") {
        publish(attempt, { phase: "error", error: data.error });
        return;
      }
      const response = data.value;
      if (!(response instanceof Response) || response !== data.response || !response.ok) {
        publish(attempt, { phase: "error", error: new Error("The report artifact was not confirmed.") });
        return;
      }

      publish(attempt, { phase: "presenting" });
      const origin = attempt.context.selection;
      const stillCurrent = (candidate: Selection): boolean =>
        selectionKey(candidate) === attempt.key && isCurrentAttempt(attempt);

      void downloads.presentReport(response, origin, stillCurrent).then(
        () => {
          if (isCurrentAttempt(attempt)) {
            publish(attempt, { phase: "confirmed" });
          }
        },
        (presentationError: unknown) => {
          if (isCurrentAttempt(attempt)) {
            publish(attempt, { phase: "error", error: presentationError });
          }
        },
      );
    },
    [downloads, isCurrentAttempt, publish],
  );

  const mutation = useMutation<ClientResult<Response>, Error, Selection>({
    mutationFn: async (selection: Selection) => {
      const attempt = pending.current.get(selectionKey(selection));
      if (attempt === undefined) {
        throw new Error("The originating report export is not pending.");
      }
      if (!isCurrentAttempt(attempt)) {
        throw new Error("The originating report selection is obsolete.");
      }

      return reporting.export(attempt.context);
    },
    onSettled,
  });

  // 
  const submit = useCallback(
    (selection: Selection): void => {
      const snapshot = structuredClone(selection);
      const key = selectionKey(snapshot);
      if (pending.current.has(key)) {
        return;
      }

      const current = currentContext.current;
      const currentKey = currentContextKey.current;
      if (
        !mounted.current ||
        current === null ||
        currentKey === null ||
        selectionKey(current.selection) !== key ||
        !client.isCurrentConfirmedContext({ ...snapshot, sessionId: current.sessionId }) ||
        !(selectionGuard.current?.(snapshot) ?? true)
      ) {
        throw new Error("The current report selection is unavailable or obsolete.");
      }

      const decision = current.exportDecision;
      const access = decision.access;
      if (
        access.actorId !== snapshot.actorId ||
        access.workspaceId !== snapshot.workspaceId ||
        access.action !== "report_export" ||
        selectionKey(decision.selection) !== key ||
        decision.selection.contributor != null
      ) {
        throw new Error("The report export decision does not match the selection.");
      }

      if (access.decision !== "allowed") {
        setFeedback({
          key,
          contextKey: currentKey,
          epoch: epoch.current,
          value: { phase: access.decision },
        });
        return;
      }

      const currentBasis = current.currentRevisionBasis;
      if (
        currentBasis == null ||
        selectionKey(currentBasis.selection) !== key ||
        !validRevisionBasis(currentBasis.revisions) ||
        !validRevisionBasis(decision.revisionBasis) ||
        canonicalJson(currentBasis.revisions) !== canonicalJson(decision.revisionBasis)
      ) {
        setFeedback({ key, contextKey: currentKey, epoch: epoch.current, value: { phase: "unavailable" } });
        return;
      }

      const origin: ReportExportContext = structuredClone({
        ...current,
        selection: snapshot,
      });
      const attempt: Attempt = {
        key,
        contextKey: currentKey,
        epoch: epoch.current,
        serial: ++nextSerial.current,
        context: origin,
        selectionGuard: selectionGuard.current,
      };

      pending.current.set(key, attempt);
      latest.current.set(key, attempt.serial);
      publish(attempt, { phase: "pending" });
      publishPendingChange();
      mutation.mutate(snapshot);
    },
    [client, mutation.mutate, publish],
  );

  const isPending =
    renderedSelectionKey !== null && pending.current.has(renderedSelectionKey);
  const currentFeedback: ExportFeedback =
    feedback !== null &&
    feedback.key === renderedSelectionKey &&
    feedback.contextKey === renderedContextKey &&
    feedback.epoch === epoch.current
      ? feedback.value
      : { phase: "idle" };

  return { submit, onSettled, isPending, feedback: currentFeedback };
}

export { useDeliveryReportExportMutation as DeliveryReportExportMutation };

// 
