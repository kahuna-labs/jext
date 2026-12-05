from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from backend.backend_api_router_registry import BackendApiRouterRegistry
    from backend.config.backend_runtime_config import BackendRuntimeConfig
    from backend.persistence.sql_alchemy_persistence_boundary import (
        SqlAlchemyPersistenceBoundary,
    )


def configure_backend(
    *,
    verify_storage: Callable[[], None],
    persistence: SqlAlchemyPersistenceBoundary,
    persistence_participants: Mapping[str, Any],
    router_registry: BackendApiRouterRegistry,
    route_participants: Mapping[str, Any],
) -> None:
    verify_storage()
    persistence.register_persistence_participants(**persistence_participants)
    router_registry.register_runtime_routes(**route_participants)


def recovery_link_settings(
    backend_runtime_config: BackendRuntimeConfig,
) -> tuple[str | None, str | None, str | None]:
    return (
        backend_runtime_config.get_backend_auth_link_signing_secret(),
        backend_runtime_config.get_backend_auth_link_origin(),
        backend_runtime_config.get_backend_smtp_host(),
    )
