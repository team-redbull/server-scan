"""`PlacementService`: an admin sets a server's zone or conf type (ADR-0074).

Both writes follow `MaintenanceService`: a revision-checked upsert and an audit event. Setting the
value a server already has changes and records nothing.
"""

from __future__ import annotations

from app.application.services.audit_service import AuditService
from app.domain.models.audit_event import Actor, EventType
from app.domain.models.server import Server
from app.domain.ports.repository import ServerRepository
from app.domain.value_objects.placement import parse_conf_type
from app.errors import NotFoundError
from app.utils.timeutil import utcnow


class PlacementService:
    """Sets `Server.zone` and `Server.conf_type_override`."""

    def __init__(self, *, server_repo: ServerRepository, audit: AuditService) -> None:
        """
        Initialize the service.

        Args:
            server_repo (ServerRepository): The servers collection.
            audit (AuditService): Records the change events.
        """
        self._server_repo = server_repo
        self._audit = audit

    async def set_zone(
        self, server_id: str, zone: str | None, *, actor: Actor, request_id: str | None
    ) -> Server:
        """
        Set or clear a server's zone.

        Args:
            server_id (str): The server.
            zone (str | None): One of `ZONES`, already validated; `None` clears it.
            actor (Actor): Who is changing it.
            request_id (str | None): The originating API request id, if any.

        Returns:
            Server: The server, unchanged when the zone already was `zone`.

        Raises:
            NotFoundError: No server exists with `server_id`.
        """
        server = await self._get_or_404(server_id)
        if server.zone == zone:
            return server
        before = server.zone
        server.zone = zone
        await self._save(server)
        await self._audit.record(
            EventType.SERVER_ZONE_CHANGED,
            actor=actor,
            server_id=server_id,
            server_name=server.name,
            server=server,
            request_id=request_id,
            data={"before": before, "after": zone},
        )
        return server

    async def set_conf_type(
        self, server_id: str, conf_type: str | None, *, actor: Actor, request_id: str | None
    ) -> Server:
        """
        Set or clear a server's conf type override.

        Clearing it hands the value back to the name: `conf_type` is read from the name again.

        Args:
            server_id (str): The server.
            conf_type (str | None): A normalized `c<digits>[.<digits>]`; `None` clears the override.
            actor (Actor): Who is changing it.
            request_id (str | None): The originating API request id, if any.

        Returns:
            Server: The server, unchanged when the override already was `conf_type`.

        Raises:
            NotFoundError: No server exists with `server_id`.
        """
        server = await self._get_or_404(server_id)
        if server.conf_type_override == conf_type:
            return server
        before = server.conf_type
        server.conf_type_override = conf_type
        server.conf_type = conf_type or parse_conf_type(server.name)
        await self._save(server)
        await self._audit.record(
            EventType.SERVER_CONF_TYPE_CHANGED,
            actor=actor,
            server_id=server_id,
            server_name=server.name,
            server=server,
            request_id=request_id,
            data={"before": before, "after": server.conf_type, "override": conf_type},
        )
        return server

    async def _save(self, server: Server) -> None:
        """
        Bump the revision and write the server with a revision check.

        Args:
            server (Server): The server, already changed.
        """
        expected_revision = server.revision
        server.revision += 1
        server.updated_at = utcnow()
        await self._server_repo.upsert_with_revision_check(
            server, expected_revision=expected_revision
        )

    async def _get_or_404(self, server_id: str) -> Server:
        """
        Load a server.

        Args:
            server_id (str): The server.

        Returns:
            Server: The server.

        Raises:
            NotFoundError: No server exists with `server_id`.
        """
        server = await self._server_repo.get_by_id(server_id)
        if server is None:
            raise NotFoundError(
                f"No server with id {server_id!r}.", details={"server_id": server_id}
            )
        return server
