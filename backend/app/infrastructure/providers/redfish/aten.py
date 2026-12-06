"""Read-only client for the legacy ATEN CGI web API, used only for the SMBIOS serial.

On iLO4-class BMCs built on ATEN/Supermicro boards Redfish reports the wrong
string as `SerialNumber`; the real one is reachable only here. Facts and the
live-verified behaviour: docs/adr/0016, 2026-12-06 update. Never reuse this
module for a CGI endpoint that configures anything.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from types import TracebackType
from typing import Self

import httpx
import structlog

from app.infrastructure.providers.redfish.client import build_ssl_context
from app.infrastructure.providers.redfish.targets import RedfishTarget

logger = structlog.get_logger(__name__)

_LOGIN_PATH = "/cgi/login.cgi"
_LOGOUT_PATH = "/cgi/logout.cgi"
_IPMI_PATH = "/cgi/ipmi.cgi"
_SMBIOS_QUERY = "SMBIOS_INFO.XML=(0,0)"
_MAX_BODY_BYTES = 256 * 1024
_SID = re.compile(r"[A-Za-z0-9]{4,128}")
_FORM = {"Content-Type": "application/x-www-form-urlencoded"}


class AtenError(Exception):
    """The ATEN CGI API did not give a serial: not an ATEN BMC, rejected login, or bad answer."""


def _reject_entities(body: bytes) -> None:
    """
    Refuse XML that declares a DTD or entities, before the parser sees it.

    Args:
        body (bytes): The raw response body.

    Raises:
        AtenError: If it contains `<!DOCTYPE`, `<!ENTITY` or a NUL byte (a wide encoding).
    """
    if b"\x00" in body:
        raise AtenError("the SMBIOS answer is not 8-bit XML (UTF-16/32 would hide a DTD)")
    head = body.upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise AtenError("the SMBIOS answer declares a DTD or entity; refusing to parse it")


def parse_smbios_serial(body: bytes) -> str | None:
    """
    Pull `SYSTEM/@SN` out of an `ipmi.cgi` SMBIOS answer.

    A dead session answers 200 with an HTML redirect page, so a body that is
    not an `<IPMI>` document is an error, never a status-code check.

    Args:
        body (bytes): The raw response body.

    Returns:
        str | None: The stripped serial, `None` when the attribute is blank.

    Raises:
        AtenError: If the body is too large, not XML, or has no `<SYSTEM>`.
    """
    if len(body) > _MAX_BODY_BYTES:
        raise AtenError(f"the SMBIOS answer is {len(body)} bytes, over the {_MAX_BODY_BYTES} cap")
    _reject_entities(body)
    try:
        root = ET.fromstring(body)  # noqa: S314 - DTD/entities rejected above
    except ET.ParseError as exc:
        raise AtenError(f"the SMBIOS answer is not XML: {exc}") from exc
    system = root.find("SYSTEM") if root.tag == "IPMI" else None
    if system is None:
        raise AtenError("the answer has no <IPMI><SYSTEM> element (dead session or wrong page)")
    return (system.get("SN") or "").strip() or None


def _fresh_sid(response: httpx.Response) -> str | None:
    """
    Find the new session token among a login answer's `Set-Cookie` headers.

    The BMC sends one header that expires the old `SID` (empty value) and one
    that sets the new one, so the jar cannot be trusted to pick the right one.

    Args:
        response (httpx.Response): The login response.

    Returns:
        str | None: The last non-empty `SID` value, `None` if there is none.
    """
    sid = None
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        value = rest.split(";", 1)[0].strip()
        if name.strip() == "SID" and _SID.fullmatch(value):
            sid = value
    return sid


class AtenSmbiosClient:
    """
    One CGI session on one BMC, opened and closed with `async with`.

    Exactly one login per entry; exit logs out best-effort. No retries.
    """

    def __init__(
        self,
        *,
        target: RedfishTarget,
        connect_timeout: float,
        read_timeout: float,
        tls_min_version: str = "TLSv1_2",
    ) -> None:
        """
        Build a client for one BMC. No I/O happens here.

        Args:
            target (RedfishTarget): The BMC; its credential and TLS settings are used.
            connect_timeout (float): Seconds to establish a connection.
            read_timeout (float): Seconds to wait for a response body.
            tls_min_version (str): Minimum TLS version name.
        """
        self._target = target
        self._sid: str | None = None
        self._client = httpx.AsyncClient(
            base_url=target.base_url,
            verify=build_ssl_context(target, min_version=tls_min_version),
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=read_timeout,
                write=read_timeout,
                pool=connect_timeout,
            ),
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            headers={"Connection": "close"},
            follow_redirects=False,
        )

    async def __aenter__(self) -> Self:
        """
        Log in.

        Returns:
            Self: The client, holding a live session.

        Raises:
            AtenError: On any failure to log in; the HTTP client is closed first.
        """
        try:
            await self._login()
        except BaseException:
            await self._client.aclose()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """
        Log out best-effort and close the HTTP client.

        Args:
            exc_type (type[BaseException] | None): Exception type, if any.
            exc (BaseException | None): Exception instance, if any.
            tb (TracebackType | None): Traceback, if any.
        """
        try:
            await self._logout()
        finally:
            await self._client.aclose()

    async def _login(self) -> None:
        """
        POST the credential and require a fresh `SID` cookie.

        Raises:
            AtenError: On a non-200 answer (iLO5 says 405, AMI says 404), no fresh
                cookie (the login page came back) or a transport error.
        """
        cred = self._target.credential
        try:
            response = await self._client.post(
                _LOGIN_PATH, data={"name": cred.username, "pwd": cred.password}
            )
        except httpx.HTTPError as exc:
            raise AtenError(f"CGI login failed: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise AtenError(f"CGI login answered HTTP {response.status_code}: not an ATEN BMC")
        sid = _fresh_sid(response)
        if sid is None:
            raise AtenError(f"CGI login for credential {cred.name!r} was rejected (no session)")
        self._sid = sid

    async def _logout(self) -> None:
        """End the session; a failure is logged and swallowed, the BMC reaps it by idle timeout."""
        if self._sid is None:
            return
        try:
            # The BMC answers 411 to a POST without Content-Length.
            await self._client.post(
                _LOGOUT_PATH,
                content=b"",
                headers={**_FORM, "Content-Length": "0", "Cookie": f"SID={self._sid}"},
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "redfish.aten_logout_failed",
                host=self._target.host,
                error_type=type(exc).__name__,
            )

    async def smbios_serial(self) -> str | None:
        """
        Read the chassis serial from the SMBIOS page.

        Returns:
            str | None: The serial, `None` when the BMC reports it blank.

        Raises:
            AtenError: On a non-200 answer, a transport error or an unusable body.
        """
        try:
            response = await self._client.post(
                _IPMI_PATH,
                content=_SMBIOS_QUERY,
                headers={**_FORM, "Cookie": f"SID={self._sid}"},
            )
        except httpx.HTTPError as exc:
            raise AtenError(f"SMBIOS read failed: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise AtenError(f"SMBIOS read answered HTTP {response.status_code}")
        return parse_smbios_serial(response.content)
