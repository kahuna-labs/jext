import { MissingSessionCsrfError, SharedApiClient } from "./SharedApiClient";
import type { ApiResponseOutcomeInterpreter } from "./ApiResponseOutcomeInterpreter";
import type { AuthenticatedSessionIdentityBrowserProjection } from "../models/browserProjections";
import type { AccessDecisionBrowserCategory } from "../models/browserTypes";
import type {
  AccountSessionRevocationTransportResponse,
  AccountSessionTransportRow,
  OwnAccountControlProjection,
  OwnAccountPasswordChangeTransportResponse,
  OwnAccountProfileTransportResponse,
  OwnPasswordChangeTransportRequest,
  OwnSessionRevocationControl,
  OwnUsernameChangeTransportRequest,
  RecoveryIssuanceTransportRequest,
  RecoveryOutcomeTransportResponse,
  RecoveryRedemptionTransportRequest,
  SignInTransportRequest,
} from "./accountSchemas";

export type SessionScope =
  | Readonly<{ kind: "own"; actorId: string; accountId: string }>
  | Readonly<{
      kind: "administrative";
      actorId: string;
      workspaceId: string;
      accountId: string;
    }>;

type JsonRequestBody =
  | SignInTransportRequest
  | OwnUsernameChangeTransportRequest
  | OwnPasswordChangeTransportRequest
  | RecoveryIssuanceTransportRequest
  | RecoveryRedemptionTransportRequest;

type RawOutcome = ReturnType<ApiResponseOutcomeInterpreter["interpret"]>;

/** The raw response is retained for existing consumers; `outcome` is decoded. */
export type AccountCallOutcome<T> = RawOutcome & Readonly<{ outcome: T }>;

export type AccountOutcome<T> =
  | Readonly<{ kind: "confirmed"; value: T }>
  | Readonly<{ kind: "denied" | "rejected" | "conflict" | "unavailable" | "uncertain"; value?: T }>;

export type SessionReadOutcome =
  | Readonly<{
      kind: "confirmed";
      session: AuthenticatedSessionIdentityBrowserProjection;
      csrfEvidence: string;
    }>
  | Readonly<{ kind: "confirmed-access-loss" | "unavailable" }>;

export type SignInOutcome =
  | Readonly<{
      kind: "confirmed";
      session: AuthenticatedSessionIdentityBrowserProjection;
      csrfEvidence: string;
    }>
  | Readonly<{ kind: "rejected" | "unavailable" | "uncertain" }>;

type Decoder<T> = (value: unknown) => T | undefined;

class AccountRequestNotDispatched extends Error {}

function wasNotDispatched(error: unknown): boolean {
  return error instanceof MissingSessionCsrfError || error instanceof AccountRequestNotDispatched;
}

function record(value: unknown): Record<string, unknown> | undefined {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined;
}

function nonempty(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function decision(value: unknown): value is AccessDecisionBrowserCategory {
  return value === "allowed" || value === "denied" || value === "unavailable";
}

function sessionIdentity(value: unknown): AuthenticatedSessionIdentityBrowserProjection | undefined {
  const v = record(value);
  return v && nonempty(v.accountId) && nonempty(v.sessionId) && nonempty(v.originatingAttemptId)
    ? { accountId: v.accountId, sessionId: v.sessionId, originatingAttemptId: v.originatingAttemptId }
    : undefined;
}

function profile(value: unknown): OwnAccountProfileTransportResponse | undefined {
  const v = record(value);
  const controls = record(v?.controls);
  return v && nonempty(v.accountId) && typeof v.username === "string" &&
    typeof v.email === "string" && typeof v.revision === "number" &&
    Number.isFinite(v.revision) && controls && decision(controls.username) &&
    decision(controls.passwordChange)
    ? { accountId: v.accountId, username: v.username, email: v.email, revision: v.revision,
        controls: { username: controls.username, passwordChange: controls.passwordChange } }
    : undefined;
}

function passwordResult(value: unknown): OwnAccountPasswordChangeTransportResponse | undefined {
  const v = record(value);
  return v && nonempty(v.accountId) ? { accountId: v.accountId } : undefined;
}

function recoveryResult(value: unknown): RecoveryOutcomeTransportResponse | undefined {
  const v = record(value);
  return v && (v.outcome === "confirmed" || v.outcome === "rejected" || v.outcome === "unavailable")
    ? { outcome: v.outcome } : undefined;
}

function sessionRows(value: unknown): readonly AccountSessionTransportRow[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const rows: AccountSessionTransportRow[] = [];
  const ids = new Set<string>();
  for (const entry of value) {
    const v = record(entry);
    if (!v || !nonempty(v.sessionId) || typeof v.revoked !== "boolean" ||
        !nonempty(v.expiresAtUtc) || !decision(v.revocationDecision) || ids.has(v.sessionId)) return undefined;
    ids.add(v.sessionId);
    rows.push({ sessionId: v.sessionId, revoked: v.revoked, expiresAtUtc: v.expiresAtUtc,
      revocationDecision: v.revocationDecision });
  }
  return rows;
}

function revocation(value: unknown): AccountSessionRevocationTransportResponse | undefined {
  const v = record(value);
  return v && nonempty(v.sessionId) && typeof v.revoked === "boolean"
    ? { sessionId: v.sessionId, revoked: v.revoked } : undefined;
}

async function body<T>(response: Response, decode: Decoder<T>): Promise<T | undefined> {
  try {
    return decode(await response.clone().json());
  } catch {
    return undefined;
  }
}

function evidence(response: Response): string | undefined {
  const token = response.headers.get("X-CSRF-Token");
  const cacheControl = response.headers.get("Cache-Control");
  return nonempty(token) && cacheControl?.split(",").some((part) => part.trim().toLowerCase() === "no-store")
    ? token : undefined;
}

function failedAccount(status: number): AccountOutcome<never> {
  if (status === 401 || status === 403) return { kind: "denied" };
  if (status === 409) return { kind: "conflict" };
  if (status === 503) return { kind: "unavailable" };
  if (status >= 500) return { kind: "uncertain" };
  return { kind: "rejected" };
}

/** Typed boundary for account requests. Authority remains with the server. */
export class AccountSessionInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  private request(path: string, init: RequestInit) {
    return this.client.request(new Request(new URL(path, window.location.origin), init));
  }

  private get(path: string) {
    return this.request(path, { method: "GET", headers: { Accept: "application/json" } });
  }

  private json(path: string, method: "POST" | "PATCH", request: JsonRequestBody) {
    return this.request(path, {
      method,
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
  }

  private sessionListPath(scope: SessionScope): string {
    if (!nonempty(scope.actorId) || !nonempty(scope.accountId) ||
        (scope.kind === "own" && scope.actorId !== scope.accountId) ||
        (scope.kind === "administrative" && !nonempty(scope.workspaceId))) {
      throw new AccountRequestNotDispatched("Invalid session-list scope");
    }
    return scope.kind === "own" ? "/api/account/sessions"
      : `/api/workspaces/${encodeURIComponent(scope.workspaceId)}/accounts/${encodeURIComponent(scope.accountId)}/sessions`;
  }

  private async raw(send: () => Promise<RawOutcome>): Promise<RawOutcome> {
    try {
      return await send();
    } catch (error) {
      // Only explicitly identified pre-dispatch errors establish that no
      // mutation was sent; an unexpected exception may follow dispatch.
      return { kind: "transport-error", error };
    }
  }

  private async account<T>(send: () => Promise<RawOutcome>, decode: Decoder<T>, mutation: boolean): Promise<AccountCallOutcome<AccountOutcome<T>>> {
    const raw = await this.raw(send);
    let outcome: AccountOutcome<T>;
    if (raw.kind === "transport-error") {
      outcome = { kind: mutation && !wasNotDispatched(raw.error) ? "uncertain" : "unavailable" };
    } else if (!raw.response.ok) {
      outcome = failedAccount(raw.status);
      if (!mutation && outcome.kind === "uncertain") outcome = { kind: "unavailable" };
    } else {
      const value = await body(raw.response, decode);
      outcome = value === undefined
        ? { kind: mutation ? "uncertain" : "unavailable" }
        : { kind: "confirmed", value };
    }
    return { ...raw, outcome };
  }

  private async recovery(send: () => Promise<RawOutcome>): Promise<AccountCallOutcome<AccountOutcome<RecoveryOutcomeTransportResponse>>> {
    const result = await this.account(send, recoveryResult, true);
    if (result.outcome.kind !== "confirmed" || result.outcome.value.outcome === "confirmed") return result;
    const value = result.outcome.value;
    return { ...result, outcome: { kind: value.outcome, value } };
  }

  async signIn(request: SignInTransportRequest): Promise<AccountCallOutcome<SignInOutcome>> {
    const attemptId = request.attemptId;
    const raw = await this.raw(() => this.json("/api/session/sign-in", "POST", {
      email: request.email, password: request.password, attemptId,
      ...(request.totp === undefined ? {} : { totp: request.totp }),
    }));
    let outcome: SignInOutcome;
    if (raw.kind === "transport-error") {
      outcome = { kind: wasNotDispatched(raw.error) ? "unavailable" : "uncertain" };
    } else if (raw.status === 503) {
      outcome = { kind: "unavailable" };
    } else if (!raw.response.ok) {
      outcome = { kind: raw.status >= 500 ? "uncertain" : "rejected" };
    } else {
      const session = await body(raw.response, sessionIdentity);
      const csrfEvidence = evidence(raw.response);
      outcome = session && session.originatingAttemptId === attemptId && csrfEvidence
        ? { kind: "confirmed", session, csrfEvidence } : { kind: "uncertain" };
    }
    return { ...raw, outcome };
  }

  async session(): Promise<AccountCallOutcome<SessionReadOutcome>> {
    const raw = await this.raw(() => this.get("/api/session"));
    let outcome: SessionReadOutcome = { kind: "unavailable" };
    if (raw.kind === "http") {
      if (raw.status === 401) {
        outcome = { kind: "confirmed-access-loss" };
      } else if (raw.response.ok) {
        const session = await body(raw.response, sessionIdentity);
        const csrfEvidence = evidence(raw.response);
        if (session && csrfEvidence) outcome = { kind: "confirmed", session, csrfEvidence };
      }
    }
    return { ...raw, outcome };
  }

  readSession(): Promise<AccountCallOutcome<SessionReadOutcome>> {
    return this.session();
  }

  profile(accountId: string) {
    return this.account(() => this.get("/api/account/profile"), (value) => {
      const decoded = profile(value);
      return decoded?.accountId === accountId ? decoded : undefined;
    }, false);
  }

  updateUsername(request: OwnUsernameChangeTransportRequest) {
    const { username, revision } = request;
    return this.account(() => this.json("/api/account/profile", "PATCH", {
      username, revision,
    }), (value) => {
      const decoded = profile(value);
      return decoded?.username === username && decoded.revision > revision ? decoded : undefined;
    }, true);
  }

  passwordChange(request: OwnPasswordChangeTransportRequest) {
    return this.account(() => this.json("/api/account/password-changes", "POST", {
      password: request.password,
    }), passwordResult, true);
  }

  async inspectSessions(scope: SessionScope) {
    const origin = { ...scope };
    const result = await this.account(() => this.get(this.sessionListPath(origin)), sessionRows, false);
    return { ...result, origin };
  }

  revokeSession(scope: SessionScope, sessionId: string) {
    const origin = { ...scope };
    return this.account(() => {
      if (!nonempty(sessionId)) throw new AccountRequestNotDispatched("Invalid session target");
      return this.request(`${this.sessionListPath(origin)}/${encodeURIComponent(sessionId)}`, {
      method: "DELETE", headers: { Accept: "application/json" },
      });
    }, (value) => {
      const decoded = revocation(value);
      return decoded?.sessionId === sessionId && decoded.revoked ? decoded : undefined;
    }, true);
  }

  ["/api/account/recovery-requests"](request: RecoveryIssuanceTransportRequest) {
    return this.recovery(() => this.json("/api/account/recovery-requests", "POST", { email: request.email }));
  }

  ["/api/account/recovery-redemptions"](request: RecoveryRedemptionTransportRequest) {
    return this.recovery(() => this.json("/api/account/recovery-redemptions", "POST", {
      challenge: request.challenge, password: request.password,
    }));
  }
}

/** Bind returned decisions to their original own-account response, never to a grant inferred from visibility. */
export function ownAccountControls(actorId: string, result: AccountCallOutcome<AccountOutcome<OwnAccountProfileTransportResponse>>): OwnAccountControlProjection | undefined {
  if (result.outcome.kind !== "confirmed" || result.outcome.value.accountId !== actorId) return undefined;
  const value = result.outcome.value;
  return { actorId, accountId: value.accountId, profileRevision: value.revision,
    usernameDecision: value.controls.username, passwordDecision: value.controls.passwordChange };
}

export function ownSessionRevocationControls(result: Awaited<ReturnType<AccountSessionInterface["inspectSessions"]>>): readonly OwnSessionRevocationControl[] | undefined {
  if (result.origin.kind !== "own" || result.origin.actorId !== result.origin.accountId || result.outcome.kind !== "confirmed") return undefined;
  const { actorId, accountId } = result.origin;
  return result.outcome.value.map((row) => ({ actorId, accountId, sessionId: row.sessionId, decision: row.revocationDecision }));
}

export function decodeRevocationResult(result: Awaited<ReturnType<AccountSessionInterface["revokeSession"]>>): AccountOutcome<AccountSessionRevocationTransportResponse> {
  return result.outcome;
}

export function decodeSessionResult(result: Awaited<ReturnType<AccountSessionInterface["readSession"]>>): SessionReadOutcome {
  return result.outcome;
}
