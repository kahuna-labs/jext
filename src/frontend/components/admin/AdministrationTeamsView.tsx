import { useMemo, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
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
import type { UseQueryResult } from "@tanstack/react-query";

import {
  AdministrationDiscoveryInterface,
  type AdministrationChoicesProjection,
  type BoundaryOutcome,
} from "../../api/AdministrationDiscoveryInterface";
import { CapacityInterface } from "../../api/CapacityInterface";
import type { ShareReadDto } from "../../api/CapacityInterface";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection, ScopedControlAccessBrowserProjection } from "../../models/browserProjections";
import type { AdministrationChangeIntent } from "../../api/AccountAdministrationInterface";
import { AccountAdministrationChangeMutation } from "../../mutations/AccountAdministrationChangeMutation";
import { CapacityChangeError, CapacityChangeMutation } from "../../mutations/CapacityChangeMutation";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";

type Context = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

type ShareDraft = Readonly<{
  validFrom: string;
  validTo: string;
  percentage: string;
}>;

type ShareScope = Parameters<CapacityInterface["readShares"]>[0];

const shareGuard = new RemoteCallCoordinationGuard();
class PendingChoicesError extends Error {}
class PendingSharesError extends Error {}

function currentContext(context: Context): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return current !== null && current.actorId === context.actorId && current.sessionId === context.sessionId && current.workspaceId === context.workspaceId;
}

function allows(controls: readonly ScopedControlAccessBrowserProjection[] | undefined, context: Context,
  action: string, target: string, revision: number | null, field: string | null = null, relationship: string | null = null): boolean {
  return controls?.some((control) => control.actorId === context.actorId && control.workspaceId === context.workspaceId &&
    control.resourceId === target && control.resourceRevision === revision && control.action === action &&
    control.field === field && control.relationship === relationship && control.decision === "allowed") === true;
}

async function readShares(
  capacity: CapacityInterface,
  context: Context,
  scope: ShareScope,
): Promise<ShareReadDto> {
  const release = shareGuard.tryBeginAutomatic(
    JSON.stringify([context.actorId, context.sessionId, context.workspaceId]),
    JSON.stringify(["shares", scope.teamId, scope.projectId, scope.interval]),
  );

  if (release === null) {
    throw new PendingSharesError("An equivalent share read is already pending.");
  }

  try {
    const result = await capacity.readShares(scope);
    if (result.classification !== "confirmed") throw result.error;
    return result.value;
  } finally {
    release();
  }
}

function isCalendarDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return false;
  }

  const date = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

// Compare the submitted decimal values exactly, as the server does.
function totalsOneHundred(values: readonly number[]): boolean {
  const parts = values.map((value) => {
    if (!Number.isFinite(value) || value < 0 || value > 100) return null;
    const match = /^(\d+)(?:\.(\d+))?(?:e([+-]?\d+))?$/i.exec(String(value));
    if (match === null) return null;
    return { digits: BigInt(match[1] + (match[2] ?? "")), scale: (match[2]?.length ?? 0) - Number(match[3] ?? 0) };
  });
  if (parts.some((part) => part === null)) return false;
  const valid = parts as { digits: bigint; scale: number }[];
  const scale = Math.max(0, ...valid.map((part) => part.scale));
  return valid.reduce((sum, part) => sum + part.digits * 10n ** BigInt(scale - part.scale), 0n) === 100n * 10n ** BigInt(scale);
}

function nextDate(value: string): string | null {
  if (value === "9999-12-31") return null;
  const date = new Date(`${value}T00:00:00.000Z`);
  date.setUTCDate(date.getUTCDate() + 1);
  return date.toISOString().slice(0, 10);
}

function shareBasis(data: ShareReadDto, startDate: string, endDate: string | null): Map<string, number | null> | null {
  if (!data.snapshotComplete || data.associations.length === 0) return null;
  const ids = data.associations.map((entry) => entry.projectId);
  if (new Set(ids).size !== ids.length || data.shares.some((share) => !ids.includes(share.projectId))) return null;
  const values = new Map<string, number | null>();
  for (const id of ids) {
    const rows = data.shares.filter((share) => share.projectId === id).sort((a, b) => a.validFrom.localeCompare(b.validFrom));
    if (rows.length === 0) { values.set(id, null); continue; }
    for (let i = 1; i < rows.length; i++) {
      const previous = rows[i - 1]!;
      if (previous.validTo === null || previous.validTo >= rows[i]!.validFrom) return null;
    }
    let percentage: number | null = rows[0]!.percentage;
    let cursor: string | null = startDate;
    for (const row of rows) {
      if (percentage !== row.percentage) percentage = null;
      if (cursor === null) break;
      if (row.validFrom > cursor || (row.validTo !== null && row.validTo < cursor)) {
        percentage = null;
        break;
      }
      if (row.validTo === null || (endDate !== null && row.validTo >= endDate)) { cursor = null; break; }
      cursor = nextDate(row.validTo);
    }
    values.set(id, cursor === null ? percentage : null);
  }
  const fixed = [...values.values()];
  return !data.complete || fixed.some((value) => value === null) || totalsOneHundred(fixed as number[]) ? values : null;
}

function failureMessage(
  outcome: Exclude<
    BoundaryOutcome<AdministrationChoicesProjection>,
    { kind: "confirmed" }
  >,
): string {
  switch (outcome.kind) {
    case "denied":
      return "Administration choices were denied.";
    case "unavailable":
      return "Administration choices are unavailable.";
    case "stale":
      return "Administration choices are stale.";
    case "rejected":
      return `Administration choices were rejected: ${outcome.reason}.`;
    case "http-failure":
      return `Administration choices failed with HTTP ${outcome.status}.`;
    case "transport-failure":
      return "Administration choices could not be retrieved.";
    case "uncertain":
      return "The administration choices outcome is uncertain.";
  }
}

function ShareReadFeedback({
  result,
}: {
  result: UseQueryResult<ShareReadDto, Error>;
}) {
  if (result.isFetching) {
    return (
      <Stack direction="row" spacing={1} alignItems="center">
        <CircularProgress size={18} />
        <Typography>Loading shares</Typography>
      </Stack>
    );
  }

  if (result.isError) {
    return (
      <Stack spacing={1}>
        <Alert severity="error">{result.error.message}</Alert>
        <Box>
          <Button onClick={() => void result.refetch()}>Retry shares</Button>
        </Box>
      </Stack>
    );
  }

  if (result.isSuccess) {
    return <Alert severity={result.data.complete ? "info" : "warning"}>
      {result.data.complete ? "Share evidence is complete for this read." : "Share evidence is incomplete or unavailable."}
    </Alert>;
  }

  return null;
}

function TeamsScreen({ context }: { context: Context }) {
  const discovery = useMemo(() => new AdministrationDiscoveryInterface(), []);
  const capacity = useMemo(() => new CapacityInterface(), []);
  const queryClient = useQueryClient();
  const mutation = useMemo(() => new AccountAdministrationChangeMutation(undefined, queryClient), [queryClient]);
  const shareMutation = useMemo(() => new CapacityChangeMutation(capacity, queryClient), [capacity, queryClient]);
  const [teamId, setTeamId] = useState("");
  const [projectId, setProjectId] = useState("");
  const [accountId, setAccountId] = useState("");
  const [newTeamName, setNewTeamName] = useState("");
  const [teamNames, setTeamNames] = useState<Record<string, { name: string; revision: number }>>({});
  const [shareDrafts, setShareDrafts] = useState<Record<string, ShareDraft>>({});
  const [sharePercentages, setSharePercentages] = useState<Record<string, Record<string, string>>>({});
  const sharePendingRef = useRef(new Set<string>());
  const [sharePending, setSharePending] = useState<ReadonlySet<string>>(new Set());
  const [shareReview, setShareReview] = useState<Record<string, { kind: "stale" | "uncertain"; projectId: string; startDate: string; endDate: string | null }>>({});
  const [shareNotice, setShareNotice] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const pendingRef = useRef(new Set<string>());
  const [pending, setPending] = useState<ReadonlySet<string>>(new Set());
  const [uncertain, setUncertain] = useState<ReadonlySet<string>>(new Set());
  const [conflicts, setConflicts] = useState<ReadonlySet<string>>(new Set());
  const teamIdRef = useRef(teamId);
  teamIdRef.current = teamId;
  const projectIdRef = useRef(projectId);
  projectIdRef.current = projectId;
  const shareDraftsRef = useRef(shareDrafts);
  shareDraftsRef.current = shareDrafts;
  const sharePercentagesRef = useRef(sharePercentages);
  sharePercentagesRef.current = sharePercentages;

  const choicesKey = [
      "administration-teams-view",
      "choices",
      context.actorId,
      context.sessionId,
      context.workspaceId,
    ] as const;
  const choicesQuery = useQuery({
    queryKey: choicesKey,
    queryFn: async () => {
      const outcome = await discovery.choices({
        actorId: context.actorId,
        workspaceId: context.workspaceId,
      });
      if (outcome.kind === "rejected" && outcome.reason === "already-pending") {
        throw new PendingChoicesError("Another administration choices read is still pending.");
      }
      return outcome;
    },
    retry: (count, error) => error instanceof PendingChoicesError && count < 5,
    retryDelay: 500,
  });

  const choicesOutcome = choicesQuery.data;
  const directory =
    choicesOutcome?.kind === "confirmed" &&
    choicesOutcome.value.scope.actorId === context.actorId &&
    choicesOutcome.value.scope.workspaceId === context.workspaceId &&
    choicesOutcome.value.scope.resourceType === undefined &&
    choicesOutcome.value.scope.resourceId === undefined &&
    choicesOutcome.value.scope.productId === undefined
      ? choicesOutcome.value
      : undefined;

  const selectedTeam = directory?.teams?.find((team) => team.id === teamId);
  const teamChoicesKey = ["administration-teams-view", "team-members", context.actorId,
    context.sessionId, context.workspaceId, selectedTeam?.id] as const;
  const teamChoicesQuery = useQuery({
    queryKey: teamChoicesKey,
    enabled: selectedTeam !== undefined,
    queryFn: async () => {
      if (selectedTeam === undefined) throw new Error("A Team must be selected for the membership read.");
      const outcome = await discovery.choices({ actorId: context.actorId, workspaceId: context.workspaceId,
        resourceType: "team", resourceId: selectedTeam.id });
      if (outcome.kind === "rejected" && outcome.reason === "already-pending")
        throw new PendingChoicesError("Another Team choices read is still pending.");
      return outcome;
    },
    retry: (count, error) => error instanceof PendingChoicesError && count < 5,
    retryDelay: 500,
  });
  const teamChoicesOutcome = teamChoicesQuery.data;
  const teamDirectory = selectedTeam !== undefined && teamChoicesOutcome?.kind === "confirmed" &&
    teamChoicesOutcome.value.scope.actorId === context.actorId &&
    teamChoicesOutcome.value.scope.workspaceId === context.workspaceId &&
    teamChoicesOutcome.value.scope.resourceType === "team" &&
    teamChoicesOutcome.value.scope.resourceId === selectedTeam.id &&
    teamChoicesOutcome.value.scope.productId === undefined &&
    teamChoicesOutcome.value.teams?.some((team) => team.id === selectedTeam.id && team.revision === selectedTeam.revision) &&
    teamChoicesOutcome.value.teamMemberships?.every((membership) => membership.teamId === selectedTeam.id)
      ? teamChoicesOutcome.value : undefined;
  const associatedProjects =
    selectedTeam !== undefined && directory?.projects !== undefined
      ? directory.projects.filter((project) => project.teamId === selectedTeam.id)
      : undefined;
  const selectedProject = associatedProjects?.find(
    (project) => project.id === projectId,
  );
  const members =
    teamDirectory?.teamMemberships;
  const candidates = directory?.accounts?.filter((account) =>
    directory.workspaceMemberships?.some((entry) => entry.accountId === account.accountId) &&
    !members?.some((entry) => entry.accountId === account.accountId));

  function currentDirectory(): boolean {
    const state = queryClient.getQueryState<BoundaryOutcome<AdministrationChoicesProjection>>(choicesKey);
    return currentContext(context) && state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated &&
      state.data === choicesOutcome && state.data?.kind === "confirmed" && directory !== undefined;
  }
  function currentMembership(): boolean {
    const state = queryClient.getQueryState<BoundaryOutcome<AdministrationChoicesProjection>>(teamChoicesKey);
    return currentDirectory() && state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated &&
      state.data === teamChoicesOutcome && teamDirectory !== undefined && members !== undefined;
  }
  const controls = directory?.teamControls;
  const creationAllowed = () => currentDirectory() &&
    allows(controls?.create === undefined ? [] : [controls.create], context, "team_create", context.workspaceId, null) &&
    allows(controls?.createName === undefined ? [] : [controls.createName], context, "team_create", context.workspaceId, null, "name");
  const teamAllowed = (action: "team_edit" | "team_member_add" | "team_member_remove", team: NonNullable<typeof selectedTeam>) => {
    if (!currentDirectory() || !directory?.teams?.some((entry) => entry.id === team.id && entry.revision === team.revision)) return false;
    const decisions = action === "team_edit" ? controls?.edit : action === "team_member_add" ? controls?.addMember : controls?.removeMember;
    return allows(decisions, context, action, team.id, team.revision) &&
      (action === "team_edit" ? allows(decisions, context, action, team.id, team.revision, "name") :
        allows(decisions, context, action, team.id, team.revision, null, "member"));
  };
  const blocked = (target: string) => pending.has(target) || uncertain.has(target) || conflicts.has(target);

  async function submit(intent: AdministrationChangeIntent, target: string): Promise<boolean> {
    if (!currentDirectory() || pendingRef.current.has(target) || uncertain.has(target) || conflicts.has(target)) return false;
    pendingRef.current.add(target); setPending(new Set(pendingRef.current)); setNotice(null);
    const origin = { ...context, originKey: target, intent };
    try {
      const outcome = await mutation.submit(origin);
      if (!currentContext(context)) return false;
      if (outcome.kind !== "confirmed") {
        if (outcome.kind === "uncertain") setUncertain((previous) => new Set(previous).add(target));
        if (outcome.kind === "stale") setConflicts((previous) => new Set(previous).add(target));
        setNotice(outcome.kind === "uncertain" ? "The outcome is uncertain. Refresh and review the retained selection before retrying." :
          outcome.kind === "stale" ? "The Team or account changed. Refresh and review the retained draft." :
          `The change was ${outcome.kind}. The draft and selection are retained.`);
        return false;
      }
      try { await mutation.reconcile(origin, outcome); setNotice("Change confirmed."); }
      catch { setNotice("Change confirmed, but the refresh failed. Refresh the choices before continuing."); }
      return true;
    } catch {
      if (currentContext(context)) setNotice("The change could not be submitted for this session. Your draft is retained.");
      return false;
    } finally { pendingRef.current.delete(target); setPending(new Set(pendingRef.current)); }
  }

  function refreshUncertain(target: string): void {
    const team = selectedTeam;
    void (async () => {
      // A live cue can replace an in-flight read or change the Team between
      // the directory and membership reads. Review matching fresh snapshots.
      for (let attempt = 0; attempt < 2; attempt++) {
        const directoryWasFetching = queryClient.getQueryState(choicesKey)?.fetchStatus === "fetching";
        let result = await choicesQuery.refetch({ cancelRefetch: false });
        if (directoryWasFetching || result.fetchStatus === "fetching") result = await choicesQuery.refetch({ cancelRefetch: false });
        let membershipResult: Awaited<ReturnType<typeof teamChoicesQuery.refetch>> | null = null;
        if (team !== undefined && target === `team:${team.id}` && teamIdRef.current === team.id) {
          const teamWasFetching = queryClient.getQueryState(teamChoicesKey)?.fetchStatus === "fetching";
          membershipResult = await teamChoicesQuery.refetch({ cancelRefetch: false });
          if (teamWasFetching || membershipResult.fetchStatus === "fetching") membershipResult = await teamChoicesQuery.refetch({ cancelRefetch: false });
        }
        const directoryResult = result.data?.kind === "confirmed" ? result.data.value : undefined;
        const selectedResult = membershipResult?.data?.kind === "confirmed" ? membershipResult.data.value : undefined;
        const directoryState = queryClient.getQueryState<BoundaryOutcome<AdministrationChoicesProjection>>(choicesKey);
        const membershipState = queryClient.getQueryState<BoundaryOutcome<AdministrationChoicesProjection>>(teamChoicesKey);
        const teamReviewed = target === "team:create" || (membershipResult !== null && team !== undefined && teamIdRef.current === team.id &&
          membershipResult.isSuccess && membershipResult.fetchStatus === "idle" && selectedResult?.scope.actorId === context.actorId &&
          membershipState?.fetchStatus === "idle" && !membershipState.isInvalidated && membershipState.data === membershipResult.data &&
          selectedResult.scope.workspaceId === context.workspaceId && selectedResult.scope.resourceType === "team" &&
          selectedResult.scope.resourceId === team.id && selectedResult.scope.productId === undefined &&
          selectedResult.teamMemberships?.every((membership) => membership.teamId === team.id) &&
          selectedResult.teams?.some((entry) => entry.id === team.id &&
            directoryResult?.teams?.some((current) => current.id === entry.id && current.revision === entry.revision)));
        if (!currentContext(context) || (target !== "team:create" && team !== undefined && teamIdRef.current !== team.id)) return;
        if (result.isSuccess && result.fetchStatus === "idle" && directoryState?.fetchStatus === "idle" &&
            !directoryState.isInvalidated && directoryState.data === result.data && directoryResult?.scope.actorId === context.actorId &&
            directoryResult.scope.workspaceId === context.workspaceId && directoryResult.scope.resourceType === undefined &&
            directoryResult.scope.resourceId === undefined && directoryResult.scope.productId === undefined && teamReviewed) {
          setUncertain((previous) => { const next = new Set(previous); next.delete(target); return next; });
          setConflicts((previous) => { const next = new Set(previous); next.delete(target); return next; });
          setNotice("Choices refreshed. Review the current Team and membership before retrying.");
          return;
        }
      }
      if (currentContext(context)) setNotice("Choices could not be refreshed. Retry before submitting the retained selection.");
    })().catch(() => {
      if (currentContext(context)) setNotice("Choices could not be refreshed. Retry before submitting the retained selection.");
    });
  }

  function createTeam(): void {
    const name = newTeamName, target = "team:create";
    if (!creationAllowed() || !name.trim() || blocked(target)) return;
    void submit({ operation: "team_create", name }, target).then((confirmed) => {
      if (confirmed && currentContext(context)) setNewTeamName((current) => current === name ? "" : current);
    });
  }
  function editTeam(): void {
    const team = selectedTeam;
    if (team === undefined || !teamAllowed("team_edit", team) || blocked(`team:${team.id}`) ||
        (teamNames[team.id] !== undefined && teamNames[team.id].revision !== team.revision)) return;
    const name = teamNames[team.id]?.name ?? team.name;
    if (!name.trim() || name === team.name) return;
    void submit({ operation: "team_edit", teamId: team.id, revision: team.revision, name }, `team:${team.id}`).then((confirmed) => {
      if (confirmed && currentContext(context)) setTeamNames((previous) => {
        if (previous[team.id]?.name !== name || previous[team.id]?.revision !== team.revision) return previous;
        const next = { ...previous }; delete next[team.id]; return next;
      });
    });
  }
  function addMember(): void {
    const team = selectedTeam;
    const account = directory?.accounts?.find((entry) => entry.accountId === accountId);
    if (team === undefined || account === undefined || members === undefined || !currentMembership() || !teamAllowed("team_member_add", team) ||
        blocked(`team:${team.id}`) || members.some((entry) => entry.accountId === account.accountId) ||
        !directory?.workspaceMemberships?.some((entry) => entry.accountId === account.accountId)) return;
    void submit({ operation: "team_member_add", teamId: team.id, accountId: account.accountId,
      revision: team.revision, candidateRevision: account.revision }, `team:${team.id}`).then((confirmed) => {
      if (confirmed && currentContext(context) && teamIdRef.current === team.id)
        setAccountId((current) => current === account.accountId ? "" : current);
    });
  }
  function removeMember(accountId: string): void {
    const team = selectedTeam;
    if (team === undefined || members === undefined || !currentMembership() || !members.some((entry) => entry.accountId === accountId) ||
        !teamAllowed("team_member_remove", team) || blocked(`team:${team.id}`)) return;
    void submit({ operation: "team_member_remove", teamId: team.id, accountId, revision: team.revision }, `team:${team.id}`);
  }

  const draftKey =
    selectedTeam !== undefined && selectedProject !== undefined
      ? JSON.stringify([selectedTeam.id, selectedProject.id])
      : null;
  const draft =
    draftKey !== null && shareDrafts[draftKey] !== undefined
      ? shareDrafts[draftKey]
      : { validFrom: "", validTo: "", percentage: "" };

  const noInterval = draft.validFrom === "" && draft.validTo === "";
  const closedInterval =
    isCalendarDate(draft.validFrom) &&
    isCalendarDate(draft.validTo) &&
    draft.validFrom <= draft.validTo;
  const openInterval = isCalendarDate(draft.validFrom) && draft.validTo === "";
  const interval = closedInterval || openInterval
    ? { startDate: draft.validFrom, endDate: closedInterval ? draft.validTo : null }
    : undefined;

  const teamShares = useQuery({
    queryKey: [
      "administration-teams-view",
      "team-shares",
      context.actorId,
      context.sessionId,
      context.workspaceId,
      selectedTeam?.id,
    ],
    enabled: selectedTeam !== undefined,
    queryFn: () => {
      if (selectedTeam === undefined) {
        throw new Error("A Team must be selected for the share read.");
      }
      return readShares(capacity, context, {
        actorId: context.actorId,
        workspaceId: context.workspaceId,
        teamId: selectedTeam.id,
      });
    },
    retry: (count, error) => error instanceof PendingSharesError && count < 5,
    retryDelay: 500,
  });

  const projectSharesKey = [
      "administration-teams-view",
      "project-shares",
      context.actorId,
      context.sessionId,
      context.workspaceId,
      selectedTeam?.id,
      selectedProject?.id,
      draft.validFrom,
      draft.validTo,
    ] as const;
  const projectShares = useQuery({
    queryKey: projectSharesKey,
    enabled:
      selectedTeam !== undefined &&
      selectedProject !== undefined &&
      (noInterval || closedInterval || openInterval),
    queryFn: () => {
      if (selectedTeam === undefined || selectedProject === undefined) {
        throw new Error("A Team and associated Project must be selected.");
      }
      return readShares(capacity, context, {
        actorId: context.actorId,
        workspaceId: context.workspaceId,
        teamId: selectedTeam.id,
        projectId: selectedProject.id,
        ...(interval !== undefined ? { interval } : {}),
      });
    },
    retry: (count, error) => error instanceof PendingSharesError && count < 5,
    retryDelay: 500,
  });

  // 
  function team(event: SelectChangeEvent<string>): void {
    const nextId = event.target.value;
    if (
      nextId !== "" &&
      !directory?.teams?.some((candidate) => candidate.id === nextId)
    ) {
      return;
    }
    setTeamId(nextId);
    setProjectId("");
    setAccountId("");
  }

  // 
  function shareProject(event: SelectChangeEvent<string>): void {
    const nextId = event.target.value;
    if (
      nextId !== "" &&
      !associatedProjects?.some((project) => project.id === nextId)
    ) {
      return;
    }
    setProjectId(nextId);
  }

  function updateShareDraft(field: keyof ShareDraft, value: string): void {
    if (draftKey === null) {
      return;
    }
    setShareDrafts((previous) => ({
      ...previous,
      [draftKey]: { ...draft, [field]: value },
    }));
  }

  const percentage =
    draft.percentage === "" ? null : Number(draft.percentage);
  const percentageInvalid =
    percentage !== null &&
    (!Number.isFinite(percentage) || percentage < 0 || percentage > 100);

  const shareSetKey = selectedTeam === undefined || selectedProject === undefined || interval === undefined ? null :
    JSON.stringify([selectedTeam.id, selectedProject.id, interval.startDate, interval.endDate]);
  const shareData = projectShares.data;
  const effective = shareData !== undefined && interval !== undefined ? shareBasis(shareData, interval.startDate, interval.endDate) : null;
  const extraPercentages = shareSetKey === null ? {} : sharePercentages[shareSetKey] ?? {};

  function proposedShareSet() {
    if (selectedTeam === undefined || selectedProject === undefined || interval === undefined || draftKey === null ||
        shareSetKey === null || shareData === undefined || effective === null || associatedProjects === undefined ||
        !currentDirectory() || sharePendingRef.current.has(selectedTeam.id) || shareReview[selectedTeam.id] !== undefined ||
        teamIdRef.current !== selectedTeam.id || projectIdRef.current !== selectedProject.id ||
        JSON.stringify(shareDraftsRef.current[draftKey] ?? { validFrom: "", validTo: "", percentage: "" }) !== JSON.stringify(draft) ||
        JSON.stringify(sharePercentagesRef.current[shareSetKey] ?? {}) !== JSON.stringify(extraPercentages)) return null;
    const state = queryClient.getQueryState<ShareReadDto>(projectSharesKey);
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data !== shareData ||
        shareData.actorId !== context.actorId || shareData.workspaceId !== context.workspaceId || shareData.teamId !== selectedTeam.id ||
        shareData.projectId !== selectedProject.id || shareData.interval?.startDate !== interval.startDate ||
        shareData.interval.endDate !== interval.endDate || shareData.teamRevision !== selectedTeam.revision ||
        ![null, "percentage", "validFrom", "validTo"].every((field) =>
          allows(shareData.controls, context, "capacity_share_update", selectedTeam.id, selectedTeam.revision, field))) return null;
    const associationIds = shareData.associations.map((entry) => entry.projectId);
    if (associationIds.length !== associatedProjects.length ||
        associatedProjects.some((entry) => !associationIds.includes(entry.id)) || !associationIds.includes(selectedProject.id)) return null;
    const shares = associationIds.map((id) => {
      const existing = effective.get(id);
      const raw = id === selectedProject.id ? draft.percentage : extraPercentages[id] ?? (existing == null ? "" : String(existing));
      return { projectId: id, percentage: raw.trim() === "" ? NaN : Number(raw) };
    });
    if (!totalsOneHundred(shares.map((entry) => entry.percentage))) return null;
    const expectedRevisions = shareData.shares.map((row) => ({ projectId: row.projectId, validFrom: row.validFrom, revision: row.revision }));
    if (new Set(expectedRevisions.map((row) => JSON.stringify([row.projectId, row.validFrom]))).size !== expectedRevisions.length) return null;
    return { team: selectedTeam, project: selectedProject, interval, shares, expectedRevisions };
  }

  function saveShares(): void {
    const selected = proposedShareSet();
    if (selected === null) return;
    const { team, project, interval: capturedInterval, shares, expectedRevisions } = selected;
    const capturedDraft = draftKey === null ? null : JSON.stringify(shareDraftsRef.current[draftKey]);
    const capturedPercentages = shareSetKey === null ? null : JSON.stringify(sharePercentagesRef.current[shareSetKey] ?? {});
    sharePendingRef.current.add(team.id); setSharePending(new Set(sharePendingRef.current)); setShareNotice(null);
    void shareMutation.submit({ ...context, teamId: team.id, projectId: project.id, startDate: capturedInterval.startDate,
      endDate: capturedInterval.endDate, shares, expectedRevisions }).then(() => {
      if (currentContext(context) && teamIdRef.current === team.id && projectIdRef.current === project.id) {
        const unchanged = draftKey !== null && JSON.stringify(shareDraftsRef.current[draftKey]) === capturedDraft &&
          shareSetKey !== null && JSON.stringify(sharePercentagesRef.current[shareSetKey] ?? {}) === capturedPercentages;
        setShareNotice(unchanged ? "Share set confirmed." : "The submitted share set was confirmed; newer draft values are retained.");
      }
    }).catch((error: unknown) => {
      if (error instanceof CapacityChangeError && (error.classification === "stale" || error.classification === "uncertain"))
        setShareReview((previous) => ({ ...previous, [team.id]: { kind: error.classification as "stale" | "uncertain",
          projectId: project.id, startDate: capturedInterval.startDate, endDate: capturedInterval.endDate } }));
      if (currentContext(context) && teamIdRef.current === team.id && projectIdRef.current === project.id)
        setShareNotice(error instanceof CapacityChangeError && error.classification === "uncertain"
          ? "The share outcome is uncertain. Your draft is retained; refresh and review the set before retrying."
          : "The share set was not confirmed. Your draft is retained.");
    }).finally(() => { sharePendingRef.current.delete(team.id); setSharePending(new Set(sharePendingRef.current)); });
  }

  function refreshShareEvidence(teamId: string): void {
    const review = shareReview[teamId];
    if (review === undefined || selectedProject?.id !== review.projectId || interval?.startDate !== review.startDate ||
        interval.endDate !== review.endDate) {
      setShareNotice("Return to the original Project and interval to review the unconfirmed share change.");
      return;
    }
    const capturedProject = projectIdRef.current;
    const capturedDraft = draftKey === null ? null : JSON.stringify(shareDraftsRef.current[draftKey]);
    void Promise.all([choicesQuery.refetch(), projectShares.refetch()]).then(([choicesResult, sharesResult]) => {
      if (currentContext(context) && teamIdRef.current === teamId && projectIdRef.current === capturedProject &&
          (draftKey === null ? capturedDraft === null : JSON.stringify(shareDraftsRef.current[draftKey]) === capturedDraft) && choicesResult.isSuccess &&
          choicesResult.data?.kind === "confirmed" && sharesResult.isSuccess && sharesResult.data.snapshotComplete) {
        setShareReview((previous) => { const next = { ...previous }; delete next[teamId]; return next; });
        setShareNotice("Share evidence refreshed. Review the retained values before retrying.");
      } else if (currentContext(context) && teamIdRef.current === teamId && projectIdRef.current === capturedProject) {
        setShareNotice("Share evidence could not be refreshed. Retry before submitting the retained draft.");
      }
    });
  }

  return (
    <Stack spacing={2} sx={{ minWidth: 0, p: 2 }}>
      <Typography variant="h5">Teams</Typography>
      {notice !== null && <Alert severity="info" action={<Button color="inherit" onClick={() => void choicesQuery.refetch()}>Refresh choices</Button>}>{notice}</Alert>}
      {pending.has("team:create") && <Alert severity="info">Team creation is pending confirmation.</Alert>}
      {selectedTeam !== undefined && pending.has(`team:${selectedTeam.id}`) && <Alert severity="info">The Team change is pending confirmation.</Alert>}
      {uncertain.has("team:create") && <Alert severity="warning" action={<Button color="inherit" onClick={() => refreshUncertain("team:create")}>Refresh choices</Button>}>
        The Team creation outcome is uncertain. Review the current choices before retrying.
      </Alert>}
      {conflicts.has("team:create") && <Alert severity="warning" action={<Button color="inherit" onClick={() => refreshUncertain("team:create")}>Refresh choices</Button>}>
        The creation choices changed. Refresh and review the retained name.
      </Alert>}
      {selectedTeam !== undefined && uncertain.has(`team:${selectedTeam.id}`) && <Alert severity="warning"
        action={<Button color="inherit" onClick={() => refreshUncertain(`team:${selectedTeam.id}`)}>Refresh choices</Button>}>
        The Team change outcome is uncertain. Review the current Team before retrying.
      </Alert>}
      {selectedTeam !== undefined && conflicts.has(`team:${selectedTeam.id}`) && <Alert severity="warning"
        action={<Button color="inherit" onClick={() => refreshUncertain(`team:${selectedTeam.id}`)}>Refresh choices</Button>}>
        The Team or account changed. Refresh and review the retained draft and selection.
      </Alert>}

      {choicesQuery.isFetching && (
        <Stack direction="row" spacing={1} alignItems="center">
          <CircularProgress size={18} />
          <Typography>Loading administration choices</Typography>
        </Stack>
      )}
      {choicesQuery.isError && (
        <Stack spacing={1}>
          <Alert severity="error">
            Administration choices could not be retrieved: {choicesQuery.error.message}
          </Alert>
          {directory !== undefined && (
            <Alert severity="warning">Previously loaded choices are stale.</Alert>
          )}
          <Box>
            <Button onClick={() => void choicesQuery.refetch()}>
              Retry choices
            </Button>
          </Box>
        </Stack>
      )}
      {choicesOutcome !== undefined && choicesOutcome.kind !== "confirmed" && (
        <Alert severity="warning">{failureMessage(choicesOutcome)}</Alert>
      )}
      {choicesOutcome?.kind === "confirmed" && directory === undefined && (
        <Alert severity="error">
          The choices response does not match the current workspace.
        </Alert>
      )}

      {directory !== undefined && (
        <>
          {directory.teams === undefined ? (
            <Alert severity="warning">Team choices are unavailable.</Alert>
          ) : (
            <>
              {directory.teams.length === 0 && (
                <Typography>No Teams were returned.</Typography>
              )}
              <FormControl fullWidth>
                <InputLabel id="administration-team-label">Team</InputLabel>
                <Select
                  labelId="administration-team-label"
                  label="Team"
                  value={selectedTeam?.id ?? ""}
                  onChange={team}
                >
                  <MenuItem value="">Select a Team</MenuItem>
                  {directory.teams.map((candidate) => (
                    <MenuItem key={candidate.id} value={candidate.id}>
                      {candidate.name}
                    </MenuItem>
                  ))}
                </Select>
              </FormControl>
            </>
          )}

          <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
            <TextField
              label="New Team name"
              value={newTeamName}
              onChange={(event) => setNewTeamName(event.target.value)}
              fullWidth
            />
            <Button disabled={!creationAllowed() || !newTeamName.trim() || blocked("team:create")} onClick={createTeam}>Create Team</Button>
          </Stack>

          {selectedTeam !== undefined && (
            <>
              <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
                <TextField
                  label="Team name"
                  value={teamNames[selectedTeam.id]?.name ?? selectedTeam.name}
                  onChange={(event) =>
                    setTeamNames((previous) => ({ ...previous, [selectedTeam.id]: {
                      name: event.target.value, revision: previous[selectedTeam.id]?.revision ?? selectedTeam.revision } }))
                  }
                  fullWidth
                />
                <Button disabled={!teamAllowed("team_edit", selectedTeam) || blocked(`team:${selectedTeam.id}`) ||
                  (teamNames[selectedTeam.id] !== undefined && teamNames[selectedTeam.id].revision !== selectedTeam.revision) ||
                  !(teamNames[selectedTeam.id]?.name ?? selectedTeam.name).trim() || (teamNames[selectedTeam.id]?.name ?? selectedTeam.name) === selectedTeam.name}
                  onClick={editTeam}>Save Team</Button>
              </Stack>
              {teamNames[selectedTeam.id] !== undefined && teamNames[selectedTeam.id].revision !== selectedTeam.revision &&
                <Alert severity="warning" action={<Button onClick={() => setTeamNames((previous) => ({
                  ...previous, [selectedTeam.id]: { name: previous[selectedTeam.id]?.name ?? selectedTeam.name, revision: selectedTeam.revision } }))}>Review current Team</Button>}>
                  The Team changed. Review the retained name against the current Team before saving.
                </Alert>}

              <Typography variant="h6">Members</Typography>
              {teamChoicesQuery.isFetching && <Typography>Loading Team membership</Typography>}
              {teamChoicesQuery.isError && <Alert severity="error" action={<Button onClick={() => void teamChoicesQuery.refetch()}>Retry membership</Button>}>
                Team membership could not be retrieved.
              </Alert>}
              {teamChoicesOutcome !== undefined && teamChoicesOutcome.kind !== "confirmed" &&
                <Alert severity="warning">{failureMessage(teamChoicesOutcome)}</Alert>}
              {members === undefined ? (
                <Alert severity="warning">Team membership is unavailable.</Alert>
              ) : members.length === 0 ? (
                <Typography>No Team members were returned.</Typography>
              ) : (
                <Stack spacing={1}>
                  {members.map((membership) => {
                    const account = directory.accounts?.find(
                      (candidate) => candidate.accountId === membership.accountId,
                    );
                    return (
                      <Stack
                        key={membership.accountId}
                        direction="row"
                        spacing={1}
                        alignItems="center"
                      >
                        <Typography sx={{ flex: 1 }}>
                          {account !== undefined ? account.name : membership.accountId}
                        </Typography>
                        <Button disabled={!currentMembership() || !teamAllowed("team_member_remove", selectedTeam) || blocked(`team:${selectedTeam.id}`)}
                          onClick={() => removeMember(membership.accountId)}>Remove member</Button>
                      </Stack>
                    );
                  })}
                </Stack>
              )}

              {directory.accounts === undefined || directory.workspaceMemberships === undefined ? (
                <Alert severity="warning">Account choices are unavailable.</Alert>
              ) : (
                <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
                  <FormControl fullWidth>
                    <InputLabel id="administration-account-label">
                      Account
                    </InputLabel>
                    <Select
                      labelId="administration-account-label"
                      label="Account"
                      value={
                        candidates?.some(
                          (account) => account.accountId === accountId,
                        )
                          ? accountId
                          : ""
                      }
                      onChange={(event) => setAccountId(event.target.value)}
                    >
                      <MenuItem value="">Select an account</MenuItem>
                      {candidates?.map((account) => (
                        <MenuItem key={account.accountId} value={account.accountId}>
                          {account.name}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                  <Button disabled={!currentMembership() || !teamAllowed("team_member_add", selectedTeam) || blocked(`team:${selectedTeam.id}`) ||
                    members === undefined || !candidates?.some((account) => account.accountId === accountId)} onClick={addMember}>Add member</Button>
                </Stack>
              )}

              <Typography variant="h6">Project shares</Typography>
              <ShareReadFeedback result={teamShares} />

              {associatedProjects === undefined ? (
                <Alert severity="warning">
                  Project associations are unavailable.
                </Alert>
              ) : (
                <>
                  {associatedProjects.length === 0 && (
                    <Typography>No associated Projects were returned.</Typography>
                  )}
                  <FormControl fullWidth>
                    <InputLabel id="administration-share-project-label">
                      Associated Project
                    </InputLabel>
                    <Select
                      labelId="administration-share-project-label"
                      label="Associated Project"
                      value={selectedProject?.id ?? ""}
                      onChange={shareProject}
                    >
                      <MenuItem value="">Select a Project</MenuItem>
                      {associatedProjects.map((project) => (
                        <MenuItem key={project.id} value={project.id}>
                          {project.name}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </>
              )}

              {selectedProject !== undefined && (
                <>
                  <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
                    <TextField
                      label="Valid from"
                      type="date"
                      value={draft.validFrom}
                      onChange={(event) =>
                        updateShareDraft("validFrom", event.target.value)
                      }
                      InputLabelProps={{ shrink: true }}
                    />
                    <TextField
                      label="Valid to"
                      type="date"
                      value={draft.validTo}
                      onChange={(event) =>
                        updateShareDraft("validTo", event.target.value)
                      }
                      InputLabelProps={{ shrink: true }}
                    />
                    <TextField
                      label="Share percentage"
                      type="number"
                      value={draft.percentage}
                      onChange={(event) =>
                        updateShareDraft("percentage", event.target.value)
                      }
                      inputProps={{ min: 0, max: 100, step: "any" }}
                      error={percentageInvalid}
                      helperText={
                        percentageInvalid ? "Enter a percentage from 0 to 100." : undefined
                      }
                    />
                  </Stack>
                  {!noInterval && !closedInterval && !openInterval && (
                    <Alert severity="warning">
                      Enter a valid start date and an optional end date on or after it.
                    </Alert>
                  )}
                  {(noInterval || closedInterval || openInterval) && (
                    <ShareReadFeedback result={projectShares} />
                  )}
                  {interval !== undefined && shareData !== undefined && effective === null && <Alert severity="warning">
                    Complete share evidence is unavailable for the selected interval.
                  </Alert>}
                  {interval !== undefined && shareData !== undefined && effective !== null && !shareData.complete && <Alert severity="warning">
                    Existing shares are incomplete. Enter the missing percentages to establish a complete set.
                  </Alert>}
                  {interval !== undefined && effective !== null && associatedProjects !== undefined && shareSetKey !== null && (
                    <Stack spacing={1}>
                      {shareData?.shares.map((row) => <Typography key={`${row.projectId}:${row.validFrom}`} variant="caption">
                        {associatedProjects.find((entry) => entry.id === row.projectId)?.name ?? row.projectId}: {row.percentage}% · {row.validFrom}–{row.validTo ?? "ongoing"}
                      </Typography>)}
                      <Typography variant="body2">Adjust the remaining Project shares so the complete set totals 100%.</Typography>
                      {associatedProjects.filter((entry) => entry.id !== selectedProject.id).map((entry) => (
                        <TextField key={entry.id} label={`${entry.name} share percentage`} type="number"
                          value={extraPercentages[entry.id] ?? String(effective.get(entry.id) ?? "")}
                          onChange={(event) => setSharePercentages((previous) => ({ ...previous,
                            [shareSetKey]: { ...previous[shareSetKey], [entry.id]: event.target.value } }))}
                          inputProps={{ min: 0, max: 100, step: "any" }} />
                      ))}
                    </Stack>
                  )}
                  {sharePending.has(selectedTeam.id) && <Alert severity="info">Share change is pending confirmation.</Alert>}
                  {shareReview[selectedTeam.id] !== undefined && <Alert severity="warning" action={<Button color="inherit"
                    onClick={() => refreshShareEvidence(selectedTeam.id)}>Refresh shares</Button>}>
                    {shareReview[selectedTeam.id]?.kind === "uncertain" ? "The share outcome is uncertain." : "The share set changed."} Refresh the original Project and interval and review your retained draft.
                  </Alert>}
                  {shareNotice !== null && <Alert severity="info" onClose={() => setShareNotice(null)}>{shareNotice}</Alert>}
                  <Alert severity="info">Saving requires current management decisions and a complete Team share set totaling 100%.</Alert>
                  <Box>
                    <Button disabled={proposedShareSet() === null} onClick={saveShares}>Save shares</Button>
                  </Box>
                </>
              )}
            </>
          )}
        </>
      )}
    </Stack>
  );
}

export function AdministrationTeamsView({ context }: { context: Context }) {
  return (
    <TeamsScreen
      key={JSON.stringify([
        context.actorId,
        context.sessionId,
        context.workspaceId,
      ])}
      context={context}
    />
  );
}

// 
