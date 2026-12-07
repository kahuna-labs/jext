import { ApiResponseOutcomeInterpreter, RequestTransportError } from "./ApiResponseOutcomeInterpreter";
import { RemoteCallCoordinationGuard } from "./RemoteCallCoordinationGuard";
import { recoverableOperationKindsByRoute, validateCanonicalIntentDates } from "./recoverableCommandContracts";
import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";
import type { ConfirmedSessionCsrfEvidence } from "./accountContracts";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

type RequestOutcome = ReturnType<ApiResponseOutcomeInterpreter["interpret"]>;

// Shared by request-scoped client instances; never stored in query data.
let confirmedSessionCsrf: ConfirmedSessionCsrfEvidence | null = null;

export class MissingSessionCsrfError extends Error {
  constructor() {
    super("Confirmed session-bound CSRF evidence is unavailable");
  }
}

/** Called only after a session read matches the committed browser identity. */
export function acceptConfirmedSessionCsrf(evidence: ConfirmedSessionCsrfEvidence): void {
  if (!evidence.accountId || !evidence.sessionId || !evidence.csrfToken) throw new TypeError("Invalid session CSRF evidence");
  confirmedSessionCsrf = { ...evidence };
}

/** An obsolete loss or disposal must not clear a newer session's evidence. */
export function clearConfirmedSessionCsrf(sessionId: string): void {
  if (confirmedSessionCsrf?.sessionId === sessionId) confirmedSessionCsrf = null;
}

export type DispatchOrigin =
  | Readonly<{ kind: "automatic"; contextId: string; requestIdentity: string }>
  | Readonly<{ kind: "explicit" }>
  | Readonly<{ kind: "recovery" }>;

const sharedDispatchGuard = new RemoteCallCoordinationGuard();

const recoverableRoutes: readonly Readonly<{
  method: string;
  pattern: RegExp;
  family: keyof typeof recoverableOperationKindsByRoute;
  scopeKeys: readonly ("workspaceId" | "projectId" | "sprintId" | "taskId" | "reviewId")[];
}>[] = [
  {
    method: "POST",
    pattern: /^\/api\/workspaces\/([^/]+)\/planning\/proposal-commands$/,
    family: "proposal",
    scopeKeys: ["workspaceId"],
  },
  {
    method: "POST",
    pattern: /^\/api\/workspaces\/([^/]+)\/security\/reviews\/([^/]+)\/confirm$/,
    family: "securityConfirmation",
    scopeKeys: ["workspaceId", "reviewId"],
  },
  {
    method: "POST",
    pattern: /^\/api\/workspaces\/([^/]+)\/projects\/([^/]+)\/sprints$/,
    family: "sprintCreate",
    scopeKeys: ["workspaceId", "projectId"],
  },
  {
    method: "PATCH",
    pattern: /^\/api\/workspaces\/([^/]+)\/projects\/([^/]+)\/sprints\/([^/]+)$/,
    family: "sprintEdit",
    scopeKeys: ["workspaceId", "projectId", "sprintId"],
  },
  {
    method: "POST",
    pattern: /^\/api\/workspaces\/([^/]+)\/projects\/([^/]+)\/sprints\/([^/]+)\/transitions$/,
    family: "sprintTransition",
    scopeKeys: ["workspaceId", "projectId", "sprintId"],
  },
  {
    method: "PUT",
    pattern: /^\/api\/workspaces\/([^/]+)\/projects\/([^/]+)\/sprints\/([^/]+)\/point-capacity$/,
    family: "sprintPointCapacity",
    scopeKeys: ["workspaceId", "projectId", "sprintId"],
  },
  {
    method: "POST",
    pattern: /^\/api\/workspaces\/([^/]+)\/projects\/([^/]+)\/sprints\/([^/]+)\/story-admissions$/,
    family: "storyAdmission",
    scopeKeys: ["workspaceId", "projectId", "sprintId"],
  },
  {
    method: "POST",
    pattern: /^\/api\/workspaces\/([^/]+)\/projects\/([^/]+)\/sprints\/([^/]+)\/story-removals$/,
    family: "storyRemoval",
    scopeKeys: ["workspaceId", "projectId", "sprintId"],
  },
  {
    method: "POST",
    pattern: /^\/api\/workspaces\/([^/]+)\/projects\/([^/]+)\/sprints\/([^/]+)\/tasks\/([^/]+)\/execution$/,
    family: "taskExecution",
    scopeKeys: ["workspaceId", "projectId", "sprintId", "taskId"],
  },
];

function isRecoveryRequest(method: string, pathname: string): boolean {
  if (method !== "GET") {
    return false;
  }

  return (
    /^\/api\/workspaces\/[^/]+\/operation-outcomes\/[^/]+\/[^/]+$/.test(
      pathname,
    ) ||
    /^\/api\/workspaces\/[^/]+\/projects\/[^/]+\/sprints\/[^/]+\/tasks\/[^/]+\/execution-outcomes\/[^/]+$/.test(
      pathname,
    )
  );
}

function isPublicMutation(method: string, pathname: string): boolean {
  return (
    method === "POST" &&
    (pathname === "/api/session/sign-in" ||
      pathname === "/api/account/recovery-requests" ||
      pathname === "/api/account/recovery-redemptions")
  );
}

function isMutation(method: string): boolean {
  return method !== "GET" && method !== "HEAD" && method !== "OPTIONS";
}

function isSessionInspection(method: string, pathname: string): boolean {
  return method === "GET" && (
    pathname === "/api/account/sessions" ||
    /^\/api\/workspaces\/[^/]+\/accounts\/[^/]+\/sessions$/.test(pathname)
  );
}

function validateUnicode(value: string): void {
  for (let index = 0; index < value.length; index += 1) {
    const unit = value.charCodeAt(index);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) {
        throw new TypeError("JSON strings must not contain unpaired surrogates");
      }
      index += 1;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) {
      throw new TypeError("JSON strings must not contain unpaired surrogates");
    }
  }
}

function encodeJsonString(value: string): string {
  validateUnicode(value);
  const encoded = JSON.stringify(value);
  if (encoded === undefined) {
    throw new TypeError("String cannot be serialized as JSON");
  }
  return encoded;
}

function canonicalizeJson(value: unknown, ancestors: Set<object>): string {
  if (value === null) {
    return "null";
  }

  switch (typeof value) {
    case "boolean":
      return value ? "true" : "false";
    case "string":
      return encodeJsonString(value);
    case "number": {
      if (!Number.isFinite(value)) {
        throw new TypeError("JSON numbers must be finite");
      }
      const encoded = JSON.stringify(value);
      if (encoded === undefined) {
        throw new TypeError("Number cannot be serialized as JSON");
      }
      // The server's RFC 8785 parser rejects integer JSON literals outside
      // the interoperable integer range, even when JavaScript rounded them.
      if (Number.isInteger(value) && !Number.isSafeInteger(value) && !/[eE]/.test(encoded)) {
        throw new TypeError("JSON integer is outside the interoperable range");
      }
      return encoded;
    }
    case "object":
      break;
    default:
      throw new TypeError("Unsupported JSON value");
  }

  if (ancestors.has(value)) {
    throw new TypeError("JSON values cannot be cyclic");
  }
  if (Object.getOwnPropertySymbols(value).length !== 0) {
    throw new TypeError("JSON objects cannot have symbol properties");
  }

  ancestors.add(value);
  try {
    if (Array.isArray(value)) {
      const entries: string[] = [];
      for (let index = 0; index < value.length; index += 1) {
        if (!Object.prototype.hasOwnProperty.call(value, index)) {
          throw new TypeError("JSON arrays cannot contain holes");
        }
        const descriptor = Object.getOwnPropertyDescriptor(value, String(index));
        if (descriptor === undefined || !("value" in descriptor)) {
          throw new TypeError("JSON array entries must contain values");
        }
        entries.push(canonicalizeJson(descriptor.value, ancestors));
      }
      return `[${entries.join(",")}]`;
    }

    const prototype = Object.getPrototypeOf(value);
    if (prototype !== Object.prototype && prototype !== null) {
      throw new TypeError("JSON objects must be plain objects");
    }

    const entries: string[] = [];
    for (const key of Object.keys(value).sort()) {
      const descriptor = Object.getOwnPropertyDescriptor(value, key);
      if (descriptor === undefined || !("value" in descriptor)) {
        throw new TypeError("JSON object properties must contain values");
      }
      const propertyValue: unknown = descriptor.value;
      entries.push(
        `${encodeJsonString(key)}:${canonicalizeJson(propertyValue, ancestors)}`,
      );
    }
    return `{${entries.join(",")}}`;
  } finally {
    ancestors.delete(value);
  }
}

async function envelopeDigest(canonical: string): Promise<string> {
  const bytes = new TextEncoder().encode(canonical);
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  return `sha256=${hex}`;
}

/** Use the same RFC 8785 serialization and digest as recoverable dispatch. */
export async function digestRecoverableEnvelope(
  envelope: RecoverableCommandBrowserValue["envelope"],
): Promise<string> {
  return envelopeDigest(canonicalizeJson(envelope, new Set<object>()));
}

export class SharedApiClient {
  constructor(
    private readonly interpreter = new ApiResponseOutcomeInterpreter(),
    private readonly guard = sharedDispatchGuard,
  ) {}

  /** Correlates a captured origin with the accepted context and its session evidence. */
  isCurrentConfirmedContext(origin: Readonly<{
    actorId: string;
    sessionId: string;
    workspaceId: string;
  }>): boolean {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    return current !== null && confirmedSessionCsrf !== null &&
      current.actorId === origin.actorId && current.sessionId === origin.sessionId &&
      current.workspaceId === origin.workspaceId &&
      confirmedSessionCsrf.accountId === origin.actorId && confirmedSessionCsrf.sessionId === origin.sessionId;
  }

  request(request: Request): Promise<RequestOutcome>;
  request(
    request: Request,
    origin: Extract<DispatchOrigin, { kind: "automatic" }>,
  ): Promise<RequestOutcome> | null;
  request(
    request: Request,
    origin: Extract<DispatchOrigin, { kind: "explicit" | "recovery" }>,
  ): Promise<RequestOutcome>;
  request(request: Request, origin: DispatchOrigin): Promise<RequestOutcome> | null;
  request(
    request: Request,
    origin?: DispatchOrigin,
  ): Promise<RequestOutcome> | null {
    const url = new URL(request.url);

    if (
      origin?.kind === "automatic" &&
      !isRecoveryRequest(request.method, url.pathname)
    ) {
      if (!origin.contextId || !origin.requestIdentity) {
        throw new TypeError("Automatic dispatch requires a context and request identity");
      }
      return this.guard.dispatchAutomatic(
        origin.contextId,
        origin.requestIdentity,
        () => this.dispatch(request),
        request.signal,
      );
    }

    return this.dispatch(request);
  }

  /** An independent stimulus can supersede an automatic cycle. */
  clearAutomaticCycle(contextId: string, requestIdentity: string): void {
    this.guard.clearAutomaticCycle(contextId, requestIdentity);
  }

  /** Release markers belonging to a replaced or disposed context. */
  clearAutomaticContext(contextId: string): void {
    this.guard.clearContext(contextId);
  }

  private async dispatch(request: Request): Promise<RequestOutcome> {
    const url = new URL(request.url);
    if (url.origin !== window.location.origin) {
      throw new TypeError("Shared API requests must be same-origin");
    }

    const method = request.method.toUpperCase();

    // 
    if (isRecoveryRequest(method, url.pathname)) {
      const digest = request.headers.get("X-Operation-Intent-Digest");
      if (digest === null || !/^sha256=[0-9a-f]{64}$/.test(digest)) {
        throw new TypeError("A recovery request requires the original digest");
      }
    }

    const headers = new Headers(request.headers);
    if ((isMutation(method) && !isPublicMutation(method, url.pathname)) ||
        isSessionInspection(method, url.pathname)) {
      if (confirmedSessionCsrf === null) {
        throw new MissingSessionCsrfError();
      }
      headers.set("X-CSRF-Token", confirmedSessionCsrf.csrfToken);
    }

    const sessionResponse =
      (method === "POST" && url.pathname === "/api/session/sign-in") ||
      (method === "GET" && url.pathname === "/api/session");

    const outbound = new Request(request, {
      credentials: "same-origin",
      mode: "same-origin",
      headers,
      ...(sessionResponse ? { cache: "no-store" as const } : {}),
    });

    // 
    let response: Response;
    try {
      response = await fetch(outbound);
    } catch (error) {
      return this.interpreter.interpretTransportFailure(error);
    }
    return this.interpreter.interpret(response);
  }

  async sendRecoverableCommand(
    request: Readonly<{
      method: string;
      path: string;
      command: RecoverableCommandBrowserValue;
    }>,
  ): Promise<Response> {
    const { method, path, command } = request;
    if (!path.startsWith("/") || path.startsWith("//")) {
      throw new TypeError("Recoverable command path must be same-origin");
    }

    const url = new URL(path, window.location.origin);
    if (
      url.origin !== window.location.origin ||
      url.search !== "" ||
      url.hash !== ""
    ) {
      throw new TypeError("Invalid recoverable command path");
    }

    // Validate the same serialized snapshot that will be hashed and sent.
    const canonical = canonicalizeJson(command.envelope, new Set<object>());
    const envelope = JSON.parse(canonical) as RecoverableCommandBrowserValue["envelope"];
    if (typeof envelope !== "object" || envelope === null || Array.isArray(envelope) ||
        Object.keys(envelope).length !== 5 ||
        !["version", "operationKind", "scope", "intent", "expectedRevisions"].every((key) => Object.hasOwn(envelope, key)) ||
        typeof envelope.scope !== "object" || envelope.scope === null || Array.isArray(envelope.scope) ||
        typeof envelope.intent !== "object" || envelope.intent === null || Array.isArray(envelope.intent) ||
        !Array.isArray(envelope.expectedRevisions)) {
      throw new TypeError("Invalid recoverable command envelope");
    }

    let routeScope: Record<string, string> | null = null;
    let routeFamily: keyof typeof recoverableOperationKindsByRoute | null = null;
    for (const route of recoverableRoutes) {
      if (route.method !== method) {
        continue;
      }
      const match = route.pattern.exec(url.pathname);
      if (match !== null) {
        routeScope = {};
        for (const [index, key] of route.scopeKeys.entries()) {
          const segment = match[index + 1];
          if (segment === undefined) throw new TypeError("Recoverable route lacks a scope value");
          const value = decodeURIComponent(segment);
          if (!value) throw new TypeError("Recoverable route has an empty scope value");
          routeScope[key] = value;
        }
        routeFamily = route.family;
        break;
      }
    }

    if (routeScope === null || routeFamily === null || routeScope.workspaceId !== command.workspaceId) {
      throw new TypeError("Unsupported or mismatched recoverable command route");
    }
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const origin = current === null ? null : {
      actorId: command.actorId,
      sessionId: current.sessionId,
      workspaceId: command.workspaceId,
    };
    if (origin === null || !this.isCurrentConfirmedContext(origin)) {
      throw new TypeError("Recoverable command does not match the confirmed context");
    }
    const expectedScope = { actorId: command.actorId, ...routeScope };
    const scope = envelope.scope;
    if (Object.keys(scope).length !== Object.keys(expectedScope).length ||
        Object.entries(expectedScope).some(([key, value]) =>
          !Object.hasOwn(scope, key) || (scope as Record<string, unknown>)[key] !== value)) {
      throw new TypeError("Recoverable command scope does not match its route and actor");
    }
    const operationId = command.operationId;
    const intentDigest = command.intentDigest;
    if (!operationId || operationId.trim() !== operationId || !/^sha256=[0-9a-f]{64}$/.test(intentDigest)) {
      throw new TypeError("Invalid recoverable operation identity or digest");
    }
    if (
      envelope.version !== 1 ||
      command.operationKind !== envelope.operationKind
    ) {
      throw new TypeError("Recoverable command envelope does not match its identity");
    }

    const allowedKinds: readonly string[] = recoverableOperationKindsByRoute[routeFamily];
    if (!allowedKinds.includes(command.operationKind)) {
      throw new TypeError("Recoverable operation kind does not match its route");
    }
    validateCanonicalIntentDates(command.operationKind, envelope.intent);

    const revisions = new Set<string>();
    for (const revision of envelope.expectedRevisions) {
      if (typeof revision !== "object" || revision === null || Array.isArray(revision) ||
          Object.keys(revision).length !== 3 ||
          typeof revision.resourceType !== "string" || !revision.resourceType ||
          typeof revision.resourceId !== "string" || !revision.resourceId ||
          !Number.isSafeInteger(revision.revision) || revision.revision < 0) {
        throw new TypeError("Invalid expected revision resource");
      }
      const key = JSON.stringify([revision.resourceType, revision.resourceId]);
      if (revisions.has(key)) {
        throw new TypeError("Duplicate expected revision resource");
      }
      revisions.add(key);
    }

    // The originating object may change while hashing is in flight.
    const digest = await envelopeDigest(canonical);
    if (digest !== intentDigest) {
      throw new TypeError("Recoverable command digest does not match its envelope");
    }
    if (!this.isCurrentConfirmedContext(origin)) {
      throw new TypeError("Recoverable command context changed before dispatch");
    }
    const outcome = await this.request(new Request(url, {
      method,
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": operationId,
      },
      body: canonical,
    }));
    if (outcome.kind === "transport-error") throw new RequestTransportError(outcome.error);
    return outcome.response;
  }
}

// 
