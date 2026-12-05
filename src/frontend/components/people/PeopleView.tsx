import * as React from "react";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import type { SelectChangeEvent } from "@mui/material/Select";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import dayjs from "dayjs";
import { CapacityHttpError, CapacityInterface } from "../../api/CapacityInterface";
import type { AllocationChoices, AllocationDetailDto, TeamCapacityDto } from "../../api/CapacityInterface";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection, ScopedControlAccessBrowserProjection } from "../../models/browserProjections";
import { CapacityChangeError, CapacityChangeMutation } from "../../mutations/CapacityChangeMutation";
import { capacityQueryKeys } from "../../queries/QueryClient";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { workspaceToolbarSx } from "../viewStyling";

type Interval = Readonly<{
  startDate: string;
  endDate: string;
}>;

type CapacityScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  teamId: string;
  interval: Interval;
}>;

type ContextChange = Readonly<{
  teamId: string | null;
  interval: Interval;
}>;

type PeopleViewProps = Readonly<{
  context: AcceptedWorkspaceDeliveryContextBrowserProjection;
  teamId: string | null;
}>;

type AllocationFields = {
  accountId: string; projectId: string; startDate: string; endDate: string;
  weeklyRateUnit: "hours_per_week" | "percentage"; weeklyRateValue: string;
  workType: "epic" | "story" | "task" | null; workId: string | null;
};
type AllocationDraft = {
  scope: CapacityScope; allocationId: string | null; revision: number; action: ScopedControlAccessBrowserProjection | null;
  detail: AllocationDetailDto | null; values: AllocationFields | null; initial: AllocationFields | null;
};

function isCalendarDate(value: string): boolean {
  return (
    /^\d{4}-\d{2}-\d{2}$/.test(value) &&
    dayjs(value).isValid() &&
    dayjs(value).format("YYYY-MM-DD") === value
  );
}

function isContextChange(value: unknown): value is ContextChange {
  if (typeof value !== "object" || value === null) return false;
  if (!("teamId" in value) || !("interval" in value)) return false;

  const teamId = value.teamId;
  const interval = value.interval;
  if (
    (typeof teamId !== "string" && teamId !== null) ||
    typeof interval !== "object" ||
    interval === null ||
    !("startDate" in interval) ||
    !("endDate" in interval)
  ) {
    return false;
  }

  return (
    typeof interval.startDate === "string" &&
    typeof interval.endDate === "string" &&
    isCalendarDate(interval.startDate) &&
    isCalendarDate(interval.endDate) &&
    interval.startDate <= interval.endDate
  );
}

function scopeIdentity(scope: CapacityScope): string {
  return JSON.stringify([
    scope.actorId,
    scope.sessionId,
    scope.workspaceId,
    scope.teamId,
    scope.interval.startDate,
    scope.interval.endDate,
  ]);
}

function PeopleScreen({ context, teamId }: PeopleViewProps): React.ReactElement {
  const [capacityInterface] = React.useState(() => new CapacityInterface());
  const queryClient = useQueryClient();
  const mutation = React.useMemo(() => new CapacityChangeMutation(capacityInterface, queryClient), [capacityInterface, queryClient]);
  const [guard] = React.useState(() => new RemoteCallCoordinationGuard());
  const explicitReads = React.useRef(new Set<string>());
  const presentationLabelId = React.useId();

  const initialInterval = context.interval;
  const [interval, setInterval] = React.useState<Interval | null>(
    initialInterval === null ? null : { ...initialInterval },
  );
  const [startDate, setStartDate] = React.useState(
    initialInterval === null ? "" : initialInterval.startDate,
  );
  const [endDate, setEndDate] = React.useState(
    initialInterval === null ? "" : initialInterval.endDate,
  );
  const [intervalError, setIntervalError] = React.useState<string | null>(null);
  const [presentation, setPresentation] = React.useState<"People" | "Work">(
    "People",
  );
  const [allocationDraft, setAllocationDraft] = React.useState<AllocationDraft | null>(null);
  const allocationRef = React.useRef(allocationDraft); allocationRef.current = allocationDraft;
  const [allocationPending, setAllocationPending] = React.useState(false);
  const pendingRef = React.useRef(false);
  const [allocationUncertain, setAllocationUncertain] = React.useState(false);
  const [allocationStale, setAllocationStale] = React.useState(false);
  const [allocationCommittedEarlier, setAllocationCommittedEarlier] = React.useState(false);
  const [allocationNotice, setAllocationNotice] = React.useState<string | null>(null);
  const [discardOpen, setDiscardOpen] = React.useState(false);
  const [opening, setOpening] = React.useState(false);
  const openingRef = React.useRef(false);

  const scope: CapacityScope | null =
    teamId === null || interval === null
      ? null
      : {
          actorId: context.actorId,
          sessionId: context.sessionId,
          workspaceId: context.workspaceId,
          teamId,
          interval,
        };
  const scopeRef = React.useRef(scope); scopeRef.current = scope;
  const incomingInterval = context.interval === null ? "null" : JSON.stringify(context.interval);
  const lastIncomingInterval = React.useRef(incomingInterval);
  React.useEffect(() => {
    if (lastIncomingInterval.current === incomingInterval) return;
    const draft = allocationRef.current;
    if (draft !== null && (pendingRef.current || allocationUncertain || JSON.stringify(draft.values) !== JSON.stringify(draft.initial))) {
      setIntervalError("The allocation draft remains bound to its original interval. Finish or discard it before changing context.");
      return;
    }
    lastIncomingInterval.current = incomingInterval;
    if (draft !== null) setAllocationDraft(null);
    const next = context.interval === null ? null : { ...context.interval };
    setInterval(next); setStartDate(next?.startDate ?? ""); setEndDate(next?.endDate ?? ""); setIntervalError(null);
  }, [incomingInterval, context.interval, allocationDraft, allocationUncertain]);

  const guardContext = JSON.stringify([
    context.actorId,
    context.sessionId,
    context.workspaceId,
  ]);

  React.useEffect(
    () => () => {
      guard.clearContext(guardContext);
    },
    [guard, guardContext],
  );

  // 
  const capacityQuery = useQuery<TeamCapacityDto, Error>({
    queryKey:
      scope === null
        ? ["people-capacity", context.actorId, context.sessionId, context.workspaceId, null]
        : [
            "people-capacity",
            scope.actorId,
            scope.sessionId,
            scope.workspaceId,
            scope.teamId,
            scope.interval.startDate,
            scope.interval.endDate,
          ],
    enabled: scope !== null,
    retry: false,
    queryFn: async ({ signal }) => {
      if (scope === null) {
        throw new Error("A confirmed Team and interval are required");
      }

      const requestScope = scope;
      const identity = scopeIdentity(requestScope);
      const read = async (): Promise<TeamCapacityDto> => {
        const result = await capacityInterface.readScheduledCapacity({
          actorId: requestScope.actorId,
          workspaceId: requestScope.workspaceId,
          teamId: requestScope.teamId,
          interval: requestScope.interval,
        });
        if (result.classification !== "allowed") throw result.error;
        return result.value;
      };

      if (explicitReads.current.has(identity)) {
        return read();
      }

      const request = guard.dispatchAutomatic(guardContext, identity, read, signal);
      if (request === null) {
        throw new Error("An equivalent capacity read is already pending");
      }
      return request;
    },
  });

  const choiceKey = allocationDraft === null ? ["people-allocation-choices", context.actorId, context.sessionId, context.workspaceId, null] :
    ["people-allocation-choices", allocationDraft.scope.actorId, allocationDraft.scope.sessionId, allocationDraft.scope.workspaceId,
      allocationDraft.scope.teamId, allocationDraft.scope.interval.startDate, allocationDraft.scope.interval.endDate,
      allocationDraft.allocationId, allocationDraft.revision] as const;
  const allocationChoices = useQuery<AllocationChoices, Error>({
    queryKey: choiceKey,
    enabled: allocationDraft !== null && allocationDraft.action !== null,
    retry: false,
    queryFn: async () => {
      const captured = allocationDraft;
      if (captured === null || captured.action === null) throw new Error("An authorized allocation action is required.");
      const result = await capacityInterface.readAllocationChoices(captured.scope, captured.action);
      if (result.classification !== "allowed") throw result.error;
      if (scopeRef.current === null || scopeIdentity(scopeRef.current) !== scopeIdentity(captured.scope)) throw new Error("Allocation choice scope changed.");
      return result.value;
    },
  });

  function sameCurrentScope(origin: CapacityScope): boolean {
    const active = UseWorkspaceUiStore.getState().acceptedContext;
    return active !== null && active.actorId === origin.actorId && active.sessionId === origin.sessionId &&
      active.workspaceId === origin.workspaceId && scopeRef.current !== null && scopeIdentity(scopeRef.current) === scopeIdentity(origin);
  }
  function sameSession(origin: CapacityScope): boolean {
    const active = UseWorkspaceUiStore.getState().acceptedContext;
    return active !== null && active.actorId === origin.actorId && active.sessionId === origin.sessionId && active.workspaceId === origin.workspaceId;
  }
  function currentCapacity(origin: CapacityScope): TeamCapacityDto | null {
    const state = queryClient.getQueryState<TeamCapacityDto>(capacityQueryKeys.people(origin, origin.teamId, origin.interval));
    return sameCurrentScope(origin) && state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated &&
      state.data !== undefined && state.data === capacityQuery.data ? state.data : null;
  }
  function allowed(controls: readonly ScopedControlAccessBrowserProjection[] | undefined, origin: CapacityScope,
    action: string, resourceId: string, revision: number, field: string | null = null): boolean {
    return controls?.some((control) => control.actorId === origin.actorId && control.workspaceId === origin.workspaceId &&
      control.resourceId === resourceId && control.resourceRevision === revision && control.action === action &&
      control.field === field && control.relationship === null && control.decision === "allowed") === true;
  }
  function createAction(origin: CapacityScope): ScopedControlAccessBrowserProjection | null {
    const data = currentCapacity(origin);
    if (data?.teamRevision === undefined || !allowed(data.controls, origin, "capacity_allocation_create", origin.teamId, data.teamRevision)) return null;
    return data.controls?.find((control) => control.action === "capacity_allocation_create" && control.field === null &&
      control.resourceId === origin.teamId && control.resourceRevision === data.teamRevision && control.decision === "allowed") ?? null;
  }
  function openAllocation(): void {
    if (scope === null || allocationRef.current !== null || openingRef.current || pendingRef.current || allocationUncertain) return;
    const action = createAction(scope);
    if (action === null || action.resourceRevision === null) return;
    const values: AllocationFields = { accountId: "", projectId: "", startDate: scope.interval.startDate,
      endDate: scope.interval.endDate, weeklyRateUnit: "hours_per_week", weeklyRateValue: "", workType: null, workId: null };
    setAllocationNotice(null);
    setAllocationDraft({ scope: structuredClone(scope), allocationId: null, revision: action.resourceRevision,
      action, detail: null, values, initial: { ...values } });
  }
  async function selectAllocation(origin: CapacityScope, accountId: string, allocationId: string): Promise<void> {
    if (allocationRef.current !== null || openingRef.current || pendingRef.current || allocationUncertain || currentCapacity(origin) === null) return;
    openingRef.current = true; setOpening(true); setAllocationNotice(null);
    try {
      const key = capacityQueryKeys.allocation(origin, origin.teamId, origin.interval, allocationId);
      await queryClient.fetchQuery({ queryKey: key, staleTime: 0, retry: false, queryFn: async () => {
        const result = await capacityInterface.readAllocation(origin, allocationId);
        if (result.classification !== "allowed") throw result.error;
        return result.value;
      } });
      // TanStack may structurally share a reread with the previous cache entry;
      // bind the draft to the actual cached projection used by currentDetail.
      const detail = queryClient.getQueryData<AllocationDetailDto>(key);
      if (detail === undefined) throw new Error("Allocation details are unavailable.");
      if (!sameCurrentScope(origin) || allocationRef.current !== null ||
          detail.accountId !== accountId || detail.revision === undefined || detail.projectId === undefined ||
          detail.startDate === undefined || detail.endDate === undefined) throw new Error("Allocation details or selection changed.");
      const action = detail.controls.find((control) => allowed(detail.controls, origin, "capacity_allocation_update", allocationId, detail.revision!) &&
        control.actorId === origin.actorId && control.workspaceId === origin.workspaceId && control.resourceId === allocationId &&
        control.resourceRevision === detail.revision && control.relationship === null &&
        control.action === "capacity_allocation_update" && control.field === null && control.decision === "allowed") ?? null;
      const values: AllocationFields | null = detail.weeklyRateUnit === undefined || detail.weeklyRateValue === undefined ||
        detail.workType === undefined || detail.workId === undefined ? null : {
          accountId, projectId: detail.projectId, startDate: detail.startDate, endDate: detail.endDate,
          weeklyRateUnit: detail.weeklyRateUnit, weeklyRateValue: String(detail.weeklyRateValue), workType: detail.workType, workId: detail.workId };
      setAllocationDraft({ scope: structuredClone(origin), allocationId, revision: detail.revision, action, detail,
        values, initial: values === null ? null : { ...values } });
    } catch {
      if (sameCurrentScope(origin)) setAllocationNotice("Allocation details are unavailable, denied or no longer current.");
    } finally { openingRef.current = false; setOpening(false); }
  }

  function currentDetail(draft: AllocationDraft): AllocationDetailDto | null {
    if (draft.allocationId === null || draft.detail === null || !sameCurrentScope(draft.scope)) return null;
    const key = capacityQueryKeys.allocation(draft.scope, draft.scope.teamId, draft.scope.interval, draft.allocationId);
    const state = queryClient.getQueryState<AllocationDetailDto>(key);
    return state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated && state.data === draft.detail &&
      state.data.revision === draft.revision && state.data.allocationId === draft.allocationId ? state.data : null;
  }
  function currentChoices(draft: AllocationDraft): AllocationChoices | null {
    const state = queryClient.getQueryState<AllocationChoices>(choiceKey);
    return sameCurrentScope(draft.scope) && state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated &&
      state.data === allocationChoices.data && state.data?.allocationId === draft.allocationId ? state.data : null;
  }
  function canSave(draft: AllocationDraft): boolean {
    if (pendingRef.current || allocationUncertain || allocationStale || allocationCommittedEarlier || draft.values === null || draft.action === null) return false;
    const data = currentChoices(draft), values = draft.values;
    if (data === null || !sameCurrentScope(draft.scope)) return false;
    if (draft.allocationId === null) {
      if (createAction(draft.scope)?.resourceRevision !== draft.revision) return false;
    } else if (currentDetail(draft) === null || draft.detail?.accountId !== values.accountId) return false;
    const target = draft.allocationId ?? draft.scope.teamId;
    const action = draft.allocationId === null ? "capacity_allocation_create" : "capacity_allocation_update";
    const fields: (string | null)[] = [null, "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId"];
    if (draft.allocationId === null) fields.push("accountId");
    if (!fields.every((field) => allowed(data.controls, draft.scope, action, target, draft.revision, field)) ||
        !data.members.some((member) => member.accountId === values.accountId) ||
        !data.projects.some((project) => project.projectId === values.projectId)) return false;
    if ((values.workType === null) !== (values.workId === null) || (values.workType !== null &&
        !data.work.some((work) => work.type === values.workType && work.id === values.workId && work.projectIds.includes(values.projectId)))) return false;
    const amount = Number(values.weeklyRateValue);
    return values.weeklyRateValue.trim() !== "" && Number.isFinite(amount) && amount >= 0 &&
      isCalendarDate(values.startDate) && isCalendarDate(values.endDate) && values.startDate <= values.endDate &&
      dayjs(values.startDate).day() === 1 && dayjs(values.endDate).day() === 0;
  }
  function canDelete(draft: AllocationDraft): boolean {
    const detail = currentDetail(draft);
    return !pendingRef.current && !allocationUncertain && !allocationStale && !allocationCommittedEarlier && JSON.stringify(draft.values) === JSON.stringify(draft.initial) &&
      draft.allocationId !== null && detail !== null &&
      detail.accountId !== undefined && detail.projectId !== undefined && detail.startDate !== undefined && detail.endDate !== undefined &&
      allowed(detail.controls, draft.scope, "capacity_allocation_delete", draft.allocationId, draft.revision);
  }
  function saveAllocation(): void {
    const draft = allocationRef.current;
    if (draft === null || draft.values === null || !canSave(draft)) return;
    const captured = structuredClone(draft), values = captured.values!;
    pendingRef.current = true; setAllocationPending(true); setAllocationNotice(null);
    const origin = { ...captured.scope, accountId: values.accountId, projectId: values.projectId,
      ...(captured.allocationId === null ? {} : { allocationId: captured.allocationId, revision: captured.revision }) };
    const snapshot = { accountId: values.accountId, projectId: values.projectId, startDate: values.startDate, endDate: values.endDate,
      weeklyRateUnit: values.weeklyRateUnit, weeklyRateValue: Number(values.weeklyRateValue), workType: values.workType, workId: values.workId };
    void mutation.saveAllocation({ origin, snapshot }).then(() => {
      if (!sameSession(captured.scope)) return;
      const latest = allocationRef.current;
      if (latest !== null && JSON.stringify(latest) === JSON.stringify(captured)) setAllocationDraft(null);
      else if (latest !== null) {
        if (captured.allocationId === null) setAllocationCommittedEarlier(true);
        else setAllocationStale(true);
      }
      if (sameCurrentScope(captured.scope)) setAllocationNotice(latest !== null && JSON.stringify(latest) !== JSON.stringify(captured)
        ? "The submitted allocation was confirmed; newer draft values are retained." : "Allocation confirmed.");
    }).catch((error: unknown) => {
      if (!sameSession(captured.scope)) return;
      if (error instanceof CapacityChangeError && error.classification === "uncertain") setAllocationUncertain(true);
      if (error instanceof CapacityChangeError && error.classification === "stale") setAllocationStale(true);
      if (sameCurrentScope(captured.scope)) setAllocationNotice(error instanceof CapacityChangeError && error.classification === "uncertain"
        ? "The allocation outcome is uncertain. The original draft is retained." : "The allocation was not confirmed. Review the retained draft.");
    }).finally(() => { pendingRef.current = false; setAllocationPending(false); });
  }
  function deleteAllocation(): void {
    const draft = allocationRef.current;
    if (draft === null || draft.allocationId === null || !canDelete(draft) || draft.detail?.accountId === undefined || draft.detail.projectId === undefined) return;
    const captured = structuredClone(draft);
    pendingRef.current = true; setAllocationPending(true); setAllocationNotice(null);
    void mutation.deleteAllocation({ ...captured.scope, allocationId: captured.allocationId!, revision: captured.revision,
      accountId: captured.detail!.accountId!, projectId: captured.detail!.projectId! }).then(() => {
      if (sameSession(captured.scope)) {
        if (allocationRef.current === draft) { setAllocationDraft(null); if (sameCurrentScope(captured.scope)) setAllocationNotice("Allocation override removed. Any applicable Team–Project default remains."); }
        else { setAllocationCommittedEarlier(true); if (sameCurrentScope(captured.scope)) setAllocationNotice("The allocation was removed; newer draft values are retained."); }
      }
    }).catch((error: unknown) => {
      if (!sameSession(captured.scope)) return;
      if (error instanceof CapacityChangeError && error.classification === "uncertain") setAllocationUncertain(true);
      if (error instanceof CapacityChangeError && error.classification === "stale") setAllocationStale(true);
      if (sameCurrentScope(captured.scope)) setAllocationNotice(error instanceof CapacityChangeError && error.classification === "uncertain"
        ? "The removal outcome is uncertain; the allocation remains visible." : "The removal was not confirmed.");
    }).finally(() => { pendingRef.current = false; setAllocationPending(false); });
  }

  async function refreshStaleAllocation(): Promise<void> {
    const captured = allocationRef.current;
    if (captured === null || allocationUncertain || allocationCommittedEarlier || pendingRef.current || !sameCurrentScope(captured.scope)) return;
    setOpening(true); openingRef.current = true;
    try {
      let detail: AllocationDetailDto | null = null;
      let action: ScopedControlAccessBrowserProjection | null = null;
      let revision: number | undefined;
      if (captured.allocationId === null) {
        const result = await capacityQuery.refetch();
        if (!result.isSuccess || result.data.teamRevision === undefined) throw new Error("Capacity unavailable.");
        revision = result.data.teamRevision;
        action = result.data.controls?.find((control) => allowed(result.data.controls, captured.scope,
          "capacity_allocation_create", captured.scope.teamId, revision!) && control.action === "capacity_allocation_create" &&
          control.resourceId === captured.scope.teamId && control.field === null && control.resourceRevision === revision && control.decision === "allowed") ?? null;
      } else {
        const key = capacityQueryKeys.allocation(captured.scope, captured.scope.teamId, captured.scope.interval, captured.allocationId);
        await queryClient.fetchQuery({ queryKey: key, staleTime: 0, retry: false, queryFn: async () => {
          const result = await capacityInterface.readAllocation(captured.scope, captured.allocationId!);
          if (result.classification !== "allowed") throw result.error;
          return result.value;
        } });
        detail = queryClient.getQueryData<AllocationDetailDto>(key) ?? null;
        if (detail === null) throw new Error("Allocation details are unavailable.");
        if (detail.accountId !== captured.detail?.accountId || detail.revision === undefined || detail.projectId === undefined ||
            detail.startDate === undefined || detail.endDate === undefined) throw new Error("Allocation no longer matches.");
        revision = detail.revision;
        action = detail.controls.find((control) => control.action === "capacity_allocation_update" && control.field === null &&
          control.resourceId === captured.allocationId && control.resourceRevision === revision && control.decision === "allowed") ?? null;
      }
      if (!sameCurrentScope(captured.scope) || revision === undefined || (captured.allocationId === null && action === null))
        throw new Error("Allocation scope changed.");
      setAllocationDraft((current) => current !== null && current.allocationId === captured.allocationId &&
        scopeIdentity(current.scope) === scopeIdentity(captured.scope) ? { ...current, detail, action, revision } : current);
      setAllocationStale(false);
      setAllocationNotice("Data refreshed. Review the retained allocation before saving.");
    } catch { if (sameCurrentScope(captured.scope)) setAllocationNotice("Current allocation evidence remains unavailable. The draft is retained."); }
    finally { openingRef.current = false; setOpening(false); }
  }

  function changeCapacityContext(input: unknown): void {
    if (!isContextChange(input) || input.teamId !== teamId) {
      setIntervalError("Enter a valid inclusive date interval for the confirmed Team.");
      return;
    }

    const draft = allocationRef.current;
    if (draft !== null && (pendingRef.current || allocationUncertain ||
        JSON.stringify(draft.values) !== JSON.stringify(draft.initial))) {
      setIntervalError("Finish or discard the allocation draft before changing the interval.");
      return;
    }
    if (draft !== null) setAllocationDraft(null);
    const nextInterval = { ...input.interval };
    setInterval(nextInterval);
    setStartDate(nextInterval.startDate);
    setEndDate(nextInterval.endDate);
    setIntervalError(null);
  }

  // 
  function previousPeriod(): void {
    if (interval === null) return;
    const length = dayjs(interval.endDate).diff(dayjs(interval.startDate), "day") + 1;
    changeCapacityContext({
      teamId,
      interval: {
        startDate: dayjs(interval.startDate).subtract(length, "day").format("YYYY-MM-DD"),
        endDate: dayjs(interval.endDate).subtract(length, "day").format("YYYY-MM-DD"),
      },
    });
  }

  // 
  function nextPeriod(): void {
    if (interval === null) return;
    const length = dayjs(interval.endDate).diff(dayjs(interval.startDate), "day") + 1;
    changeCapacityContext({
      teamId,
      interval: {
        startDate: dayjs(interval.startDate).add(length, "day").format("YYYY-MM-DD"),
        endDate: dayjs(interval.endDate).add(length, "day").format("YYYY-MM-DD"),
      },
    });
  }

  // 
  function changePeopleWork(event: SelectChangeEvent<string>): void {
    const value = event.target.value;
    if (value === "" || value === "People") {
      setPresentation("People");
    } else if (value === "Work") {
      setPresentation("Work");
    } else {
      throw new TypeError("Invalid People/Work presentation");
    }
  }

  // 
  function retryCapacity(): void {
    if (scope === null || capacityQuery.isFetching) return;
    const identity = scopeIdentity(scope);
    explicitReads.current.add(identity);
    void capacityQuery.refetch({ cancelRefetch: false }).finally(() => {
      explicitReads.current.delete(identity);
    });
  }

  function submitInterval(event: React.FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    changeCapacityContext({
      teamId,
      interval: { startDate, endDate },
    });
  }

  function presentCapacityState(): React.ReactNode {
    if (scope === null) {
      return (
        <Alert severity="info">
          Select a confirmed Team and an inclusive interval to inspect capacity.
        </Alert>
      );
    }

    const data = capacityQuery.data;
    if (capacityQuery.error instanceof CapacityHttpError &&
        (capacityQuery.error.status === 401 || capacityQuery.error.status === 403)) {
      return <Alert severity="error">Capacity access was denied.</Alert>;
    }
    if (data === undefined) {
      if (capacityQuery.isFetching) {
        return (
          <Stack direction="row" spacing={1} alignItems="center" role="status">
            <CircularProgress size={20} />
            <Typography>Loading scheduled capacity</Typography>
          </Stack>
        );
      }
      if (capacityQuery.isError) {
        return <Alert severity="error">Capacity read failed: {capacityQuery.error.message}</Alert>;
      }
      return <Alert severity="info">Scheduled capacity is unavailable.</Alert>;
    }

    return (
      <Stack spacing={1}>
        {capacityQuery.isFetching && <Typography role="status">Refreshing scheduled capacity</Typography>}
        {capacityQuery.isError && <Alert severity="warning">Refresh failed; this capacity is stale.</Alert>}
        <Typography>Scheduled hours: {data.scheduledHours ?? "Unavailable"}</Typography>
        {data.unresolvedInputs.map((input) => <Typography key={input}>Unresolved: {input}</Typography>)}
        {!data.membersComplete && <Typography>Some member information is unavailable.</Typography>}
        {data.membersComplete && data.members.length === 0 && <Typography>No members in this Team.</Typography>}
        {presentation === "People" ? data.members.map((member) => (
          <Box key={member.accountId} sx={{ border: 1, borderColor: "divider", p: 1 }}>
            <Typography>{member.name ?? member.accountId}: {member.scheduledHours ?? "Unavailable"} scheduled hours</Typography>
            <Typography variant="body2">Available hours: {member.availableHours ?? "Unavailable"}</Typography>
                <Typography variant="body2">Default weekly hours: {member.defaultWeeklyHours ?? "Unavailable"}</Typography>
                {member.availabilityOverrides === null ? <Typography variant="body2">Availability details unavailable.</Typography> : member.availabilityOverrides.map((period) => (
                  <Typography key={`${period.startDate}-${period.endDate}`} variant="body2">
                    {period.startDate}–{period.endDate}: {period.percentage}% availability
                  </Typography>
                ))}
            {member.projectHours?.map((project) => <Typography key={project.projectId} variant="body2">
              {project.name ?? project.projectId}: {project.scheduledHours} scheduled hours
            </Typography>)}
            {member.allocations === null ? <Typography variant="body2">Allocation details unavailable.</Typography> :
              member.allocations.map((allocation) => (
                <Stack key={allocation.id} direction="row" spacing={1} alignItems="center">
                  <Typography variant="body2">Override — {allocation.projectId}: {allocation.weeklyRateValue} {allocation.weeklyRateUnit} ({allocation.startDate}–{allocation.endDate})</Typography>
                  <Button size="small" disabled={allocationDraft !== null || opening || allocationPending || allocationUncertain || currentCapacity(scope) === null}
                    onClick={() => void selectAllocation(scope, member.accountId, allocation.id)}>Inspect allocation</Button>
                </Stack>
              ))}
            {member.allocations !== null && !member.allocationsComplete && <Typography variant="body2">Some allocation details are unavailable.</Typography>}
          </Box>
        )) : (() => {
          const projects = new Map<string, { name: string; members: { id: string; name: string; hours: number | null; allocations: NonNullable<typeof data.members[number]["allocations"]> }[] }>();
          for (const member of data.members) {
            const ids = new Set([...(member.projectHours ?? []).map((project) => project.projectId),
              ...(member.allocations ?? []).map((allocation) => allocation.projectId)]);
            for (const id of ids) {
              const hours = member.projectHours?.find((project) => project.projectId === id);
              const group = projects.get(id) ?? { name: hours?.name ?? id, members: [] };
              if (hours?.name !== undefined) group.name = hours.name;
              group.members.push({ id: member.accountId, name: member.name ?? member.accountId,
                hours: hours?.scheduledHours ?? null, allocations: (member.allocations ?? []).filter((allocation) => allocation.projectId === id) });
              projects.set(id, group);
            }
          }
          return <>
            {data.members.some((member) => member.projectHours === null) && <Typography>Some scheduled Project hours are unavailable.</Typography>}
            {data.members.some((member) => !member.allocationsComplete) && <Typography>Some allocation details are unavailable.</Typography>}
            {Array.from(projects.entries()).map(([id, project]) => <Box key={id} sx={{ border: 1, borderColor: "divider", p: 1 }}>
              <Typography>{project.name}</Typography>
              {project.members.map((member) => <Box key={member.id}>
                <Typography variant="body2">{member.name}: {member.hours ?? "Unavailable"} scheduled hours</Typography>
                {member.allocations.map((allocation) => <Stack key={allocation.id} direction="row" spacing={1} alignItems="center">
                  <Typography variant="body2">Override — {allocation.weeklyRateValue} {allocation.weeklyRateUnit} ({allocation.startDate}–{allocation.endDate})</Typography>
                  <Button size="small" disabled={allocationDraft !== null || opening || allocationPending || allocationUncertain || currentCapacity(scope) === null}
                    onClick={() => void selectAllocation(scope, member.id, allocation.id)}>Inspect allocation</Button>
                </Stack>)}
              </Box>)}
            </Box>)}
          </>;
        })()}
      </Stack>
    );
  }

  return (
    <Box component="section" aria-label="People capacity" sx={{ p: 2, minWidth: 0 }}>
      <Stack spacing={2}>
        <Typography variant="h5" component="h1">
          People
        </Typography>

        <Typography>
          {teamId === null ? "No Team selected" : `Team: ${teamId}`}
        </Typography>
        <Typography variant="body2">Choose a Team using the selector above.</Typography>

        <Box component="form" onSubmit={submitInterval} sx={workspaceToolbarSx}>
          <Stack
            direction={{ xs: "column", sm: "row" }}
            gap={1.5}
            useFlexGap
            flexWrap="wrap"
            alignItems={{ sm: "center" }}
            sx={{ width: "100%" }}
          >
            <TextField
              label="Start date"
              type="date"
              value={startDate}
              onChange={(event) => setStartDate(event.target.value)}
              InputLabelProps={{ shrink: true }}
              required
            />
            <TextField
              label="End date"
              type="date"
              value={endDate}
              onChange={(event) => setEndDate(event.target.value)}
              InputLabelProps={{ shrink: true }}
              required
            />
            <Button type="submit" variant="contained">
              Apply interval
            </Button>
            <Button onClick={previousPeriod} disabled={interval === null}>
              Previous period
            </Button>
            <Button onClick={nextPeriod} disabled={interval === null}>
              Next period
            </Button>
          </Stack>
        </Box>

        {intervalError !== null && <Alert severity="error">{intervalError}</Alert>}

        <Stack direction="row" spacing={2} alignItems="center">
          <FormControl size="small" sx={{ minWidth: 140 }}>
            <InputLabel id={presentationLabelId}>Presentation</InputLabel>
            <Select
              labelId={presentationLabelId}
              label="Presentation"
              value={presentation}
              onChange={changePeopleWork}
            >
              <MenuItem value="People">People</MenuItem>
              <MenuItem value="Work">Work</MenuItem>
            </Select>
          </FormControl>
          <Button
            onClick={retryCapacity}
            disabled={scope === null || capacityQuery.isFetching}
          >
            Retry capacity
          </Button>
        </Stack>

        <Typography variant="body2">
          Capacity describes scheduled hours, not actual time spent.
        </Typography>
        <Box aria-live="polite">{presentCapacityState()}</Box>
        {allocationNotice !== null && <Alert severity={allocationUncertain || allocationStale ? "warning" : "info"}>{allocationNotice}</Alert>}
        {scope !== null && <Button sx={{ alignSelf: "flex-start" }} disabled={allocationDraft !== null || opening ||
          allocationPending || allocationUncertain || createAction(scope) === null} onClick={openAllocation}>New allocation</Button>}
        {opening && <Typography>Loading allocation details…</Typography>}
        {allocationDraft !== null && (
          <Box component="section" aria-label="Allocation editor" sx={{ border: 1, borderColor: "divider", borderRadius: 1, p: 2 }}>
            <Stack spacing={1.5}>
              <Typography variant="h6">{allocationDraft.allocationId === null ? "New allocation" : `Allocation ${allocationDraft.allocationId}`}</Typography>
              {allocationDraft.detail !== null && <Typography variant="body2">
                Member: {allocationDraft.detail.accountId ?? "Unavailable"} · Project: {allocationDraft.detail.projectId ?? "Unavailable"} ·
                Dates: {allocationDraft.detail.startDate ?? "Unavailable"}–{allocationDraft.detail.endDate ?? "Unavailable"} ·
                Weekly rate: {allocationDraft.detail.weeklyRateValue ?? "Unavailable"} {allocationDraft.detail.weeklyRateUnit ?? ""}
              </Typography>}
              {!sameCurrentScope(allocationDraft.scope) && <Alert severity="warning">
                This draft belongs to Team {allocationDraft.scope.teamId} and its original interval. Return to that context to save it.
              </Alert>}
              {allocationPending && <Alert severity="info">Allocation change is pending confirmation.</Alert>}
              {allocationUncertain && <Alert severity="warning">The outcome is uncertain. This draft remains guarded; a capacity refresh does not confirm the change.</Alert>}
              {allocationCommittedEarlier && <Alert severity="warning">The earlier change was confirmed. The newer draft is retained; inspect the current allocation before making another change.</Alert>}
              {allocationStale && <Alert severity="warning" action={<Button disabled={opening} onClick={() => void refreshStaleAllocation()}>Refresh and review</Button>}>
                The allocation or its choices changed. Refresh the data and review the retained draft.
              </Alert>}
              {!allocationStale && !allocationUncertain && sameCurrentScope(allocationDraft.scope) &&
                (allocationDraft.allocationId === null ? createAction(allocationDraft.scope) === null : currentDetail(allocationDraft) === null) &&
                <Alert severity="warning" action={<Button disabled={opening || allocationPending} onClick={() => void refreshStaleAllocation()}>Refresh and review</Button>}>
                  Allocation evidence is stale or unavailable. The draft is retained.
                </Alert>}
              {allocationDraft.values === null && <Alert severity="warning">Some allocation fields are undisclosed; editing is unavailable.</Alert>}
              {allocationDraft.action === null && <Alert severity="warning">The allocation edit decision is unavailable.</Alert>}
              {allocationDraft.action !== null && allocationChoices.isPending && <CircularProgress size={20} aria-label="Loading allocation choices" />}
              {allocationChoices.isError && <Alert severity="warning" action={<Button onClick={() => void allocationChoices.refetch()}>Retry</Button>}>
                Allocation choices are unavailable or denied. The draft is retained.
              </Alert>}
              {allocationDraft.action !== null && allocationChoices.data !== undefined && currentChoices(allocationDraft) === null &&
                !allocationChoices.isError && <Alert severity="warning" action={<Button disabled={allocationChoices.isFetching}
                  onClick={() => void allocationChoices.refetch()}>Refresh choices</Button>}>Allocation choices are stale. The draft is retained.</Alert>}
              {allocationDraft.values !== null && allocationChoices.data !== undefined && (() => {
                const values = allocationDraft.values;
                const choices = allocationChoices.data;
                const target = allocationDraft.allocationId ?? allocationDraft.scope.teamId;
                const action = allocationDraft.allocationId === null ? "capacity_allocation_create" : "capacity_allocation_update";
                const fieldAllowed = (field: string) => currentChoices(allocationDraft) !== null &&
                  allowed(choices.controls, allocationDraft.scope, action, target, allocationDraft.revision, field);
                const update = (patch: Partial<AllocationFields>) => setAllocationDraft((current) =>
                  current === null || current.values === null ? current : { ...current, values: { ...current.values, ...patch } });
                const workValue = values.workType === null ? "" : JSON.stringify([values.workType, values.workId]);
                return <Stack spacing={1.5}>
                  <TextField select label="Member" value={values.accountId} disabled={allocationDraft.allocationId !== null || !fieldAllowed("accountId")}
                    onChange={(event) => update({ accountId: event.target.value })}>
                    <MenuItem value="">Select a member</MenuItem>
                    {values.accountId !== "" && !choices.members.some((member) => member.accountId === values.accountId) &&
                      <MenuItem value={values.accountId} disabled>Current member unavailable</MenuItem>}
                    {choices.members.map((member) => <MenuItem key={member.accountId} value={member.accountId}>{member.name}</MenuItem>)}
                  </TextField>
                  <TextField select label="Project" value={values.projectId} disabled={!fieldAllowed("projectId")} onChange={(event) => update({ projectId: event.target.value })}>
                    <MenuItem value="">Select a Project</MenuItem>
                    {values.projectId !== "" && !choices.projects.some((project) => project.projectId === values.projectId) &&
                      <MenuItem value={values.projectId} disabled>Current Project unavailable</MenuItem>}
                    {choices.projects.map((project) => <MenuItem key={project.projectId} value={project.projectId}>{project.name}</MenuItem>)}
                  </TextField>
                  <TextField label="Start date" type="date" value={values.startDate} disabled={!fieldAllowed("startDate")} InputLabelProps={{ shrink: true }}
                    onChange={(event) => update({ startDate: event.target.value })} />
                  <TextField label="End date" type="date" value={values.endDate} disabled={!fieldAllowed("endDate")} InputLabelProps={{ shrink: true }}
                    onChange={(event) => update({ endDate: event.target.value })} />
                  <Typography variant="caption">Allocation dates must cover whole Monday–Sunday weeks.</Typography>
                  <TextField select label="Weekly unit" value={values.weeklyRateUnit} disabled={!fieldAllowed("weeklyRateUnit")}
                    onChange={(event) => update({ weeklyRateUnit: event.target.value as AllocationFields["weeklyRateUnit"] })}>
                    <MenuItem value="hours_per_week">Hours per week</MenuItem><MenuItem value="percentage">Percentage</MenuItem>
                  </TextField>
                  <TextField label="Weekly rate" type="number" inputProps={{ min: 0, step: "any" }} value={values.weeklyRateValue} disabled={!fieldAllowed("weeklyRateValue")}
                    onChange={(event) => update({ weeklyRateValue: event.target.value })} />
                  <TextField select label="Work (optional)" value={workValue} disabled={!fieldAllowed("workType") || !fieldAllowed("workId")} onChange={(event) => {
                    if (event.target.value === "") update({ workType: null, workId: null });
                    else { const work = choices.work.find((entry) => JSON.stringify([entry.type, entry.id]) === event.target.value);
                      if (work !== undefined) update({ workType: work.type, workId: work.id }); }
                  }}>
                    <MenuItem value="">No specific work</MenuItem>
                    {workValue !== "" && !choices.work.some((work) => JSON.stringify([work.type, work.id]) === workValue && work.projectIds.includes(values.projectId)) &&
                      <MenuItem value={workValue} disabled>Current work unavailable for this Project</MenuItem>}
                    {choices.work.filter((work) => work.projectIds.includes(values.projectId)).map((work) =>
                      <MenuItem key={JSON.stringify([work.type, work.id])} value={JSON.stringify([work.type, work.id])}>{work.label}</MenuItem>)}
                  </TextField>
                </Stack>;
              })()}
              <Stack direction="row" spacing={1}>
                <Button variant="contained" disabled={!canSave(allocationDraft)} onClick={saveAllocation}>Save allocation</Button>
                {allocationDraft.allocationId !== null && <Button disabled={!canDelete(allocationDraft)} onClick={deleteAllocation}>Delete allocation</Button>}
                <Button disabled={allocationPending || allocationUncertain} onClick={() => {
                  if (JSON.stringify(allocationDraft.values) !== JSON.stringify(allocationDraft.initial)) setDiscardOpen(true);
                  else { setAllocationDraft(null); setAllocationStale(false); setAllocationCommittedEarlier(false); }
                }}>Cancel</Button>
              </Stack>
              {allocationDraft.allocationId !== null && JSON.stringify(allocationDraft.values) !== JSON.stringify(allocationDraft.initial) &&
                <Typography variant="caption">Discard or save draft changes before deleting this allocation.</Typography>}
            </Stack>
          </Box>
        )}
      </Stack>
      <Dialog open={discardOpen} onClose={() => setDiscardOpen(false)}>
        <DialogTitle>Discard allocation draft?</DialogTitle>
        <DialogContent>The unsaved allocation changes will be discarded.</DialogContent>
        <DialogActions><Button onClick={() => setDiscardOpen(false)}>Keep editing</Button>
          <Button onClick={() => { setDiscardOpen(false); setAllocationDraft(null); setAllocationStale(false); setAllocationCommittedEarlier(false); }}>Discard</Button></DialogActions>
      </Dialog>
    </Box>
  );
}

export function PeopleView(props: PeopleViewProps): React.ReactElement {
  const { context, teamId } = props;
  const key = JSON.stringify([
    context.actorId,
    context.sessionId,
    context.workspaceId,
  ]);

  return <PeopleScreen key={key} context={context} teamId={teamId} />;
}

// 
