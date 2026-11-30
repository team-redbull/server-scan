"""`GET /api/v1/servers/{id}` carries `aci`: null for a document the old code wrote (ADR-0073)."""

from __future__ import annotations

from httpx import AsyncClient
from tests.api.test_servers import _make_server, app_context

from app.domain.models.aci import AciNic, AciNicStatus, ServerAci
from app.infrastructure.mongodb.server_repository import MongoServerRepository

__all__ = ["app_context"]

_Context = tuple[AsyncClient, MongoServerRepository]

_OK_NIC = AciNic(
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
    lldp="Broadcom Adv. Quad 25Gb Ethernet",
    cdp="no cdp is detected on the other side",
)
_ERROR_NIC = AciNic(
    nic_fqdd="NIC.Integrated.1-2-1",
    switch_port_mac="8c:44:a5:c1:af:51",
    switch_port_label="Eth1/5/4",
    leaf="Leaf-102",
    leaf_dn="topology/pod-1/node-102",
    port="1/5/4",
    stale=True,
    status=AciNicStatus.INTERFACE_ERROR,
    error="might not be ethernet or might be breakout port",
)


async def _detail(client: AsyncClient, server_id: str) -> dict[str, object]:
    resp = await client.get(f"/api/v1/servers/{server_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_a_document_without_an_aci_key_returns_null(app_context: _Context) -> None:
    client, repo = app_context
    server = _make_server(1)
    await repo.upsert(server)
    await repo._collection.update_one({"_id": server.id}, {"$unset": {"aci": ""}})

    loaded = await repo.get_by_id(server.id)
    body = await _detail(client, server.id)

    assert loaded is not None and loaded.aci is None
    assert "aci" in body
    assert body["aci"] is None


async def test_a_scanned_server_returns_every_nic_field(app_context: _Context) -> None:
    client, repo = app_context
    server = _make_server(1)
    server.aci = ServerAci(
        observed_at="2026-11-29T06:00:00Z", fabric="Fabric-TLV", nics=[_OK_NIC, _ERROR_NIC]
    )
    await repo.upsert(server)

    body = await _detail(client, server.id)

    aci = body["aci"]
    assert isinstance(aci, dict)
    assert (aci["observed_at"], aci["fabric"]) == ("2026-11-29T06:00:00Z", "Fabric-TLV")
    assert aci["nics"] == [_OK_NIC.model_dump(mode="json"), _ERROR_NIC.model_dump(mode="json")]
    assert set(aci["nics"][1]) == set(AciNic.model_fields)
    assert aci["nics"][0]["status"] == "ok" and aci["nics"][0]["error"] is None
    assert aci["nics"][1]["status"] == "interface_error"
    assert aci["nics"][1]["error"] == "might not be ethernet or might be breakout port"
    assert aci["nics"][1]["stale"] is True


async def test_a_scan_with_no_nic_up_returns_an_empty_list(app_context: _Context) -> None:
    client, repo = app_context
    server = _make_server(1)
    server.aci = ServerAci(observed_at="2026-11-29T06:00:00Z", fabric=None)
    await repo.upsert(server)

    body = await _detail(client, server.id)

    assert body["aci"] == {"observed_at": "2026-11-29T06:00:00Z", "fabric": None, "nics": []}
