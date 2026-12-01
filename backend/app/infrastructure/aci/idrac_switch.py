"""Read one Dell iDRAC's switch connections, or its NICs' MACs, as the ACI job (ADR-0073)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import structlog

from app.domain.services.aci import (
    IDRAC_FQDD,
    NOT_AVAILABLE,
    UNREAD,
    SwitchConnection,
    SwitchReading,
    has_nic_switch_data,
    own_nic,
    parse_switch_connections,
)
from app.infrastructure.providers.redfish.client import RedfishClient, RedfishError
from app.infrastructure.providers.redfish.targets import RedfishCredential, RedfishTarget

logger = structlog.get_logger(__name__)

SWITCH_CONNECTIONS = (
    "/redfish/v1/Systems/System.Embedded.1/NetworkPorts/Oem/Dell/DellSwitchConnections"
)
# Newer iDRAC firmware has no `NetworkPorts` collection.
NEWER_SWITCH_CONNECTIONS = "/redfish/v1/Systems/System.Embedded.1/Oem/Dell/DellSwitchConnections"
SYSTEM_NICS = "/redfish/v1/Systems/System.Embedded.1/EthernetInterfaces"
IDRAC_NICS = "/redfish/v1/Managers/iDRAC.Embedded.1/EthernetInterfaces"


class IdracSwitchReader:
    """Opens one Redfish session per iDRAC and reads its switch connections."""

    def __init__(
        self,
        *,
        credential: RedfishCredential | Callable[[], RedfishCredential],
        port: int,
        verify_tls: bool,
        ca_bundle: str | None,
        connect_timeout: float,
        read_timeout: float,
        tls_min_version: str = "TLSv1_2",
        client_factory: Callable[[RedfishTarget], RedfishClient] | None = None,
    ) -> None:
        """
        Bind the reader to the iDRAC login and TLS settings. No I/O happens here.

        Args:
            credential (RedfishCredential | Callable[[], RedfishCredential]): The ACI job's iDRAC
                account, or where to get the current one before each read.
            port (int): HTTPS port every iDRAC answers on.
            verify_tls (bool): Verify the iDRAC certificate.
            ca_bundle (str | None): PEM bundle trusted in addition to the system store.
            connect_timeout (float): Seconds to establish a connection.
            read_timeout (float): Seconds to wait for a response body.
            tls_min_version (str): Minimum TLS version name.
            client_factory (Callable[[RedfishTarget], RedfishClient] | None): A test seam.
        """
        self._credential = credential
        self._port = port
        self._verify_tls = verify_tls
        self._ca_bundle = ca_bundle
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        self._tls_min_version = tls_min_version
        self._client_factory = client_factory

    async def read(self, host: str) -> SwitchReading:
        """
        Read one iDRAC's switch connections; a failure is returned, never raised.

        Args:
            host (str): The bare iDRAC host.

        Returns:
            SwitchReading: The connections, or the error.
        """
        source = self._credential
        credential = source if isinstance(source, RedfishCredential) else source()
        target = RedfishTarget(
            host=host,
            port=self._port,
            credential=credential,
            verify_tls=self._verify_tls,
            verify_tls_reason=None if self._verify_tls else "INVENTORY_ACI_IDRAC_VERIFY_TLS is off",
            ca_bundle=self._ca_bundle,
            name=None,
        )
        try:
            client = (
                self._client_factory(target)
                if self._client_factory
                else RedfishClient(
                    target=target,
                    connect_timeout=self._connect_timeout,
                    read_timeout=self._read_timeout,
                    tls_min_version=self._tls_min_version,
                )
            )
            async with client:
                reading = await self._read_connections(client, host)
        except RedfishError as exc:
            status = getattr(exc, "status_code", None)
            prefix = f"HTTP {status}: " if status else ""
            return SwitchReading(None, f"{type(exc).__name__}: {prefix}{exc}")
        except Exception as exc:  # one iDRAC never aborts the run (ADR-0062)
            return SwitchReading(None, f"{type(exc).__name__}: {exc}")
        logger.debug(
            "aci.idrac_read",
            host=host,
            ports=len(reading.connections or []),
            linked=sum(1 for c in reading.connections or [] if c.lookup_mac and not c.stale),
            error=reading.error,
        )
        return reading

    async def _read_connections(self, client: RedfishClient, host: str) -> SwitchReading:
        """
        The switch-connection view, or the NICs' own MACs when the iDRAC cannot fill it.

        Args:
            client (RedfishClient): An open client.
            host (str): The iDRAC, for the log.

        Returns:
            SwitchReading: The connections, or why the body is unusable.

        Raises:
            RedfishError: A read failed, both view paths answering 404 included.
        """
        try:
            return parse_switch_connections(await client.get(SWITCH_CONNECTIONS))
        except RedfishError as exc:
            if getattr(exc, "status_code", None) != 404:
                raise
        reading = parse_switch_connections(await client.get(NEWER_SWITCH_CONNECTIONS))
        if reading.connections is None:
            return reading
        if has_nic_switch_data(reading):
            return SwitchReading(
                [
                    replace(c, switch_mac=UNREAD) if c.switch_mac == NOT_AVAILABLE else c
                    for c in reading.connections
                ]
            )
        logger.info("aci.switch_view_empty", host=host, using="the NICs' own MACs")
        return await self._read_own_macs(client)

    async def _read_own_macs(self, client: RedfishClient) -> SwitchReading:
        """
        Every host NIC's and the iDRAC port's own MAC and link state.

        Args:
            client (RedfishClient): An open client.

        Returns:
            SwitchReading: One entry per host NIC and the iDRAC port; an error with no host MAC.
        """
        found: list[SwitchConnection] = []
        for member in await self._members(client, SYSTEM_NICS):
            fqdd = str(member.get("Id") or "")
            if fqdd.upper().startswith("NIC."):
                found.append(own_nic(member, fqdd))
        idrac = [
            own_nic(member, IDRAC_FQDD)
            for member in await self._members(client, IDRAC_NICS)
            if "usb" not in str(member.get("Id") or "").lower()
        ]
        if idrac:
            found.append(next((port for port in idrac if port.server_mac), idrac[0]))
        if not any(c.fqdd != IDRAC_FQDD and c.server_mac for c in found):
            return SwitchReading(None, "no host NIC with a MAC in EthernetInterfaces")
        return SwitchReading(sorted(found, key=lambda c: c.fqdd))

    @staticmethod
    async def _members(client: RedfishClient, path: str) -> list[dict[str, Any]]:
        """
        A collection's members, each read.

        Args:
            client (RedfishClient): An open client.
            path (str): The collection.

        Returns:
            list[dict[str, Any]]: The resources.

        Raises:
            RedfishError: A read failed: a partial list would drop a NIC's stored data.
        """
        listing = (await client.get(path)).get("Members")
        links = [m.get("@odata.id") for m in listing or [] if isinstance(m, dict)]
        return [await client.get(link) for link in links if isinstance(link, str)]
