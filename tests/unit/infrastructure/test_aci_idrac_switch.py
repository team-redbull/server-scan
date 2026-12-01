"""The iDRAC switch-connection reader returns failures, never raises (ADR-0073)."""

from __future__ import annotations

import logging
from types import TracebackType
from typing import Any, Self

from app.infrastructure.aci.idrac_switch import SWITCH_CONNECTIONS, IdracSwitchReader
from app.infrastructure.logging import configure_logging
from app.infrastructure.providers.redfish.client import RedfishClient, RedfishProtocolError
from app.infrastructure.providers.redfish.targets import RedfishCredential, RedfishTarget


class _FakeClient:
    def __init__(
        self, payload: dict[str, Any] | None = None, error: Exception | None = None
    ) -> None:
        self.payload = payload
        self.error = error
        self.paths: list[str] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def get(self, path: str) -> dict[str, Any]:
        self.paths.append(path)
        if self.error is not None:
            raise self.error
        return self.payload or {}


def _reader(client: _FakeClient, seen: list[RedfishTarget]) -> IdracSwitchReader:
    def factory(target: RedfishTarget) -> RedfishClient:
        seen.append(target)
        return client  # ty: ignore[invalid-return-type]

    return IdracSwitchReader(
        credential=RedfishCredential(name="ome-bmc", username="u", password="p"),
        port=443,
        verify_tls=False,
        ca_bundle=None,
        connect_timeout=1,
        read_timeout=1,
        client_factory=factory,
    )


async def test_reads_the_dell_switch_connections_path() -> None:
    client = _FakeClient(
        {"Members": [{"FQDD": "NIC.Integrated.1-1-1", "SwitchConnectionID": "No Link"}]}
    )
    seen: list[RedfishTarget] = []

    reading = await _reader(client, seen).read("10.0.0.5")

    assert client.paths == [SWITCH_CONNECTIONS]
    assert seen[0].host == "10.0.0.5"
    assert reading.error is None
    assert reading.connections is not None
    assert reading.connections[0].fqdd == "NIC.Integrated.1-1-1"


async def test_a_404_on_an_older_generation_is_returned_as_an_error() -> None:
    client = _FakeClient(error=RedfishProtocolError("ResourceNotFound", status_code=404))

    reading = await _reader(client, []).read("10.0.0.5")

    assert reading.connections is None
    assert reading.error is not None
    assert "404" in reading.error


async def test_a_client_that_cannot_be_built_is_a_failed_reading() -> None:
    def factory(target: RedfishTarget) -> RedfishClient:
        raise RedfishProtocolError("invalid URL")

    reader = IdracSwitchReader(
        credential=RedfishCredential(name="ome-bmc", username="u", password="p"),
        port=443,
        verify_tls=False,
        ca_bundle=None,
        connect_timeout=1,
        read_timeout=1,
        client_factory=factory,
    )

    reading = await reader.read("bad host")

    assert reading.connections is None
    assert "invalid URL" in (reading.error or "")


async def test_a_body_without_members_is_a_failed_reading() -> None:
    reading = await _reader(_FakeClient({"error": "busy"}), []).read("10.0.0.1")

    assert reading.connections is None


def test_debug_logging_never_includes_the_http_header_trace() -> None:
    configure_logging(level="DEBUG", service_name="s", environment="development")

    assert not logging.getLogger("httpcore.http11").isEnabledFor(logging.DEBUG)
    assert not logging.getLogger("pymongo.topology").isEnabledFor(logging.DEBUG)
