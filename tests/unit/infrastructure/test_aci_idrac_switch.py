"""The iDRAC switch-connection reader returns failures, never raises (ADR-0073)."""

from __future__ import annotations

import logging
from types import TracebackType
from typing import Any, Self

from app.domain.services.aci import IDRAC_FQDD
from app.infrastructure.aci.idrac_switch import (
    IDRAC_NICS,
    NEWER_SWITCH_CONNECTIONS,
    SWITCH_CONNECTIONS,
    SYSTEM_NICS,
    IdracSwitchReader,
)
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


class _Paths:
    def __init__(self, answers: dict[str, dict[str, Any]]) -> None:
        self.answers = answers

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(self, path: str) -> dict[str, Any]:
        if path not in self.answers:
            raise RedfishProtocolError("ResourceNotFound", status_code=404)
        return self.answers[path]


def _view(switch_mac: str) -> dict[str, Any]:
    return {
        "Members": [
            {"FQDD": "NIC.Slot.1-1-1", "SwitchConnectionID": switch_mac},
            {"FQDD": "NIC.Slot.1-2-1", "SwitchConnectionID": "Not Available"},
        ]
    }


def _nics(base: str, **members: tuple[str, str]) -> dict[str, dict[str, Any]]:
    links = [{"@odata.id": f"{base}/{name}"} for name in members]
    answers: dict[str, dict[str, Any]] = {base: {"Members": links}}
    for name, (mac, link) in members.items():
        answers[f"{base}/{name}"] = {"Id": name, "MACAddress": mac, "LinkStatus": link}
    return answers


async def test_a_404_falls_back_to_the_newer_path_when_it_has_data() -> None:
    client = _Paths({NEWER_SWITCH_CONNECTIONS: _view("8c:44:a5:c1:af:50")})

    reading = await _reader(client, []).read("10.0.0.5")  # ty: ignore[invalid-argument-type]

    assert reading.connections is not None
    first, second = reading.connections
    assert (first.switch_mac, first.server_mac) == ("8c:44:a5:c1:af:50", None)
    assert second.lookup_mac is None


async def test_an_empty_newer_view_reads_the_nics_own_macs_and_link_state() -> None:
    answers = {
        NEWER_SWITCH_CONNECTIONS: _view("No Link"),
        **_nics(
            SYSTEM_NICS,
            **{
                "NIC.Slot.1-1-1": ("D4:04:E6:00:00:0A", "LinkUp"),
                "NIC.Slot.1-2-1": ("D4:04:E6:00:00:0B", "LinkDown"),
            },
        ),
        **_nics(IDRAC_NICS, **{"NIC.1": ("D4:04:E6:00:00:0C", "LinkUp")}),
    }

    reading = await _reader(_Paths(answers), []).read("10.0.0.5")  # ty: ignore[invalid-argument-type]

    assert reading.connections is not None
    assert [(c.fqdd, c.server_mac, c.stale) for c in reading.connections] == [
        ("NIC.Slot.1-1-1", "d4:04:e6:00:00:0a", False),
        ("NIC.Slot.1-2-1", "d4:04:e6:00:00:0b", True),
        (IDRAC_FQDD, "d4:04:e6:00:00:0c", False),
    ]


async def test_a_nic_that_cannot_be_read_fails_the_whole_reading() -> None:
    answers = {
        NEWER_SWITCH_CONNECTIONS: _view("No Link"),
        SYSTEM_NICS: {"Members": [{"@odata.id": f"{SYSTEM_NICS}/NIC.Slot.1-1-1"}]},
    }

    reading = await _reader(_Paths(answers), []).read("10.0.0.5")  # ty: ignore[invalid-argument-type]

    assert reading.connections is None
