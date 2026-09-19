"""Canonical domain names keep the first-batch compatibility aliases stable."""

from my_agent.composition.bootstrap import ApplicationComponents, RuntimeContainer
from my_agent.domain.models import (
    ConversationItem,
    ConversationRun,
    ConversationRunProjection,
    ConversationToolGrant,
    ModelCapabilities,
    ModelInputItem,
    ModelProviderCapabilities,
    ModelRouteSignal,
    ModelRoutingDecision,
    RunSummary,
    SessionAuthorization,
)
from my_agent.evals.models import EvalRunProjection, EvalRunView
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.storage.memory import InMemoryEventStore as LegacyInMemoryEventStore


def test_legacy_type_names_alias_canonical_domain_types() -> None:
    assert ConversationItem is ModelInputItem
    assert ModelCapabilities is ModelProviderCapabilities
    assert ModelRouteSignal is ModelRoutingDecision
    assert SessionAuthorization is ConversationToolGrant
    assert RunSummary is ConversationRunProjection
    assert ConversationRun is ConversationRunProjection
    assert RuntimeContainer is ApplicationComponents
    assert EvalRunView is EvalRunProjection


def test_legacy_in_memory_store_module_reexports_canonical_adapter() -> None:
    assert LegacyInMemoryEventStore is InMemoryEventStore
