"""One observation of a server, from a cluster's own point of view.

Pure data and pure functions: `client.py` makes every API call and hands
this module plain dicts. The hostname rules live here because they are the
whole reason this design works across vendors, and they are worth testing
without a cluster.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.domain.enums import OpenShiftState

# Up to the domain's first dot; a conf id's own dot (`c2.1`) belongs to the name.
_SHORT_NAME = re.compile(r"(?:(?<![a-z0-9])c[0-9]+\.[0-9]+|[^.])*")


def name_excluded(hostname: str, exclude_name_parts: tuple[str, ...]) -> bool:
    """
    Whether a hostname contains one of the excluded substrings.

    The one filter for both `nodes` and `agents` (ADR-0024, 2026-09-22).

    Args:
        hostname (str): An already-`clean_hostname`-lowercased hostname.
        exclude_name_parts (tuple[str, ...]): Case-insensitive substrings
            that disqualify it.

    Returns:
        bool: True if any part matches.
    """
    return any(part and part in hostname for part in exclude_name_parts)


def clean_hostname(raw: object) -> str | None:
    """
    Reduce a reported hostname to the form server names are stored in.

    Args:
        raw (object): A hostname as a cluster reported it, in any shape.

    Returns:
        str | None: Lowercased, whitespace-stripped, with any trailing DNS
            domain removed (never at a conf id's dot). `None` for anything empty — never `""`, which
            is the distinction the two-step read in `agent_observation`
            depends on.
    """
    if not isinstance(raw, str):
        return None
    match = _SHORT_NAME.match(raw.strip().lower())
    return (match.group() if match else "") or None


@dataclass(frozen=True, slots=True)
class ClusterObservation:
    """
    What one cluster reports about one machine.

    `hostname` is the match key and is never stored; everything else is
    written onto `Server.openshift` when the hostname resolves to a server.

    Attributes:
        hostname (str): The cleaned hostname to correlate on.
        lifecycle_state (OpenShiftState): What this observation claims.
        cluster_name (str | None): The cluster holding it, if any.
        mce_name (str | None): The reporting MCE, on the agents path only.
        address (str | None): The node's `InternalIP`, on the nodes path
            only (ADR-0036) — where the SSH serial fallback connects when
            the hostname does not uniquely match a server.
        serial (str | None): The hardware serial, on the agents path only
            (ADR-0036) — read from the Agent's own inventory, no SSH
            needed. `None` when the Agent hasn't reported it yet.
        agent_uid (str | None): The Agent CR's `metadata.uid`, on the agents
            path only (ADR-0041): what tells one Agent changing state from two.
    """

    hostname: str
    lifecycle_state: OpenShiftState
    cluster_name: str | None = None
    mce_name: str | None = None
    address: str | None = None
    serial: str | None = None
    agent_uid: str | None = None


def node_internal_ip(node: dict[str, Any]) -> str | None:
    """
    Read a `Node`'s `InternalIP`, for the SSH serial fallback (ADR-0036).

    Args:
        node (dict[str, Any]): A `Node` resource.

    Returns:
        str | None: The first `InternalIP` address, or `None` if the node
            reports none (not yet registered, or a malformed status).
    """
    addresses = (node.get("status") or {}).get("addresses") or []
    for entry in addresses:
        if isinstance(entry, dict) and entry.get("type") == "InternalIP":
            address = entry.get("address")
            if isinstance(address, str) and address:
                return address
    return None


def node_observation(node: dict[str, Any], *, cluster_name: str) -> ClusterObservation | None:
    """
    Read one `Node` as an observation.

    Args:
        node (dict[str, Any]): A `Node` resource.
        cluster_name (str): The cluster this job runs in.

    Returns:
        ClusterObservation | None: The observation, or `None` for a node
            with no usable name, which is counted as unmatched rather than
            guessed at.
    """
    metadata = node.get("metadata") or {}
    hostname = clean_hostname(metadata.get("name"))
    if hostname is None:
        return None
    return ClusterObservation(
        hostname=hostname,
        lifecycle_state=OpenShiftState.INSTALLED,
        cluster_name=cluster_name,
        address=node_internal_ip(node),
    )


def agent_observation(agent: dict[str, Any], *, mce_name: str) -> ClusterObservation | None:
    """
    Read one `Agent` as an observation.

    The requested hostname wins and the reported one is the fallback; the
    order is what makes this work across vendors (ADR-0024).

    Args:
        agent (dict[str, Any]): An `Agent` custom resource.
        mce_name (str): The MCE this job runs in.

    Returns:
        ClusterObservation | None: `INSTALLED` with the cluster when the
            Agent is bound to one, `INSTALLED_TO_INVENTORY` when it is not.
            `None` when neither hostname is usable.
    """
    spec = agent.get("spec") or {}
    inventory = (agent.get("status") or {}).get("inventory") or {}

    # `clean_hostname` returns None, never "", so a present-but-empty
    # requested hostname falls through instead of short-circuiting.
    hostname = clean_hostname(spec.get("hostname")) or clean_hostname(inventory.get("hostname"))
    if hostname is None:
        return None

    serial = _opt_str((inventory.get("systemVendor") or {}).get("serialNumber"))

    agent_uid = _opt_str((agent.get("metadata") or {}).get("uid"))

    cluster = spec.get("clusterDeploymentName") or {}
    cluster_name = cluster.get("name") if isinstance(cluster, dict) else None

    if cluster_name:
        return ClusterObservation(
            hostname=hostname,
            lifecycle_state=OpenShiftState.INSTALLED,
            cluster_name=str(cluster_name),
            mce_name=mce_name,
            serial=serial,
            agent_uid=agent_uid,
        )

    # Registered to the MCE, bound to nothing: the spare pool cluster
    # creation draws on. `cluster_name` stays None — there is no cluster,
    # which is a different claim from a cluster whose name went unread.
    return ClusterObservation(
        hostname=hostname,
        lifecycle_state=OpenShiftState.INSTALLED_TO_INVENTORY,
        mce_name=mce_name,
        serial=serial,
        agent_uid=agent_uid,
    )


def _opt_str(value: object) -> str | None:
    """
    Read a value as a non-empty string, or `None`.

    Args:
        value (object): A raw value from a Kubernetes resource.

    Returns:
        str | None: `value` if it is a non-empty string, else `None`.
    """
    return value if isinstance(value, str) and value else None
