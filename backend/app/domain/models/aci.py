"""Which ACI leaf port each Dell NIC is cabled to, written by the weekly ACI job only."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class AciNicStatus(StrEnum):
    """How this run's reading of one NIC's leaf port went."""

    OK = "ok"
    LINK_DOWN = "link_down"
    UNRESOLVED = "unresolved"
    INTERFACE_ERROR = "interface_error"
    VPC_DUAL_HOMED = "vpc_dual_homed"
    MAC_NOT_LEARNED = "mac_not_learned"


class AciNic(BaseModel):
    """
    One NIC's switch-side connection, as the iDRAC and the ACI fabric report it.

    Text fields hold the fabric's own words, sentences such as `no aep on this interface` included.

    Attributes:
        nic_fqdd (str): The Dell NIC port, e.g. `NIC.Integrated.1-1-1`.
        switch_port_mac (str | None): The MAC of the switch port the NIC is plugged into.
        switch_port_label (str | None): The switch port as the iDRAC names it, e.g. `Eth1/36`.
        server_mac (str | None): The server NIC's own MAC, set only when the iDRAC cannot name
            the switch port and the fabric was asked where it learned this MAC.
        leaf (str | None): The leaf switch's name.
        leaf_dn (str | None): The leaf's ACI DN, `topology/pod-<N>/node-<id>`.
        port (str | None): The leaf port, `1/36` or a breakout `1/5/4`.
        speed (str | None): The port speed, e.g. `25G`.
        gbic (str | None): The optic in the port.
        aep (str | None): The attachable entity profile.
        mode (str | None): `trunk`, `access`, or None when the port has no AEP.
        vpc_policy (str | None): The VPC / port-channel policy, stored raw.
        static_bindings (list[str]): `tenant|app|EPG vlan-<id> <mode>` entries.
        lldp (str | None): What LLDP sees on the other side.
        cdp (str | None): What CDP sees on the other side.
        stale (bool): The details are last-known: link down, or the fabric no longer sees the MAC.
        status (AciNicStatus): How this NIC's reading went this run.
        error (str | None): The fabric's own error text, for `unresolved` and `interface_error`.
    """

    nic_fqdd: str
    switch_port_mac: str | None = None
    switch_port_label: str | None = None
    server_mac: str | None = None
    leaf: str | None = None
    leaf_dn: str | None = None
    port: str | None = None
    speed: str | None = None
    gbic: str | None = None
    aep: str | None = None
    mode: str | None = None
    vpc_policy: str | None = None
    static_bindings: list[str] = Field(default_factory=list)
    lldp: str | None = None
    cdp: str | None = None
    stale: bool = False
    status: AciNicStatus = AciNicStatus.OK
    error: str | None = None

    @field_validator("status", mode="before")
    @classmethod
    def _unknown_status_is_unresolved(cls, value: object) -> object:
        """
        Decode a status a newer release added as `unresolved`, so a rollback still reads.

        Args:
            value (object): The stored status.

        Returns:
            object: `value`, or `unresolved` for a string this release does not know.
        """
        known = {status.value for status in AciNicStatus}
        if isinstance(value, str) and value not in known:
            return AciNicStatus.UNRESOLVED.value
        return value


class ServerAci(BaseModel):
    """
    A Dell server's ACI leaf-port map; absent on the server means never scanned.

    Attributes:
        observed_at (str): When the job last found this content changed, ISO 8601.
        fabric (str | None): The ACI fabric the server's site lives on.
        nics (list[AciNic]): One entry per NIC with a link; empty means scanned, none up.
    """

    observed_at: str
    fabric: str | None = None
    nics: list[AciNic] = Field(default_factory=list)
