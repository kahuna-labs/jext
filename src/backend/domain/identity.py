from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class AccountIdentityServerRecord:
    id: str
    username: str
    email: str
    password_hash: str
    active: bool
    revision: int
    # Username changes retain id; credentials are not ordinary projections.


@dataclass(frozen=True)
class AuthenticatedSessionServerRecord:
    id: str
    account_id: str
    originating_attempt_id: str
    token_digest: str
    expires_at_utc: datetime
    revoked: bool


@dataclass(frozen=True)
class RecoveryChallengeServerRecord:
    id: str
    account_id: str
    expires_at_utc: datetime
    consumed: bool
    # Redemption consumes the challenge and changes the verifier atomically.


@dataclass(frozen=True)
class WorkspaceMembershipServerRecord:
    workspace_id: str
    account_id: str
    active: bool
    weekly_available_hours: float | None
    # Identity is (workspace_id, account_id).


@dataclass(frozen=True)
class WorkspaceWorkingTimeBasisServerRecord:
    workspace_id: str
    standard_week_hours: float
    # This is workspaces.revision, not a separate working-time revision.
    revision: int
    # Relative shares for Monday through Sunday; zero marks a non-working day.
    # None means that no governed distribution is available, not a default week.
    daily_hour_weights: tuple[int, int, int, int, int, int, int] | None = None

    def __post_init__(self) -> None:
        weights = self.daily_hour_weights
        if weights is not None and (
            not isinstance(weights, tuple)
            or len(weights) != 7
            or any(type(weight) is not int or weight < 0 for weight in weights)
            or not any(weights)
        ):
            raise ValueError("Daily hour weights must be seven non-negative integers with a positive total")

    def daily_hour_share(self, day: date) -> float | None:
        """Return the governed share of weekly hours for a date, if known."""
        weights = self.daily_hour_weights
        if weights is None:
            return None
        return weights[day.weekday()] / sum(weights)
