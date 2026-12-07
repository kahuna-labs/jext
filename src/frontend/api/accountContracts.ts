import type { AuthenticatedSessionIdentityBrowserProjection } from "../models/browserProjections";
import type {
  AccountSessionRevocationTransportResponse,
  AccountSessionTransportRow,
  OwnAccountPasswordChangeTransportResponse,
  OwnAccountProfileTransportResponse,
  OwnPasswordChangeTransportRequest,
  OwnUsernameChangeTransportRequest,
  RecoveryIssuanceTransportRequest,
  RecoveryOutcomeTransportResponse,
  RecoveryRedemptionTransportRequest,
  SignInTransportRequest,
} from "./accountSchemas";

/** Headers on successful, trusted-origin sign-in and session-read responses. */
export type AccountSessionCsrfResponseHeaders = Readonly<{
  "X-CSRF-Token": string;
  "Cache-Control": "no-store";
}>;

/** The token and identity must come from the same successful response. */
export type SessionBoundCsrfEvidence = Readonly<{
  session: AuthenticatedSessionIdentityBrowserProjection;
  csrfToken: string;
}>;

/** Transient evidence handed to the shared client after session confirmation. */
export type ConfirmedSessionCsrfEvidence = Readonly<{
  accountId: string;
  sessionId: string;
  csrfToken: string;
}>;

/**
 * The response body remains the non-secret identity projection; the CSRF
 * evidence is the X-CSRF-Token response header, not a JSON body field.
 * Accept sign-in evidence only for its originating attempt. Before handing
 * evidence to SharedApiClient, match a confirmed session read to the committed
 * account, session and originating attempt. Keep the token transient and out
 * of ordinary projections and logs. Replace it when a matching session is
 * confirmed and clear it on confirmed current-session loss or replacement;
 * an obsolete or unavailable response does not establish a session or loss.
 */
export type AccountSessionHttpTransportContract =
  | {
      method: "POST";
      path: "/api/session/sign-in";
      pathParams: {};
      queryParams: {};
      requestBody: SignInTransportRequest;
      responseBody: AuthenticatedSessionIdentityBrowserProjection;
      responseHeaders: AccountSessionCsrfResponseHeaders;
    }
  | {
      method: "GET";
      path: "/api/session";
      pathParams: {};
      queryParams: {};
      requestBody: null;
      responseBody: AuthenticatedSessionIdentityBrowserProjection;
      responseHeaders: AccountSessionCsrfResponseHeaders;
    };

export type AccountRecoveryHttpTransportContract =
  | {
      method: "POST";
      path: "/api/account/recovery-requests";
      pathParams: {};
      queryParams: {};
      requestBody: RecoveryIssuanceTransportRequest;
      responseBody: RecoveryOutcomeTransportResponse;
    }
  | {
      method: "POST";
      path: "/api/account/recovery-redemptions";
      pathParams: {};
      queryParams: {};
      requestBody: RecoveryRedemptionTransportRequest;
      responseBody: RecoveryOutcomeTransportResponse;
    };

export type OwnAccountHttpTransportContract =
  | {
      method: "GET";
      path: "/api/account/profile";
      pathParams: {};
      queryParams: {};
      requestBody: null;
      responseBody: OwnAccountProfileTransportResponse;
    }
  | {
      method: "PATCH";
      path: "/api/account/profile";
      pathParams: {};
      queryParams: {};
      headers: { "X-CSRF-Token": string };
      requestBody: OwnUsernameChangeTransportRequest;
      responseBody: OwnAccountProfileTransportResponse;
    }
  | {
      method: "POST";
      path: "/api/account/password-changes";
      pathParams: {};
      queryParams: {};
      headers: { "X-CSRF-Token": string };
      requestBody: OwnPasswordChangeTransportRequest;
      responseBody: OwnAccountPasswordChangeTransportResponse;
    };

export type AccountSessionsHttpTransportContract =
  | {
      method: "GET";
      path: "/api/account/sessions";
      pathParams: {};
      queryParams: {};
      headers: { "X-CSRF-Token": string };
      requestBody: null;
      responseBody: readonly AccountSessionTransportRow[];
    }
  | {
      method: "DELETE";
      path: "/api/account/sessions/{session_id}";
      pathParams: { session_id: string };
      queryParams: {};
      headers: { "X-CSRF-Token": string };
      requestBody: null;
      responseBody: AccountSessionRevocationTransportResponse;
    }
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/accounts/{account_id}/sessions";
      pathParams: { workspace_id: string; account_id: string };
      queryParams: {};
      headers: { "X-CSRF-Token": string };
      requestBody: null;
      responseBody: readonly AccountSessionTransportRow[];
    }
  | {
      method: "DELETE";
      path: "/api/workspaces/{workspace_id}/accounts/{account_id}/sessions/{session_id}";
      pathParams: {
        workspace_id: string;
        account_id: string;
        session_id: string;
      };
      queryParams: {};
      headers: { "X-CSRF-Token": string };
      requestBody: null;
      responseBody: AccountSessionRevocationTransportResponse;
    };
