"""The ACI job's pure rules (ADR-0073): each case is an edge case hit on the real fleet."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.models.aci import AciNic, AciNicStatus, ServerAci
from app.domain.services.aci import (
    UNREAD,
    InterfaceInfo,
    InterfaceKind,
    LeafPort,
    LookupKind,
    SwitchConnection,
    build_nic,
    change_summary,
    content_view,
    interface_arg,
    is_excluded,
    is_interface_data,
    leaf_dn,
    mac_candidates,
    mac_is_due,
    normalize_mac,
    parse_site_fabric_map,
    parse_switch_connections,
    port_mode,
)

_INFO = {
    "speed": "25G",
    "gbic": "SFP-H25GB-AOC2M",
    "aep": "AEP_FabricA",
    "policy": "VPC_To_RackServers_R1_U01_24",
    "static_ports": ["TenantA|App_Q|Q-PXE vlan-160 trunk"],
    "lldp": "Broadcom Adv. Quad 25Gb Ethernet",
    "cdp": "no cdp is detected on the other side",
}


def _conn(mac: str = "8c:44:a5:c1:af:50", *, stale: bool = False) -> SwitchConnection:
    return SwitchConnection(
        fqdd="NIC.Integrated.1-1-1", switch_mac=mac, switch_port="Eth1/36", stale=stale
    )


class TestParseSwitchConnections:
    def test_reads_every_member_and_the_stale_flag(self) -> None:
        payload = {
            "Members": [
                {
                    "FQDD": "NIC.Integrated.1-1-1",
                    "SwitchConnectionID": "8c:44:a5:c1:af:50",
                    "SwitchPortConnectionID": "Eth1/36",
                    "StaleData": "NotStale",
                },
                {"FQDD": "NIC.Slot.2-1-1", "SwitchConnectionID": "No Link", "StaleData": "Stale"},
                {"SwitchConnectionID": "aa:bb:cc:dd:ee:ff"},
                "junk",
            ]
        }

        conns = parse_switch_connections(payload).connections or []

        assert [c.fqdd for c in conns] == ["NIC.Integrated.1-1-1", "NIC.Slot.2-1-1"]
        assert conns[0].stale is False
        assert conns[0].switch_port == "Eth1/36"
        assert conns[1].switch_mac == "No Link"
        assert conns[1].stale is True

    @pytest.mark.parametrize(
        "member", [{"FQDD": "NIC.X", "SwitchConnectionID": ""}, {"FQDD": "NIC.X"}]
    )
    def test_a_missing_mac_is_unread_never_no_link(self, member: dict[str, str]) -> None:
        conns = parse_switch_connections({"Members": [member]}).connections or []

        assert conns[0].switch_mac == UNREAD

    @pytest.mark.parametrize("payload", [{}, {"error": "busy"}, {"Members": "x"}])
    def test_a_body_without_members_is_a_failed_read(self, payload: dict[str, object]) -> None:
        reading = parse_switch_connections(payload)

        assert reading.connections is None
        assert reading.error

    def test_an_empty_members_list_is_a_successful_read(self) -> None:
        assert parse_switch_connections({"Members": []}).connections == []

    def test_members_come_back_in_fqdd_order(self) -> None:
        payload = {
            "Members": [
                {"FQDD": "NIC.Slot.2-1-1", "SwitchConnectionID": "No Link"},
                {"FQDD": "NIC.Integrated.1-1-1", "SwitchConnectionID": "No Link"},
            ]
        }

        conns = parse_switch_connections(payload).connections or []

        assert [c.fqdd for c in conns] == ["NIC.Integrated.1-1-1", "NIC.Slot.2-1-1"]


class TestMacs:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("8C-44-A5-C1-AF-50", "8c:44:a5:c1:af:50"),
            ("8c44.a5c1.af50", "8c:44:a5:c1:af:50"),
            ("8C:44:A5:C1:AF:50 ", "8c:44:a5:c1:af:50"),
            ("38:aa:09:dc:1b:", "38:aa:09:dc:1b:"),
        ],
    )
    def test_normalize(self, raw: str, expected: str) -> None:
        assert normalize_mac(raw) == expected

    def test_a_dropped_trailing_zero_appends_zero_never_left_pads(self) -> None:
        assert mac_candidates("00:3a:9c:4c:38:8", {}) == ["00:3a:9c:4c:38:80", "00:3a:9c:4c:38:8"]

    def test_a_fixup_wins_outright(self) -> None:
        fixups = {"38:aa:09:dc:1b:": "38:aa:09:dc:1b:aa"}

        assert mac_candidates("38:AA:09:DC:1B:", fixups) == ["38:aa:09:dc:1b:aa"]

    def test_a_lost_last_byte_without_a_fixup_is_unusable(self) -> None:
        assert mac_candidates("38:aa:09:dc:1b:", {}) == []

    @pytest.mark.parametrize("raw", ["not-a-mac", "zz:44:a5:c1:af:50", "8:44:a5:c1:af:50"])
    def test_garbage_is_unusable(self, raw: str) -> None:
        assert mac_candidates(raw, {}) == []

    def test_a_good_mac_is_its_own_only_candidate(self) -> None:
        assert mac_candidates("8c:44:a5:c1:af:50", {}) == ["8c:44:a5:c1:af:50"]


class TestLeafDn:
    @pytest.mark.parametrize(
        ("leaf", "expected"),
        [
            ("Leaf-101-F1-P1-R1-U01", "topology/pod-1/node-101"),
            ("Leaf-618-F1-P2-R1-U08", "topology/pod-2/node-618"),
            ("FabricB-Leaf-205", "topology/pod-1/node-205"),
            ("leaf-301-f1-p3-r2-u04", "topology/pod-3/node-301"),
        ],
    )
    def test_pod_comes_from_the_p_segment_else_one(self, leaf: str, expected: str) -> None:
        assert leaf_dn(leaf) == expected

    def test_a_name_with_no_number_has_no_dn(self) -> None:
        assert leaf_dn("Leaf-") is None


class TestInterfaceArg:
    @pytest.mark.parametrize(
        ("port", "expected"),
        [
            ("1/36", "1/36"),
            ("eth1/36", "1/36"),
            ("Ethernet1/2", "1/2"),
            ("1/5/4", "1/5/4"),
            ("112/1/39", "112/1/39"),
        ],
    )
    def test_the_port_is_sent_whole_with_its_module(self, port: str, expected: str) -> None:
        assert interface_arg(port) == expected


class TestPortMode:
    @pytest.mark.parametrize(
        ("aep", "mode"),
        [
            ("AEP_FabricA", "trunk"),
            ("AEP_FabricA_Access", "access"),
            ("AEP_FabricA_ACCESS_NoVMM", "access"),
            ("no aep on this interface", None),
            (None, None),
            ("", None),
        ],
    )
    def test_mode_from_the_aep_name(self, aep: str | None, mode: str | None) -> None:
        assert port_mode(aep) == mode


class TestIsInterfaceData:
    def test_real_data(self) -> None:
        assert is_interface_data(_INFO)

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"message": "Error decoding token"},
            {"error": "might not be ethernet or might be breakout port"},
            {"speed": "", "aep": None},
            ["speed"],
            None,
        ],
    )
    def test_never_cache_an_empty_error_or_auth_answer(self, body: object) -> None:
        assert not is_interface_data(body)


class TestBuildNic:
    def test_resolved_and_enriched(self) -> None:
        nic = build_nic(
            _conn(),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101-F1-P1-R1-U01", port="1/36"),
            InterfaceInfo(InterfaceKind.OK, _INFO),
            None,
        )

        assert nic.status is AciNicStatus.OK
        assert nic.leaf_dn == "topology/pod-1/node-101"
        assert nic.mode == "trunk"
        assert nic.vpc_policy == "VPC_To_RackServers_R1_U01_24"
        assert nic.static_bindings == ["TenantA|App_Q|Q-PXE vlan-160 trunk"]
        assert nic.error is None

    def test_sentences_are_stored_verbatim(self) -> None:
        info = dict(
            _INFO, aep="no aep on this interface", static_ports="no static ports for this interface"
        )
        nic = build_nic(
            _conn(),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36"),
            InterfaceInfo(InterfaceKind.OK, info),
            None,
        )

        assert nic.aep == "no aep on this interface"
        assert nic.mode is None
        assert nic.static_bindings == ["no static ports for this interface"]

    def test_a_miss_is_unresolved_with_the_fabric_text(self) -> None:
        nic = build_nic(
            _conn(),
            LeafPort(LookupKind.MISS, detail="backplane mac not found in the fabric"),
            None,
            None,
        )

        assert nic.status is AciNicStatus.UNRESOLVED
        assert nic.leaf is None
        assert nic.error == "backplane mac not found in the fabric"

    def test_a_port_error_keeps_leaf_and_port(self) -> None:
        nic = build_nic(
            _conn(),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/1"),
            InterfaceInfo(
                InterfaceKind.ERROR, {}, "might not be ethernet or might be breakout port"
            ),
            None,
        )

        assert nic.status is AciNicStatus.INTERFACE_ERROR
        assert nic.port == "1/1"
        assert nic.error == "might not be ethernet or might be breakout port"

    def test_a_skipped_lookup_keeps_the_last_known_entry(self) -> None:
        previous = build_nic(
            _conn(),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36"),
            InterfaceInfo(InterfaceKind.OK, _INFO),
            None,
        )

        nic = build_nic(_conn(), LeafPort(LookupKind.SKIPPED, detail="429"), None, previous)

        assert nic == previous

    def test_a_skipped_lookup_never_resolved_before_is_unresolved(self) -> None:
        nic = build_nic(
            _conn(), LeafPort(LookupKind.SKIPPED, detail="every account 429"), None, None
        )

        assert nic.status is AciNicStatus.UNRESOLVED
        assert nic.error == "every account 429"

    def test_a_cable_moved_to_another_switch_port_does_not_keep_the_old_leaf(self) -> None:
        previous = AciNic(
            nic_fqdd="NIC.Integrated.1-1-1",
            switch_port_mac="11:11:11:11:11:11",
            leaf="Leaf-101",
            port="1/36",
        )

        nic = build_nic(_conn(), LeafPort(LookupKind.SKIPPED, detail="429"), None, previous)

        assert nic.leaf is None
        assert nic.status is AciNicStatus.UNRESOLVED

    def test_link_down_not_looked_up_keeps_last_known_switch_info(self) -> None:
        previous = build_nic(
            _conn(),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36"),
            InterfaceInfo(InterfaceKind.OK, _INFO),
            None,
        )

        nic = build_nic(_conn(stale=True), None, None, previous)

        assert nic.status is AciNicStatus.LINK_DOWN
        assert nic.stale is True
        assert nic.leaf == "Leaf-101"
        assert nic.vpc_policy == previous.vpc_policy

    def test_link_down_never_seen_is_link_down_not_an_error(self) -> None:
        nic = build_nic(_conn(stale=True), None, None, None)

        assert nic.status is AciNicStatus.LINK_DOWN
        assert nic.error is None

    def test_link_down_resolved_from_cache_is_link_down(self) -> None:
        nic = build_nic(
            _conn(stale=True),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36"),
            InterfaceInfo(InterfaceKind.OK, _INFO),
            None,
        )

        assert nic.status is AciNicStatus.LINK_DOWN
        assert nic.leaf == "Leaf-101"

    def test_an_interface_outage_keeps_the_previous_details_of_the_same_port(self) -> None:
        previous = build_nic(
            _conn(),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36"),
            InterfaceInfo(InterfaceKind.OK, _INFO),
            None,
        )

        nic = build_nic(
            _conn(),
            LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36"),
            InterfaceInfo(InterfaceKind.FAILED, {}, "timeout"),
            previous,
        )

        assert nic.status is AciNicStatus.OK
        assert nic.aep == "AEP_FabricA"


class TestChange:
    def test_observed_at_alone_is_not_a_change(self) -> None:
        nic = AciNic(nic_fqdd="NIC.Integrated.1-1-1", leaf="Leaf-101")
        a = ServerAci(observed_at="2026-01-01T00:00:00Z", fabric="F", nics=[nic])
        b = ServerAci(observed_at="2026-02-01T00:00:00Z", fabric="F", nics=[nic])

        assert content_view(a) == content_view(b)
        assert content_view(None) is None

    def test_summary_of_a_first_scan_and_of_a_move(self) -> None:
        first = ServerAci(
            observed_at="t",
            fabric="F",
            nics=[AciNic(nic_fqdd="a", leaf="Leaf-101"), AciNic(nic_fqdd="b", leaf="Leaf-102")],
        )
        moved = ServerAci(
            observed_at="t",
            fabric="F",
            nics=[AciNic(nic_fqdd="a", leaf="Leaf-103"), AciNic(nic_fqdd="b", leaf="Leaf-102")],
        )

        assert change_summary(None, first) == {
            "fabric": "F",
            "first_scan": True,
            "nics_before": 0,
            "nics_after": 2,
            "leaves_before": [],
            "leaves_after": ["Leaf-101", "Leaf-102"],
            "changed_nics": ["a", "b"],
        }
        summary = change_summary(first, moved)
        assert summary["first_scan"] is False
        assert summary["changed_nics"] == ["a"]
        assert summary["leaves_after"] == ["Leaf-102", "Leaf-103"]


class TestConfigParsing:
    def test_site_fabric_map(self) -> None:
        assert parse_site_fabric_map(" SiteA=Fabric-A, siteb = Fabric-B ,") == {
            "sitea": "Fabric-A",
            "siteb": "Fabric-B",
        }

    @pytest.mark.parametrize("raw", ["sitea", "=Fabric-A", "sitea="])
    def test_a_malformed_entry_is_refused(self, raw: str) -> None:
        with pytest.raises(ValueError, match="site=Fabric"):
            parse_site_fabric_map(raw)

    def test_exclude_is_exact_or_substring_any_case(self) -> None:
        patterns = ["gpu-r760-01", "-lab-"]

        assert is_excluded("GPU-R760-01", patterns)
        assert is_excluded("ocp-lab-dell-07", patterns)
        assert not is_excluded("ocp-prod-dell-07", patterns)
        assert not is_excluded("anything", [])


class TestMacIsDue:
    _NOW = datetime(2026, 12, 1, tzinfo=UTC)

    def test_young_is_not_due_and_past_the_age_is(self) -> None:
        age = timedelta(days=90)

        assert not mac_is_due("F|a", (self._NOW - age * 0.7).isoformat(), self._NOW, age)
        assert mac_is_due("F|a", (self._NOW - age).isoformat(), self._NOW, age)

    def test_entries_resolved_together_expire_at_different_times(self) -> None:
        age = timedelta(days=90)
        resolved = (self._NOW - age * 0.875).isoformat()

        due = [mac_is_due(f"F|{i}", resolved, self._NOW, age) for i in range(200)]

        assert 0 < sum(due) < 200

    def test_an_unreadable_time_is_due(self) -> None:
        assert mac_is_due("F|a", "", self._NOW, timedelta(days=90))


class TestReviewFixes:
    def test_a_link_back_up_with_a_skipped_lookup_is_not_link_down(self) -> None:
        previous = AciNic(
            nic_fqdd="NIC.Integrated.1-1-1",
            switch_port_mac="8c:44:a5:c1:af:50",
            leaf="Leaf-101",
            port="1/36",
            stale=True,
            status=AciNicStatus.LINK_DOWN,
        )

        nic = build_nic(_conn(), LeafPort(LookupKind.SKIPPED, detail="x"), None, previous)

        assert nic.stale is False
        assert nic.status is AciNicStatus.OK

    def test_an_unread_mac_keeps_the_previous_entry(self) -> None:
        previous = AciNic(nic_fqdd="NIC.Integrated.1-1-1", leaf="Leaf-101", port="1/36")

        assert build_nic(_conn(UNREAD), None, None, previous) == previous

    def test_an_unread_mac_with_nothing_stored_is_unresolved(self) -> None:
        nic = build_nic(_conn(UNREAD), None, None, None)

        assert nic.status is AciNicStatus.UNRESOLVED
        assert nic.switch_port_mac is None

    def test_bindings_are_sorted_so_a_reorder_is_not_a_change(self) -> None:
        resolved = LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36")
        one = build_nic(
            _conn(), resolved, InterfaceInfo(InterfaceKind.OK, {"static_ports": ["b", "a"]}), None
        )
        two = build_nic(
            _conn(), resolved, InterfaceInfo(InterfaceKind.OK, {"static_ports": ["a", "b"]}), None
        )

        assert one.static_bindings == two.static_bindings == ["a", "b"]

    def test_a_huge_fabric_string_is_capped(self) -> None:
        resolved = LeafPort(LookupKind.RESOLVED, leaf="Leaf-101", port="1/36")
        nic = build_nic(
            _conn(), resolved, InterfaceInfo(InterfaceKind.OK, {"aep": "x" * 5000}), None
        )

        assert len(nic.aep or "") == 500

    def test_a_status_a_newer_release_added_reads_as_unresolved(self) -> None:
        nic = AciNic.model_validate({"nic_fqdd": "NIC.X", "status": "something_new"})

        assert nic.status is AciNicStatus.UNRESOLVED
