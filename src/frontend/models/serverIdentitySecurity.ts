import type {
  AccessDecisionServerCategory,
  JsonValue,
} from "./serverCategories";

export interface ScopedAccessDecisionServerValue {
  readonly principal_id: string;
  readonly workspace_id: string | null;
  readonly resource_kind: string;
  readonly resource_id: string;
  readonly action: string;
  readonly decision: AccessDecisionServerCategory;
  readonly field: string | null;
  readonly relationship: string | null;
  readonly restrictions: readonly string[];
}

export interface SecurityResourceScopeServerValue {
  readonly workspace_id: string;
  readonly kind: "workspace" | "project" | "team" | "item";
  readonly resource_id: string;
}

export interface AccountIdentityServerRecord {
  readonly id: string;
  readonly username: string;
  readonly email: string;
  readonly password_hash: string;
  readonly active: boolean;
  readonly revision: number;
}

export interface AuthenticatedSessionServerRecord {
  readonly id: string;
  readonly account_id: string;
  readonly originating_attempt_id: string;
  readonly token_digest: string;
  readonly expires_at_utc: Date;
  readonly revoked: boolean;
}

export interface RecoveryChallengeServerRecord {
  readonly id: string;
  readonly account_id: string;
  readonly expires_at_utc: Date;
  readonly consumed: boolean;
}

export interface WorkspaceMembershipServerRecord {
  readonly workspace_id: string;
  readonly account_id: string;
  readonly active: boolean;
  readonly weekly_available_hours: number | null;
}

export interface WorkspaceWorkingTimeBasisServerRecord {
  readonly workspace_id: string;
  readonly standard_week_hours: number;
  /**
   * The persisted `workspaces.revision`, not a separate working-time counter.
   * Working-week reads expose this revision; writes use it as the expected
   * workspace revision and return the incremented revision after a successful update.
   */
  readonly revision: number;
  /** Relative shares for Monday through Sunday, or null if not established. */
  readonly daily_hour_weights:
    | readonly [number, number, number, number, number, number, number]
    | null;
}

export interface WorkspaceRoleCapabilityServerRecord {
  readonly id: string;
  readonly workspace_id: string;
  readonly name: string;
  readonly business_role_id: string | null;
  readonly scope: SecurityResourceScopeServerValue;
  readonly capability_ids: readonly string[];
  readonly revision: number;
}

export interface ScopedRoleBindingServerRecord {
  readonly role_id: string;
  readonly principal_kind: "account" | "security_group";
  readonly principal_id: string;
  readonly scope: SecurityResourceScopeServerValue;
}

export interface SecurityGroupRoleMembershipServerRecord {
  readonly id: string;
  readonly workspace_id: string;
  readonly member_account_ids: readonly string[];
}

export interface ScopedSecurityPolicyServerRecord {
  readonly id: string;
  readonly scope: SecurityResourceScopeServerValue;
  readonly settings: Record<string, JsonValue>;
  readonly revision: number;
}

export interface ReviewedSecurityChangeServerRecord {
  readonly id: string;
  readonly actor_id: string;
  readonly workspace_id: string;
  readonly intent: Record<string, JsonValue>;
  readonly basis: Record<string, JsonValue>;
  readonly projection: Record<string, JsonValue>;
  readonly valid_until_utc: Date;
}

export interface AdministrativeAuditEvidenceServerRecord {
  readonly id: string;
  readonly actor_id: string;
  readonly action: string;
  readonly resource: string;
  readonly scope: Record<string, JsonValue>;
  readonly result: string;
  readonly changed_values: Record<string, JsonValue>;
  readonly reason: string | null;
  readonly recorded_at_utc: Date;
}
