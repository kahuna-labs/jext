import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";
import type { LiveInvalidationTransportPayload } from "../live/liveInvalidationSchema";

export interface ProtectedMutationTransportValidation {
  session: "current-stored-session";
  account: "active";
  workspace: "coherent-requested-context";
  membership: "active-when-required";
  csrfHeader: "X-CSRF-Token";
  csrfComparison: "constant-time";
}

export interface RecoverableCommandTransportValidation {
  envelopeVersion: 1;
  operationIdentityHeader: "Idempotency-Key";
  recoveryDigestHeader: "X-Operation-Intent-Digest";
  recoveryDigestPattern: "^sha256=[0-9a-f]{64}$";
  expectedRevisionResources: "no-duplicates";
  scope: "matches-authenticated-session-and-path";
  intentReuse: "same-identity-requires-same-intent";
}

export interface TransportInputValidation {
  signIn: {
    https: true;
    trustedOrigin: true;
    activeAccount: true;
    applicableTotp: "required-when-policy-requires";
  };
  productPlacement: {
    epicParent: "initiative";
    storyParent: "epic";
    horizon: readonly ["now", "next", "later", "done"];
  };
  taskComment: {
    nonblankBody: true;
    reviewFlagRequiresCurrentReviewState: true;
    storyCommentsAllowed: false;
  };
  blocker: {
    reasonRequired: false;
  };
  contributorHandoff: {
    reasonNonblank: true;
    recipientCurrentlyEligible: true;
  };
  reportingDates: {
    calendar: "inclusive-UTC";
    startNotAfterEnd: true;
  };
}

export interface RecoverableCommandWireSerialization {
  envelope: RecoverableCommandBrowserValue["envelope"];
  canonicalization: "RFC 8785";
  encoding: "UTF-8";
  digest: "SHA-256";
  preserveArrayOrder: true;
  preserveOmittedVersusNull: true;
}

export type PublishedWireFormat =
  | {
      boundary: "live-invalidations";
      contentType: "text/event-stream";
      event: "message";
      payload: LiveInvalidationTransportPayload;
    }
  | {
      boundary: "delivery-report-export";
      contentType: "application/json";
      filename: "delivery-report.json";
    }
  | {
      boundary: "audit-export";
      contentType: "text/csv; charset=utf-8";
      filename: "audit-events.csv";
    };
