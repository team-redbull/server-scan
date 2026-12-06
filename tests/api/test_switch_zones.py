"""`/api/v1/switch-pairs/zone`: map a pair of switches to a zone and look it up (ADR-0075)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app

URL = "/api/v1/switch-pairs/zone"


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app()
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http,
        app.router.lifespan_context(app),
    ):
        for name in ("switch_pair_zones", "audit_events"):
            await app.state.mongo.db[name].delete_many({})
        yield http
        for name in ("switch_pair_zones", "audit_events"):
            await app.state.mongo.db[name].delete_many({})


def _get(client: AsyncClient, first: str, second: str):  # noqa: ANN202
    return client.get(URL, params=[("switch", first), ("switch", second)])


async def test_a_pair_is_found_in_either_order_and_case(client: AsyncClient) -> None:
    put = await client.put(URL, json={"switches": ["leaf-1140", "Leaf-1141"], "zone": "AZ1"})
    assert put.status_code == 200
    assert put.json() == {"switches": ["leaf-1140", "leaf-1141"], "zone": "az1"}

    for first, second in (("leaf-1140", "leaf-1141"), ("LEAF-1141", "leaf-1140")):
        resp = await _get(client, first, second)
        assert resp.status_code == 200, (first, second)
        assert resp.json()["zone"] == "az1"


async def test_fabric_interconnects_work_like_leaves(client: AsyncClient) -> None:
    await client.put(URL, json={"switches": ["fi-b", "fi-a"], "zone": "az2"})
    assert (await _get(client, "FI-A", "fi-b")).json()["zone"] == "az2"


async def test_an_unmapped_pair_is_404_and_one_leaf_alone_is_not_the_pair(
    client: AsyncClient,
) -> None:
    await client.put(URL, json={"switches": ["leaf-1", "leaf-2"], "zone": "az3"})
    assert (await _get(client, "leaf-1", "leaf-3")).status_code == 404
    assert (await _get(client, "leaf-5", "leaf-6")).json()["code"] == "NOT_FOUND"


async def test_setting_again_replaces_the_zone_and_a_no_op_is_not_audited(
    client: AsyncClient,
) -> None:
    body = {"switches": ["leaf-1", "leaf-2"], "zone": "az1"}
    await client.put(URL, json=body)
    await client.put(URL, json=body)
    await client.put(URL, json={**body, "zone": "az2"})
    assert (await _get(client, "leaf-2", "leaf-1")).json()["zone"] == "az2"

    events = (await client.get("/api/v1/events")).json()["items"]
    assert [(e["event_type"], e["data"]["before"], e["data"]["after"]) for e in events] == [
        ("SWITCH_PAIR_ZONE_SET", "az1", "az2"),
        ("SWITCH_PAIR_ZONE_SET", None, "az1"),
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"switches": ["leaf-1", "leaf-1"], "zone": "az1"},
        {"switches": ["leaf-1", "LEAF-1 "], "zone": "az1"},
        {"switches": ["leaf-1", " "], "zone": "az1"},
        {"switches": ["leaf-1"], "zone": "az1"},
        {"switches": ["a", "b", "c"], "zone": "az1"},
        {"switches": ["leaf-1", "leaf-2"], "zone": "az9"},
        {"switches": ["leaf-1", "leaf-2"], "zone": None},
    ],
)
async def test_a_bad_pair_or_zone_is_rejected(client: AsyncClient, body: dict) -> None:
    resp = await client.put(URL, json=body)
    assert resp.status_code == 422, body


async def test_the_lookup_needs_exactly_two_different_names(client: AsyncClient) -> None:
    assert (await client.get(URL, params=[("switch", "leaf-1")])).status_code == 422
    assert (await _get(client, "leaf-1", "Leaf-1")).status_code == 422


async def test_delete_removes_the_pair_and_is_audited(client: AsyncClient) -> None:
    await client.put(URL, json={"switches": ["leaf-1", "leaf-2"], "zone": "az1"})
    resp = await client.delete(URL, params=[("switch", "leaf-2"), ("switch", "leaf-1")])
    assert resp.status_code == 204
    assert (await _get(client, "leaf-1", "leaf-2")).status_code == 404
    assert (
        await client.delete(URL, params=[("switch", "leaf-1"), ("switch", "leaf-2")])
    ).status_code == 404

    events = (await client.get("/api/v1/events")).json()["items"]
    assert events[0]["event_type"] == "SWITCH_PAIR_ZONE_REMOVED"
    assert events[0]["data"] == {"switches": ["leaf-1", "leaf-2"], "before": "az1"}
