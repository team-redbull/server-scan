"""The seeded fleet's fake ACI maps (`fake.aci.aci_for`, written by `tools.seed_inventory`)."""

from __future__ import annotations

import pytest
from tools import seed_inventory

from app.domain.enums import LinkState, Vendor
from app.domain.models.aci import AciNicStatus
from app.domain.models.server import Server
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.server_repository import MongoServerRepository
from app.infrastructure.providers.fake.aci import aci_for

pytestmark = pytest.mark.integration

_COUNT = 400


async def _seeded(mongo: MongoClientHolder) -> list[Server]:
    await seed_inventory._run(count=_COUNT, seed=11)
    repo = MongoServerRepository(mongo, cursor_secret="test-cursor-secret")
    servers: list[Server] = []
    cursor = None
    while True:
        page = await repo.list_page(
            filters={},
            search=None,
            sort="name",
            sort_desc=False,
            cursor=cursor,
            page_size=200,
            with_count=False,
        )
        servers.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            return servers


async def test_the_seeded_fleet_carries_a_deterministic_aci_for_dell_only(
    mongo_holder: MongoClientHolder,
) -> None:
    servers = await _seeded(mongo_holder)
    dell = [s for s in servers if s.identity.vendor is Vendor.DELL]
    others = [s for s in servers if s.identity.vendor is not Vendor.DELL]
    assert dell and others

    assert all(s.aci is None for s in others)
    assert all(aci_for(s) is None for s in others)
    for server in dell:
        assert aci_for(server) == aci_for(server)
        assert server.aci == aci_for(server)
        for nic in server.aci.nics if server.aci else []:
            assert nic.leaf is None or nic.leaf.lower() in server.search_tokens


async def test_nic_fqdds_come_from_the_servers_own_nic_interfaces(
    mongo_holder: MongoClientHolder,
) -> None:
    servers = await _seeded(mongo_holder)
    scanned = [s for s in servers if s.aci is not None and s.aci.nics]
    assert scanned
    for server in scanned:
        assert server.aci is not None
        up = [
            i.name
            for i in server.network.interfaces
            if i.name.startswith("NIC.") and i.link_state is not LinkState.DOWN
        ]
        assert [n.nic_fqdd for n in server.aci.nics[:-1]] == up
        assert server.aci.nics[-1].nic_fqdd.startswith("iDRAC.Embedded.1")


async def test_every_status_and_shape_appears_across_the_sample(
    mongo_holder: MongoClientHolder,
) -> None:
    servers = await _seeded(mongo_holder)
    dell = [s for s in servers if s.identity.vendor is Vendor.DELL]
    # Fixed ids: seeded ids are random, and a 2% status can be missing from one random sample.
    fixed = [s.model_copy(update={"id": f"srv_{i}"}) for i, s in enumerate(dell * 5) if s.site_id]
    nics = [n for s in fixed if (aci := aci_for(s)) is not None for n in aci.nics]

    assert {n.status for n in nics} == set(AciNicStatus)
    for nic in nics:
        if nic.status in (AciNicStatus.INTERFACE_ERROR, AciNicStatus.UNRESOLVED):
            assert nic.error
        else:
            assert nic.error is None
        if nic.status is AciNicStatus.INTERFACE_ERROR:
            assert nic.leaf and nic.leaf_dn and nic.port
            assert nic.speed is None
        if nic.status is AciNicStatus.LINK_DOWN:
            assert nic.stale is True
    assert any(s.aci is None for s in dell), "no never-scanned Dell server in the sample"
