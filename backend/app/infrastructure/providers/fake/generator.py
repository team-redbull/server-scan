"""Deterministic fake inventory data.

Produces `ProviderServer` DTOs in the shapes the six collectors that
actually exist emit, so dev and CI fixtures exercise the same field
shapes, vocabularies and absences production does:

* `UCS_CENTRAL` — Cisco blades, which live in a UCS domain registered
  with Central.
* `INTERSIGHT` — Cisco rack units, the ones claimed directly into
  Intersight rather than into a UCS domain. This mirrors the real
  partition: the Intersight collector excludes `ManagementMode == UCSM`
  precisely because UCS Central already owns those servers
  (docs/adr/0017-intersight-collector.md, "Decision 3").
* `ONEVIEW` — HPE ProLiant servers an HPE OneView appliance owns.
* `REDFISH_STANDALONE` — everything else, one BMC at a time.
* `KUBEVIRT` — OpenShift Virtualization VMs, the last 4% of the fleet,
  each drawn from its own RNG so the physical servers before it never move.

A field a collector cannot read is `None` here too, and each collector's
absences differ, which is the point: UCS Central reports a GPU's identity
and its temperature but no memory, Intersight reports the identity with
no telemetry at all, only Redfish reports both — and OneView reports
nothing but identity for an iLO-4 server. A fixture richer than the real
thing hides exactly the gaps worth seeing.

No collector but Redfish reports a GPU's VRAM (see docs/adr/0021), and no
fake server does: every GPU here carries `memory_bytes=None` and the number
the UI shows comes from `GpuCatalog` at ingest, exactly as in production.

Determinism: every random choice goes through a single `random.Random(seed)`
instance threaded through in a fixed order, so `generate_servers(seed=42,
count=1000)` produces byte-identical `ProviderServer` output on every run,
on every machine — this is what makes `tools/seed_inventory.py --seed 42`
reproducible and is asserted directly in
`tests/unit/infrastructure/providers/test_generator.py`.
"""

from __future__ import annotations

import random
import uuid
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import replace

from app.domain.enums import ManagerType, UnreachableReason
from app.domain.models.common import AuditFields
from app.domain.models.manager import Manager, manager_id_and_name
from app.domain.models.site import Site
from app.domain.ports.provider import ProviderAttachment, ProviderNic, ProviderServer
from app.domain.value_objects.site import SiteCatalog, site_catalog
from app.infrastructure.openshift.records import clean_hostname
from app.infrastructure.providers.fake.epochs import apply_epoch

# Managers are fixed; sites come from the catalog — see docs/architecture.md,
# "The fake provider's shape" (every "the doc" pointer in this file means it).
_DEFAULT_SITES = site_catalog("")

COLLECTOR_TYPES: tuple[ManagerType, ...] = (
    ManagerType.UCS_CENTRAL,
    ManagerType.INTERSIGHT,
    ManagerType.OPENMANAGE,
    ManagerType.ONEVIEW,
    ManagerType.REDFISH_STANDALONE,
    ManagerType.KUBEVIRT,
)


def _site_id(code: str) -> str:
    """A site's id *is* its code, with no prefix.

    See docs/architecture.md, "The fake provider's shape".

    Args:
        code (str): A `SiteCode` value.

    Returns:
        str: The `Site` document id.
    """
    return code


def manager_id_for(manager_type: ManagerType, *, kubevirt_cluster: str = "") -> str:
    """
    The `Manager` document id a collector of this type writes.

    Identical to `factory.manager_for`'s id on purpose: both call `manager_id_and_name`.

    Args:
        manager_type (ManagerType): The collector's manager type.
        kubevirt_cluster (str): The VM's cluster; required for `KUBEVIRT` only.

    Returns:
        str: The deterministic manager id.
    """
    return manager_id_and_name(manager_type, kubevirt_cluster=kubevirt_cluster)[0]


def kubevirt_cluster_for(site_code: str) -> str:
    """
    The KubeVirt cluster a fake VM at this site runs on, one per site.

    Args:
        site_code (str): A site code.

    Returns:
        str: The cluster name, which is also its `vm_host.cluster_name`.
    """
    return f"upi-{site_code}"


def _is_blade(model: str) -> bool:
    """
    Whether a Cisco model is a B-series blade rather than a rack unit.

    Args:
        model (str): The model string, e.g. `"UCS B200 M6"`.

    Returns:
        bool: True for a blade.
    """
    parts = model.split()
    return len(parts) > 1 and parts[1].startswith("B")


def _is_ilo4(model: str) -> bool:
    """
    Whether an HPE model carries an iLO 4 rather than an iLO 5/6.

    Gen9 is the iLO-4 generation, whose servers come back identity-only
    (docs/hpe-collectors.md, "Subresources and `collectionState`").

    Args:
        model (str): The model string, e.g. `"ProLiant DL380 Gen9"`.

    Returns:
        bool: True for a Gen9.
    """
    return model.endswith("Gen9")


def collector_for(vendor: str, model: str) -> ManagerType:
    """
    Which collector would really have found this server.

    Split the way the real collectors split the estate (docs/architecture.md,
    "The fake provider's shape").

    Args:
        vendor (str): A `Vendor` value.
        model (str): The server's model.

    Returns:
        ManagerType: The owning collector.
    """
    if vendor == "hp":
        return ManagerType.ONEVIEW
    if vendor == "dell":
        return ManagerType.OPENMANAGE
    if vendor == "kubevirt":
        return ManagerType.KUBEVIRT
    if vendor != "cisco":
        return ManagerType.REDFISH_STANDALONE
    if _is_blade(model):
        return ManagerType.UCS_CENTRAL
    return ManagerType.INTERSIGHT


def provider_type_for(server: ProviderServer) -> str:
    """
    Which collector owns an already-generated server.

    Read back off `external_id`, except Dell, which the vendor decides
    (docs/architecture.md, "The fake provider's shape").

    Args:
        server (ProviderServer): A generated server.

    Returns:
        str: The owning collector's `ManagerType` value.
    """
    if server.external_id.startswith("intersight/"):
        return ManagerType.INTERSIGHT.value
    if server.external_id.startswith("compute/sys-"):
        return ManagerType.UCS_CENTRAL.value
    if server.external_id.startswith("/rest/server-hardware/"):
        return ManagerType.ONEVIEW.value
    if server.external_id.startswith("kubevirt://"):
        return ManagerType.KUBEVIRT.value
    if server.vendor == "dell":
        return ManagerType.OPENMANAGE.value
    return ManagerType.REDFISH_STANDALONE.value


def list_sites(sites: SiteCatalog | None = None) -> list[Site]:
    """
    The sites servers are distributed across.

    Args:
        sites (SiteCatalog | None): The configured sites, or None for the
            shipped default.

    Returns:
        list[Site]: One `Site` per configured site, named as the API
            names it.
    """
    catalog = sites if sites is not None else _DEFAULT_SITES
    return [
        Site(
            id=_site_id(definition.code),
            name=definition.name,
            code=definition.code.upper(),
            audit=AuditFields.new(),
        )
        for definition in catalog.definitions
    ]


def list_managers(sites: SiteCatalog | None = None) -> list[Manager]:
    """
    The managers the seeded fleet is collected through.

    One document per collector, mirroring `factory.manager_for`, and one
    `KUBEVIRT` manager per site's cluster (`kubevirt_cluster_for`).

    Args:
        sites (SiteCatalog | None): The sites the fleet was generated with,
            or None for the shipped default.

    Returns:
        list[Manager]: One `Manager` per collector and KubeVirt cluster.
    """
    codes = (sites if sites is not None else _DEFAULT_SITES).codes
    managers: list[Manager] = []
    for manager_type in COLLECTOR_TYPES:
        kubevirt = manager_type is ManagerType.KUBEVIRT
        for cluster in [kubevirt_cluster_for(code) for code in codes] if kubevirt else [""]:
            manager_id, name = manager_id_and_name(manager_type, kubevirt_cluster=cluster)
            managers.append(
                Manager(
                    id=manager_id,
                    name=name,
                    type=manager_type,
                    endpoint=None,
                    enabled=True,
                    audit=AuditFields.new(),
                )
            )
    return managers


_VENDORS = ("dell", "cisco", "hp", "standalone")

_MODELS: dict[str, tuple[str, ...]] = {
    "dell": ("PowerEdge R650", "PowerEdge R750", "PowerEdge R6515"),
    "cisco": ("UCS C220 M6", "UCS C240 M6", "UCS B200 M6"),
    # Gen9 carries an iLO 4 and comes back identity-only — see `_is_ilo4`.
    "hp": (
        "ProLiant DL380 Gen11",
        "ProLiant DL360 Gen11",
        "ProLiant DL325 Gen11",
        "ProLiant DL380 Gen10",
        "ProLiant DL360 Gen10",
        "ProLiant DL380 Gen9",
        "ProLiant DL360 Gen9",
    ),
    "standalone": ("ThinkSystem SR650 V3", "SYS-221H-TNR", "AS-2125HS-TNR"),
}

_CPU_MODELS: dict[str, tuple[str, ...]] = {
    "dell": ("Intel Xeon Gold 6338", "Intel Xeon Platinum 8358"),
    "cisco": ("Intel Xeon Gold 6348", "Intel Xeon Silver 4314"),
    "hp": ("AMD EPYC 7513", "AMD EPYC 9354"),
    "standalone": ("Intel Xeon Gold 6438Y+", "AMD EPYC 9454"),
}

_NAME_ROLES = ("compute", "control-plane", "infra")

# Hostname hardware token -> the add-in NIC's PCIe slot — see the doc above.
_NIC_PROFILE_SLOTS: tuple[tuple[str, int], ...] = (
    ("h100", 8),
    ("h200", 33),
    ("10tb-", 2),
    ("5tb-", 2),
)
_NAME_HARDWARE_PROFILES = ("", "", "h100", "h200", "10tb", "5tb")  # "" = onboard only

# PowerEdge's onboard NIC is a two-port LOM.
_ONBOARD_PORTS = 2
_SLOT_PORTS = 2

# The collectors that read a BMC over Redfish and so report FQDD names (ADR-0020).
_FQDD_COLLECTORS = (ManagerType.OPENMANAGE, ManagerType.REDFISH_STANDALONE)
_FABRIC_COLLECTORS = (ManagerType.UCS_CENTRAL, ManagerType.INTERSIGHT)

_NAME_ENVIRONMENTS = ("prod", "prep", None)

# A conf type token some `upi` names carry (ADR-0074), picked by index, so no random draw.
_NAME_CONF_TOKENS = ("c2", "c206", "c2.1", "c203")

# Weighted name families; the weights are deliberate — see the doc above.
_NAME_FAMILIES = (
    "hosted_cluster",
    "hosted_cluster",
    "hosted_cluster_hw",
    "mce",
    "upi",
    "upi",
    "upi",
    "upi",
    "unclassified",
)

_DRIVE_MEDIA = ("NVME", "SSD", "SSD", "HDD")

# `HealthSeverity`, the vocabulary every provider boundary normalizes to.
_COMPONENT_HEALTHS = ("HEALTHY", "HEALTHY", "HEALTHY", "HEALTHY", "WARNING", "CRITICAL")

# Cosmetic stand-ins, never read by anything.
_HEALTH_DETAIL_SAMPLES = {"HEALTHY": "OK", "WARNING": "Warning", "CRITICAL": "Critical"}
_PSU_HEALTH_DETAIL_SAMPLES = {
    "UP": "operable",
    "DOWN": "inoperable",
    "DISABLED": "admin-down",
    "UNKNOWN": "unknown",
}

_DRIVE_CAPACITIES_BYTES: dict[str, tuple[int, ...]] = {
    "NVME": (960_000_000_000, 1_920_000_000_000, 3_840_000_000_000),
    "SSD": (480_000_000_000, 960_000_000_000, 1_920_000_000_000),
    "HDD": (2_000_000_000_000, 4_000_000_000_000, 8_000_000_000_000),
}

# GPU identifiers in each management plane's own spelling — see the doc above.
# (vendor, Cisco PID)
_CISCO_GPU_PIDS: tuple[tuple[str, str], ...] = (
    ("NVIDIA", "UCSC-GPU-L40S"),
    ("NVIDIA", "UCSC-GPU-A100-80"),
    ("NVIDIA", "UCSC-GPU-H100-80"),
    ("NVIDIA", "UCSC-GPU-T4-16"),
    ("NVIDIA", "UCSX-GPU-A16"),
)

# (vendor, model string, memory type), as a BMC reports a GPU `Processor`
_BMC_GPU_MODELS: tuple[tuple[str, str, str], ...] = (
    ("NVIDIA", "NVIDIA A100-PCIE-40GB", "HBM2e"),
    ("NVIDIA", "NVIDIA H100 80GB HBM3", "HBM3"),
    ("NVIDIA", "NVIDIA L40S", "GDDR6"),
    ("NVIDIA", "Tesla T4", "GDDR6"),
    ("AMD", "AMD Instinct MI300X", "HBM3"),
)

# Cards the built-in catalog deliberately cannot answer for — see the doc above.
_UNCATALOGED_CISCO_GPU_PIDS: tuple[tuple[str, str], ...] = (("NVIDIA", "UCSC-GPU-A100-40"),)
_UNCATALOGED_BMC_GPU_MODELS: tuple[tuple[str, str, str], ...] = (
    ("NVIDIA", "NVIDIA A100", "HBM2e"),
    ("NVIDIA", "NVIDIA RTX A6000", "GDDR6"),
)
_UNCATALOGED_GPU_SHARE = 0.2

_GPU_COUNTS = (0, 0, 0, 0, 0, 0, 2, 4, 8)  # most servers have none

_ATTACHMENT_COUNTS = (0, 1, 2, 2, 2, 4)  # weighted toward the common 2-up case
_OPER_STATE_PATTERNS: dict[int, tuple[tuple[str, ...], ...]] = {
    1: (("UP",), ("DOWN",)),
    2: (("UP", "UP"), ("UP", "DOWN"), ("DOWN", "DOWN")),
    4: (("UP", "UP", "UP", "UP"), ("UP", "UP", "UP", "DOWN"), ("UP", "DOWN", "UP", "DOWN")),
}

# The seeded link-fault minority — ADR-0027's "Seeded data".
_ALL_LINKS_DOWN_PER_MILLE = 30
_SINGLE_LINK_UP_PER_MILLE = 40

# vNICs per physical port; two is the common OCP bond.
_VNICS_PER_PORT = 2


def _random_mac(rng: random.Random) -> str:
    """
    A syntactically valid random MAC.

    Args:
        rng (random.Random): The seeded generator.

    Returns:
        str: A colon-separated MAC.
    """
    value = rng.getrandbits(48)
    if value in (0, (1 << 48) - 1):  # avoid the reserved all-zero/broadcast forms
        value ^= 1
    hexed = f"{value:012x}"
    return ":".join(hexed[i : i + 2] for i in range(0, 12, 2))


def _random_uuid(rng: random.Random) -> str:
    """
    A random system UUID.

    Args:
        rng (random.Random): The seeded generator.

    Returns:
        str: The UUID in canonical string form.
    """
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def _bmc_address(collector: ManagerType, ip: str) -> str:
    """
    The BMC address the owning collector would report.

    Args:
        collector (ManagerType): The collector that owns the server.
        ip (str): Its BMC address.

    Returns:
        str: `ipmi://<ip>:623` for either Cisco collector — they read the
            same CIMC, and `intersight.mapping.bmc_address` deliberately
            emits the same form `ucs_manager.mapping` does — and the
            `redfish://` form otherwise. OneView shares that form: what
            it reports is the iLO's own address
            (`mpHostInfo.mpIpAddresses[]`), which is a Redfish endpoint.
    """
    if collector in (ManagerType.UCS_CENTRAL, ManagerType.INTERSIGHT):
        return f"ipmi://{ip}:623"
    return f"redfish://{ip}/redfish/v1/Systems/1"


def _external_id(collector: ManagerType, *, index: int, site_index: int, bmc_ip: str) -> str:
    """
    The collector-native identifier for this server.

    Args:
        collector (ManagerType): The collector that owns it.
        index (int): Its index in the generated fleet.
        site_index (int): Its site's position in `_SITE_CODES`, standing in
            for a registered UCS domain.
        bmc_ip (str): Its BMC address.

    Returns:
        str: A domain-qualified UCS DN (`ucs_central.provider.
            central_external_id`'s shape), an `intersight/<moid>` id
            (`intersight.mapping.external_id`'s shape, whose Moid is 24
            hex characters), a OneView `server-hardware` URI (the
            canonical `uri` field, docs/notes/oneview-api.md §3), or the
            `redfish://` system URL.
    """
    if collector is ManagerType.UCS_CENTRAL:
        domain_id = str(1000 + site_index)
        return f"compute/sys-{domain_id}/chassis-{index // 8 + 1}/blade-{index % 8 + 1}"
    if collector is ManagerType.INTERSIGHT:
        return f"intersight/{index:024x}"
    if collector is ManagerType.ONEVIEW:
        return f"/rest/server-hardware/{index:08x}-0000-4000-8000-{index:012x}"
    return f"redfish://{bmc_ip}/redfish/v1/Systems/1"


def _fake_ip(site_index: int, host_index: int) -> str:
    """
    A stable BMC IP for one server.

    Args:
        site_index (int): Its site's position in `_SITE_CODES`.
        host_index (int): Its index in the generated fleet.

    Returns:
        str: A dotted-quad address in a per-site /16.
    """
    return f"10.{site_index + 10}.{host_index // 256}.{host_index % 256}"


# Illustrative names, one set per collector with the concept; no
# REDFISH_STANDALONE row on purpose — docs/architecture.md, "The fake provider's shape".
_TEMPLATE_NAMES: dict[ManagerType, tuple[str, ...]] = {
    ManagerType.UCS_CENTRAL: ("SPT-OCP-Worker-B200", "SPT-OCP-Master-C240", "SPT-UPI-Generic"),
    ManagerType.INTERSIGHT: ("IMM-Worker-Template", "IMM-Master-Template", "UCS-X-Standard"),
    ManagerType.ONEVIEW: (
        "OneView-Gen10-Worker",
        "OneView-Gen11-Master",
        "OneView-Standard-Compute",
    ),
    ManagerType.OPENMANAGE: ("OME-Deploy-Worker", "OME-Deploy-Master", "OME-Standard-Template"),
}


def _profile_run_status(collector: ManagerType, index: int) -> tuple[int | None, str | None]:
    """
    Pick a Dell server's profile last-run result without consuming the random stream.

    Args:
        collector (ManagerType): The collector the server belongs to.
        index (int): The server's index in the fleet.

    Returns:
        tuple[int | None, str | None]: OME's `(2060, "Completed")`, or `(2070, "Failed")` for
            about 1 in 40 servers; `(None, None)` for any collector but OPENMANAGE.
    """
    if collector is not ManagerType.OPENMANAGE:
        return None, None
    return (2070, "Failed") if index % 40 == 7 else (2060, "Completed")


def _profile_template(rng: random.Random, collector: ManagerType) -> tuple[str | None, str | None]:
    """
    The deployment/profile template this server was provisioned from.

    ~10% of servers from a collector that has the concept get none
    (docs/architecture.md, "The fake provider's shape").

    Args:
        rng (random.Random): The seeded generator.
        collector (ManagerType): The collector this server came from.

    Returns:
        tuple[str | None, str | None]: `(name, external_id)` — every
            supported collector references its template by name here, so
            both are the same string; `"", ""` ("read, none") for the ~10%
            without one; `None, None` for a collector with no template
            concept at all (`REDFISH_STANDALONE`).
    """
    names = _TEMPLATE_NAMES.get(collector)
    if names is None:
        return None, None
    if rng.random() < 0.1:
        return "", ""
    name = rng.choice(names)
    return name, name


def _profile_dn(collector: ManagerType, *, name: str, site_code: str) -> str | None:
    """
    The service profile's own DN, which doubles as its org path.

    Only `UCS_CENTRAL` reports one; Intersight has no `Dn` at all
    (docs/architecture.md, "The fake provider's shape").

    Args:
        collector (ManagerType): The collector that owns the server.
        name (str): The server's name, which is its profile's name.
        site_code (str): The site whose org holds the profile.

    Returns:
        str | None: The DN, or `None` for a collector that reports none.
    """
    if collector is not ManagerType.UCS_CENTRAL:
        return None
    return f"org-root/org-{site_code}/ls-{name}"


def _build_name(
    rng: random.Random,
    vendor: str,
    index: int,
    site_code: str,
    model: str,
    memory_gib: int,
    collector: ManagerType,
) -> str:
    """
    A hostname in the shapes this estate actually uses.

    Every shape but the siteless minority embeds `site_code` as a whole
    `-`-delimited token (docs/architecture.md, "The fake provider's shape").

    Args:
        rng (random.Random): The seeded generator.
        vendor (str): The server's vendor.
        index (int): Its index in the generated fleet.
        site_code (str): The site token to embed.
        model (str): Its model, one hostname shape embeds a short form.
        memory_gib (int): Its memory, likewise embedded in that shape.
        collector (ManagerType): The collector that owns it. Only a
            Redfish-sourced server takes a hardware-profile token, since
            that token names a PCIe slot and only an FQDD-shaped interface
            can agree with it.

    Returns:
        str: The hostname.
    """
    family = rng.choice(_NAME_FAMILIES)

    if family == "hosted_cluster":
        # ocp4-hypershift-tlv-01 / ocp4-hypershift-data-tlv-02
        segment = "hypershift-data" if rng.random() < 0.35 else "hypershift"
        return f"ocp4-{segment}-{site_code}-{index % 100:02d}"

    if family == "hosted_cluster_hw":
        # ocp-dell-r650-tlv-128c-1024gb-<serial>
        short_model = model.split()[-1].lower()
        cores = rng.choice((64, 128, 192))
        profile = rng.choice(_NAME_HARDWARE_PROFILES) if collector in _FQDD_COLLECTORS else ""
        hardware = f"{profile}-" if profile else ""
        return (
            f"ocp-{vendor}-{short_model}-{site_code}-{cores}c-"
            f"{memory_gib}gb-{hardware}{vendor[:3].upper()}{index:07d}"
        )

    if family == "mce":
        # ocp4-mce-tlv-01 — also matches the UPI catch-all; rule order decides.
        return f"ocp4-mce-{site_code}-{index % 100:02d}"

    if family == "upi":
        # ocp4-five-compute-01 / ocp4-nyc-control-plane-02 /
        # ocp4-prod-tlv-infra-01
        role = rng.choice(_NAME_ROLES)
        environment = rng.choice(_NAME_ENVIRONMENTS)
        conf = f"-{_NAME_CONF_TOKENS[index % len(_NAME_CONF_TOKENS)]}" if index % 3 == 0 else ""
        prefix = f"ocp4{conf}-{environment}" if environment else f"ocp4{conf}"
        return f"{prefix}-{site_code}-{role}-{index % 100:02d}"

    # No site token and no classifiable shape, on purpose.
    return f"random-server-{index:04d}"


def _build_storage_drives(
    rng: random.Random, count: int
) -> tuple[tuple[dict[str, object], ...], int]:
    """
    A server's drives, keyed exactly as both collectors emit them.

    Args:
        rng (random.Random): The seeded generator.
        count (int): How many drives to build.

    Returns:
        tuple[tuple[dict[str, object], ...], int]: The drives and their
            total capacity in bytes.
    """
    drives: list[dict[str, object]] = []
    total = 0
    for i in range(count):
        media = rng.choice(_DRIVE_MEDIA)
        capacity = rng.choice(_DRIVE_CAPACITIES_BYTES[media])
        health = rng.choice(_COMPONENT_HEALTHS)
        total += capacity
        drives.append(
            {
                "id": f"disk{i}",
                "model": f"{media}-{capacity // 1_000_000_000}G",
                "serial": f"drv{rng.getrandbits(32):08x}",
                "media_type": media,
                "capacity_bytes": capacity,
                "health": health,
                "health_detail": _HEALTH_DETAIL_SAMPLES[health],
            }
        )
    return tuple(drives), total


def _gpu_identity(rng: random.Random, collector: ManagerType) -> tuple[str, str, str | None]:
    """
    The vendor, identifier and memory type one server's GPUs report.

    Cisco answers with a PID, a BMC with the vendor's model string; a fifth
    draw a card the catalog cannot answer for (docs/architecture.md, "The fake provider's shape").

    Args:
        rng (random.Random): The seeded generator.
        collector (ManagerType): The collector that owns the server.

    Returns:
        tuple[str, str, str | None]: `(vendor, model, memory_type)`;
            `memory_type` is `None` for Cisco, which reports no such
            field.
    """
    uncataloged = rng.random() < _UNCATALOGED_GPU_SHARE
    if collector in (ManagerType.UCS_CENTRAL, ManagerType.INTERSIGHT):
        gpu_vendor, model = rng.choice(
            _UNCATALOGED_CISCO_GPU_PIDS if uncataloged else _CISCO_GPU_PIDS
        )
        return gpu_vendor, model, None
    return rng.choice(_UNCATALOGED_BMC_GPU_MODELS if uncataloged else _BMC_GPU_MODELS)


def _build_psus(
    rng: random.Random, collector: ManagerType, *, index: int
) -> tuple[dict[str, object], ...]:
    """
    A server's fitted power supplies, keyed as every real collector emits them.

    Every collector reports PSUs now, so this is never `()`; health is
    UP/DOWN/DISABLED/UNKNOWN, the vocabulary `power.failed_psu_count` reads.

    Args:
        rng (random.Random): The seeded generator.
        collector (ManagerType): The collector that owns the server —
            decides whether `power_watts` is ever populated.
        index (int): This server's position in `generate_servers`, used
            in place of `rng` for `power_watts` — see `_link_states` for
            why a vendor-conditional `rng` draw here would shift every
            later server's fields for a given seed (ADR-0027).

    Returns:
        tuple[dict[str, object], ...]: Two supplies, occasionally one of
            them DOWN so `power.failed_psu_count` has something to read
            locally. `power_watts` is populated on both of a UCS_CENTRAL
            server's PSUs ~5% of the time, echoing the 2-of-42 ratio a
            live domain's `equipmentRackUnitPsuStats` confirmed
            2026-09-14 (docs/cisco-collectors.md, "`power_watts` — real-
            time input power") — never for a collector with no confirmed
            source for it.
    """
    capacity = rng.choice((800, 1200, 1600, 2400))
    failed_bay = rng.choice((1, 2)) if rng.random() < 0.06 else None
    stats_available = (
        collector is ManagerType.UCS_CENTRAL and zlib.crc32(f"psu-stats-{index}".encode()) % 100 < 5
    )
    draw_fraction = (zlib.crc32(f"psu-power-{index}".encode()) % 41 + 20) / 100
    psus: list[dict[str, object]] = []
    for bay in (1, 2):
        health = "DOWN" if bay == failed_bay else "UP"
        psus.append(
            {
                "id": f"PSU{bay}",
                "model": f"{capacity}W Platinum",
                "serial": f"PSU{rng.randint(1_000_000, 9_999_999)}",
                "health": health,
                "health_detail": _PSU_HEALTH_DETAIL_SAMPLES[health],
                "capacity_watts": capacity,
                "power_watts": round(capacity * draw_fraction, 1) if stats_available else None,
            }
        )
    return tuple(psus)


def _build_gpus(rng: random.Random, collector: ManagerType) -> tuple[dict[str, object], ...] | None:
    """
    A server's GPUs, keyed as `redfish.mapping.gpus_from_processors` emits them.

    `memory_bytes` is always `None`, matching every real collector — the
    UI's VRAM figure comes from `GpuCatalog` at ingest, not from here.

    Args:
        rng (random.Random): The seeded generator.
        collector (ManagerType): The collector that owns the server.

    Returns:
        tuple[dict[str, object], ...] | None: The GPUs — empty for most
            servers, which is "none discoverable" rather than "none
            installed".
    """
    count = rng.choice(_GPU_COUNTS)
    gpu_vendor, model, memory_type = _gpu_identity(rng, collector)
    gpus: list[dict[str, object]]
    if collector is ManagerType.UCS_CENTRAL:
        gpus = []
        for _ in range(count):
            health = rng.choice(_COMPONENT_HEALTHS)
            gpus.append(
                {
                    "vendor": gpu_vendor,
                    "model": model,
                    "serial": f"GPU{rng.getrandbits(32):08x}",
                    "memory_bytes": None,
                    "health": health,
                    "health_detail": _HEALTH_DETAIL_SAMPLES[health],
                    "pci_address": f"0000:{rng.randint(0x10, 0xBF):02x}:00.0",
                    "firmware_version": f"{rng.randint(535, 560)}.{rng.randint(0, 99):02d}.01",
                    "memory_type": None,
                    "ecc_mode_enabled": None,
                    "correctable_error_count": None,
                    "uncorrectable_error_count": None,
                    # The one telemetry field UCS reports for a GPU.
                    "temperature_celsius": float(rng.randint(38, 82)),
                    "power_watts": None,
                }
            )
        return tuple(gpus)
    if collector is ManagerType.INTERSIGHT:
        gpus = []
        for _ in range(count):
            health = rng.choice(_COMPONENT_HEALTHS)
            gpus.append(
                {
                    "vendor": gpu_vendor,
                    "model": model,
                    "serial": f"GPU{rng.getrandbits(32):08x}",
                    "memory_bytes": None,
                    "health": health,
                    "health_detail": _HEALTH_DETAIL_SAMPLES[health],
                    "pci_address": None,
                    "firmware_version": None,
                    "memory_type": None,
                    "ecc_mode_enabled": None,
                    "correctable_error_count": None,
                    "uncorrectable_error_count": None,
                    "temperature_celsius": None,
                    "power_watts": None,
                }
            )
        return tuple(gpus)
    gpus = []
    for _ in range(count):
        health = rng.choice(_COMPONENT_HEALTHS)
        gpus.append(
            {
                "vendor": gpu_vendor,
                "model": model,
                "serial": f"GPU{rng.getrandbits(32):08x}",
                "memory_bytes": None,
                "health": health,
                "health_detail": _HEALTH_DETAIL_SAMPLES[health],
                "pci_address": None,
                "firmware_version": f"{rng.randint(535, 560)}.{rng.randint(0, 99):02d}.01",
                "memory_type": memory_type,
                "ecc_mode_enabled": True,
                "correctable_error_count": rng.choice((0, 0, 0, 1, 17)),
                "uncorrectable_error_count": rng.choice((0, 0, 0, 0, 1)),
                "temperature_celsius": float(rng.randint(38, 82)),
                "power_watts": float(rng.randint(90, 700)),
            }
        )
    return tuple(gpus)


def _build_attachments(rng: random.Random, *, site_code: str) -> tuple[ProviderAttachment, ...]:
    """
    A Cisco server's fabric attachments.

    Physical `adaptorExtEthIf` uplinks and the `adaptorHostEthIf` vNICs
    carved out of them, told apart by `interface_kind`.

    Args:
        rng (random.Random): The seeded generator.
        site_code (str): The site, which names the fabric interconnects.

    Returns:
        tuple[ProviderAttachment, ...]: The physical ports followed by
            their vNICs.
    """
    count = rng.choice(_ATTACHMENT_COUNTS)
    if count == 0:
        return ()

    oper_states = rng.choice(_OPER_STATE_PATTERNS[count])

    physical: list[ProviderAttachment] = []
    for i, oper_state in enumerate(oper_states):
        fabric = "A" if i % 2 == 0 else "B"
        fabric_name = f"FI-{fabric}-{site_code}-01"
        physical.append(
            ProviderAttachment(
                type="FABRIC_INTERCONNECT",
                provider=ManagerType.UCS_CENTRAL.value,
                fabric=fabric,
                fabric_name=fabric_name,
                fabric_id=fabric_name,
                fabric_model="UCS-FI-6454",
                fabric_serial=f"FI{rng.getrandbits(24):06x}",
                server_interface=f"eth{i}",
                server_port=f"1/{i + 1}",
                fabric_port=f"1/{i + 1}",
                admin_state="ENABLED",
                oper_state=oper_state,
                speed_mbps=rng.choice((10_000, 25_000, 40_000)),
                interface_kind="PHYSICAL",
            )
        )

    vnics = [
        replace(
            port,
            server_interface=f"vnic{i}-{n}",
            interface_kind="VNIC",
        )
        for i, port in enumerate(physical)
        for n in range(_VNICS_PER_PORT)
    ]
    return tuple(physical) + tuple(vnics)


def nic_slot_for(name: str) -> int | None:
    """
    Which PCIe slot a server's add-in NIC sits in, read from its name.

    Public because anything generating per-server network configuration
    needs the same lookup (docs/architecture.md, "The fake provider's shape").

    Args:
        name (str): The server's hostname.

    Returns:
        int | None: The slot number, or None for a server with onboard
            NICs only.
    """
    lowered = name.lower()
    for token, slot in _NIC_PROFILE_SLOTS:
        if token in lowered:
            return slot
    return None


def _nic_port_count(rng: random.Random, collector: ManagerType, *, slot: int | None) -> int:
    """
    How many interfaces one server has.

    Args:
        rng (random.Random): The seeded generator.
        collector (ManagerType): The collector that owns this server.
        slot (int | None): Its add-in NIC's slot, or None for onboard only.

    Returns:
        int: The port count.
    """
    if collector in _FQDD_COLLECTORS:
        return _ONBOARD_PORTS + (_SLOT_PORTS if slot is not None else 0)
    return rng.randint(2, 4)


_ONEVIEW_ADAPTER = "HPE Eth 10/25Gb 2p 640FLR-SFP28 Adptr"

# One OneView server in this many whose `/networkAdapters` read fails (a real iLO 5/6 does, rarely).
_ONEVIEW_LINKS_UNREAD_EVERY = 25


def _oneview_links_read(collector: ManagerType, macs: tuple[str, ...]) -> bool:
    """
    Whether a OneView server's `/networkAdapters` read succeeded; keyed off the MAC, not `rng`.

    Args:
        collector (ManagerType): The collector that owns this server.
        macs (tuple[str, ...]): The server's MACs.

    Returns:
        bool: False for about one OneView server in `_ONEVIEW_LINKS_UNREAD_EVERY`.
    """
    if collector is not ManagerType.ONEVIEW or not macs:
        return True
    return zlib.crc32(macs[-1].encode()) % _ONEVIEW_LINKS_UNREAD_EVERY != 0


def _link_states(macs: tuple[str, ...]) -> tuple[str, ...]:
    """
    Real UP/DOWN readings for one server's ports, faults included.

    Keyed off the MAC, not `rng`, and never UNKNOWN — ADR-0027's "Seeded
    data" says why both.

    Args:
        macs (tuple[str, ...]): The server's MACs, one per port.

    Returns:
        tuple[str, ...]: One link state per port, in order.
    """
    ports = len(macs)
    draw = zlib.crc32(macs[0].encode()) % 1000 if macs else 999
    if draw < _ALL_LINKS_DOWN_PER_MILLE:
        return ("DOWN",) * ports
    if draw < _ALL_LINKS_DOWN_PER_MILLE + _SINGLE_LINK_UP_PER_MILLE and ports >= 2:
        return ("UP",) + ("DOWN",) * (ports - 1)
    return ("UP",) * ports


def _nics_for(
    rng: random.Random, collector: ManagerType, macs: tuple[str, ...], *, slot: int | None
) -> tuple[ProviderNic, ...]:
    """
    Build the per-interface view for one server, in its collector's shape.

    UCS Central/Intersight name a vNIC `eth0`, Redfish an FQDD, OneView a
    port number (docs/architecture.md, "The fake provider's shape").

    Args:
        rng (random.Random): The seeded generator.
        collector (ManagerType): The collector that owns this server.
        macs (tuple[str, ...]): The server's MACs, one per interface.
        slot (int | None): Its add-in NIC's slot, or None for onboard only.

    Returns:
        tuple[ProviderNic, ...]: One entry per physical port.
    """
    if collector is ManagerType.INTERSIGHT:
        # No FQDD, no speed, UNKNOWN link state — ADR-0009's 99.75%
        # figure; unlike UCS_CENTRAL below, no better field is known yet.
        return tuple(
            ProviderNic(name=f"eth{i}", mac=mac, speed_mbps=None, link_state="UNKNOWN")
            for i, mac in enumerate(macs)
        )
    states = _link_states(macs)
    if collector is ManagerType.UCS_CENTRAL:
        # No FQDD, no speed, but a real link state via `operability` —
        # docs/cisco-collectors.md, "`operability` — a second vNIC signal
        # ADR-0009 did not check".
        return tuple(
            ProviderNic(name=f"eth{i}", mac=mac, speed_mbps=None, link_state=state)
            for i, (mac, state) in enumerate(zip(macs, states, strict=True))
        )
    if collector is ManagerType.ONEVIEW:
        # `<deviceName> port <N>` from portMap, no speed and no location — docs/hpe-collectors.md.
        for _ in macs:
            rng.choice((10_000, 25_000))  # old per-port speed draw, kept so the fleet stays put
        return tuple(
            ProviderNic(
                name=f"{_ONEVIEW_ADAPTER} port {port}",
                mac=mac,
                speed_mbps=None,
                link_state=state,
            )
            for port, (mac, state) in enumerate(zip(macs, states, strict=True), start=1)
        )
    # Onboard first, then the add-in card — the order a BMC enumerates them.
    nics: list[ProviderNic] = []
    for port, mac in enumerate(macs[:_ONBOARD_PORTS], start=1):
        nics.append(
            ProviderNic(
                name=f"NIC.Integrated.1-{port}-1",
                mac=mac,
                speed_mbps=rng.choice((10_000, 25_000)),
                link_state=states[port - 1],
                location=f"1/{port}/1",
            )
        )
    if slot is not None:
        for port, mac in enumerate(macs[_ONBOARD_PORTS:], start=1):
            nics.append(
                ProviderNic(
                    name=f"NIC.Slot.{slot}-{port}-1",
                    mac=mac,
                    speed_mbps=rng.choice((25_000, 100_000)),
                    link_state=states[_ONBOARD_PORTS + port - 1],
                    location=f"{slot}/{port}/1",
                )
            )
    return tuple(nics)


_UNREACHABLE_RATE = 0.04
_REDFISH_REASONS = (
    UnreachableReason.AUTH_REJECTED,
    UnreachableReason.NETWORK_UNREACHABLE,
    UnreachableReason.TLS_ERROR,
    UnreachableReason.TIMEOUT,
)
_REDFISH_REASON_WEIGHTS = (4, 3, 1, 2)
_OME_REASONS = (*_REDFISH_REASONS, UnreachableReason.NOT_AN_IDRAC)
_OME_REASON_WEIGHTS = (4, 3, 1, 2, 1)
_ONEVIEW_REASONS = (UnreachableReason.NETWORK_UNREACHABLE, UnreachableReason.TIMEOUT)
_UNREACHABLE_DETAILS = {
    UnreachableReason.AUTH_REJECTED: "login rejected for the BMC credential",
    UnreachableReason.NETWORK_UNREACHABLE: "the BMC did not answer on the network",
    UnreachableReason.TLS_ERROR: "TLS verification of the BMC certificate failed",
    UnreachableReason.TIMEOUT: "the BMC did not answer within its time budget",
    UnreachableReason.NOT_AN_IDRAC: "the address OME reports is not an iDRAC",
    UnreachableReason.COLLECTION_ERROR: "the server's record could not be processed",
}


def _bmc_reachability(
    seed: int, index: int, collector: ManagerType
) -> tuple[bool, UnreachableReason | None]:
    """
    Decide whether a fake BMC answered, with its own RNG so other fields keep their draws.

    Args:
        seed (int): The fleet seed.
        index (int): The server's index in the fleet.
        collector (ManagerType): The collector that found the server.

    Returns:
        tuple[bool, UnreachableReason | None]: `(reachable, reason)`; UCS and Intersight are
            always `(True, None)`.
    """
    if collector not in (
        ManagerType.REDFISH_STANDALONE,
        ManagerType.OPENMANAGE,
        ManagerType.ONEVIEW,
    ):
        return True, None
    rng = random.Random(f"bmc-reach/{seed}/{index}")  # noqa: S311 - deterministic fake data
    if rng.random() >= _UNREACHABLE_RATE:
        return True, None
    if collector is ManagerType.ONEVIEW:
        return False, rng.choice(_ONEVIEW_REASONS)
    if collector is ManagerType.OPENMANAGE:
        return False, rng.choices(_OME_REASONS, weights=_OME_REASON_WEIGHTS)[0]
    return False, rng.choices(_REDFISH_REASONS, weights=_REDFISH_REASON_WEIGHTS)[0]


def _controller(
    controller_id: str,
    kind: str,
    *,
    drives: int,
    volume: tuple[str, str] | None = None,
    volume_health: str = "HEALTHY",
    name: str | None = None,
) -> dict[str, object]:
    """
    One fake storage controller, shaped as `controllers_from_storage` emits it.

    Args:
        controller_id (str): The controller Id, e.g. `BOSS.SL.12-1`.
        kind (str): `RAID`, `BOSS`, `HBA`, `AHCI` or `NVME`.
        drives (int): Drives behind the controller.
        volume (tuple[str, str] | None): `(raid_type, volume_type)` of its one
            virtual disk, or None for a controller with none configured.
        volume_health (str): That virtual disk's health.
        name (str | None): The display name; defaults to the Id.

    Returns:
        dict[str, object]: The controller entry.
    """
    volumes: tuple[dict[str, object], ...] = ()
    if volume is not None:
        volumes = (
            {
                "id": f"Disk.Virtual.0:{controller_id}",
                "raid_type": volume[0],
                "volume_type": volume[1],
                "capacity_bytes": 480_000_000_000,
                "health": volume_health,
            },
        )
    return {
        "id": controller_id,
        "name": name or controller_id,
        "kind": kind,
        "drive_count": drives,
        "volumes": volumes,
    }


def _raid(state: str, method: str | None, bmc: str, reason: str | None) -> dict[str, object]:
    return {"state": state, "method": method, "bmc": bmc, "reason": reason}


def _dell_raid(
    roll: int,
) -> tuple[tuple[dict[str, object], ...], dict[str, object]]:
    """
    A Dell server's controllers and verdict, mixing every layout seen on iDRAC (ADR-0048).

    Args:
        roll (int): 0-99, the server's deterministic draw.

    Returns:
        tuple[tuple[dict[str, object], ...], dict[str, object]]: The controllers and the
            `raid_check` the Dell rule gives them (a mirror is PRESENT, anything else ABSENT).
    """
    mirror = ("RAID1", "Mirrored")
    base = (_controller("AHCI.Embedded.1-1", "AHCI", drives=0),)
    nvme = _controller("CPU.1", "NVME", drives=2)
    s2 = "AHCI.SL.6-1"
    if roll < 62:
        layout = (*base, nvme, _controller("BOSS.SL.12-1", "BOSS", drives=2, volume=mirror))
    elif roll < 72:
        layout = (*base, _controller("RAID.SL.3-1", "RAID", drives=4, volume=mirror))
    elif roll < 80:
        layout = (nvme, _controller(s2, "BOSS", drives=2, volume=mirror, name="BOSS-S2"))
    elif roll < 85:
        layout = (*base, nvme, _controller("BOSS.SL.12-1", "BOSS", drives=2))
    elif roll < 88:
        layout = (nvme, _controller(s2, "BOSS", drives=2, name="BOSS-S2"))
    elif roll < 91:
        layout = (nvme,)
    elif roll < 94:
        layout = (_controller("NonRAID.Slot.1-1", "HBA", drives=4),)
    else:
        raid5 = ("RAID5", "StripedWithParity")
        layout = (*base, _controller("RAID.SL.3-1", "RAID", drives=4, volume=raid5))
    if roll < 80:
        return layout, _raid("PRESENT", "redfish_storage", "iDRAC", None)
    return layout, _raid(
        "ABSENT", "redfish_storage", "iDRAC", "no RAID 1 virtual disk on any controller"
    )


def _standalone_raid(
    roll: int,
) -> tuple[tuple[dict[str, object], ...] | None, dict[str, object]]:
    """
    A standalone BMC's controllers and verdict: HPE trees it can read, BMCs that cannot say.

    Args:
        roll (int): 0-99, the server's deterministic draw.

    Returns:
        tuple[tuple[dict[str, object], ...] | None, dict[str, object]]: The controllers (None
            for a BMC with no storage schema) and the `raid_check`.
    """
    smart = "Smart Array P408i-p"
    if roll < 50:
        controller = _controller("0", "RAID", drives=12, volume=("RAID1", "Mirrored"), name=smart)
        return (controller,), _raid("PRESENT", "hpe_smartstorage", "iLO 5", None)
    if roll < 60:
        reason = "no RAID 1 logical drive on any array controller"
        return (_controller("0", "RAID", drives=12, name=smart),), _raid(
            "ABSENT", "hpe_smartstorage", "iLO 5", reason
        )
    if roll < 90:
        nvme = tuple(_controller(f"NVMe{i}", "OTHER", drives=1) for i in range(2))
        reason = "software RAID, or a controller the BMC cannot see, is invisible over Redfish"
        return nvme, _raid("UNKNOWN", None, "AMI MegaRAC", reason)
    return None, _raid("UNKNOWN", None, "Supermicro BMC", "the BMC has no storage schema")


def _ucs_raid(
    roll: int,
) -> tuple[tuple[dict[str, object], ...], dict[str, object]]:
    """
    A Cisco UCS server's controllers and verdict, as UCS Manager's virtual drives give them.

    Args:
        roll (int): 0-99, the server's deterministic draw.

    Returns:
        tuple[tuple[dict[str, object], ...], dict[str, object]]: About 80% a mirrored boot
            volume (PRESENT), 5% a mirror that lost a leg (PRESENT, volume WARNING, and
            `_with_missing_leg` adds the drive), 8% a RAID controller with none (ABSENT),
            7% no RAID controller at all (UNKNOWN).
    """
    if 80 <= roll < 85:
        degraded = _controller(
            "storage-SATA-3", "RAID", drives=2, volume=("RAID1", "mirror"), volume_health="WARNING"
        )
        return (degraded,), _raid("PRESENT", "ucs_virtual_drive", "UCS Manager", None)
    if roll < 85:
        mirror = _controller("storage-SATA-3", "RAID", drives=2, volume=("RAID1", "mirror"))
        return (mirror,), _raid("PRESENT", "ucs_virtual_drive", "UCS Manager", None)
    if roll < 93:
        reason = "no RAID 1 virtual drive on any RAID controller"
        return (_controller("storage-SATA-3", "RAID", drives=2),), _raid(
            "ABSENT", "ucs_virtual_drive", "UCS Manager", reason
        )
    reason = "no RAID-capable storage controller visible to UCS Manager"
    return (_controller("storage-PCH-1", "OTHER", drives=2),), _raid(
        "UNKNOWN", "ucs_virtual_drive", "UCS Manager", reason
    )


def _with_missing_leg(
    drives: tuple[dict[str, object], ...], controllers: tuple[dict[str, object], ...] | None
) -> tuple[dict[str, object], ...]:
    """
    Add the lost leg UCS lists as `missing` when a controller's virtual drive is degraded.

    Args:
        drives (tuple[dict[str, object], ...]): The server's drives.
        controllers (tuple[dict[str, object], ...] | None): Its controllers.

    Returns:
        tuple[dict[str, object], ...]: `drives`, plus a CRITICAL `missing` one
            when a volume is degraded.
    """
    for controller in controllers or ():
        volumes = controller.get("volumes")
        if isinstance(volumes, tuple) and any(v.get("health") == "WARNING" for v in volumes):
            return (
                *drives,
                {
                    "id": f"{controller['id']}/disk-2",
                    "model": None,
                    "serial": None,
                    "media_type": "UNKNOWN",
                    "capacity_bytes": None,
                    "health": "CRITICAL",
                    "health_detail": "missing",
                },
            )
    return drives


def _build_storage_controllers(
    seed: int, index: int, collector: ManagerType
) -> tuple[tuple[dict[str, object], ...] | None, dict[str, object] | None]:
    """
    A server's controllers and RAID verdict, with its own RNG so other fields keep their draws.

    About 20% of OpenManage servers and 10% of standalone ones have no RAID 1 on purpose (ADR-0048).

    Args:
        seed (int): The fleet seed.
        index (int): The server's index in the fleet.
        collector (ManagerType): The collector that found the server.

    Returns:
        tuple[tuple[dict[str, object], ...] | None, dict[str, object] | None]: Both None for a
            collector that does not read RAID.
    """
    roll = random.Random(f"raid/{seed}/{index}").randrange(100)  # noqa: S311 - fake data
    if collector is ManagerType.OPENMANAGE:
        return _dell_raid(roll)
    if collector is ManagerType.REDFISH_STANDALONE:
        return _standalone_raid(roll)
    if collector is ManagerType.UCS_CENTRAL:
        return _ucs_raid(roll)
    return None, None


# The last 4% of the fleet are KubeVirt VMs, drawn from their own RNG (see the doc).
_KUBEVIRT_PER_MILLE = 40
_KUBEVIRT_FACADE = "kubevirt-redfish.apps.example.internal"
_KUBEVIRT_MACHINES = ("pc-q35-rhel9.8.0", "pc-q35-rhel9.6.0", "q35")
# "" twice: a VM on the cluster default, or on `host-model`, which the collector stores as "".
_KUBEVIRT_CPU_MODELS = ("", "", "Icelake-Server-v2", "Cascadelake-Server-v5", "")
_KUBEVIRT_STOPPED_SHARE = 0.1
# Running VMs whose node is no server in the inventory, so the UI's "not in the inventory" has data.
_KUBEVIRT_UNKNOWN_HOST_SHARE = 0.05


def kubevirt_count(count: int) -> int:
    """
    How many of a `count`-server fleet are KubeVirt VMs.

    Args:
        count (int): The whole fleet's size.

    Returns:
        int: The size of the VM tail.
    """
    return count * _KUBEVIRT_PER_MILLE // 1000


def _kubevirt_vm(seed: int, index: int, site_code: str, hosts: Sequence[str]) -> ProviderServer:
    """
    One KubeVirt VM as the `KUBEVIRT` collector reports it (ADR-0058).

    Its own RNG, so the physical servers before it keep every draw.

    Args:
        seed (int): The fleet seed.
        index (int): The VM's position in the fleet.
        site_code (str): The site token its name carries.
        hosts (Sequence[str]): Physical server names at the same site, any of which may host it.

    Returns:
        ProviderServer: Always reachable; no BMC MAC, PSU, GPU, template or RAID verdict.
    """
    rng = random.Random(f"kubevirt/{seed}/{index}")  # noqa: S311 - deterministic fake data
    cluster = kubevirt_cluster_for(site_code)
    shape = rng.choice(("upi", "hosted_cluster"))
    name = (
        f"ocp4-{site_code}-vm-{rng.choice(_NAME_ROLES)}-{index % 100:02d}"
        if shape == "upi"
        else f"ocp4-hypershift-{site_code}-vm-{index % 100:02d}"
    )
    namespace = f"vms-{site_code}"
    path = f"/redfish/v1/Systems/{namespace}.{name}"
    running = rng.random() >= _KUBEVIRT_STOPPED_SHARE
    vcpus = rng.choice((1, 2, 4, 8))
    memory_bytes = rng.choice((2, 4, 8, 16, 32)) * 1024**3
    macs = tuple(
        "02:" + ":".join(f"{rng.randrange(256):02x}" for _ in range(5))
        for _ in range(rng.choice((1, 1, 2)))
    )
    disks: list[dict[str, object]] = [
        {
            "id": f"{path}/Storage/1/Drives/rootdisk",
            "model": None,
            "serial": None,
            "media_type": "UNKNOWN",
            "capacity_bytes": rng.choice((None, 30 * 1024**3, 120 * 1024**3)),
            "health": "HEALTHY",
            "health_detail": "OK",
        }
    ]
    if rng.random() < 0.5:
        disks.append({**disks[0], "id": f"{path}/Storage/1/Drives/data", "capacity_bytes": 1024**4})
    total = sum(d["capacity_bytes"] for d in disks if isinstance(d["capacity_bytes"], int))
    vm = ProviderServer(
        external_id=f"kubevirt://{_KUBEVIRT_FACADE}{path}",
        vendor="kubevirt",
        name=name,
        model=rng.choice(_KUBEVIRT_MACHINES),
        serial=_random_uuid(rng),
        system_uuid=_random_uuid(rng),
        nic_macs=macs,
        nics=tuple(
            ProviderNic(
                name="default" if i == 0 else f"nic-{i}",
                mac=mac,
                speed_mbps=None,
                link_state="UP" if running else "UNKNOWN",
                location="default" if i == 0 else f"nic-{i}",
            )
            for i, mac in enumerate(macs)
        ),
        bmc_address_raw=f"redfish://{_KUBEVIRT_FACADE}{path}",
        manager_id=manager_id_for(ManagerType.KUBEVIRT, kubevirt_cluster=cluster),
        profile_template_name="",
        profile_template_external_id="",
        cpu_sockets=1,
        cpu_cores=vcpus,
        cpu_threads=vcpus,
        cpu_model=rng.choice(_KUBEVIRT_CPU_MODELS) if running else "",
        memory_total_bytes=memory_bytes,
        memory_modules=(
            {
                "slot": "1",
                "size_bytes": memory_bytes,
                "type": "DRAM",
                "speed_mhz": None,
                "serial": None,
                "health": "HEALTHY",
            },
        ),
        storage_total_bytes=total,
        storage_drives=tuple(disks),
        storage_controllers=(
            {
                "id": "1",
                "name": "VM Disks",
                "kind": "OTHER",
                "drive_count": len(disks),
                "volumes": (),
            },
        ),
        psus=(),
        gpus=(),
    )
    # Drawn last, so every value above is what it was before hosts existed (ADR-0059).
    node = ""
    if running:
        if not hosts or rng.random() < _KUBEVIRT_UNKNOWN_HOST_SHARE:
            node = f"ocp4-{site_code}-gone-{index % 100:02d}"
        else:
            node = clean_hostname(rng.choice(hosts)) or ""
    return replace(vm, vm_host_cluster=cluster, vm_host_node=node)


def generate_servers(
    *, seed: int, count: int, sites: SiteCatalog | None = None, epoch: int = 0
) -> Iterator[ProviderServer]:
    """
    Yield `count` deterministic `ProviderServer` DTOs for the given `seed`.

    One `random.Random(seed)` drawn in a fixed order, so the same `(seed,
    count)` is identical every run (docs/architecture.md, "The fake provider's shape").

    Args:
        seed (int): The RNG seed.
        count (int): How many servers to generate.
        sites (SiteCatalog | None): The sites whose codes appear in the
            generated hostnames, or None for the shipped default.
        epoch (int): 0 is the base fleet; above 0 a few servers' health
            differs (`fake.epochs.apply_epoch`), identity never.

    Yields:
        ProviderServer: One fake server.
    """
    rng = random.Random(seed)  # noqa: S311 - deterministic fake data, never security-sensitive
    site_codes = (sites if sites is not None else _DEFAULT_SITES).codes
    physical = count - kubevirt_count(count)
    hosts: dict[str, list[str]] = {}

    for index in range(count):
        site_index = index % len(site_codes)
        site_code = site_codes[site_index]
        if index >= physical:
            # VMs are never epoch-flapped: the facade's Status is always OK.
            yield _kubevirt_vm(seed, index, site_code, hosts.get(site_code, ()))
            continue
        # Stepped by site cycle, not index, then jittered — see the doc above.
        vendor = _VENDORS[(index // len(site_codes)) % len(_VENDORS)]
        if rng.random() < 0.15:
            vendor = rng.choice(_VENDORS)

        # Drawn before `name`: one hostname shape embeds both.
        model = rng.choice(_MODELS[vendor])
        collector = collector_for(vendor, model)
        memory_gib = rng.choice((128, 256, 512, 1024))
        memory_total_bytes = memory_gib * 1024**3

        name = _build_name(rng, vendor, index, site_code, model, memory_gib, collector)
        if "hypershift" not in name.lower():
            hosts.setdefault(site_code, []).append(name)
        serial = f"{vendor[:3].upper()}{index:07d}"
        system_uuid = _random_uuid(rng)

        nic_slot = nic_slot_for(name)
        nic_count = _nic_port_count(rng, collector, slot=nic_slot)
        nic_macs = tuple(_random_mac(rng) for _ in range(nic_count))
        nics = _nics_for(rng, collector, nic_macs, slot=nic_slot)
        if not _oneview_links_read(collector, nic_macs):
            nics = tuple(replace(n, link_state="UNKNOWN", link_state_read=False) for n in nics)
        bmc_mac = _random_mac(rng)
        bmc_ip = _fake_ip(site_index, index)

        cpu_sockets = rng.choice((1, 2))
        cpu_cores = rng.choice((16, 24, 32, 48, 64))
        cpu_threads = cpu_cores * 2
        cpu_model = rng.choice(_CPU_MODELS[vendor])

        drive_count = rng.randint(2, 8)
        storage_drives, storage_total_bytes = _build_storage_drives(rng, drive_count)
        storage_controllers, raid_check = _build_storage_controllers(seed, index, collector)
        storage_drives = _with_missing_leg(storage_drives, storage_controllers)
        gpus = _build_gpus(rng, collector)
        psus = _build_psus(rng, collector, index=index)

        reachable, reason = _bmc_reachability(seed, index, collector)
        if not reachable and collector is not ManagerType.ONEVIEW:
            system_uuid = None
            nic_macs = None
            nics = ()
            bmc_mac = None
            cpu_sockets = cpu_cores = cpu_threads = cpu_model = None
            memory_total_bytes = None
            storage_drives = storage_total_bytes = storage_controllers = raid_check = None
            gpus = psus = None
        if not reachable and collector is ManagerType.REDFISH_STANDALONE:
            serial = None

        # A Gen9's iLO 4: hardware `None` (unread), never `()` or `0` — see the doc above.
        if collector is ManagerType.ONEVIEW and _is_ilo4(model):
            nic_macs = None
            nics = ()  # `nics` has no unread state — see the doc above
            storage_drives = None
            storage_total_bytes = None
            gpus = None
            psus = None

        # The set ADR-0030's `connectivity.fabric_paths_down` policies are scoped to.
        attachments = (
            _build_attachments(rng, site_code=site_code) if collector in _FABRIC_COLLECTORS else ()
        )
        template_name, template_external_id = _profile_template(rng, collector)
        profile_status, profile_status_name = _profile_run_status(collector, index)

        server = ProviderServer(
            external_id=_external_id(collector, index=index, site_index=site_index, bmc_ip=bmc_ip),
            vendor=vendor,
            name=name,
            model=model,
            serial=serial,
            system_uuid=system_uuid,
            reachable=reachable,
            unreachable_reason=reason,
            unreachable_detail=(
                _UNREACHABLE_DETAILS.get(reason)
                if reason is not None and collector is not ManagerType.ONEVIEW
                else None
            ),
            nic_macs=nic_macs,
            nics=nics,
            bmc_address_raw=(
                None
                if reason is UnreachableReason.NOT_AN_IDRAC
                else _bmc_address(collector, bmc_ip)
            ),
            bmc_mac=bmc_mac,
            manager_id=manager_id_for(collector),
            profile_dn=_profile_dn(collector, name=name, site_code=site_code),
            profile_template_name=template_name,
            profile_template_external_id=template_external_id,
            profile_last_run_status=profile_status,
            profile_last_run_status_name=profile_status_name,
            cpu_sockets=cpu_sockets,
            cpu_cores=cpu_cores,
            cpu_threads=cpu_threads,
            cpu_model=cpu_model,
            memory_total_bytes=memory_total_bytes,
            storage_total_bytes=storage_total_bytes,
            storage_drives=storage_drives,
            storage_controllers=storage_controllers,
            raid_check=raid_check,
            gpus=gpus,
            psus=psus,
            attachments=attachments,
            # No collector reports tags.
            tags=(),
        )
        yield apply_epoch(server, seed=seed, index=index, epoch=epoch)
