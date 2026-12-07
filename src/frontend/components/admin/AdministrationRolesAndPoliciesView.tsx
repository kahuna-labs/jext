import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack, TextField, Typography } from "@mui/material";
import { SecurityAdministrationInterface, SecurityConfirmationFailure } from "../../api/SecurityAdministrationInterface";
import { SecurityInspectionInterface } from "../../api/SecurityInspectionInterface";
import type { BoundInspectionOrigin, InspectionBoundaryOutcome, InspectionCandidateScope, InspectionCandidatesProjection, InspectionDecisionProjection } from "../../api/SecurityInspectionInterface";
import type { InspectionSelection } from "../../contracts/dependencyInjection";
import type { BoundaryOutcome, RequestOrigin, SecurityCatalogProjection, SecurityCatalogControl, SecurityReviewedChange, SecurityReviewProjection, SecurityScope } from "../../api/SecurityAdministrationInterface";
import { SecurityChangeMutation } from "../../mutations/SecurityChangeMutation";
import type { RecoverableCommandBrowserValue } from "../../state/operationCoordination";
import { useActiveGuardContext } from "../../coordinators/GuardContextCleanupCoordinator";
import { useCommittedSession } from "../../mutations/AccountSignInMutation";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../../models/browserProjections";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";

type Props = {
  context: AcceptedWorkspaceDeliveryContextBrowserProjection;
};

function sameOrigin(left: RequestOrigin, right: RequestOrigin): boolean {
  return left.actorId === right.actorId && left.sessionId === right.sessionId &&
    left.workspaceId === right.workspaceId;
}

class ChoicesReadError extends Error {
  constructor() {
    super("Security choices are unavailable or stale.");
    this.name = "ChoicesReadError";
  }
}

async function readChoices(
  administration: SecurityAdministrationInterface,
  origin: RequestOrigin,
  scope: SecurityScope,
  signal: AbortSignal,
): Promise<BoundaryOutcome<SecurityCatalogProjection>> {
  const result = await administration.choices(origin, scope, signal);
  if (!sameOrigin(result.origin, origin)) throw new ChoicesReadError();
  if (result.kind !== "confirmed" && result.kind !== "denied") {
    // A failed refresh must not replace a previously confirmed scoped catalog.
    throw new ChoicesReadError();
  }
  return result;
}

type RoleChange = Extract<SecurityReviewedChange, { kind: "role"; operation: "create" }>;
const responsibilities: string[] = ["workspace_administrator", "project_administrator", "product_owner", "delivery_manager", "contributor", "team_lead", "viewer"];
function representablePolicy(settings: Readonly<Record<string, unknown>> | undefined): boolean {
  if (settings === undefined || Object.keys(settings).some((key) => !["deniedCapabilities", "deniedFields", "deniedRelationships"].includes(key))) return false;
  if (settings.deniedCapabilities !== undefined && (!Array.isArray(settings.deniedCapabilities) || !settings.deniedCapabilities.every((item) => typeof item === "string" && item !== "" && item === item.trim() && !/[\n,]/.test(item)))) return false;
  for (const [key, target] of [["deniedFields", "field"], ["deniedRelationships", "relationship"]] as const) {
    const entries = settings[key];
    if (entries !== undefined && (!Array.isArray(entries) || !entries.every((entry) => typeof entry === "object" && entry !== null &&
      Object.keys(entry).length === 2 && typeof entry.action === "string" && typeof entry[target] === "string" &&
      entry.action !== "" && entry[target] !== "" && entry.action === entry.action.trim() && entry[target] === entry[target].trim() &&
      !/[\n=]/.test(entry.action) && !/[\n=]/.test(entry[target])))) return false;
  }
  return true;
}
function policyValues(settings: Readonly<Record<string, unknown>> | undefined, key: string, property?: string): string {
  const value = settings?.[key];
  if (!Array.isArray(value)) return "";
  if (property === undefined) return value.filter((entry): entry is string => typeof entry === "string").join(", ");
  return value.filter((entry): entry is Record<string, string> => typeof entry === "object" && entry !== null && typeof entry.action === "string" && typeof entry[property] === "string")
    .map((entry) => `${entry.action}=${entry[property]}`).join("\n");
}
type ReviewOrigin = SecurityReviewProjection & Readonly<{ catalog: SecurityCatalogProjection; control: SecurityCatalogControl }>;
type DraftState = {
  role: { operation: "create" | "update" | "delete"; id: string; revision: number | null; name: string; businessRoleId: RoleChange["businessRoleId"]; capabilities: string[] };
  binding: { operation: "assign" | "remove"; roleId: string; roleRevision: number | null; principalKind: "account" | "security_group"; principalId: string; scope: SecurityScope | null };
  policy: { operation: "create" | "update" | "delete"; id: string; revision: number | null; deniedCapabilities: string; deniedFields: string; deniedRelationships: string };
  review: SecurityReviewProjection | null;
  confirmationOrigin: ReviewOrigin | null;
  command: RecoverableCommandBrowserValue | null;
  phase: "idle" | "requesting" | "review" | "confirming" | "uncertain" | "recovering" | "review-uncertain";
  notice: string | null;
};
function initialDraft(): DraftState {
  return { role: { operation: "create", id: "", revision: null, name: "", businessRoleId: null, capabilities: [] },
    binding: { operation: "assign", roleId: "", roleRevision: null, principalKind: "account", principalId: "", scope: null },
    policy: { operation: "create", id: "", revision: null, deniedCapabilities: "", deniedFields: "", deniedRelationships: "" },
    review: null, confirmationOrigin: null, command: null, phase: "idle", notice: null };
}
class DraftStore {
  private value = initialDraft();
  private listeners = new Set<() => void>();
  readonly get = () => this.value;
  readonly subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  update(change: Partial<DraftState>): void { this.value = { ...this.value, ...change }; this.listeners.forEach((listener) => listener()); }
}
const draftStores = new Map<string, DraftStore>();
function storeFor(key: string): DraftStore {
  let store = draftStores.get(key);
  if (store === undefined) { store = new DraftStore(); draftStores.set(key, store); }
  return store;
}
function sameScope(a: SecurityScope, b: SecurityScope): boolean { return a.kind === b.kind && a.resourceId === b.resourceId; }
function identifiers(text: string): string[] | null {
  const values = text.split(/[\n,]+/).map((item) => item.trim()).filter(Boolean);
  return values.every((value) => value === value.trim() && value !== "." && value !== "..") && new Set(values).size === values.length ? values : null;
}
function pairs(text: string, property: "field" | "relationship"): Array<Record<string, string>> | null {
  const result: Array<Record<string, string>> = [];
  for (const row of text.split(/\n/).map((item) => item.trim()).filter(Boolean)) {
    const separator = row.indexOf("=");
    const action = row.slice(0, separator).trim(), value = row.slice(separator + 1).trim();
    if (separator < 1 || !action || !value || action.includes("=") || value.includes("=")) return null;
    result.push({ action, [property]: value });
  }
  return new Set(result.map((entry) => JSON.stringify(entry))).size === result.length ? result : null;
}

type InspectionMode = "inspect" | "simulate";
type InspectionDraft = { mode: InspectionMode; selection: Partial<InspectionSelection>; version: number };
type InspectionResult = InspectionBoundaryOutcome<BoundInspectionOrigin, InspectionDecisionProjection>;

function SecurityInspectionPanel({ origin, selectedScope, contextReady }: { origin: RequestOrigin; selectedScope: SecurityScope; contextReady: boolean }) {
  const queryClient = useQueryClient();
  const [inspection] = useState(() => new SecurityInspectionInterface());
  const [instance] = useState(() => crypto.randomUUID());
  const [draft, setDraft] = useState<InspectionDraft>(() => ({ mode: "inspect", version: 0,
    selection: { scopeKind: selectedScope.kind, scopeId: selectedScope.resourceId, field: null, relationship: null } }));
  const latest = useRef(draft);
  const mounted = useRef(true);
  const pending = useRef(new Set<number>());
  const [pendingVersion, setPendingVersion] = useState<number | null>(null);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  function changeDraft(mode: InspectionMode, selection: Partial<InspectionSelection>): void {
    const next = { mode, selection, version: latest.current.version + 1 };
    latest.current = next;
    setDraft(next);
  }
  const scope = { kind: draft.selection.scopeKind ?? "workspace", resourceId: draft.selection.scopeId ?? origin.workspaceId };
  const candidateOrigin: InspectionCandidateScope = { ...origin, mode: draft.mode, selection: draft.selection };
  const candidateKey = ["security-inspection", "candidates", origin.actorId, origin.sessionId, origin.workspaceId,
    scope.kind, scope.resourceId, draft.mode, draft.selection] as const;
  const resultKey = ["security-inspection", "result", origin.actorId, origin.sessionId, origin.workspaceId,
    scope.kind, scope.resourceId, draft.mode, draft.selection, instance, draft.version] as const;
  const candidates = useQuery({
    queryKey: candidateKey,
    queryFn: ({ signal }) => inspection.candidates(candidateOrigin, signal),
    enabled: contextReady, retry: false, retryOnMount: false, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  const result = useQuery<InspectionResult | null>({
    queryKey: resultKey, queryFn: async () => null, enabled: false, retry: false,
  });
  function currentCandidates(): InspectionCandidatesProjection | null {
    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    const state = queryClient.getQueryState<InspectionBoundaryOutcome<InspectionCandidateScope, InspectionCandidatesProjection>>(candidateKey);
    if (!contextReady || accepted === null || !sameOrigin(accepted, origin) || state?.status !== "success" ||
      state.fetchStatus !== "idle" || state.isInvalidated || state.data?.kind !== "confirmed" || state.data !== candidates.data) return null;
    return state.data.value;
  }
  const candidate = currentCandidates();
  const selected = draft.selection;
  const complete: InspectionSelection | null = typeof selected.scopeKind === "string" && typeof selected.scopeId === "string" &&
    typeof selected.principalId === "string" && typeof selected.resourceKind === "string" && typeof selected.resourceId === "string" &&
    typeof selected.action === "string" && (typeof selected.field === "string" || selected.field === null) &&
    (typeof selected.relationship === "string" || selected.relationship === null)
    ? selected as InspectionSelection : null;
  function permitted(selection: InspectionSelection, values: InspectionCandidatesProjection): boolean {
    return values.scopes.some((entry) => entry.kind === selection.scopeKind && entry.resourceId === selection.scopeId) &&
      values.principals.some((entry) => entry.id === selection.principalId) &&
      values.resources.some((entry) => entry.resourceKind === selection.resourceKind && entry.id === selection.resourceId) &&
      values.actions.includes(selection.action);
  }
  async function runInspection(): Promise<void> {
    const captured = latest.current, available = currentCandidates();
    if (captured.version !== draft.version || complete === null || available === null || !permitted(complete, available) || pending.current.has(captured.version)) return;
    const selection = { ...complete };
    pending.current.add(captured.version);
    setPendingVersion(captured.version);
    queryClient.setQueryData(resultKey, null);
    try {
      const response = captured.mode === "inspect" ? await inspection.inspect(origin, selection) : await inspection.simulate(origin, selection);
      const state = queryClient.getQueryState(resultKey);
      const accepted = UseWorkspaceUiStore.getState().acceptedContext;
      if (!mounted.current || latest.current.version !== captured.version || accepted === null || !sameOrigin(accepted, origin) ||
        currentCandidates() !== available || state?.isInvalidated || response.scope.actorId !== origin.actorId ||
        response.scope.sessionId !== origin.sessionId || response.scope.workspaceId !== origin.workspaceId ||
        response.scope.mode !== captured.mode || JSON.stringify(response.scope.selection) !== JSON.stringify(selection)) return;
      queryClient.setQueryData(resultKey, response);
    } finally {
      pending.current.delete(captured.version);
      if (mounted.current) setPendingVersion((version) => version === captured.version ? null : version);
    }
  }
  const state = queryClient.getQueryState(resultKey);
  const outcome = state?.isInvalidated || candidate === null ? null : result.data;
  const scopeValue = JSON.stringify([scope.kind, scope.resourceId]);
  const resourceValue = selected.resourceKind && selected.resourceId ? JSON.stringify([selected.resourceKind, selected.resourceId]) : "";
  return <Stack spacing={1} component="section" aria-labelledby="security-inspection-title">
    <Typography id="security-inspection-title" variant="h6">Inspect access</Typography>
    <TextField select label="Mode" value={draft.mode} onChange={(event) => changeDraft(event.target.value as InspectionMode,
      { scopeKind: scope.kind, scopeId: scope.resourceId, field: null, relationship: null })}>
      <MenuItem value="inspect">Inspect</MenuItem><MenuItem value="simulate">Simulate</MenuItem>
    </TextField>
    <Button onClick={() => changeDraft(draft.mode, { scopeKind: selectedScope.kind, scopeId: selectedScope.resourceId, field: null, relationship: null })}>Use current administrative scope</Button>
    {candidates.isFetching && <Typography role="status">Loading permitted inspection choices…</Typography>}
    {(!contextReady || candidates.isError || (candidates.data && candidates.data.kind !== "confirmed")) && <Alert severity="warning">
      {!contextReady ? "Inspection choices are unavailable for the current context." : candidates.data?.kind === "denied" ? "Inspection choices are denied for this mode and scope." :
        candidates.data?.kind === "stale" ? "Inspection choices are stale." : "Inspection choices are unavailable."}
    </Alert>}
    {contextReady && (candidates.isError || (candidates.data && candidates.data.kind !== "confirmed")) && <Button disabled={candidates.isFetching} onClick={() => void candidates.refetch()}>Retry choices</Button>}
    {candidate && <>
      <TextField select label="Inspection scope" value={candidate.scopes.some((entry) => entry.kind === scope.kind && entry.resourceId === scope.resourceId) ? scopeValue : ""} onChange={(event) => {
        const chosen = candidate.scopes.find((entry) => JSON.stringify([entry.kind, entry.resourceId]) === event.target.value);
        if (chosen) changeDraft(draft.mode, { scopeKind: chosen.kind, scopeId: chosen.resourceId, field: null, relationship: null });
      }}>
        <MenuItem value="" disabled>Select a permitted scope</MenuItem>
        {candidate.scopes.map((entry) => { const key = JSON.stringify([entry.kind, entry.resourceId]); return <MenuItem key={key} value={key}>{entry.kind} / {entry.resourceId}</MenuItem>; })}
      </TextField>
      <TextField select label="Principal" value={candidate.principals.some((entry) => entry.id === selected.principalId) ? selected.principalId : ""} onChange={(event) => {
        if (candidate.principals.some((entry) => entry.id === event.target.value)) changeDraft(draft.mode, { ...selected, principalId: event.target.value });
      }}><MenuItem value="" disabled>Select a permitted principal</MenuItem>{candidate.principals.map((entry) => <MenuItem key={entry.id} value={entry.id}>{entry.name} ({entry.id})</MenuItem>)}</TextField>
      <TextField select label="Resource" value={candidate.resources.some((entry) => JSON.stringify([entry.resourceKind, entry.id]) === resourceValue) ? resourceValue : ""} onChange={(event) => {
        const entry = candidate.resources.find((item) => JSON.stringify([item.resourceKind, item.id]) === event.target.value);
        if (entry) { const { action: _action, ...rest } = selected; changeDraft(draft.mode, { ...rest, resourceKind: entry.resourceKind, resourceId: entry.id }); }
      }}><MenuItem value="" disabled>Select a permitted resource</MenuItem>{candidate.resources.map((entry) => { const key = JSON.stringify([entry.resourceKind, entry.id]); return <MenuItem key={key} value={key}>{entry.resourceKind}: {entry.name} ({entry.id})</MenuItem>; })}</TextField>
      {resourceValue && <Button onClick={() => { const { resourceKind: _kind, resourceId: _id, action: _action, ...rest } = selected; changeDraft(draft.mode, rest); }}>Choose another resource</Button>}
      <TextField select label="Action" value={candidate.actions.includes(selected.action ?? "") ? selected.action : ""} onChange={(event) => {
        if (candidate.actions.includes(event.target.value)) changeDraft(draft.mode, { ...selected, action: event.target.value });
      }}><MenuItem value="" disabled>Select an available action</MenuItem>{candidate.actions.map((action) => <MenuItem key={action} value={action}>{action}</MenuItem>)}</TextField>
      <TextField label="Field (optional)" value={selected.field ?? ""} onChange={(event) => { const { action: _action, ...rest } = selected; changeDraft(draft.mode, { ...rest, field: event.target.value.trim() || null }); }} />
      <TextField label="Relationship (optional)" value={selected.relationship ?? ""} onChange={(event) => { const { action: _action, ...rest } = selected; changeDraft(draft.mode, { ...rest, relationship: event.target.value.trim() || null }); }} />
      <Button variant="outlined" disabled={complete === null || !permitted(complete, candidate) || pendingVersion === draft.version} onClick={() => void runInspection()}>{draft.mode === "inspect" ? "Inspect" : "Simulate"}</Button>
    </>}
    {pendingVersion === draft.version && <Typography role="status">Inspecting selection…</Typography>}
    {state?.isInvalidated && <Alert severity="warning">The inspection result is stale. Refresh the choices and inspect again.</Alert>}
    {outcome && (outcome.kind === "confirmed" ? <Box>
      <Typography>Decision: {outcome.value.decision}</Typography>
      <Typography>Origins: {JSON.stringify(outcome.value.origins)}</Typography>
      <Typography>Restrictions: {outcome.value.restrictions.join(", ") || "None disclosed"}</Typography>
    </Box> : <Alert severity="warning">{outcome.kind === "denied" ? "Inspection was denied." : outcome.kind === "stale" ? "The inspection selection is stale." : "Inspection result is unavailable."}</Alert>)}
  </Stack>;
}

export function AdministrationRolesAndPoliciesView({ context }: Props) {
  const [administration] = useState(() => new SecurityAdministrationInterface());
  const queryClient = useQueryClient();
  const [securityMutation] = useState(() => new SecurityChangeMutation(administration, undefined, queryClient));
  const { actorId, sessionId, workspaceId, projectId } = context;
  const [scopeKind, setScopeKind] = useState<SecurityScope["kind"]>(projectId === null ? "workspace" : "project");
  const [scopeId, setScopeId] = useState(projectId ?? workspaceId);
  const [selectedScope, setSelectedScope] = useState<SecurityScope>(projectId === null
    ? { kind: "workspace", resourceId: workspaceId } : { kind: "project", resourceId: projectId });
  const guardContext = useActiveGuardContext();
  const session = useCommittedSession();
  const accepted = UseWorkspaceUiStore((state) => state.acceptedContext);
  const explicitRetry = useRef<string | null>(null);
  const origin = { actorId, sessionId, workspaceId };
  const scopeKey = JSON.stringify([actorId, sessionId, workspaceId, selectedScope.kind, selectedScope.resourceId]);
  const store = storeFor(scopeKey);
  const subscribe = useCallback((listener: () => void) => store.subscribe(listener), [store]);
  const draft = useSyncExternalStore(subscribe, store.get, store.get);
  const [reviewExpired, setReviewExpired] = useState(true);
  useEffect(() => {
    const expires = Date.parse(draft.review?.validUntilUtc ?? "");
    if (!Number.isFinite(expires) || expires <= Date.now()) {
      setReviewExpired(true);
      return;
    }
    setReviewExpired(false);
    const timer = window.setTimeout(() => setReviewExpired(true), expires - Date.now() + 1);
    return () => window.clearTimeout(timer);
  }, [draft.review?.reviewId, draft.review?.validUntilUtc]);
  const contextReady = guardContext !== null && session?.accountId === actorId &&
    session.sessionId === sessionId && accepted !== null && sameOrigin(accepted, origin) &&
    accepted.projectId === projectId;

  const catalogKey = [
      "administration-roles-and-policies",
      "choices",
      actorId,
      sessionId,
      workspaceId,
      selectedScope.kind === "project" ? selectedScope.resourceId : null,
      selectedScope.kind,
      selectedScope.resourceId,
    ] as const;
  const choices = useQuery({
    queryKey: catalogKey,
    queryFn: async ({ signal }) => {
      const retry = explicitRetry.current === scopeKey;
      explicitRetry.current = null;
      if (!contextReady || guardContext === null) throw new ChoicesReadError();
      if (retry) return readChoices(administration, origin, selectedScope, signal);
      const pending = guardContext.guard.dispatchAutomatic(
        guardContext.contextId,
        JSON.stringify(["security-choices", workspaceId, selectedScope]),
        () => readChoices(administration, origin, selectedScope, signal),
        signal,
      );
      if (pending === null) throw new ChoicesReadError();
      return pending;
    },
    enabled: contextReady,
    retry: false,
    retryOnMount: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  function currentCatalog(): SecurityCatalogProjection | null {
    const acceptedNow = UseWorkspaceUiStore.getState().acceptedContext;
    const state = queryClient.getQueryState<BoundaryOutcome<SecurityCatalogProjection>>(catalogKey);
    if (!contextReady || acceptedNow === null || !sameOrigin(acceptedNow, origin) || acceptedNow.projectId !== projectId ||
        state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data?.kind !== "confirmed" ||
        state.data !== choices.data || !sameScope(state.data.value.scope, selectedScope)) return null;
    return state.data.value;
  }
  function controlFor(change: SecurityReviewedChange, catalog: SecurityCatalogProjection): SecurityCatalogControl | null {
    const action = `security_${change.kind}_manage`;
    return catalog.controls.find((control) => {
      if (control.action !== action || control.decision !== "allowed" || !sameScope(control.scope, change.scope)) return false;
      if (change.kind === "binding") {
        const role = catalog.roles?.find((entry) => entry.id === change.roleId);
        if (role === undefined || (change.principalKind === "account"
          ? !catalog.principals.some((entry) => entry.id === change.principalId)
          : !catalog.groups?.some((entry) => entry.id === change.principalId))) return false;
        return change.operation === "assign" ? control.resourceType === "scope" && control.resourceId === change.scope.resourceId && control.resourceRevision === null :
          control.resourceType === "binding" && control.resourceId === change.roleId && control.resourceRevision === role.revision &&
          control.principalKind === change.principalKind && control.principalId === change.principalId &&
          catalog.bindings?.some((entry) => entry.roleId === change.roleId && entry.principalKind === change.principalKind &&
            entry.principalId === change.principalId && sameScope(entry.scope, change.scope)) === true;
      }
      if (change.operation === "create") return control.resourceType === "scope" && control.resourceId === change.scope.resourceId && control.resourceRevision === null;
      const target = change.kind === "role" ? change.roleId : change.policyId;
      return control.resourceType === change.kind && control.resourceId === target && control.resourceRevision === change.revision;
    }) ?? null;
  }
  function roleChange(catalog: SecurityCatalogProjection): SecurityReviewedChange | null {
    const form = draft.role;
    const role = form.operation === "create" ? null : catalog.roles?.find((entry) => entry.id === form.id && entry.revision === form.revision);
    if (form.operation !== "create" && role == null) return null;
    const scope = role?.scope ?? catalog.scope;
    if (form.operation === "delete") return role == null ? null : { kind: "role", operation: "delete", scope, roleId: role.id, revision: role.revision };
    const capabilities = form.capabilities;
    if (!form.name.trim() || capabilities.length === 0 || catalog.capabilityChoices === undefined ||
        !capabilities.every((id) => catalog.capabilityChoices?.includes(id)) ||
        (role != null && (role.capabilityIds === undefined || (role.businessRoleId !== null && !responsibilities.includes(role.businessRoleId))))) return null;
    return form.operation === "create" ? { kind: "role", operation: "create", scope, name: form.name,
      businessRoleId: form.businessRoleId, capabilityIds: capabilities } : role == null ? null :
      { kind: "role", operation: "update", scope, roleId: role.id, revision: role.revision, name: form.name,
        businessRoleId: form.businessRoleId, capabilityIds: capabilities };
  }
  function bindingChange(catalog: SecurityCatalogProjection): SecurityReviewedChange | null {
    const form = draft.binding, role = catalog.roles?.find((entry) => entry.id === form.roleId && entry.revision === form.roleRevision);
    if (role === undefined || !form.principalId || (form.principalKind === "account"
        ? !catalog.principals.some((entry) => entry.id === form.principalId)
        : !catalog.groups?.some((entry) => entry.id === form.principalId))) return null;
    const scope = form.operation === "assign" ? catalog.scope : form.scope;
    if (scope === null) return null;
    return { kind: "binding", operation: form.operation, scope, roleId: role.id,
      principalKind: form.principalKind, principalId: form.principalId };
  }
  function policyChange(catalog: SecurityCatalogProjection): SecurityReviewedChange | null {
    const form = draft.policy, policy = form.operation === "create" ? null : catalog.policies?.find((entry) => entry.id === form.id && entry.revision === form.revision);
    if (form.operation !== "create" && policy == null) return null;
    const scope = policy?.scope ?? catalog.scope;
    if (form.operation === "delete") return policy == null ? null : { kind: "policy", operation: "delete", scope, policyId: policy.id, revision: policy.revision };
    const deniedCapabilities = identifiers(form.deniedCapabilities), deniedFields = pairs(form.deniedFields, "field"), deniedRelationships = pairs(form.deniedRelationships, "relationship");
    if (deniedCapabilities === null || deniedFields === null || deniedRelationships === null || (policy != null && !representablePolicy(policy.settings))) return null;
    const settings = { deniedCapabilities, deniedFields, deniedRelationships };
    return form.operation === "create" ? { kind: "policy", operation: "create", scope, settings } : policy == null ? null :
      { kind: "policy", operation: "update", scope, policyId: policy.id, revision: policy.revision, settings };
  }
  async function requestReview(change: SecurityReviewedChange | null): Promise<void> {
    const catalog = currentCatalog();
    if (change === null || catalog === null || store.get().phase !== "idle") return;
    const control = controlFor(change, catalog);
    if (control === null) return;
    store.update({ phase: "requesting", notice: null });
    let result: BoundaryOutcome<SecurityReviewProjection>;
    try { result = await administration.createReview(origin, { change, catalog, control }); }
    catch { store.update({ phase: "review-uncertain", notice: "The review request outcome is uncertain. No configuration change has been confirmed." }); return; }
    if (result.kind === "confirmed" && sameOrigin(result.origin, origin)) store.update({ review: result.value, phase: "review", notice: null });
    else if (result.kind === "uncertain") store.update({ phase: "review-uncertain", notice: "The review request outcome is uncertain. No configuration change has been confirmed." });
    else {
      if (result.kind === "stale" || result.kind === "denied") void queryClient.invalidateQueries({ queryKey: catalogKey, exact: true });
      store.update({ phase: "idle", notice: `Review ${result.kind}. The draft is retained; refresh the selection before retrying.` });
    }
  }
  async function confirmReview(): Promise<void> {
    const current = store.get(), catalog = currentCatalog(), review = current.review;
    if (current.phase !== "review" || review === null || catalog === null || !sameOrigin(review, origin) || Date.parse(review.validUntilUtc) <= Date.now()) return;
    const control = controlFor(review.intent, catalog);
    if (control === null) return;
    const captured: ReviewOrigin = { ...review, catalog, control };
    store.update({ phase: "confirming", confirmationOrigin: captured, notice: null });
    try {
      await securityMutation.confirm(captured);
      store.update({ phase: "idle", review: null, confirmationOrigin: null, command: null, notice: "Security change confirmed." });
    } catch (error) {
      if (error instanceof SecurityConfirmationFailure && error.outcome === "uncertain")
        store.update({ phase: "uncertain", command: error.command ?? null, notice: "The confirmation outcome is uncertain; retain and recover the original operation." });
      else if (error instanceof SecurityConfirmationFailure && (error.outcome === "stale" || error.outcome === "denied")) {
        void queryClient.invalidateQueries({ queryKey: catalogKey, exact: true });
        store.update({ phase: "idle", review: null, confirmationOrigin: null, command: null,
          notice: `Confirmation ${error.outcome}. The draft is retained; select current choices and request a new review.` });
      }
      else store.update({ phase: "review", notice: error instanceof Error ? error.message : "Confirmation failed. The review is retained." });
    }
  }
  async function recoverReview(): Promise<void> {
    const current = store.get();
    if (current.phase !== "uncertain" || current.confirmationOrigin === null || current.command === null) return;
    store.update({ phase: "recovering" });
    try {
      const result = await securityMutation.recover(current.confirmationOrigin, current.command);
      store.update({ phase: "idle", review: null, confirmationOrigin: null, command: null,
        notice: result === "confirmed" ? "Security change confirmed by recovery." : "The confirmation was rejected; no change was committed." });
    } catch { store.update({ phase: "uncertain", notice: "The confirmation outcome remains unavailable." }); }
  }

  const visibleCatalog = choices.data?.kind === "confirmed" ? choices.data.value : null;
  const liveCatalog = currentCatalog();
  const roleIntent = liveCatalog === null ? null : roleChange(liveCatalog);
  const bindingIntent = liveCatalog === null ? null : bindingChange(liveCatalog);
  const policyIntent = liveCatalog === null ? null : policyChange(liveCatalog);
  const editable = draft.phase === "idle";
  const roleIsBound = draft.role.operation === "delete" && visibleCatalog?.bindings?.some((binding) => binding.roleId === draft.role.id) === true;
  const canReview = (change: SecurityReviewedChange | null) => editable && liveCatalog !== null && change !== null && controlFor(change, liveCatalog) !== null;
  const reviewControl = draft.review !== null && liveCatalog !== null ? controlFor(draft.review.intent, liveCatalog) : null;

  return (
    <Box component="section" aria-labelledby="security-administration-title">
      <Stack spacing={2}>
        <Typography id="security-administration-title" variant="h5">
          Roles and policies
        </Typography>

        {contextReady && choices.isFetching && (
          <Typography role="status">
            {choices.isPending ? "Loading security choices…" : "Refreshing security choices…"}
          </Typography>
        )}

        {(!contextReady || choices.isError || choices.data?.kind === "denied") && (
          <Stack spacing={1} alignItems="flex-start">
            <Alert severity="error">
              {contextReady && !choices.isError && choices.data?.kind === "denied"
                ? "You do not have access to security choices."
                : "Security choices could not be loaded. Configuration actions are unavailable."}
            </Alert>
            <Button
              variant="outlined"
              disabled={!contextReady || choices.isFetching}
              onClick={() => {
                explicitRetry.current = scopeKey;
                void choices.refetch();
              }}
            >
              Retry
            </Button>
          </Stack>
        )}
        <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
          <TextField select label="Scope" value={scopeKind} onChange={(event) => {
            const kind = event.target.value as SecurityScope["kind"];
            setScopeKind(kind); setScopeId(kind === "workspace" ? workspaceId : kind === "project" ? projectId ?? "" : "");
          }}>
            {["workspace", "project", "team", "item"].map((kind) => <MenuItem key={kind} value={kind}>{kind}</MenuItem>)}
          </TextField>
          <TextField label="Scope ID" value={scopeId} disabled={scopeKind === "workspace"} onChange={(event) => setScopeId(event.target.value)} />
          <Button disabled={!scopeId.trim()} onClick={() => setSelectedScope({ kind: scopeKind, resourceId: scopeId.trim() })}>Open scope</Button>
        </Stack>
        <Typography>Current scope: {selectedScope.kind} / {selectedScope.resourceId}</Typography>
        {draft.notice && <Alert severity={draft.phase.includes("uncertain") ? "warning" : "info"}>{draft.notice}</Alert>}
        {draft.phase === "review-uncertain" && <Button onClick={() => store.update({ phase: "idle", notice: null })}>Return to draft</Button>}
        {visibleCatalog !== null && <>
          {!liveCatalog && <Alert severity="warning">The catalog is not current. Refresh it before requesting or confirming a change.</Alert>}
          <Typography variant="h6">Current catalog</Typography>
          <Typography>Roles: {visibleCatalog.roles === undefined ? "Not disclosed" : visibleCatalog.roles.map((role) => `${role.name} (${role.id}, ${role.scope.kind}/${role.scope.resourceId}, revision ${role.revision}; responsibility: ${role.businessRoleId ?? "none"}; capabilities: ${role.capabilityIds?.join(", ") ?? "not disclosed"})`).join("; ") || "None"}</Typography>
          <Typography>Bindings: {visibleCatalog.bindings === undefined ? "Not disclosed" : visibleCatalog.bindings.map((binding) => `${binding.roleId} → ${binding.principalKind} ${binding.principalId} (${binding.scope.kind}/${binding.scope.resourceId})`).join("; ") || "None"}</Typography>
          <Typography>Policies: {visibleCatalog.policies === undefined ? "Not disclosed" : visibleCatalog.policies.map((policy) => `${policy.id} (revision ${policy.revision}; ${policy.settings === undefined ? "settings not disclosed" : JSON.stringify(policy.settings)})`).join("; ") || "None"}</Typography>
          <Typography>Action decisions: {visibleCatalog.controls.map((control) => `${control.action} on ${control.resourceType} ${control.resourceId}: ${control.decision}`).join("; ") || "None"}</Typography>

          <Typography variant="h6">Role change</Typography>
          <TextField select label="Operation" value={draft.role.operation} disabled={!editable} onChange={(event) => store.update({ role: { ...draft.role, operation: event.target.value as DraftState["role"]["operation"] } })}>
            {["create", "update", "delete"].map((value) => <MenuItem key={value} value={value}>{value}</MenuItem>)}
          </TextField>
          {draft.role.operation !== "create" && <TextField select label="Role"
            value={visibleCatalog.roles?.some((entry) => entry.id === draft.role.id && entry.revision === draft.role.revision) ? JSON.stringify([draft.role.id, draft.role.revision]) : ""}
            disabled={!editable} onChange={(event) => {
            const role = visibleCatalog.roles?.find((entry) => JSON.stringify([entry.id, entry.revision]) === event.target.value);
            if (role && role.id === draft.role.id) store.update({ role: { ...draft.role, revision: role.revision } });
            else if (role) store.update({ role: { ...draft.role, id: role.id, revision: role.revision, name: role.name,
              businessRoleId: role.businessRoleId !== null && responsibilities.includes(role.businessRoleId) ? role.businessRoleId as RoleChange["businessRoleId"] : null,
              capabilities: [...(role.capabilityIds ?? [])] } });
          }}>{(visibleCatalog.roles ?? []).map((role) => <MenuItem key={role.id} value={JSON.stringify([role.id, role.revision])}>{role.name} ({role.id})</MenuItem>)}</TextField>}
          {draft.role.operation !== "delete" && <>
            <TextField label="Name" value={draft.role.name} disabled={!editable} onChange={(event) => store.update({ role: { ...draft.role, name: event.target.value } })} />
            <TextField select label="Business responsibility" value={draft.role.businessRoleId ?? ""} disabled={!editable} onChange={(event) => store.update({ role: { ...draft.role, businessRoleId: (event.target.value || null) as RoleChange["businessRoleId"] } })}>
              <MenuItem value="">None</MenuItem>{responsibilities.map((value) => <MenuItem key={value} value={value}>{value}</MenuItem>)}
            </TextField>
            <TextField select label="Capabilities" SelectProps={{ multiple: true }}
              helperText={visibleCatalog.capabilityChoices === undefined ? "Capability choices are not disclosed." : "Select one or more capabilities; the server checks delegation."}
              value={draft.role.capabilities} disabled={!editable || !liveCatalog || visibleCatalog.capabilityChoices === undefined}
              onChange={(event) => {
                const value = event.target.value as unknown;
                if (Array.isArray(value) && value.every((id) => typeof id === "string" && visibleCatalog.capabilityChoices?.includes(id)))
                  store.update({ role: { ...draft.role, capabilities: value } });
              }}>
              {(visibleCatalog.capabilityChoices ?? []).map((id) => <MenuItem key={id} value={id}>{id}</MenuItem>)}
            </TextField>
          </>}
          {roleIsBound && <Alert severity="warning">This role is assigned and cannot be deleted until its bindings are removed.</Alert>}
          <Button variant="outlined" disabled={roleIsBound || !canReview(roleIntent)} onClick={() => void requestReview(roleIntent)}>Review role change</Button>

          <Typography variant="h6">Role binding</Typography>
          <TextField select label="Operation" value={draft.binding.operation} disabled={!editable} onChange={(event) => store.update({ binding: { ...draft.binding, operation: event.target.value as DraftState["binding"]["operation"] } })}>
            <MenuItem value="assign">Assign</MenuItem><MenuItem value="remove">Remove</MenuItem>
          </TextField>
          {draft.binding.operation === "assign" ? <>
            <TextField select label="Role" value={visibleCatalog.roles?.some((entry) => entry.id === draft.binding.roleId && entry.revision === draft.binding.roleRevision) ? JSON.stringify([draft.binding.roleId, draft.binding.roleRevision]) : ""} disabled={!editable} onChange={(event) => {
              const role = visibleCatalog.roles?.find((entry) => JSON.stringify([entry.id, entry.revision]) === event.target.value);
              if (role) store.update({ binding: { ...draft.binding, roleId: role.id, roleRevision: role.revision } });
            }}>{(visibleCatalog.roles ?? []).map((role) => <MenuItem key={role.id} value={JSON.stringify([role.id, role.revision])}>{role.name} ({role.id})</MenuItem>)}</TextField>
            <TextField select label="Principal type" value={draft.binding.principalKind} disabled={!editable} onChange={(event) => store.update({ binding: { ...draft.binding, principalKind: event.target.value as DraftState["binding"]["principalKind"], principalId: "" } })}>
              <MenuItem value="account">Account</MenuItem><MenuItem value="security_group">Security group</MenuItem>
            </TextField>
            <TextField select label="Principal" value={draft.binding.principalId} disabled={!editable} onChange={(event) => store.update({ binding: { ...draft.binding, principalId: event.target.value } })}>
              {draft.binding.principalKind === "account" ? visibleCatalog.principals.map((principal) => <MenuItem key={principal.id} value={principal.id}>{principal.name} ({principal.id})</MenuItem>) : (visibleCatalog.groups ?? []).map((group) => <MenuItem key={group.id} value={group.id}>{group.id}</MenuItem>)}
            </TextField>
          </> : <TextField select label="Binding to remove" value={visibleCatalog.roles?.some((entry) => entry.id === draft.binding.roleId && entry.revision === draft.binding.roleRevision) ? JSON.stringify([draft.binding.roleId, draft.binding.principalKind, draft.binding.principalId, draft.binding.scope]) : ""} disabled={!editable} onChange={(event) => {
            const binding = visibleCatalog.bindings?.find((entry) => JSON.stringify([entry.roleId, entry.principalKind, entry.principalId, entry.scope]) === event.target.value);
            const role = visibleCatalog.roles?.find((entry) => entry.id === binding?.roleId);
            if (binding && role) store.update({ binding: { ...draft.binding, ...binding, roleRevision: role.revision } });
          }}>{(visibleCatalog.bindings ?? []).map((binding) => { const key = JSON.stringify([binding.roleId, binding.principalKind, binding.principalId, binding.scope]); return <MenuItem key={key} value={key}>{binding.roleId} → {binding.principalKind} {binding.principalId} ({binding.scope.kind}/{binding.scope.resourceId})</MenuItem>; })}</TextField>}
          <Button variant="outlined" disabled={!canReview(bindingIntent)} onClick={() => void requestReview(bindingIntent)}>Review binding change</Button>

          <Typography variant="h6">Policy change</Typography>
          <TextField select label="Operation" value={draft.policy.operation} disabled={!editable} onChange={(event) => store.update({ policy: { ...draft.policy, operation: event.target.value as DraftState["policy"]["operation"] } })}>
            {["create", "update", "delete"].map((value) => <MenuItem key={value} value={value}>{value}</MenuItem>)}
          </TextField>
          {draft.policy.operation !== "create" && <TextField select label="Policy"
            value={visibleCatalog.policies?.some((entry) => entry.id === draft.policy.id && entry.revision === draft.policy.revision) ? JSON.stringify([draft.policy.id, draft.policy.revision]) : ""}
            disabled={!editable} onChange={(event) => {
            const policy = visibleCatalog.policies?.find((entry) => JSON.stringify([entry.id, entry.revision]) === event.target.value);
            if (policy && policy.id === draft.policy.id) store.update({ policy: { ...draft.policy, revision: policy.revision } });
            else if (policy) store.update({ policy: { ...draft.policy, id: policy.id, revision: policy.revision,
              deniedCapabilities: policyValues(policy.settings, "deniedCapabilities"), deniedFields: policyValues(policy.settings, "deniedFields", "field"), deniedRelationships: policyValues(policy.settings, "deniedRelationships", "relationship") } });
          }}>{(visibleCatalog.policies ?? []).map((policy) => <MenuItem key={policy.id} value={JSON.stringify([policy.id, policy.revision])}>{policy.id}</MenuItem>)}</TextField>}
          {draft.policy.operation !== "delete" && <>
            <TextField label="Denied capabilities" helperText="Comma or newline separated" multiline value={draft.policy.deniedCapabilities} disabled={!editable} onChange={(event) => store.update({ policy: { ...draft.policy, deniedCapabilities: event.target.value } })} />
            <TextField label="Denied fields" helperText="One action=field per line" multiline value={draft.policy.deniedFields} disabled={!editable} onChange={(event) => store.update({ policy: { ...draft.policy, deniedFields: event.target.value } })} />
            <TextField label="Denied relationships" helperText="One action=relationship per line" multiline value={draft.policy.deniedRelationships} disabled={!editable} onChange={(event) => store.update({ policy: { ...draft.policy, deniedRelationships: event.target.value } })} />
          </>}
          <Button variant="outlined" disabled={!canReview(policyIntent)} onClick={() => void requestReview(policyIntent)}>Review policy change</Button>
        </>}
        <SecurityInspectionPanel key={JSON.stringify([actorId, sessionId, workspaceId])} origin={origin} selectedScope={selectedScope} contextReady={contextReady} />
      </Stack>
      <Dialog open={draft.review !== null && ["review", "confirming", "uncertain", "recovering"].includes(draft.phase)} fullWidth maxWidth="md">
        <DialogTitle>Review security change</DialogTitle>
        <DialogContent>
          <Typography>Review expires: {draft.review?.validUntilUtc}</Typography>
          <Typography component="pre" sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify({ impact: draft.review?.impact, basisRevisions: draft.review?.basisRevisions }, null, 2)}</Typography>
          {reviewExpired && draft.phase === "review" && <Alert severity="warning">This review has expired. Return to the draft and request a new review.</Alert>}
          {draft.notice && <Alert severity="warning">{draft.notice}</Alert>}
        </DialogContent>
        <DialogActions>
          <Button disabled={draft.phase !== "review"} onClick={() => store.update({ phase: "idle", review: null, confirmationOrigin: null, command: null })}>Return to draft</Button>
          {draft.phase === "uncertain" || draft.phase === "recovering" ? <Button disabled={draft.phase !== "uncertain" || draft.command === null} onClick={() => void recoverReview()}>Recover outcome</Button> :
            <Button disabled={draft.phase !== "review" || reviewControl === null || draft.review === null || reviewExpired || Date.parse(draft.review.validUntilUtc) <= Date.now()} onClick={() => void confirmReview()}>Confirm</Button>}
        </DialogActions>
      </Dialog>
    </Box>
  );
}

/*  */
