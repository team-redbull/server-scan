"""The live ACI refresh never fails the request that asked for it (ADR-0073)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.services.aci_live import AciLiveRefresh
from app.domain.models.server import Server


class _Service:
    """Records the call, or fails it."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls = 0
        self._fail = fail

    async def refresh_server(self, server: Server, *, timeout_seconds: float) -> Server | None:
        self.calls += 1
        if self._fail:
            raise RuntimeError("iDRAC exploded")
        return server


async def _closed() -> None:
    return


def _server(vendor: str, host: str | None = "10.0.0.1") -> Server:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return Server.model_validate(
        {
            "_id": "srv_1",
            "name": "dell-01",
            "identity": {"vendor": vendor},
            "network": {"bmc": {"host": host}},
            "created_at": now,
            "updated_at": now,
        }
    )


def _live(service: _Service) -> AciLiveRefresh:
    return AciLiveRefresh(service=service, timeout_seconds=1, close=_closed)  # ty: ignore[invalid-argument-type]


async def test_a_dell_server_with_a_bmc_is_refreshed() -> None:
    service = _Service()

    assert await _live(service).refresh(_server("dell")) is not None
    assert service.calls == 1


@pytest.mark.parametrize(("vendor", "host"), [("cisco", "10.0.0.1"), ("dell", None)])
async def test_other_servers_are_left_alone(vendor: str, host: str | None) -> None:
    service = _Service()

    assert await _live(service).refresh(_server(vendor, host)) is None
    assert service.calls == 0


async def test_a_failure_is_swallowed() -> None:
    service = _Service(fail=True)

    assert await _live(service).refresh(_server("dell")) is None
    assert service.calls == 1
