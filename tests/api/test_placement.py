"""`PUT /servers/{id}/zone` and `/conf-type`: admin only, validated, audited, filterable."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.domain.enums import InstallationType, Vendor
from app.domain.models.classification import Classification
from app.domain.models.server import Identity, Server
from app.domain.services.normalize import normalize_text
from app.domain.services.search_tokens import build_search_tokens
from app.infrastructure.mongodb.client import MongoClientHolder
from app.infrastructure.mongodb.server_repository import MongoServerRepository
from app.main import create_app
from app.utils.ids import new_id
from app.utils.timeutil import utcnow


def _server(name: str, index: int, *, conf_type: str | None = None) -> Server:
    now = utcnow()
    serial = f"PLCAPI{index:06d}"
    server = Server(
        _id=new_id("server"),
        name=name,
        name_normalized=normalize_text(name),
        identity=Identity(
            vendor=Vendor.DELL,
            serial=serial,
            serial_normalized=normalize_text(serial),
            system_uuid=f"plc-api-uuid-{index:06d}",
        ),
        classification=Classification(installation_type=InstallationType.UNCLASSIFIED),
        conf_type=conf_type,
        created_at=now,
        updated_at=now,
        last_seen_at=now,
    )
    server.search_tokens = build_search_tokens(server)
    return server


@pytest.fixture
async def app_context() -> AsyncIterator[tuple[AsyncClient, MongoServerRepository]]:
    settings = get_settings()
    app = create_app()
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        app.router.lifespan_context(app),
    ):
        mongo: MongoClientHolder = app.state.mongo
        for name in ("servers", "audit_events"):
            await mongo.db[name].delete_many({})
        yield client, MongoServerRepository(mongo, cursor_secret=settings.cursor_secret)
        for name in ("servers", "audit_events"):
            await mongo.db[name].delete_many({})


async def test_set_and_clear_a_zone_and_the_filter_sees_it(
    app_context: tuple[AsyncClient, MongoServerRepository],
) -> None:
    client, repo = app_context
    first = await repo.upsert(_server("ocp-c2-a", 1))
    await repo.upsert(_server("ocp-c2-b", 2))

    resp = await client.put(f"/api/v1/servers/{first.id}/zone", json={"zone": "AZ2"})
    assert resp.status_code == 200
    assert resp.json()["zone"] == "az2"
    assert resp.json()["revision"] == first.revision + 1

    listed = (await client.get("/api/v1/servers", params={"zone": "az2"})).json()["items"]
    assert [item["id"] for item in listed] == [first.id]
    assert listed[0]["zone"] == "az2"
    none = (await client.get("/api/v1/servers", params={"zone": "unassigned"})).json()["items"]
    assert [item["name"] for item in none] == ["ocp-c2-b"]

    rows = (await client.get("/api/v1/servers/rows")).json()["items"]
    assert {row["name"]: row["zone"] for row in rows} == {"ocp-c2-a": "az2", "ocp-c2-b": None}

    cleared = await client.put(f"/api/v1/servers/{first.id}/zone", json={"zone": None})
    assert cleared.status_code == 200 and cleared.json()["zone"] is None


@pytest.mark.parametrize("zone", ["az4", "", "zone1", 3])
async def test_a_zone_outside_the_list_is_rejected(
    app_context: tuple[AsyncClient, MongoServerRepository], zone: object
) -> None:
    client, repo = app_context
    server = await repo.upsert(_server("ocp-z", 3))
    resp = await client.put(f"/api/v1/servers/{server.id}/zone", json={"zone": zone})
    assert resp.status_code == 422
    assert (await repo.get_by_id(server.id)) is not None
    stored = await repo.get_by_id(server.id)
    assert stored is not None and stored.zone is None


async def test_setting_the_same_zone_changes_and_records_nothing(
    app_context: tuple[AsyncClient, MongoServerRepository],
) -> None:
    client, repo = app_context
    server = await repo.upsert(_server("ocp-same", 4))
    first = (await client.put(f"/api/v1/servers/{server.id}/zone", json={"zone": "az1"})).json()
    second = (await client.put(f"/api/v1/servers/{server.id}/zone", json={"zone": "az1"})).json()
    assert second["revision"] == first["revision"]
    events = (await client.get(f"/api/v1/servers/{server.id}/events")).json()["items"]
    assert [e["event_type"] for e in events] == ["SERVER_ZONE_CHANGED"]
    assert events[0]["data"] == {"before": None, "after": "az1"}


async def test_conf_type_override_and_back_to_the_name(
    app_context: tuple[AsyncClient, MongoServerRepository],
) -> None:
    client, repo = app_context
    server = await repo.upsert(_server("ocp-c206-mtl", 5, conf_type="c206"))

    resp = await client.put(f"/api/v1/servers/{server.id}/conf-type", json={"conf_type": "C2.1"})
    body = resp.json()
    assert resp.status_code == 200
    assert (body["conf_type"], body["conf_type_override"]) == ("c2.1", "c2.1")

    listed = (await client.get("/api/v1/servers", params={"conf_type": "c2.1"})).json()["items"]
    assert [item["id"] for item in listed] == [server.id]

    back = (
        await client.put(f"/api/v1/servers/{server.id}/conf-type", json={"conf_type": None})
    ).json()
    assert (back["conf_type"], back["conf_type_override"]) == ("c206", None)

    events = (await client.get(f"/api/v1/servers/{server.id}/events")).json()["items"]
    assert [e["event_type"] for e in events] == [
        "SERVER_CONF_TYPE_CHANGED",
        "SERVER_CONF_TYPE_CHANGED",
    ]


@pytest.mark.parametrize("value", ["203", "c", "c2.", "c2.1.3", "c2.x", "x", "", 7])
async def test_a_malformed_conf_type_is_rejected(
    app_context: tuple[AsyncClient, MongoServerRepository], value: object
) -> None:
    client, repo = app_context
    server = await repo.upsert(_server("ocp-bad", 6))
    resp = await client.put(f"/api/v1/servers/{server.id}/conf-type", json={"conf_type": value})
    assert resp.status_code == 422


async def test_an_unknown_server_is_404(
    app_context: tuple[AsyncClient, MongoServerRepository],
) -> None:
    client, _repo = app_context
    assert (
        await client.put("/api/v1/servers/srv_nope/zone", json={"zone": "az1"})
    ).status_code == 404
    assert (
        await client.put("/api/v1/servers/srv_nope/conf-type", json={"conf_type": "c1"})
    ).status_code == 404
