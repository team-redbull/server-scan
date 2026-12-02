"""Best-effort live re-read of one Dell server's ACI data (ADR-0073)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import structlog

from app.application.services.aci_mapping import AciMappingService
from app.domain.enums.core import Vendor
from app.domain.models.server import Server

logger = structlog.get_logger(__name__)


class AciLiveRefresh:
    """Wraps one `AciMappingService`; a failure here never fails the request that called it."""

    def __init__(
        self,
        *,
        service: AciMappingService,
        timeout_seconds: float,
        close: Callable[[], Awaitable[None]],
    ) -> None:
        """
        Bind the service.

        Args:
            service (AciMappingService): Built once for the process.
            timeout_seconds (float): The most one refresh may take.
            close (Callable[[], Awaitable[None]]): Closes the BCS client at shutdown.
        """
        self._service = service
        self._timeout = timeout_seconds
        self._close = close

    async def aclose(self) -> None:
        """Close the BCS connections."""
        await self._close()

    async def refresh(self, server: Server) -> Server | None:
        """
        Re-read a Dell server's switch connections and port details; swallow every failure.

        Args:
            server (Server): The stored server, as fetch-live just persisted it.

        Returns:
            Server | None: The server as stored after its `aci` was rewritten, else None.
        """
        if server.identity.vendor != Vendor.DELL.value or not server.network.bmc.host:
            return None
        try:
            return await self._service.refresh_server(server, timeout_seconds=self._timeout)
        except Exception:
            logger.warning("aci.live_refresh_failed", server=server.name, exc_info=True)
            return None
