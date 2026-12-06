import type { ReactNode } from "react";
import { Link } from "react-router";

import { Badge } from "@/components/Badge";
import { HealthBadge } from "@/components/HealthBadge";
import { InstallationBadge } from "@/components/InstallationBadge";
import { ReservationBadge } from "@/components/ReservationBadge";
import {
  localToday,
  WARRANTY_LABELS,
  warrantyStatus,
} from "@/features/inventory/rows";
import { useVmHostQuery } from "@/features/servers/hooks";
import { actorIdLabel } from "@/lib/actor";
import { formatRelative, formatTimestamp } from "@/lib/datetime";
import { inferredGpuModel } from "@/lib/gpuModel";
import type {
  HealthSummary,
  RaidDetection,
  ServerDetail,
  UnreachableReason,
  VmHost,
  Warranty,
} from "@/types/server";

interface OverviewTabProps {
  server: ServerDetail;
}

/** Each vendor's own name for a profile template. `REDFISH_STANDALONE` is
 * absent on purpose: a bare BMC has no template concept, so no row renders. */
const PROFILE_TEMPLATE_LABELS: Record<string, string> = {
  UCS_CENTRAL: "Service profile template",
  INTERSIGHT: "Server profile template",
  ONEVIEW: "Server profile template",
  OPENMANAGE: "Deployment template",
};

export function OverviewTab({ server }: OverviewTabProps) {
  const profileTemplateLabel = server.source_provider
    ? PROFILE_TEMPLATE_LABELS[server.source_provider]
    : undefined;

  return (
    <div className="grid grid-cols-1 gap-x-8 gap-y-4 sm:grid-cols-2">
      {/* Two explicit columns, not one auto-flowing grid: a field that only
          some vendors have (the template row below, "Collection" when
          unreachable) must never reflow every field after it into the
          other column — a standalone server was one field short and so
          showed a visibly different layout from every other vendor. */}
      <dl className="flex flex-col gap-4">
        <Field label="Name" value={server.name} />
        <Field label="Model" value={<ModelValue server={server} />} />
        <Field label="Serial" value={server.identity?.serial ?? "—"} />
        <Field label="Manager" value={server.manager_id ?? "—"} />
        <Field label="OpenShift" value={<OpenShiftValue server={server} />} />
        {server.vm_host && (
          <Field
            label="Host"
            value={<HostValue serverId={server.id} vmHost={server.vm_host} />}
          />
        )}
        <Field
          label="Health breakdown"
          value={
            <HealthBreakdown
              health={server.health}
              sourceProvider={server.source_provider}
              raid={server.hardware?.storage?.raid}
              hasGpus={(server.hardware?.gpus?.length ?? 0) > 0}
            />
          }
        />
        {server.warranty && (
          <Field
            label="Warranty"
            value={
              <WarrantyValue
                warranty={server.warranty}
                expiringDays={server.warranty_expiring_days ?? 90}
              />
            }
          />
        )}
        {/* Relative so staleness reads at a glance; the exact instant is the hover. */}
        <Field
          label="Last seen"
          value={
            server.last_seen_at ? (
              <span
                className="inline-flex items-center gap-2"
                title={formatTimestamp(server.last_seen_at)}
              >
                {formatRelative(server.last_seen_at)}
                {server.stale && <Badge tone="warning">Stale</Badge>}
              </span>
            ) : (
              <Badge tone="warning">Never collected</Badge>
            )
          }
        />
      </dl>
      <dl className="flex flex-col gap-4">
        <Field label="Vendor" value={server.identity?.vendor ?? "unknown"} />
        {profileTemplateLabel && (
          <Field
            label={profileTemplateLabel}
            value={server.profile_template.name ?? "—"}
          />
        )}
        {server.source_provider === "OPENMANAGE" && (
          <Field
            label="Profile deployment"
            value={server.profile_deployment?.last_run_status_name ?? "—"}
          />
        )}
        <Field label="Site" value={server.site_id ?? "—"} />
        <Field label="Zone" value={server.zone ?? "—"} />
        <Field
          label="Conf type"
          value={
            server.conf_type
              ? server.conf_type_override
                ? `${server.conf_type} (set by an admin)`
                : server.conf_type
              : "—"
          }
        />
        <Field
          label="Classification"
          value={<Badge>{server.classification.installation_type}</Badge>}
        />
        {server.classification.matched_rule_name && (
          <Field
            label="Matched rule"
            value={`${server.classification.matched_rule_name}${
              server.classification.matched_field &&
              server.classification.matched_pattern
                ? ` (${server.classification.matched_field} ~ ${server.classification.matched_pattern})`
                : ""
            }`}
          />
        )}
        <Field
          label="Overall health"
          value={<HealthBadge severity={server.health.overall} />}
        />
        {/* Read-only: maintenance is switched from the inventory list. */}
        <Field
          label="Maintenance"
          value={
            server.maintenance.enabled ? (
              <Badge tone="warning">
                {server.maintenance.reason ?? "Enabled"}
                {server.maintenance.created_by
                  ? ` - by ${actorIdLabel(server.maintenance.created_by)}`
                  : ""}
              </Badge>
            ) : (
              <span className="text-[var(--text-secondary)]">
                Not in maintenance
              </span>
            )
          }
        />
        {!server.reachable && (
          <Field
            label="Collection"
            value={
              <span className="flex flex-col items-start gap-1">
                <Badge tone="warning">
                  {server.unreachable_reason
                    ? UNREACHABLE_LABELS[server.unreachable_reason]
                    : "Unreachable"}
                  {server.unreachable_since
                    ? ` since ${formatTimestamp(server.unreachable_since)}`
                    : ""}
                </Badge>
                {server.unreachable_detail && (
                  <span className="break-words text-[var(--text-secondary)]">
                    {server.unreachable_detail}
                  </span>
                )}
              </span>
            }
          />
        )}
        <Field
          label="Last changed"
          value={formatTimestamp(server.updated_at)}
        />
      </dl>
    </div>
  );
}

/** Falls back to a short GPU-derived hint when the chassis itself never
 * reported a Model — never written back to `server.model` itself. */
function ModelValue({ server }: { server: ServerDetail }) {
  if (server.model) return <>{server.model}</>;

  const inferred = inferredGpuModel(server.hardware.gpus);
  if (!inferred) return <>—</>;

  return (
    <span className="inline-flex items-center gap-1.5">
      {inferred}
      <span className="text-xs text-[var(--text-secondary)]">(from GPU)</span>
    </span>
  );
}

/** OpenShift's own report, shown beside Classification and never falling
 * back to it: the two disagreeing is how a misnamed server is noticed. Carries
 * the install lock too, when one is held — ADR-0035. */
function OpenShiftValue({ server }: { server: ServerDetail }) {
  const { lifecycle_state, cluster_name, mce_name, reported_name } =
    server.openshift;
  const { contested_with, contested_name } = server.openshift;

  return (
    <div className="flex flex-col gap-1">
      <div className="flex flex-wrap items-center gap-2">
        <InstallationBadge state={lifecycle_state} full />
        {cluster_name && <span className="font-medium">{cluster_name}</span>}
        {/* Beside the state, not instead of it: a mid-install server is still
            AVAILABLE to the collectors. Renders nothing unless a lock is held. */}
        <ReservationBadge reservation={server.reservation} full />
      </div>
      <span className="text-xs text-[var(--text-secondary)]">
        {mce_name ? `MCE ${mce_name}` : "—"}
      </span>
      {/* A vendor-side rename after install (ADR-0036): the hardware is the
          same server, but the name it was installed under has since changed. */}
      {reported_name && (
        <span className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
          <Badge tone="warning">Name mismatch</Badge> Installed as{" "}
          <span className="font-medium">{reported_name}</span>
        </span>
      )}
      {/* Two jobs keep claiming this server (ADR-0041): name the other one,
          and the hostname it knows the server by when that differs. */}
      {contested_with && (
        <span className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-secondary)]">
          <Badge tone="warning">Duplicate server</Badge> Also claimed by{" "}
          <span className="font-medium">{contested_with}</span>
          {contested_name && (
            <>
              {" "}
              as <span className="font-medium">{contested_name}</span>
            </>
          )}
        </span>
      )}
    </div>
  );
}

/** The node a KubeVirt VM runs on and, when the inventory holds it, that
 * server's CPU: the physical CPU behind the VM (ADR-0059). Mounted only for a
 * VM, so a physical server never requests `/vm-host`. */
function HostValue({ serverId, vmHost }: { serverId: string; vmHost: VmHost }) {
  const { data, isError } = useVmHostQuery(serverId);
  const { node_name, cluster_name } = vmHost;
  const host = data?.host;

  return (
    <div className="flex flex-col gap-1">
      <span className="font-medium">
        {node_name ?? "Not running"}
        {node_name && cluster_name && (
          <span className="font-normal text-[var(--text-secondary)]">
            {" "}
            · cluster {cluster_name}
          </span>
        )}
      </span>
      {host && (
        <div className="flex flex-wrap items-center gap-2">
          <Link
            to={`/servers/${encodeURIComponent(host.id)}`}
            className="text-[var(--color-status-info)] hover:underline"
          >
            {host.name}
          </Link>
          <HealthBadge severity={host.health} />
          {host.maintenance && <Badge tone="warning">Maintenance</Badge>}
        </div>
      )}
      {host && (
        <span className="text-xs text-[var(--text-secondary)]">
          CPU {host.cpu.model ?? "—"}
          {data.match === "NAME" && " · matched by name only"}
        </span>
      )}
      {node_name && data?.match === "NOT_IN_INVENTORY" && (
        <span className="text-xs text-[var(--text-secondary)]">
          Node {node_name} is not in the inventory
        </span>
      )}
      {node_name && data?.match === "AMBIGUOUS" && (
        <span className="text-xs text-[var(--text-secondary)]">
          Node {node_name} matches more than one server
        </span>
      )}
      {isError && (
        <span className="text-xs text-[var(--text-secondary)]">
          Could not look up the host
        </span>
      )}
    </div>
  );
}

const UNREACHABLE_LABELS: Record<UnreachableReason, string> = {
  network_unreachable: "Unreachable",
  auth_rejected: "Wrong credentials",
  tls_error: "TLS error",
  timeout: "Timed out",
  protocol_error: "Protocol error",
  not_an_idrac: "Not an iDRAC",
  collection_error: "Collection error",
};

/** The categories behind "Overall health"; `overall` has its own field. */
const HEALTH_CATEGORIES: {
  key: Exclude<keyof HealthSummary, "overall" | "reasons">;
  label: string;
}[] = [
  { key: "memory", label: "Memory" },
  { key: "storage", label: "Storage" },
  { key: "raid", label: "RAID" },
  { key: "network", label: "Network" },
  { key: "connectivity", label: "Connectivity" },
  { key: "power", label: "Power" },
  { key: "gpu", label: "GPU" },
  { key: "bmc", label: "BMC" },
  { key: "name", label: "Name" },
  { key: "profile", label: "Profile" },
];

/** Cisco servers sit behind the fabric interconnects and are never probed, and
 * a KubeVirt VM has no BMC of its own, so their BMC row could only ever say
 * "Unknown". Dell, HP and standalone keep it: there an Unknown means the check
 * ran and got no answer (ADR-0037). */
const BMC_UNCHECKED_PROVIDERS = new Set([
  "UCS_CENTRAL",
  "UCS_MANAGER",
  "INTERSIGHT",
  "KUBEVIRT",
]);

/** A KubeVirt VM has no power supply, so its Power row could only ever say "Unknown" (ADR-0058). */
const POWER_UNCHECKED_PROVIDERS = new Set(["KUBEVIRT"]);

/** Only the fabric-managed Cisco collectors check fabric interconnect paths,
 * so every other server's Connectivity row could only ever say "Unknown". */
const FABRIC_PROVIDERS = new Set(["UCS_CENTRAL", "UCS_MANAGER", "INTERSIGHT"]);

/** RAID is judged for OpenManage, standalone Redfish and Cisco UCS servers (ADR-0048). */
const RAID_PROVIDERS = new Set([
  "OPENMANAGE",
  "REDFISH_STANDALONE",
  "UCS_CENTRAL",
  "UCS_MANAGER",
]);

function HealthBreakdown({
  health,
  sourceProvider,
  raid,
  hasGpus,
}: {
  health: HealthSummary;
  sourceProvider: string | null;
  raid?: RaidDetection | undefined;
  hasGpus: boolean;
}) {
  const categories = HEALTH_CATEGORIES.filter(({ key }) => {
    const provider = sourceProvider ?? "";
    if (key === "bmc") return !BMC_UNCHECKED_PROVIDERS.has(provider);
    if (key === "power") return !POWER_UNCHECKED_PROVIDERS.has(provider);
    if (key === "connectivity") return FABRIC_PROVIDERS.has(provider);
    if (key === "raid") return RAID_PROVIDERS.has(provider);
    if (key === "gpu") return hasGpus;
    if (key === "name") return health.name !== "UNKNOWN";
    if (key === "profile") return provider === "OPENMANAGE";
    return true;
  });
  const labels = new Map(
    HEALTH_CATEGORIES.map(({ key, label }) => [key as string, label]),
  );
  const reasons = health.reasons ?? [];
  return (
    <div>
      <div className="flex flex-wrap gap-x-4 gap-y-1.5">
        {categories.map(({ key, label }) => (
          <span key={key} className="inline-flex items-center gap-1.5 text-xs">
            <span className="text-gray-500">{label}</span>
            <HealthBadge severity={health[key]} />
            {key === "raid" && raid && <RaidNote raid={raid} />}
          </span>
        ))}
      </div>
      {reasons.length > 0 && (
        <ul aria-label="Why this health" className="mt-2 space-y-1">
          {reasons.map((reason) => (
            <li
              key={reason.policy_key}
              className="flex items-center gap-1.5 text-xs"
            >
              <HealthBadge severity={reason.severity} />
              <span className="text-gray-500">
                {labels.get(reason.category) ?? reason.category}
              </span>
              <span>{reason.message ?? reason.policy_name}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The warranty's end date and status; informational, it never changes the State (ADR-0070). */
function WarrantyValue({
  warranty,
  expiringDays,
}: {
  warranty: Warranty;
  expiringDays: number;
}) {
  const status = warrantyStatus(
    {
      warranty_found: warranty.found,
      warranty_expires_on: warranty.expires_on,
    },
    localToday(),
    expiringDays,
  );
  const date = warranty.expires_on
    ? warranty.expires_on.split("-").reverse().join("/")
    : null;
  const text =
    status === "NO_RECORD"
      ? "No warranty record for this serial"
      : status === "NOT_READ"
        ? "The warranty record has no readable date"
        : status === "EXPIRED"
          ? `Expired on ${date}`
          : status === "EXPIRING"
            ? `Expires on ${date}`
            : `Active until ${date}`;
  return (
    <span className="inline-flex items-center gap-2">
      {status && (
        <Badge tone={status === "ACTIVE" ? "neutral" : "warning"}>
          {WARRANTY_LABELS[status]}
        </Badge>
      )}
      <span>{text}</span>
    </span>
  );
}

/** Which BMC and method answered, and why RAID is Unknown when it cannot be told. */
function RaidNote({ raid }: { raid: RaidDetection }) {
  const source = [raid.bmc, raid.method].filter(Boolean).join(" · ");
  const why = raid.state === "UNKNOWN" ? raid.reason : null;
  if (!source && !why) return null;
  return (
    <span className="text-gray-500" title={raid.reason ?? undefined}>
      {[source, why].filter(Boolean).join(" — ")}
    </span>
  );
}

function Field({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-medium uppercase tracking-wide text-gray-500">
        {label}
      </dt>
      <dd className="mt-1 text-sm">{value}</dd>
    </div>
  );
}
