import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";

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

export interface RecoverableCommandWireSerialization {
  envelope: RecoverableCommandBrowserValue["envelope"];
  canonicalization: "RFC 8785";
  encoding: "UTF-8";
  digest: "SHA-256";
  preserveArrayOrder: true;
  preserveOmittedVersusNull: true;
}
