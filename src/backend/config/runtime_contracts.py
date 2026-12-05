from dataclasses import dataclass
from collections.abc import Mapping
from datetime import date, datetime, timezone
from types import MappingProxyType
from typing import Final, Literal

from backend.contracts import runtime_registration as runtime_registration


@dataclass(frozen=True, slots=True)
class TrustedOriginAndHttpsPolicyContract:
    source: Literal["deployment"]
    sign_in_requires_https: Literal[True]
    sign_in_requires_trusted_origin: Literal[True]
    session_token_disclosure_requires_trusted_origin: Literal[True]
    csrf_evidence_disclosure_requires_trusted_origin: Literal[True]
    invalid_or_unavailable_facts_fail_closed: Literal[True]


@dataclass(frozen=True, slots=True)
class SessionCsrfSecretContract:
    persistent: Literal[True]
    minimum_secret_bits: Literal[256]
    derivation: Literal["HMAC-SHA-256"]
    encoding: Literal["base64url"]
    session_bound: Literal[True]
    mutation_comparison: Literal["constant-time"]


@dataclass(frozen=True, slots=True)
class RuntimeDeploymentContract:
    application_instances_per_database: Literal[1]
    uvicorn_workers_per_instance: Literal[1]
    host_matches_serving_configuration: Literal[True]
    port_matches_serving_configuration: Literal[True]
    database_path_matches_serving_configuration: Literal[True]


@dataclass(frozen=True, slots=True)
class SQLiteStorageAndMigrationsContract:
    minimum_sqlite_version: tuple[Literal[3], Literal[51], Literal[3]]
    access: Literal["SQLAlchemy"]
    persistent_local_storage_required: Literal[True]
    required_features_verified: Literal[True]
    existing_schema_verified: Literal[True]
    migration_checksums_verified: Literal[True]
    initialization_and_upgrades_are_explicit: Literal[True]
    automatic_initialization_or_upgrade_at_startup: Literal[False]


# These values describe requirements, not deployed settings or secret material.
TRUSTED_ORIGIN_AND_HTTPS_POLICY_CONTRACT: Final = (
    TrustedOriginAndHttpsPolicyContract(
        source="deployment",
        sign_in_requires_https=True,
        sign_in_requires_trusted_origin=True,
        session_token_disclosure_requires_trusted_origin=True,
        csrf_evidence_disclosure_requires_trusted_origin=True,
        invalid_or_unavailable_facts_fail_closed=True,
    )
)

SESSION_CSRF_SECRET_CONTRACT: Final = SessionCsrfSecretContract(
    persistent=True,
    minimum_secret_bits=256,
    derivation="HMAC-SHA-256",
    encoding="base64url",
    session_bound=True,
    mutation_comparison="constant-time",
)

RUNTIME_DEPLOYMENT_CONTRACT: Final = RuntimeDeploymentContract(
    application_instances_per_database=1,
    uvicorn_workers_per_instance=1,
    host_matches_serving_configuration=True,
    port_matches_serving_configuration=True,
    database_path_matches_serving_configuration=True,
)

SQLITE_STORAGE_AND_MIGRATIONS_CONTRACT: Final = SQLiteStorageAndMigrationsContract(
    minimum_sqlite_version=(3, 51, 3),
    access="SQLAlchemy",
    persistent_local_storage_required=True,
    required_features_verified=True,
    existing_schema_verified=True,
    migration_checksums_verified=True,
    initialization_and_upgrades_are_explicit=True,
    automatic_initialization_or_upgrade_at_startup=False,
)

# This release starts from these two checked-in schema snapshots. Versions are
# baseline identifiers, not claims about the history of an existing database.
# Checksums are lowercase SHA-256 of the exact bytes of each named artifact.
SQLITE_MIGRATION_ARTIFACTS: Final[Mapping[str, str]] = MappingProxyType({
    "baseline-schema-v1": "sqlite_schema.sql",
    "baseline-workflow-v1": "sqlite_project_workflow_rules_schema.sql",
})
SQLITE_MIGRATION_CHECKSUMS: Final[Mapping[str, str]] = MappingProxyType({
    "baseline-schema-v1": "6f598168f0e4fc38b5916346bfac234c376d8014502ccb999d64fc8d7fa7f22f",
    "baseline-workflow-v1": "0318a2f278c450c0a7fd1ddb6ae7312a17933b965f4374abf531107068d2544c",
})


class DeliveryCalendarUnavailableError(RuntimeError):
    """The server could not obtain the governing delivery calendar date."""


def delivery_calendar_date() -> date:
    """Return today's date in UTC from the server clock, or fail closed."""
    try:
        return datetime.now(timezone.utc).date()
    except (OSError, OverflowError, ValueError) as exc:
        raise DeliveryCalendarUnavailableError(
            "Delivery calendar-date basis unavailable"
        ) from exc


__all__ = [
    "TrustedOriginAndHttpsPolicyContract",
    "SessionCsrfSecretContract",
    "RuntimeDeploymentContract",
    "SQLiteStorageAndMigrationsContract",
    "TRUSTED_ORIGIN_AND_HTTPS_POLICY_CONTRACT",
    "SESSION_CSRF_SECRET_CONTRACT",
    "RUNTIME_DEPLOYMENT_CONTRACT",
    "SQLITE_STORAGE_AND_MIGRATIONS_CONTRACT",
    "SQLITE_MIGRATION_ARTIFACTS",
    "SQLITE_MIGRATION_CHECKSUMS",
    "DeliveryCalendarUnavailableError",
    "delivery_calendar_date",
    "runtime_registration",
]
