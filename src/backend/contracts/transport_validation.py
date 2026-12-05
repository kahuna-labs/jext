from __future__ import annotations

from typing import Literal

from typing_extensions import ReadOnly, TypedDict

from .coordination_values import RecoverableCommandBrowserValueEnvelope


class ProtectedMutationTransportValidation(TypedDict):
    session: Literal["current-stored-session"]
    account: Literal["active"]
    workspace: Literal["coherent-requested-context"]
    membership: Literal["active-when-required"]
    csrfHeader: Literal["X-CSRF-Token"]
    csrfComparison: Literal["constant-time"]


class RecoverableCommandTransportValidation(TypedDict):
    envelopeVersion: Literal[1]
    operationIdentityHeader: Literal["Idempotency-Key"]
    recoveryDigestHeader: Literal["X-Operation-Intent-Digest"]
    recoveryDigestPattern: Literal["^sha256=[0-9a-f]{64}$"]
    expectedRevisionResources: Literal["no-duplicates"]
    scope: Literal["matches-authenticated-session-and-path"]
    intentReuse: Literal["same-identity-requires-same-intent"]


class _SignInInputValidation(TypedDict):
    https: Literal[True]
    trustedOrigin: Literal[True]
    activeAccount: Literal[True]
    applicableTotp: Literal["required-when-policy-requires"]


class _ProductPlacementInputValidation(TypedDict):
    epicParent: Literal["initiative"]
    storyParent: Literal["epic"]
    horizon: tuple[
        Literal["now"], Literal["next"], Literal["later"], Literal["done"]
    ]


class _TaskCommentInputValidation(TypedDict):
    nonblankBody: Literal[True]
    reviewFlagRequiresCurrentReviewState: Literal[True]
    storyCommentsAllowed: Literal[False]


class _BlockerInputValidation(TypedDict):
    reasonRequired: Literal[False]


class _ContributorHandoffInputValidation(TypedDict):
    reasonNonblank: Literal[True]
    recipientCurrentlyEligible: Literal[True]


class _ReportingDatesInputValidation(TypedDict):
    calendar: Literal["inclusive-UTC"]
    startNotAfterEnd: Literal[True]


class TransportInputValidation(TypedDict):
    signIn: _SignInInputValidation
    productPlacement: _ProductPlacementInputValidation
    taskComment: _TaskCommentInputValidation
    blocker: _BlockerInputValidation
    contributorHandoff: _ContributorHandoffInputValidation
    reportingDates: _ReportingDatesInputValidation


class RecoverableCommandWireSerialization(TypedDict):
    envelope: ReadOnly[RecoverableCommandBrowserValueEnvelope]
    canonicalization: Literal["RFC 8785"]
    encoding: Literal["UTF-8"]
    digest: Literal["SHA-256"]
    preserveArrayOrder: Literal[True]
    preserveOmittedVersusNull: Literal[True]
