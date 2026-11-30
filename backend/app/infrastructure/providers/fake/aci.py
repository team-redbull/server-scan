"""Fake ACI leaf-port maps for seeded Dell servers, assigned after ingest like `fake.openshift`.

Deterministic per server (a `Random` seeded on its id). Most NICs resolve `ok`; a few are
`link_down`, `unresolved` or `interface_error`, a few servers were never scanned (None) and a few
were scanned with no NIC up, so every state the UI draws has data.
"""

from __future__ import annotations

import random

from app.domain.enums import LinkState, Vendor
from app.domain.models.aci import AciNic, AciNicStatus, ServerAci
from app.domain.models.server import Server

_NEVER_SCANNED_SHARE = 0.05
_NO_NIC_UP_SHARE = 0.02
_STATIC_BINDINGS = (
    "TenantA|App_Q|Q-PXE vlan-160 trunk",
    "TenantA|App_Q|Q-MGMT vlan-210 trunk",
    "TenantB|Prod|OCP-Workers vlan-1200 trunk",
)


def _fabric_for(site_id: str) -> str:
    """
    The fake fabric a site lives on.

    Args:
        site_id (str): The server's site.

    Returns:
        str: `Fabric-<SITE>`.
    """
    return f"Fabric-{site_id.upper()}"


def _mac(rng: random.Random) -> str:
    """
    A random switch backplane MAC.

    Args:
        rng (random.Random): The server's generator.

    Returns:
        str: A colon-separated lowercase MAC.
    """
    return ":".join(f"{rng.randrange(256):02x}" for _ in range(6))


def _nic(
    fqdd: str,
    index: int,
    rng: random.Random,
    *,
    fabric: str,
    pair: tuple[int, int, int, int],
) -> AciNic:
    """
    One NIC's fake leaf-port reading.

    Args:
        fqdd (str): The NIC's FQDD.
        index (int): Its position, so a server's NICs spread over a leaf pair.
        rng (random.Random): The server's generator.
        fabric (str): The server's fabric.
        pair (tuple[int, int, int, int]): The server's vPC leaf pair: pod, first node, rack, unit.

    Returns:
        AciNic: The reading, mostly `ok`.
    """
    pod, first, rack, unit = pair
    node = first + index % 2
    breakout = rng.random() < 0.1
    port = (
        f"1/{rng.randrange(1, 9)}/{rng.randrange(1, 5)}"
        if breakout
        else f"1/{rng.randrange(1, 49)}"
    )
    access = rng.random() < 0.15
    aep = f"AEP_{fabric}_Access" if access else f"AEP_{fabric}"
    roll = rng.random()
    status = (
        AciNicStatus.LINK_DOWN
        if roll < 0.04
        else AciNicStatus.UNRESOLVED
        if roll < 0.06
        else AciNicStatus.INTERFACE_ERROR
        if roll < 0.08
        else AciNicStatus.OK
    )
    nic = AciNic(
        nic_fqdd=fqdd,
        switch_port_mac=_mac(rng),
        switch_port_label=f"Eth{port}",
        stale=status is AciNicStatus.LINK_DOWN,
        status=status,
    )
    if status is AciNicStatus.UNRESOLVED:
        nic.error = "backplane mac not found in the fabric"
        return nic
    nic.leaf = f"Leaf-{node}-F1-P{pod}-R{rack}-U{unit:02d}"
    nic.leaf_dn = f"topology/pod-{pod}/node-{node}"
    nic.port = port
    if status is AciNicStatus.INTERFACE_ERROR:
        nic.error = "might not be ethernet or might be breakout port"
        return nic
    nic.speed = "100G" if breakout else "25G"
    nic.gbic = "there's no sfp on this interface" if breakout else "SFP-H25GB-AOC2M"
    nic.aep = aep
    nic.mode = "access" if access else "trunk"
    nic.vpc_policy = f"VPC_To_RackServers_R{rack}_U{unit:02d}_{rng.randrange(1, 49):02d}"
    nic.static_bindings = (
        [rng.choice(_STATIC_BINDINGS)]
        if rng.random() < 0.6
        else ["no static ports for this interface"]
    )
    nic.lldp = (
        f"Broadcom Adv. Quad 25Gb Ethernet fw_version:FW_231.0.154.0 {_mac(rng)}"
        if rng.random() < 0.7
        else "no lldp is detected on the other side"
    )
    nic.cdp = "no cdp is detected on the other side"
    return nic


def aci_for(server: Server) -> ServerAci | None:
    """
    What the weekly ACI job would have written for one server.

    Args:
        server (Server): The stored server.

    Returns:
        ServerAci | None: None for a non-Dell server, one with no site (the job skips it) or one
            never scanned.
    """
    if server.identity.vendor is not Vendor.DELL or not server.site_id:
        return None
    rng = random.Random(f"aci:{server.id}")  # noqa: S311 - deterministic fake data
    if rng.random() < _NEVER_SCANNED_SHARE:
        return None
    fabric = _fabric_for(server.site_id)
    observed_at = server.updated_at.isoformat().replace("+00:00", "Z")
    if rng.random() < _NO_NIC_UP_SHARE:
        return ServerAci(observed_at=observed_at, fabric=fabric, nics=[])
    up = [
        iface.name
        for iface in server.network.interfaces
        if iface.name.startswith("NIC.") and iface.link_state is not LinkState.DOWN
    ]
    pair = (
        2 if rng.random() < 0.2 else 1,
        101 + 2 * rng.randrange(20),
        rng.randrange(1, 6),
        rng.randrange(1, 20),
    )
    return ServerAci(
        observed_at=observed_at,
        fabric=fabric,
        nics=[_nic(fqdd, index, rng, fabric=fabric, pair=pair) for index, fqdd in enumerate(up)],
    )
