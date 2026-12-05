import * as React from "react";
import {
  Alert,
  Box,
  Button,
  List,
  ListItemButton,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import type { InfiniteData } from "@tanstack/react-query";

import {
  AdministrationDiscoveryInterface,
} from "../../api/AdministrationDiscoveryInterface";
import type {
  AuditEventProjection,
  AuditPageProjection,
  BoundaryOutcome,
  RequestOrigin,
} from "../../api/AdministrationDiscoveryInterface";
import { ApiResponseOutcomeInterpreter } from "../../api/ApiResponseOutcomeInterpreter";
import { ArtifactDownloadAdapter } from "../../api/ArtifactDownloadAdapter";
import { SharedApiClient } from "../../api/SharedApiClient";
import type { AuditFilterTransportQuery } from "../../api/reportingSchemas";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../../models/browserProjections";
import { confirmedProtectedRead, confirmedProtectedReadLoss, ProtectedReadQuery } from "../../queries/ProtectedReadQuery";

type AuditQueryKey = readonly [
  "administration-audit",
  string,
  string,
  string,
  string | undefined,
  string | undefined,
  string | undefined,
];

type AuditCollection = Readonly<{
  events: readonly AuditEventProjection[];
}>;

type AuditFailure = Exclude<BoundaryOutcome<never>, { kind: "confirmed" }>;

type Selection = Readonly<{
  scopeKey: string;
  eventId: string;
}>;

type ExportFeedback = Readonly<{
  scopeKey: string;
  epoch: number;
  message: string;
}>;

type CurrentScope = {
  key: string;
  epoch: number;
  mounted: boolean;
};

class AuditReadFailure extends Error {
  constructor(readonly outcome: AuditFailure) {
    super("The audit read did not return an authorized page.");
    this.name = "AuditReadFailure";
  }
}

function sameFilters(
  left: Readonly<AuditFilterTransportQuery>,
  right: Readonly<AuditFilterTransportQuery>,
): boolean {
  return (
    left.actorId === right.actorId &&
    left.action === right.action &&
    left.resource === right.resource
  );
}

function sameOrigin(left: RequestOrigin, right: RequestOrigin): boolean {
  return (
    left.actorId === right.actorId && left.workspaceId === right.workspaceId
  );
}

function validatePage(
  page: AuditPageProjection,
  origin: RequestOrigin,
  filters: Readonly<AuditFilterTransportQuery>,
  continuation: string | undefined,
): void {
  if (
    !sameOrigin(page.origin, origin) ||
    !sameFilters(page.filters, filters) ||
    page.requestedContinuation !== continuation
  ) {
    throw new Error("The audit page does not match its originating request.");
  }
}

function reconcilePages(
  data: InfiniteData<AuditPageProjection, string | undefined>,
  origin: RequestOrigin,
  filters: Readonly<AuditFilterTransportQuery>,
): AuditCollection {
  const events: AuditEventProjection[] = [];
  const identities = new Set<string>();
  let expectedContinuation: string | undefined;

  for (let index = 0; index < data.pages.length; index += 1) {
    const page = data.pages[index];
    const requestedContinuation = data.pageParams[index];

    if (
      requestedContinuation !== expectedContinuation ||
      (index > 0 && expectedContinuation === undefined)
    ) {
      throw new Error("The audit page continuation does not match.");
    }

    validatePage(page, origin, filters, requestedContinuation);

    for (const event of page.events) {
      if (identities.has(event.id)) {
        throw new Error("The audit collection contains a duplicate event.");
      }
      identities.add(event.id);
      events.push(event);
    }

    expectedContinuation =
      page.continuation === null ? undefined : page.continuation;
  }

  return { events };
}

function failureMessage(outcome: AuditFailure, subject: string): string {
  switch (outcome.kind) {
    case "denied":
      return `${subject} was denied.`;
    case "unavailable":
      return `${subject} is unavailable.`;
    case "stale":
      return `${subject} is no longer current.`;
    case "rejected":
      if (outcome.reason === "already-pending") return `${subject} is already pending.`;
      if (outcome.reason === "invalid-artifact") return `${subject} returned an invalid artifact.`;
      if (outcome.reason === "invalid-scope") return `${subject} has an invalid scope.`;
      return `${subject} returned an invalid response.`;
    case "http-failure":
      return `${subject} failed with HTTP status ${outcome.status}.`;
    case "transport-failure":
      return outcome.status === undefined
        ? `${subject} failed before a response was received.`
        : `${subject} response could not be read.`;
    case "uncertain":
      return `${subject} has an unresolved outcome.`;
  }
}

function eventSummary(event: AuditEventProjection): string {
  const fields = [event.id];
  if (event.recordedAtUtc !== undefined) fields.push(event.recordedAtUtc);
  if (event.actorId !== undefined) fields.push(event.actorId);
  if (event.action !== undefined) fields.push(event.action);
  if (event.resource !== undefined) fields.push(event.resource);
  return fields.join(" · ");
}

function renderEventDetail(event: AuditEventProjection): React.ReactNode {
  return (
    <Box component="section" aria-label="Audit event detail">
      <Typography variant="subtitle1">Event detail</Typography>
      <Typography>ID: {event.id}</Typography>
      {event.actorId !== undefined && (
        <Typography>Actor: {event.actorId}</Typography>
      )}
      {event.action !== undefined && (
        <Typography>Action: {event.action}</Typography>
      )}
      {event.resource !== undefined && (
        <Typography>Resource: {event.resource}</Typography>
      )}
      {event.scope !== undefined && (
        <Typography component="pre" sx={{ whiteSpace: "pre-wrap" }}>
          Scope: {JSON.stringify(event.scope, null, 2)}
        </Typography>
      )}
      {event.recordedAtUtc !== undefined && (
        <Typography>Recorded: {event.recordedAtUtc}</Typography>
      )}
      {event.result !== undefined && (
        <Typography>Result: {event.result}</Typography>
      )}
      {event.changedValues !== undefined && (
        <Typography component="pre" sx={{ whiteSpace: "pre-wrap" }}>
          Changed values: {JSON.stringify(event.changedValues, null, 2)}
        </Typography>
      )}
      {event.reason !== undefined && (
        <Typography>
          Reason: {event.reason === null ? "None" : event.reason}
        </Typography>
      )}
    </Box>
  );
}

export function AdministrationAuditView({
  context,
}: {
  context: AcceptedWorkspaceDeliveryContextBrowserProjection;
}): React.ReactElement {
  const [discovery] = React.useState(
    () => new AdministrationDiscoveryInterface(),
  );
  const [interpreter] = React.useState(
    () => new ApiResponseOutcomeInterpreter(),
  );
  const [downloads] = React.useState(() => new ArtifactDownloadAdapter());
  const [api] = React.useState(() => new SharedApiClient());
  const [filters, setFilters] = React.useState<AuditFilterTransportQuery>({});
  const [selection, setSelection] = React.useState<Selection | null>(null);
  const [lostScopeKey, setLostScopeKey] = React.useState<string | null>(null);
  const queryClient = useQueryClient();
  const protectedRead = React.useMemo(() => new ProtectedReadQuery(queryClient), [queryClient]);
  const [pendingExports, setPendingExports] = React.useState<ReadonlySet<string>>(
    () => new Set<string>(),
  );
  const [exportFeedback, setExportFeedback] =
    React.useState<ExportFeedback | null>(null);

  const origin = React.useMemo<RequestOrigin>(
    () => ({ actorId: context.actorId, workspaceId: context.workspaceId }),
    [context.actorId, context.workspaceId],
  );
  const filterSnapshot = React.useMemo<Readonly<AuditFilterTransportQuery>>(
    () => ({ ...filters }),
    [filters],
  );
  const queryKey = React.useMemo<AuditQueryKey>(
    () => [
      "administration-audit",
      context.actorId,
      context.sessionId,
      context.workspaceId,
      filterSnapshot.actorId,
      filterSnapshot.action,
      filterSnapshot.resource,
    ],
    [
      context.actorId,
      context.sessionId,
      context.workspaceId,
      filterSnapshot.actorId,
      filterSnapshot.action,
      filterSnapshot.resource,
    ],
  );
  const scopeKey = JSON.stringify(queryKey);
  const currentScope = React.useRef<CurrentScope>({
    key: scopeKey,
    epoch: 0,
    mounted: false,
  });
  const pendingExportKeys = React.useRef(new Set<string>());

  React.useLayoutEffect(() => {
    currentScope.current = {
      key: scopeKey,
      epoch: currentScope.current.epoch + 1,
      mounted: true,
    };
    return () => {
      currentScope.current = {
        key: scopeKey,
        epoch: currentScope.current.epoch + 1,
        mounted: false,
      };
    };
  }, [scopeKey]);

  React.useLayoutEffect(() => protectedRead.subscribeAuditReadLoss(
    { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId, filters: filterSnapshot },
    () => {
      if (!currentScope.current.mounted || currentScope.current.key !== scopeKey) return;
      // A pending artifact must not survive a confirmed loss of this scope.
      currentScope.current.epoch += 1;
      setLostScopeKey(scopeKey);
      setSelection((current) => current?.scopeKey === scopeKey ? null : current);
    },
  ), [protectedRead, context.actorId, context.sessionId, context.workspaceId, filterSnapshot, scopeKey]);

  // 
  const query = useInfiniteQuery<
    AuditPageProjection,
    Error,
    AuditCollection,
    AuditQueryKey,
    string | undefined
  >({
    queryKey,
    enabled: lostScopeKey !== scopeKey,
    initialPageParam: undefined,
    queryFn: async ({ pageParam }) => {
      const readScope = { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId, queryKey };
      const epoch = currentScope.current.epoch;
      const isCurrentRead = () => currentScope.current.mounted &&
        currentScope.current.key === scopeKey && currentScope.current.epoch === epoch &&
        api.isCurrentConfirmedContext(readScope);
      try {
        if (!isCurrentRead()) throw new Error("The audit read context is no longer current.");
        const outcome = await discovery.auditEvents(origin, filterSnapshot, pageParam);
        if (!isCurrentRead()) throw new Error("The audit read context is no longer current.");
        if (outcome.kind === "denied") {
          // This endpoint's 403 is a denial of the exact requested read or
          // filter, not a denial of an unrelated audit or export scope.
          protectedRead.subscribe(readScope, confirmedProtectedReadLoss(readScope));
          throw new AuditReadFailure(outcome);
        }
        if (outcome.kind !== "confirmed") throw new AuditReadFailure(outcome);
        const page = outcome.value;
        validatePage(page, origin, filterSnapshot, pageParam);
        const settlement = protectedRead.subscribe(readScope, confirmedProtectedRead(readScope));
        if (settlement !== "accepted") throw new Error("The audit read is no longer available");
        return page;
      } catch (error) {
        if (isCurrentRead()) protectedRead.subscribe(readScope, null, error);
        throw error;
      }
    },
    getNextPageParam: (lastPage) =>
      lastPage.continuation === null ? undefined : lastPage.continuation,
    select: (data) => reconcilePages(data, origin, filterSnapshot),
    retry: false,
  });

  const denied = lostScopeKey === scopeKey ||
    query.error instanceof AuditReadFailure &&
    query.error.outcome.kind === "denied";
  const events = query.data?.events;
  const selectedEvent =
    !denied && selection?.scopeKey === scopeKey && events !== undefined
      ? events.find((event) => event.id === selection.eventId)
      : undefined;

  // 
  React.useEffect(() => {
    if (denied) {
      setSelection((current) =>
        current?.scopeKey === scopeKey ? null : current,
      );
      return;
    }
    if (
      query.isSuccess &&
      !query.isFetching &&
      events !== undefined
    ) {
      setSelection((current) => {
        if (current === null || current.scopeKey !== scopeKey) return current;
        return events.some((event) => event.id === current.eventId)
          ? current
          : null;
      });
    }
  }, [denied, events, query.isFetching, query.isSuccess, scopeKey]);

  function applyFilters(next: AuditFilterTransportQuery): void {
    setSelection(null);
    if (sameFilters(filterSnapshot, next)) return;

    currentScope.current.epoch += 1;
    setExportFeedback(null);
    setFilters(next);
  }

  // 
  function changeFilter(
    event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>,
  ): void {
    const name = event.currentTarget.name;
    const value = event.currentTarget.value;
    if (name !== "actorId" && name !== "action" && name !== "resource") {
      throw new Error("Unknown audit filter.");
    }

    const next: AuditFilterTransportQuery = { ...filterSnapshot };
    if (value === "") {
      delete next[name];
    } else {
      next[name] = value;
    }
    applyFilters(next);
  }

  // 
  function clearFilters(): void {
    const alreadyClear = sameFilters(filterSnapshot, {});
    applyFilters({});
    if (alreadyClear && !query.isFetching) {
      retry();
    }
  }

  // 
  function loadMore(): void {
    if (query.hasNextPage && !query.isFetchingNextPage) {
      void query.fetchNextPage({ cancelRefetch: false });
    }
  }

  // 
  function retry(): void {
    if (lostScopeKey === scopeKey) {
      setLostScopeKey(null);
      return;
    }
    if (query.isFetchNextPageError) {
      if (!query.isFetchingNextPage) {
        void query.fetchNextPage({ cancelRefetch: false });
      }
    } else if (!query.isFetching) {
      void query.refetch();
    }
  }

  // 
  function selectEvent(eventId: string): void {
    if (
      denied ||
      events === undefined ||
      !events.some((event) => event.id === eventId)
    ) {
      throw new Error("The event is not in the current authorized collection.");
    }
    setSelection({ scopeKey, eventId });
  }

  // 
  async function exportAuditCsv(
    actorId: string,
    workspaceId: string,
    requestedFilters: Readonly<AuditFilterTransportQuery>,
  ): Promise<void> {
    const requestOrigin: RequestOrigin = { actorId, workspaceId };
    const requestFilters = { ...requestedFilters };
    const requestKey = scopeKey;
    const requestEpoch = currentScope.current.epoch;
    const sessionOrigin = { ...requestOrigin, sessionId: context.sessionId };

    if (
      !currentScope.current.mounted ||
      currentScope.current.key !== requestKey ||
      !sameOrigin(requestOrigin, origin) ||
      !sameFilters(requestFilters, filterSnapshot) ||
      !api.isCurrentConfirmedContext(sessionOrigin) ||
      pendingExportKeys.current.has(requestKey)
    ) {
      return;
    }

    const isCurrent = (): boolean =>
      currentScope.current.mounted &&
      currentScope.current.key === requestKey &&
      currentScope.current.epoch === requestEpoch &&
      api.isCurrentConfirmedContext(sessionOrigin);

    const showFailure = (message: string): void => {
      if (isCurrent()) {
        setExportFeedback({ scopeKey: requestKey, epoch: requestEpoch, message });
      }
    };

    pendingExportKeys.current.add(requestKey);
    setPendingExports(new Set(pendingExportKeys.current));
    setExportFeedback(null);

    try {
      let outcome: Awaited<ReturnType<AdministrationDiscoveryInterface["exportAudit"]>>;
      try {
        outcome = await discovery.exportAudit(requestOrigin, requestFilters);
      } catch (error) {
        const failure = interpreter.interpretTransportFailure(error);
        showFailure(failureMessage({ kind: "transport-failure", error: failure.error }, "Audit export"));
        return;
      }
      if (outcome.kind !== "confirmed") {
        showFailure(failureMessage(outcome, "Audit export"));
        return;
      }

      const artifact = outcome.value;
      if (
        !sameOrigin(artifact.origin, requestOrigin) ||
        !sameFilters(artifact.filters, requestFilters)
      ) {
        showFailure("The audit export did not match its originating selection.");
        return;
      }
      if (!isCurrent()) return;

      try {
        await downloads.presentAudit(
          artifact.response,
          { ...requestOrigin, filters: requestFilters },
          isCurrent,
        );
      } catch {
        showFailure("The audit export could not be presented.");
      }
    } finally {
      pendingExportKeys.current.delete(requestKey);
      if (currentScope.current.mounted) {
        setPendingExports(new Set(pendingExportKeys.current));
      }
    }
  }

  const currentExportFeedback =
    exportFeedback !== null &&
    exportFeedback.scopeKey === scopeKey &&
    exportFeedback.epoch === currentScope.current.epoch
      ? exportFeedback.message
      : null;

  let auditState: React.ReactNode;
  if (lostScopeKey === scopeKey) {
    auditState = <Alert severity="error">Access to audit history was lost.</Alert>;
  } else if (denied && query.error instanceof AuditReadFailure) {
    auditState = (
      <Alert severity="error">
        {failureMessage(query.error.outcome, "Audit read")}
      </Alert>
    );
  } else if (events === undefined) {
    if (query.isPending) {
      auditState = <Typography>Loading audit history…</Typography>;
    } else {
      const message =
        query.error instanceof AuditReadFailure
          ? failureMessage(query.error.outcome, "Audit read")
          : "Audit history could not be loaded.";
      auditState = <Alert severity="error">{message}</Alert>;
    }
  } else {
    auditState = (
      <>
        {query.isError && (
          <Alert severity="warning">
            {query.isFetchNextPageError
              ? "The next page could not be loaded. Displayed events are stale."
              : "Audit history could not be refreshed. Displayed events are stale."}
          </Alert>
        )}
        {events.length === 0 ? (
          <Typography>No audit events match these filters.</Typography>
        ) : (
          <List dense aria-label="Audit events">
            {events.map((event) => (
              <ListItemButton
                key={event.id}
                selected={selectedEvent?.id === event.id}
                onClick={() => selectEvent(event.id)}
              >
                <Typography variant="body2" noWrap>{eventSummary(event)}</Typography>
              </ListItemButton>
            ))}
          </List>
        )}
        {query.isFetchingNextPage && (
          <Typography>Loading more audit events…</Typography>
        )}
        {query.hasNextPage && (
          <Button
            onClick={loadMore}
            disabled={query.isFetchingNextPage}
          >
            Load more
          </Button>
        )}
      </>
    );
  }

  return (
    <Stack spacing={2} sx={{ minWidth: 0 }}>
      <Typography variant="h5">Audit history</Typography>
      <Stack
        direction={{ xs: "column", md: "row" }}
        spacing={1}
        component="section"
        aria-label="Audit filters"
      >
        <TextField
          label="Actor"
          name="actorId"
          value={filters.actorId ?? ""}
          onChange={changeFilter}
          size="small"
        />
        <TextField
          label="Action"
          name="action"
          value={filters.action ?? ""}
          onChange={changeFilter}
          size="small"
        />
        <TextField
          label="Resource"
          name="resource"
          value={filters.resource ?? ""}
          onChange={changeFilter}
          size="small"
        />
        <Button onClick={clearFilters}>Clear filters</Button>
      </Stack>

      <Box sx={{ maxHeight: "50vh", overflow: "auto" }}>{auditState}</Box>
      {(query.isError || lostScopeKey === scopeKey) && (
        <Button onClick={retry} disabled={query.isFetching}>
          Retry
        </Button>
      )}
      {selectedEvent !== undefined && renderEventDetail(selectedEvent)}

      <Box component="section" aria-label="Audit export">
        <Button
          onClick={() =>
            void exportAuditCsv(origin.actorId, origin.workspaceId, filterSnapshot)
          }
          disabled={pendingExports.has(scopeKey)}
        >
          Export audit CSV
        </Button>
        {pendingExports.has(scopeKey) && (
          <Typography>Export pending…</Typography>
        )}
        {currentExportFeedback !== null && (
          <Alert severity="error">{currentExportFeedback}</Alert>
        )}
      </Box>
    </Stack>
  );
}

// 
