"""A server's zone and conf type: the closed zone list, and reading a conf type from a name.

`ZONES` is the one place to edit when a zone is added. A zone is only ever set by an admin
(ADR-0074); a conf type is read from the name unless an admin overrides it.
"""

from __future__ import annotations

import re

ZONES: tuple[str, ...] = ("az1", "az2", "az3")

# `c`, ASCII digits, at most one `.digits`, at most one letter: c203, c2.1, c206d, c2.2d.
CONF_TYPE_PATTERN = re.compile(r"c[0-9]+(?:\.[0-9]+)?[a-z]?")
# Alone in the name: no letter or digit around it, and no second `.digits` (c2.1.3 is not one).
_CONF_TYPE_IN_NAME = re.compile(
    r"(?<![a-z0-9])c[0-9]+(?:\.[0-9]+)?[a-z]?(?![a-z0-9]|\.[0-9])", re.IGNORECASE | re.ASCII
)


def normalize_conf_type(value: str) -> str | None:
    """
    Check a conf type and put it in its stored form.

    Args:
        value (str): The candidate, e.g. `"C203"` or `"c2.1"`.

    Returns:
        str | None: The lowercase value, `None` when it is not `c<digits>[.<digits>][letter]`.
    """
    lowered = value.strip().lower()
    return lowered if CONF_TYPE_PATTERN.fullmatch(lowered) else None


def parse_conf_type(name: str | None) -> str | None:
    """
    Read a conf type out of a server name.

    `ocp-c206-mtl-tlv-<serial>` gives `c206`, `ocp-c2.1-mtl-nyc-<serial>` gives `c2.1`.
    No match, or two different matches, give `None` (the same rule as a site).

    Args:
        name (str | None): The server's name.

    Returns:
        str | None: The conf type, lowercase.
    """
    if not name:
        return None
    found = {match.group(0).lower() for match in _CONF_TYPE_IN_NAME.finditer(name)}
    return found.pop() if len(found) == 1 else None


def normalize_switch_pair(first: str, second: str) -> tuple[str, str] | None:
    """
    Put a pair of switch names (ACI leaves or fabric interconnects) in its stored form.

    Args:
        first (str): One switch name, e.g. `"Leaf-1140"`.
        second (str): The other.

    Returns:
        tuple[str, str] | None: The two names stripped, lowercased and sorted, so the order and
            case a caller used never matter; `None` when one is blank or both are the same.
    """
    pair = sorted((first.strip().casefold(), second.strip().casefold()))
    if not pair[0] or pair[0] == pair[1]:
        return None
    return pair[0], pair[1]
