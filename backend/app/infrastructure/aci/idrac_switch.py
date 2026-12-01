"""Read one Dell iDRAC's `DellSwitchConnections` with the ACI job's own login (ADR-0073)."""

from __future__ import annotations

from collections.abc import Callable

import structlog

from app.domain.services.aci import NO_LINK, SwitchReading, parse_switch_connections
from app.infrastructure.providers.redfish.client import RedfishClient, RedfishError
from app.infrastructure.providers.redfish.targets import RedfishCredential, RedfishTarget

logger = structlog.get_logger(__name__)

SWITCH_CONNECTIONS = (
    "/redfish/v1/Systems/System.Embedded.1/NetworkPorts/Oem/Dell/DellSwitchConnections"
)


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
                payload = await client.get(SWITCH_CONNECTIONS)
        except RedfishError as exc:
            status = getattr(exc, "status_code", None)
            prefix = f"HTTP {status}: " if status else ""
            return SwitchReading(None, f"{type(exc).__name__}: {prefix}{exc}")
        except Exception as exc:  # one iDRAC never aborts the run (ADR-0062)
            return SwitchReading(None, f"{type(exc).__name__}: {exc}")
        reading = parse_switch_connections(payload)
        logger.debug(
            "aci.idrac_read",
            host=host,
            ports=len(reading.connections or []),
            linked=sum(1 for c in reading.connections or [] if c.switch_mac != NO_LINK),
            error=reading.error,
        )
        return reading
