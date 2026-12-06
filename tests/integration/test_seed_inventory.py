"""`tools.seed_inventory` against a database an older seeder wrote (ADR-0060)."""

from __future__ import annotations

import pytest
from tools import seed_inventory

from app.domain.enums import ManagerType
from app.domain.models.manager import LEGACY_KUBEVIRT_MANAGER_ID
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.conf_repository import MongoConfRepository
from app.infrastructure.mongodb.indexes import CONFS_COLLECTION, MANAGERS_COLLECTION
from app.infrastructure.mongodb.manager_repository import MongoManagerRepository
from app.infrastructure.providers.fake.confs import generate_confs

pytestmark = pytest.mark.integration


async def test_seeding_replaces_the_shared_kubevirt_manager_with_per_cluster_ones(
    mongo_holder: MongoClientHolder,
) -> None:
    """A fake-only deployment has no KUBEVIRT collector run to delete the old shared manager."""
    await mongo_holder.db[MANAGERS_COLLECTION].insert_one(
        {"_id": LEGACY_KUBEVIRT_MANAGER_ID, "name": "kubevirt", "type": "KUBEVIRT", "enabled": True}
    )

    await seed_inventory._run(count=40, seed=7)

    managers = await MongoManagerRepository(mongo_holder).list_all()
    kubevirt_ids = {m.id for m in managers if m.type is ManagerType.KUBEVIRT}
    assert LEGACY_KUBEVIRT_MANAGER_ID not in kubevirt_ids
    assert kubevirt_ids
    assert all(i.startswith("mgr_kubevirt_") for i in kubevirt_ids)


async def test_seeding_writes_the_fake_confs_and_a_reseed_replaces_them(
    mongo_holder: MongoClientHolder,
) -> None:
    """Replace by `conf_id`: a re-seed neither duplicates nor keeps a dropped field (ADR-0061)."""
    await seed_inventory._run(count=40, seed=7)
    await mongo_holder.db[CONFS_COLLECTION].update_many({}, {"$set": {"server_count": 5}})
    await seed_inventory._run(count=200, seed=7)

    confs, unreadable = await MongoConfRepository(mongo_holder).list_all()
    assert unreadable == []
    assert len(confs) == len({c.conf_id for c in confs}) == len(generate_confs())
    assert (
        await mongo_holder.db[CONFS_COLLECTION].count_documents({"server_count": {"$exists": True}})
        == 0
    )


async def test_seeding_gives_zones_and_conf_types_every_state_the_ui_draws(
    mongo_holder: MongoClientHolder,
) -> None:
    """Zones set and unset, a conf type read from the name, and an admin override (ADR-0074)."""
    await seed_inventory._run(count=400, seed=7)

    docs = (
        await mongo_holder.db["servers"]
        .find({}, {"zone": 1, "conf_type": 1, "name": 1})
        .to_list(None)
    )
    zones = {doc.get("zone") for doc in docs}
    assert zones - {None} == {"az1", "az2", "az3"}
    assert None in zones
    conf_types = {doc.get("conf_type") for doc in docs}
    assert {"c2", "c206", "c2.1", "c203"} <= conf_types
    assert "c300" in conf_types
    assert None in conf_types


async def test_seeding_maps_each_leaf_pair_to_a_zone_and_a_reseed_adds_none(
    mongo_holder: MongoClientHolder,
) -> None:
    """Every pair of leaves a seeded server sits on has a zone, found in either order (ADR-0075)."""
    await seed_inventory._run(count=200, seed=7)
    collection = mongo_holder.db["switch_pair_zones"]
    docs = await collection.find({}).to_list(None)
    assert docs
    assert {doc["zone"] for doc in docs} <= {"az1", "az2", "az3"}
    assert all(doc["switches"] == sorted(doc["switches"]) for doc in docs)

    await seed_inventory._run(count=200, seed=7)
    assert await collection.count_documents({}) == len(docs)
