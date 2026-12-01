"""The hosted-cluster trunk rule over `Server.aci` (ADR-0073)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.services.health_policy_service import HealthPolicyService
from app.domain.enums import HealthSeverity, InstallationType, LinkState, Vendor
from app.domain.models.aci import AciNic, ServerAci
from app.domain.models.network import NetworkInterface
from app.domain.models.server import Identity, Server
from app.domain.services.health.health_policy_defaults import default_system_policies
from app.domain.services.health.metrics import build_default_registry


def _judge(
    modes: dict[str, str | None],
    *,
    vendor: Vendor = Vendor.DELL,
    installation: InstallationType = InstallationType.HOSTED_CLUSTER,
) -> HealthSeverity:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    server = Server(
        _id="srv_1",
        name="ocp-1",
        identity=Identity(vendor=vendor),
        created_at=now,
        updated_at=now,
        aci=ServerAci(
            observed_at="2026-01-01T00:00:00Z",
            nics=[AciNic(nic_fqdd=name, mode=mode) for name, mode in modes.items()],
        ),
    )
    server.classification.installation_type = installation
    server.network.interfaces = [
        NetworkInterface(name=f"p{i}", link_state=LinkState.UP) for i in range(2)
    ]
    service = HealthPolicyService(
        policy_repo=None,  # ty: ignore[invalid-argument-type]
        registry=build_default_registry(),
    )
    policies = [p for p in default_system_policies() if p.policy_key == "network.not_trunk"]
    state = service.evaluate_with_policies(server, policies)
    return state.overall


@pytest.mark.parametrize(
    ("modes", "critical"),
    [
        ({"NIC.Slot.1-1-1": "trunk", "NIC.Slot.1-2-1": "trunk"}, False),
        ({"NIC.Slot.1-1-1": "trunk", "NIC.Slot.1-2-1": "access"}, True),
        ({"NIC.Slot.1-1-1": "access", "NIC.Slot.1-2-1": "access"}, True),
        ({"NIC.Slot.1-1-1": "trunk", "NIC.Slot.1-2-1": None}, False),
        ({"NIC.Slot.1-1-1": "trunk", "iDRAC.Embedded.1-1": "access"}, False),
        ({}, False),
    ],
)
def test_only_a_server_port_known_to_be_access_is_critical(
    modes: dict[str, str | None], critical: bool
) -> None:
    assert (_judge(modes) is HealthSeverity.CRITICAL) is critical


@pytest.mark.parametrize(
    ("vendor", "installation"),
    [
        (Vendor.CISCO, InstallationType.HOSTED_CLUSTER),
        (Vendor.HP, InstallationType.HOSTED_CLUSTER),
        (Vendor.DELL, InstallationType.UNCLASSIFIED),
    ],
)
def test_only_dell_hosted_cluster_servers_are_judged(
    vendor: Vendor, installation: InstallationType
) -> None:
    modes: dict[str, str | None] = {"NIC.Slot.1-1-1": "access"}
    assert _judge(modes, vendor=vendor, installation=installation) is not HealthSeverity.CRITICAL
