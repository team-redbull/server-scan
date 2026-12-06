"""The `servers` collection: one document per physical machine.

`Identity` fields are ordered by correlation strength (see
`app.domain.services.identity`, slice 2) even though the correlation
*algorithm* isn't implemented yet — declaring the field shape now means
identity correlation lands without a schema migration.

`name_normalized`/`serial_normalized`/`model_normalized`/`search_tokens`
are always present with safe defaults (`""` / `[]`), never null: this is
what makes them safe to sort/index on without special-casing missing
values (see `app.domain.services.search`).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.domain.enums import UnreachableReason, Vendor
from app.domain.models.aci import ServerAci
from app.domain.models.classification import Classification
from app.domain.models.connectivity import Connectivity
from app.domain.models.hardware import Hardware
from app.domain.models.health import Health
from app.domain.models.maintenance import Maintenance
from app.domain.models.network import NetworkInfo
from app.domain.models.openshift import OpenShiftLifecycle
from app.domain.models.reservation import Reservation
from app.domain.models.warranty import Warranty


class Identity(BaseModel):
    """The identity fields a server is correlated on across collector runs."""

    vendor: Vendor
    serial: str | None = None
    serial_normalized: str = ""
    system_uuid: str | None = None
    nic_macs: list[str] = Field(default_factory=list)
    external_ids: dict[str, str] = Field(default_factory=dict)  # manager_id -> external id


class VmHost(BaseModel):
    """
    Where a virtual machine runs: the OpenShift cluster and node hosting it (ADR-0059).

    Stored as names only; the node's own server record is looked up when read, never copied here.

    Attributes:
        cluster_name (str | None): The cluster the VM's facade serves, as
            configured; `None` if unset.
        node_name (str | None): The node, cleaned like a `nodes-status`
            hostname; `None` when the VM is stopped.
    """

    cluster_name: str | None = None
    node_name: str | None = None


class ProfileTemplate(BaseModel):
    """
    The reusable template this server's profile was provisioned from.

    Vendor-neutral: `name` is the vendor's display name, `external_id` its
    opaque reference. Per-vendor sources: docs/architecture.md, "The provider contract".
    """

    name: str | None = None
    external_id: str | None = None


class ProfileDeployment(BaseModel):
    """
    The last deployment result of the server's profile (OPENMANAGE only, ADR-0066).

    `None` = never read; the ids and names are the vendor's own.
    """

    last_run_status: int | None = None
    last_run_status_name: str | None = None


class Server(BaseModel):
    """One document in the `servers` collection — one physical machine's full record."""

    id: str = Field(alias="_id")
    schema_version: int = 1

    name: str
    name_normalized: str = ""
    model: str | None = None
    model_normalized: str = ""

    identity: Identity
    profile_template: ProfileTemplate = Field(default_factory=ProfileTemplate)
    profile_deployment: ProfileDeployment = Field(default_factory=ProfileDeployment)
    hardware: Hardware = Field(default_factory=Hardware)
    network: NetworkInfo = Field(default_factory=NetworkInfo)
    connectivity: Connectivity = Field(default_factory=Connectivity)
    classification: Classification = Field(default_factory=Classification)
    health: Health = Field(default_factory=Health)
    maintenance: Maintenance = Field(default_factory=Maintenance)
    reservation: Reservation = Field(default_factory=Reservation)
    openshift: OpenShiftLifecycle = Field(default_factory=OpenShiftLifecycle)
    vm_host: VmHost | None = None  # set for a VM only (ADR-0059)
    warranty: Warranty | None = None  # None: never looked up (ADR-0070)
    aci: ServerAci | None = None  # Dell only; None: never scanned by the ACI job

    # A plain `str`, not an enum, so a document outlives a site rename (ADR-0018).
    site_id: str | None = None
    # What the BMC IP and the name each say alone; `site_id` is the BMC's first (ADR-0057), and a
    # disagreement between the two is a CRITICAL health reason in the `name` category.
    site_from_bmc: str | None = None
    site_from_name: str | None = None
    manager_id: str | None = None

    # Set by an admin only (ADR-0074); a plain `str` so the list in `placement.ZONES` can change.
    zone: str | None = None
    # The admin's value if any, else read from the name on every ingest (ADR-0074).
    conf_type: str | None = None
    conf_type_override: str | None = None

    tags: list[str] = Field(default_factory=list)
    search_tokens: list[str] = Field(default_factory=list)

    source_provider: str | None = None
    # When the server's own endpoint last answered — not when ingest last ran.
    last_seen_at: datetime | None = None

    reachable: bool = True  # False: identity known, not reached; hardware carries forward
    unreachable_since: datetime | None = None
    unreachable_reason: UnreachableReason | None = None
    unreachable_detail: str | None = None  # why the last run failed, in words (ADR-0062)
    # When a manager last yielded this server, reachable or not (docs/adr/0037).
    listed_at: datetime | None = None

    # Rebuilt from scratch every ingest, never merged.
    unread_fields: list[str] = Field(default_factory=list)

    revision: int = 1
    created_at: datetime
    updated_at: datetime

    model_config = {"populate_by_name": True}
