"""Last-known data across readings by switch port and by the server's own MAC (ADR-0073)."""

from __future__ import annotations

import pytest

from app.domain.models.aci import AciNic, AciNicStatus
from app.domain.services.aci import (
    LeafPort,
    LookupKind,
    SwitchConnection,
    build_nic,
    own_nic,
)

_MAC = "d4:04:e6:00:00:0a"
_SWITCH = "8c:44:a5:c1:af:50"
_FQDD = "NIC.Slot.1-1-1"
_SKIPPED = LeafPort(LookupKind.SKIPPED, detail="BCS request failed")
_MISS = LeafPort(LookupKind.MISS, detail="mac not found in fabric")


def _stored(**changes: object) -> AciNic:
    values: dict[str, object] = {
        "nic_fqdd": _FQDD,
        "leaf": "Leaf-625",
        "port": "1/5",
        "mode": "access",
        **changes,
    }
    return AciNic.model_validate(values)


def _own(*, up: bool = True, mac: str = _MAC) -> SwitchConnection:
    return SwitchConnection(_FQDD, "", None, stale=not up, server_mac=mac)


@pytest.mark.parametrize("lookup", [_SKIPPED, _MISS, None])
def test_moving_to_own_mac_reading_keeps_the_switch_views_port_and_mode(
    lookup: LeafPort | None,
) -> None:
    previous = _stored(switch_port_mac=_SWITCH)

    nic = build_nic(_own(up=lookup is not None), lookup, None, previous)

    assert (nic.leaf, nic.port, nic.mode) == ("Leaf-625", "1/5", "access")
    assert (nic.server_mac, nic.switch_port_mac) == (_MAC, _SWITCH)


def test_moving_back_to_the_switch_view_keeps_them_too() -> None:
    conn = SwitchConnection(_FQDD, _SWITCH, "Eth1/5", stale=False)

    nic = build_nic(conn, _SKIPPED, None, _stored(server_mac=_MAC))

    assert (nic.leaf, nic.port, nic.mode) == ("Leaf-625", "1/5", "access")
    assert (nic.server_mac, nic.switch_port_mac) == (_MAC, _SWITCH)


@pytest.mark.parametrize(
    ("changes", "status"),
    [({}, AciNicStatus.OK), ({"port": None, "vpc_policy": "VPC_1"}, AciNicStatus.VPC_DUAL_HOMED)],
)
def test_a_skipped_lookup_clears_link_down_on_a_port_that_is_up_again(
    changes: dict[str, object], status: AciNicStatus
) -> None:
    previous = _stored(server_mac=_MAC, stale=True, status=AciNicStatus.LINK_DOWN, **changes)

    nic = build_nic(_own(), _SKIPPED, None, previous)

    assert (nic.status, nic.stale, nic.leaf) == (status, False, "Leaf-625")


def test_a_skipped_lookup_leaves_a_never_learned_mac_as_it_was() -> None:
    previous = AciNic(nic_fqdd=_FQDD, server_mac=_MAC, status=AciNicStatus.MAC_NOT_LEARNED)

    assert build_nic(_own(), _SKIPPED, None, previous) == previous


def test_a_nic_whose_mac_cannot_be_read_keeps_its_stored_entry() -> None:
    conn = own_nic({"LinkStatus": "LinkUp"}, _FQDD)
    previous = _stored(server_mac=_MAC)

    assert (conn.server_mac, conn.lookup_mac) == ("", None)
    assert build_nic(conn, None, None, previous) == previous
    assert build_nic(conn, None, None, None).status is AciNicStatus.UNRESOLVED


def test_a_replaced_card_is_noticed_after_a_run_on_the_other_reading() -> None:
    conn = SwitchConnection(_FQDD, _SWITCH, "Eth1/5", stale=False)
    carried = build_nic(conn, _SKIPPED, None, _stored(server_mac=_MAC))

    replaced = build_nic(_own(mac="d4:04:e6:00:00:0b"), _SKIPPED, None, carried)

    assert (replaced.leaf, replaced.mode) == (None, None)


@pytest.mark.parametrize(
    ("up", "status"), [(True, AciNicStatus.OK), (False, AciNicStatus.LINK_DOWN)]
)
def test_the_link_state_still_applies_when_the_mac_cannot_be_read(
    up: bool, status: AciNicStatus
) -> None:
    previous = _stored(server_mac=_MAC, stale=True, status=AciNicStatus.LINK_DOWN)

    nic = build_nic(_own(up=up, mac=""), None, None, previous)

    assert (nic.status, nic.stale, nic.leaf) == (status, not up, "Leaf-625")
