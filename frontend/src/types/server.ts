/**
 * Hand-written mirror of the `/api/v1/servers` JSON shapes.
 *
 * FastAPI sends a Pydantic `X | None` as `X | null`, never an absent key, so
 * `X | null` here means "always sent, may be null" and `?:` is reserved for
 * keys the API genuinely may omit. Typing one as optional-only let
 * `null.toFixed()` unmount the page once (commit 1a896af).
 */

export type Vendor = "dell" | "cisco" | "hp" | "standalone" | "kubevirt";

/** Not a union: the closed set is `INVENTORY_SITES`, read via
 * `GET /api/v1/sites` — a copy here drifted once when sites were renamed. */
export type SiteCode = string;

export type HealthSeverity =
  "UNKNOWN" | "HEALTHY" | "WARNING" | "MAJOR" | "CRITICAL";

export type LinkState = "UP" | "DOWN" | "UNKNOWN" | "DISABLED";

export type AdminState = "ENABLED" | "DISABLED" | "UNKNOWN";

export type InstallationType =
  "HOSTED_CLUSTER" | "MCE" | "UPI" | "UNCLASSIFIED";

export interface Classification {
  installation_type: InstallationType;
  matched_rule_id: string | null;
  matched_rule_name?: string | null;
  matched_field?: string | null;
  matched_pattern?: string | null;
}

/** Null for a standalone server (a bare BMC has no template concept) or
 * when the collector could not read it this run. */
export interface ProfileTemplate {
  name: string | null;
  external_id: string | null;
}

/** Dell OpenManage only: the OME profile's last deployment run (ADR-0066).
 * `last_run_status` is null when it was never read. */
export interface ProfileDeployment {
  last_run_status: number | null;
  last_run_status_name: string | null;
}

/** Never absent or null: `UNKNOWN` is "no policy has said anything yet". */
export type UnreachableReason =
  | "network_unreachable"
  | "auth_rejected"
  | "tls_error"
  | "timeout"
  | "protocol_error"
  | "not_an_idrac"
  | "collection_error";

/** One policy that fired in the last evaluation (worst first, capped by the API). */
export interface HealthReason {
  policy_key: string;
  policy_name: string;
  category: string;
  severity: HealthSeverity;
  message: string | null;
}

export interface HealthSummary {
  overall: HealthSeverity;
  memory: HealthSeverity;
  storage: HealthSeverity;
  network: HealthSeverity;
  raid: HealthSeverity;
  connectivity: HealthSeverity;
  power: HealthSeverity;
  gpu: HealthSeverity;
  bmc: HealthSeverity;
  name: HealthSeverity;
  /** Dell OpenManage only: the profile's last deployment run (ADR-0066). */
  profile: HealthSeverity;
  /** Absent on a document written before the API recorded them. */
  reasons?: HealthReason[];
}

export interface MaintenanceState {
  enabled: boolean;
  reason: string | null;
  /** Actor id that set it (a person, or `api-token-admin`); null if unrecorded. */
  created_by?: string | null;
}

/** One row's view of the install lock — see ADR-0035.
 *
 * `held` is computed by the API against the request's clock, not stored, so an
 * expired lock reads as free without the browser having to compare anything.
 * `mce_cluster` is the field worth showing: two MCEs drawing from one InfraEnv
 * pool is the case the lock exists for, so "reserved" without the cluster
 * answers half the question. */
export interface ReservationState {
  held: boolean;
  holder: string | null;
  mce_cluster: string | null;
  infra_env: string | null;
  expires_at: string | null;
}

export interface ConnectivityFacts {
  fabric_paths_total: number;
  fabric_paths_up: number;
  fabric_paths_down: number;
  fabrics_present: string[];
}

/** A real machine or a virtual one, derived server-side from the vendor (`kubevirt` is `vm`). */
export type ServerType = "physical" | "vm";

/** One inventory row — `GET /api/v1/servers/rows`, the whole fleet in one
 * response, filtered and sorted in the browser (ADR-0033). `serial`,
 * `bmc_host`, `macs` and `profile_template_name` exist for search/CSV
 * export parity and are not columns in the table itself. */
/** One fired health policy on an inventory row: its severity and message (or policy name). */
export interface RowHealthReason {
  severity: HealthSeverity;
  message: string;
  /** The Reason filter's value: a site override shares its default's key (ADR-0005). */
  policy_key: string;
  /** The Reason filter's label. */
  policy_name: string;
}

export interface ServerRow {
  id: string;
  name: string;
  vendor: Vendor;
  server_type: ServerType;
  model: string | null;
  site_id: SiteCode | null;
  /** Set by an admin only (ADR-0074); null until then. */
  zone: string | null;
  /** The admin's override, else read from the name (`c203`, `c2.1`); null when neither. */
  conf_type: string | null;
  source_provider: string | null;
  installation_type: InstallationType;
  health: HealthSeverity;
  /** The policies behind `health`, in stored order; empty when none fired. */
  health_reasons: RowHealthReason[];
  maintenance: MaintenanceState;
  reservation: ReservationState;
  openshift_state: OpenShiftState;
  cluster_name: string | null;
  mce_name: string | null;
  /** Set only when OpenShift reports a hostname that differs from `name` —
   * a vendor-side rename after install (ADR-0036). */
  openshift_reported_name: string | null;
  /** The other cluster/MCE claiming the same physical server; null when uncontested. */
  contested_with: string | null;
  profile_template_name: string | null;
  last_seen_at: string | null;
  /** Unseen for longer than `INVENTORY_STALE_AFTER_SECONDS`, or never (ADR-0029). */
  stale: boolean;
  reachable: boolean;
  serial: string | null;
  bmc_host: string | null;
  macs: string[];
  /** ACI leaf names and looked-up MACs (Dell, scanned by the ACI job), for search. */
  fabrics?: string[];
  leaves?: string[];
  aci_macs?: string[];
  /** ADR-0070: null = never looked up (a VM, no serial); false = no warranty document. */
  warranty_found?: boolean | null;
  /** The warranty's end date (`YYYY-MM-DD`); null with `warranty_found` = the date was not read. */
  warranty_expires_on?: string | null;
  /** Set client-side from the two above and today (`withWarrantyStatus`), never sent by the API. */
  warranty_status?: WarrantyStatus | null;
}

export interface ServerRowsResponse {
  items: ServerRow[];
  generated_at: string;
  /** How many days ahead an end date counts as "expiring soon" (`INVENTORY_WARRANTY_EXPIRING_DAYS`). */
  warranty_expiring_days?: number;
}

export type WarrantyStatus =
  "EXPIRED" | "EXPIRING" | "ACTIVE" | "NOT_READ" | "NO_RECORD";

/** What the warranty collection said when the server was last looked up (ADR-0070). */
export interface Warranty {
  found: boolean;
  expires_on: string | null;
}

export type AciNicStatus =
  | "ok"
  | "link_down"
  | "unresolved"
  | "interface_error"
  | "vpc_dual_homed"
  | "mac_not_learned";

/** One Dell NIC's ACI leaf port; text fields are the fabric's own words, sentences included. */
export interface AciNic {
  nic_fqdd: string;
  switch_port_mac: string | null;
  switch_port_label: string | null;
  /** The NIC's own MAC, only where the iDRAC cannot name the switch port. */
  server_mac?: string | null;
  leaf: string | null;
  leaf_dn: string | null;
  port: string | null;
  speed: string | null;
  gbic: string | null;
  aep: string | null;
  mode: string | null;
  vpc_policy: string | null;
  static_bindings: string[];
  lldp: string | null;
  cdp: string | null;
  stale: boolean;
  status: AciNicStatus;
  /** The fabric's error text for `interface_error`/`unresolved`; null otherwise. */
  error: string | null;
}

/** Written by the weekly ACI job, Dell only; absent/null = never scanned, `nics: []` = none up. */
export interface ServerAci {
  observed_at: string;
  fabric: string | null;
  nics: AciNic[];
}

// Detail shape — GET /api/v1/servers/{id}

export interface ServerIdentity {
  vendor: Vendor;
  serial: string | null;
  system_uuid: string | null;
  nic_macs: string[];
}

export interface CpuInfo {
  sockets: number;
  cores: number;
  threads: number;
  model: string | null;
}

export interface MemoryModule {
  slot: string | null;
  size_bytes: number | null;
  speed_mhz: number | null;
  health: ComponentHealth;
  /** The raw vendor string `health` was reduced from; diagnosis only. */
  health_detail: string | null;
}

export interface MemoryInfo {
  total_bytes: number;
  modules: MemoryModule[];
}

/** Not narrowed to `HealthSeverity`: Cisco and the Redfish PSU path report
 * UP/DOWN/DISABLED/UNKNOWN instead. Render through `isHealthSeverity`. */
export type ComponentHealth = string | null;

export interface StorageDrive {
  id: string;
  model: string | null;
  serial: string | null;
  media_type: string;
  capacity_bytes: number | null;
  health: ComponentHealth;
  health_detail: string | null;
}

export interface StorageVolume {
  id: string;
  raid_type: string | null;
  volume_type: string | null;
  capacity_bytes: number | null;
  health: ComponentHealth;
}

export interface StorageController {
  id: string;
  name: string | null;
  kind: "RAID" | "BOSS" | "AHCI" | "NVME" | "OTHER";
  volumes: StorageVolume[];
}

export interface RaidDetection {
  state: "PRESENT" | "ABSENT" | "UNKNOWN";
  method: string | null;
  bmc: string | null;
  reason: string | null;
}

export interface StorageInfo {
  total_bytes: number;
  drives: StorageDrive[];
  /** Absent on documents written before RAID was collected. */
  controllers?: StorageController[];
  /** Absent on documents written before RAID detection. */
  raid?: RaidDetection;
}

export interface GpuInfo {
  vendor: string | null;
  model: string | null;
  serial: string | null;
  memory_bytes: number | null;
  health: ComponentHealth;
  health_detail: string | null;
  pci_address: string | null;
  firmware_version: string | null;
  memory_type: string | null;
  ecc_mode_enabled: boolean | null;
  correctable_error_count: number | null;
  uncorrectable_error_count: number | null;
  temperature_celsius: number | null;
  power_watts: number | null;
}

export interface PsuInfo {
  id: string;
  model: string | null;
  serial: string | null;
  health: ComponentHealth;
  health_detail: string | null;
  capacity_watts: number | null;
  power_watts: number | null;
}

export interface PowerInfo {
  psus: PsuInfo[];
}

export interface HardwareInfo {
  cpu: CpuInfo;
  memory: MemoryInfo;
  storage: StorageInfo;
  gpus: GpuInfo[];
  power: PowerInfo;
}

export interface BmcInfo {
  address_raw: string | null;
  scheme: string | null;
  host: string | null;
  port: number | null;
  mac: string | null;
}

export interface NetworkInterface {
  name: string;
  mac: string | null;
  speed_mbps: number | null;
  link_state: LinkState;
  /** True: the last collection could not read this link; `link_state` is an earlier reading.
   * Optional for a document written before the field existed. */
  link_state_kept?: boolean;
  /** `controller/port/partition` on Dell (`1/1/1`), the BMC's raw id elsewhere. */
  location: string | null;
}

export interface NetworkInfo {
  bmc: BmcInfo;
  interfaces: NetworkInterface[];
}

/** `fabric` is a free-form label; do not assume exactly two, and `null`
 * renders under "Other" rather than being dropped. */
export interface ConnectivityAttachment {
  type: string;
  provider: string | null;
  fabric: string | null;
  fabric_name: string | null;
  fabric_id: string | null;
  fabric_model: string | null;
  fabric_serial: string | null;
  server_interface: string | null;
  server_port: string | null;
  fabric_port: string | null;
  admin_state: AdminState;
  oper_state: LinkState;
  speed_mbps: number | null;
  last_seen: string | null;
  /** "PHYSICAL" for a cabled uplink, "VNIC" for a carve-out on top of it —
   * both can report the same `fabric` (docs/cisco-collectors.md). */
  interface_kind: string;
}

export interface ConnectivityDetail {
  attachments: ConnectivityAttachment[];
  facts: ConnectivityFacts;
}

export interface ServerDetail {
  id: string;
  name: string;
  model: string | null;
  server_type: ServerType;
  profile_template: ProfileTemplate;
  /** Absent on a response from an API older than ADR-0066. */
  profile_deployment?: ProfileDeployment;
  identity: ServerIdentity;
  hardware: HardwareInfo;
  network: NetworkInfo;
  connectivity: ConnectivityDetail;
  classification: Classification;
  health: HealthSummary;
  maintenance: MaintenanceState;
  reservation: ReservationState;
  site_id: SiteCode | null;
  zone: string | null;
  conf_type: string | null;
  /** The admin's own value; null when `conf_type` is read from the name (ADR-0074). */
  conf_type_override: string | null;
  manager_id: string | null;
  source_provider: string | null;
  /** Never reconciled with `classification.installation_type`: the two
   * disagreeing is the signal, not a bug (ADR-0024). */
  openshift: OpenShiftLifecycle;
  /** Where a KubeVirt VM runs (ADR-0059); `null` for every physical server. */
  vm_host: VmHost | null;
  warranty?: Warranty | null;
  warranty_expiring_days?: number;
  aci?: ServerAci | null;
  /** Dotted paths the most recent collection could not read; the stored
   * value there is carried forward or the model's zero, never a reading. */
  unread_fields: string[];
  /** FQDD -> OS interface name, from `INVENTORY_NIC_OS_NAMES` (never
   * collected). Empty must render as absence, not a guess. */
  nic_os_names: Record<string, string>;
  tags: string[];
  last_seen_at: string | null;
  /** Unseen for longer than `INVENTORY_STALE_AFTER_SECONDS`, or never (ADR-0029). */
  stale: boolean;
  reachable: boolean;
  unreachable_since: string | null;
  unreachable_reason: UnreachableReason | null;
  /** The last failed collection's cause, in words; null when none was recorded. */
  unreachable_detail: string | null;
  /** Moves only when the content changed, so a refresh that kept it found nothing new. */
  revision: number;
  updated_at: string;
  created_at: string;
}

export interface VmHost {
  cluster_name: string | null;
  /** `null` while the VM is stopped. */
  node_name: string | null;
}

/** How `GET /servers/{id}/vm-host` resolved the node, most certain first. */
export type HostMatch =
  "MEMBERSHIP" | "NAME" | "AMBIGUOUS" | "NOT_IN_INVENTORY" | "NOT_RUNNING";

export interface VmHostServer {
  id: string;
  name: string;
  vendor: Vendor;
  model: string | null;
  site_id: SiteCode | null;
  cpu: CpuInfo;
  memory_total_bytes: number | null;
  health: HealthSeverity;
  maintenance: boolean;
  cluster_name: string | null;
}

/** `host` is set only for a `MEMBERSHIP` or `NAME` match. */
export interface VmHostResponse {
  cluster_name: string | null;
  node_name: string | null;
  match: HostMatch;
  host: VmHostServer | null;
}

/** `AVAILABLE` is the default; there is no "nothing reported yet" state. */
export type OpenShiftState =
  "AVAILABLE" | "INSTALLED" | "INSTALLED_TO_INVENTORY";

/** `cluster_name` is set only when a cluster claims the server, `mce_name`
 * only by the MCE job. */
export interface OpenShiftLifecycle {
  lifecycle_state: OpenShiftState;
  cluster_name: string | null;
  mce_name: string | null;
  /** Nothing reports a removal; a stale membership is only visible here. */
  last_reported_at: string | null;
  reported_by_agent_id: string | null;
  /** Set only when it differs from `Server.name` — a vendor-side rename
   * after install (ADR-0036). */
  reported_name: string | null;
  /** The other cluster or MCE also claiming this server, and the hostname it
   * reports for it (ADR-0041). */
  contested_with: string | null;
  contested_name: string | null;
}
