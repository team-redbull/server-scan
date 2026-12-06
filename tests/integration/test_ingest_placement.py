"""Zone is carried forward, conf type is read from the name unless overridden (ADR-0074)."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest

from app.application.services.ingest import IngestService
from app.domain.models.server import Server
from app.domain.ports.provider import ProviderServer, ServerIdentity, ServerInventoryProvider
from app.domain.value_objects.site import SiteCatalog
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.manager_repository import MongoManagerRepository
from app.infrastructure.mongodb.server_repository import MongoServerRepository
from app.infrastructure.mongodb.site_repository import MongoSiteRepository

pytestmark = pytest.mark.integration


class _Provider(ServerInventoryProvider):
    """Yields one server (the same serial) under whatever name it is given."""

    provider_type = "OPENMANAGE"

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name

    async def health_check(self) -> None:
        return

    async def get_one(self, identity: ServerIdentity) -> ProviderServer | None:
        raise NotImplementedError

    async def _list_servers(self) -> AsyncGenerator[ProviderServer, None]:
        yield ProviderServer(
            external_id="ome://placement-1",
            vendor="dell",
            name=self.name,
            serial="SN-PLACEMENT-1",
            bmc_address_raw=None,
        )


async def test_conf_type_follows_the_name_and_an_admin_override_wins(
    mongo_holder: MongoClientHolder,
) -> None:
    repo = MongoServerRepository(mongo_holder, cursor_secret="test-cursor-secret")
    service = IngestService(
        sites=SiteCatalog.from_spec("tlv:Tel Aviv", ""),
        server_repo=repo,
        site_repo=MongoSiteRepository(mongo_holder),
        manager_repo=MongoManagerRepository(mongo_holder),
    )

    async def collect(name: str) -> Server:
        await service.ingest(_Provider(name))
        server = await repo.find_one_by_name(name.lower(), filters={})
        assert server is not None
        return server

    first = await collect("ocp-c2.1-mtl-tlv-SN1")
    assert (first.zone, first.conf_type, first.conf_type_override) == (None, "c2.1", None)

    # An admin sets both; collectors must leave them alone.
    first.zone = "az2"
    first.conf_type_override = "c300"
    first.conf_type = "c300"
    first.revision += 1
    await repo.upsert(first)

    again = await collect("ocp-c2.1-mtl-tlv-SN1")
    assert (again.zone, again.conf_type, again.conf_type_override) == ("az2", "c300", "c300")

    # A rename does not move an overridden value ...
    renamed = await collect("ocp-c206-mtl-tlv-SN1")
    assert (renamed.zone, renamed.conf_type, renamed.conf_type_override) == ("az2", "c300", "c300")

    # ... and once the override is gone, the name speaks again.
    renamed.conf_type_override = None
    renamed.revision += 1
    await repo.upsert(renamed)
    back = await collect("ocp-c206-mtl-tlv-SN1")
    assert (back.zone, back.conf_type, back.conf_type_override) == ("az2", "c206", None)

    unnamed = await collect("ocp-mtl-tlv-SN1")
    assert unnamed.conf_type is None


async def test_a_document_from_before_the_fields_is_backfilled_once(
    mongo_holder: MongoClientHolder,
) -> None:
    """The first run after an upgrade writes the new keys; the run after it only touches seen."""
    repo = MongoServerRepository(mongo_holder, cursor_secret="test-cursor-secret")
    service = IngestService(
        sites=SiteCatalog.from_spec("tlv:Tel Aviv", ""),
        server_repo=repo,
        site_repo=MongoSiteRepository(mongo_holder),
        manager_repo=MongoManagerRepository(mongo_holder),
    )
    name = "ocp-c206-mtl-tlv-old"
    await service.ingest(_Provider(name))
    servers = mongo_holder.db["servers"]
    await servers.update_one(
        {"name": name}, {"$unset": {"zone": "", "conf_type": "", "conf_type_override": ""}}
    )
    old = await servers.find_one({"name": name})
    assert old is not None and "conf_type" not in old

    assert (await repo.find_one_by_name(name.lower(), filters={})) is not None
    await service.ingest(_Provider(name))
    backfilled = await servers.find_one({"name": name})
    assert backfilled is not None
    assert backfilled["conf_type"] == "c206"
    assert backfilled["zone"] is None and backfilled["conf_type_override"] is None
    assert backfilled["revision"] > old["revision"]

    await service.ingest(_Provider(name))
    again = await servers.find_one({"name": name})
    assert again is not None and again["revision"] == backfilled["revision"]
