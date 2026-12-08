"""A server's fabric interconnect names are searchable, in the token search and the rows body."""

from __future__ import annotations

import pytest

from app.api.v1.schemas import ServerRow
from app.domain.enums import Vendor
from app.domain.models.connectivity import Connectivity, ConnectivityAttachment
from app.domain.models.server import Identity, Server
from app.domain.services.search_tokens import build_search_tokens
from app.utils.timeutil import utcnow

pytestmark = pytest.mark.unit


def _server() -> Server:
    now = utcnow()
    attachments = [
        ConnectivityAttachment(fabric="A", fabric_name="FI-TLV-12"),
        ConnectivityAttachment(fabric="B", fabric_name="FI-TLV-12"),
        ConnectivityAttachment(fabric="A", fabric_name=None),
    ]
    return Server(
        _id="srv_1",
        name="ocp-c206-mtl-tlv-x",
        name_normalized="ocp-c206-mtl-tlv-x",
        identity=Identity(vendor=Vendor.CISCO, serial="X1", serial_normalized="x1"),
        connectivity=Connectivity(attachments=attachments),
        created_at=now,
        updated_at=now,
        last_seen_at=now,
    )


def test_the_fabric_name_is_a_search_token() -> None:
    assert "fi-tlv-12" in build_search_tokens(_server())


def test_the_row_lists_each_fabric_name_once() -> None:
    doc = _server().model_dump(mode="json", by_alias=True)
    row = ServerRow.from_doc(doc, stale_before=utcnow())
    assert row.fabrics == ["FI-TLV-12"]
