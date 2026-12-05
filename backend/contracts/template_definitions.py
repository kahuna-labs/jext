"""Template and generated-artifact definitions.

All listed hosts are existing React/MUI components or interaction owners. They
use the existing client application and component wiring; React renders
user-provided text as text rather than untrusted HTML. Inputs are scoped server
projections and local drafts; callbacks do not themselves confer authorization.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal


@dataclass(frozen=True, slots=True)
class _TemplateDefinition:
    host_identifiers: tuple[str, ...]
    host_type: Literal["reactive_component", "generated_artifact", "generated_text"]
    inputs_and_nested_bindings: str
    output_and_mounting: str


TEMPLATE_DEFINITIONS: Final[tuple[_TemplateDefinition, ...]] = (
    _TemplateDefinition(
        host_identifiers=("SignInForm",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Email, password, applicable TOTP, validation and pending state; "
            "submit binding."
        ),
        output_and_mounting=(
            "Authentication entry; emits the existing sign-in submission and feedback."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("InvitationAndRecoveryForms",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Recovery email or challenge and password drafts; request and "
            "redemption bindings."
        ),
        output_and_mounting=(
            "Authentication entry; renders separate recovery forms and "
            "nondisclosing feedback."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("WorkspaceNavigation",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Confirmed context, discovery postures, visible groups, responsive "
            "drawer state; search and logout bindings."
        ),
        output_and_mounting=(
            "Workspace shell containing the selected perspective and "
            "GlobalSearchOverlay; navigation changes presentation context only."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AccountPage",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Own-profile projection, username/password drafts, permitted "
            "sessions and controls."
        ),
        output_and_mounting=(
            "Account perspective; renders profile and session operations."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AdministrationAccountsView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Authorized account choices, session controls, working-week basis "
            "and member availability drafts."
        ),
        output_and_mounting=(
            "Administration area; renders account selection, confirmations "
            "and availability editor."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AdministrationProductsView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Scoped Products, ownership summaries, action projections and "
            "local drafts; includes AdministrationProductsView.ProductOwnerSelector."
        ),
        output_and_mounting=(
            "Administration area; selector emits local candidate selection and "
            "delegates authorized saves separately."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AdministrationProjectsView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Project, Product and Team choices, revisions and replacement-Team draft."
        ),
        output_and_mounting=(
            "Administration area; renders Project form and Change team interaction."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AdministrationTeamsView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Team, membership, Project association and effective-share "
            "projections and drafts."
        ),
        output_and_mounting=(
            "Administration area; renders membership and share controls."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AdministrationRolesAndPoliciesView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Role and capability catalog, policy and binding drafts, review "
            "and inspection projections."
        ),
        output_and_mounting=(
            "Administration area; renders reviewed configuration, inspection "
            "and simulation controls."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AdministrationAuditView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Authorized filtered audit pages, selection, continuation and export state."
        ),
        output_and_mounting=(
            "Administration area; renders chronological rows, selected detail "
            "and audit-export control."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("GlobalSearchOverlay",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Retained workspace context, query, grouped authorized results, "
            "highlight and focus state."
        ),
        output_and_mounting=(
            "Overlay mounted above the current perspective; emits destination "
            "selection or dismissal."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("ProductBacklogView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Product hierarchy pages, Personas, horizons, controls, filters, "
            "selection and drag state; opens SharedObjectPopup."
        ),
        output_and_mounting=(
            "Product Backlog perspective; renders Overview, Prioritization, "
            "Storyboard and Personas subviews."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("SharedObjectPopup",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Canonical object and context, revision, independent field/action "
            "projections, drafts and permitted collaboration data."
        ),
        output_and_mounting=(
            "Overlay opened by supported Product, planning, delivery, search "
            "and report entry points; renders the shared object form and "
            "applicable dialogs."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("PlanView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Local Project scope, authorized Now work, calendar pages, Sprint "
            "details, proposals, capacity and lifecycle projections."
        ),
        output_and_mounting=(
            "Plan perspective; renders available-work rail, calendar, "
            "selected-Sprint details and existing dialogs."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("OutlineView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Confirmed Project/Sprint, admitted work, separately authorized "
            "proposals, totals and action projections; opens SharedObjectPopup."
        ),
        output_and_mounting=(
            "Outline perspective; renders Sprint selector, proposed-work rail "
            "and admitted Story/Task matrix."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("BoardView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Confirmed Project/Sprint, admitted Tasks, workflow rules and "
            "revisions, permitted actions and personal arrangement; opens "
            "SharedObjectPopup."
        ),
        output_and_mounting=(
            "Board perspective; renders workflow columns, cards, menus and "
            "completion confirmation."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("PeopleView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Authorized Team/interval capacity, allocation projections, "
            "choices and origin-bound drafts."
        ),
        output_and_mounting=(
            "People perspective; renders member lanes, People/Work presentation "
            "and permitted allocation forms."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("TimelineView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Authorized interval-scoped calendar pages and selected-Sprint "
            "detail pages."
        ),
        output_and_mounting=(
            "Timeline perspective; renders read-only Sprint bars, details "
            "and delivery entry controls."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("PulseView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Confirmed report selection, authorized metrics, contributors, "
            "chart-local ranges and export decision."
        ),
        output_and_mounting=(
            "Pulse perspective; renders charts, tables, comparison and "
            "inspection panels; uses Recharts and the existing download adapter."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("ForYouView",),
        host_type="reactive_component",
        inputs_and_nested_bindings=(
            "Authorized assigned Tasks, bounded Messages projection and "
            "compact burndown samples; opens SharedObjectPopup."
        ),
        output_and_mounting=(
            "For You perspective; renders Task groups, Messages and "
            "delivery-context entry controls."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("DeliveryReportingController", "ArtifactDownloadAdapter"),
        host_type="generated_artifact",
        inputs_and_nested_bindings=(
            "Independently authorized confirmed report selection and "
            "recomputed dataset."
        ),
        output_and_mounting=(
            "JSON serialization produces the browser download "
            "delivery-report.json; no persistence target is implied."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=(
            "AdministrationDiscoveryController",
            "ArtifactDownloadAdapter",
        ),
        host_type="generated_artifact",
        inputs_and_nested_bindings=(
            "Independently authorized audit filters and full permitted "
            "filtered event set."
        ),
        output_and_mounting=(
            "Python CSV serialization produces the browser download audit-events.csv."
        ),
    ),
    _TemplateDefinition(
        host_identifiers=("AccountSessionController",),
        host_type="generated_text",
        inputs_and_nested_bindings=(
            "Committed recovery challenge and validated signing, origin and "
            "SMTP configuration."
        ),
        output_and_mounting=(
            "Generates a signed recovery link for the configured SMTP relay; "
            "challenge persistence does not establish delivery."
        ),
    ),
)

__all__ = ("TEMPLATE_DEFINITIONS",)
