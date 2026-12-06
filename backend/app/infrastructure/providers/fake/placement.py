"""Fake zones and a conf type override for seeded servers, assigned after ingest like `fake.aci`.

Zone is set by an admin only (ADR-0074), so no collector yields one; the seed fills about two
thirds of the fleet and leaves the rest empty so the UI's "Unassigned" bucket has data. A few
servers get a conf type override that differs from their name, so the override has data too.
"""

from __future__ import annotations

import hashlib

from app.domain.models.server import Server
from app.domain.value_objects.placement import ZONES

_UNZONED_PERCENT = 33
_OVERRIDE_PERCENT = 3
_OVERRIDE_VALUE = "c300"


def _bucket(server: Server, salt: str) -> int:
    """
    A stable number in 0-99 for one server and purpose.

    Args:
        server (Server): The server.
        salt (str): What the number is for.

    Returns:
        int: 0-99, the same every run.
    """
    digest = hashlib.sha256(f"{salt}:{server.id}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100


def zone_for(server: Server) -> str | None:
    """
    The fake zone of a server.

    Args:
        server (Server): The seeded server.

    Returns:
        str | None: One of `ZONES`, or `None` for the unzoned third.
    """
    if _bucket(server, "zone-gap") < _UNZONED_PERCENT:
        return None
    return ZONES[_bucket(server, "zone") % len(ZONES)]


def conf_type_override_for(server: Server) -> str | None:
    """
    A fake admin override of the conf type, for a few servers.

    Args:
        server (Server): The seeded server.

    Returns:
        str | None: `"c300"` for about 3% of the fleet, else `None`.
    """
    return _OVERRIDE_VALUE if _bucket(server, "conf-override") < _OVERRIDE_PERCENT else None


def zone_for_pair(pair: tuple[str, str]) -> str:
    """
    The fake zone of a pair of switches (ADR-0075).

    Args:
        pair (tuple[str, str]): The two normalized switch names.

    Returns:
        str: A value of `ZONES`, the same every run.
    """
    digest = hashlib.sha256("|".join(pair).encode()).digest()
    return ZONES[int.from_bytes(digest[:4], "big") % len(ZONES)]
