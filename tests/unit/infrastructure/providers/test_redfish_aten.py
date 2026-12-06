"""ATEN CGI SMBIOS serial: the client, the precedence in the mapper, and containment."""

from __future__ import annotations

import dataclasses
from typing import Any, Self

import httpx
import pytest
from structlog.testing import capture_logs
from tests.redfish_fixture import RedfishFixture, minimal_service
from tests.unit.infrastructure.providers.test_redfish_collector import (
    _collect,
    _provider,
    _target,
)

from app.infrastructure.providers.redfish.aten import (
    AtenError,
    AtenSmbiosClient,
    parse_smbios_serial,
)
from app.infrastructure.providers.redfish.mapping import system_to_provider_server

pytestmark = pytest.mark.unit

_PASSWORD = "hunter2-aten-secret"
_XML = (
    b'<?xml version="1.0"?>\n<IPMI>\n'
    b'  <BIOS VENDOR="American Megatrends Inc." VER="2.1"/>\n'
    b'  <SYSTEM MANUFACTURER="HPE.COM" PN="Apollo-sx40" SN="5UF913921L" SKUN="098815D9"/>\n'
    b'  <DIMM SN="92EF84B6" PN="HMAA8GL7AMR4N-VK    "/>\n</IPMI>\n'
)
_LOGIN_COOKIES = [
    ("Set-Cookie", "SID=; expires=Thursday,01-Jan-1970 00:00:00 GMT; ;Secure; HttpOnly"),
    ("Set-Cookie", "SID=vzjpafhwgxeoodba; path=/ ; ;Secure; HttpOnly"),
]


def _aten(handler: Any) -> AtenSmbiosClient:
    """
    Build a client whose HTTP goes to `handler`.

    Args:
        handler (Any): An `httpx.MockTransport` handler.

    Returns:
        AtenSmbiosClient: The client, not yet entered.
    """
    client = AtenSmbiosClient(
        target=_target(443, password=_PASSWORD), connect_timeout=1.0, read_timeout=1.0
    )
    client._client = httpx.AsyncClient(
        base_url="https://127.0.0.1", transport=httpx.MockTransport(handler)
    )
    return client


class _Bmc:
    """A scripted ATEN BMC that records what it was sent."""

    def __init__(
        self, *, login: httpx.Response | None = None, ipmi: httpx.Response | None = None
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._login = login or httpx.Response(200, headers=_LOGIN_COOKIES, text="<html/>")
        self._ipmi = ipmi or httpx.Response(200, content=_XML)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/cgi/login.cgi":
            return self._login
        if path == "/cgi/ipmi.cgi":
            return self._ipmi
        return httpx.Response(200, text="<html>bye</html>")


class TestClient:
    async def test_login_then_smbios_serial_then_logout(self) -> None:
        bmc = _Bmc()
        async with _aten(bmc) as client:
            assert await client.smbios_serial() == "5UF913921L"

        paths = [r.url.path for r in bmc.requests]
        assert paths == ["/cgi/login.cgi", "/cgi/ipmi.cgi", "/cgi/logout.cgi"]
        assert b"name=svc" in bmc.requests[0].content and b"pwd=" in bmc.requests[0].content
        assert bmc.requests[1].content == b"SMBIOS_INFO.XML=(0,0)"
        assert bmc.requests[1].headers["cookie"] == "SID=vzjpafhwgxeoodba"
        assert bmc.requests[2].headers["cookie"] == "SID=vzjpafhwgxeoodba"
        assert bmc.requests[2].headers["content-length"] == "0"

    async def test_login_without_a_fresh_sid_is_rejected(self) -> None:
        expired_only = httpx.Response(200, headers=[_LOGIN_COOKIES[0]], text="<html>login</html>")
        bmc = _Bmc(login=expired_only)
        with pytest.raises(AtenError, match="rejected"):
            async with _aten(bmc):
                pass
        assert [r.url.path for r in bmc.requests] == ["/cgi/login.cgi"]

    @pytest.mark.parametrize("status", [404, 405])
    async def test_a_non_aten_bmc_answers_non_200(self, status: int) -> None:
        with pytest.raises(AtenError, match=f"HTTP {status}"):
            async with _aten(_Bmc(login=httpx.Response(status))):
                pass

    async def test_a_dead_session_is_a_200_html_page(self) -> None:
        html = httpx.Response(200, content=b"<html><meta http-equiv='refresh' content='0'></html>")
        async with _aten(_Bmc(ipmi=html)) as client:
            with pytest.raises(AtenError):
                await client.smbios_serial()

    async def test_ipmi_404_is_an_error(self) -> None:
        async with _aten(_Bmc(ipmi=httpx.Response(404))) as client:
            with pytest.raises(AtenError, match="HTTP 404"):
                await client.smbios_serial()

    async def test_a_timeout_is_an_error_and_logout_is_still_attempted(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/cgi/ipmi.cgi":
                raise httpx.ReadTimeout("slow", request=request)
            return httpx.Response(200, headers=_LOGIN_COOKIES)

        async with _aten(handler) as client:
            with pytest.raises(AtenError, match="ReadTimeout"):
                await client.smbios_serial()
        assert seen[-1] == "/cgi/logout.cgi"

    async def test_a_failing_logout_is_swallowed(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/cgi/logout.cgi":
                raise httpx.ConnectError("gone", request=request)
            return _Bmc()(request)

        with capture_logs() as logs:
            async with _aten(handler) as client:
                assert await client.smbios_serial() == "5UF913921L"
        assert any(entry["event"] == "redfish.aten_logout_failed" for entry in logs)

    async def test_the_credential_never_reaches_a_repr_or_log(self) -> None:
        with capture_logs() as logs, pytest.raises(AtenError) as caught:
            async with _aten(_Bmc(login=httpx.Response(405))):
                pass
        assert _PASSWORD not in repr(logs) + str(caught.value) + repr(
            _target(443, password=_PASSWORD)
        )


class TestParse:
    def test_strips_every_attribute(self) -> None:
        assert parse_smbios_serial(b'<IPMI><SYSTEM SN="  ABC123 "/></IPMI>') == "ABC123"

    def test_a_blank_sn_is_none(self) -> None:
        assert parse_smbios_serial(b'<IPMI><SYSTEM SN="   "/></IPMI>') is None

    @pytest.mark.parametrize(
        "body",
        [
            b"not xml at all",
            '<IPMI><SYSTEM SN="X"/></IPMI>'.encode("utf-16"),
            b"<IPMI><BIOS/></IPMI>",
            b'<html><SYSTEM SN="X"/></html>',
            b'<!DOCTYPE x [<!ENTITY a "b">]><IPMI><SYSTEM SN="&a;"/></IPMI>',
            b"<IPMI>" + b" " * (300 * 1024) + b"</IPMI>",
        ],
    )
    def test_anything_else_is_an_error(self, body: bytes) -> None:
        with pytest.raises(AtenError):
            parse_smbios_serial(body)


def _map(system: dict[str, Any], smbios_serial: str | None) -> Any:
    return system_to_provider_server(
        system,
        host="10.0.0.9",
        base_url="https://10.0.0.9",
        manager_id="mgr",
        override_name=None,
        processors=None,
        drives=None,
        dimms=None,
        interfaces=None,
        bmc_mac=None,
        smbios_serial=smbios_serial,
    )


def _system(serial: str | None = "S319084X8310292") -> dict[str, Any]:
    return {
        "@odata.id": "/redfish/v1/Systems/1",
        "Manufacturer": "HPE",
        "Model": "Apollo",
        "SerialNumber": serial,
    }


class TestPrecedence:
    def test_the_cgi_serial_wins_and_the_transition_is_logged(self) -> None:
        with capture_logs() as logs:
            server = _map(_system(), "5UF913921L")
        assert server.serial == "5UF913921L"
        [line] = [e for e in logs if e["event"] == "redfish.smbios_serial_override"]
        assert line["redfish"] == "S319084X8310292" and line["smbios"] == "5UF913921L"

    @pytest.mark.parametrize("cgi", [None, "", "   ", "N/A"])
    def test_absent_or_placeholder_leaves_the_chain_untouched(self, cgi: str | None) -> None:
        with capture_logs() as logs:
            server = _map(_system(), cgi)
        assert server.serial == _map(_system(), None).serial == "S319084X8310292"
        assert not [e for e in logs if e["event"] == "redfish.smbios_serial_override"]

    def test_the_same_serial_logs_nothing(self) -> None:
        with capture_logs() as logs:
            assert _map(_system("5UF913921L"), "5UF913921L").serial == "5UF913921L"
        assert not logs

    def test_it_also_beats_a_missing_redfish_serial(self) -> None:
        assert _map(_system(None), "5UF913921L").serial == "5UF913921L"


class _FakeAten:
    """A stand-in CGI client returning a serial, or raising on entry."""

    def __init__(self, serial: str | None = None, error: Exception | None = None) -> None:
        self._serial = serial
        self._error = error
        self.entered = 0

    async def __aenter__(self) -> Self:
        self.entered += 1
        if self._error is not None:
            raise self._error
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def smbios_serial(self) -> str | None:
        return self._serial


def _flagged(port: int, **fields: Any) -> Any:
    return dataclasses.replace(_target(port), smbios_serial=True, **fields)


class TestProvider:
    async def test_flag_on_the_cgi_serial_wins(self) -> None:
        fake = _FakeAten(serial="5UF913921L")
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(
                _provider(fixture.port, _flagged(fixture.port), aten_factory=lambda t: fake)
            )
        assert [s.serial for s in servers] == ["5UF913921L"]
        assert fake.entered == 1

    async def test_flag_off_never_touches_the_cgi_api(self) -> None:
        fake = _FakeAten(serial="5UF913921L")
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(_provider(fixture.port, aten_factory=lambda t: fake))
        assert servers[0].serial == "FCH2201V0AB"
        assert fake.entered == 0

    @pytest.mark.parametrize(
        "error", [AtenError("rejected"), TimeoutError(), OSError("down"), ValueError("bad")]
    )
    async def test_a_cgi_failure_keeps_the_redfish_serial_and_only_warns(
        self, error: Exception
    ) -> None:
        provider: Any = None
        with RedfishFixture(resources=minimal_service()) as fixture:
            provider = _provider(
                fixture.port, _flagged(fixture.port), aten_factory=lambda t: _FakeAten(error=error)
            )
            with capture_logs() as logs:
                servers = await _collect(provider)
        assert [s.serial for s in servers] == ["FCH2201V0AB"]
        assert servers[0].reachable is not False
        assert provider.collection_errors == ()
        [warning] = [e for e in logs if e["event"] == "redfish.smbios_serial_failed"]
        assert warning["log_level"] == "warning"

    async def test_a_bmc_with_several_systems_is_not_asked(self) -> None:
        resources = minimal_service()
        resources["/redfish/v1/Systems"] = {
            **resources["/redfish/v1/Systems"],
            "Members": [{"@odata.id": f"/redfish/v1/Systems/{i}"} for i in (1, 2)],
        }
        resources["/redfish/v1/Systems/2"] = {
            **resources["/redfish/v1/Systems/1"],
            "@odata.id": "/redfish/v1/Systems/2",
            "Id": "2",
            "SerialNumber": "SER2",
        }
        fake = _FakeAten(serial="5UF913921L")
        with RedfishFixture(resources=resources) as fixture:
            servers = await _collect(
                _provider(fixture.port, _flagged(fixture.port), aten_factory=lambda t: fake)
            )
        assert fake.entered == 0
        assert "5UF913921L" not in {s.serial for s in servers}

    async def test_a_failure_stub_carries_the_cgi_serial_too(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.infrastructure.providers.redfish import provider as rf

        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("mapper blew up")

        monkeypatch.setattr(rf, "system_to_provider_server", boom)
        with RedfishFixture(resources=minimal_service()) as fixture:
            servers = await _collect(
                _provider(
                    fixture.port,
                    _flagged(fixture.port),
                    aten_factory=lambda t: _FakeAten(serial="5UF913921L"),
                )
            )
        assert [(s.serial, s.reachable) for s in servers] == [("5UF913921L", False)]
