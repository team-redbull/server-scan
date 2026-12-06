import { SEVERITY_ORDER } from "@/components/severity";
import { actorLabel } from "@/lib/actor";
import { isDonor } from "@/lib/donor";
import type { AuditEventResponse } from "@/types/events";

/** The `event_type`s the backend actually writes, in filter-menu order. */
export const WRITTEN_EVENT_TYPES = [
  "SERVER_CREATED",
  "SERVER_RENAMED",
  "SERVER_PRUNED",
  "SERVER_DELETED",
  "CLUSTER_NOT_REPORTING",
  "CLUSTER_DECOMMISSIONED",
  "HEALTH_CHANGED",
  "CLASSIFICATION_CHANGED",
  "OPENSHIFT_STATE_CHANGED",
  "MAINTENANCE_ENABLED",
  "MAINTENANCE_UPDATED",
  "MAINTENANCE_DISABLED",
  "SERVER_RESERVED",
  "SERVER_RESERVATION_REFUSED",
  "SERVER_RELEASED",
  "IDRAC_RESET",
  "AUDIT_PURGED",
  "LOGIN_SUCCEEDED",
  "LOGIN_DENIED",
  "TOKEN_CREATED",
  "TOKEN_REVOKED",
  "JOB_TRIGGERED",
  "SERVER_REFRESHED",
  "RENAME_REQUESTED",
  "ACI_CHANGED",
  "SERVER_ZONE_CHANGED",
  "SERVER_CONF_TYPE_CHANGED",
  "SWITCH_PAIR_ZONE_SET",
  "SWITCH_PAIR_ZONE_REMOVED",
] as const;

function str(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

/** "a + b" for a switch pair's two names. */
function pair(value: unknown): string {
  return Array.isArray(value) ? value.map(String).join(" + ") : "?";
}

function count(value: unknown): string {
  return typeof value === "number" ? String(value) : "?";
}

/** " (x)" when `value` is a non-empty string, else "". */
function paren(value: unknown): string {
  const s = str(value);
  return s ? ` (${s})` : "";
}

function change(label: string, data: Record<string, unknown>): string {
  return `${label} ${str(data.from) ?? "?"} -> ${str(data.to) ?? "?"}`;
}

const RESET_TRIGGER: Record<string, string> = {
  disks: "every disk",
  nics: "every NIC",
  both: "every disk and every NIC",
};

/** The strings in `value` when it is an array, else []. */
function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((v): v is string => typeof v === "string" && v !== "")
    : [];
}

/** The sentence for an ACI_CHANGED event: the first leaf mapping, or which NICs and leaves moved. */
function aciChanged(d: Record<string, unknown>): string {
  const after = strings(d.leaves_after);
  const fabric = paren(d.fabric);
  if (d.first_scan === true) {
    const on = after.length ? ` on ${after.join(", ")}` : "";
    return `ACI leaf ports first mapped: ${count(d.nics_after)} NICs${on}${fabric}`;
  }
  const nics = strings(d.changed_nics);
  const before = strings(d.leaves_before);
  const leavesMoved = before.join(",") !== after.join(",");
  const leaves = leavesMoved
    ? ` (leaves ${before.join(", ") || "none"} → ${after.join(", ") || "none"})`
    : "";
  return `ACI leaf ports changed${nics.length ? `: ${nics.join(", ")}` : ""}${leaves}`;
}

/** The sentence for a RENAME_REQUESTED event: what the renamer answered for this server. */
function renameRequested(d: Record<string, unknown>): string {
  const to = str(d.name_to) ?? "?";
  const confs = Array.isArray(d.nearest_confs)
    ? d.nearest_confs
        .map((c) =>
          c && typeof c === "object"
            ? str((c as Record<string, unknown>).conf_id)
            : null,
        )
        .filter((c): c is string => c !== null)
    : [];
  switch (str(d.outcome)) {
    case "renamed":
      return `Renamed to ${to} by the renamer (conf ${str(d.conf_id) ?? "?"})`;
    case "unchanged":
      return `Rename sent; it was already named ${to}`;
    case "would_rename":
      return `Dry run: the renamer would rename it to ${to} (conf ${str(d.conf_id) ?? "?"})`;
    case "conf_mismatch":
      return `Not renamed: no conf matches its hardware${confs.length ? ` (nearest ${confs.join(", ")})` : ""}`;
    default:
      return `Rename failed${paren(d.error)}`;
  }
}

/** The sentence for an IDRAC_RESET event: what triggered it and how the restart went. */
function idracReset(d: Record<string, unknown>): string {
  const why = `${RESET_TRIGGER[str(d.trigger) ?? ""] ?? "disks or NICs"} UNKNOWN`;
  const detail = str(d.detail);
  const before = str(d.power_state);
  const on =
    d.powered_on === true
      ? "Host was off: powered on, then "
      : before === "On"
        ? "Host was already on: only the "
        : "";
  switch (str(d.outcome)) {
    case "requested":
      return `${on}iDRAC restart requested: ${why}`;
    case "unconfirmed":
      return `${on}iDRAC restart sent, no reply (the iDRAC dropped the connection): ${why}`;
    default:
      if (d.powered_on === true && !detail?.includes("maintenance")) {
        return `Host was off: power-on sent, iDRAC not restarted${detail ? ` (${detail})` : ""}: ${why}`;
      }
      return `${on}iDRAC restart failed${detail ? ` (${detail})` : ""}: ${why}`;
  }
}

export interface HealthReason {
  policy_key: string | null;
  policy_name: string | null;
  category: string | null;
  severity: string | null;
  message: string | null;
}

/** `data[key]` as reasons, or null when it is not an array (an absent side). */
function reasonsAt(
  data: Record<string, unknown>,
  key: string,
): HealthReason[] | null {
  const v = data[key];
  if (!Array.isArray(v)) return null;
  return v
    .filter(
      (x): x is Record<string, unknown> => typeof x === "object" && x !== null,
    )
    .map((r) => ({
      policy_key: str(r.policy_key),
      policy_name: str(r.policy_name),
      category: str(r.category),
      severity: str(r.severity),
      message: str(r.message),
    }));
}

/** The reasons behind each side of a HEALTH_CHANGED event; a side the
 * event did not record is null. Older events carried only `reasons` (the TO side). */
export function healthSections(data: Record<string, unknown>): {
  from: HealthReason[] | null;
  to: HealthReason[] | null;
} {
  return {
    from: reasonsAt(data, "from_reasons"),
    to: reasonsAt(data, "to_reasons") ?? reasonsAt(data, "reasons"),
  };
}

/** The single most severe reason; on a tie, the first one recorded. `null` when empty. */
export function topReason(reasons: HealthReason[]): HealthReason | null {
  const rank = (r: HealthReason): number => {
    const i = SEVERITY_ORDER.findIndex((s) => s === r.severity);
    return i === -1 ? SEVERITY_ORDER.length : i;
  };
  let best: HealthReason | null = null;
  for (const r of reasons) {
    if (best === null || rank(r) < rank(best)) best = r;
  }
  return best;
}

/** "FROM → TO" for a status-change event; "?" for a missing side. */
export function transition(d: Record<string, unknown>): string {
  return `${str(d.from) ?? "?"} → ${str(d.to) ?? "?"}`;
}

/** One human sentence for an audit event, from the `data` keys its writer
 * records (and, for maintenance, who did it); an unknown `event_type` falls back to the raw type name. */
export function describeEvent(event: AuditEventResponse): string {
  const d = event.data;
  switch (event.event_type) {
    case "SERVER_CREATED":
      return "Server discovered";
    case "SERVER_RENAMED":
      return `Renamed ${str(d.name_from) ?? "?"} → ${str(d.name_to) ?? "?"}`;
    case "SERVER_PRUNED":
      return "Pruned: no longer listed by its manager";
    case "SERVER_DELETED":
      return d.forced === true
        ? `Deleted by hand, forced (${Array.isArray(d.overridden) ? d.overridden.join("; ") : "in use"})`
        : "Deleted by hand";
    case "CLUSTER_NOT_REPORTING":
      return `${str(d.kind) === "agents" ? "MCE" : "Cluster"} ${str(d.name) ?? "?"} stopped reporting: no run for ${
        typeof d.silent_seconds === "number"
          ? Math.floor(d.silent_seconds / 86400)
          : "?"
      } days, ${count(d.held)} servers still held`;
    case "CLUSTER_DECOMMISSIONED":
      return `Decommissioned ${str(d.kind) ?? "?"} job ${str(d.name) ?? "?"}: ${count(d.freed)} servers freed`;
    case "LOGIN_SUCCEEDED":
      return `Logged in as ${str(d.role)?.toLowerCase() ?? "?"}`;
    case "LOGIN_DENIED":
      return str(d.role) === "BLOCKED"
        ? "Login refused: the user is on the blocked list"
        : "Login refused: authenticated, but in no admin, auditor or viewer list";
    case "TOKEN_CREATED":
      return `Created a personal API token (${str(d.role)?.toLowerCase() ?? "?"}, expires ${str(d.expires_at)?.slice(0, 10) ?? "?"})`;
    case "TOKEN_REVOKED":
      return d.by_admin === true
        ? `Personal API token of ${str(d.user) ?? "?"} revoked by an admin`
        : "Revoked their personal API token";
    case "JOB_TRIGGERED":
      return `Ran CronJob ${str(d.cronjob) ?? "?"} by hand as Job ${str(d.job) ?? "?"}${
        d.no_cache === true ? " without cache" : ""
      }`;
    case "SERVER_REFRESHED":
      return `Fetched from ${str(d.manager_type) ?? "its manager"} on demand (${
        d.changed === true ? "data changed" : "no change"
      })`;
    case "AUDIT_PURGED":
      return `Purged ${count(d.deleted)} audit events older than ${count(d.retention_days)} days`;
    case "HEALTH_CHANGED":
      return transition(d);
    case "CLASSIFICATION_CHANGED": {
      const renamed =
        str(d.name_from) && str(d.name_to)
          ? ` (renamed ${str(d.name_from)} -> ${str(d.name_to)})`
          : "";
      return `${change("Classification", d)}${renamed}`;
    }
    case "IDRAC_RESET":
      return idracReset(d);
    case "RENAME_REQUESTED":
      return renameRequested(d);
    case "ACI_CHANGED":
      return aciChanged(d);
    case "SERVER_ZONE_CHANGED":
      return str(d.after)
        ? `Zone ${str(d.before) ?? "none"} -> ${str(d.after)}`
        : `Zone cleared (was ${str(d.before) ?? "none"})`;
    case "SERVER_CONF_TYPE_CHANGED":
      return str(d.override)
        ? `Conf type ${str(d.before) ?? "none"} -> ${str(d.override)} (set by an admin)`
        : `Conf type override removed (now ${str(d.after) ?? "none"}, from the name)`;
    case "SWITCH_PAIR_ZONE_SET":
      return `Switches ${pair(d.switches)}: zone ${str(d.before) ?? "none"} -> ${str(d.after) ?? "none"}`;
    case "SWITCH_PAIR_ZONE_REMOVED":
      return `Switches ${pair(d.switches)}: zone removed (was ${str(d.before) ?? "none"})`;
    case "OPENSHIFT_STATE_CHANGED":
      return `${change("OpenShift state", d)}${paren(d.cluster_name)}`;
    case "MAINTENANCE_ENABLED":
    case "MAINTENANCE_UPDATED": {
      const reason = str(d.reason);
      const prefix =
        event.event_type === "MAINTENANCE_ENABLED" ? "Put into" : "Updated";
      const by = ` by ${actorLabel(event.actor).label}`;
      if (isDonor({ enabled: true, reason })) {
        return `Marked as parts donor${by}: ${reason ?? ""}`;
      }
      return `${prefix} maintenance${by}${reason ? `: ${reason}` : ""}`;
    }
    case "MAINTENANCE_DISABLED":
      return "Maintenance ended";
    case "SERVER_RESERVED":
      return `Reserved by ${str(d.holder) ?? "?"}${str(d.mce_cluster) ? ` for ${str(d.mce_cluster)}` : ""}`;
    case "SERVER_RESERVATION_REFUSED": {
      const why =
        str(d.reason) ?? (str(d.held_by) ? `held by ${str(d.held_by)}` : null);
      return `Reservation by ${str(d.requested_by) ?? "?"} refused${why ? `: ${why}` : ""}`;
    }
    case "SERVER_RELEASED":
      return `Released from ${str(d.holder) ?? "?"}${paren(d.mce_cluster)}`;
    default:
      return event.event_type;
  }
}

const LEGACY_DATA_KEYS = ["ticket", "matched_rule_id"];

/** The event's data minus legacy keys (removed ticket, internal rule id); the stored event is untouched. */
export function visibleData(
  event: AuditEventResponse,
): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(event.data).filter(([k]) => !LEGACY_DATA_KEYS.includes(k)),
  );
}

/** The readable rule of a CLASSIFICATION_CHANGED event; null for a legacy or unmatched one. */
export function matchedRule(
  data: Record<string, unknown>,
): { name: string; on: string | null } | null {
  const name = str(data.matched_rule);
  if (name === null) return null;
  const field = str(data.matched_field);
  const pattern = str(data.matched_pattern);
  return { name, on: field && pattern ? `${field} ~ ${pattern}` : null };
}
