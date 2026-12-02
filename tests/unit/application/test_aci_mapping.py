"""The ACI job's orchestration (ADR-0073), with every collaborator in memory."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.application.services.aci_mapping import (
    ACI_ACTOR,
    AciConfig,
    AciMappingService,
    AciRunSummary,
)
from app.application.services.health_policy_service import HealthPolicyService
from app.domain.enums import HealthSeverity, InstallationType, LinkState, Vendor
from app.domain.models.aci import AciNic, AciNicStatus, ServerAci
from app.domain.models.audit_event import Actor, EventType
from app.domain.models.health_policy import HealthPolicy
from app.domain.models.network import NetworkInterface
from app.domain.models.server import Identity, Server
from app.domain.services.aci import (
    UNREAD,
    InterfaceInfo,
    InterfaceKind,
    LeafPort,
    LookupKind,
    SwitchConnection,
    SwitchReading,
)
from app.domain.services.health.evaluate import HealthState
from app.domain.services.health.health_policy_defaults import default_system_policies
from app.domain.services.health.metrics import build_default_registry
from app.infrastructure.aci.bcs_client import BcsClient

_INFO = {"speed": "25G", "aep": "AEP_FabricA", "policy": "VPC_1", "static_ports": []}
_MAC_A = "8c:44:a5:c1:af:50"
_MAC_B = "8c:44:a5:c1:af:51"


def _doc(name: str, *, site: str = "sitea", host: str | None = "10.0.0.1", **extra: Any) -> dict:
    return {
        "_id": f"srv_{name}",
        "name": name,
        "site_id": site,
        "network": {"bmc": {"host": host}},
        "revision": 1,
        **extra,
    }


def _conns(*macs: str, stale: bool = False) -> list[SwitchConnection]:
    return [
        SwitchConnection(
            fqdd=f"NIC.Integrated.1-{i + 1}-1",
            switch_mac=m,
            switch_port=f"Eth1/{i + 1}",
            stale=stale,
        )
        for i, m in enumerate(macs)
    ]


@dataclass
class _Repo:
    docs: list[dict[str, Any]]
    fail_cas: int = 0
    writes: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def aci_targets(self) -> list[dict[str, Any]]:
        return self.docs

    async def set_aci(self, server_id: str, aci: dict[str, Any], *, expected_revision: int) -> bool:
        doc = next(d for d in self.docs if d["_id"] == server_id)
        if self.fail_cas > 0:
            self.fail_cas -= 1
            doc["revision"] += 1
            return False
        if doc["revision"] != expected_revision:
            return False
        doc["aci"] = aci
        doc["revision"] += 1
        self.writes.append((server_id, aci))
        return True

    async def upsert_with_revision_check(self, server: Server, *, expected_revision: int) -> Server:
        doc = next(d for d in self.docs if d["_id"] == server.id)
        assert doc["revision"] == expected_revision
        doc["revision"] = server.revision
        doc["health"] = server.health
        return server

    async def get_by_id(self, server_id: str) -> Server | None:
        doc = next((d for d in self.docs if d["_id"] == server_id), None)
        if doc is None:
            return None
        now = datetime(2026, 1, 1, tzinfo=UTC)
        return Server(
            _id=doc["_id"],
            name=doc["name"],
            identity=Identity(vendor=Vendor.DELL),
            revision=doc["revision"],
            created_at=now,
            updated_at=now,
            aci=ServerAci.model_validate(doc["aci"]) if doc.get("aci") else None,
        )


@dataclass
class _Cache:
    macs: dict[str, tuple[str, str, str]] = field(default_factory=dict)

    async def mac_map(self) -> dict[str, tuple[str, str, str]]:
        return dict(self.macs)

    async def put_mac(self, key: str, leaf: str, port: str) -> None:
        self.macs[key] = (leaf, port, datetime.now(UTC).isoformat())

    async def delete_mac(self, key: str) -> None:
        self.macs.pop(key, None)


@dataclass
class _Fabric:
    answers: dict[str, LeafPort] = field(default_factory=dict)
    info: InterfaceInfo = field(default_factory=lambda: InterfaceInfo(InterfaceKind.OK, _INFO))
    looked_up: list[str] = field(default_factory=list)
    interface_calls: int = 0
    locations: dict[str, LeafPort] = field(default_factory=dict)
    located: list[str] = field(default_factory=list)

    async def mac_location(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
        self.located.append(mac)
        return self.locations.get(mac, LeafPort(LookupKind.MISS, detail="mac not found in fabric"))

    async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
        self.looked_up.append(mac)
        return self.answers.get(
            mac, LeafPort(LookupKind.MISS, detail="backplane mac not found in the fabric")
        )

    async def interface_info(
        self, fabric: str, leaf_dn: str, interface: str, not_after: float = 0.0
    ) -> InterfaceInfo:
        self.interface_calls += 1
        return self.info


@dataclass
class _Reader:
    readings: dict[str, SwitchReading]
    hosts: list[str] = field(default_factory=list)

    async def read(self, host: str) -> SwitchReading:
        self.hosts.append(host)
        return self.readings[host]


@dataclass
class _Audit:
    events: list[dict[str, Any]] = field(default_factory=list)

    async def record(self, event_type: EventType, *, actor: Actor, **kwargs: Any) -> None:
        self.events.append({"type": event_type, "actor": actor, **kwargs})


def _service(
    repo: _Repo,
    reader: _Reader,
    fabric: _Fabric | None = None,
    cache: _Cache | None = None,
    audit: _Audit | None = None,
    **config: Any,
) -> tuple[AciMappingService, _Fabric, _Cache, _Audit]:
    fabric = fabric or _Fabric()
    cache = cache or _Cache()
    audit = audit or _Audit()
    service = AciMappingService(
        repo=repo,
        cache=cache,
        fabric=fabric,
        reader=reader,
        audit=audit,
        config=AciConfig(site_fabric=config.pop("site_fabric", {"sitea": "Fabric-A"}), **config),
    )
    return service, fabric, cache, audit


def _resolved(leaf: str = "Leaf-101-F1-P1-R1-U01", port: str = "1/36") -> LeafPort:
    return LeafPort(LookupKind.RESOLVED, leaf=leaf, port=port)


async def test_writes_a_first_scan_caches_it_and_audits_it() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A, "No Link"))})
    service, _, cache, audit = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))

    summary = await service.run()

    assert summary.written == 1
    aci = ServerAci.model_validate(repo.docs[0]["aci"])
    assert aci.fabric == "Fabric-A"
    assert [n.nic_fqdd for n in aci.nics] == ["NIC.Integrated.1-1-1"]
    assert aci.nics[0].leaf_dn == "topology/pod-1/node-101"
    assert aci.nics[0].mode == "trunk"
    assert cache.macs[f"Fabric-A|{_MAC_A}"][:2] == ("Leaf-101-F1-P1-R1-U01", "1/36")
    assert audit.events[0]["type"] is EventType.ACI_CHANGED
    assert audit.events[0]["actor"] == ACI_ACTOR
    assert audit.events[0]["data"]["first_scan"] is True


async def test_a_second_identical_run_writes_nothing_and_looks_nothing_up() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, fabric, _, audit = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))
    await service.run()
    revision = repo.docs[0]["revision"]

    summary = await service.run()

    assert summary.unchanged == 1
    assert summary.written == 0
    assert summary.mac_cache_hits == 1
    assert fabric.interface_calls == 2
    assert fabric.looked_up == [_MAC_A]
    assert repo.docs[0]["revision"] == revision
    assert len(audit.events) == 1


async def test_excluded_unmapped_and_bmc_less_servers_are_untouched() -> None:
    stored = {"observed_at": "2026-01-01T00:00:00Z", "fabric": "Fabric-X", "nics": []}
    repo = _Repo(
        [
            _doc("gpu-01", aci=stored),
            _doc("dell-02", site="sitez", aci=stored),
            _doc("dell-03", host=None),
        ]
    )
    service, *_ = _service(repo, _Reader({}), exclude=["gpu-"])

    summary = await service.run()

    assert (summary.excluded, summary.unmapped_site, summary.no_bmc) == (1, 1, 1)
    assert summary.scanned == 0
    assert repo.writes == []
    assert repo.docs[0]["aci"] == stored
    assert any("INVENTORY_ACI_SITE_FABRIC_MAP" in line for line in summary.errors)


async def test_a_failed_idrac_read_keeps_the_stored_aci() -> None:
    stored = {"observed_at": "2026-01-01T00:00:00Z", "fabric": "Fabric-A", "nics": []}
    repo = _Repo([_doc("dell-01", aci=stored)])
    reader = _Reader({"10.0.0.1": SwitchReading(None, "RedfishProtocolError: HTTP 404: not found")})
    service, *_ = _service(repo, reader)

    summary = await service.run()

    assert summary.redfish_failures == 1
    assert repo.docs[0]["aci"] == stored
    assert "404" in summary.errors[0]


async def test_no_nic_up_is_written_as_an_empty_list() -> None:
    repo = _Repo([_doc("dell-01")])
    service, *_ = _service(repo, _Reader({"10.0.0.1": SwitchReading(_conns("No Link"))}))

    await service.run()

    assert repo.docs[0]["aci"]["nics"] == []


async def test_a_shared_mac_is_looked_up_once() -> None:
    repo = _Repo([_doc("dell-01"), _doc("dell-02", host="10.0.0.2")])
    reader = _Reader(
        {
            "10.0.0.1": SwitchReading(_conns(_MAC_A)),
            "10.0.0.2": SwitchReading(_conns(_MAC_A.upper())),
        }
    )
    service, fabric, *_ = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))

    await service.run()

    assert fabric.looked_up == [_MAC_A]


async def test_a_dropped_trailing_zero_is_looked_up_with_zero_appended_first() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns("00:3a:9c:4c:38:8"))})
    fabric = _Fabric({"00:3a:9c:4c:38:80": _resolved("Leaf-119-F1-P1-R1-U04", "1/32")})
    service, fabric, cache, _ = _service(repo, reader, fabric)

    await service.run()

    assert fabric.looked_up == ["00:3a:9c:4c:38:80"]
    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-119-F1-P1-R1-U04"
    assert "Fabric-A|00:3a:9c:4c:38:80" in cache.macs


async def test_a_lost_last_byte_uses_the_fixup() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns("38:aa:09:dc:1b:"))})
    fabric = _Fabric({"38:aa:09:dc:1b:aa": _resolved()})
    service, fabric, *_ = _service(
        repo, reader, fabric, mac_fixups={"38:aa:09:dc:1b:": "38:aa:09:dc:1b:aa"}
    )

    await service.run()

    assert fabric.looked_up == ["38:aa:09:dc:1b:aa"]
    assert repo.docs[0]["aci"]["nics"][0]["status"] == "ok"


async def test_a_link_down_nic_is_looked_up_and_keeps_its_details() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A, stale=True))})
    fabric = _Fabric({_MAC_A: _resolved()})
    service, fabric, *_ = _service(repo, reader, fabric)

    await service.run()

    nic = repo.docs[0]["aci"]["nics"][0]
    assert fabric.looked_up == [_MAC_A]
    assert (nic["status"], nic["stale"], nic["leaf"]) == (AciNicStatus.LINK_DOWN, True, nic["leaf"])
    assert nic["leaf"]


async def test_a_link_down_nic_the_fabric_no_longer_knows_keeps_its_last_data() -> None:
    repo = _Repo([_doc("dell-01")])
    up = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, *_ = _service(repo, up, _Fabric({_MAC_A: _resolved()}))
    await service.run()
    before = repo.docs[0]["aci"]["nics"][0]["leaf"]
    down = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A, stale=True))})
    service, *_ = _service(repo, down, _Fabric({}), cache=_Cache())

    await service.run()

    nic = repo.docs[0]["aci"]["nics"][0]
    assert (nic["status"], nic["leaf"]) == (AciNicStatus.LINK_DOWN, before)


async def test_a_miss_is_recorded_and_never_cached() -> None:
    repo = _Repo([_doc("dell-01")])
    service, _, cache, _ = _service(repo, _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))}))

    summary = await service.run()

    assert summary.mac_misses == 1
    assert cache.macs == {}
    nic = repo.docs[0]["aci"]["nics"][0]
    assert (nic["status"], nic["error"]) == ("unresolved", "backplane mac not found in the fabric")


async def test_a_429_skip_keeps_last_known_data_and_is_retried_next_run() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, *_ = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))
    await service.run()
    first = repo.docs[0]["aci"]

    skipping = _Fabric(
        {_MAC_A: LeafPort(LookupKind.SKIPPED, detail="every BCS account was rate-limited")}
    )
    service, *_ = _service(repo, reader, skipping, cache=_Cache())
    summary = await service.run()

    assert summary.mac_skipped == 1
    assert summary.unchanged == 1
    assert repo.docs[0]["aci"] == first


async def test_the_lookup_budget_skips_the_rest() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A, _MAC_B))})
    service, fabric, *_ = _service(
        repo, reader, _Fabric({_MAC_A: _resolved(), _MAC_B: _resolved()}), lookup_budget_seconds=0
    )

    summary = await service.run()

    assert fabric.looked_up == []
    assert summary.mac_skipped == 2


async def test_a_bad_interface_answer_is_not_cached() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    fabric = _Fabric(
        {_MAC_A: _resolved()}, info=InterfaceInfo(InterfaceKind.ERROR, {}, "might not be ethernet")
    )
    service, *_ = _service(repo, reader, fabric)

    await service.run()

    assert repo.docs[0]["aci"]["nics"][0]["status"] == "interface_error"


async def test_a_cas_conflict_is_retried_on_the_fresh_revision() -> None:
    repo = _Repo([_doc("dell-01")], fail_cas=2)
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, *_ = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))

    summary = await service.run()

    assert summary.written == 1
    assert summary.conflicts == 0


async def test_a_server_still_changing_after_every_attempt_is_a_conflict() -> None:
    repo = _Repo([_doc("dell-01")], fail_cas=3)
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, _, _, audit = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))

    summary = await service.run()

    assert summary.conflicts == 1
    assert repo.writes == []
    assert audit.events == []


async def test_a_dry_run_writes_nothing_anywhere() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, _, cache, audit = _service(repo, reader, _Fabric({_MAC_A: _resolved()}), dry_run=True)

    summary = await service.run()

    assert summary.written == 1
    assert repo.writes == []
    assert cache.macs == {}
    assert audit.events == []


async def test_the_site_match_ignores_case() -> None:
    repo = _Repo([_doc("dell-01", site="SiteA")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, *_ = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))

    summary = await service.run()

    assert summary.unmapped_site == 0
    assert summary.written == 1


@dataclass
class _RaisingReader:
    async def read(self, host: str) -> SwitchReading:
        if host == "10.0.0.1":
            raise RuntimeError("bad host")
        return SwitchReading(_conns(_MAC_A))


async def test_a_reader_that_raises_fails_only_its_own_server() -> None:
    repo = _Repo([_doc("dell-01"), _doc("dell-02", host="10.0.0.2")])
    service = AciMappingService(
        repo=repo,
        cache=_Cache(),
        fabric=_Fabric({_MAC_A: _resolved()}),
        reader=_RaisingReader(),
        audit=_Audit(),
        config=AciConfig(site_fabric={"sitea": "Fabric-A"}),
    )

    summary = await service.run()

    assert summary.redfish_failures == 1
    assert [server_id for server_id, _ in repo.writes] == ["srv_dell-02"]
    assert any("RuntimeError" in line for line in summary.errors)


@dataclass
class _BrokenRepo(_Repo):
    async def set_aci(self, server_id: str, aci: dict[str, Any], *, expected_revision: int) -> bool:
        if server_id == "srv_dell-01":
            raise ConnectionError("mongo blip")
        return await super().set_aci(server_id, aci, expected_revision=expected_revision)


async def test_a_failed_write_never_stops_the_servers_after_it() -> None:
    repo = _BrokenRepo([_doc("dell-01"), _doc("dell-02", host="10.0.0.2")])
    reader = _Reader(
        {"10.0.0.1": SwitchReading(_conns(_MAC_A)), "10.0.0.2": SwitchReading(_conns(_MAC_A))}
    )
    service, *_ = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))

    summary = await service.run()

    assert summary.written == 1
    assert [server_id for server_id, _ in repo.writes] == ["srv_dell-02"]
    assert any(line.startswith("[write] dell-01") for line in summary.errors)


@dataclass
class _RacingRepo(_Repo):
    newer: dict[str, Any] = field(default_factory=dict)

    async def set_aci(self, server_id: str, aci: dict[str, Any], *, expected_revision: int) -> bool:
        doc = self.docs[0]
        if self.newer:
            doc["aci"], doc["revision"], self.newer = self.newer, doc["revision"] + 1, {}
        return await super().set_aci(server_id, aci, expected_revision=expected_revision)


async def test_a_conflict_rebuilds_over_the_newer_write_and_never_blanks_it() -> None:
    newer = ServerAci(
        observed_at="2026-11-30T00:00:00Z",
        fabric="Fabric-A",
        nics=[
            AciNic(
                nic_fqdd="NIC.Integrated.1-1-1",
                switch_port_mac=_MAC_A,
                switch_port_label="Eth1/1",
                leaf="Leaf-101-F1-P1-R1-U01",
                port="1/36",
            )
        ],
    ).model_dump(mode="json")
    repo = _RacingRepo([_doc("dell-01")], newer=newer)
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    skipped = _Fabric({_MAC_A: LeafPort(LookupKind.SKIPPED, detail="every account rate-limited")})
    service, *_ = _service(repo, reader, skipped)

    summary = await service.run()

    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-101-F1-P1-R1-U01"
    assert summary.unchanged == 1
    assert summary.written == 0


async def test_an_unread_switch_mac_keeps_the_stored_nic() -> None:
    stored = ServerAci(
        observed_at="2026-11-30T00:00:00Z",
        fabric="Fabric-A",
        nics=[AciNic(nic_fqdd="NIC.Integrated.1-1-1", switch_port_mac=_MAC_A, leaf="Leaf-101")],
    ).model_dump(mode="json")
    repo = _Repo([_doc("dell-01", aci=stored)])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(UNREAD))})
    service, fabric, *_ = _service(repo, reader)

    summary = await service.run()

    assert fabric.looked_up == []
    assert summary.unchanged == 1
    assert repo.writes == []


_OLD = "2020-01-01T00:00:00+00:00"


def _cached_mac(leaf: str, port: str, resolved_at: str) -> _Cache:
    return _Cache(macs={f"Fabric-A|{_MAC_A}": (leaf, port, resolved_at)})


async def _run_one(cache: _Cache, fabric: _Fabric) -> tuple[_Repo, AciRunSummary]:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, *_ = _service(repo, reader, fabric, cache)
    return repo, await service.run()


async def test_a_fresh_cached_mac_is_not_looked_up_again() -> None:
    cache = _cached_mac("Leaf-101", "1/36", datetime.now(UTC).isoformat())
    fabric = _Fabric()

    await _run_one(cache, fabric)

    assert fabric.looked_up == []


async def test_an_old_cached_mac_is_verified_and_a_move_is_followed() -> None:
    cache = _cached_mac("Leaf-101", "1/36", _OLD)
    fabric = _Fabric({_MAC_A: _resolved("Leaf-205", "1/7")})

    repo, summary = await _run_one(cache, fabric)

    assert (summary.mac_reverified, summary.mac_moved) == (1, 1)
    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-205"
    assert cache.macs[f"Fabric-A|{_MAC_A}"][:2] == ("Leaf-205", "1/7")


async def test_a_rate_limited_verification_keeps_the_cached_answer() -> None:
    cache = _cached_mac("Leaf-101", "1/36", _OLD)
    fabric = _Fabric({_MAC_A: LeafPort(LookupKind.SKIPPED, detail="every account rate-limited")})

    repo, summary = await _run_one(cache, fabric)

    assert summary.mac_reverified == 0
    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-101"
    assert cache.macs[f"Fabric-A|{_MAC_A}"][2] == _OLD


async def test_an_old_mac_the_fabric_no_longer_knows_is_forgotten() -> None:
    cache = _cached_mac("Leaf-101", "1/36", _OLD)

    repo, _ = await _run_one(cache, _Fabric())

    assert cache.macs == {}
    assert repo.docs[0]["aci"]["nics"][0]["status"] == "unresolved"


async def test_a_port_error_on_a_cached_mac_looks_the_mac_up_again() -> None:
    cache = _cached_mac("Leaf-101", "1/36", datetime.now(UTC).isoformat())
    fabric = _Fabric({_MAC_A: _resolved("Leaf-205", "1/7")})
    fabric.info = InterfaceInfo(InterfaceKind.ERROR, {}, "might not be ethernet")

    repo, summary = await _run_one(cache, fabric)

    assert fabric.looked_up == [_MAC_A]
    assert summary.mac_moved == 1
    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-205"


async def test_a_link_down_nic_is_never_reverified_even_when_old_or_erroring() -> None:
    cache = _cached_mac("Leaf-101", "1/36", _OLD)
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A, stale=True))})
    fabric = _Fabric()
    fabric.info = InterfaceInfo(InterfaceKind.ERROR, {}, "might not be ethernet")
    service, *_ = _service(repo, reader, fabric, cache)

    await service.run()

    assert fabric.looked_up == []
    assert f"Fabric-A|{_MAC_A}" in cache.macs


async def test_a_resolved_server_is_written_before_the_next_lookup() -> None:
    repo = _Repo([_doc("dell-01"), _doc("dell-02", host="10.0.0.2")])
    reader = _Reader(
        {"10.0.0.1": SwitchReading(_conns(_MAC_A)), "10.0.0.2": SwitchReading(_conns(_MAC_B))}
    )
    written_at_lookup: list[int] = []

    @dataclass
    class _Watching(_Fabric):
        async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
            written_at_lookup.append(len(repo.writes))
            return await _Fabric.leaf_port(self, fabric, mac)

    service, *_ = _service(repo, reader, _Watching({_MAC_A: _resolved(), _MAC_B: _resolved()}))

    await service.run()

    assert written_at_lookup == [0, 1]


async def test_a_fully_cached_server_is_written_before_any_lookup() -> None:
    repo = _Repo([_doc("dell-01"), _doc("dell-02", host="10.0.0.2")])
    reader = _Reader(
        {"10.0.0.1": SwitchReading(_conns(_MAC_B)), "10.0.0.2": SwitchReading(_conns(_MAC_A))}
    )
    written: list[list[str]] = []

    @dataclass
    class _Watching(_Fabric):
        async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
            written.append([server_id for server_id, _ in repo.writes])
            return await _Fabric.leaf_port(self, fabric, mac)

    cache = _cached_mac("Leaf-101", "1/36", datetime.now(UTC).isoformat())
    service, *_ = _service(repo, reader, _Watching({_MAC_B: _resolved()}), cache)

    await service.run()

    assert written == [["srv_dell-02"]]


async def test_a_job_killed_mid_lookups_keeps_the_servers_already_written() -> None:
    repo = _Repo([_doc("dell-01"), _doc("dell-02", host="10.0.0.2")])
    reader = _Reader(
        {"10.0.0.1": SwitchReading(_conns(_MAC_A)), "10.0.0.2": SwitchReading(_conns(_MAC_B))}
    )

    @dataclass
    class _Dying(_Fabric):
        async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
            if mac == _MAC_B:
                raise asyncio.CancelledError
            return await _Fabric.leaf_port(self, fabric, mac)

    service, *_ = _service(repo, reader, _Dying({_MAC_A: _resolved()}))

    with pytest.raises(asyncio.CancelledError):
        await service.run()

    assert [server_id for server_id, _ in repo.writes] == ["srv_dell-01"]


async def test_an_old_mac_that_moved_rewrites_its_server_and_counts_it_once() -> None:
    cache = _cached_mac("Leaf-101", "1/36", _OLD)
    fabric = _Fabric({_MAC_A: _resolved("Leaf-205", "1/7")})

    repo, summary = await _run_one(cache, fabric)

    assert [aci["nics"][0]["leaf"] for _, aci in repo.writes] == ["Leaf-101", "Leaf-205"]
    assert (summary.written, summary.unchanged, summary.conflicts) == (1, 0, 0)


async def test_one_port_shared_by_two_cached_servers_is_read_once() -> None:
    repo = _Repo([_doc("dell-01"), _doc("dell-02", host="10.0.0.2")])
    reader = _Reader(
        {"10.0.0.1": SwitchReading(_conns(_MAC_A)), "10.0.0.2": SwitchReading(_conns(_MAC_A))}
    )
    cache = _cached_mac("Leaf-101", "1/36", datetime.now(UTC).isoformat())
    service, fabric, *_ = _service(repo, reader, cache=cache)

    summary = await service.run()

    assert fabric.interface_calls == 1
    assert summary.written == 2


async def test_credentials_are_reloaded_before_every_lookup() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A, _MAC_B))})
    calls: list[int] = []
    fabric = _Fabric({_MAC_A: _resolved(), _MAC_B: _resolved()})

    async def reload() -> None:
        calls.append(len(fabric.looked_up))

    service = AciMappingService(
        repo=repo,
        cache=_Cache(),
        fabric=fabric,
        reader=reader,
        audit=_Audit(),
        config=AciConfig(site_fabric={"sitea": "Fabric-A"}),
        reload=reload,
    )

    await service.run()

    assert {0, 1} <= set(calls)


async def test_a_failing_reload_never_stops_the_run() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})

    async def reload() -> None:
        raise OSError("secret volume gone")

    service = AciMappingService(
        repo=repo,
        cache=_Cache(),
        fabric=_Fabric({_MAC_A: _resolved()}),
        reader=reader,
        audit=_Audit(),
        config=AciConfig(site_fabric={"sitea": "Fabric-A"}),
        reload=reload,
    )

    assert (await service.run()).written == 1


_ERROR_INFO = InterfaceInfo(InterfaceKind.ERROR, {}, "might not be ethernet")


@dataclass
class _YieldingFabric(_Fabric):
    """Yields like real I/O does, errors on the ports named, and counts what runs at once."""

    bad_ports: set[str] = field(default_factory=set)
    gate: asyncio.Event | None = None
    lookups_in_flight: int = 0
    most_lookups: int = 0
    ports_in_flight: int = 0
    most_ports: int = 0

    async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
        self.lookups_in_flight += 1
        self.most_lookups = max(self.most_lookups, self.lookups_in_flight)
        if self.gate is not None:
            await self.gate.wait()
        await asyncio.sleep(0)
        self.lookups_in_flight -= 1
        return await _Fabric.leaf_port(self, fabric, mac)

    async def interface_info(
        self, fabric: str, leaf_dn: str, interface: str, not_after: float = 0.0
    ) -> InterfaceInfo:
        self.ports_in_flight += 1
        self.most_ports = max(self.most_ports, self.ports_in_flight)
        await asyncio.sleep(0.001)
        self.ports_in_flight -= 1
        return _ERROR_INFO if interface in self.bad_ports else self.info


def _fleet(*macs: str) -> tuple[_Repo, _Reader]:
    docs = [_doc(f"dell-{i:02}", host=f"10.0.1.{i}") for i in range(len(macs))]
    readings = {f"10.0.1.{i}": SwitchReading(_conns(mac)) for i, mac in enumerate(macs)}
    return _Repo(docs), _Reader(readings)


def _fresh_cache(**ports: str) -> _Cache:
    now = datetime.now(UTC).isoformat()
    return _Cache(macs={f"Fabric-A|{mac}": ("Leaf-101", port, now) for mac, port in ports.items()})


async def test_two_servers_sharing_a_moved_mac_are_both_written_correctly() -> None:
    repo, reader = _fleet(_MAC_A, _MAC_A)
    fabric = _YieldingFabric({_MAC_A: _resolved("Leaf-205", "1/7")}, bad_ports={"1/36"})
    service, *_ = _service(repo, reader, fabric, _fresh_cache(**{_MAC_A: "1/36"}))

    await service.run()

    nics = [doc["aci"]["nics"][0] for doc in repo.docs]
    assert [(n["leaf"], n["status"]) for n in nics] == [("Leaf-205", "ok")] * 2
    assert fabric.looked_up == [_MAC_A]
    assert len(repo.writes) == 2


async def test_a_healthy_cached_server_is_not_held_up_by_another_ones_relookup() -> None:
    repo, reader = _fleet(_MAC_A, _MAC_B)
    gate = asyncio.Event()
    fabric = _YieldingFabric({_MAC_A: _resolved("Leaf-205", "1/7")}, bad_ports={"1/36"}, gate=gate)
    service, *_ = _service(repo, reader, fabric, _fresh_cache(**{_MAC_A: "1/36", _MAC_B: "1/2"}))

    run = asyncio.create_task(service.run())
    for _ in range(200):
        await asyncio.sleep(0.001)
        if repo.writes:
            break
    written_while_blocked = [server_id for server_id, _ in repo.writes]
    gate.set()
    await run

    assert written_while_blocked == ["srv_dell-01"]
    assert len(repo.writes) == 2


async def test_at_most_one_lookup_and_four_cached_servers_run_at_once() -> None:
    macs = [f"8c:44:a5:c1:af:{i:02x}" for i in range(24)]
    repo, reader = _fleet(*macs)
    cache = _fresh_cache(**{mac: f"1/{i}" for i, mac in enumerate(macs[:12])})
    bad = {f"1/{i}" for i in range(3)}
    fabric = _YieldingFabric({mac: _resolved("Leaf-205", f"1/{40}") for mac in macs}, bad_ports=bad)
    service, *_ = _service(repo, reader, fabric, cache)

    summary = await service.run()

    assert fabric.most_lookups == 1
    assert fabric.most_ports <= 4
    assert summary.written == 24


async def test_credentials_are_reloaded_before_a_recheck_lookup() -> None:
    reloads: list[int] = []
    seen_at_lookup: list[int] = []

    async def reload() -> None:
        reloads.append(1)

    @dataclass
    class _Spy(_Fabric):
        async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
            seen_at_lookup.append(len(reloads))
            return await _Fabric.leaf_port(self, fabric, mac)

    service = AciMappingService(
        repo=_Repo([_doc("dell-01")]),
        cache=_cached_mac("Leaf-101", "1/36", _OLD),
        fabric=_Spy({_MAC_A: _resolved("Leaf-205", "1/7")}),
        reader=_Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))}),
        audit=_Audit(),
        config=AciConfig(site_fabric={"sitea": "Fabric-A"}),
        reload=reload,
    )

    await service.run()

    # One reload as the server was processed, one more for the re-check lookup itself.
    assert seen_at_lookup == [2]


async def test_a_malformed_stored_aci_fails_only_its_own_server() -> None:
    repo, reader = _fleet(_MAC_A, _MAC_A)
    repo.docs[0]["aci"] = {"nics": "not a list"}
    service, *_ = _service(repo, reader, _Fabric({_MAC_A: _resolved()}))

    summary = await service.run()

    assert [server_id for server_id, _ in repo.writes] == ["srv_dell-01"]
    assert any(line.startswith("[write] dell-00") for line in summary.errors)


async def test_an_early_write_never_loses_the_details_a_later_write_needs() -> None:
    stored = ServerAci(
        observed_at="2026-11-30T00:00:00Z",
        fabric="Fabric-A",
        nics=[
            AciNic(
                nic_fqdd="NIC.Integrated.1-1-1",
                switch_port_mac=_MAC_A,
                leaf="Leaf-101",
                port="1/36",
                speed="100G",
            )
        ],
    ).model_dump(mode="json")
    repo = _Repo([_doc("dell-01", aci=stored)])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})

    @dataclass
    class _NewPortFails(_Fabric):
        async def interface_info(
            self, fabric: str, leaf_dn: str, interface: str, not_after: float = 0.0
        ) -> InterfaceInfo:
            if interface == "1/36":
                return InterfaceInfo(InterfaceKind.FAILED, {}, "timeout")
            return self.info

    cache = _cached_mac("Leaf-205", "1/7", _OLD)
    service, *_ = _service(repo, reader, _NewPortFails({_MAC_A: _resolved("Leaf-101")}), cache)

    await service.run()

    nic = repo.docs[0]["aci"]["nics"][0]
    assert (nic["leaf"], nic["speed"]) == ("Leaf-101", "100G")


async def test_a_conflict_on_the_second_write_keeps_the_first_one_counted() -> None:
    @dataclass
    class _SecondWriteConflicts(_Repo):
        async def set_aci(
            self, server_id: str, aci: dict[str, Any], *, expected_revision: int
        ) -> bool:
            if self.writes:
                return False
            return await _Repo.set_aci(self, server_id, aci, expected_revision=expected_revision)

    repo = _SecondWriteConflicts([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    fabric = _Fabric({_MAC_A: _resolved("Leaf-205", "1/7")})
    service, *_ = _service(repo, reader, fabric, _cached_mac("Leaf-101", "1/36", _OLD))

    summary = await service.run()

    assert (summary.written, summary.conflicts) == (1, 1)


async def test_a_recheck_that_raises_never_stops_the_rechecks_after_it() -> None:
    repo, reader = _fleet(_MAC_A, _MAC_B)
    cache = _Cache(macs={f"Fabric-A|{mac}": ("Leaf-101", "1/36", _OLD) for mac in (_MAC_A, _MAC_B)})

    @dataclass
    class _Raising(_Fabric):
        async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
            if mac == _MAC_A:
                raise RuntimeError("boom")
            return await _Fabric.leaf_port(self, fabric, mac)

    service, *_ = _service(repo, reader, _Raising({_MAC_B: _resolved("Leaf-205", "1/7")}), cache)

    summary = await service.run()

    assert repo.docs[1]["aci"]["nics"][0]["leaf"] == "Leaf-205"
    assert any(line.startswith("[mac]") for line in summary.errors)


_LIMITED = LeafPort(
    LookupKind.SKIPPED, detail="every BCS account was rate-limited", rate_limited=True
)


@dataclass
class _Time:
    now: float = 0.0
    slept: list[float] = field(default_factory=list)

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@dataclass
class _LimitedFabric(_Fabric):
    limited_for: int = 0

    async def leaf_port(self, fabric: str, mac: str, not_after: float = 0.0) -> LeafPort:
        if self.limited_for > 0:
            self.limited_for -= 1
            self.looked_up.append(mac)
            return _LIMITED
        return await _Fabric.leaf_port(self, fabric, mac)


def _timed(
    fabric: _Fabric | BcsClient, time: _Time, budget: float = 36000, reload: Any = None
) -> tuple[_Repo, AciMappingService]:
    repo = _Repo([_doc("dell-01")])
    service = AciMappingService(
        repo=repo,
        cache=_Cache(),
        fabric=fabric,
        reader=_Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))}),
        audit=_Audit(),
        config=AciConfig(site_fabric={"sitea": "Fabric-A"}, lookup_budget_seconds=budget),
        clock=time,
        sleep=time.sleep,
        reload=reload,
    )
    return repo, service


async def test_a_rate_limit_on_every_account_is_waited_out_and_the_same_mac_retried() -> None:
    time = _Time()
    fabric = _LimitedFabric({_MAC_A: _resolved()}, limited_for=4)
    repo, service = _timed(fabric, time)

    summary = await service.run()

    assert fabric.looked_up == [_MAC_A] * 5
    assert time.now == 70 + 300 + 600 + 600
    assert max(time.slept) == 60
    assert (summary.rate_limit_waits, summary.rate_limit_wait_seconds) == (4, 1570)
    assert (summary.mac_lookups, summary.mac_skipped, summary.errors) == (1, 0, [])
    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-101-F1-P1-R1-U01"


async def test_the_wait_stops_at_the_lookup_budget_and_the_server_is_still_written() -> None:
    time = _Time()
    fabric = _LimitedFabric(limited_for=100)
    repo, service = _timed(fabric, time, budget=500)

    summary = await service.run()

    # 70 and 300 fit inside 500 seconds; the 600 that would follow does not.
    assert time.now == 370
    assert summary.mac_skipped == 1
    assert repo.docs[0]["aci"]["nics"][0]["status"] == "unresolved"


async def test_new_credentials_end_a_wait_early() -> None:
    time = _Time()
    fabric = _LimitedFabric({_MAC_A: _resolved()}, limited_for=2)

    async def reload() -> bool:
        return time.now == 130

    _, service = _timed(fabric, time, reload=reload)

    await service.run()

    # 70 s, then the 300 s pause ends after its first 60 s step.
    assert time.now == 130


async def test_a_skip_that_is_not_a_rate_limit_is_never_waited_for() -> None:
    time = _Time()
    skipped = LeafPort(LookupKind.SKIPPED, detail="no usable BCS account")
    _, service = _timed(_Fabric({_MAC_A: skipped}), time)

    summary = await service.run()

    assert time.slept == []
    assert summary.mac_skipped == 1


async def test_with_the_real_client_two_limited_accounts_are_waited_out() -> None:
    time = _Time()
    lookups: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Login/getAuth":
            return httpx.Response(200, json={"answer": "jwt"})
        if request.url.path == "/leaf_port_by_mac":
            lookups.append(request.url.params["mac"])
            if len(lookups) <= 6:
                return httpx.Response(429, text="you reached 50 requests in the last hour")
            return httpx.Response(200, json={"leaf": "Leaf-101", "port": "1/36"})
        return httpx.Response(200, json=_INFO)

    client = BcsClient(
        base_url="https://bcs.example",
        accounts=[("u1", "p"), ("u2", "p")],
        verify_tls=False,
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
        clock=time,
        sleep=time.sleep,
    )
    await client.login()
    repo, service = _timed(client, time)

    summary = await service.run()

    assert lookups == [_MAC_A] * 7
    assert (summary.rate_limit_waits, summary.mac_skipped) == (3, 0)
    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-101"


async def test_a_slow_reload_during_a_pause_never_sends_a_lookup_past_the_budget() -> None:
    time = _Time()
    fabric = _LimitedFabric(limited_for=100)

    async def reload() -> bool:
        if time.slept:
            time.now += 500
        return False

    _, service = _timed(fabric, time, budget=100, reload=reload)

    summary = await service.run()

    assert fabric.looked_up == [_MAC_A]
    assert summary.mac_skipped == 1


_OWN_A, _OWN_B = "d4:04:e6:00:00:0a", "d4:04:e6:00:00:0b"


def _own(*macs: str, down: tuple[str, ...] = ()) -> list[SwitchConnection]:
    return [
        SwitchConnection(
            fqdd=f"NIC.Slot.{i + 1}-1-1",
            switch_mac="",
            switch_port=None,
            stale=m in down,
            server_mac=m,
        )
        for i, m in enumerate(macs)
    ]


async def test_a_server_with_no_switch_view_is_found_by_its_own_macs() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_own(_OWN_A, _OWN_B))})
    vpc = LeafPort(LookupKind.RESOLVED, leaf="Leaf-1109", vpc="VPC_To_Leaves_1109_1110_08")
    fabric = _Fabric(locations={_OWN_A: _resolved("Leaf-1163", "1/43"), _OWN_B: vpc})
    service, _, cache, _ = _service(repo, reader, fabric)

    summary = await service.run()

    first, second = ServerAci.model_validate(repo.docs[0]["aci"]).nics
    assert (first.status, first.leaf, first.port, first.mode) == (
        "ok",
        "Leaf-1163",
        "1/43",
        "trunk",
    )
    assert (first.server_mac, first.switch_port_mac) == (_OWN_A, None)
    assert (second.status, second.leaf, second.port) == ("vpc_dual_homed", "Leaf-1109", None)
    assert second.vpc_policy == "VPC_To_Leaves_1109_1110_08"
    assert fabric.looked_up == [] and cache.macs == {}
    assert fabric.interface_calls == 1
    assert summary.errors == []


async def test_a_mac_not_learned_is_not_an_error_and_keeps_the_last_known_port() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_own(_OWN_A, _OWN_B))})
    fabric = _Fabric(locations={_OWN_A: _resolved("Leaf-1163", "1/43")})
    service, *_ = _service(repo, reader, fabric)
    await service.run()
    fabric.locations = {}

    service, *_ = _service(repo, reader, fabric)
    summary = await service.run()

    first, second = ServerAci.model_validate(repo.docs[0]["aci"]).nics
    assert (first.status, first.leaf, first.mode, first.stale) == (
        "mac_not_learned",
        "Leaf-1163",
        "trunk",
        True,
    )
    assert (second.status, second.leaf, second.error) == ("mac_not_learned", None, None)
    assert summary.mac_not_learned == 2 and summary.errors == []


async def test_an_unused_down_port_is_left_out_and_never_asked_about() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_own(_OWN_A, _OWN_B, down=(_OWN_B,)))})
    fabric = _Fabric(locations={_OWN_A: _resolved()})
    service, *_ = _service(repo, reader, fabric)

    await service.run()

    assert [n.server_mac for n in ServerAci.model_validate(repo.docs[0]["aci"]).nics] == [_OWN_A]
    assert fabric.located == [_OWN_A]


async def test_a_skipped_location_lookup_keeps_what_is_stored() -> None:
    repo = _Repo([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_own(_OWN_A))})
    fabric = _Fabric(locations={_OWN_A: _resolved()})
    service, *_ = _service(repo, reader, fabric)
    await service.run()
    stored = repo.docs[0]["aci"]
    fabric.locations = {_OWN_A: LeafPort(LookupKind.SKIPPED, detail="BCS request failed")}

    service, *_ = _service(repo, reader, fabric)
    summary = await service.run()

    assert repo.docs[0]["aci"] == stored
    assert summary.unchanged == 1 and summary.mac_skipped == 1


class _Judge:
    def __init__(self) -> None:
        self.service = HealthPolicyService(
            policy_repo=None,  # ty: ignore[invalid-argument-type]
            registry=build_default_registry(),
        )

    async def load_policies(self) -> list[HealthPolicy]:
        return [p for p in default_system_policies() if p.policy_key == "network.not_trunk"]

    def evaluate_with_policies(self, server: Server, policies: list[HealthPolicy]) -> HealthState:
        return self.service.evaluate_with_policies(server, policies)


async def test_a_written_server_has_its_health_judged_again() -> None:
    class _Hosted(_Repo):
        async def get_by_id(self, server_id: str) -> Server | None:
            server = await super().get_by_id(server_id)
            assert server is not None
            server.classification.installation_type = InstallationType.HOSTED_CLUSTER
            server.network.interfaces = [NetworkInterface(name="NIC.1", link_state=LinkState.UP)]
            if "health" in self.docs[0]:
                server.health = self.docs[0]["health"]
            return server

    repo = _Hosted([_doc("dell-01")])
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    access = InterfaceInfo(InterfaceKind.OK, {**_INFO, "aep": "AEP_ACCESS_NoVMM"})
    audit = _Audit()
    service = AciMappingService(
        repo=repo,
        cache=_Cache(),
        fabric=_Fabric({_MAC_A: _resolved()}, info=access),
        reader=reader,
        audit=audit,
        config=AciConfig(site_fabric={"sitea": "Fabric-A"}),
        health=_Judge(),
    )

    await service.run()

    health = repo.docs[0]["health"]
    assert health.overall is HealthSeverity.CRITICAL
    assert health.reasons[0].message == "server ports are not in trunk: NIC.Integrated.1-1-1"
    assert [e["type"] for e in audit.events] == [EventType.ACI_CHANGED, EventType.HEALTH_CHANGED]


def _server(doc: dict[str, Any]) -> Server:
    """A stored Dell server for `refresh_server`, from a job projection."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return Server.model_validate(
        {
            "_id": doc["_id"],
            "name": doc["name"],
            "site_id": doc["site_id"],
            "identity": {"vendor": "dell"},
            "network": {"bmc": {"host": doc["network"]["bmc"]["host"]}},
            "revision": doc["revision"],
            "created_at": now,
            "updated_at": now,
            "aci": doc.get("aci"),
        }
    )


async def test_a_live_refresh_reads_a_cached_macs_port_and_asks_bcs_nothing_limited() -> None:
    repo = _Repo([_doc("dell-01")])
    cache = _Cache(
        {f"Fabric-A|{_MAC_A}": ("Leaf-101-F1-P1-R1-U01", "1/36", "2026-12-01T00:00:00Z")}
    )
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))})
    service, fabric, *_ = _service(repo, reader, cache=cache)

    written = await service.refresh_server(_server(repo.docs[0]), timeout_seconds=5)

    nic = repo.docs[0]["aci"]["nics"][0]
    assert written is not None
    assert (fabric.looked_up, fabric.located) == ([], [])
    assert (nic["leaf"], nic["port"], nic["aep"]) == (
        "Leaf-101-F1-P1-R1-U01",
        "1/36",
        "AEP_FabricA",
    )


async def test_a_live_refresh_keeps_the_stored_answer_for_a_mac_the_job_never_resolved() -> None:
    repo = _Repo([_doc("dell-01")])
    service, *_ = _service(
        repo, _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A))}), _Fabric({_MAC_A: _resolved()})
    )
    await service.run()
    before = repo.docs[0]["aci"]["nics"][0]["leaf"]
    reader = _Reader({"10.0.0.1": SwitchReading(_conns(_MAC_A, stale=True))})
    service, fabric, *_ = _service(repo, reader, cache=_Cache())

    await service.refresh_server(_server(repo.docs[0]), timeout_seconds=5)

    nic = repo.docs[0]["aci"]["nics"][0]
    assert fabric.looked_up == []
    assert (nic["status"], nic["leaf"]) == (AciNicStatus.LINK_DOWN, before)


async def test_a_live_refresh_of_an_own_mac_nic_reads_its_stored_port_again() -> None:
    mac = "d4:04:e6:00:00:0a"
    own = [SwitchConnection("NIC.Slot.1-1-1", "", None, stale=False, server_mac=mac)]
    repo = _Repo([_doc("dell-01")])
    located = _Fabric(locations={mac: _resolved()})
    service, *_ = _service(repo, _Reader({"10.0.0.1": SwitchReading(own)}), located)
    await service.run()
    reader = _Reader({"10.0.0.1": SwitchReading(own)})
    service, fabric, *_ = _service(repo, reader)

    await service.refresh_server(_server(repo.docs[0]), timeout_seconds=5)

    assert fabric.located == []
    assert fabric.interface_calls == 1
    assert repo.docs[0]["aci"]["nics"][0]["leaf"] == "Leaf-101-F1-P1-R1-U01"


async def test_a_live_refresh_never_turns_an_unlearned_mac_into_ok() -> None:
    mac = "d4:04:e6:00:00:0a"
    own = [SwitchConnection("NIC.Slot.1-1-1", "", None, stale=False, server_mac=mac)]
    repo = _Repo([_doc("dell-01")])
    service, *_ = _service(
        repo, _Reader({"10.0.0.1": SwitchReading(own)}), _Fabric(locations={mac: _resolved()})
    )
    await service.run()
    nic = repo.docs[0]["aci"]["nics"][0]
    nic.update(status=AciNicStatus.MAC_NOT_LEARNED, stale=True)
    service, fabric, *_ = _service(repo, _Reader({"10.0.0.1": SwitchReading(own)}))

    await service.refresh_server(_server(repo.docs[0]), timeout_seconds=5)

    assert fabric.interface_calls == 0
    assert repo.docs[0]["aci"]["nics"][0]["status"] == AciNicStatus.MAC_NOT_LEARNED


async def test_the_interface_gate_follows_the_live_width() -> None:
    from app.application.services.aci_mapping import _Gate

    width = {"now": 1}
    gate = _Gate(lambda: width["now"])
    inside = 0
    peak = 0

    async def use() -> None:
        nonlocal inside, peak
        async with gate:
            inside += 1
            peak = max(peak, inside)
            await asyncio.sleep(0.01)
            inside -= 1

    await asyncio.gather(*(use() for _ in range(6)))
    assert peak == 1
    width["now"] = 3
    await asyncio.gather(*(use() for _ in range(6)))
    assert peak == 3
