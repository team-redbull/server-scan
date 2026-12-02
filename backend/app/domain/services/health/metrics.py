"""The health metric registry.

Declared in code, not the database: every metric a health policy can
reference must be a known, typed entry here, so an operator/metric
mismatch (`COUNT_GT` against a scalar, `IN` with a non-list value) is
rejected when a policy is *saved*, not discovered mid-evaluation against
10,000 servers. Extensible per module — a future vendor package registers
its own metrics by calling `register()` at import time, the same way core
metrics are registered below; `register()` raises on a duplicate name so a
naming collision between two provider packages is a loud startup failure,
not a silent shadow.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class MetricType(StrEnum):
    """The value shapes a metric can carry, used to validate operator compatibility."""

    INT = "INT"
    FLOAT = "FLOAT"
    STRING = "STRING"
    BOOL = "BOOL"
    ENUM = "ENUM"
    LIST_STRING = "LIST_STRING"
    LIST_INT = "LIST_INT"


@dataclass(frozen=True, slots=True)
class MetricDef:
    """One registered metric: its name, type, and how to resolve it from a facts dict."""

    name: str
    type: MetricType
    category: str
    description: str
    resolver: Callable[[dict[str, Any]], Any]
    enum_values: tuple[str, ...] | None = None
    provider: str = "core"


class MetricRegistry:
    """
    The known health metrics, keyed by name.

    Not a singleton: built once at startup and passed explicitly, so a
    test can build a smaller one without monkeypatching.
    """

    def __init__(self) -> None:
        """Start with an empty registry."""
        self._metrics: dict[str, MetricDef] = {}

    def register(self, metric: MetricDef) -> None:
        """
        Add a metric definition to the registry.

        Args:
            metric (MetricDef): The metric to register.

        Raises:
            ValueError: If a metric with the same name is already registered.
        """
        if metric.name in self._metrics:
            raise ValueError(f"metric {metric.name!r} is already registered")
        self._metrics[metric.name] = metric

    def get(self, name: str) -> MetricDef | None:
        """
        Look up a registered metric by name.

        Args:
            name (str): The metric name.

        Returns:
            MetricDef | None: The matching definition, or `None` if unregistered.
        """
        return self._metrics.get(name)

    def __contains__(self, name: str) -> bool:
        """Whether `name` is a registered metric."""
        return name in self._metrics

    def all(self) -> list[MetricDef]:
        """
        List every registered metric.

        Returns:
            list[MetricDef]: All registered metrics, sorted by name.
        """
        return sorted(self._metrics.values(), key=lambda m: m.name)


# Fact resolvers read `extract_facts`' flat dict and never raise for a
# missing key — they return a type-appropriate empty/zero value.


def _get(facts: dict[str, Any], key: str, default: Any) -> Any:
    return facts.get(key, default)


def build_default_registry() -> MetricRegistry:
    """
    Build the registry of core metrics every deployment ships with.

    Returns:
        MetricRegistry: A registry with the memory/storage/network/
            connectivity/power core metrics registered.
    """
    registry = MetricRegistry()

    registry.register(
        MetricDef(
            name="cpu.socket_count",
            type=MetricType.INT,
            category="cpu",
            description="Number of populated CPU sockets",
            resolver=lambda f: _get(f, "cpu.socket_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="memory.total_bytes",
            type=MetricType.INT,
            category="memory",
            description="Total installed memory in bytes",
            resolver=lambda f: _get(f, "memory.total_bytes", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.drive_count",
            type=MetricType.INT,
            category="storage",
            description="Number of storage drives reported",
            resolver=lambda f: _get(f, "storage.drive_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.drive_healths",
            type=MetricType.LIST_STRING,
            category="storage",
            description="Health string reported per drive",
            resolver=lambda f: _get(f, "storage.drive_healths", []),
        )
    )
    registry.register(
        MetricDef(
            name="storage.failed_drive_count",
            type=MetricType.INT,
            category="storage",
            description="Count of drives with health == CRITICAL",
            resolver=lambda f: _get(f, "storage.failed_drive_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.interface_link_states",
            type=MetricType.LIST_STRING,
            category="network",
            description="Link state reported per network interface",
            resolver=lambda f: _get(f, "network.interface_link_states", []),
        )
    )
    registry.register(
        MetricDef(
            name="connectivity.fabric_paths_total",
            type=MetricType.INT,
            category="connectivity",
            description="Total fabric attachments reported",
            resolver=lambda f: _get(f, "connectivity.fabric_paths_total", 0),
        )
    )
    registry.register(
        MetricDef(
            name="connectivity.fabric_paths_up",
            type=MetricType.INT,
            category="connectivity",
            description="Fabric attachments with oper_state == UP",
            resolver=lambda f: _get(f, "connectivity.fabric_paths_up", 0),
        )
    )
    registry.register(
        MetricDef(
            name="connectivity.fabric_paths_down",
            type=MetricType.INT,
            category="connectivity",
            description="Fabric attachments with oper_state == DOWN",
            resolver=lambda f: _get(f, "connectivity.fabric_paths_down", 0),
        )
    )
    registry.register(
        MetricDef(
            name="power.psu_count",
            type=MetricType.INT,
            category="power",
            description="Number of power supplies reported",
            resolver=lambda f: _get(f, "power.psu_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="power.failed_psu_count",
            type=MetricType.INT,
            category="power",
            description="Count of PSUs with health == DOWN",
            resolver=lambda f: _get(f, "power.failed_psu_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.warning_drive_count",
            type=MetricType.INT,
            category="storage",
            description="Count of drives with health == WARNING",
            resolver=lambda f: _get(f, "storage.warning_drive_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.total_bytes",
            type=MetricType.INT,
            category="storage",
            description="Total storage capacity across all drives, in bytes",
            resolver=lambda f: _get(f, "storage.total_bytes", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.os_disk_count",
            type=MetricType.INT,
            category="storage",
            description="Drives identified as OS disks (the smallest capacity present)",
            resolver=lambda f: _get(f, "storage.os_disk_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.os_bad_disk_count",
            type=MetricType.INT,
            category="storage",
            description="OS disks reporting WARNING or CRITICAL health",
            resolver=lambda f: _get(f, "storage.os_bad_disk_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.os_failed_disk_count",
            type=MetricType.INT,
            category="storage",
            description="OS disks reporting CRITICAL health specifically",
            resolver=lambda f: _get(f, "storage.os_failed_disk_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.data_disk_count",
            type=MetricType.INT,
            category="storage",
            description="Drives that are not OS disks",
            resolver=lambda f: _get(f, "storage.data_disk_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.data_bad_disk_count",
            type=MetricType.INT,
            category="storage",
            description="Non-OS drives reporting WARNING or CRITICAL health",
            resolver=lambda f: _get(f, "storage.data_bad_disk_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="storage.data_failed_disk_count",
            type=MetricType.INT,
            category="storage",
            description="Non-OS drives reporting CRITICAL health specifically",
            resolver=lambda f: _get(f, "storage.data_failed_disk_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="server.name_has_10tb",
            type=MetricType.BOOL,
            category="storage",
            description="Whether the server's name carries the 10TB token",
            resolver=lambda f: _get(f, "server.name_has_10tb", False),
        )
    )
    registry.register(
        MetricDef(
            name="server.name_has_5tb",
            type=MetricType.BOOL,
            category="storage",
            description="Whether the server's name carries the 5TB token",
            resolver=lambda f: _get(f, "server.name_has_5tb", False),
        )
    )
    registry.register(
        MetricDef(
            name="storage.name_capacity_bytes",
            type=MetricType.INT,
            category="storage",
            description="The capacity a `-<N>tb` name segment promises, or None",
            resolver=lambda f: _get(f, "storage.name_capacity_bytes", None),
        )
    )
    registry.register(
        MetricDef(
            name="storage.capacity_deviation_bytes",
            type=MetricType.INT,
            category="storage",
            description="abs(total_bytes - name_capacity_bytes), or None without a name token",
            resolver=lambda f: _get(f, "storage.capacity_deviation_bytes", None),
        )
    )
    registry.register(
        MetricDef(
            name="memory.dimm_count",
            type=MetricType.INT,
            category="memory",
            description="Number of fitted DIMMs reported",
            resolver=lambda f: _get(f, "memory.dimm_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="memory.degraded_dimm_count",
            type=MetricType.INT,
            category="memory",
            description="DIMMs reporting WARNING or CRITICAL health",
            resolver=lambda f: _get(f, "memory.degraded_dimm_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.interface_count",
            type=MetricType.INT,
            category="network",
            description="Number of network interfaces reported",
            resolver=lambda f: _get(f, "network.interface_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.aci_has_data",
            type=MetricType.BOOL,
            category="network",
            description="Whether the weekly ACI job has scanned this server (Server.aci exists)",
            resolver=lambda f: _get(f, "network.aci_has_data", False),
        )
    )
    registry.register(
        MetricDef(
            name="network.aci_idrac_down_ports",
            type=MetricType.STRING,
            category="network",
            description="The iDRAC port FQDDs the ACI scan found with link down",
            resolver=lambda f: _get(f, "network.aci_idrac_down_ports", ""),
        )
    )
    registry.register(
        MetricDef(
            name="network.aci_idrac_down_count",
            type=MetricType.INT,
            category="network",
            description="Number of iDRAC ports the ACI scan found with link down",
            resolver=lambda f: _get(f, "network.aci_idrac_down_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.aci_nics_up_count",
            type=MetricType.INT,
            category="network",
            description="Server NICs (not the iDRAC port) whose link is up in the ACI scan",
            resolver=lambda f: _get(f, "network.aci_nics_up_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.aci_nics_total",
            type=MetricType.INT,
            category="network",
            description="Server NICs (not the iDRAC port) the ACI scan listed",
            resolver=lambda f: _get(f, "network.aci_nics_total", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.aci_access_port_count",
            type=MetricType.INT,
            category="network",
            description="Hosted-cluster server NIC ports whose ACI leaf port is in access mode",
            resolver=lambda f: _get(f, "network.aci_access_port_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.aci_access_ports",
            type=MetricType.STRING,
            category="network",
            description="Those NIC ports' names",
            resolver=lambda f: _get(f, "network.aci_access_ports", ""),
        )
    )
    registry.register(
        MetricDef(
            name="network.links_up_count",
            type=MetricType.INT,
            category="network",
            description="Count of interfaces with link_state == UP",
            resolver=lambda f: _get(f, "network.links_up_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="network.links_known_count",
            type=MetricType.INT,
            category="network",
            description="Interfaces whose link state was actually readable (not UNKNOWN)",
            resolver=lambda f: _get(f, "network.links_known_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="gpu.count",
            type=MetricType.INT,
            category="gpu",
            description="Number of GPUs reported",
            resolver=lambda f: _get(f, "gpu.count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="gpu.failed_count",
            type=MetricType.INT,
            category="gpu",
            description="Count of GPUs reporting CRITICAL or DOWN health",
            resolver=lambda f: _get(f, "gpu.failed_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="gpu.uncorrectable_error_count",
            type=MetricType.INT,
            category="gpu",
            description="Uncorrectable ECC errors summed across the server's GPUs",
            resolver=lambda f: _get(f, "gpu.uncorrectable_error_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="raid.state",
            type=MetricType.STRING,
            category="raid",
            description="PRESENT, ABSENT or UNKNOWN: whether the OS disks are mirrored",
            resolver=lambda f: _get(f, "raid.state", "UNKNOWN"),
        )
    )
    registry.register(
        MetricDef(
            name="raid.method",
            type=MetricType.STRING,
            category="raid",
            description="Which Redfish tree the RAID verdict was read from",
            resolver=lambda f: _get(f, "raid.method", "unknown"),
        )
    )
    registry.register(
        MetricDef(
            name="raid.controller_count",
            type=MetricType.INT,
            category="raid",
            description="Number of storage controllers reported (PERC, BOSS, AHCI, NVMe)",
            resolver=lambda f: _get(f, "raid.controller_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="raid.volume_count",
            type=MetricType.INT,
            category="raid",
            description="Virtual disks configured across all storage controllers",
            resolver=lambda f: _get(f, "raid.volume_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="raid.raid1_volume_count",
            type=MetricType.INT,
            category="raid",
            description="Virtual disks of RAID type RAID1 across all storage controllers",
            resolver=lambda f: _get(f, "raid.raid1_volume_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="raid.degraded_volume_count",
            type=MetricType.INT,
            category="raid",
            description="Virtual disks reading WARNING (degraded, partially degraded, rebuilding)",
            resolver=lambda f: _get(f, "raid.degraded_volume_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="raid.missing_drive_count",
            type=MetricType.INT,
            category="raid",
            description="Disks UCS expects but cannot see, beside a non-optimal virtual drive",
            resolver=lambda f: _get(f, "raid.missing_drive_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="raid.failed_volume_count",
            type=MetricType.INT,
            category="raid",
            description="Virtual disks reading CRITICAL (offline)",
            resolver=lambda f: _get(f, "raid.failed_volume_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="profile.last_run_failed_count",
            type=MetricType.INT,
            category="profile",
            description="1 when the server's profile last deployment run failed, else 0",
            resolver=lambda f: _get(f, "profile.last_run_failed_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="profile.last_run_status",
            type=MetricType.STRING,
            category="profile",
            description="The OME name of the profile's last deployment run (Failed, ...)",
            resolver=lambda f: _get(f, "profile.last_run_status", "unknown"),
        )
    )
    registry.register(
        MetricDef(
            name="bmc.unreachable_count",
            type=MetricType.INT,
            category="bmc",
            description="1 when the BMC could not be reached this run, else 0",
            resolver=lambda f: _get(f, "bmc.unreachable_count", 0),
        )
    )
    registry.register(
        MetricDef(
            name="bmc.unreachable_reason",
            type=MetricType.STRING,
            category="bmc",
            description="Why the BMC could not be reached (auth_rejected, timeout, ...)",
            resolver=lambda f: _get(f, "bmc.unreachable_reason", "unknown"),
        )
    )
    registry.register(
        MetricDef(
            name="name.site_conflict",
            type=MetricType.BOOL,
            category="name",
            description="Whether the BMC IP and the server's name name different sites",
            resolver=lambda f: _get(f, "name.site_conflict", False),
        )
    )
    registry.register(
        MetricDef(
            name="name.site_by_bmc",
            type=MetricType.STRING,
            category="name",
            description="The site the BMC IP prefix says, or empty",
            resolver=lambda f: _get(f, "name.site_by_bmc", None) or "",
        )
    )
    registry.register(
        MetricDef(
            name="name.site_by_name",
            type=MetricType.STRING,
            category="name",
            description="The site the server's name says, or empty",
            resolver=lambda f: _get(f, "name.site_by_name", None) or "",
        )
    )
    return registry


# Enforced at policy write time (`validate_condition`), not at evaluation.
OPERATOR_ALLOWED_TYPES: dict[str, frozenset[MetricType]] = {
    "EQ": frozenset(
        {MetricType.INT, MetricType.FLOAT, MetricType.STRING, MetricType.BOOL, MetricType.ENUM}
    ),
    "NE": frozenset(
        {MetricType.INT, MetricType.FLOAT, MetricType.STRING, MetricType.BOOL, MetricType.ENUM}
    ),
    "GT": frozenset({MetricType.INT, MetricType.FLOAT}),
    "GTE": frozenset({MetricType.INT, MetricType.FLOAT}),
    "LT": frozenset({MetricType.INT, MetricType.FLOAT}),
    "LTE": frozenset({MetricType.INT, MetricType.FLOAT}),
    "IN": frozenset({MetricType.INT, MetricType.FLOAT, MetricType.STRING, MetricType.ENUM}),
    "NOT_IN": frozenset({MetricType.INT, MetricType.FLOAT, MetricType.STRING, MetricType.ENUM}),
    "EXISTS": frozenset(MetricType),
    "NOT_EXISTS": frozenset(MetricType),
    "ANY": frozenset({MetricType.LIST_STRING, MetricType.LIST_INT}),
    "ALL": frozenset({MetricType.LIST_STRING, MetricType.LIST_INT}),
    "COUNT_EQ": frozenset({MetricType.LIST_STRING, MetricType.LIST_INT}),
    "COUNT_GT": frozenset({MetricType.LIST_STRING, MetricType.LIST_INT}),
    "COUNT_GTE": frozenset({MetricType.LIST_STRING, MetricType.LIST_INT}),
    "COUNT_LT": frozenset({MetricType.LIST_STRING, MetricType.LIST_INT}),
    "COUNT_LTE": frozenset({MetricType.LIST_STRING, MetricType.LIST_INT}),
}
