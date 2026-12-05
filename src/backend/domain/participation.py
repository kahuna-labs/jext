from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProjectDeliveryAssociationServerRecord:
    id: str
    workspace_id: str
    product_id: str
    team_id: str
    project_key: str
    name: str
    revision: int
    # Exactly one Product and one Team; Team membership establishes participation.


@dataclass(frozen=True)
class DeliveryTeamParticipationServerRecord:
    id: str
    workspace_id: str
    name: str
    member_account_ids: tuple[str, ...]
    revision: int
    # A Team may serve multiple Projects. Membership alone supplies no capability.
