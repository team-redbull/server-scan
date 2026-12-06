"""Request schemas for `PUT /api/v1/servers/{id}/zone` and `/conf-type` (ADR-0074).

Responses reuse `ServerDetail`, as the maintenance endpoints do.
"""

from __future__ import annotations

from pydantic import BaseModel, field_validator

from app.domain.value_objects.placement import ZONES, normalize_conf_type


class ZoneRequest(BaseModel):
    """The body for setting a server's zone; `null` clears it."""

    zone: str | None

    @field_validator("zone")
    @classmethod
    def _known_zone(cls, value: str | None) -> str | None:
        """
        Reject a zone outside `ZONES`.

        Args:
            value (str | None): The submitted zone.

        Returns:
            str | None: The lowercase zone, or `None`.

        Raises:
            ValueError: If it is not in `ZONES`.
        """
        if value is None:
            return None
        lowered = value.strip().lower()
        if lowered not in ZONES:
            raise ValueError(f"zone must be one of {', '.join(ZONES)} (or null to clear it)")
        return lowered


class ConfTypeRequest(BaseModel):
    """The body for setting a server's conf type; `null` removes the override."""

    conf_type: str | None

    @field_validator("conf_type")
    @classmethod
    def _well_formed(cls, value: str | None) -> str | None:
        """
        Reject a value that is not `c<digits>` with at most one `.<digits>`.

        Args:
            value (str | None): The submitted conf type.

        Returns:
            str | None: The lowercase conf type, or `None`.

        Raises:
            ValueError: If it does not match.
        """
        if value is None:
            return None
        normalized = normalize_conf_type(value)
        if normalized is None:
            raise ValueError(
                "conf_type must look like c203 or c2.1 (c, digits, at most one .digits)"
            )
        return normalized
