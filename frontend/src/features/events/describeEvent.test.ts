import { describe, expect, it } from "vitest";

import {
  describeEvent,
  healthSections,
  visibleData,
  WRITTEN_EVENT_TYPES,
} from "@/features/events/describeEvent";
import type { AuditEventResponse } from "@/types/events";

function ev(
  event_type: string,
  data: Record<string, unknown> = {},
): AuditEventResponse {
  return {
    id: "e",
    event_type,
    server_id: "srv_1",
    server_name: "ocp-worker-001",
    server_serial: null,
    server_bmc: null,
    actor: { type: "SYSTEM", id: "sys", display: null },
    request_id: null,
    created_at: "2026-08-12T10:00:00Z",
    data,
  };
}

describe("describeEvent", () => {
  it.each([
    ["SERVER_CREATED", { vendor: "dell", name: "x" }, "Server discovered"],
    [
      "SERVER_RENAMED",
      { name_from: "ocp-a-5tb", name_to: "ocp-a-10tb" },
      "Renamed ocp-a-5tb → ocp-a-10tb",
    ],
    [
      "SERVER_PRUNED",
      { reason: "r" },
      "Pruned: no longer listed by its manager",
    ],
    ["SERVER_DELETED", { forced: false, overridden: [] }, "Deleted by hand"],
    [
      "SERVER_DELETED",
      { forced: true, overridden: ["it is in maintenance", "it is reserved for an install (mce-a)"] },
      "Deleted by hand, forced (it is in maintenance; it is reserved for an install (mce-a))",
    ],
    [
      "CLUSTER_NOT_REPORTING",
      { kind: "nodes", name: "ocp-tomer-bat-yam", held: 3, silent_seconds: 8 * 86400 + 600 },
      "Cluster ocp-tomer-bat-yam stopped reporting: no run for 8 days, 3 servers still held",
    ],
    [
      "CLUSTER_DECOMMISSIONED",
      { kind: "nodes", name: "ocp-tomer-bat-yam", freed: 3 },
      "Decommissioned nodes job ocp-tomer-bat-yam: 3 servers freed",
    ],
    [
      "AUDIT_PURGED",
      { deleted: 1200, retention_days: 180 },
      "Purged 1200 audit events older than 180 days",
    ],
    [
      "HEALTH_CHANGED",
      { from: "HEALTHY", to: "CRITICAL" },
      "HEALTHY → CRITICAL",
    ],
    [
      "CLASSIFICATION_CHANGED",
      { from: "UPI", to: "HOSTED" },
      "Classification UPI -> HOSTED",
    ],
    [
      "CLASSIFICATION_CHANGED",
      {
        from: "UNCLASSIFIED",
        to: "UPI",
        name_from: "srv-1",
        name_to: "ocp4-1",
      },
      "Classification UNCLASSIFIED -> UPI (renamed srv-1 -> ocp4-1)",
    ],
    [
      "IDRAC_RESET",
      { trigger: "both", outcome: "requested" },
      "iDRAC restart requested: every disk and every NIC UNKNOWN",
    ],
    [
      "IDRAC_RESET",
      { trigger: "nics", outcome: "requested", power_state: "On", powered_on: false },
      "Host was already on: only the iDRAC restart requested: every NIC UNKNOWN",
    ],
    [
      "IDRAC_RESET",
      { trigger: "nics", outcome: "requested", power_state: "Off", powered_on: true },
      "Host was off: powered on, then iDRAC restart requested: every NIC UNKNOWN",
    ],
    [
      "IDRAC_RESET",
      {
        trigger: "nics",
        outcome: "failed",
        power_state: "Off",
        powered_on: true,
        detail: "the host did not report On within 120s of the power-on",
      },
      "Host was off: power-on sent, iDRAC not restarted (the host did not report On within 120s of the power-on): every NIC UNKNOWN",
    ],
    [
      "IDRAC_RESET",
      { trigger: "nics", outcome: "unconfirmed" },
      "iDRAC restart sent, no reply (the iDRAC dropped the connection): every NIC UNKNOWN",
    ],
    [
      "IDRAC_RESET",
      { trigger: "disks", outcome: "failed", detail: "403" },
      "iDRAC restart failed (403): every disk UNKNOWN",
    ],
    [
      "OPENSHIFT_STATE_CHANGED",
      { from: "AVAILABLE", to: "INSTALLED", cluster_name: "ocp4-tlv" },
      "OpenShift state AVAILABLE -> INSTALLED (ocp4-tlv)",
    ],
    [
      "MAINTENANCE_ENABLED",
      { reason: "fan swap" },
      "Put into maintenance by System (sys): fan swap",
    ],
    [
      "MAINTENANCE_ENABLED",
      { reason: "Donor for x" },
      "Marked as parts donor by System (sys): Donor for x",
    ],
    [
      "MAINTENANCE_ENABLED",
      { reason: null },
      "Put into maintenance by System (sys)",
    ],
    [
      "MAINTENANCE_ENABLED",
      { reason: "legacy", ticket: "T-1" },
      "Put into maintenance by System (sys): legacy",
    ],
    [
      "MAINTENANCE_UPDATED",
      { reason: "longer" },
      "Updated maintenance by System (sys): longer",
    ],
    ["MAINTENANCE_DISABLED", {}, "Maintenance ended"],
    [
      "SERVER_RESERVED",
      {
        holder: "wf",
        mce_cluster: "mce1",
        infra_env: "i",
        workflow_id: "w",
        expires_at: "x",
      },
      "Reserved by wf for mce1",
    ],
    [
      "SERVER_RESERVATION_REFUSED",
      { requested_by: "a", held_by: "b", held_for_mce: "m" },
      "Reservation by a refused: held by b",
    ],
    [
      "SERVER_RESERVATION_REFUSED",
      { requested_by: "a", reason: "lost the revision race" },
      "Reservation by a refused: lost the revision race",
    ],
    [
      "SERVER_RELEASED",
      { holder: "wf", mce_cluster: "mce1", workflow_id: "w" },
      "Released from wf (mce1)",
    ],
    ["SOMETHING_NEW", {}, "SOMETHING_NEW"],
  ])("%s %j", (type, data, expected) => {
    expect(describeEvent(ev(type, data))).toBe(expected);
  });

  it("puts the actor into maintenance sentences", () => {
    const by = (actor: AuditEventResponse["actor"], reason: string) =>
      describeEvent({
        ...ev("MAINTENANCE_ENABLED", { reason }),
        actor,
      });
    expect(by({ type: "USER", id: "alice", display: null }, "fan swap")).toBe(
      "Put into maintenance by alice: fan swap",
    );
    expect(
      by({ type: "TOKEN", id: "api-token-admin", display: null }, "fan swap"),
    ).toBe("Put into maintenance by API token (admin): fan swap");
    expect(by({ type: "USER", id: "alice", display: "Alice" }, "donor")).toBe(
      "Marked as parts donor by Alice: donor",
    );
  });

  it("says who logged in with which role, and that a refused login had no permission", () => {
    expect(
      describeEvent({ ...ev("LOGIN_SUCCEEDED"), data: { role: "AUDITOR" } }),
    ).toBe("Logged in as auditor");
    expect(
      describeEvent({ ...ev("LOGIN_DENIED"), data: { role: "NO_PERMISSION" } }),
    ).toBe(
      "Login refused: authenticated, but in no admin, auditor or viewer list",
    );
    expect(describeEvent({ ...ev("LOGIN_DENIED"), data: { role: "BLOCKED" } })).toBe(
      "Login refused: the user is on the blocked list",
    );
  });

  it("describes creating and revoking a personal token", () => {
    expect(
      describeEvent({
        ...ev("TOKEN_CREATED"),
        data: { role: "AUDITOR", expires_at: "2027-01-30T10:00:00+00:00" },
      }),
    ).toBe("Created a personal API token (auditor, expires 2027-01-30)");
    expect(describeEvent({ ...ev("TOKEN_REVOKED"), data: { user: "dana", by_admin: true } })).toBe(
      "Personal API token of dana revoked by an admin",
    );
  });

  it("describes a job run by hand", () => {
    expect(
      describeEvent({
        ...ev("JOB_TRIGGERED"),
        data: { cronjob: "r-collector-oneview", job: "r-collector-oneview-manual-ab12cd" },
      }),
    ).toBe("Ran CronJob r-collector-oneview by hand as Job r-collector-oneview-manual-ab12cd");
  });

  it("describes a server fetched on demand", () => {
    expect(
      describeEvent({ ...ev("SERVER_REFRESHED"), data: { manager_type: "ONEVIEW", changed: true } }),
    ).toBe("Fetched from ONEVIEW on demand (data changed)");
    expect(
      describeEvent({ ...ev("SERVER_REFRESHED"), data: { manager_type: "ONEVIEW", changed: false } }),
    ).toBe("Fetched from ONEVIEW on demand (no change)");
  });

  it("describes each rename-sweep outcome", () => {
    const r = (data: Record<string, unknown>) => describeEvent({ ...ev("RENAME_REQUESTED"), data });
    expect(r({ outcome: "renamed", name_to: "ocp-c200-mtl-tlv-4b184et", conf_id: "200" })).toBe(
      "Renamed to ocp-c200-mtl-tlv-4b184et by the renamer (conf 200)",
    );
    expect(r({ outcome: "would_rename", name_to: "ocp-c2d-mtl-tlv-x", conf_id: "2" })).toBe(
      "Dry run: the renamer would rename it to ocp-c2d-mtl-tlv-x (conf 2)",
    );
    expect(r({ outcome: "conf_mismatch", nearest_confs: [{ conf_id: "7" }, { conf_id: "9" }] })).toBe(
      "Not renamed: no conf matches its hardware (nearest 7, 9)",
    );
    expect(r({ outcome: "unchanged", name_to: "ocp-c2-mtl-tlv-x" })).toBe(
      "Rename sent; it was already named ocp-c2-mtl-tlv-x",
    );
    expect(r({ outcome: "failed", error: "unknown host" })).toBe("Rename failed (unknown host)");
  });

  it("describes an ACI leaf-port change", () => {
    const a = (data: Record<string, unknown>) => describeEvent({ ...ev("ACI_CHANGED"), data });
    expect(
      a({
        fabric: "Fabric-A",
        first_scan: true,
        nics_before: 0,
        nics_after: 4,
        leaves_before: [],
        leaves_after: ["Leaf-101", "Leaf-102"],
        changed_nics: [],
      }),
    ).toBe("ACI leaf ports first mapped: 4 NICs on Leaf-101, Leaf-102 (Fabric-A)");
    expect(
      a({
        fabric: "Fabric-A",
        first_scan: false,
        leaves_before: ["Leaf-101"],
        leaves_after: ["Leaf-103"],
        changed_nics: ["NIC.Integrated.1-1-1", "NIC.Slot.2-1-1"],
      }),
    ).toBe("ACI leaf ports changed: NIC.Integrated.1-1-1, NIC.Slot.2-1-1 (leaves Leaf-101 → Leaf-103)");
    expect(
      a({ first_scan: false, leaves_before: ["Leaf-101"], leaves_after: ["Leaf-101"], changed_nics: ["NIC.Slot.2-1-1"] }),
    ).toBe("ACI leaf ports changed: NIC.Slot.2-1-1");
    expect(a({ first_scan: true, fabric: null })).toBe("ACI leaf ports first mapped: ? NICs");
    expect(a({})).toBe("ACI leaf ports changed");
  });

  it("describes a zone and a conf type change", () => {
    const zone = (data: Record<string, unknown>) =>
      describeEvent({ ...ev("SERVER_ZONE_CHANGED"), data });
    expect(zone({ before: null, after: "az1" })).toBe("Zone none -> az1");
    expect(zone({ before: "az1", after: "az3" })).toBe("Zone az1 -> az3");
    expect(zone({ before: "az3", after: null })).toBe("Zone cleared (was az3)");
    const conf = (data: Record<string, unknown>) =>
      describeEvent({ ...ev("SERVER_CONF_TYPE_CHANGED"), data });
    expect(conf({ before: "c206", after: "c2.1", override: "c2.1" })).toBe(
      "Conf type c206 -> c2.1 (set by an admin)",
    );
    expect(conf({ before: "c2.1", after: "c206", override: null })).toBe(
      "Conf type override removed (now c206, from the name)",
    );
  });

  it("describes a switch pair's zone being set and removed", () => {
    const set = describeEvent({
      ...ev("SWITCH_PAIR_ZONE_SET"),
      data: { switches: ["leaf-1140", "leaf-1141"], before: null, after: "az1" },
    });
    expect(set).toBe("Switches leaf-1140 + leaf-1141: zone none -> az1");
    const removed = describeEvent({
      ...ev("SWITCH_PAIR_ZONE_REMOVED"),
      data: { switches: ["leaf-1140", "leaf-1141"], before: "az1" },
    });
    expect(removed).toBe("Switches leaf-1140 + leaf-1141: zone removed (was az1)");
  });

  it("covers every written type", () => {
    for (const t of WRITTEN_EVENT_TYPES) {
      expect(describeEvent(ev(t))).not.toBe(t);
    }
  });

  describe("HEALTH_CHANGED reasons", () => {
    const base = { from: "MAJOR", to: "CRITICAL" };
    const reason = (name: string, message: string) => ({
      policy_key: name,
      policy_name: name,
      category: "storage",
      severity: "CRITICAL",
      message,
    });

    it("describes only the transition; reasons are separate sections", () => {
      const d = { ...base, to_reasons: [reason("A", "x"), reason("B", "y")] };
      expect(describeEvent(ev("HEALTH_CHANGED", d))).toBe("MAJOR → CRITICAL");
      expect(healthSections(d).to).toHaveLength(2);
      expect(healthSections(d).from).toBeNull();
    });

    it("reads both sides, falls back to legacy reasons, and has none otherwise", () => {
      const both = healthSections({
        from_reasons: [reason("A", "x")],
        to_reasons: [],
      });
      expect(both.from).toHaveLength(1);
      expect(both.to).toEqual([]);
      expect(healthSections({ reasons: [reason("A", "x")] }).to).toHaveLength(
        1,
      );
      expect(healthSections(base)).toEqual({ from: null, to: null });
    });
  });
});

describe("visibleData", () => {
  it("hides the legacy ticket and matched_rule_id keys without touching the event", () => {
    const e = ev("CLASSIFICATION_CHANGED", {
      to: "UPI",
      ticket: "T",
      matched_rule_id: "r",
    });
    expect(visibleData(e)).toEqual({ to: "UPI" });
    expect(e.data).toHaveProperty("ticket");
  });
});
