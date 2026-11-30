"""`Server.aci` in real Mongo: job targets, CAS write, caches, ingest carry-forward (ADR-0073)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from datetime import timedelta
from typing import Any

import pytest

from app.application.services.ingest import IngestService
from app.domain.models.aci import AciNic, AciNicStatus, ServerAci
from app.domain.models.server import Server
from app.domain.ports.provider import ProviderServer, ServerIdentity, ServerInventoryProvider
from app.domain.value_objects.site import site_catalog
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.aci_cache_repository import MongoAciCacheRepository
from app.infrastructure.mongodb.indexes import (
    ACI_INTERFACE_CACHE_COLLECTION,
    ACI_MAC_CACHE_COLLECTION,
)
from app.infrastructure.mongodb.manager_repository import MongoManagerRepository
from app.infrastructure.mongodb.server_repository import MongoServerRepository
from app.infrastructure.mongodb.site_repository import MongoSiteRepository
from app.utils.timeutil import utcnow

pytestmark = pytest.mark.integration

_CURSOR_SECRET = "test-cursor-secret"

_ACI = ServerAci(
    observed_at="2026-11-29T06:00:00Z",
    fabric="Fabric-TLV",
    nics=[
        AciNic(
            nic_fqdd="NIC.Integrated.1-1-1",
            switch_port_mac="8c:44:a5:c1:af:50",
            switch_port_label="Eth1/36",
            leaf="Leaf-101",
            leaf_dn="topology/pod-1/node-101",
            port="1/36",
            speed="25G",
            gbic="SFP-H25GB-AOC2M",
            aep="AEP_Fabric",
            mode="trunk",
            vpc_policy="VPC_R1_U01",
            static_bindings=["TenantA|App_Q|Q-PXE vlan-160 trunk"],
            lldp="no lldp is detected on the other side",
            cdp="no cdp is detected on the other side",
        ),
        AciNic(
            nic_fqdd="NIC.Integrated.1-2-1",
            switch_port_mac="8c:44:a5:c1:af:51",
            leaf="Leaf-102",
            leaf_dn="topology/pod-1/node-102",
            port="1/5/4",
            status=AciNicStatus.INTERFACE_ERROR,
            error="might not be ethernet or might be breakout port",
        ),
    ],
)


class _Provider(ServerInventoryProvider):
    """Yields the records it is handed."""

    provider_type = "test"

    def __init__(self, *servers: ProviderServer) -> None:
        super().__init__()
        self._servers = servers

    async def health_check(self) -> None:
        return

    async def get_one(self, identity: ServerIdentity) -> ProviderServer | None:
        raise NotImplementedError

    async def _list_servers(self) -> AsyncGenerator[ProviderServer, None]:
        for server in self._servers:
            yield server


def _record(**overrides: Any) -> ProviderServer:
    """A minimal Dell server."""
    base: dict[str, Any] = {
        "external_id": "ome-1",
        "vendor": "dell",
        "name": "ocp-tlv-compute-01",
        "serial": "DELLACI1",
        "model": "PowerEdge R750",
        "bmc_address_raw": "10.0.0.11",
        "nic_macs": ("00:00:5e:00:53:01",),
    }
    base.update(overrides)
    return ProviderServer(**base)


def _repo(mongo: MongoClientHolder) -> MongoServerRepository:
    return MongoServerRepository(mongo, cursor_secret=_CURSOR_SECRET)


def _service(mongo: MongoClientHolder) -> IngestService:
    return IngestService(
        sites=site_catalog(""),
        server_repo=_repo(mongo),
        site_repo=MongoSiteRepository(mongo),
        manager_repo=MongoManagerRepository(mongo),
    )


async def _all(mongo: MongoClientHolder) -> list[Server]:
    page = await _repo(mongo).list_page(
        filters={},
        search=None,
        sort="name",
        sort_desc=False,
        cursor=None,
        page_size=50,
        with_count=False,
    )
    return list(page.items)


async def _seed_with_aci(mongo: MongoClientHolder) -> Server:
    """Ingest one Dell server, then write `_ACI` onto it the way the job does."""
    await _service(mongo).ingest(_Provider(_record()))
    [server] = await _all(mongo)
    assert await _repo(mongo).set_aci(
        server.id, _ACI.model_dump(mode="json"), expected_revision=server.revision
    )
    [stored] = await _all(mongo)
    assert stored.aci == _ACI
    return stored


@pytest.fixture
async def aci_caches(mongo_holder: MongoClientHolder) -> AsyncIterator[MongoAciCacheRepository]:
    for name in (ACI_MAC_CACHE_COLLECTION, ACI_INTERFACE_CACHE_COLLECTION):
        await mongo_holder.db[name].delete_many({})
    try:
        yield MongoAciCacheRepository(mongo_holder)
    finally:
        for name in (ACI_MAC_CACHE_COLLECTION, ACI_INTERFACE_CACHE_COLLECTION):
            await mongo_holder.db[name].delete_many({})


async def test_aci_targets_are_dell_only_projected_and_sorted_by_name(
    mongo_holder: MongoClientHolder,
) -> None:
    await _service(mongo_holder).ingest(
        _Provider(
            _record(external_id="d-2", serial="D2", name="zz-dell"),
            _record(external_id="d-1", serial="D1", name="aa-dell", bmc_address_raw="10.0.0.12"),
            _record(external_id="c-1", vendor="cisco", serial="C1", name="mm-cisco"),
            _record(external_id="h-1", vendor="hp", serial="H1", name="bb-hpe"),
        )
    )

    targets = await _repo(mongo_holder).aci_targets()

    assert [t["name"] for t in targets] == ["aa-dell", "zz-dell"]
    for target in targets:
        assert set(target) <= {"_id", "name", "site_id", "network", "revision", "aci"}
        assert {"_id", "name", "revision"} <= set(target)
        assert set(target["network"]) == {"bmc"}
        assert set(target["network"]["bmc"]) == {"host"}
        assert "identity" not in target and "hardware" not in target
    assert targets[0]["network"]["bmc"]["host"] == "10.0.0.12"


async def test_set_aci_writes_bumps_revision_and_updated_at(
    mongo_holder: MongoClientHolder,
) -> None:
    await _service(mongo_holder).ingest(_Provider(_record()))
    [before] = await _all(mongo_holder)
    repo = _repo(mongo_holder)

    written = await repo.set_aci(
        before.id, _ACI.model_dump(mode="json"), expected_revision=before.revision
    )

    after = await repo.get_by_id(before.id)
    assert written is True
    assert after is not None
    assert after.aci == _ACI
    assert after.revision == before.revision + 1
    assert after.updated_at > before.updated_at
    [target] = await repo.aci_targets()
    assert target["aci"] == _ACI.model_dump(mode="json")
    assert target["revision"] == before.revision + 1


async def test_set_aci_on_a_stale_revision_writes_nothing(
    mongo_holder: MongoClientHolder,
) -> None:
    await _service(mongo_holder).ingest(_Provider(_record()))
    [before] = await _all(mongo_holder)
    repo = _repo(mongo_holder)

    written = await repo.set_aci(
        before.id, _ACI.model_dump(mode="json"), expected_revision=before.revision - 1
    )

    after = await repo.get_by_id(before.id)
    assert written is False
    assert after is not None
    assert after.aci is None
    assert after.revision == before.revision
    assert after.updated_at == before.updated_at


async def test_the_mac_cache_round_trips(aci_caches: MongoAciCacheRepository) -> None:
    await aci_caches.put_mac("Fabric-TLV|8c:44:a5:c1:af:50", "Leaf-101", "1/36")
    await aci_caches.put_mac("Fabric-BAT|8c:44:a5:c1:af:51", "Leaf-201", "1/5/4")
    await aci_caches.put_mac("Fabric-TLV|8c:44:a5:c1:af:50", "Leaf-102", "1/37")

    cached = await aci_caches.mac_map()
    assert {key: value[:2] for key, value in cached.items()} == {
        "Fabric-TLV|8c:44:a5:c1:af:50": ("Leaf-102", "1/37"),
        "Fabric-BAT|8c:44:a5:c1:af:51": ("Leaf-201", "1/5/4"),
    }
    assert all(resolved_at for _, _, resolved_at in cached.values())


async def test_the_interface_cache_honours_its_max_age(
    mongo_holder: MongoClientHolder, aci_caches: MongoAciCacheRepository
) -> None:
    fresh_key = "Fabric-TLV|topology/pod-1/node-101|eth1/36"
    old_key = "Fabric-TLV|topology/pod-1/node-102|eth1/37"
    await aci_caches.put_interface(fresh_key, {"speed": "25G"})
    await mongo_holder.db[ACI_INTERFACE_CACHE_COLLECTION].insert_one(
        {
            "_id": old_key,
            "data": {"speed": "10G"},
            "cached_at": (utcnow() - timedelta(days=8)).isoformat(),
        }
    )

    assert await aci_caches.interface_map(timedelta(days=7)) == {fresh_key: {"speed": "25G"}}
    assert set(await aci_caches.interface_map(timedelta(days=30))) == {fresh_key, old_key}


async def test_purging_the_interface_cache_counts_and_keeps_the_mac_cache(
    aci_caches: MongoAciCacheRepository,
) -> None:
    await aci_caches.put_mac("Fabric-TLV|8c:44:a5:c1:af:50", "Leaf-101", "1/36")
    for port in ("eth1/1", "eth1/2", "eth1/3"):
        await aci_caches.put_interface(f"Fabric-TLV|topology/pod-1/node-101|{port}", {})

    assert await aci_caches.purge_interfaces() == 3
    assert await aci_caches.interface_map(timedelta(days=7)) == {}
    assert await aci_caches.purge_interfaces() == 0
    assert len(await aci_caches.mac_map()) == 1


async def test_a_changed_collection_keeps_aci(mongo_holder: MongoClientHolder) -> None:
    stored = await _seed_with_aci(mongo_holder)

    summary = await _service(mongo_holder).ingest(_Provider(_record(model="PowerEdge R760")))

    [after] = await _all(mongo_holder)
    assert summary.updated == 1
    assert after.model == "PowerEdge R760"
    assert after.revision == stored.revision + 1
    assert after.aci == _ACI


async def test_an_identical_collection_keeps_aci_and_is_skipped(
    mongo_holder: MongoClientHolder,
) -> None:
    stored = await _seed_with_aci(mongo_holder)

    summary = await _service(mongo_holder).ingest(_Provider(_record()))

    [after] = await _all(mongo_holder)
    assert (summary.unchanged, summary.updated) == (1, 0)
    assert after.revision == stored.revision
    assert after.updated_at == stored.updated_at
    assert after.aci == _ACI


async def test_ingest_one_keeps_aci(mongo_holder: MongoClientHolder) -> None:
    await _seed_with_aci(mongo_holder)

    returned = await _service(mongo_holder).ingest_one(
        _record(model="PowerEdge R760"), provider_type="test"
    )

    [after] = await _all(mongo_holder)
    assert returned.aci == _ACI
    assert after.aci == _ACI


async def test_a_document_without_an_aci_key_loads_as_none(
    mongo_holder: MongoClientHolder,
) -> None:
    await _service(mongo_holder).ingest(_Provider(_record()))
    [server] = await _all(mongo_holder)
    await mongo_holder.db["servers"].update_one({"_id": server.id}, {"$unset": {"aci": ""}})
    raw = await mongo_holder.db["servers"].find_one({"_id": server.id})
    assert raw is not None and "aci" not in raw

    loaded = await _repo(mongo_holder).get_by_id(server.id)

    assert loaded is not None
    assert loaded.aci is None
    [target] = await _repo(mongo_holder).aci_targets()
    assert "aci" not in target


async def test_a_mac_can_be_forgotten_and_the_mac_cache_purged(
    aci_caches: MongoAciCacheRepository,
) -> None:
    await aci_caches.put_mac("F|a", "Leaf-101", "1/36")
    await aci_caches.put_mac("F|b", "Leaf-101", "1/37")

    await aci_caches.delete_mac("F|a")

    assert list(await aci_caches.mac_map()) == ["F|b"]
    assert await aci_caches.purge_macs() == 1
    assert await aci_caches.mac_map() == {}
