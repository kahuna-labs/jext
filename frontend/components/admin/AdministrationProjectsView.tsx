import * as React from "react";
import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Controller, useForm } from "react-hook-form";
import {
  AdministrationDiscoveryInterface,
} from "../../api/AdministrationDiscoveryInterface";
import type {
  AdministrationChoiceScope,
  AdministrationChoicesProjection,
  BoundaryOutcome,
} from "../../api/AdministrationDiscoveryInterface";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../../models/browserProjections";
import { AccountAdministrationChangeMutation } from "../../mutations/AccountAdministrationChangeMutation";
import type { AdministrationChangeIntent } from "../../api/AccountAdministrationInterface";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";

type Origin = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

type ProjectChoice = NonNullable<
  AdministrationChoicesProjection["projects"]
>[number];

type TeamChoice = NonNullable<
  AdministrationChoicesProjection["teams"]
>[number];

type ProjectIdentity = Readonly<{ id: string; revision: number }>;
type TeamIdentity = Readonly<{ id: string; revision: number }>;

type ProjectDraft = {
  name: string;
  projectKey: string;
  productId: string;
  teamId: string;
};

type ProjectChange = Readonly<
  ProjectDraft & { projectId?: string; revision?: number }
>;

type Editor =
  | Readonly<{ kind: "create" }>
  | Readonly<{ kind: "edit"; project: ProjectChoice }>;

type ChoiceFailure = Exclude<
  BoundaryOutcome<AdministrationChoicesProjection>,
  { kind: "confirmed" }
>;

function currentOrigin(origin: Origin): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return current !== null && current.actorId === origin.actorId && current.sessionId === origin.sessionId && current.workspaceId === origin.workspaceId;
}

function allows(controls: readonly ScopedControlAccessBrowserProjection[] | undefined, origin: Origin,
  action: string, resourceId: string, revision: number | null, field: string | null = null, relationship: string | null = null): boolean {
  return controls?.some((control) => control.actorId === origin.actorId && control.workspaceId === origin.workspaceId &&
    control.action === action && control.resourceId === resourceId && control.resourceRevision === revision &&
    control.field === field && control.relationship === relationship && control.decision === "allowed") === true;
}

class ChoiceReadError extends Error {
  constructor(readonly failure: ChoiceFailure) {
    super(choiceFailureMessage(failure));
    this.name = "ChoiceReadError";
  }
}

function choiceFailureMessage(failure: ChoiceFailure): string {
  switch (failure.kind) {
    case "denied":
      return "Access to these choices was denied.";
    case "unavailable":
      return "These choices are currently unavailable.";
    case "stale":
      return "These choices are no longer current.";
    case "rejected":
      return failure.reason === "already-pending"
        ? "An equivalent choices request is already pending."
        : "The choices request was rejected.";
    case "http-failure":
      return `The choices request failed with HTTP status ${failure.status}.`;
    case "transport-failure":
      return "The choices request could not reach the server.";
    case "uncertain":
      return "The choices request has an uncertain outcome.";
  }
}

function isNamedChoice(
  value: unknown,
): value is Readonly<{ id: string; name: string; revision: number }> {
  return (
    typeof value === "object" &&
    value !== null &&
    "id" in value &&
    typeof value.id === "string" &&
    value.id.length > 0 &&
    "name" in value &&
    typeof value.name === "string" &&
    "revision" in value &&
    typeof value.revision === "number" &&
    Number.isInteger(value.revision)
  );
}

function isProjectChoice(value: unknown): value is ProjectChoice {
  return (
    isNamedChoice(value) &&
    "productId" in value &&
    typeof value.productId === "string" &&
    value.productId.length > 0 &&
    "teamId" in value &&
    typeof value.teamId === "string" &&
    value.teamId.length > 0 &&
    "projectKey" in value &&
    typeof value.projectKey === "string" &&
    value.projectKey.length > 0
  );
}

async function readChoices(
  discovery: AdministrationDiscoveryInterface,
  scope: AdministrationChoiceScope,
): Promise<AdministrationChoicesProjection> {
  const outcome = await discovery.choices(scope);
  if (outcome.kind !== "confirmed") {
    throw new ChoiceReadError(outcome);
  }

  const choices = outcome.value;
  if (
    choices.scope.actorId !== scope.actorId ||
    choices.scope.workspaceId !== scope.workspaceId ||
    choices.scope.resourceType !== scope.resourceType ||
    choices.scope.resourceId !== scope.resourceId ||
    choices.scope.productId !== scope.productId
  ) {
    throw new Error("The returned choices do not match the requested scope.");
  }

  if (
    choices.products !== undefined &&
    (!Array.isArray(choices.products) || !choices.products.every(isNamedChoice))
  ) {
    throw new Error("The returned Product choices are invalid.");
  }
  if (
    choices.projects !== undefined &&
    (!Array.isArray(choices.projects) ||
      !choices.projects.every(isProjectChoice))
  ) {
    throw new Error("The returned Project choices are invalid.");
  }
  if (
    choices.teams !== undefined &&
    (!Array.isArray(choices.teams) || !choices.teams.every(isNamedChoice))
  ) {
    throw new Error("The returned Team choices are invalid.");
  }

  return choices;
}

function useAdministrationChoices(
  discovery: AdministrationDiscoveryInterface,
  origin: Origin,
  scope: AdministrationChoiceScope,
) {
  const queryClient = useQueryClient();
  const [accessLost, setAccessLost] = React.useState(false);
  const queryKey = React.useMemo(
    () =>
      [
        "administration-projects-view-choices",
        origin.actorId,
        origin.sessionId,
        origin.workspaceId,
        scope.resourceType,
        scope.resourceId,
        scope.productId,
      ] as const,
    [
      origin.actorId,
      origin.sessionId,
      origin.workspaceId,
      scope.resourceType,
      scope.resourceId,
      scope.productId,
    ],
  );

  const query = useQuery<AdministrationChoicesProjection, Error>({
    queryKey,
    queryFn: () => readChoices(discovery, scope),
    enabled: !accessLost,
    retry: (count, error) => error instanceof ChoiceReadError && error.failure.kind === "rejected" &&
      error.failure.reason === "already-pending" && count < 5,
    retryDelay: 500,
  });

  const denied =
    accessLost ||
    (query.isError &&
      query.error instanceof ChoiceReadError &&
      query.error.failure.kind === "denied");

  React.useEffect(() => {
    if (
      query.isError &&
      query.error instanceof ChoiceReadError &&
      query.error.failure.kind === "denied"
    ) {
      setAccessLost(true);
    }
  }, [query.isError, query.error]);

  React.useEffect(() => {
    if (accessLost) {
      queryClient.removeQueries({ queryKey, exact: true });
    }
  }, [accessLost, queryClient, queryKey]);

  const retry = React.useCallback(() => {
    if (accessLost) {
      setAccessLost(false);
    } else {
      void query.refetch();
    }
  }, [accessLost, query.refetch]);

  const isCurrent = () => {
    const state = queryClient.getQueryState<AdministrationChoicesProjection>(queryKey);
    return !denied && state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated &&
      state.data !== undefined && state.data === query.data && currentOrigin(origin);
  };
  return {
    query,
    denied,
    retry,
    data: denied ? undefined : query.data,
    current: isCurrent(),
    isCurrent,
  };
}

type ChoicesState = ReturnType<typeof useAdministrationChoices>;

function ChoicesFeedback({ state }: Readonly<{ state: ChoicesState }>) {
  if (state.denied) {
    return (
      <Alert
        severity="error"
        action={<Button onClick={state.retry}>Retry</Button>}
      >
        Access to these choices was denied.
      </Alert>
    );
  }

  if (state.query.isLoading) {
    return <Alert severity="info">Loading choices…</Alert>;
  }

  if (state.query.isError) {
    return (
      <Alert
        severity="error"
        action={
          <Button onClick={state.retry} disabled={state.query.isFetching}>
            Retry
          </Button>
        }
      >
        {state.query.error.message}
        {state.data !== undefined ? " Previously loaded choices are stale." : ""}
      </Alert>
    );
  }

  if (state.query.isFetching && state.data !== undefined) {
    return <Alert severity="info">Refreshing choices; displayed data is stale.</Alert>;
  }

  return null;
}

function TeamReplacementDialog({
  discovery,
  origin,
  project,
  projectCurrent,
  isProjectCurrent,
  pending,
  uncertain,
  conflict,
  submit,
  refreshParent,
  clearUncertain,
  onClose,
}: Readonly<{
  discovery: AdministrationDiscoveryInterface;
  origin: Origin;
  project: ProjectIdentity;
  projectCurrent: boolean;
  isProjectCurrent(): boolean;
  pending: boolean;
  uncertain: boolean;
  conflict: boolean;
  submit(intent: AdministrationChangeIntent, target: string): Promise<boolean>;
  refreshParent(): Promise<boolean>;
  clearUncertain(target: string): void;
  onClose: () => void;
}>) {
  const [selection, setSelection] = React.useState<TeamIdentity | null>(null);
  const [message, setMessage] = React.useState<{ severity: "success" | "info" | "error"; text: string } | null>(null);

  //  Project-scoped choices are inspection only.
  const choices = useAdministrationChoices(discovery, origin, {
    actorId: origin.actorId,
    workspaceId: origin.workspaceId,
    resourceType: "project",
    resourceId: project.id,
  });

  const teams = choices.data?.teams;
  const currentSelection =
    selection === null || teams === undefined
      ? undefined
      : teams.find(
          (team) =>
            team.id === selection.id && team.revision === selection.revision,
        );

  function selectTeam(id: string) {
    setMessage(null);
    if (id === "") {
      setSelection(null);
      return;
    }
    if (teams === undefined) {
      throw new Error("Team choices are unavailable.");
    }
    const team = teams.find((candidate) => candidate.id === id);
    if (team === undefined) {
      throw new Error("The selected Team is not in the current choices.");
    }
    setSelection({ id: team.id, revision: team.revision });
  }

  const replacementControls = choices.data?.projectControls?.replaceTeam;
  const canReplace = projectCurrent && choices.current && currentSelection !== undefined && !pending && !uncertain && !conflict &&
    allows(replacementControls, origin, "project_team_replace", project.id, project.revision) &&
    allows(replacementControls, origin, "project_team_replace", project.id, project.revision, null, "team") &&
    choices.data?.projects?.some((entry) => entry.id === project.id && entry.revision === project.revision && entry.teamId !== currentSelection.id) === true;

  async function confirmChangeTeam(
    selectedProject: ProjectIdentity,
    team: TeamIdentity,
  ): Promise<void> {
    if (
      !isProjectCurrent() ||
      !choices.isCurrent() ||
      currentSelection === undefined ||
      selectedProject.id !== project.id ||
      selectedProject.revision !== project.revision ||
      currentSelection.id !== team.id ||
      currentSelection.revision !== team.revision || !canReplace
    ) {
      setMessage({ severity: "error", text: "The Project or Team choices are no longer current." });
      return;
    }

    const saved = await submit({ operation: "project_team_replace", project: selectedProject, team }, `project:${project.id}`);
    if (saved) setMessage({ severity: "success", text: "Team change confirmed. Review the refreshed Project association." });
    else setMessage({ severity: "error", text: "The change was not confirmed. Your Team selection has been retained." });
  }

  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>Change team</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <Typography variant="body2">
            Select a replacement Team for Project {project.id}. Selection does
            not change the association.
          </Typography>
          <ChoicesFeedback state={choices} />
          {!choices.denied && choices.data !== undefined && teams === undefined && (
            <Alert severity="warning">Team choices were not provided.</Alert>
          )}
          {!choices.denied && teams !== undefined && teams.length === 0 && (
            <Alert severity="info">No permitted Teams are available.</Alert>
          )}
          {!choices.denied && teams !== undefined && teams.length > 0 && (
            <TextField
              select
              label="Replacement Team"
              value={currentSelection?.id ?? ""}
              onChange={(event) => selectTeam(event.target.value)}
              disabled={!choices.current}
              fullWidth
            >
              <MenuItem value="">Select a Team</MenuItem>
              {teams.map((team: TeamChoice) => (
                <MenuItem key={team.id} value={team.id}>
                  {team.name} ({team.id}, revision {team.revision})
                </MenuItem>
              ))}
            </TextField>
          )}
          {selection !== null && currentSelection === undefined && !choices.denied && (
            <Alert severity="warning">
              The selected Team is no longer current. Select it again.
            </Alert>
          )}
          {!projectCurrent && (
            <Alert severity="warning">
              The Project choices are not current. Refresh them before confirming.
            </Alert>
          )}
          {pending && <Alert severity="info">Team replacement is pending confirmation.</Alert>}
          {uncertain && <Alert severity="warning" action={<Button onClick={() => {
            void Promise.all([refreshParent(), choices.query.refetch()]).then(([parent, scoped]) => {
              if (parent && scoped.isSuccess) { clearUncertain(`project:${project.id}`); setMessage({ severity: "info", text: "Choices refreshed. Review the Project and Team before retrying." }); }
            });
          }}>Refresh choices</Button>}>The outcome is uncertain. Refresh and review the association before trying again.</Alert>}
          {conflict && <Alert severity="warning" action={<Button onClick={() => {
            void Promise.all([refreshParent(), choices.query.refetch()]).then(([parent, scoped]) => {
              if (parent && scoped.isSuccess) { clearUncertain(`project:${project.id}`); setMessage({ severity: "info", text: "Choices refreshed. Review the current association before retrying." }); }
            });
          }}>Refresh choices</Button>}>The Project or Team changed. Refresh and review the selection.</Alert>}
          {message !== null && <Alert severity={message.severity}>{message.text}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button
          disabled={!canReplace}
          onClick={() => {
            if (selection !== null) {
              void confirmChangeTeam(project, selection);
            }
          }}
        >
          Confirm change
        </Button>
      </DialogActions>
    </Dialog>
  );
}

function ScopedAdministrationProjectsView({ origin }: Readonly<{ origin: Origin }>) {
  const discovery = React.useMemo(() => new AdministrationDiscoveryInterface(), []);
  const queryClient = useQueryClient();
  const mutation = React.useMemo(() => new AccountAdministrationChangeMutation(undefined, queryClient), [queryClient]);
  const choices = useAdministrationChoices(discovery, origin, {
    actorId: origin.actorId,
    workspaceId: origin.workspaceId,
  });
  const [editor, setEditor] = React.useState<Editor | null>(null);
  const [replacement, setReplacement] = React.useState<ProjectIdentity | null>(null);
  const [formMessage, setFormMessage] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);
  const pendingRef = React.useRef(new Set<string>());
  const [pending, setPending] = React.useState<ReadonlySet<string>>(new Set());
  const [uncertain, setUncertain] = React.useState<ReadonlySet<string>>(new Set());
  const [conflicts, setConflicts] = React.useState<ReadonlySet<string>>(new Set());
  const editorRef = React.useRef(editor);
  editorRef.current = editor;
  const {
    control,
    handleSubmit,
    register,
    reset,
    getValues,
    watch,
    formState: { errors },
  } = useForm<ProjectDraft>({
    defaultValues: { name: "", projectKey: "", productId: "", teamId: "" },
  });

  const products = choices.data?.products;
  const projects = choices.data?.projects;
  const teams = choices.data?.teams;

  function clearUncertain(target: string): void {
    setUncertain((previous) => { const next = new Set(previous); next.delete(target); return next; });
    setConflicts((previous) => { const next = new Set(previous); next.delete(target); return next; });
  }

  async function refreshParent(): Promise<boolean> {
    const result = await choices.query.refetch();
    return result.isSuccess && currentOrigin(origin);
  }

  async function submit(intent: AdministrationChangeIntent, target: string): Promise<boolean> {
    if (!currentOrigin(origin) || pendingRef.current.has(target) || uncertain.has(target) || conflicts.has(target)) return false;
    pendingRef.current.add(target); setPending(new Set(pendingRef.current)); setNotice(null);
    const submission = { ...origin, originKey: target, intent };
    try {
      const outcome = await mutation.submit(submission);
      if (!currentOrigin(origin)) return false;
      if (outcome.kind !== "confirmed") {
        if (outcome.kind === "uncertain") setUncertain((previous) => new Set(previous).add(target));
        if (outcome.kind === "stale") setConflicts((previous) => new Set(previous).add(target));
        setNotice(outcome.kind === "uncertain" ? "The outcome is uncertain. Refresh and review the current records before retrying." :
          outcome.kind === "stale" ? "The Project or Team changed. Refresh and review your retained draft." :
          `The change was ${outcome.kind}. Your draft is retained.`);
        return false;
      }
      try { await mutation.reconcile(submission, outcome); setNotice("Change confirmed."); }
      catch { setNotice("Change confirmed, but the refresh failed. Refresh the records before continuing."); }
      return true;
    } catch {
      if (currentOrigin(origin)) setNotice("The change could not be submitted for this session. Your draft is retained.");
      return false;
    } finally { pendingRef.current.delete(target); setPending(new Set(pendingRef.current)); }
  }

  function beginCreate() {
    reset({ name: "", projectKey: "", productId: "", teamId: "" });
    setFormMessage(null);
    setEditor({ kind: "create" });
  }

  function beginEdit(project: ProjectChoice) {
    reset({
      name: project.name,
      projectKey: project.projectKey,
      productId: project.productId,
      teamId: project.teamId,
    });
    setFormMessage(null);
    setEditor({ kind: "edit", project });
  }

  function buildChange(values: ProjectDraft, selected: Editor): AdministrationChangeIntent | null {
    if (!choices.isCurrent() || !values.name.trim() || !values.projectKey.trim()) return null;
    const controls = choices.data?.projectControls;
    if (selected.kind === "create") {
      const create = controls?.create === undefined ? [] : [controls.create];
      const team = controls?.createTeam === undefined ? [] : [controls.createTeam];
      if (!allows(create, origin, "project_create", origin.workspaceId, null) ||
          !["name", "projectKey", "productId"].every((field) => allows(controls?.createFields, origin, "project_create", origin.workspaceId, null, field)) ||
          !allows(team, origin, "project_create", origin.workspaceId, null, null, "team") ||
          !products?.some((product) => product.id === values.productId) || !teams?.some((entry) => entry.id === values.teamId)) return null;
      return { operation: "project_create", name: values.name, projectKey: values.projectKey, productId: values.productId, teamId: values.teamId };
    }
    const project = projects?.find((entry) => entry.id === selected.project.id && entry.revision === selected.project.revision);
    if (project === undefined || !allows(controls?.edit, origin, "project_edit", project.id, project.revision)) return null;
    const fields: { name?: string; projectKey?: string; productId?: string } = {};
    for (const field of ["name", "projectKey", "productId"] as const) {
      if (values[field] !== project[field]) {
        if (!allows(controls?.edit, origin, "project_edit", project.id, project.revision, field) ||
            (field === "productId" && !products?.some((product) => product.id === values.productId))) return null;
        fields[field] = values[field];
      }
    }
    if (Object.keys(fields).length === 0 || values.teamId !== project.teamId) return null;
    return { operation: "project_edit", projectId: project.id, revision: project.revision, fields };
  }

  async function change(values: ProjectChange): Promise<void> {
    const selected = editorRef.current;
    if (selected === null || (selected.kind === "edit" && (values.projectId !== selected.project.id || values.revision !== selected.project.revision))) return;
    const intent = buildChange(values, selected);
    const target = selected.kind === "create" ? "project:create" : `project:${selected.project.id}`;
    if (intent === null || pendingRef.current.has(target) || uncertain.has(target) || conflicts.has(target)) {
      setFormMessage("The Project, choices or required permissions are no longer current.");
      return;
    }
    const snapshot = { name: values.name, projectKey: values.projectKey, productId: values.productId, teamId: values.teamId };
    setFormMessage(null);
    const confirmed = await submit(intent, target);
    if (!currentOrigin(origin) || editorRef.current !== selected) return;
    const latestValues = getValues();
    if (confirmed && (Object.keys(snapshot) as (keyof ProjectDraft)[]).every((field) => latestValues[field] === snapshot[field])) {
      setEditor(null);
    } else if (confirmed) {
      setFormMessage("The submitted change was confirmed. Your newer draft is retained; refresh and select the current Project before saving it.");
    } else setFormMessage("The change was not confirmed. Your draft is retained.");
  }

  function submitDraft(values: ProjectDraft): void {
    if (editor === null) {
      return;
    }
    if (editor.kind === "edit") {
      void change({
        ...values,
        projectId: editor.project.id,
        revision: editor.project.revision,
      });
      return;
    }
    void change(values);
  }

  function changeTeam(project: ProjectIdentity): void {
    setReplacement({ id: project.id, revision: project.revision });
  }

  const replacementProjectCurrent =
    replacement !== null &&
    choices.current &&
    projects !== undefined &&
    projects.some(
      (project) =>
        project.id === replacement.id &&
        project.revision === replacement.revision,
    );
  const draft = watch();
  const currentEditorProject = editor?.kind === "edit" ? projects?.find((entry) =>
    entry.id === editor.project.id && entry.revision === editor.project.revision) : undefined;
  const newerEditorProject = editor?.kind === "edit" && currentEditorProject === undefined && choices.current
    ? projects?.find((entry) => entry.id === editor.project.id) : undefined;
  const projectControls = choices.data?.projectControls;
  const createBase = projectControls?.create === undefined ? [] : [projectControls.create];
  const canCreate = choices.current && allows(createBase, origin, "project_create", origin.workspaceId, null) &&
    ["name", "projectKey", "productId"].every((field) => allows(projectControls?.createFields, origin, "project_create", origin.workspaceId, null, field)) &&
    allows(projectControls?.createTeam === undefined ? [] : [projectControls.createTeam], origin, "project_create", origin.workspaceId, null, null, "team");
  const fieldAllowed = (field: "name" | "projectKey" | "productId") => editor?.kind === "create"
    ? canCreate : currentEditorProject !== undefined && choices.current &&
      allows(projectControls?.edit, origin, "project_edit", currentEditorProject.id, currentEditorProject.revision, field);
  const editorTarget = editor?.kind === "create" ? "project:create" : editor?.kind === "edit" ? `project:${editor.project.id}` : "";

  return (
    <Box component="section" aria-labelledby="administration-projects-title">
      <Stack spacing={2}>
        <Typography id="administration-projects-title" variant="h5">
          Projects
        </Typography>
        <ChoicesFeedback state={choices} />
        {notice !== null && <Alert severity="info" onClose={() => setNotice(null)}
          action={<Button color="inherit" onClick={() => { choices.retry(); }}>Refresh choices</Button>}>{notice}</Alert>}

        {!choices.denied && choices.data !== undefined && projects === undefined && (
          <Alert severity="warning">Project choices were not provided.</Alert>
        )}
        {!choices.denied && projects !== undefined && projects.length === 0 && (
          <Alert severity="info">No permitted Projects are available.</Alert>
        )}

        {!choices.denied && (
          <>
            <Button
              variant="outlined"
              onClick={beginCreate}
              disabled={!canCreate}
              sx={{ alignSelf: "flex-start" }}
            >
              New Project
            </Button>

            {projects?.map((project) => (
              <Box
                key={project.id}
                sx={{ border: 1, borderColor: "divider", borderRadius: 1, p: 1.5 }}
              >
                <Stack
                  direction={{ xs: "column", sm: "row" }}
                  spacing={1}
                  justifyContent="space-between"
                >
                  <Box>
                    <Typography variant="subtitle1">{project.name}</Typography>
                    <Typography variant="body2">
                      Project {project.id} · Product {products?.find((product) => product.id === project.productId)?.name ?? project.productId} · Team{" "}
                      {teams?.find((team) => team.id === project.teamId)?.name ?? project.teamId} · revision {project.revision}
                    </Typography>
                  </Box>
                  <Stack direction="row" spacing={1}>
                    <Button disabled={!choices.current || !allows(projectControls?.edit, origin, "project_edit", project.id, project.revision)}
                      onClick={() => beginEdit(project)}>Edit</Button>
                    <Button disabled={!choices.current || !allows(projectControls?.replaceTeam, origin, "project_team_replace", project.id, project.revision) ||
                      !allows(projectControls?.replaceTeam, origin, "project_team_replace", project.id, project.revision, null, "team")}
                      onClick={() => changeTeam(project)}>Change team</Button>
                  </Stack>
                </Stack>
              </Box>
            ))}

            {editor !== null && (
              <Box
                component="form"
                onSubmit={handleSubmit(submitDraft)}
                noValidate
                sx={{ border: 1, borderColor: "divider", borderRadius: 1, p: 2 }}
              >
                <Stack spacing={2}>
                  <Typography variant="h6">
                    {editor.kind === "create" ? "New Project" : "Edit Project"}
                  </Typography>
                  {editor.kind === "edit" && newerEditorProject !== undefined && <Alert severity="warning"
                    action={<Button onClick={() => {
                      const existing = getValues(), previous = editor.project, latest = newerEditorProject;
                      reset({ name: existing.name === previous.name ? latest.name : existing.name,
                        projectKey: existing.projectKey === previous.projectKey ? latest.projectKey : existing.projectKey,
                        productId: existing.productId === previous.productId ? latest.productId : existing.productId,
                        teamId: latest.teamId });
                      setEditor({ kind: "edit", project: latest });
                      setFormMessage("Review your retained changes against the current Project before saving.");
                    }}>Review current Project</Button>}>
                    The Project revision changed. Review your draft against the current record.
                  </Alert>}
                  <TextField
                    label="Project name"
                    required
                    disabled={!fieldAllowed("name")}
                    {...register("name", {
                      validate: (value) =>
                        value.trim().length > 0 || "Enter a Project name.",
                    })}
                    error={errors.name !== undefined}
                    helperText={errors.name?.message}
                  />
                  <TextField
                    label="Project key"
                    required
                    disabled={!fieldAllowed("projectKey")}
                    {...register("projectKey", {
                      validate: (value) =>
                        value.trim().length > 0 || "Enter a Project key.",
                    })}
                    error={errors.projectKey !== undefined}
                    helperText={errors.projectKey?.message}
                  />
                  {choices.data !== undefined && products === undefined && (
                    <Alert severity="warning">Product choices were not provided.</Alert>
                  )}
                  {choices.data !== undefined && teams === undefined && (
                    <Alert severity="warning">Team choices were not provided.</Alert>
                  )}
                  <Controller
                    name="productId"
                    control={control}
                    rules={{ required: "Select a Product." }}
                    render={({ field, fieldState }) => (
                      <TextField
                        {...field}
                        select
                        label="Product"
                        required
                        disabled={!fieldAllowed("productId") || products === undefined}
                        error={fieldState.error !== undefined}
                        helperText={fieldState.error?.message}
                      >
                        <MenuItem value="">Select a Product</MenuItem>
                        {field.value !== "" &&
                          !products?.some((product) => product.id === field.value) && (
                            <MenuItem value={field.value} disabled>
                              Current association is not in the permitted choices
                            </MenuItem>
                          )}
                        {products?.map((product) => (
                          <MenuItem key={product.id} value={product.id}>
                            {product.name}
                          </MenuItem>
                        ))}
                      </TextField>
                    )}
                  />
                  <Controller
                    name="teamId"
                    control={control}
                    rules={{ required: "Select a Team." }}
                    render={({ field, fieldState }) => (
                      <TextField
                        {...field}
                        select
                        label="Team"
                        required
                        disabled={editor.kind === "edit" || !canCreate || teams === undefined}
                        error={fieldState.error !== undefined}
                        helperText={fieldState.error?.message}
                      >
                        <MenuItem value="">Select a Team</MenuItem>
                        {field.value !== "" &&
                          !teams?.some((team) => team.id === field.value) && (
                            <MenuItem value={field.value} disabled>
                              Current association is not in the permitted choices
                            </MenuItem>
                          )}
                        {teams?.map((team) => (
                          <MenuItem key={team.id} value={team.id}>
                            {team.name}
                          </MenuItem>
                        ))}
                      </TextField>
                    )}
                  />
                  {uncertain.has(editorTarget) && <Alert severity="warning" action={<Button onClick={() => {
                    void refreshParent().then((success) => { if (success) { clearUncertain(editorTarget); setFormMessage("Choices refreshed. Review the retained draft before retrying."); } });
                  }}>Refresh choices</Button>}>The outcome is uncertain. Refresh and review the current records before trying again.</Alert>}
                  {conflicts.has(editorTarget) && <Alert severity="warning" action={<Button onClick={() => {
                    void refreshParent().then((success) => { if (success) { clearUncertain(editorTarget); setFormMessage("Choices refreshed. Review the retained draft before retrying."); } });
                  }}>Refresh choices</Button>}>The Project or its choices changed. Refresh and review the retained draft.</Alert>}
                  {pending.has(editorTarget) && <Alert severity="info">Project change is pending confirmation.</Alert>}
                  {formMessage !== null && (
                    <Alert severity="error">{formMessage}</Alert>
                  )}
                  <Stack direction="row" spacing={1}>
                    <Button type="submit" variant="contained" disabled={pending.has(editorTarget) || uncertain.has(editorTarget) || conflicts.has(editorTarget) || buildChange(draft, editor) === null}>
                      Save Project
                    </Button>
                    <Button
                      onClick={() => {
                        setEditor(null);
                        setFormMessage(null);
                      }}
                    >
                      Cancel
                    </Button>
                  </Stack>
                </Stack>
              </Box>
            )}
          </>
        )}
      </Stack>

      {replacement !== null && (
        <TeamReplacementDialog
          key={`${replacement.id}:${replacement.revision}`}
          discovery={discovery}
          origin={origin}
          project={replacement}
          projectCurrent={replacementProjectCurrent}
          isProjectCurrent={() => choices.isCurrent() && choices.data?.projects?.some((entry) =>
            entry.id === replacement.id && entry.revision === replacement.revision) === true}
          pending={pending.has(`project:${replacement.id}`)}
          uncertain={uncertain.has(`project:${replacement.id}`)}
          conflict={conflicts.has(`project:${replacement.id}`)}
          submit={submit}
          refreshParent={refreshParent}
          clearUncertain={clearUncertain}
          onClose={() => setReplacement(null)}
        />
      )}
    </Box>
  );
}

export function AdministrationProjectsView({
  context,
}: Readonly<{ context: AcceptedWorkspaceDeliveryContextBrowserProjection }>) {
  const origin: Origin = {
    actorId: context.actorId,
    sessionId: context.sessionId,
    workspaceId: context.workspaceId,
  };

  return (
    <ScopedAdministrationProjectsView
      key={JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId])}
      origin={origin}
    />
  );
}

// 
