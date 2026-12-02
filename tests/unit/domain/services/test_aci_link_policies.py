"""The iDRAC-down and fewer-than-two-NICs-up rules over `Server.aci` (ADR-0073)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.services.health_policy_service import HealthPolicyService
from app.domain.enums import HealthSeverity, LinkState, Vendor
from app.domain.models.aci import AciNic, AciNicStatus, ServerAci
from app.domain.models.network import NetworkInterface
from app.domain.models.server import Identity, Server
from app.domain.services.health.health_policy_defaults import default_system_policies
from app.domain.services.health.metrics import build_default_registry

_KEYS = {"network.idrac_link_down", "network.aci_fewer_than_two_nics_up"}
_UP = AciNicStatus.OK
_DOWN = AciNicStatus.LINK_DOWN


def _fired(nics: dict[str, AciNicStatus] | None, *, vendor: Vendor = Vendor.DELL) -> dict[str, str]:
    """
    Evaluate the two ACI link policies and return the fired ones.

    Args:
        nics (dict[str, AciNicStatus] | None): NIC FQDD to status; None means never scanned.
        vendor (Vendor): The server's vendor.

    Returns:
        dict[str, str]: Fired policy key to its message.
    """
    now = datetime(2026, 1, 1, tzinfo=UTC)
    server = Server(
        _id="srv_1",
        name="ocp-1",
        identity=Identity(vendor=vendor),
        created_at=now,
        updated_at=now,
        aci=(
            None
            if nics is None
            else ServerAci(
                observed_at="2026-01-01T00:00:00Z",
                nics=[AciNic(nic_fqdd=n, status=s) for n, s in nics.items()],
            )
        ),
    )
    server.network.interfaces = [NetworkInterface(name="p0", link_state=LinkState.UP)]
    service = HealthPolicyService(
        policy_repo=None,  # ty: ignore[invalid-argument-type]
        registry=build_default_registry(),
    )
    policies = [p for p in default_system_policies() if p.policy_key in _KEYS]
    state = service.evaluate_with_policies(server, policies)
    return {e.policy_key: e.message or "" for e in state.evaluations if e.active}


def test_a_server_never_scanned_is_not_judged() -> None:
    assert _fired(None) == {}


@pytest.mark.parametrize("fqdd", ["iDRAC.Embedded.1", "iDRAC.Embedded.1-1", "idrac.embedded.1-1"])
def test_a_down_idrac_port_is_critical_and_named(fqdd: str) -> None:
    fired = _fired({fqdd: _DOWN, "NIC.Slot.1-1-1": _UP, "NIC.Slot.1-2-1": _UP})
    assert list(fired) == ["network.idrac_link_down"]
    assert fqdd in fired["network.idrac_link_down"]


def test_an_idrac_port_up_or_unresolved_does_not_fire() -> None:
    nics = {
        "iDRAC.Embedded.1-1": AciNicStatus.UNRESOLVED,
        "NIC.Slot.1-1-1": _UP,
        "NIC.Slot.1-2-1": _UP,
    }
    assert _fired(nics) == {}


@pytest.mark.parametrize(
    ("nics", "up", "total"),
    [
        ({"NIC.Slot.1-1-1": _UP, "NIC.Slot.1-2-1": _DOWN}, 1, 2),
        ({"NIC.Slot.1-1-1": _DOWN, "NIC.Slot.1-2-1": _DOWN}, 0, 2),
        ({"NIC.Slot.1-1-1": _UP}, 1, 1),
        ({}, 0, 0),
    ],
)
def test_fewer_than_two_server_nics_up_is_critical(
    nics: dict[str, AciNicStatus], up: int, total: int
) -> None:
    fired = _fired({"iDRAC.Embedded.1-1": _UP, **nics})
    message = f"only {up} of {total} server NICs are up in the fabric view"
    assert fired == {"network.aci_fewer_than_two_nics_up": message}


def test_an_idrac_port_never_counts_as_a_server_nic() -> None:
    fired = _fired({"iDRAC.Embedded.1-1": _UP, "NIC.Slot.1-1-1": _UP})
    assert list(fired) == ["network.aci_fewer_than_two_nics_up"]


@pytest.mark.parametrize(
    "status",
    [
        AciNicStatus.UNRESOLVED,
        AciNicStatus.INTERFACE_ERROR,
        AciNicStatus.MAC_NOT_LEARNED,
        AciNicStatus.VPC_DUAL_HOMED,
        AciNicStatus.OK,
    ],
)
def test_a_nic_with_link_up_counts_whatever_the_fabric_lookup_said(status: AciNicStatus) -> None:
    assert _fired({"NIC.Slot.1-1-1": status, "NIC.Slot.1-2-1": status}) == {}


def test_only_dell_servers_are_judged() -> None:
    assert _fired({"iDRAC.Embedded.1-1": _DOWN}, vendor=Vendor.CISCO) == {}
    assert _fired({"iDRAC.Embedded.1-1": _DOWN}, vendor=Vendor.HP) == {}


def test_both_policies_are_critical_network_defaults() -> None:
    found = [p for p in default_system_policies() if p.policy_key in _KEYS]
    assert len(found) == 2
    assert {(p.category, p.severity) for p in found} == {("network", HealthSeverity.CRITICAL)}
