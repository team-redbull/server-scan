"""Seeded system-default health policies.

`default_system_policies()` builds them; `app.application.services.bootstrap`
persists and re-syncs them. What each one is and why it carries the severity
it does — the OS/data disk split, the 1.5 TB capacity-mismatch tolerance,
the removed blanket failed-drive default — is in docs/architecture.md,
"Health policy engine" ("The system-default policies").
"""

from __future__ import annotations

from app.domain.enums import HealthSeverity, ManagerType, Vendor
from app.domain.models.health_policy import EvidenceField, HealthPolicy, PolicyScope
from app.domain.services.health.conditions import Condition
from app.utils.ids import new_id
from app.utils.timeutil import utcnow


def default_system_policies() -> list[HealthPolicy]:
    """
    Build the seeded system-default health policies, unsaved.

    Returns:
        list[HealthPolicy]: Every system default, each a fresh `HealthPolicy`
            with a new id — building, not persisting, is this function's job.
    """
    now = utcnow()
    # Only a fabric interconnect has fabric paths — see docs/adr/0030.
    fabric_scope = PolicyScope(
        vendor=Vendor.CISCO.value,
        manager_types=[ManagerType.UCS_CENTRAL.value, ManagerType.INTERSIGHT.value],
    )

    # Different keys on purpose: a shared key would make the two compete.
    fabric_warning = HealthPolicy(
        id=new_id("health_policy"),
        name="UCS fabric path down (warning)",
        description="Fires when exactly one UCS fabric path is reported down.",
        policy_key="connectivity.fabric_paths_down_warning",
        category="connectivity",
        severity=HealthSeverity.WARNING,
        condition=Condition(metric="connectivity.fabric_paths_down", operator="EQ", value=1),
        evidence=[EvidenceField(key="down", metric="connectivity.fabric_paths_down")],
        message_template="{down} UCS fabric path is down",
        scope=fabric_scope,
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    fabric_critical = HealthPolicy(
        id=new_id("health_policy"),
        name="UCS fabric paths down (critical)",
        description="Fires when two or more UCS fabric paths are reported down.",
        policy_key="connectivity.fabric_paths_down_critical",
        category="connectivity",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="connectivity.fabric_paths_down", operator="GTE", value=2),
        evidence=[EvidenceField(key="down", metric="connectivity.fabric_paths_down")],
        message_template="{down} UCS fabric paths are down",
        scope=fabric_scope,
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    psu_failed_major = HealthPolicy(
        id=new_id("health_policy"),
        name="Power supply failed (redundancy lost)",
        description=(
            "Fires when exactly one power supply reports DOWN and the "
            "server has more than one fitted — redundancy lost, not power "
            "lost, which is exactly what a redundant PSU pair is for."
        ),
        policy_key="power.psu_failed_major",
        category="power",
        severity=HealthSeverity.MAJOR,
        condition=Condition(
            all_of=[
                Condition(metric="power.failed_psu_count", operator="EQ", value=1),
                Condition(metric="power.psu_count", operator="GT", value=1),
            ]
        ),
        evidence=[
            EvidenceField(key="failed", metric="power.failed_psu_count"),
            EvidenceField(key="total", metric="power.psu_count"),
        ],
        message_template="{failed} of {total} power supplies failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    psu_failed_critical = HealthPolicy(
        id=new_id("health_policy"),
        name="Power supply failed (no redundancy left)",
        description=(
            "Fires when two or more power supplies report DOWN, or a "
            "single-PSU server's only one does — either way there is no "
            "working redundancy left. Covers every server kind: UCS and "
            "Intersight report PSUs from OperState, Redfish from the "
            "chassis power subsystem."
        ),
        policy_key="power.psu_failed_critical",
        category="power",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(
            any_of=[
                Condition(metric="power.failed_psu_count", operator="GTE", value=2),
                Condition(
                    all_of=[
                        Condition(metric="power.failed_psu_count", operator="EQ", value=1),
                        Condition(metric="power.psu_count", operator="LTE", value=1),
                    ]
                ),
            ]
        ),
        evidence=[
            EvidenceField(key="failed", metric="power.failed_psu_count"),
            EvidenceField(key="total", metric="power.psu_count"),
        ],
        message_template="{failed} of {total} power supplies failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    os_disk_major = HealthPolicy(
        id=new_id("health_policy"),
        name="OS disk degraded or failed",
        description=(
            "Fires when exactly one OS disk (the smallest capacity present) "
            "reports WARNING or CRITICAL. The boot mirror is unprotected."
        ),
        policy_key="storage.os_disk_bad_major",
        category="storage",
        severity=HealthSeverity.MAJOR,
        condition=Condition(metric="storage.os_bad_disk_count", operator="EQ", value=1),
        evidence=[
            EvidenceField(key="bad", metric="storage.os_bad_disk_count"),
            EvidenceField(key="total", metric="storage.os_disk_count"),
        ],
        message_template="{bad} of {total} OS disks degraded or failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    os_disk_major_multiple = HealthPolicy(
        id=new_id("health_policy"),
        name="Multiple OS disks degraded (none failed outright)",
        description=(
            "Fires when two or more OS disks report WARNING (predictive "
            "failure) but none has actually failed — still MAJOR, not "
            "CRITICAL, until one of them really goes."
        ),
        policy_key="storage.os_disk_bad_major_multiple",
        category="storage",
        severity=HealthSeverity.MAJOR,
        condition=Condition(
            all_of=[
                Condition(metric="storage.os_bad_disk_count", operator="GTE", value=2),
                Condition(metric="storage.os_failed_disk_count", operator="EQ", value=0),
            ]
        ),
        evidence=[
            EvidenceField(key="bad", metric="storage.os_bad_disk_count"),
            EvidenceField(key="total", metric="storage.os_disk_count"),
        ],
        message_template="{bad} of {total} OS disks degraded (predictive failure)",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    os_disk_critical = HealthPolicy(
        id=new_id("health_policy"),
        name="Multiple OS disks degraded or failed",
        description=(
            "Fires when two or more OS disks report WARNING or CRITICAL and "
            "at least one has actually failed. On the usual two-disk boot "
            "mirror, nothing healthy is left."
        ),
        policy_key="storage.os_disk_bad_critical",
        category="storage",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(
            all_of=[
                Condition(metric="storage.os_bad_disk_count", operator="GTE", value=2),
                Condition(metric="storage.os_failed_disk_count", operator="GTE", value=1),
            ]
        ),
        evidence=[
            EvidenceField(key="bad", metric="storage.os_bad_disk_count"),
            EvidenceField(key="total", metric="storage.os_disk_count"),
        ],
        message_template="{bad} of {total} OS disks degraded or failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    large_storage_data_warning = HealthPolicy(
        id=new_id("health_policy"),
        name="Data disk degraded (large-storage server)",
        description=(
            "Fires when exactly one non-OS disk is degraded or failed on a "
            "server whose name carries the 10TB token."
        ),
        policy_key="storage.data_disk_bad_large_warning",
        category="storage",
        severity=HealthSeverity.WARNING,
        condition=Condition(
            all_of=[
                Condition(metric="server.name_has_10tb", operator="EQ", value=True),
                Condition(metric="storage.data_bad_disk_count", operator="EQ", value=1),
            ]
        ),
        evidence=[EvidenceField(key="bad", metric="storage.data_bad_disk_count")],
        message_template="{bad} data disk degraded or failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    large_storage_data_major_multiple = HealthPolicy(
        id=new_id("health_policy"),
        name="Multiple data disks degraded, none failed (large-storage server)",
        description=(
            "Fires when two or more non-OS disks report WARNING (predictive "
            "failure) but none has actually failed, on a server whose name "
            "carries the 10TB token — MAJOR, not CRITICAL, until one really "
            "goes."
        ),
        policy_key="storage.data_disk_bad_large_major_multiple",
        category="storage",
        severity=HealthSeverity.MAJOR,
        condition=Condition(
            all_of=[
                Condition(metric="server.name_has_10tb", operator="EQ", value=True),
                Condition(metric="storage.data_bad_disk_count", operator="GTE", value=2),
                Condition(metric="storage.data_failed_disk_count", operator="EQ", value=0),
            ]
        ),
        evidence=[EvidenceField(key="bad", metric="storage.data_bad_disk_count")],
        message_template="{bad} data disks degraded (predictive failure)",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    large_storage_data_critical = HealthPolicy(
        id=new_id("health_policy"),
        name="Multiple data disks degraded or failed (large-storage server)",
        description=(
            "Fires when two or more non-OS disks are degraded or failed, and "
            "at least one has actually failed, on a server whose name "
            "carries the 10TB token."
        ),
        policy_key="storage.data_disk_bad_large_critical",
        category="storage",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(
            all_of=[
                Condition(metric="server.name_has_10tb", operator="EQ", value=True),
                Condition(metric="storage.data_bad_disk_count", operator="GTE", value=2),
                Condition(metric="storage.data_failed_disk_count", operator="GTE", value=1),
            ]
        ),
        evidence=[EvidenceField(key="bad", metric="storage.data_bad_disk_count")],
        message_template="{bad} data disks degraded or failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    data_disk_warning = HealthPolicy(
        id=new_id("health_policy"),
        name="Data disk degraded",
        description=(
            "Fires when any non-OS disk is degraded or failed on a server "
            "that is not a large-storage node."
        ),
        policy_key="storage.data_disk_bad_warning",
        category="storage",
        severity=HealthSeverity.WARNING,
        condition=Condition(
            all_of=[
                Condition(metric="server.name_has_10tb", operator="EQ", value=False),
                Condition(metric="storage.data_bad_disk_count", operator="GTE", value=1),
            ]
        ),
        evidence=[EvidenceField(key="bad", metric="storage.data_bad_disk_count")],
        message_template="{bad} data disk(s) degraded or failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    all_links_down = HealthPolicy(
        id=new_id("health_policy"),
        name="No network link up",
        description=(
            "Fires when a server reports readable link states and none of them "
            "is up. Says nothing about a server whose link states were never read."
        ),
        policy_key="network.all_links_down",
        category="network",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(
            all_of=[
                Condition(metric="network.links_known_count", operator="GTE", value=1),
                Condition(metric="network.links_up_count", operator="EQ", value=0),
            ]
        ),
        evidence=[
            EvidenceField(key="interfaces", metric="network.links_known_count"),
            EvidenceField(key="reported", metric="network.interface_count"),
        ],
        message_template=(
            "no network link is up across {interfaces} of {reported} interface(s) "
            "with a readable link state"
        ),
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    name_capacity_mismatch = HealthPolicy(
        id=new_id("health_policy"),
        name="Storage doesn't match the server's own name",
        description=(
            "Fires when a server's name carries a -<N>tb capacity token "
            "and its total storage differs from that by more than 1.5 TB, "
            "in either direction — judged only when storage was actually "
            "read (a total of zero is never a reading). Generalizes the old 5TB/10TB-specific "
            "rules to any capacity token (docs/architecture.md update, "
            "2026-09-17)."
        ),
        policy_key="storage.name_capacity_mismatch",
        category="name",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(
            all_of=[
                Condition(metric="storage.name_capacity_bytes", operator="EXISTS"),
                Condition(metric="storage.total_bytes", operator="GT", value=0),
                Condition(
                    metric="storage.capacity_deviation_bytes",
                    operator="GT",
                    value=1_500_000_000_000,
                ),
            ]
        ),
        evidence=[
            EvidenceField(key="total", metric="storage.total_bytes"),
            EvidenceField(key="expected", metric="storage.name_capacity_bytes"),
        ],
        message_template="{total:tb} of storage, but the name promises {expected:tb}",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    site_conflict = HealthPolicy(
        id=new_id("health_policy"),
        name="BMC IP and the server's name name different sites",
        description=(
            "Fires when the BMC IP prefix (INVENTORY_SITE_BMC_PREFIXES) names one site and the "
            "server's own name names another. The BMC is the source of truth for the site "
            "(ADR-0057), so this means the name is wrong or the prefix rule is."
        ),
        policy_key="name.site_conflict",
        category="name",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="name.site_conflict", operator="EQ", value=True),
        evidence=[
            EvidenceField(key="bmc", metric="name.site_by_bmc"),
            EvidenceField(key="name", metric="name.site_by_name"),
        ],
        message_template="BMC IP says {bmc}, but the name says {name}",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    degraded_dimm = HealthPolicy(
        id=new_id("health_policy"),
        name="Memory module degraded",
        description=(
            "Fires when one or more DIMMs report WARNING or CRITICAL. Only "
            "providers that read per-DIMM health populate this; one that "
            "does not leaves the count at zero and this never fires."
        ),
        policy_key="memory.degraded_dimm",
        category="memory",
        severity=HealthSeverity.WARNING,
        condition=Condition(metric="memory.degraded_dimm_count", operator="GTE", value=1),
        evidence=[
            EvidenceField(key="bad", metric="memory.degraded_dimm_count"),
            EvidenceField(key="total", metric="memory.dimm_count"),
        ],
        message_template="{bad} of {total} memory modules degraded",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    single_link_up = HealthPolicy(
        id=new_id("health_policy"),
        name="Only one network link up",
        description=(
            "Fires when exactly one interface is up. Treated the same as "
            "every link being down: not enough to install or run the "
            "server on, not just degraded redundancy (docs/adr/0027, "
            "2026-09-23 update). A server presenting only ONE port counts "
            "too — two bonded uplinks are a platform requirement, so one "
            "port that happens to be up is a server that cannot meet it, "
            "not a smaller server that is fine."
        ),
        policy_key="network.single_link_up",
        category="network",
        severity=HealthSeverity.CRITICAL,
        # No floor on links_known_count: requiring two let a single-port server
        # pass by having too few NICs to fail. EQ 1 keeps this disjoint from
        # network.all_links_down — docs/architecture.md, "Health policy engine".
        condition=Condition(metric="network.links_up_count", operator="EQ", value=1),
        evidence=[
            EvidenceField(key="up", metric="network.links_up_count"),
            EvidenceField(key="interfaces", metric="network.links_known_count"),
        ],
        message_template="only {up} of {interfaces} readable network links is up",
        # Physical servers only: a one-NIC VM is normal (ADR-0058).
        scope=PolicyScope(
            manager_types=[
                ManagerType.OPENMANAGE.value,
                ManagerType.REDFISH_STANDALONE.value,
                ManagerType.ONEVIEW.value,
                ManagerType.INTERSIGHT.value,
                ManagerType.UCS_CENTRAL.value,
                ManagerType.UCS_MANAGER.value,
            ]
        ),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    not_trunk = HealthPolicy(
        id=new_id("health_policy"),
        name="Server ports are not in trunk",
        description=(
            "Fires on a Dell hosted-cluster server with a NIC port whose ACI leaf port is in "
            "access mode (its AEP name contains 'access'). A port whose mode was not read is not "
            "judged, and the iDRAC port is ignored (docs/adr/0073)."
        ),
        policy_key="network.not_trunk",
        category="network",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="network.aci_access_port_count", operator="GT", value=0),
        evidence=[EvidenceField(key="ports", metric="network.aci_access_ports")],
        message_template="server ports are not in trunk: {ports}",
        scope=PolicyScope(vendor=Vendor.DELL.value),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    idrac_link_down = HealthPolicy(
        id=new_id("health_policy"),
        name="iDRAC port link down",
        description=(
            "Fires on a Dell server whose iDRAC port the ACI scan found with link down: its BMC "
            "is unreachable. Skipped for a server the ACI job never scanned (docs/adr/0073)."
        ),
        policy_key="network.idrac_link_down",
        category="network",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(
            all_of=[
                Condition(metric="network.aci_has_data", operator="EQ", value=True),
                Condition(metric="network.aci_idrac_down_count", operator="GT", value=0),
            ]
        ),
        evidence=[EvidenceField(key="ports", metric="network.aci_idrac_down_ports")],
        message_template="the iDRAC port is down, the server's BMC will not be reachable: {ports}",
        scope=PolicyScope(vendor=Vendor.DELL.value),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    aci_fewer_than_two_nics_up = HealthPolicy(
        id=new_id("health_policy"),
        name="Fewer than two server NICs up in the fabric",
        description=(
            "Fires on a Dell server whose ACI scan finds fewer than two non-iDRAC NICs with link "
            "up; an unresolved fabric lookup still counts as up. Skipped for a server the ACI "
            "job never scanned (docs/adr/0073)."
        ),
        policy_key="network.aci_fewer_than_two_nics_up",
        category="network",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(
            all_of=[
                Condition(metric="network.aci_has_data", operator="EQ", value=True),
                Condition(metric="network.aci_nics_up_count", operator="LT", value=2),
            ]
        ),
        evidence=[
            EvidenceField(key="up", metric="network.aci_nics_up_count"),
            EvidenceField(key="total", metric="network.aci_nics_total"),
        ],
        message_template="only {up} of {total} server NICs are up in the fabric view",
        scope=PolicyScope(vendor=Vendor.DELL.value),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    failed_gpu = HealthPolicy(
        id=new_id("health_policy"),
        name="GPU failed",
        description=(
            "Fires when one or more GPUs report a failed state, in either "
            "vocabulary the providers use — CRITICAL from Redfish, DOWN from "
            "UCS and Intersight."
        ),
        policy_key="gpu.failed",
        category="gpu",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="gpu.failed_count", operator="GTE", value=1),
        evidence=[
            EvidenceField(key="failed", metric="gpu.failed_count"),
            EvidenceField(key="total", metric="gpu.count"),
        ],
        message_template="{failed} of {total} GPUs failed",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    gpu_ecc = HealthPolicy(
        id=new_id("health_policy"),
        name="GPU uncorrectable ECC errors",
        description=(
            "Fires on any uncorrectable ECC error across the server's GPUs. "
            "Only Redfish reports these; a provider that does not leaves the "
            "count at zero and this never fires."
        ),
        policy_key="gpu.uncorrectable_errors",
        category="gpu",
        severity=HealthSeverity.WARNING,
        condition=Condition(metric="gpu.uncorrectable_error_count", operator="GTE", value=1),
        evidence=[EvidenceField(key="errors", metric="gpu.uncorrectable_error_count")],
        message_template="{errors} uncorrectable GPU ECC error(s)",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    bmc_unreachable = HealthPolicy(
        id=new_id("health_policy"),
        name="BMC unreachable",
        description=(
            "Fires when the server's BMC could not be reached: dead, wrong "
            "credentials, TLS failure or timeout. Only collectors that check "
            "the BMC populate it (docs/adr/0037)."
        ),
        policy_key="bmc.unreachable",
        category="bmc",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="bmc.unreachable_count", operator="GTE", value=1),
        evidence=[EvidenceField(key="reason", metric="bmc.unreachable_reason")],
        message_template="BMC unreachable ({reason})",
        scope=PolicyScope(),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    raid_missing = HealthPolicy(
        id=new_id("health_policy"),
        name="No RAID 1 configured for the OS",
        description=(
            "Fires when the collector read every RAID source it trusts for this server and "
            "found no RAID 1 for the OS (ADR-0048). Three states: PRESENT (healthy), "
            "ABSENT (this policy) and UNKNOWN, where the BMC cannot say - software RAID "
            "such as a DGX's mdadm, an old BMC with no storage schema - which is never a verdict."
        ),
        policy_key="raid.os_mirror_missing",
        category="raid",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="raid.state", operator="EQ", value="ABSENT"),
        evidence=[
            EvidenceField(key="method", metric="raid.method"),
            EvidenceField(key="volumes", metric="raid.volume_count"),
            EvidenceField(key="controllers", metric="raid.controller_count"),
        ],
        message_template=(
            "no RAID 1 for the OS (read via {method}: {volumes} virtual disk(s) "
            "across {controllers} controller(s))"
        ),
        scope=PolicyScope(
            manager_types=[
                ManagerType.OPENMANAGE.value,
                ManagerType.REDFISH_STANDALONE.value,
                ManagerType.UCS_CENTRAL.value,
                ManagerType.UCS_MANAGER.value,
            ]
        ),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    volume_degraded = HealthPolicy(
        id=new_id("health_policy"),
        name="Virtual drive degraded",
        description=(
            "Fires when UCS Manager reports a virtual drive degraded, partially degraded or "
            "rebuilding: the mirror has lost a leg or is resyncing (ADR-0068). UCS collectors only."
        ),
        policy_key="raid.volume_degraded",
        category="raid",
        severity=HealthSeverity.MAJOR,
        condition=Condition(metric="raid.degraded_volume_count", operator="GTE", value=1),
        evidence=[EvidenceField(key="degraded", metric="raid.degraded_volume_count")],
        message_template="{degraded} virtual drive(s) degraded",
        scope=PolicyScope(
            manager_types=[ManagerType.UCS_CENTRAL.value, ManagerType.UCS_MANAGER.value]
        ),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    drive_missing = HealthPolicy(
        id=new_id("health_policy"),
        name="Drive missing",
        description=(
            "Fires when UCS Manager lists a disk it cannot see, beside a non-optimal virtual "
            "drive: the mirror has lost a leg (ADR-0068). A disk still present but degraded "
            "stays MAJOR. UCS collectors only."
        ),
        policy_key="raid.drive_missing",
        category="raid",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="raid.missing_drive_count", operator="GTE", value=1),
        evidence=[EvidenceField(key="missing", metric="raid.missing_drive_count")],
        message_template="{missing} drive(s) missing",
        scope=PolicyScope(
            manager_types=[ManagerType.UCS_CENTRAL.value, ManagerType.UCS_MANAGER.value]
        ),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    volume_failed = HealthPolicy(
        id=new_id("health_policy"),
        name="Virtual drive offline",
        description=(
            "Fires when UCS Manager reports a virtual drive offline: its data is unavailable "
            "(ADR-0068). UCS collectors only."
        ),
        policy_key="raid.volume_failed",
        category="raid",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="raid.failed_volume_count", operator="GTE", value=1),
        evidence=[EvidenceField(key="failed", metric="raid.failed_volume_count")],
        message_template="{failed} virtual drive(s) offline",
        scope=PolicyScope(
            manager_types=[ManagerType.UCS_CENTRAL.value, ManagerType.UCS_MANAGER.value]
        ),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    profile_failed = HealthPolicy(
        id=new_id("health_policy"),
        name="Profile deployment failed",
        description=(
            "Fires when OpenManage Enterprise reports the server's profile last deployment run "
            "as Failed (job status 2070), so its configuration did not complete (ADR-0066). "
            "A run that completed (2060) is healthy; anything else is UNKNOWN, never a verdict."
        ),
        policy_key="profile.deployment_failed",
        category="profile",
        severity=HealthSeverity.CRITICAL,
        condition=Condition(metric="profile.last_run_failed_count", operator="GTE", value=1),
        evidence=[EvidenceField(key="status", metric="profile.last_run_status")],
        message_template="profile deployment {status}",
        scope=PolicyScope(manager_types=[ManagerType.OPENMANAGE.value]),
        source="SYSTEM_DEFAULT",
        priority=100,
        system=True,
        created_at=now,
        updated_at=now,
    )

    return [
        fabric_warning,
        fabric_critical,
        psu_failed_major,
        psu_failed_critical,
        os_disk_major,
        os_disk_major_multiple,
        os_disk_critical,
        large_storage_data_warning,
        large_storage_data_major_multiple,
        large_storage_data_critical,
        data_disk_warning,
        name_capacity_mismatch,
        site_conflict,
        degraded_dimm,
        all_links_down,
        single_link_up,
        not_trunk,
        idrac_link_down,
        aci_fewer_than_two_nics_up,
        failed_gpu,
        gpu_ecc,
        bmc_unreachable,
        raid_missing,
        volume_degraded,
        drive_missing,
        volume_failed,
        profile_failed,
    ]
