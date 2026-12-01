"""Search finds a server by the leaf it is cabled to (ADR-0073)."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest

from app.api.v1.schemas import ServerRow
from app.domain.enums import Vendor
from app.domain.models.aci import AciNic, ServerAci
from app.domain.models.server import Identity, Server
from app.domain.services.search import build_search_query
from app.domain.services.search_tokens import build_search_tokens

_NICS = [
    AciNic(
        nic_fqdd="NIC.Slot.1-1-1",
        leaf="Leaf-625-F1-P2-R1-U08",
        switch_port_mac="8c:44:a5:c1:af:50",
    ),
    AciNic(nic_fqdd="NIC.Slot.1-2-1", leaf="FabricB-Leaf-205", server_mac="d4:04:e6:00:00:0a"),
]


@pytest.mark.parametrize(
    "query",
    ["leaf-625", "625", "Leaf-205", "8c:44:a5:c1:af:50", "8c44a5c1af50", "d4:04:e6:00:00:0a"],
)
def test_the_api_search_finds_a_leaf_or_a_port_mac(query: str) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    server = Server(
        _id="srv_1",
        name="ocp-1",
        identity=Identity(vendor=Vendor.DELL),
        aci=ServerAci(observed_at="2026-01-01T00:00:00Z", nics=_NICS),
        created_at=now,
        updated_at=now,
    )
    spec = build_search_query(query)["search_tokens"]
    assert isinstance(spec, dict)

    assert any(re.match(spec["$regex"], token) for token in build_search_tokens(server))


def test_a_row_carries_each_leaf_once_and_the_switch_port_macs() -> None:
    row = ServerRow.from_doc(
        {
            "_id": "srv_1",
            "name": "ocp-1",
            "identity": {"vendor": "dell"},
            "updated_at": "2026-01-01T00:00:00Z",
            "aci": {
                "nics": [
                    {"leaf": "Leaf-625", "switch_port_mac": "8c:44:a5:c1:af:50"},
                    {
                        "leaf": "Leaf-625",
                        "switch_port_mac": None,
                        "server_mac": "d4:04:e6:00:00:0a",
                    },
                ]
            },
        },
        stale_before=datetime(2026, 1, 1, tzinfo=UTC),
    )

    assert (row.leaves, row.aci_macs) == (["Leaf-625"], ["8c:44:a5:c1:af:50", "d4:04:e6:00:00:0a"])
