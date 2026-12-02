"""Pure rules of the weekly ACI leaf-port map (ADR-0073): MAC repair, leaf DN, port mode, merge.

The parsing and mapping rules here were learned on a real ~750-server fleet (provenance: ADR-0073).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from app.domain.models.aci import AciNic, AciNicStatus, ServerAci

NO_LINK = "No Link"
NOT_AVAILABLE = "Not Available"
IDRAC_FQDD = "iDRAC.Embedded.1-1"
UNREAD = ""
_HEX = re.compile(r"^[0-9a-f]{1,2}$")
_LEAF_POD = re.compile(r"-P(\d+)-", re.IGNORECASE)
_FIRST_NUMBER = re.compile(r"\d+")
_ACCESS = re.compile(r"access", re.IGNORECASE)
_ETH_PREFIX = re.compile(r"^(eth(ernet)?)", re.IGNORECASE)
INTERFACE_KEYS = ("speed", "gbic", "aep", "policy", "static_ports", "lldp", "cdp")
_MAX_TEXT = 500
_MAX_BINDINGS = 200


@dataclass(frozen=True, slots=True)
class SwitchConnection:
    """
    One NIC port: a `DellSwitchConnections` member, or an `EthernetInterface` (`server_mac`).

    Attributes:
        fqdd (str): The NIC port, e.g. `NIC.Integrated.1-1-1`.
        switch_mac (str): `SwitchConnectionID`: the switch port's MAC, or `No Link`.
        switch_port (str | None): `SwitchPortConnectionID`, e.g. `Eth1/36`.
        stale (bool): The link is down (`StaleData == "Stale"`, or `LinkStatus` not up).
        server_mac (str | None): The NIC's own MAC, on an iDRAC with no switch-connection data;
            `switch_mac` is then unused and the fabric is asked where it learned this MAC.
            `""` is such a NIC whose MAC could not be read.
    """

    fqdd: str
    switch_mac: str
    switch_port: str | None
    stale: bool
    server_mac: str | None = None

    @property
    def lookup_mac(self) -> str | None:
        """
        The MAC to ask the fabric about.

        Returns:
            str | None: The server's or the switch port's MAC; None when there is none to ask.
        """
        if self.server_mac is not None:
            return self.server_mac or None
        return None if self.switch_mac in (NO_LINK, UNREAD) else self.switch_mac


class LookupKind(StrEnum):
    """How one MAC lookup ended."""

    RESOLVED = "resolved"
    MISS = "miss"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class LeafPort:
    """
    A MAC lookup's answer.

    Attributes:
        kind (LookupKind): Resolved, a definite miss, or skipped (429, timeout, odd answer).
        leaf (str | None): The leaf name when resolved.
        port (str | None): The leaf port when resolved, `1/36` or `1/5/4`.
        vpc (str | None): The VPC policy name, when the fabric learned the MAC on a VPC and so
            names no port.
        detail (str | None): The fabric's error text, or why the lookup was skipped.
        rate_limited (bool): Skipped because BCS answered 429, so waiting can get an answer.
    """

    kind: LookupKind
    leaf: str | None = None
    port: str | None = None
    detail: str | None = None
    rate_limited: bool = False
    vpc: str | None = None


class InterfaceKind(StrEnum):
    """How one `interface_info` call ended."""

    OK = "ok"
    ERROR = "error"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class InterfaceInfo:
    """
    An `interface_info` answer.

    Attributes:
        kind (InterfaceKind): Data, a fabric error for this port, or a transport failure.
        data (dict[str, Any]): The enrichment when `OK`.
        detail (str | None): The error text otherwise.
    """

    kind: InterfaceKind
    data: dict[str, Any]
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SwitchReading:
    """
    One iDRAC's answer.

    Attributes:
        connections (list[SwitchConnection] | None): One entry per NIC port; None on failure.
        error (str | None): Why the read failed (unreachable, login, 404, malformed body).
    """

    connections: list[SwitchConnection] | None
    error: str | None = None


def parse_switch_connections(payload: Mapping[str, Any]) -> SwitchReading:
    """
    Read a `DellSwitchConnections` response into one entry per NIC port (rules: ADR-0073).

    No `Members` list is a failed read, never "no NIC"; a member with no switch MAC is `UNREAD`.

    Args:
        payload (Mapping[str, Any]): The JSON body.

    Returns:
        SwitchReading: The connections (`No Link` ones included), or why the body is unusable.
    """
    members = payload.get("Members")
    if not isinstance(members, list):
        return SwitchReading(None, "the DellSwitchConnections body has no Members list")
    result: list[SwitchConnection] = []
    for member in members:
        if not isinstance(member, Mapping):
            continue
        fqdd = str(member.get("FQDD") or "").strip()
        if not fqdd:
            continue
        mac = member.get("SwitchConnectionID")
        port = str(member.get("SwitchPortConnectionID") or "").strip() or None
        result.append(
            SwitchConnection(
                fqdd=fqdd,
                switch_mac=mac.strip() if isinstance(mac, str) and mac.strip() else UNREAD,
                switch_port=port,
                stale=str(member.get("StaleData") or "").strip().lower() == "stale",
            )
        )
    return SwitchReading(sorted(result, key=lambda c: c.fqdd))


def has_nic_switch_data(reading: SwitchReading) -> bool:
    """
    Whether a switch-connection view names the switch port of at least one server NIC.

    Newer iDRACs answer with every member `No Link` / `Not Available`, connected ones included.

    Args:
        reading (SwitchReading): A parsed `DellSwitchConnections`.

    Returns:
        bool: False when the view is unpopulated.
    """
    return any(
        c.fqdd.upper().startswith("NIC.") and c.switch_mac not in (NO_LINK, NOT_AVAILABLE, UNREAD)
        for c in reading.connections or []
    )


def own_nic(member: Mapping[str, Any], fqdd: str) -> SwitchConnection:
    """
    One Redfish `EthernetInterface` as a NIC to ask the fabric about.

    Args:
        member (Mapping[str, Any]): The resource.
        fqdd (str): The name to store it under.

    Returns:
        SwitchConnection: `server_mac` is "" with no usable MAC; `stale` unless the link is up.
    """
    raw = member.get("MACAddress") or member.get("PermanentMACAddress")
    mac = normalize_mac(raw) if isinstance(raw, str) else ""
    if len(mac.split(":")) != 6 or not all(_HEX.match(group) for group in mac.split(":")):
        mac = ""
    up = str(member.get("LinkStatus") or "").strip().lower() == "linkup"
    return SwitchConnection(
        fqdd=fqdd, switch_mac=UNREAD, switch_port=None, stale=not up, server_mac=mac
    )


def normalize_mac(raw: str) -> str:
    """
    Lowercase a MAC and write it with colons, keeping a corrupted shape as it is.

    Args:
        raw (str): Any separator style (`:`, `-`, `.`); a trailing separator is kept.

    Returns:
        str: e.g. `8c:44:a5:c1:af:50`, or `38:aa:09:dc:1b:` for a MAC that lost its last byte.
    """
    text = raw.strip().lower()
    if "." in text and ":" not in text and "-" not in text and len(text.replace(".", "")) == 12:
        flat = text.replace(".", "")
        return ":".join(flat[i : i + 2] for i in range(0, 12, 2))
    return re.sub(r"[-.]", ":", text)


def mac_candidates(raw: str, fixups: Mapping[str, str]) -> list[str]:
    """
    The MACs to try for one iDRAC reading, in order.

    A hand-verified fixup wins outright. Some iDRACs drop the last group's trailing zero
    (`…:38:80` reported as `…:38:8`): that tries `0` appended first, then the reading, never `08`.

    Args:
        raw (str): `SwitchConnectionID`.
        fixups (Mapping[str, str]): Corrupted MAC -> true MAC, both normalized.

    Returns:
        list[str]: Candidates; empty when the reading is not a usable MAC.
    """
    mac = normalize_mac(raw)
    if mac in fixups:
        return [fixups[mac]]
    groups = mac.split(":")
    if len(groups) != 6 or not all(_HEX.match(group) for group in groups):
        return []
    if any(len(group) == 1 for group in groups[:-1]):
        return []
    if len(groups[-1]) == 1:
        return [f"{mac}0", mac]
    return [mac]


def mac_is_due(key: str, resolved_at: str, now: datetime, max_age: timedelta) -> bool:
    """
    Whether a cached MAC resolution should be looked up again (ADR-0073).

    Each key expires at its own point in the last quarter of `max_age`, so entries resolved
    together are not all re-verified in one run against the rate limit.

    Args:
        key (str): `<fabric>|<mac>`.
        resolved_at (str): When it was last resolved, ISO 8601; unreadable counts as due.
        now (datetime): The current time.
        max_age (timedelta): The longest an entry is trusted.

    Returns:
        bool: True when it is old enough to verify.
    """
    try:
        age = now - datetime.fromisoformat(resolved_at)
    except (ValueError, TypeError):
        return True
    fraction = int.from_bytes(hashlib.sha256(key.encode()).digest()[:2]) / 0xFFFF
    return age >= max_age * (0.75 + 0.25 * fraction)


def leaf_dn(leaf: str) -> str | None:
    """
    The ACI DN `interface_info` needs, built from a leaf's name.

    The pod is the `-P<N>-` segment when there is one, else 1 (a wrong pod returns junk, not an
    error); the node is the first number in the name.

    Args:
        leaf (str): e.g. `Leaf-618-F1-P2-R1-U08` or `FabricB-Leaf-205`.

    Returns:
        str | None: `topology/pod-<N>/node-<id>`, or None for a name with no number.
    """
    node = _FIRST_NUMBER.search(leaf)
    if node is None:
        return None
    pod = _LEAF_POD.search(leaf)
    return f"topology/pod-{pod.group(1) if pod else 1}/node-{node.group(0)}"


def interface_arg(port: str) -> str:
    """
    The `interface` argument for a leaf port: the port whole, less a literal `eth` prefix.

    The module is part of the ACI DN (`phys-[eth1/5]`); sending only `5` queries a port that
    does not exist, which BCS answers with `Server error: 'ethpmPhysIf'`.

    Args:
        port (str): `1/36`, `eth1/36`, a breakout `1/5/4` or a FEX `112/1/39`.

    Returns:
        str: `1/36`, `1/5/4`, `112/1/39`.
    """
    return _ETH_PREFIX.sub("", port.strip())


def port_mode(aep: str | None) -> str | None:
    """
    The port's mode, derived from its AEP's name.

    Args:
        aep (str | None): The AEP, or the fabric's `no aep on this interface` sentence.

    Returns:
        str | None: `access` for an AEP matching /access/i, `trunk` for any other, None for none.
    """
    if not aep or aep.strip().lower().startswith("no aep"):
        return None
    return "access" if _ACCESS.search(aep) else "trunk"


def is_interface_data(payload: object) -> bool:
    """
    Whether an `interface_info` body is real enrichment, safe to cache.

    An auth failure once came back as an empty-but-no-error body and poisoned a cache.

    Args:
        payload (object): The decoded JSON body.

    Returns:
        bool: True for a dict carrying at least one enrichment key and no error/message.
    """
    if not isinstance(payload, dict):
        return False
    if "error" in payload or "message" in payload:
        return False
    return any(payload.get(key) not in (None, "", []) for key in INTERFACE_KEYS)


def _text(value: object) -> str | None:
    """
    A fabric field as stored: its own words, None when absent.

    Args:
        value (object): The raw field.

    Returns:
        str | None: The string, or None.
    """
    if value is None:
        return None
    text = str(value)[:_MAX_TEXT]
    return text if text.strip() else None


def _bindings(value: object) -> list[str]:
    """
    `static_ports` as a list of strings.

    Args:
        value (object): A list, a single sentence, or nothing.

    Returns:
        list[str]: The bindings, sorted so a reordered answer is not a change.
    """
    if isinstance(value, list):
        items = [str(item)[:_MAX_TEXT] for item in value if str(item).strip()]
        return sorted(items)[:_MAX_BINDINGS]
    text = _text(value)
    return [text] if text else []


def _with_interface(nic: AciNic, info: InterfaceInfo) -> AciNic:
    """
    Fill a resolved NIC's port details from `interface_info`.

    Args:
        nic (AciNic): The NIC with leaf/port set.
        info (InterfaceInfo): An `OK` answer.

    Returns:
        AciNic: The NIC with speed, optic, AEP, mode, policy, bindings, LLDP and CDP.
    """
    data = info.data
    aep = _text(data.get("aep"))
    return nic.model_copy(
        update={
            "speed": _text(data.get("speed")),
            "gbic": _text(data.get("gbic")),
            "aep": aep,
            "mode": port_mode(aep),
            "vpc_policy": _text(data.get("policy")),
            "static_bindings": _bindings(data.get("static_ports")),
            "lldp": _text(data.get("lldp")),
            "cdp": _text(data.get("cdp")),
        }
    )


_DETAIL_FIELDS = ("speed", "gbic", "aep", "mode", "vpc_policy", "static_bindings", "lldp", "cdp")


def build_nic(
    conn: SwitchConnection,
    lookup: LeafPort | None,
    info: InterfaceInfo | None,
    previous: AciNic | None,
) -> AciNic:
    """
    One NIC's entry from this run's readings, keeping last-known data where a read failed.

    A skipped lookup or a failed `interface_info` is not "uncabled": the previous leaf, port and
    details stay (ADR-0073). A link-down NIC keeps its last-known switch information.

    Args:
        conn (SwitchConnection): The iDRAC's reading.
        lookup (LeafPort | None): The MAC lookup; None when it was not attempted (no MAC).
        info (InterfaceInfo | None): `interface_info` for the resolved port, if fetched.
        previous (AciNic | None): The stored entry for this FQDD.

    Returns:
        AciNic: The entry to store.
    """
    if conn.server_mac is not None:
        return _build_own_mac_nic(conn, lookup, info, previous)
    base = AciNic(
        nic_fqdd=conn.fqdd,
        switch_port_mac=normalize_mac(conn.switch_mac),
        switch_port_label=conn.switch_port,
        stale=conn.stale,
    )
    if conn.switch_mac == UNREAD:
        if previous is not None:
            return previous
        return base.model_copy(
            update={
                "switch_port_mac": None,
                "status": AciNicStatus.UNRESOLVED,
                "error": "the iDRAC did not report this port's switch MAC",
            }
        )
    # An entry only ever read by the server's own MAC has no switch MAC to compare.
    same_mac = previous is not None and (
        previous.switch_port_mac == base.switch_port_mac
        or (previous.switch_port_mac is None and previous.server_mac is not None)
    )
    if lookup is None or lookup.kind is LookupKind.SKIPPED:
        if same_mac and previous is not None:
            status = AciNicStatus.LINK_DOWN if conn.stale else previous.status
            if status is AciNicStatus.LINK_DOWN and not conn.stale:
                status = AciNicStatus.OK if previous.leaf else AciNicStatus.UNRESOLVED
            return previous.model_copy(
                update={
                    "switch_port_mac": base.switch_port_mac,
                    "switch_port_label": conn.switch_port,
                    "stale": conn.stale,
                    "status": status,
                }
            )
        status = AciNicStatus.LINK_DOWN if conn.stale else AciNicStatus.UNRESOLVED
        detail = None if conn.stale or lookup is None else lookup.detail
        return base.model_copy(update={"status": status, "error": detail})
    if lookup.kind is LookupKind.MISS:
        if conn.stale and same_mac and previous is not None:
            return previous.model_copy(
                update={
                    "switch_port_mac": base.switch_port_mac,
                    "stale": True,
                    "status": AciNicStatus.LINK_DOWN,
                }
            )
        status = AciNicStatus.LINK_DOWN if conn.stale else AciNicStatus.UNRESOLVED
        return base.model_copy(update={"status": status, "error": lookup.detail})
    return _resolved_nic(base, conn, lookup, info, previous)


def _resolved_nic(
    base: AciNic,
    conn: SwitchConnection,
    lookup: LeafPort,
    info: InterfaceInfo | None,
    previous: AciNic | None,
) -> AciNic:
    """
    The entry for a NIC whose leaf port is known, with its details or the last-known ones.

    Args:
        base (AciNic): The NIC without switch information.
        conn (SwitchConnection): The iDRAC's reading.
        lookup (LeafPort): A resolved lookup naming a port.
        info (InterfaceInfo | None): `interface_info` for that port, if fetched.
        previous (AciNic | None): The stored entry for this FQDD.

    Returns:
        AciNic: The entry to store.
    """
    resolved = base.model_copy(
        update={
            "leaf": lookup.leaf,
            "leaf_dn": leaf_dn(lookup.leaf or ""),
            "port": lookup.port,
            "status": AciNicStatus.LINK_DOWN if conn.stale else AciNicStatus.OK,
        }
    )
    if info is not None and info.kind is InterfaceKind.OK:
        return _with_interface(resolved, info)
    same_port = (
        previous is not None and previous.leaf == resolved.leaf and previous.port == resolved.port
    )
    if info is not None and info.kind is InterfaceKind.FAILED and same_port and previous:
        return resolved.model_copy(
            update={field: getattr(previous, field) for field in _DETAIL_FIELDS}
        )
    if conn.stale:
        return resolved
    return resolved.model_copy(
        update={
            "status": AciNicStatus.INTERFACE_ERROR,
            "error": info.detail if info is not None else "interface details were not read",
        }
    )


def _kept_up_nic(base: AciNic, known: AciNic | None, detail: str | None) -> AciNic:
    """
    A linked NIC whose lookup was skipped: the last-known answer, no longer marked link-down.

    Args:
        base (AciNic): The NIC without switch information.
        known (AciNic | None): The stored entry for this port.
        detail (str | None): Why the lookup was skipped.

    Returns:
        AciNic: The entry to store.
    """
    if known is not None and known.status is AciNicStatus.MAC_NOT_LEARNED:
        return known
    if known is None or not known.leaf:
        return base.model_copy(update={"status": AciNicStatus.UNRESOLVED, "error": detail})
    if known.status is not AciNicStatus.LINK_DOWN:
        return known
    vpc = known.port is None and known.vpc_policy
    status = AciNicStatus.VPC_DUAL_HOMED if vpc else AciNicStatus.OK
    return known.model_copy(update={"stale": False, "status": status})


def _build_own_mac_nic(
    conn: SwitchConnection,
    lookup: LeafPort | None,
    info: InterfaceInfo | None,
    previous: AciNic | None,
) -> AciNic:
    """
    A NIC found by the server's own MAC: the fabric knows it only while the server sends.

    An entry the switch view wrote for the same port is kept as last-known data too. A carried entry
    keeps both MACs, so a replaced card is noticed by whichever reading comes next.

    Args:
        conn (SwitchConnection): The iDRAC's reading, `server_mac` set.
        lookup (LeafPort | None): The `/mac_location` answer; None when it was not asked.
        info (InterfaceInfo | None): `interface_info`, when the answer named a port.
        previous (AciNic | None): The stored entry for this FQDD.

    Returns:
        AciNic: The entry to store.
    """
    if conn.server_mac == "":
        if previous is None:
            error = "the iDRAC did not report this NIC's MAC"
            return AciNic(nic_fqdd=conn.fqdd, status=AciNicStatus.UNRESOLVED, error=error)
        if conn.stale:
            return previous.model_copy(update={"stale": True, "status": AciNicStatus.LINK_DOWN})
        if previous.status is not AciNicStatus.LINK_DOWN:
            return previous
        return _kept_up_nic(AciNic(nic_fqdd=conn.fqdd), previous, None)
    base = AciNic(nic_fqdd=conn.fqdd, server_mac=conn.server_mac, stale=conn.stale)
    known = None
    if previous is not None and previous.server_mac in (None, conn.server_mac):
        known = previous.model_copy(update={"server_mac": conn.server_mac})
    down = {"stale": True, "status": AciNicStatus.LINK_DOWN}
    if lookup is None or lookup.kind is LookupKind.SKIPPED:
        if conn.stale:
            return (known or base).model_copy(update=down)
        return _kept_up_nic(base, known, lookup.detail if lookup else None)
    if lookup.kind is LookupKind.MISS:
        silent = down if conn.stale else {"status": AciNicStatus.MAC_NOT_LEARNED, "error": None}
        if known is not None and known.leaf:
            return known.model_copy(update={**silent, "stale": True})
        return base.model_copy(update=silent)
    if lookup.vpc is not None:
        status = AciNicStatus.LINK_DOWN if conn.stale else AciNicStatus.VPC_DUAL_HOMED
        return base.model_copy(
            update={
                "leaf": lookup.leaf,
                "leaf_dn": leaf_dn(lookup.leaf or ""),
                "vpc_policy": lookup.vpc,
                "status": status,
            }
        )
    return _resolved_nic(base, conn, lookup, info, known)


def content_view(aci: ServerAci | None) -> dict[str, Any] | None:
    """
    What decides "changed": everything but `observed_at`.

    Args:
        aci (ServerAci | None): A stored or built section.

    Returns:
        dict[str, Any] | None: Its JSON form without the timestamp.
    """
    if aci is None:
        return None
    view = aci.model_dump(mode="json")
    view.pop("observed_at", None)
    return view


def change_summary(before: ServerAci | None, after: ServerAci) -> dict[str, Any]:
    """
    The `ACI_CHANGED` audit event's data.

    Args:
        before (ServerAci | None): The stored section; None on a first scan.
        after (ServerAci): The section written.

    Returns:
        dict[str, Any]: fabric, first_scan, NIC counts, sorted leaves and up to 20 changed FQDDs.
    """
    old = {nic.nic_fqdd: nic for nic in before.nics} if before else {}
    new = {nic.nic_fqdd: nic for nic in after.nics}
    changed = sorted(fqdd for fqdd in old.keys() | new.keys() if old.get(fqdd) != new.get(fqdd))
    return {
        "fabric": after.fabric,
        "first_scan": before is None,
        "nics_before": len(old),
        "nics_after": len(new),
        "leaves_before": sorted({nic.leaf for nic in old.values() if nic.leaf}),
        "leaves_after": sorted({nic.leaf for nic in new.values() if nic.leaf}),
        "changed_nics": changed[:20],
    }


def parse_site_fabric_map(raw: str) -> dict[str, str]:
    """
    `INVENTORY_ACI_SITE_FABRIC_MAP`: `site=Fabric,site2=Fabric2`.

    Args:
        raw (str): The setting.

    Returns:
        dict[str, str]: Lowercased site code -> fabric name.

    Raises:
        ValueError: On an entry without `=` or with an empty side.
    """
    result: dict[str, str] = {}
    for entry in raw.split(","):
        if not entry.strip():
            continue
        site, sep, fabric = entry.partition("=")
        if not sep or not site.strip() or not fabric.strip():
            raise ValueError(
                f"INVENTORY_ACI_SITE_FABRIC_MAP entry {entry.strip()!r} is not site=Fabric"
            )
        result[site.strip().lower()] = fabric.strip()
    return result


def is_excluded(name: str, patterns: list[str]) -> bool:
    """
    Whether `INVENTORY_ACI_EXCLUDE_SERVERS` names this server (exact or substring, any case).

    Args:
        name (str): The server's name.
        patterns (list[str]): The configured entries, lowercased.

    Returns:
        bool: True to leave the server out of the run and its stored `aci` untouched.
    """
    lowered = name.lower()
    return any(pattern and pattern in lowered for pattern in patterns)
