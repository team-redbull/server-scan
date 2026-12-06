"""Schemas for `/api/v1/switch-pairs/zone` (ADR-0075)."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator, model_validator

from app.domain.value_objects.placement import ZONES, normalize_switch_pair


class SwitchPairZone(BaseModel):
    """A pair of switches and the zone they are in."""

    switches: list[str] = Field(description="The two switch names, lowercase and sorted.")
    zone: str


class SwitchPairZoneRequest(BaseModel):
    """The body for mapping a pair of switches (leaves or fabric interconnects) to a zone."""

    switches: list[str] = Field(min_length=2, max_length=2)
    zone: str

    @field_validator("zone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        """
        Reject a zone outside `ZONES`.

        Args:
            value (str): The submitted zone.

        Returns:
            str: The lowercase zone.

        Raises:
            ValueError: If it is not in `ZONES`.
        """
        lowered = value.strip().lower()
        if lowered not in ZONES:
            raise ValueError(f"zone must be one of {', '.join(ZONES)}")
        return lowered

    @model_validator(mode="after")
    def _two_different_switches(self) -> SwitchPairZoneRequest:
        """
        Require two distinct, non-blank switch names, stored normalized.

        Returns:
            SwitchPairZoneRequest: The request with its names normalized.

        Raises:
            ValueError: If a name is blank or both are the same switch.
        """
        pair = normalize_switch_pair(self.switches[0], self.switches[1])
        if pair is None:
            raise ValueError("switches must be two different, non-blank names")
        self.switches = list(pair)
        return self
