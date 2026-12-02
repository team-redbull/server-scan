"""`Server` -> flat facts dict.

The one place that reaches into the nested `Server` document shape.
Everything downstream (the metric registry's resolvers, condition
evaluation) works against this flat dict, not the domain model — so a
later change to how hardware is nested on `Server` touches this one
function, not every policy evaluation path.

What each fact counts, and the live-data bug behind each choice, is in
docs/architecture.md, "Health policy engine" ("The facts vocabulary").
Every fact counts only definite readings — never UNKNOWN (ADR-0027). Each
`<category>.has_data` says whether anything was read for it at all; the
engine judges no policy in a category without it (ADR-0027, 2026-09-21).
"""

from __future__ import annotations

import re
from typing import Any

from app.domain.enums import HealthSeverity, InstallationType
from app.domain.models.aci import AciNicStatus
from app.domain.models.server import Server

# Failed, in either vocabulary: Redfish `HealthSeverity` or Cisco oper-state.
_FAILED = frozenset({"CRITICAL", "DOWN"})

# An all-UNKNOWN OneView server is one whose links were never read — ADR-0027, 2026-11-26 update.
_LINK_STATE_NOT_READ = frozenset({"ONEVIEW"})
# Collectors whose BMC is actually checked (docs/adr/0037); UCS and Intersight
# reach servers through an aggregator and are never probed.
_BMC_CHECKED = frozenset({"REDFISH_STANDALONE", "OPENMANAGE", "ONEVIEW"})

# OME job-status ids (ADR-0066): only a finished run is a verdict; the rest is UNKNOWN.
_PROFILE_FAILED = 2070
_PROFILE_JUDGED = frozenset({2060, _PROFILE_FAILED})

# A UCS disk that is gone but whose virtual drive is not (ADR-0068): the volume policy judges it,
# so it is in neither the OS nor the data bucket.
_LOST_LEG = "missing"

# Degraded or dead, counted together for the disk and DIMM checks.
_NOT_GOOD = frozenset({"CRITICAL", "WARNING", "DOWN"})

# Storage builds only the server's name records; one boolean fact each.
_STORAGE_NAME_TOKENS = {"server.name_has_10tb": "10tb", "server.name_has_5tb": "5tb"}


def _has_name_token(name: str | None, token: str) -> bool:
    """
    Whether `name` carries `token` as a whole `-`-delimited segment.

    Not a substring check: `"35tb"` must never match `"5tb"` (a real
    35TB-class server, 2026-09-17).

    Args:
        name (str | None): The server's name.
        token (str): The lowercase token to look for, e.g. `"5tb"`.

    Returns:
        bool: Whether one of `name`'s hyphen-delimited segments is exactly `token`.
    """
    return token in (name or "").lower().split("-")


_CAPACITY_TOKEN = re.compile(r"^(\d+)tb$")


def _name_capacity_bytes(name: str | None) -> int | None:
    """
    The nominal capacity a `-<N>tb` name segment promises, in decimal bytes.

    Any whole segment, not just `"5tb"`/`"10tb"` — ADR update, 2026-09-17.

    Args:
        name (str | None): The server's name.

    Returns:
        int | None: `N * 10**12` bytes, or None if no segment matches.
    """
    for segment in (name or "").lower().split("-"):
        match = _CAPACITY_TOKEN.match(segment)
        if match:
            return int(match.group(1)) * 1_000_000_000_000
    return None


def _os_disk_capacities(drives: list[Any]) -> tuple[int, ...]:
    """
    Capacities that identify a server's OS disks: the single smallest present.

    All-one-size means no OS disks at all, not all of them.

    Args:
        drives (list[Any]): The server's `StorageDrive`s.

    Returns:
        tuple[int, ...]: The single smallest capacity, or empty when the
            drives carry no capacity or are all one size.
    """
    capacities = {d.capacity_bytes for d in drives if d.capacity_bytes}
    if len(capacities) < 2:
        return ()
    return (min(capacities),)


def _bmc_probed(server: Server) -> bool:
    """
    Whether this server's BMC reachability was actually determined.

    Args:
        server (Server): The server being evaluated.

    Returns:
        bool: True for a checked collector's server that answered or failed;
            False for an aggregator-managed one, or a BMC address we lack.
    """
    if server.source_provider not in _BMC_CHECKED:
        return False
    return not server.reachable or server.network.bmc.host is not None


def extract_facts(server: Server) -> dict[str, Any]:
    """
    Flatten a `Server` into the dotted-key facts dict the metric registry resolves against.

    Args:
        server (Server): The server to extract facts from.

    Returns:
        dict[str, Any]: A flat mapping of dotted metric-name-shaped keys
            (`"memory.total_bytes"`, `"storage.failed_drive_count"`, ...) to
            their current values.
    """
    drive_healths = [d.health for d in server.hardware.storage.drives if d.health is not None]
    link_states = [i.link_state.value for i in server.network.interfaces]
    psu_healths = [p.health for p in server.hardware.power.psus if p.health is not None]
    dimms = server.hardware.memory.modules
    drives = server.hardware.storage.drives
    judged = [d for d in drives if d.health_detail != _LOST_LEG]
    os_capacities = _os_disk_capacities(judged)
    os_disks = [d for d in judged if d.capacity_bytes in os_capacities]
    data_disks = [d for d in judged if d.capacity_bytes not in os_capacities]
    gpus = server.hardware.gpus
    gpu_healths = [g.health for g in gpus if g.health is not None]
    uncorrectable = [
        g.uncorrectable_error_count for g in gpus if g.uncorrectable_error_count is not None
    ]
    name_capacity_bytes = _name_capacity_bytes(server.name)
    controllers = server.hardware.storage.controllers
    raid = server.hardware.storage.raid
    volumes = [v for c in controllers for v in c.volumes if v.raid_type is not None]
    volume_healths = [v.health for c in controllers for v in c.volumes]
    profile_status = server.profile_deployment.last_run_status

    # Only a mode that was read counts: a NIC with none is never judged (ADR-0073).
    access_ports = (
        [
            n.nic_fqdd
            for n in (server.aci.nics if server.aci else [])
            if n.nic_fqdd.upper().startswith("NIC.") and n.mode == "access"
        ]
        if server.classification.installation_type is InstallationType.HOSTED_CLUSTER
        else []
    )

    aci_nics = server.aci.nics if server.aci else []
    idrac_down = sorted(
        n.nic_fqdd
        for n in aci_nics
        if n.nic_fqdd.upper().startswith("IDRAC.EMBEDDED") and n.status is AciNicStatus.LINK_DOWN
    )
    server_nics = [n for n in aci_nics if not n.nic_fqdd.upper().startswith("IDRAC")]

    return {
        "network.aci_has_data": server.aci is not None,
        "network.aci_idrac_down_ports": ", ".join(idrac_down),
        "network.aci_idrac_down_count": len(idrac_down),
        "network.aci_nics_total": len(server_nics),
        "network.aci_nics_up_count": sum(
            1 for n in server_nics if n.status is not AciNicStatus.LINK_DOWN
        ),
        "network.aci_access_port_count": len(access_ports),
        "network.aci_access_ports": ", ".join(sorted(access_ports)),
        "cpu.socket_count": server.hardware.cpu.sockets,
        "memory.total_bytes": server.hardware.memory.total_bytes,
        "storage.drive_count": len(server.hardware.storage.drives),
        "storage.drive_healths": drive_healths,
        "storage.failed_drive_count": sum(
            1 for h in drive_healths if h == HealthSeverity.CRITICAL.value
        ),
        "storage.warning_drive_count": sum(
            1 for h in drive_healths if h == HealthSeverity.WARNING.value
        ),
        "storage.total_bytes": server.hardware.storage.total_bytes,
        "storage.os_disk_count": len(os_disks),
        "storage.os_bad_disk_count": sum(1 for d in os_disks if d.health in _NOT_GOOD),
        "storage.os_failed_disk_count": sum(
            1 for d in os_disks if d.health == HealthSeverity.CRITICAL.value
        ),
        "storage.data_disk_count": len(data_disks),
        "storage.data_bad_disk_count": sum(1 for d in data_disks if d.health in _NOT_GOOD),
        "storage.data_failed_disk_count": sum(
            1 for d in data_disks if d.health == HealthSeverity.CRITICAL.value
        ),
        **{
            fact: _has_name_token(server.name, token)
            for fact, token in _STORAGE_NAME_TOKENS.items()
        },
        "storage.name_capacity_bytes": name_capacity_bytes,
        "storage.capacity_deviation_bytes": (
            abs(server.hardware.storage.total_bytes - name_capacity_bytes)
            if name_capacity_bytes is not None
            else None
        ),
        "raid.has_data": raid.state != "UNKNOWN",
        "raid.state": raid.state,
        "raid.method": raid.method or "unknown",
        "raid.controller_count": len(controllers),
        "raid.volume_count": len(volumes),
        "raid.raid1_volume_count": sum(
            1 for v in volumes if (v.raid_type or "").upper() == "RAID1"
        ),
        "raid.degraded_volume_count": volume_healths.count(HealthSeverity.WARNING.value),
        "raid.failed_volume_count": volume_healths.count(HealthSeverity.CRITICAL.value),
        "raid.missing_drive_count": sum(1 for d in drives if d.health_detail == _LOST_LEG),
        "memory.has_data": server.hardware.memory.total_bytes > 0 or bool(dimms),
        "storage.has_data": bool(drives) or server.hardware.storage.total_bytes > 0,
        # A readable state, not merely an interface: a collector listing NICs
        # it reports UNKNOWN for has read NOTHING about the network —
        # docs/architecture.md, "Health policy engine".
        "network.has_data": any(state != "UNKNOWN" for state in link_states),
        "network.all_unknown": server.source_provider not in _LINK_STATE_NOT_READ
        and bool(link_states)
        and all(s == "UNKNOWN" for s in link_states),
        "storage.all_unknown": bool(drives) and all(d.health in (None, "UNKNOWN") for d in drives),
        "connectivity.has_data": any(
            (
                server.connectivity.facts.fabric_paths_total,
                server.connectivity.facts.fabric_paths_up,
                server.connectivity.facts.fabric_paths_down,
            )
        ),
        "power.has_data": bool(server.hardware.power.psus),
        "gpu.has_data": bool(gpus),
        "bmc.has_data": _bmc_probed(server),
        # Something to compare: a capacity token against a storage total that was read, or
        # a BMC site against a name site. Otherwise UNKNOWN, never a free HEALTHY (ADR-0027).
        "name.has_data": (
            (name_capacity_bytes is not None and server.hardware.storage.total_bytes > 0)
            or bool(server.site_from_bmc and server.site_from_name)
        ),
        "name.site_conflict": bool(
            server.site_from_bmc
            and server.site_from_name
            and server.site_from_bmc != server.site_from_name
        ),
        "name.site_by_bmc": server.site_from_bmc,
        "name.site_by_name": server.site_from_name,
        "profile.has_data": profile_status in _PROFILE_JUDGED,
        "profile.last_run_failed_count": 1 if profile_status == _PROFILE_FAILED else 0,
        "profile.last_run_status": server.profile_deployment.last_run_status_name or "unknown",
        "bmc.unreachable_count": 0 if server.reachable else 1,
        "bmc.unreachable_reason": (
            server.unreachable_reason.value if server.unreachable_reason else "unknown"
        ),
        "memory.dimm_count": len(dimms),
        "memory.degraded_dimm_count": sum(1 for d in dimms if d.health in _NOT_GOOD),
        "network.interface_link_states": link_states,
        "network.interface_count": len(link_states),
        # The denominator every link policy uses, not `interface_count` (ADR-0027).
        "network.links_known_count": sum(1 for s in link_states if s != "UNKNOWN"),
        "network.links_up_count": sum(1 for s in link_states if s == "UP"),
        "connectivity.fabric_paths_total": server.connectivity.facts.fabric_paths_total,
        "connectivity.fabric_paths_up": server.connectivity.facts.fabric_paths_up,
        "connectivity.fabric_paths_down": server.connectivity.facts.fabric_paths_down,
        "power.psu_count": len(server.hardware.power.psus),
        "power.failed_psu_count": sum(1 for h in psu_healths if h == "DOWN"),
        "gpu.count": len(gpus),
        "gpu.failed_count": sum(1 for h in gpu_healths if h in _FAILED),
        "gpu.uncorrectable_error_count": sum(uncorrectable),
    }
