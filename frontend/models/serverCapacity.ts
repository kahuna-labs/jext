import type { ProjectDeliveryAssociationServerRecord } from "./serverProductWork";

// Calendar dates are represented as ISO date strings.
export type MemberAvailabilityOverrideServerRecord = Readonly<{
  id: string;
  workspace_id: string;
  account_id: string;
  start_date: string;
  end_date: string;
  availability_percentage: number;
  revision: number;
}>;

// Every persisted person allocation is an override; there is no separate
// discriminator field in the stored record. Being an override alone does not
// authorize deletion: the server must check scope, relationships and revision.
// The override replaces the applicable default for this person, Project and
// interval; it is not added to that default.
export type PersonWorkAllocationServerRecord = Readonly<{
  id: string;
  workspace_id: string;
  account_id: string;
  project_id: string;
  start_date: string;
  end_date: string;
  weekly_rate_unit: "hours_per_week" | "percentage";
  weekly_rate_value: number;
  work_type: "epic" | "story" | "task" | null;
  work_id: string | null;
  revision: number;
}>;

// Defaults are separate effective Team–Project shares, not allocation rows or
// a single default pinned to this record. An interval can cover several shares.
export type TeamProjectDefaultScope = Readonly<{
  workspace_id: string;
  team_id: string;
  project_id: string;
  start_date: string;
  end_date: string;
}>;

export function personWorkAllocationDefaultScope(
  allocation: PersonWorkAllocationServerRecord,
  association: ProjectDeliveryAssociationServerRecord,
): TeamProjectDefaultScope | null {
  if (
    association.workspace_id !== allocation.workspace_id ||
    association.id !== allocation.project_id
  ) {
    return null;
  }
  return {
    workspace_id: allocation.workspace_id,
    team_id: association.team_id,
    project_id: allocation.project_id,
    start_date: allocation.start_date,
    end_date: allocation.end_date,
  };
}

export type EffectiveTeamProjectShareServerValue = Readonly<{
  project_id: string;
  percentage: number;
  valid_from: string;
  valid_to: string | null;
  revision: number;
}>;

export type EffectiveTeamProjectSharesServerAggregate = Readonly<{
  team_id: string;
  shares: readonly EffectiveTeamProjectShareServerValue[];
}>;
