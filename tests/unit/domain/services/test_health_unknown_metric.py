"""A policy from a newer release is skipped, not a failed server (ADR-0073)."""

from __future__ import annotations

from app.domain.services.health.conditions import Condition
from app.domain.services.health.evaluate import evaluate_health
from app.domain.services.health.health_policy_defaults import default_system_policies
from app.domain.services.health.metrics import build_default_registry


def test_a_policy_naming_an_unknown_metric_is_skipped_and_the_rest_still_judge() -> None:
    (single,) = [p for p in default_system_policies() if p.policy_key == "network.single_link_up"]
    newer = single.model_copy(
        update={
            "id": "hp_newer",
            "policy_key": "network.from_the_future",
            "condition": Condition(metric="network.not_yet_invented", operator="GT", value=0),
        }
    )

    state = evaluate_health(
        {"network.links_up_count": 1, "network.has_data": True},
        [newer, single],
        build_default_registry(),
        vendor="dell",
        manager_type="OPENMANAGE",
        site_id=None,
    )

    assert [e.policy_key for e in state.evaluations] == ["network.single_link_up"]
    assert state.evaluations[0].active
