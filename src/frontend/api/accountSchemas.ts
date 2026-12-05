import type { AccessDecisionBrowserCategory } from "../models/browserTypes";

export interface SignInTransportRequest {
  email: string;
  password: string;
  totp?: string;
  attemptId: string;
}

export interface RecoveryIssuanceTransportRequest {
  email: string;
}

export interface RecoveryRedemptionTransportRequest {
  challenge: string;
  password: string;
}

export interface RecoveryOutcomeTransportResponse {
  /**
   * For issuance, "confirmed" is the same acknowledgment for an ineligible
   * address and an eligible address, regardless of mail delivery. It does not
   * prove eligibility, challenge creation, or delivery. "rejected" and
   * "unavailable" must not disclose eligibility or delivery either. For
   * redemption, "confirmed" means the password change and challenge
   * consumption committed; "rejected" means they did not, and "unavailable"
   * does not confirm an outcome.
   */
  outcome: "confirmed" | "rejected" | "unavailable";
}

/** Browser-only control bound to the originating actor and profile revision. */
export type OwnAccountControlProjection = Readonly<{
  actorId: string;
  accountId: string;
  profileRevision: number;
  usernameDecision: AccessDecisionBrowserCategory;
  passwordDecision: AccessDecisionBrowserCategory;
}>;

/** Browser-only control bound to the originating own-account session list. */
export type OwnSessionRevocationControl = Readonly<{
  actorId: string;
  accountId: string;
  sessionId: string;
  decision: AccessDecisionBrowserCategory;
}>;

export interface OwnAccountProfileTransportResponse {
  accountId: string;
  username: string;
  email: string;
  revision: number;
  /** Independently evaluated for the requesting actor and this account. */
  controls: Readonly<{
    username: AccessDecisionBrowserCategory;
    passwordChange: AccessDecisionBrowserCategory;
  }>;
}

export interface OwnUsernameChangeTransportRequest {
  username: string;
  revision: number;
}

export interface OwnPasswordChangeTransportRequest {
  password: string;
}

export interface OwnAccountPasswordChangeTransportResponse {
  accountId: string;
}

export interface AccountSessionTransportRow {
  sessionId: string;
  revoked: boolean;
  expiresAtUtc: string;
  /** Evaluated for this session in the originating actor and list scope. */
  revocationDecision: AccessDecisionBrowserCategory;
}

export interface AccountSessionRevocationTransportResponse {
  sessionId: string;
  revoked: boolean;
}
