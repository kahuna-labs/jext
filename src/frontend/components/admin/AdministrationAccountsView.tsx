import React, {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  List,
  ListItem,
  ListItemButton,
  ListItemText,
  Menu,
  MenuItem,
  Slider,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useForm, useWatch } from "react-hook-form";
import {
  AdministrationDiscoveryInterface,
  type AdministrationChoicesProjection,
} from "../../api/AdministrationDiscoveryInterface";
import { AccountSessionInterface } from "../../api/AccountSessionInterface";
import { AccountAdministrationInterface } from "../../api/AccountAdministrationInterface";
import { CapacityInterface, type AvailabilityReadDto, type WorkingWeekReadDto } from "../../api/CapacityInterface";
import type { AccountSessionTransportRow } from "../../api/accountSchemas";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../../models/browserProjections";
import { ProtectedReadQuery } from "../../queries/ProtectedReadQuery";
import { administrationChangeQueryFilters, administrationQueryScopes, invalidateAdministrationAccountChoices } from "../../queries/QueryClient";
import { sessionCoordinatorBindingStore } from "../../contracts/dependencyInjection";
import { AccountSessionActionMutation, sessionActionFailureMessage } from "../../mutations/AccountSessionActionMutation";
import { CapacityChangeError, CapacityChangeMutation } from "../../mutations/CapacityChangeMutation";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";

type ContextScope = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

type AccountChoice = NonNullable<
  AdministrationChoicesProjection["accounts"]
>[number];

type AccountScope = ContextScope &
  Readonly<{
    accountId: string;
    name: string;
    revision: number;
  }>;

type AvailabilityValues = {
  startDate: string;
  endDate: string;
  availabilityPercentage: number;
};

class ReadFailure extends Error {
  constructor(
    readonly classification: "denied" | "unavailable" | "failed",
    message: string,
  ) {
    super(message);
    this.name = "ReadFailure";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAccountChoice(value: unknown): value is AccountChoice {
  return (
    isRecord(value) &&
    typeof value.accountId === "string" &&
    typeof value.name === "string" &&
    typeof value.revision === "number"
  );
}

/** Prefix of the actor/workspace/account list; the observing session follows it. */
export function administrativeSessionListQueryKey(
  actorId: string,
  workspaceId: string,
  accountId: string,
): readonly unknown[] {
  return administrationQueryScopes.sessions({ actorId, workspaceId, sessionId: "" }, accountId).slice(0, -1);
}

function sameContext(
  left: ContextScope,
  right: ContextScope,
): boolean {
  return (
    left.actorId === right.actorId &&
    left.sessionId === right.sessionId &&
    left.workspaceId === right.workspaceId
  );
}

function sessionListScopeKey(scope: AccountScope): string {
  return JSON.stringify([scope.actorId, scope.sessionId, scope.workspaceId, scope.accountId]);
}

function readFailureText(error: Error): string {
  if (error instanceof ReadFailure) {
    if (error.classification === "denied") return "Access denied.";
    if (error.classification === "unavailable") return "The read is unavailable.";
  }
  return "The read failed.";
}

function useProtectedFailure(
  reader: ProtectedReadQuery,
  scope: (ContextScope & Readonly<{ resourceId?: string }>) | null,
  queryKey: readonly unknown[],
  error: Error | null,
): void {
  const actorId = scope?.actorId;
  const sessionId = scope?.sessionId;
  const workspaceId = scope?.workspaceId;
  const resourceId = scope?.resourceId;

  useEffect(() => {
    if (
      actorId === undefined ||
      sessionId === undefined ||
      workspaceId === undefined ||
      error === null
    ) {
      return;
    }

    reader.subscribe(
      {
        actorId,
        sessionId,
        workspaceId,
        queryKey,
        ...(resourceId === undefined ? {} : { resourceId }),
      },
      null,
      error,
    );
  }, [reader, actorId, sessionId, workspaceId, resourceId, queryKey, error]);
}

export function AdministrationAccountsView(): React.ReactElement {
  const context = useSyncExternalStore(
    (notify) => UseWorkspaceUiStore.subscribe(notify),
    () => UseWorkspaceUiStore.getState().acceptedContext,
    () => null,
  );

  if (context === null) {
    return <Alert severity="info">A confirmed workspace is required.</Alert>;
  }

  return <AccountsScreen context={context} />;
}

function AccountsScreen({
  context,
}: {
  context: AcceptedWorkspaceDeliveryContextBrowserProjection;
}): React.ReactElement {
  const { actorId, sessionId, workspaceId } = context;
  const queryClient = useQueryClient();
  const discovery = useMemo(() => new AdministrationDiscoveryInterface(), []);
  const sessionsApi = useMemo(() => new AccountSessionInterface(), []);
  const accountAdministration = useMemo(() => new AccountAdministrationInterface(), []);
  const capacity = useMemo(() => new CapacityInterface(), []);
  const capacityMutation = useMemo(() => new CapacityChangeMutation(capacity, queryClient), [capacity, queryClient]);
  const protectedReads = useMemo(
    () => new ProtectedReadQuery(queryClient),
    [queryClient],
  );
  const binding = useSyncExternalStore(
    sessionCoordinatorBindingStore.subscribe,
    sessionCoordinatorBindingStore.getSnapshot,
    () => null,
  );
  const sessionMutation = useMemo(() => binding === null ? null :
    new AccountSessionActionMutation(queryClient, binding.coordinator, sessionsApi),
  [binding, queryClient, sessionsApi]);
  const [pendingSessions, setPendingSessions] = useState<ReadonlySet<string>>(() => new Set());
  const pendingSessionRef = useRef(new Set<string>());
  const [sessionRefreshScopes, setSessionRefreshScopes] = useState<ReadonlySet<string>>(() => new Set());
  const [sessionNotice, setSessionNotice] = useState<{
    scope: AccountScope; message: string; success: boolean;
  } | null>(null);
  const [deactivationTarget, setDeactivationTarget] = useState<AccountScope | null>(null);
  const [deactivationPending, setDeactivationPending] = useState(false);
  const deactivationGuard = useRef(false);
  const [deactivationNotice, setDeactivationNotice] = useState<{
    scope: AccountScope; message: string; success: boolean;
  } | null>(null);
  const [invitationEmail, setInvitationEmail] = useState("");
  const [invitationPending, setInvitationPending] = useState(false);
  const invitationGuard = useRef(false);
  const [invitationNotice, setInvitationNotice] = useState<{
    scope: ContextScope; message: string; success: boolean;
  } | null>(null);
  useEffect(() => {
    setInvitationEmail("");
    setInvitationNotice(null);
  }, [actorId, sessionId, workspaceId]);

  const [selection, setSelection] = useState<AccountScope | null>(null);
  const [sessionTarget, setSessionTarget] = useState<AccountScope | null>(null);
  const [availabilityTarget, setAvailabilityTarget] =
    useState<AccountScope | null>(null);
  const selectionRef = useRef(selection); selectionRef.current = selection;
  const availabilityTargetRef = useRef(availabilityTarget); availabilityTargetRef.current = availabilityTarget;
  const [draftOrigin, setDraftOrigin] = useState<AccountScope | null>(null);
  const [editingAvailability, setEditingAvailability] = useState<{ id: string; revision: number } | null>(null);
  const draftOriginRef = useRef(draftOrigin); draftOriginRef.current = draftOrigin;
  const editingAvailabilityRef = useRef(editingAvailability); editingAvailabilityRef.current = editingAvailability;
  const availabilityPendingRef = useRef(new Set<string>());
  const [availabilityPending, setAvailabilityPending] = useState<ReadonlySet<string>>(new Set());
  const [availabilityReview, setAvailabilityReview] = useState<ReadonlySet<string>>(new Set());
  const [availabilityNotice, setAvailabilityNotice] = useState<{ scope: AccountScope; text: string } | null>(null);
  const [workingWeekOpen, setWorkingWeekOpen] = useState(false);
  const [workingWeekDraft, setWorkingWeekDraft] = useState<{ scope: ContextScope; hours: string; revision: number } | null>(null);
  const workingWeekDraftRef = useRef(workingWeekDraft); workingWeekDraftRef.current = workingWeekDraft;
  const workingWeekPendingRef = useRef(false);
  const [workingWeekPending, setWorkingWeekPending] = useState(false);
  const [workingWeekReview, setWorkingWeekReview] = useState<string | null>(null);
  const [workingWeekNotice, setWorkingWeekNotice] = useState<{ scope: ContextScope; text: string } | null>(null);
  const [menuAnchor, setMenuAnchor] = useState<HTMLElement | null>(null);

  const availabilityForm = useForm<AvailabilityValues>({
    defaultValues: {
      startDate: "",
      endDate: "",
      availabilityPercentage: 100,
    },
  });
  const percentage = useWatch({
    control: availabilityForm.control,
    name: "availabilityPercentage",
  });

  const choicesKey = useMemo(
    () => [actorId, workspaceId, "account-choices", sessionId] as const,
    [actorId, workspaceId, sessionId],
  );

  const choices = useQuery<{ accounts: readonly AccountChoice[]; invitationDecision: AdministrationChoicesProjection["invitationDecision"] }, Error>({
    queryKey: choicesKey,
    retry: false,
    queryFn: async () => {
      const outcome = await discovery.choices({ actorId, workspaceId });
      if (outcome.kind !== "confirmed") {
        if (outcome.kind === "denied") {
          throw new ReadFailure("denied", "Account discovery was denied");
        }
        if (outcome.kind === "unavailable") {
          throw new ReadFailure("unavailable", "Account discovery is unavailable");
        }
        throw new ReadFailure("failed", "Account discovery did not confirm a result");
      }

      const projection = outcome.value;
      if (
        projection.scope.actorId !== actorId ||
        projection.scope.workspaceId !== workspaceId
      ) {
        throw new ReadFailure("failed", "Account discovery scope does not match");
      }
      if (!Array.isArray(projection.accounts)) {
        throw new ReadFailure("unavailable", "Account choices were not disclosed");
      }

      const entries: readonly unknown[] = projection.accounts;
      const accounts = entries.map((entry) => {
        if (!isAccountChoice(entry)) {
          throw new ReadFailure("failed", "Invalid account choice");
        }
        return entry;
      });
      return { accounts, invitationDecision: projection.invitationDecision };
    },
  });

  const currentScope = useMemo<ContextScope>(
    () => ({ actorId, sessionId, workspaceId }),
    [actorId, sessionId, workspaceId],
  );
  useProtectedFailure(protectedReads, currentScope, choicesKey, choices.error);

  const choicesDenied =
    choices.error instanceof ReadFailure &&
    choices.error.classification === "denied";
  const visibleChoices = choicesDenied ? undefined : choices.data?.accounts;
  const selected =
    selection !== null && sameContext(selection, currentScope)
      ? visibleChoices?.find((account) => account.accountId === selection.accountId)
      : undefined;

  // 
  function selectMember(member: AccountChoice): void {
    if (choices.error !== null || choices.data === undefined) return;
    const permitted = choices.data.accounts.find(
      (candidate) =>
        candidate.accountId === member.accountId &&
        candidate.name === member.name &&
        candidate.revision === member.revision,
    );
    if (permitted === undefined) return;

    setSelection({ ...currentScope, ...permitted });
    setSessionTarget(null);
    setAvailabilityTarget(null);
    setDeactivationTarget(null);
    setMenuAnchor(null);
  }

  const activeSessionTarget =
    sessionTarget !== null &&
    selected !== undefined &&
    sameContext(sessionTarget, currentScope) &&
    sessionTarget.accountId === selected.accountId
      ? sessionTarget
      : null;
  const sessionNeedsRefresh = activeSessionTarget !== null && sessionRefreshScopes.has(sessionListScopeKey(activeSessionTarget));

  const sessionsKey = useMemo(
    () => activeSessionTarget === null
      ? administrationQueryScopes.sessions(currentScope, null)
      : [...administrativeSessionListQueryKey(actorId, workspaceId, activeSessionTarget.accountId), sessionId] as const,
    [actorId, workspaceId, activeSessionTarget?.accountId, sessionId],
  );

  // 
  const sessions = useQuery<readonly AccountSessionTransportRow[], Error>({
    queryKey: sessionsKey,
    enabled: activeSessionTarget !== null,
    retry: false,
    queryFn: async () => {
      if (activeSessionTarget === null) {
        throw new Error("A selected account is required for session inspection");
      }

      const outcome = await sessionsApi.inspectSessions({
        kind: "administrative",
        actorId: activeSessionTarget.actorId,
        workspaceId: activeSessionTarget.workspaceId,
        accountId: activeSessionTarget.accountId,
      });
      if (outcome.origin.kind !== "administrative" ||
          outcome.origin.actorId !== activeSessionTarget.actorId ||
          outcome.origin.workspaceId !== activeSessionTarget.workspaceId ||
          outcome.origin.accountId !== activeSessionTarget.accountId) {
        throw new ReadFailure("failed", "Session inspection scope does not match");
      }
      if (outcome.outcome.kind === "denied") {
        throw new ReadFailure("denied", "Session inspection was denied");
      }
      if (outcome.outcome.kind !== "confirmed") {
        throw new ReadFailure("unavailable", "Session inspection is unavailable");
      }
      return outcome.outcome.value;
    },
  });

  const sessionReadScope = useMemo(
    () =>
      activeSessionTarget === null
        ? null
        : {
            actorId: activeSessionTarget.actorId,
            sessionId: activeSessionTarget.sessionId,
            workspaceId: activeSessionTarget.workspaceId,
            resourceId: activeSessionTarget.accountId,
          },
    [
      activeSessionTarget?.actorId,
      activeSessionTarget?.sessionId,
      activeSessionTarget?.workspaceId,
      activeSessionTarget?.accountId,
    ],
  );
  useProtectedFailure(protectedReads, sessionReadScope, sessionsKey, sessions.error);

  const activeAvailabilityTarget =
    availabilityTarget !== null &&
    selected !== undefined &&
    sameContext(availabilityTarget, currentScope) &&
    availabilityTarget.accountId === selected.accountId
      ? availabilityTarget
      : null;

  const availabilityKey = useMemo(
    () => administrationQueryScopes.availability(currentScope, activeAvailabilityTarget?.accountId ?? null),
    [actorId, workspaceId, activeAvailabilityTarget?.accountId, sessionId],
  );

  const availability = useQuery<AvailabilityReadDto, Error>({
    queryKey: availabilityKey,
    enabled: activeAvailabilityTarget !== null,
    retry: false,
    queryFn: async () => {
      if (activeAvailabilityTarget === null) {
        throw new Error("A selected member is required for availability inspection");
      }
      const result = await capacity.readAvailability({
        actorId: activeAvailabilityTarget.actorId,
        workspaceId: activeAvailabilityTarget.workspaceId,
        accountId: activeAvailabilityTarget.accountId,
      });
      if (result.classification !== "allowed") {
        throw new ReadFailure(result.classification, "Availability read did not succeed");
      }
      if (result.scope.actorId !== activeAvailabilityTarget.actorId ||
          result.scope.workspaceId !== activeAvailabilityTarget.workspaceId ||
          result.scope.accountId !== activeAvailabilityTarget.accountId) {
        throw new ReadFailure("failed", "Availability scope does not match");
      }
      return result.value;
    },
  });

  const availabilityReadScope = useMemo(
    () =>
      activeAvailabilityTarget === null
        ? null
        : {
            actorId: activeAvailabilityTarget.actorId,
            sessionId: activeAvailabilityTarget.sessionId,
            workspaceId: activeAvailabilityTarget.workspaceId,
            resourceId: activeAvailabilityTarget.accountId,
          },
    [
      activeAvailabilityTarget?.actorId,
      activeAvailabilityTarget?.sessionId,
      activeAvailabilityTarget?.workspaceId,
      activeAvailabilityTarget?.accountId,
    ],
  );
  useProtectedFailure(
    protectedReads,
    availabilityReadScope,
    availabilityKey,
    availability.error,
  );

  const workingWeekKey = useMemo(
    () => administrationQueryScopes.workingWeek(currentScope),
    [actorId, workspaceId, sessionId],
  );
  const workingWeek = useQuery<WorkingWeekReadDto, Error>({
    queryKey: workingWeekKey,
    enabled: workingWeekOpen,
    retry: false,
    queryFn: async () => {
      const result = await capacity.readWorkingWeek({ actorId, workspaceId });
      if (result.classification !== "allowed") {
        throw new ReadFailure(result.classification, "Working-week read did not succeed");
      }
      if (result.scope.actorId !== actorId || result.scope.workspaceId !== workspaceId) {
        throw new ReadFailure("failed", "Working-week scope does not match");
      }
      return result.value;
    },
  });
  useProtectedFailure(
    protectedReads,
    workingWeekOpen ? currentScope : null,
    workingWeekKey,
    workingWeek.error,
  );

  function selectedScope(): AccountScope | null {
    if (selected === undefined || choices.error !== null || choices.isFetching ||
        queryClient.getQueryState(choicesKey)?.isInvalidated) return null;
    return { ...currentScope, ...selected };
  }

  function canDeactivate(target: AccountScope): boolean {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const decision = selected?.deactivationDecision;
    return current !== null && sameContext(target, current) && selected?.accountId === target.accountId &&
      selected.revision === target.revision && choices.error === null && !choices.isFetching &&
      !queryClient.getQueryState(choicesKey)?.isInvalidated && decision !== undefined &&
      decision.actorId === target.actorId && decision.workspaceId === target.workspaceId &&
      decision.resourceId === target.accountId && decision.action === "account_deactivate" &&
      decision.field === null && decision.relationship === null &&
      decision.resourceRevision === target.revision && decision.decision === "allowed";
  }

  async function confirmDeactivation(): Promise<void> {
    const target = deactivationTarget;
    if (target === null || !canDeactivate(target) || deactivationGuard.current) return;
    deactivationGuard.current = true;
    setDeactivationPending(true);
    setDeactivationNotice(null);
    try {
      const result = await accountAdministration.deactivate(target, target.accountId, target.revision);
      if (result.kind !== "confirmed") {
        void queryClient.invalidateQueries({ queryKey: choicesKey, exact: true, refetchType: "none" });
        const message = result.kind === "denied" ? "Deactivation was denied." :
          result.kind === "stale" ? "The account changed. Refresh before trying again." :
          result.kind === "rejected" ? "Deactivation was rejected." :
          "Deactivation was not confirmed. Refresh before retrying.";
        setDeactivationNotice({ scope: target, message, success: false });
        setDeactivationTarget((previous) => previous === target ? null : previous);
        return;
      }
      if (result.actorId !== target.actorId || result.sessionId !== target.sessionId ||
          result.workspaceId !== target.workspaceId || result.accountId !== target.accountId ||
          result.active !== false || result.revision !== target.revision + 1) {
        void queryClient.invalidateQueries({ queryKey: choicesKey, exact: true, refetchType: "none" });
        setDeactivationNotice({ scope: target, message: "Deactivation was not confirmed.", success: false });
        setDeactivationTarget((previous) => previous === target ? null : previous);
        return;
      }
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      let refreshFailed = false;
      if (current !== null && sameContext(target, current)) {
        const filters = administrationChangeQueryFilters(queryClient, {
          actorId: target.actorId, sessionId: target.sessionId, workspaceId: target.workspaceId,
          productIds: [], projectIds: [], teamIds: [], accountIds: [target.accountId],
        });
        const work: Promise<unknown>[] = filters
          .filter((filter) => !filter.queryKey || filter.queryKey.length !== choicesKey.length ||
            !filter.queryKey.every((value, index) => value === choicesKey[index]))
          .map((filter) => queryClient.invalidateQueries(filter));
        work.push(invalidateAdministrationAccountChoices(queryClient, choicesKey));
        if (binding?.session.accountId === target.actorId && binding.session.sessionId === target.sessionId) {
          work.push(binding.coordinator.recheckSession(target));
        }
        refreshFailed = (await Promise.allSettled(work)).some((item) => item.status === "rejected");
      }
      setDeactivationTarget((previous) => previous === target ? null : previous);
      setDeactivationNotice({ scope: target, success: true,
        message: refreshFailed ? "Deactivation confirmed; some information could not be refreshed." : "Deactivation confirmed." });
    } catch {
      void queryClient.invalidateQueries({ queryKey: choicesKey, exact: true, refetchType: "none" });
      setDeactivationNotice({ scope: target, message: "Deactivation was not confirmed. Refresh before retrying.", success: false });
      setDeactivationTarget((previous) => previous === target ? null : previous);
    } finally {
      deactivationGuard.current = false;
      setDeactivationPending(false);
    }
  }

  function openSessions(): void {
    const account = selectedScope();
    if (account === null) return;
    setSessionTarget(account);
    setMenuAnchor(null);
  }

  function openAvailability(): void {
    const account = selectedScope();
    if (account === null) return;
    setAvailabilityTarget(account);
    if (draftOrigin === null) {
      setDraftOrigin(account);
      setEditingAvailability(null);
      availabilityForm.reset({
        startDate: "",
        endDate: "",
        availabilityPercentage: 100,
      });
    }
    setMenuAnchor(null);
  }

  // 
  function cancelAvailability(): void {
    setDraftOrigin(null);
    setEditingAvailability(null);
    availabilityForm.reset({
      startDate: "",
      endDate: "",
      availabilityPercentage: 100,
    });
  }

  const startField = availabilityForm.register("startDate", {
    required: "Start date is required.",
    validate: (value) => {
      const date = new Date(`${value}T00:00:00.000Z`);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-") || !Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) return "Enter a valid date.";
      const end = availabilityForm.getValues("endDate");
      return end === "" || value <= end || "Start date must not follow end date.";
    },
  });
  const endField = availabilityForm.register("endDate", {
    required: "End date is required.",
    validate: (value) => {
      const date = new Date(`${value}T00:00:00.000Z`);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-") || !Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) return "Enter a valid date.";
      const start = availabilityForm.getValues("startDate");
      return start === "" || start <= value || "End date must not precede start date.";
    },
  });

  const visibleDraft =
    draftOrigin !== null && sameContext(draftOrigin, currentScope)
      ? draftOrigin
      : null;
  const sessionDenied =
    sessions.error instanceof ReadFailure &&
    sessions.error.classification === "denied";
  const availabilityDenied = availability.error instanceof ReadFailure &&
    availability.error.classification === "denied";

  function availabilityKeyFor(accountId: string, periodId?: string): string {
    return JSON.stringify([actorId, sessionId, workspaceId, accountId, periodId ?? "new"]);
  }
  function currentAvailability(account: AccountScope): AvailabilityReadDto | null {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const state = queryClient.getQueryState<AvailabilityReadDto>(availabilityKey);
    if (current === null || !sameContext(account, current) || activeAvailabilityTarget?.accountId !== account.accountId ||
        selected?.accountId !== account.accountId || selected.revision !== account.revision || choices.error !== null || choices.isFetching ||
        queryClient.getQueryState(choicesKey)?.isInvalidated || state?.status !== "success" || state.fetchStatus !== "idle" ||
        state.isInvalidated || state.data === undefined || state.data !== availability.data || state.data.accountId !== account.accountId ||
        state.data.actorId !== account.actorId || state.data.workspaceId !== account.workspaceId || state.data.accountRevision !== account.revision) return null;
    return state.data;
  }
  function availabilityAllowed(account: AccountScope, action: "capacity_availability_create" | "capacity_availability_update" | "capacity_availability_delete",
    targetId: string, revision: number, fields: readonly (string | null)[]): boolean {
    const data = currentAvailability(account);
    return data !== null && fields.every((field) => data.controls.some((control) => control.actorId === account.actorId &&
      control.workspaceId === account.workspaceId && control.resourceId === targetId && control.resourceRevision === revision &&
      control.action === action && control.field === field && control.relationship === null && control.decision === "allowed"));
  }
  function canSaveAvailability(account: AccountScope, period: { id: string; revision: number } | null): boolean {
    const key = availabilityKeyFor(account.accountId, period?.id);
    if (availabilityPendingRef.current.has(key) || availabilityReview.has(key)) return false;
    if (period === null) return availabilityAllowed(account, "capacity_availability_create", account.accountId, account.revision,
      [null, "startDate", "endDate", "availabilityPercentage"]);
    const data = currentAvailability(account);
    return data?.periods.some((entry) => entry.id === period.id && entry.revision === period.revision && entry.accountId === account.accountId) === true &&
      availabilityAllowed(account, "capacity_availability_update", period.id, period.revision,
        [null, "startDate", "endDate", "availabilityPercentage"]);
  }
  function editAvailability(period: AvailabilityReadDto["periods"][number]): void {
    const account = activeAvailabilityTarget;
    if (account === null || period.revision === undefined || period.startDate === undefined || period.endDate === undefined ||
        period.availabilityPercentage === undefined || !canSaveAvailability(account, { id: period.id, revision: period.revision })) return;
    if (availabilityForm.formState.isDirty) {
      setAvailabilityNotice({ scope: account, text: "Finish or cancel the existing availability draft first." }); return;
    }
    setDraftOrigin(account); setEditingAvailability({ id: period.id, revision: period.revision });
    availabilityForm.reset({ startDate: period.startDate, endDate: period.endDate, availabilityPercentage: period.availabilityPercentage });
  }
  async function saveAvailability(values: AvailabilityValues): Promise<void> {
    const account = draftOriginRef.current, period = editingAvailabilityRef.current;
    if (account === null || !canSaveAvailability(account, period) || !Number.isFinite(values.availabilityPercentage) ||
        values.availabilityPercentage < 0 || values.availabilityPercentage > 100) return;
    const key = availabilityKeyFor(account.accountId, period?.id), captured = { ...values };
    availabilityPendingRef.current.add(key); setAvailabilityPending(new Set(availabilityPendingRef.current));
    try {
      await capacityMutation.saveAvailability({ ...account, kind: "save", snapshot: { ...captured,
        ...(period === null ? {} : { periodId: period.id, revision: period.revision }) } });
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      if (current !== null && sameContext(account, current) && draftOriginRef.current === account && editingAvailabilityRef.current === period &&
          Object.entries(captured).every(([field, value]) => availabilityForm.getValues(field as keyof AvailabilityValues) === value)) {
        setDraftOrigin(null); setEditingAvailability(null); availabilityForm.reset({ startDate: "", endDate: "", availabilityPercentage: 100 });
      }
      setAvailabilityNotice({ scope: account, text: "Availability change confirmed." });
    } catch (error) {
      if (error instanceof CapacityChangeError && (error.classification === "stale" || error.classification === "uncertain"))
        setAvailabilityReview((previous) => new Set(previous).add(key));
      setAvailabilityNotice({ scope: account, text: error instanceof CapacityChangeError && error.classification === "uncertain"
        ? "The outcome is uncertain. Refresh and review the retained draft." : "The change was not confirmed. The draft is retained." });
    } finally { availabilityPendingRef.current.delete(key); setAvailabilityPending(new Set(availabilityPendingRef.current)); }
  }
  async function deleteAvailability(period: AvailabilityReadDto["periods"][number]): Promise<void> {
    const account = activeAvailabilityTarget;
    if (account === null || period.revision === undefined || period.startDate === undefined || period.endDate === undefined ||
        period.availabilityPercentage === undefined || period.accountId !== account.accountId ||
        !availabilityAllowed(account, "capacity_availability_delete", period.id, period.revision, [null])) return;
    const key = availabilityKeyFor(account.accountId, period.id);
    if (availabilityPendingRef.current.has(key) || availabilityReview.has(key)) return;
    availabilityPendingRef.current.add(key); setAvailabilityPending(new Set(availabilityPendingRef.current));
    try {
      await capacityMutation.deleteAvailability({ ...account, kind: "delete", snapshot: { periodId: period.id, revision: period.revision } });
      setAvailabilityNotice({ scope: account, text: "Availability override removed." });
    } catch (error) {
      if (error instanceof CapacityChangeError && (error.classification === "stale" || error.classification === "uncertain"))
        setAvailabilityReview((previous) => new Set(previous).add(key));
      setAvailabilityNotice({ scope: account, text: error instanceof CapacityChangeError && error.classification === "uncertain"
        ? "The deletion outcome is uncertain. Refresh and review the override." : "The override removal was not confirmed." });
    } finally { availabilityPendingRef.current.delete(key); setAvailabilityPending(new Set(availabilityPendingRef.current)); }
  }
  const workingWeekDenied = workingWeek.error instanceof ReadFailure &&
    workingWeek.error.classification === "denied";

  function canInvite(): boolean {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const decision = choices.data?.invitationDecision;
    return current !== null && sameContext(currentScope, current) && choices.error === null &&
      !choices.isFetching && !queryClient.getQueryState(choicesKey)?.isInvalidated &&
      decision !== undefined && decision.actorId === actorId && decision.workspaceId === workspaceId &&
      decision.resourceId === workspaceId && decision.action === "account_invite" &&
      decision.field === null && decision.relationship === null && decision.resourceRevision === null &&
      decision.decision === "allowed";
  }

  async function submitInvitation(event: React.FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const email = invitationEmail;
    if (!canInvite() || invitationGuard.current || !/^[^\s@]+@[^\s@]+$/.test(email)) return;
    const scope = { ...currentScope };
    invitationGuard.current = true;
    setInvitationPending(true);
    setInvitationNotice(null);
    try {
      const result = await accountAdministration.invite(scope, email);
      const message = result.kind === "confirmed"
        ? "If the address is eligible, an invitation may be sent. Delivery is not confirmed."
        : result.kind === "denied" ? "Invitation was denied."
        : result.kind === "rejected" ? "Invitation request was rejected."
        : "The invitation request could not be confirmed.";
      setInvitationNotice({ scope, message, success: result.kind === "confirmed" });
      if (result.kind !== "confirmed") {
        void queryClient.invalidateQueries({ queryKey: choicesKey, exact: true, refetchType: "none" });
      }
    } finally {
      invitationGuard.current = false;
      setInvitationPending(false);
    }
  }

  const weekScopeKey = JSON.stringify([actorId, sessionId, workspaceId]);
  function currentWeek(): WorkingWeekReadDto | null {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const state = queryClient.getQueryState<WorkingWeekReadDto>(workingWeekKey);
    if (current === null || !sameContext(currentScope, current) || state?.status !== "success" || state.fetchStatus !== "idle" ||
        state.isInvalidated || state.data === undefined || state.data !== workingWeek.data || state.data.actorId !== actorId ||
        state.data.workspaceId !== workspaceId || state.data.standardWeekHours === undefined || state.data.workspaceRevision === undefined ||
        state.data.basisRevision !== state.data.workspaceRevision) return null;
    return state.data;
  }
  function weekAllowed(): boolean {
    const data = currentWeek();
    return data !== null && [null, "standardWeekHours"].every((field) => data.controls.some((control) =>
      control.actorId === actorId && control.workspaceId === workspaceId && control.resourceId === workspaceId &&
      control.action === "capacity_working_week_update" && control.resourceRevision === data.workspaceRevision &&
      control.field === field && control.relationship === null && control.decision === "allowed"));
  }
  function saveWorkingWeek(): void {
    const draft = workingWeekDraftRef.current, data = currentWeek();
    if (draft === null || data?.workspaceRevision === undefined || !sameContext(draft.scope, currentScope) ||
        draft.revision !== data.workspaceRevision || !weekAllowed() || workingWeekPendingRef.current || workingWeekReview === weekScopeKey ||
        draft.hours.trim() === "") return;
    const hours = Number(draft.hours);
    if (!Number.isFinite(hours) || hours < 0) return;
    workingWeekPendingRef.current = true; setWorkingWeekPending(true); setWorkingWeekNotice(null);
    void capacityMutation.saveWorkingWeek({ ...draft.scope, hours, revision: draft.revision }).then(() => {
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      if (current === null || !sameContext(draft.scope, current)) return;
      const latest = workingWeekDraftRef.current;
      if (latest === draft) setWorkingWeekDraft(null);
      setWorkingWeekNotice({ scope: draft.scope, text: latest === draft ? "Working week confirmed." : "The submitted week was confirmed; newer draft values are retained." });
    }).catch((error: unknown) => {
      if (error instanceof CapacityChangeError && (error.classification === "stale" || error.classification === "uncertain")) setWorkingWeekReview(weekScopeKey);
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      if (current !== null && sameContext(draft.scope, current)) setWorkingWeekNotice({ scope: draft.scope,
        text: error instanceof CapacityChangeError && error.classification === "uncertain"
          ? "The outcome is uncertain. Refresh and review the retained draft." : "The working-week change was not confirmed. Your draft is retained." });
    }).finally(() => { workingWeekPendingRef.current = false; setWorkingWeekPending(false); });
  }

  async function revokeSession(row: AccountSessionTransportRow): Promise<void> {
    const target = activeSessionTarget;
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (target === null || current === null || !sameContext(target, current) ||
        choices.error !== null || choices.isFetching || sessions.error !== null || sessions.isFetching || sessionNeedsRefresh ||
        sessionMutation === null || binding?.session.accountId !== target.actorId ||
        binding.session.sessionId !== target.sessionId || row.revoked || row.revocationDecision !== "allowed" ||
        !sessions.data?.some((item) => item === row)) return;
    const key = JSON.stringify([target.actorId, target.sessionId, target.workspaceId, target.accountId, row.sessionId]);
    if (pendingSessionRef.current.has(key)) return;
    pendingSessionRef.current.add(key);
    setPendingSessions(new Set(pendingSessionRef.current));
    setSessionNotice((notice) => notice?.success === false ? notice : null);
    try {
      await sessionMutation.revoke({ actorId: target.actorId, workspaceId: target.workspaceId,
        accountId: target.accountId, sessionId: row.sessionId, listKind: "administration" });
      setSessionNotice((notice) => notice !== null && !notice.success && sameContext(notice.scope, target) &&
        notice.scope.accountId === target.accountId ? notice :
        { scope: target, message: "Session revocation confirmed.", success: true });
    } catch (error) {
      setSessionRefreshScopes((scopes) => new Set(scopes).add(sessionListScopeKey(target)));
      setSessionNotice({ scope: target, message: sessionActionFailureMessage(error), success: false });
    } finally {
      pendingSessionRef.current.delete(key);
      setPendingSessions(new Set(pendingSessionRef.current));
    }
  }

  return (
    <Stack spacing={2} sx={{ minWidth: 0, py: 2 }}>
      <Typography variant="h5" component="h1">Accounts</Typography>

      {canInvite() && (
        <Box component="form" onSubmit={(event: React.FormEvent<HTMLFormElement>) => void submitInvitation(event)}
          sx={{ p: 2, bgcolor: "background.paper", border: 1, borderColor: "divider", borderRadius: "8px" }}>
          <Stack spacing={1.25}>
            <Typography variant="h6">Invite a workspace member</Typography>
            <Typography variant="body2">Invitations are available for active, provisioned workspace members.</Typography>
            <Stack direction={{ xs: "column", sm: "row" }} gap={1.25} useFlexGap>
              <TextField label="Recipient email" type="email" value={invitationEmail} required
                sx={{ width: { xs: "100%", sm: 300 }, minWidth: 0 }}
                onChange={(event) => setInvitationEmail(event.target.value)} />
              <Button type="submit" variant="contained" disabled={invitationPending || !canInvite()}>
                {invitationPending ? "Requesting invitation…" : "Request invitation"}
              </Button>
            </Stack>
          </Stack>
        </Box>
      )}
      {invitationNotice !== null && sameContext(invitationNotice.scope, currentScope) && (
        <Alert severity={invitationNotice.success ? "info" : "warning"}>{invitationNotice.message}</Alert>
      )}

      <Box sx={{ p: 1, bgcolor: "background.paper", border: 1, borderColor: "divider", borderRadius: "8px" }}>
        <Button
          onClick={() => void choices.refetch()}
          disabled={choices.isFetching}
        >
          Refresh accounts
        </Button>
        {choices.isPending && <CircularProgress size={20} aria-label="Loading accounts" />}
        {choices.error !== null && (
          <Alert severity="warning">
            {readFailureText(choices.error)}
            {visibleChoices !== undefined && " Retained account choices are stale."}
          </Alert>
        )}
        {visibleChoices !== undefined && visibleChoices.length === 0 && (
          <Typography>No permitted accounts.</Typography>
        )}
        {visibleChoices !== undefined && visibleChoices.length > 0 && (
          <List aria-label="Account choices" disablePadding sx={{ maxHeight: 320, overflowY: "auto", mt: 1 }}>
            {visibleChoices.map((account) => (
              <ListItem key={account.accountId} disablePadding divider>
                <ListItemButton
                  dense
                  selected={selected?.accountId === account.accountId}
                  disabled={choices.error !== null}
                  onClick={() => selectMember(account)}
                >
                  <ListItemText
                    primary={account.name}
                    secondary={`ID: ${account.accountId} · Revision: ${account.revision}`}
                  />
                </ListItemButton>
              </ListItem>
            ))}
          </List>
        )}
      </Box>

      {selected !== undefined && (
        <Box>
          <Typography variant="h6">{selected.name}</Typography>
          <Typography variant="body2">
            ID: {selected.accountId} · Revision: {selected.revision}
          </Typography>
          <Button
            aria-haspopup="menu"
            aria-expanded={menuAnchor !== null}
            disabled={choices.error !== null}
            onClick={(event) => setMenuAnchor(event.currentTarget)}
          >
            Account actions
          </Button>
          <Menu
            anchorEl={menuAnchor}
            open={menuAnchor !== null}
            onClose={() => setMenuAnchor(null)}
          >
            <MenuItem onClick={openSessions}>Inspect sessions</MenuItem>
            <MenuItem onClick={openAvailability}>Availability</MenuItem>
            {selection !== null && canDeactivate(selection) && (
              <MenuItem onClick={() => { setDeactivationTarget(selection); setMenuAnchor(null); }}>
                Deactivate
              </MenuItem>
            )}
          </Menu>
          {deactivationNotice !== null && sameContext(deactivationNotice.scope, currentScope) &&
            deactivationNotice.scope.accountId === selected.accountId && (
              <Alert severity={deactivationNotice.success ? "success" : "warning"}>{deactivationNotice.message}</Alert>
            )}
        </Box>
      )}

      <Dialog open={deactivationTarget !== null} onClose={() => !deactivationPending && setDeactivationTarget(null)}>
        <DialogTitle>Deactivate account</DialogTitle>
        <DialogContent>Deactivate {deactivationTarget?.name}?</DialogContent>
        <DialogActions>
          <Button onClick={() => setDeactivationTarget(null)} disabled={deactivationPending}>Cancel</Button>
          <Button onClick={() => void confirmDeactivation()}
            disabled={deactivationPending || deactivationTarget === null || !canDeactivate(deactivationTarget)}>
            Deactivate
          </Button>
        </DialogActions>
      </Dialog>

      {activeSessionTarget !== null && (
        <Box>
          <Typography variant="h6">Sessions for {activeSessionTarget.name}</Typography>
          {sessions.isPending && <CircularProgress size={20} aria-label="Loading sessions" />}
          {sessions.error !== null && (
            <Alert severity="warning">
              {readFailureText(sessions.error)}
              {!sessionDenied && sessions.data !== undefined && " Retained sessions are stale."}
            </Alert>
          )}
          {((sessionNotice !== null && sameContext(sessionNotice.scope, currentScope) &&
            sessionNotice.scope.accountId === activeSessionTarget.accountId) || sessionNeedsRefresh) && (
              <Alert severity={sessionNeedsRefresh || sessionNotice?.success === false ? "warning" : "success"}>
                {sessionNotice !== null && sameContext(sessionNotice.scope, currentScope) &&
                  sessionNotice.scope.accountId === activeSessionTarget.accountId
                  ? sessionNotice.message : "Refresh sessions before retrying."}
                {sessionNeedsRefresh && <Button disabled={sessions.isFetching} onClick={() => {
                  const origin = activeSessionTarget;
                  void sessions.refetch().then((result) => {
                    if (result.isSuccess) {
                      setSessionRefreshScopes((scopes) => {
                        const next = new Set(scopes);
                        next.delete(sessionListScopeKey(origin));
                        return next;
                      });
                      setSessionNotice((notice) => notice !== null && sameContext(notice.scope, origin) &&
                        notice.scope.accountId === origin.accountId ? null : notice);
                    }
                  });
                }}>Refresh sessions</Button>}
              </Alert>
            )}
          {sessions.error !== null && (
            <Button onClick={() => void sessions.refetch()} disabled={sessions.isFetching}>
              Retry sessions
            </Button>
          )}
          {!sessionDenied && sessions.data !== undefined && (
            sessions.data.length === 0 ? (
              <Typography>No permitted sessions.</Typography>
            ) : (
              <List aria-label="Sessions">
                {sessions.data.map((row) => (
                  <ListItem key={row.sessionId}>
                    <ListItemText
                      primary={row.sessionId}
                      secondary={`${row.revoked ? "Revoked" : "Not revoked"} · Expires: ${row.expiresAtUtc}`}
                    />
                    <Button
                      disabled={row.revoked || row.revocationDecision !== "allowed" || sessions.error !== null || sessionNeedsRefresh ||
                        sessions.isFetching || choices.error !== null || choices.isFetching || sessionMutation === null ||
                        !!queryClient.getQueryState(sessionsKey)?.isInvalidated ||
                        binding?.session.accountId !== actorId || binding.session.sessionId !== sessionId ||
                        pendingSessions.has(JSON.stringify([actorId, sessionId, workspaceId, activeSessionTarget.accountId, row.sessionId]))}
                      onClick={() => void revokeSession(row)}
                      aria-label={`Revoke session ${row.sessionId}`}
                    >
                      Revoke
                    </Button>
                  </ListItem>
                ))}
              </List>
            )
          )}
          <Typography variant="body2">
            Session revocation requires an individual current action decision.
          </Typography>
        </Box>
      )}

      {activeAvailabilityTarget !== null && (
        <Box>
          <Typography variant="h6">
            Availability for {activeAvailabilityTarget.name}
          </Typography>
          {availability.isPending && (
            <CircularProgress size={20} aria-label="Loading availability" />
          )}
          {availability.error !== null && (
            <Alert severity="warning">
              {readFailureText(availability.error)}
              {!availabilityDenied && availability.data !== undefined && " Retained availability is stale."}
            </Alert>
          )}
          {availabilityNotice !== null && sameContext(availabilityNotice.scope, activeAvailabilityTarget) &&
            availabilityNotice.scope.accountId === activeAvailabilityTarget.accountId && <Alert severity="info">{availabilityNotice.text}</Alert>}
          {[...availabilityReview].some((key) => key.startsWith(JSON.stringify([actorId, sessionId, workspaceId, activeAvailabilityTarget.accountId]).slice(0, -1))) &&
            <Alert severity="warning" action={<Button onClick={() => {
              const account = activeAvailabilityTarget;
              void availability.refetch().then((result) => {
                if (result.isSuccess && result.data.complete && UseWorkspaceUiStore.getState().acceptedContext !== null &&
                    sameContext(account, UseWorkspaceUiStore.getState().acceptedContext!) &&
                    selectionRef.current?.accountId === account.accountId && availabilityTargetRef.current?.accountId === account.accountId) {
                  setAvailabilityReview((previous) => new Set([...previous].filter((key) => {
                    try { const parsed: unknown = JSON.parse(key); return !Array.isArray(parsed) || parsed[0] !== account.actorId ||
                      parsed[1] !== account.sessionId || parsed[2] !== account.workspaceId || parsed[3] !== account.accountId; }
                    catch { return true; }
                  })));
                  setAvailabilityNotice({ scope: account, text: "Availability refreshed. Review the retained draft before retrying." });
                }
              });
            }}>Refresh availability</Button>}>A change was stale or uncertain. Refresh and review before retrying.</Alert>}
          {availability.error !== null && (
            <Button
              onClick={() => void availability.refetch()}
              disabled={availability.isFetching}
            >
              Retry availability
            </Button>
          )}
          {!availabilityDenied && availability.data !== undefined && (
            <>
              {!availability.data.complete && <Alert severity="warning">Some availability information is unavailable.</Alert>}
              {availability.data.periods.length === 0 ? (
                <Typography>{availability.data.complete ? "No overrides. Default availability applies." : "Availability overrides are incomplete."}</Typography>
              ) : (
                <List aria-label="Availability periods">
                  {availability.data.periods.map((period) => (
                    <ListItem key={period.id}>
                      <ListItemText primary={`${period.startDate ?? "Date unavailable"} – ${period.endDate ?? "Date unavailable"}: ${period.availabilityPercentage === undefined ? "Percentage unavailable" : `${period.availabilityPercentage}%`}`}
                        secondary={period.revision === undefined ? "Revision unavailable" : `Revision: ${period.revision}`} />
                      {availabilityPending.has(availabilityKeyFor(activeAvailabilityTarget.accountId, period.id)) && <Typography variant="caption">Pending</Typography>}
                      <Button disabled={period.revision === undefined || period.startDate === undefined || period.endDate === undefined ||
                        period.availabilityPercentage === undefined || !canSaveAvailability(activeAvailabilityTarget, { id: period.id, revision: period.revision })}
                        onClick={() => editAvailability(period)}>Edit</Button>
                      <Button disabled={period.revision === undefined || period.startDate === undefined || period.endDate === undefined ||
                        period.availabilityPercentage === undefined || availabilityPending.has(availabilityKeyFor(activeAvailabilityTarget.accountId, period.id)) ||
                        availabilityReview.has(availabilityKeyFor(activeAvailabilityTarget.accountId, period.id)) ||
                        !availabilityAllowed(activeAvailabilityTarget, "capacity_availability_delete", period.id, period.revision, [null])}
                        onClick={() => void deleteAvailability(period)}>Delete</Button>
                    </ListItem>
                  ))}
                </List>
              )}
            </>
          )}
        </Box>
      )}

      {visibleDraft !== null && (
        <Box
          component="form"
          onSubmit={availabilityForm.handleSubmit((values) => void saveAvailability(values))}
        >
          <Stack spacing={2}>
            <Typography variant="h6">{editingAvailability === null ? "New availability" : "Edit availability"} for {visibleDraft.name}</Typography>
            {selected?.accountId !== visibleDraft.accountId && (
              <Alert severity="info">
                This draft remains bound to its original member.
              </Alert>
            )}
            {selected?.accountId === visibleDraft.accountId && selected.revision !== visibleDraft.revision && (
              <Alert severity="warning" action={<Button onClick={() => {
                const latest = { ...currentScope, ...selected };
                setDraftOrigin(latest); setAvailabilityTarget(latest);
              }}>Review current member</Button>}>The member changed. Review the retained draft against the current record.</Alert>
            )}
            {editingAvailability !== null && activeAvailabilityTarget?.accountId === visibleDraft.accountId &&
              availability.data?.periods.some((period) => period.id === editingAvailability.id && period.revision !== undefined &&
                period.revision !== editingAvailability.revision) && (
              <Alert severity="warning" action={<Button onClick={() => {
                const latest = availability.data?.periods.find((period) => period.id === editingAvailability.id);
                if (latest?.revision !== undefined) setEditingAvailability({ id: latest.id, revision: latest.revision });
              }}>Review current period</Button>}>The override changed. Review the retained values before saving.</Alert>
            )}
            {availabilityPending.has(availabilityKeyFor(visibleDraft.accountId, editingAvailability?.id)) &&
              <Alert severity="info">Availability change is pending confirmation.</Alert>}
            <TextField
              label="Start date (inclusive)"
              type="date"
              name={startField.name}
              inputRef={startField.ref}
              onBlur={startField.onBlur}
              onChange={startField.onChange}
              error={availabilityForm.formState.errors.startDate !== undefined}
              helperText={availabilityForm.formState.errors.startDate?.message}
              InputLabelProps={{ shrink: true }}
            />
            <TextField
              label="End date (inclusive)"
              type="date"
              name={endField.name}
              inputRef={endField.ref}
              onBlur={endField.onBlur}
              onChange={endField.onChange}
              error={availabilityForm.formState.errors.endDate !== undefined}
              helperText={availabilityForm.formState.errors.endDate?.message}
              InputLabelProps={{ shrink: true }}
            />
            <Box>
              <Typography id="availability-percentage-label">
                Availability: {percentage}%
              </Typography>
              <Slider
                aria-labelledby="availability-percentage-label"
                min={0}
                max={100}
                step={5}
                value={percentage}
                onChange={(_, value) => {
                  // 
                  if (typeof value !== "number") {
                    throw new TypeError("Availability requires a single percentage");
                  }
                  availabilityForm.setValue("availabilityPercentage", value, {
                    shouldDirty: true,
                    shouldValidate: true,
                  });
                }}
              />
            </Box>
            {availabilityForm.formState.errors.root?.message && (
              <Alert severity="warning">
                {availabilityForm.formState.errors.root.message}
              </Alert>
            )}
            <Stack direction="row" spacing={1}>
              <Button type="submit" disabled={!canSaveAvailability(visibleDraft, editingAvailability)}>Save</Button>
              <Button type="button" disabled={availabilityPending.has(availabilityKeyFor(visibleDraft.accountId, editingAvailability?.id))} onClick={cancelAvailability}>Cancel</Button>
            </Stack>
            <Typography variant="body2">
              Saving requires a current availability management decision.
            </Typography>
          </Stack>
        </Box>
      )}

      <Box>
        <Button onClick={() => setWorkingWeekOpen(true)}>Working week</Button>
        {workingWeekOpen && (
          <Box>
            {workingWeek.isPending && (
              <CircularProgress size={20} aria-label="Loading working week" />
            )}
            {workingWeek.error !== null && (
              <Alert severity="warning">
                {readFailureText(workingWeek.error)}
                {!workingWeekDenied && workingWeek.data !== undefined && " Retained working-week information is stale."}
              </Alert>
            )}
            {workingWeek.error !== null && (
              <Button
                onClick={() => void workingWeek.refetch()}
                disabled={workingWeek.isFetching}
              >
                Retry working week
              </Button>
            )}
            {!workingWeekDenied && workingWeek.data !== undefined && (
              workingWeek.data.standardWeekHours === undefined ? (
                <Typography>Working-week hours are unavailable.</Typography>
              ) : (
                <Typography>
                  Standard week: {workingWeek.data.standardWeekHours} hours
                  {workingWeek.data.workspaceRevision !== undefined && ` · Revision: ${workingWeek.data.workspaceRevision}`}
                </Typography>
              )
            )}
            {workingWeekNotice !== null && sameContext(workingWeekNotice.scope, currentScope) && <Alert severity="info">{workingWeekNotice.text}</Alert>}
            {workingWeekPending && <Alert severity="info">Working-week change is pending confirmation.</Alert>}
            {workingWeekReview === weekScopeKey && <Alert severity="warning" action={<Button onClick={() => {
              const captured = currentScope;
              void workingWeek.refetch().then((result) => {
                const current = UseWorkspaceUiStore.getState().acceptedContext;
                if (result.isSuccess && current !== null && sameContext(captured, current)) {
                  setWorkingWeekReview(null);
                  setWorkingWeekNotice({ scope: captured, text: "Working week refreshed. Review the retained draft before retrying." });
                }
              });
            }}>Refresh</Button>}>The working-week outcome is stale or uncertain. Refresh and review before retrying.</Alert>}
            {workingWeekDraft === null || !sameContext(workingWeekDraft.scope, currentScope) ? (
              <Button disabled={workingWeekDraft !== null || !weekAllowed() || workingWeekPending || workingWeekReview === weekScopeKey} onClick={() => {
                const data = currentWeek();
                if (data?.standardWeekHours !== undefined && data.workspaceRevision !== undefined)
                  setWorkingWeekDraft({ scope: currentScope, hours: String(data.standardWeekHours), revision: data.workspaceRevision });
              }}>Edit working week</Button>
            ) : (
              <Stack spacing={1}>
                {workingWeek.data?.workspaceRevision !== undefined && workingWeek.data.workspaceRevision !== workingWeekDraft.revision &&
                  <Alert severity="warning" action={<Button disabled={!weekAllowed()} onClick={() => {
                    const data = currentWeek();
                    if (data?.workspaceRevision !== undefined) setWorkingWeekDraft({ ...workingWeekDraft, revision: data.workspaceRevision });
                  }}>Review current revision</Button>}>The working week changed. Review the retained value before saving.</Alert>}
                <TextField label="Standard week hours" type="number" value={workingWeekDraft.hours}
                  onChange={(event) => setWorkingWeekDraft({ ...workingWeekDraft, hours: event.target.value })}
                  inputProps={{ min: 0, step: "any" }} />
                <Stack direction="row" spacing={1}>
                  <Button onClick={saveWorkingWeek} disabled={!weekAllowed() || workingWeekPending || workingWeekReview === weekScopeKey ||
                    workingWeekDraft.revision !== workingWeek.data?.workspaceRevision || workingWeekDraft.hours.trim() === "" ||
                    !Number.isFinite(Number(workingWeekDraft.hours)) || Number(workingWeekDraft.hours) < 0}>Save working week</Button>
                  <Button disabled={workingWeekPending} onClick={() => setWorkingWeekDraft(null)}>Cancel</Button>
                </Stack>
              </Stack>
            )}
          </Box>
        )}
      </Box>
    </Stack>
  );
}

// 
// 
