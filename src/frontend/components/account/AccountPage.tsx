import * as React from "react";
import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { AccountSessionInterface } from "../../api/AccountSessionInterface";
import type { AccountOutcome } from "../../api/AccountSessionInterface";
import { AccountRequestFailure, AccountRequestMutation } from "../../mutations/AccountRequestMutation";
import type { AccountRequestVariables, PasswordOrigin, UsernameOrigin } from "../../mutations/AccountRequestMutation";
import { AccountSessionActionMutation, sessionActionFailureMessage } from "../../mutations/AccountSessionActionMutation";
import { useCommittedSession } from "../../mutations/AccountSignInMutation";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import { sessionCoordinatorBindingStore } from "../../contracts/dependencyInjection";
import { accountQueryKeys } from "../../queries/QueryClient";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import type {
  AccountSessionTransportRow,
  OwnAccountProfileTransportResponse,
  OwnAccountPasswordChangeTransportResponse,
} from "../../api/accountSchemas";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../../models/browserProjections";

type AccountPageProps = {
  context: Pick<
    AcceptedWorkspaceDeliveryContextBrowserProjection,
    "actorId" | "sessionId"
  >;
};

type AccountScope = Readonly<{
  actorId: string;
  accountId: string;
  sessionId: string;
}>;

const automaticReads = new RemoteCallCoordinationGuard();

function profileKey(scope: AccountScope) {
  return ["profile", scope.actorId, scope.accountId] as const;
}

export function ownSessionListQueryKey(actorId: string, accountId: string) {
  return accountQueryKeys.sessions(actorId, accountId);
}

function sessionsKey(scope: AccountScope) {
  return ownSessionListQueryKey(scope.actorId, scope.accountId);
}

function automaticRead<T>(
  scope: AccountScope,
  requestIdentity: string,
  read: () => Promise<T>,
): Promise<T> {
  const contextId = JSON.stringify([scope.actorId, scope.sessionId]);
  const pending = automaticReads.dispatchAutomatic(
    contextId,
    requestIdentity,
    read,
  );
  if (pending === null) {
    throw new Error("A matching account read is already in progress");
  }
  return pending;
}

async function readProfile(
  api: AccountSessionInterface,
  scope: AccountScope,
): Promise<OwnAccountProfileTransportResponse> {
  const { outcome } = await api.profile(scope.accountId);
  if (outcome.kind !== "confirmed") {
    throw new AccountRequestFailure(outcome.kind);
  }
  return outcome.value;
}

async function readSessions(
  api: AccountSessionInterface,
  scope: AccountScope,
): Promise<readonly AccountSessionTransportRow[]> {
  const result = await api.inspectSessions({
    kind: "own",
    actorId: scope.actorId,
    accountId: scope.accountId,
  });
  if (result.outcome.kind !== "confirmed") {
    throw new AccountRequestFailure(result.outcome.kind);
  }
  if (result.origin.kind !== "own" || result.origin.actorId !== scope.actorId ||
      result.origin.accountId !== scope.accountId || scope.actorId !== scope.accountId) {
    throw new Error("Session-list response does not match its own-account scope");
  }
  return result.outcome.value;
}

function requireMatchingProfile(
  profile: OwnAccountProfileTransportResponse,
  scope: AccountScope,
): OwnAccountProfileTransportResponse {
  if (
    scope.actorId !== scope.accountId ||
    profile.accountId !== scope.accountId
  ) {
    throw new Error("Profile response does not match its own-account scope");
  }
  return profile;
}

export function AccountPage({ context }: AccountPageProps) {
  return (
    <AccountPageScope
      key={JSON.stringify([context.actorId, context.sessionId])}
      context={context}
    />
  );
}

function AccountPageScope({ context }: AccountPageProps) {
  const scope = React.useMemo<AccountScope>(
    () => ({
      actorId: context.actorId,
      accountId: context.actorId,
      sessionId: context.sessionId,
    }),
    [context.actorId, context.sessionId],
  );
  const api = React.useMemo(() => new AccountSessionInterface(), []);
  const queryClient = useQueryClient();
  const acceptedContext = UseWorkspaceUiStore((state) => state.acceptedContext);
  const committedSession = useCommittedSession();
  const binding = React.useSyncExternalStore(
    sessionCoordinatorBindingStore.subscribe,
    sessionCoordinatorBindingStore.getSnapshot,
    () => null,
  );
  const matchingBinding = binding !== null && committedSession !== null &&
    binding.session.accountId === scope.actorId && binding.session.sessionId === scope.sessionId &&
    committedSession.accountId === binding.session.accountId && committedSession.sessionId === binding.session.sessionId &&
    committedSession.originatingAttemptId === binding.session.originatingAttemptId ? binding : null;
  const [sessionsEnabled, setSessionsEnabled] = React.useState(false);
  const [formOpen, setFormOpen] = React.useState(true);
  const [confirmClose, setConfirmClose] = React.useState(false);
  const [profileRetryFailed, setProfileRetryFailed] = React.useState(false);
  const [profileNeedsRefresh, setProfileNeedsRefresh] = React.useState(false);
  const [sessionsRetryFailed, setSessionsRetryFailed] = React.useState(false);
  const [sessionActionNeedsRefresh, setSessionActionNeedsRefresh] = React.useState(false);
  const [revokingSession, setRevokingSession] = React.useState<string | null>(null);
  const [sessionActionFeedback, setSessionActionFeedback] = React.useState<{ severity: "success" | "warning"; message: string } | null>(null);
  const sessionActionPending = React.useRef(false);

  const usernameForm = useForm<{ username: string }>({
    defaultValues: { username: "" },
  });
  const passwordForm = useForm<{ password: string }>({
    defaultValues: { password: "" },
  });
  const usernameDirty = usernameForm.formState.isDirty;
  const resetUsername = usernameForm.reset;
  const mounted = React.useRef(true);
  const preserveUsernameDraft = React.useRef(false);
  const activeRequests = React.useRef<{ username: string | null; password: string | null }>({
    username: null, password: null,
  });
  const passwordInput = React.useRef<{ requestId: string; password: string } | null>(null);
  const usernameFormVersion = React.useRef(0);
  const submittedUsernameVersion = React.useRef<{ requestId: string; version: number } | null>(null);
  const passwordEditVersion = React.useRef(0);
  const submittedPasswordVersion = React.useRef<{ requestId: string; version: number } | null>(null);
  type Feedback = "pending" | "confirmed" | "confirmedWithNewerDraft" | "denied" | "rejected" | "conflict" | "unavailable" | "uncertain" | "stale" | null;
  const [usernameFeedback, setUsernameFeedback] = React.useState<Feedback>(null);
  const [passwordFeedback, setPasswordFeedback] = React.useState<Feedback>(null);
  const [accountRequest] = React.useState(() => new AccountRequestMutation({
    username: reconcileUsername, password: reconcilePassword,
  }));

  React.useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      passwordInput.current = null;
      submittedUsernameVersion.current = null;
      submittedPasswordVersion.current = null;
      void queryClient.cancelQueries({ queryKey: profileKey(scope), exact: true });
      void queryClient.cancelQueries({ queryKey: sessionsKey(scope), exact: true });
      automaticReads.clearContext(JSON.stringify([scope.actorId, scope.sessionId]));
    };
  }, [queryClient, scope]);

  function failureFeedback(reason: unknown): Exclude<Feedback, null | "pending" | "confirmed" | "confirmedWithNewerDraft" | "stale"> {
    return reason instanceof AccountRequestFailure ? reason.kind : "uncertain";
  }

  function currentOrigin(origin: PasswordOrigin, kind: "username" | "password"): boolean {
    return mounted.current && origin.actorId === scope.actorId && origin.accountId === scope.accountId &&
      origin.actorId === origin.accountId && activeRequests.current[kind] === origin.requestId;
  }

  async function reconcileUsername(result: PromiseSettledResult<OwnAccountProfileTransportResponse>, origin: UsernameOrigin): Promise<void> {
    if (!currentOrigin(origin, "username")) return;
    if (result.status === "rejected") {
      activeRequests.current.username = null;
      const submitted = submittedUsernameVersion.current;
      submittedUsernameVersion.current = null;
      preserveUsernameDraft.current = submitted?.version === usernameFormVersion.current ||
        usernameForm.getFieldState("username").isDirty;
      const failure = failureFeedback(result.reason);
      if (failure === "conflict") setProfileNeedsRefresh(true);
      setUsernameFeedback(failure);
      return;
    }

    // A read started before confirmation cannot replace the committed revision.
    const cancelled = queryClient.cancelQueries({ queryKey: profileKey(scope), exact: true });
    automaticReads.clearAutomaticCycle(
      JSON.stringify([scope.actorId, scope.sessionId]), JSON.stringify(profileKey(scope)),
    );
    await cancelled;
    if (!currentOrigin(origin, "username")) return;
    activeRequests.current.username = null;
    const submitted = submittedUsernameVersion.current;
    submittedUsernameVersion.current = null;
    const confirmed = result.value;
    const cached = queryClient.getQueryData<OwnAccountProfileTransportResponse>(profileKey(scope));
    if (cached !== undefined && cached.revision > confirmed.revision) {
      preserveUsernameDraft.current = submitted?.version === usernameFormVersion.current ||
        usernameForm.getFieldState("username").isDirty;
      setProfileNeedsRefresh(true);
      setUsernameFeedback("stale");
    } else {
      const sameForm = submitted?.requestId === origin.requestId && submitted.version === usernameFormVersion.current;
      const unchanged = sameForm && usernameForm.getValues("username") === origin.username;
      const newerDraft = sameForm ? !unchanged : usernameForm.getFieldState("username").isDirty;
      preserveUsernameDraft.current = newerDraft;
      queryClient.setQueryData(profileKey(scope), confirmed);
      if (unchanged) usernameForm.reset({ username: confirmed.username });
      setUsernameFeedback(newerDraft ? "confirmedWithNewerDraft" : "confirmed");
    }
    void queryClient.invalidateQueries({ queryKey: profileKey(scope), exact: true });
  }

  function reconcilePassword(result: PromiseSettledResult<OwnAccountPasswordChangeTransportResponse>, origin: PasswordOrigin): void {
    if (!currentOrigin(origin, "password")) return;
    activeRequests.current.password = null;
    const submitted = submittedPasswordVersion.current;
    submittedPasswordVersion.current = null;
    if (result.status === "rejected") {
      setPasswordFeedback(failureFeedback(result.reason));
      return;
    }
    const unchanged = submitted?.requestId === origin.requestId && submitted.version === passwordEditVersion.current;
    if (unchanged) passwordForm.reset({ password: "" });
    setPasswordFeedback(unchanged || passwordForm.getValues("password") === "" ? "confirmed" : "confirmedWithNewerDraft");
    void queryClient.invalidateQueries({ queryKey: profileKey(scope), exact: true });
  }

  type UsernameVariables = Extract<AccountRequestVariables, { kind: "username" }>;
  type PasswordVariables = Extract<AccountRequestVariables, { kind: "password" }>;
  const usernameMutation = useMutation<AccountOutcome<OwnAccountProfileTransportResponse>, Error, UsernameVariables>({
    mutationFn: ({ origin }) => api.updateUsername({ username: origin.username, revision: origin.revision }).then((result) => result.outcome),
    onSettled: (data, error, variables, onMutateResult, context) =>
      accountRequest.onSettled(data, error, variables, onMutateResult, context),
    retry: false, gcTime: 0,
  });
  const passwordMutation = useMutation<AccountOutcome<OwnAccountPasswordChangeTransportResponse>, Error, PasswordVariables>({
    mutationFn: ({ origin }) => {
      const input = passwordInput.current;
      passwordInput.current = null;
      if (input === null || input.requestId !== origin.requestId) {
        throw new Error("Password request input is unavailable");
      }
      return api.passwordChange({ password: input.password }).then((result) => result.outcome);
    },
    onSettled: (data, error, variables, onMutateResult, context) =>
      accountRequest.onSettled(data, error, variables, onMutateResult, context),
    retry: false, gcTime: 0,
  });

  const loadProfile = React.useCallback(async () => {
    const profile = await readProfile(api, scope);
    return requireMatchingProfile(profile, scope);
  }, [api, scope]);

  const loadSessions = React.useCallback(
    () => readSessions(api, scope),
    [api, scope],
  );

  const profileQuery = useQuery({
    queryKey: profileKey(scope),
    queryFn: () =>
      automaticRead(scope, JSON.stringify(profileKey(scope)), loadProfile),
    retry: false,
  });

  const sessionsQuery = useQuery({
    queryKey: sessionsKey(scope),
    queryFn: () =>
      automaticRead(scope, JSON.stringify(sessionsKey(scope)), loadSessions),
    enabled: sessionsEnabled,
    retry: false,
  });

  const profile =
    profileQuery.data === undefined
      ? undefined
      : requireMatchingProfile(profileQuery.data, scope);

  React.useEffect(() => {
    if (profile !== undefined && !usernameDirty && activeRequests.current.username === null && !preserveUsernameDraft.current) {
      resetUsername({ username: profile.username });
    }
  }, [profile, resetUsername, usernameDirty]);

  React.useEffect(() => {
    if (profileQuery.isSuccess) {
      setProfileRetryFailed(false);
    }
  }, [profileQuery.isSuccess, profileQuery.dataUpdatedAt]);

  React.useEffect(() => {
    if (sessionsQuery.isSuccess) {
      setSessionsRetryFailed(false);
    }
  }, [sessionsQuery.isSuccess, sessionsQuery.dataUpdatedAt]);

  async function refreshProfile(): Promise<void> {
    setProfileRetryFailed(false);
    try {
      await queryClient.fetchQuery({
        queryKey: profileKey(scope),
        queryFn: loadProfile,
        staleTime: 0,
        retry: false,
      });
      setProfileNeedsRefresh(false);
    } catch {
      setProfileRetryFailed(true);
    }
  }

  function sessions(): void {
    if (sessionActionPending.current) return;
    setSessionsRetryFailed(false);
    const request = queryClient.fetchQuery({
      queryKey: sessionsKey(scope),
      queryFn: loadSessions,
      staleTime: 0,
      retry: false,
    });
    setSessionsEnabled(true);
    void request.then(() => {
      if (mounted.current) {
        setSessionActionNeedsRefresh(false);
        setSessionActionFeedback(null);
      }
    }).catch(() => {
      if (mounted.current) setSessionsRetryFailed(true);
    });
  }

  function revokeSession(sessionId: string): void {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const currentBinding = sessionCoordinatorBindingStore.getSnapshot();
    const list = queryClient.getQueryState<readonly AccountSessionTransportRow[]>(sessionsKey(scope));
    const row = list?.data?.find((item) => item.sessionId === sessionId);
    if (sessionActionPending.current || matchingBinding === null || currentBinding !== matchingBinding ||
        current === null || current.actorId !== scope.actorId || current.sessionId !== scope.sessionId ||
        !sessionsEnabled || sessionsRetryFailed || sessionActionNeedsRefresh || list?.status !== "success" || list.fetchStatus !== "idle" ||
        list.isInvalidated || row === undefined || row.revoked || row.revocationDecision !== "allowed") return;

    sessionActionPending.current = true;
    setRevokingSession(sessionId);
    setSessionActionFeedback(null);
    const action = new AccountSessionActionMutation(queryClient, matchingBinding.coordinator, api);
    void action.revoke({ actorId: scope.actorId, accountId: scope.accountId, sessionId,
      listKind: "own", browserSessionId: scope.sessionId, workspaceId: current.workspaceId }).then(() => {
      if (mounted.current && sessionCoordinatorBindingStore.getSnapshot() === matchingBinding) {
        setSessionActionFeedback({ severity: "success", message: "Session revocation confirmed. Check the session list for updates." });
      }
    }).catch((error: unknown) => {
      if (mounted.current && sessionCoordinatorBindingStore.getSnapshot() === matchingBinding) {
        setSessionActionNeedsRefresh(true);
        setSessionActionFeedback({ severity: "warning", message: sessionActionFailureMessage(error) });
      }
    }).finally(() => {
      sessionActionPending.current = false;
      if (mounted.current) setRevokingSession(null);
    });
  }

  function username(values: { username: string }): void {
    if (activeRequests.current.username !== null || profile === undefined ||
        profileQuery.isFetching || profileQuery.isError || profileRetryFailed || profileNeedsRefresh ||
        profile.controls.username !== "allowed") return;
    const origin: UsernameOrigin = {
      requestId: crypto.randomUUID(), actorId: scope.actorId, accountId: scope.accountId,
      revision: profile.revision, username: values.username,
    };
    activeRequests.current.username = origin.requestId;
    submittedUsernameVersion.current = { requestId: origin.requestId, version: usernameFormVersion.current };
    setUsernameFeedback("pending");
    usernameMutation.mutate({ kind: "username", origin });
  }

  function password(values: { password: string }): void {
    if (activeRequests.current.password !== null || profile === undefined ||
        profileQuery.isFetching || profileQuery.isError || profileRetryFailed || profileNeedsRefresh ||
        profile.controls.passwordChange !== "allowed") return;
    const origin: PasswordOrigin = {
      requestId: crypto.randomUUID(), actorId: scope.actorId, accountId: scope.accountId,
    };
    activeRequests.current.password = origin.requestId;
    passwordInput.current = { requestId: origin.requestId, password: values.password };
    submittedPasswordVersion.current = { requestId: origin.requestId, version: passwordEditVersion.current };
    setPasswordFeedback("pending");
    passwordMutation.mutate({ kind: "password", origin });
  }

  function feedbackMessage(feedback: Feedback): string | null {
    switch (feedback) {
      case "pending": return "Request in progress.";
      case "confirmed": return "Change confirmed.";
      case "confirmedWithNewerDraft": return "Submitted change confirmed; newer edits are unsaved.";
      case "conflict": return "The profile changed. Refresh it before trying again.";
      case "denied": return "The change was not permitted.";
      case "rejected": return "The change was rejected.";
      case "unavailable": return "The service is unavailable; the change is not confirmed.";
      case "uncertain": return "The change could not be confirmed.";
      case "stale": return "A newer profile is available; refresh before editing.";
      default: return null;
    }
  }

  const usernameControlAllowed = profile !== undefined && !profileQuery.isFetching && !profileQuery.isError && !profileRetryFailed && !profileNeedsRefresh && profile.controls.username === "allowed";
  const passwordControlAllowed = profile !== undefined && !profileQuery.isFetching && !profileQuery.isError && !profileRetryFailed && !profileNeedsRefresh && profile.controls.passwordChange === "allowed";
  const { ref: usernameRef, ...usernameField } = usernameForm.register("username", {
    required: "Enter a username", validate: (value) => value.trim().length > 0 || "Enter a username",
  });
  const { ref: passwordRef, ...passwordField } = passwordForm.register("password", {
    required: "Enter a replacement password", validate: (value) => value.trim().length > 0 || "Enter a replacement password",
  });

  function dismissForm(): void {
    usernameFormVersion.current += 1;
    passwordEditVersion.current += 1;
    preserveUsernameDraft.current = false;
    usernameForm.reset({ username: profile?.username ?? "" });
    passwordForm.reset({ password: "" });
    if (activeRequests.current.username === null) setUsernameFeedback(null);
    if (activeRequests.current.password === null) setPasswordFeedback(null);
    setFormOpen(false);
  }

  function closeForm(): void {
    if (
      usernameForm.formState.isDirty ||
      passwordForm.formState.isDirty ||
      usernameForm.formState.isSubmitting ||
      passwordForm.formState.isSubmitting ||
      usernameMutation.isPending || passwordMutation.isPending
    ) {
      setConfirmClose(true);
      return;
    }
    dismissForm();
  }

  return (
    <Box component="section" aria-labelledby="account-page-title" sx={{ p: 2 }}>
      <Stack spacing={2}>
        <Typography id="account-page-title" variant="h5">
          Account
        </Typography>

        {profileQuery.isFetching && (
          <Typography role="status">Loading profile…</Typography>
        )}
        {(profileQuery.isError || profileRetryFailed) && (
          <Alert severity="warning">
            The profile could not be refreshed. Any displayed profile may be
            stale.
          </Alert>
        )}
        {profileNeedsRefresh && <Alert severity="warning">Refresh the profile before making another change.</Alert>}
        <Box>
          <Button
            onClick={() => void refreshProfile()}
            disabled={profileQuery.isFetching}
          >
            Refresh profile
          </Button>
        </Box>

        {formOpen ? (
          <Stack spacing={2}>
            {profile !== undefined && (
              <Box component="form" onSubmit={usernameForm.handleSubmit(username)}>
                <Stack spacing={1}>
                  <TextField label="Username" {...usernameField} inputRef={usernameRef}
                    onChange={(event) => {
                      setUsernameFeedback((current) => current === "pending" ? current : null);
                      void usernameField.onChange(event);
                    }}
                    InputProps={{ readOnly: !usernameControlAllowed }}
                    error={Boolean(usernameForm.formState.errors.username)}
                    helperText={usernameForm.formState.errors.username?.message} />
                  <TextField label="Email" value={profile.email} InputProps={{ readOnly: true }} />
                  <Box><Button type="submit" disabled={!usernameControlAllowed || usernameMutation.isPending}>Save username</Button></Box>
                  {usernameFeedback !== null && <Alert severity={(usernameFeedback === "confirmed" || usernameFeedback === "confirmedWithNewerDraft") ? "success" : usernameFeedback === "pending" ? "info" : "warning"} role="status">{feedbackMessage(usernameFeedback)}</Alert>}
                </Stack>
              </Box>
            )}
            <Box component="form" onSubmit={passwordForm.handleSubmit(password)}>
              <Stack spacing={1}>
                <TextField label="Replacement password" type="password" autoComplete="new-password"
                  {...passwordField} inputRef={passwordRef} disabled={!passwordControlAllowed}
                  onChange={(event) => {
                    passwordEditVersion.current += 1;
                    setPasswordFeedback((current) => current === "pending" ? current : null);
                    void passwordField.onChange(event);
                  }}
                  error={Boolean(passwordForm.formState.errors.password)}
                  helperText={passwordForm.formState.errors.password?.message} />
                <Box><Button type="submit" disabled={!passwordControlAllowed || passwordMutation.isPending}>Change password</Button></Box>
                {passwordFeedback !== null && <Alert severity={(passwordFeedback === "confirmed" || passwordFeedback === "confirmedWithNewerDraft") ? "success" : passwordFeedback === "pending" ? "info" : "warning"} role="status">{feedbackMessage(passwordFeedback)}</Alert>}
              </Stack>
            </Box>
            <Box>
              <Button onClick={closeForm}>Close account form</Button>
            </Box>
          </Stack>
        ) : (
          <Box>
            <Button onClick={() => setFormOpen(true)}>Open account form</Button>
          </Box>
        )}

        <Box component="section" aria-labelledby="account-sessions-title">
          <Stack spacing={1}>
            <Typography id="account-sessions-title" variant="h6">
              Sessions
            </Typography>
            <Box>
              <Button onClick={sessions} disabled={sessionsQuery.isFetching || revokingSession !== null}>
                {sessionsEnabled ? "Refresh sessions" : "Show sessions"}
              </Button>
            </Box>
            {sessionsEnabled && sessionsQuery.isFetching && (
              <Typography role="status">Loading sessions…</Typography>
            )}
            {sessionsEnabled &&
              (sessionsQuery.isError || sessionsRetryFailed) && (
                <Alert severity="warning">
                  Sessions could not be refreshed. Any displayed sessions may
                  be stale.
                </Alert>
              )}
            {sessionsEnabled && sessionsQuery.data !== undefined && (
              <>
                {sessionActionFeedback !== null && <Alert role="status" severity={sessionActionFeedback.severity}>{sessionActionFeedback.message}</Alert>}
                {sessionsQuery.data.length === 0 ? (
                  <Typography>No sessions returned.</Typography>
                ) : (
                  sessionsQuery.data.map((session) => (
                    <Box
                      key={session.sessionId}
                      sx={{ border: 1, borderColor: "divider", p: 1 }}
                    >
                      <Typography>Session: {session.sessionId}</Typography>
                      <Typography>
                        Status: {session.revoked ? "Revoked" : "Not revoked"}
                      </Typography>
                      <Typography>Expires: {session.expiresAtUtc}</Typography>
                      <Button onClick={() => revokeSession(session.sessionId)}
                        disabled={matchingBinding === null || acceptedContext === null ||
                          acceptedContext.actorId !== scope.actorId || acceptedContext.sessionId !== scope.sessionId ||
                          sessionsQuery.fetchStatus !== "idle" || sessionsQuery.isError || sessionsRetryFailed || sessionActionNeedsRefresh ||
                          revokingSession !== null || session.revoked || session.revocationDecision !== "allowed"}>
                        {revokingSession === session.sessionId ? "Revoking…" : "Revoke session"}
                      </Button>
                    </Box>
                  ))
                )}
              </>
            )}
          </Stack>
        </Box>
      </Stack>

      <Dialog open={confirmClose} onClose={() => setConfirmClose(false)}>
        <DialogTitle>Close account form?</DialogTitle>
        <DialogContent>
          Unsaved input will be discarded. Closing does not confirm or undo a
          pending request.
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmClose(false)}>Keep editing</Button>
          <Button
            onClick={() => {
              setConfirmClose(false);
              dismissForm();
            }}
          >
            Close and discard
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
