import { describe, expect, it } from "vitest";

import {
  clusterFacets,
  withSeedMce,
  dropdownFacetCounts,
  facetCounts,
  filterRows,
  paginate,
  parseSearch,
  reasonOptions,
  searchRows,
  sortRows,
} from "@/features/inventory/rows";
import type { HealthSeverity, RowHealthReason, ServerRow } from "@/types/server";

function row(overrides: Partial<ServerRow> = {}): ServerRow {
  return {
    id: overrides.name ?? "srv_1",
    name: "srv-1",
    vendor: "dell",
    server_type: "physical",
    model: "R760",
    site_id: "tlv",
    zone: null,
    conf_type: null,
    source_provider: "OPENMANAGE",
    installation_type: "UPI",
    health: "HEALTHY",
    health_reasons: [],
    maintenance: { enabled: false, reason: null },
    reservation: {
      held: false,
      holder: null,
      mce_cluster: null,
      infra_env: null,
      expires_at: null,
    },
    openshift_state: "AVAILABLE",
    cluster_name: null,
    mce_name: null,
    openshift_reported_name: null,
    contested_with: null,
    profile_template_name: null,
    last_seen_at: null,
    stale: false,
    reachable: true,
    serial: "SN1",
    bmc_host: "bmc-1.example",
    macs: ["aa:bb:cc:dd:ee:01"],
    ...overrides,
  };
}

const FLEET = [
  row({ name: "srv-10", cluster_name: "b" }),
  row({
    name: "srv-2",
    vendor: "cisco",
    site_id: null,
    cluster_name: "a",
    stale: true,
  }),
  row({
    name: "srv-1",
    maintenance: { enabled: true, reason: "psu" },
    health: "CRITICAL",
  }),
];

describe("filterRows", () => {
  it("filters by server type and counts each type", () => {
    const rows = [
      row({ name: "phys-1", vendor: "dell" }),
      row({ name: "vm-1", vendor: "kubevirt", server_type: "vm" }),
      row({ name: "vm-2", vendor: "kubevirt", server_type: "vm" }),
    ];
    expect(filterRows(rows, { server_type: ["vm"] }).map((r) => r.name)).toEqual([
      "vm-1",
      "vm-2",
    ]);
    expect(filterRows(rows, { server_type: [] })).toHaveLength(3);
    expect(facetCounts(rows).server_type).toEqual({ physical: 1, vm: 2 });
    expect(
      dropdownFacetCounts(rows, { server_type: ["vm"] }).server_type,
    ).toEqual({ physical: 1, vm: 2 });
  });

  it("matches every set filter and treats blanks as any", () => {
    expect(filterRows(FLEET, { vendor: ["cisco"] }).map((r) => r.name)).toEqual(
      ["srv-2"],
    );
    expect(
      filterRows(FLEET, { vendor: [], maintenance: "only" }).map((r) => r.name),
    ).toEqual(["srv-1"]);
    expect(
      filterRows(FLEET, { maintenance: "exclude" }).map((r) => r.name),
    ).toEqual(["srv-10", "srv-2"]);
    expect(
      filterRows(FLEET, { stale: true, health: ["HEALTHY"] }),
    ).toHaveLength(1);
    expect(filterRows(FLEET, {})).toHaveLength(3);
  });

  describe("several values per dropdown", () => {
    const fleet = [
      row({ name: "dell-a", vendor: "dell", openshift_state: "AVAILABLE" }),
      row({ name: "dell-i", vendor: "dell", openshift_state: "INSTALLED" }),
      row({ name: "hp-a", vendor: "hp", openshift_state: "AVAILABLE" }),
      row({ name: "cisco-a", vendor: "cisco", openshift_state: "AVAILABLE" }),
    ];
    const names = (f: Parameters<typeof filterRows>[1]) =>
      filterRows(fleet, f).map((r) => r.name);

    it("ORs the values of one dropdown", () => {
      expect(names({ vendor: ["dell", "hp"] })).toEqual([
        "dell-a",
        "dell-i",
        "hp-a",
      ]);
    });

    it("ANDs across dropdowns: all Dell and HP that are available", () => {
      expect(
        names({ vendor: ["dell", "hp"], openshift_state: ["AVAILABLE"] }),
      ).toEqual(["dell-a", "hp-a"]);
    });

    it("treats an empty list as all", () => {
      expect(names({ vendor: [], source_provider: [] })).toHaveLength(4);
    });

    it("matches a row with no source against a source filter only if listed", () => {
      const rows = [row({ name: "x", source_provider: null })];
      expect(filterRows(rows, { source_provider: ["OPENMANAGE"] })).toEqual([]);
    });

    it("counts each option over the rows the OTHER filters leave", () => {
      const counts = dropdownFacetCounts(fleet, {
        vendor: ["dell"],
        openshift_state: ["AVAILABLE"],
      });
      // Vendor counts ignore the vendor filter itself: ticking HP would add 1.
      expect(counts.vendor).toEqual({ dell: 1, hp: 1, cisco: 1 });
      // Installation counts ignore the installation filter: Dell has one of each.
      expect(counts.openshift_state).toEqual({ AVAILABLE: 1, INSTALLED: 1 });
      // The total is the fully filtered set.
      expect(counts.total).toBe(1);
    });
  });

  it("keeps the maintenance counts whole, and lets the other counts follow the mode", () => {
    const fleet = [
      row({ name: "a", health: "HEALTHY" }),
      row({
        name: "b",
        health: "HEALTHY",
        maintenance: { enabled: true, reason: "psu" },
      }),
      row({
        name: "c",
        health: "CRITICAL",
        maintenance: { enabled: true, reason: "disk" },
      }),
    ];
    const counts = dropdownFacetCounts(fleet, {
      health: ["HEALTHY"],
      maintenance: "exclude",
    });
    // The Include/Hide/Only control still shows every number it could switch to.
    expect(counts.maintenance).toEqual({ false: 1, true: 1 });
    // Health options follow the mode: with maintenance hidden, CRITICAL has nothing to add.
    expect(counts.health).toEqual({ HEALTHY: 1 });
    expect(counts.total).toBe(1);
  });

  it("a ticked severity means that severity and in service, alone or with other filters", () => {
    const fleet = [
      row({ name: "ok", health: "HEALTHY" }),
      row({
        name: "paused",
        health: "HEALTHY",
        maintenance: { enabled: true, reason: "psu" },
      }),
      row({ name: "bad", health: "CRITICAL" }),
      row({
        name: "bad-paused",
        health: "CRITICAL",
        maintenance: { enabled: true, reason: "disk" },
      }),
      row({
        name: "unk-paused-nyc",
        health: "UNKNOWN",
        site_id: "nyc",
        maintenance: { enabled: true, reason: "fw" },
      }),
      row({ name: "unk-nyc", health: "UNKNOWN", site_id: "nyc" }),
    ];
    const names = (f: Parameters<typeof filterRows>[1]) =>
      filterRows(fleet, f).map((r) => r.name);
    expect(names({ health: ["HEALTHY"] })).toEqual(["ok"]);
    expect(names({ health: ["CRITICAL"] })).toEqual(["bad"]);
    expect(names({ health: ["UNKNOWN"] })).toEqual(["unk-nyc"]);
    // Maintenance ticked too brings them back (and still ANDs with the severity).
    expect(names({ health: ["HEALTHY"], maintenance: "only" })).toEqual([
      "paused",
    ]);
    expect(names({ health: ["CRITICAL"], maintenance: "only" })).toEqual([
      "bad-paused",
    ]);
    // With other filters in the mix the rule is the same.
    expect(names({ health: ["UNKNOWN"], site_id: ["nyc"] })).toEqual([
      "unk-nyc",
    ]);
    expect(
      names({ health: ["UNKNOWN"], site_id: ["nyc"], maintenance: "only" }),
    ).toEqual(["unk-paused-nyc"]);
    // Without a severity nothing changes: the unfiltered list still shows every server.
    expect(names({})).toHaveLength(6);
    expect(names({ health: ["HEALTHY", "CRITICAL"] })).toEqual(["ok", "bad"]);
  });

  it("counts every severity the way the list shows it (in service only)", () => {
    const fleet = [
      row({ name: "bad", health: "CRITICAL" }),
      row({
        name: "bad-paused",
        health: "CRITICAL",
        maintenance: { enabled: true, reason: "disk" },
      }),
      row({
        name: "warn-paused",
        health: "WARNING",
        maintenance: { enabled: true, reason: "fw" },
      }),
    ];
    expect(dropdownFacetCounts(fleet, {}).health).toEqual({ CRITICAL: 1 });
    expect(
      dropdownFacetCounts(fleet, { health: ["CRITICAL"] }).total,
    ).toBe(filterRows(fleet, { health: ["CRITICAL"] }).length);
    expect(dropdownFacetCounts(fleet, { maintenance: "only" }).health).toEqual({
      CRITICAL: 1,
      WARNING: 1,
    });
  });

  it("counts Healthy the way the list shows it, so the number matches the rows", () => {
    const fleet = [
      row({ name: "ok-1", health: "HEALTHY" }),
      row({ name: "ok-2", health: "HEALTHY" }),
      row({
        name: "paused",
        health: "HEALTHY",
        maintenance: { enabled: true, reason: "psu" },
      }),
    ];
    expect(dropdownFacetCounts(fleet, {}).health).toEqual({ HEALTHY: 2 });
    const ticked = dropdownFacetCounts(fleet, { health: ["HEALTHY"] });
    expect(ticked.health).toEqual({ HEALTHY: 2 });
    expect(ticked.total).toBe(
      filterRows(fleet, { health: ["HEALTHY"] }).length,
    );
    expect(dropdownFacetCounts(fleet, { maintenance: "only" }).health).toEqual({
      HEALTHY: 1,
    });
  });

  it("maps the unassigned site to a null site_id", () => {
    expect(
      filterRows(FLEET, { site_id: ["unassigned"] }).map((r) => r.name),
    ).toEqual(["srv-2"]);
    expect(filterRows(FLEET, { site_id: ["tlv"] })).toHaveLength(2);
  });

  it("filters by zone and conf type, with unassigned for none set", () => {
    const fleet = [
      row({ name: "a", zone: "az1", conf_type: "c2" }),
      row({ name: "b", zone: "az2", conf_type: "c2.1" }),
      row({ name: "c", zone: null, conf_type: null }),
      row({ name: "d", zone: "az1", conf_type: "c206" }),
    ];
    const names = (f: Parameters<typeof filterRows>[1]) =>
      filterRows(fleet, f).map((r) => r.name);
    expect(names({ zone: ["az1"] })).toEqual(["a", "d"]);
    expect(names({ zone: ["az1", "az2"] })).toEqual(["a", "b", "d"]);
    expect(names({ zone: ["unassigned"] })).toEqual(["c"]);
    expect(names({ conf_type: ["c2.1"] })).toEqual(["b"]);
    expect(names({ conf_type: ["c2", "unassigned"] })).toEqual(["a", "c"]);
    expect(names({ zone: ["az1"], conf_type: ["c206"] })).toEqual(["d"]);
  });

  it("counts zones and conf types, each over the rows the other filters leave", () => {
    const fleet = [
      row({ name: "a", zone: "az1", conf_type: "c2" }),
      row({ name: "b", zone: "az2", conf_type: "c2" }),
      row({ name: "c", zone: null, conf_type: null }),
    ];
    const all = facetCounts(fleet);
    expect(all.zone).toEqual({ az1: 1, az2: 1, unassigned: 1 });
    expect(all.conf_type).toEqual({ c2: 2, unassigned: 1 });
    const ticked = dropdownFacetCounts(fleet, { zone: ["az1"] });
    expect(ticked.zone).toEqual({ az1: 1, az2: 1, unassigned: 1 });
    expect(ticked.conf_type).toEqual({ c2: 1 });
  });

  it("searches by conf type and zone", () => {
    const fleet = [
      row({ name: "x", conf_type: "c2.1" }),
      row({ name: "y", zone: "az3" }),
    ];
    expect(searchRows(fleet, "c2.1").map((r) => r.name)).toEqual(["x"]);
    expect(searchRows(fleet, "az3").map((r) => r.name)).toEqual(["y"]);
  });

  it("keeps every row sharing a name with another row, and only those", () => {
    const fleet = [
      row({ name: "ocp4-five-compute-06", vendor: "hp" }),
      row({ name: "ocp4-five-compute-06", vendor: "cisco" }),
      row({ name: "ocp4-five-compute-07" }),
    ];
    expect(filterRows(fleet, { duplicate: true }).map((r) => r.vendor)).toEqual(
      ["hp", "cisco"],
    );
  });

  it("still finds a duplicate pair split by another active filter", () => {
    // Filtering by vendor alone would hide one side of the pair; the
    // duplicate count must still be computed over the whole fleet.
    const fleet = [
      row({ name: "ocp4-five-compute-06", vendor: "hp" }),
      row({ name: "ocp4-five-compute-06", vendor: "cisco" }),
    ];
    expect(
      filterRows(fleet, { duplicate: true, vendor: ["hp"] }).map((r) => r.name),
    ).toEqual(["ocp4-five-compute-06"]);
  });

  it("keeps only rows whose membership is contested", () => {
    const fleet = [
      row({ name: "a", contested_with: "mce-b" }),
      row({ name: "b" }),
    ];
    expect(filterRows(fleet, { contested: true }).map((r) => r.name)).toEqual([
      "a",
    ]);
  });

  it("finds nothing when no name repeats", () => {
    expect(filterRows(FLEET, { duplicate: true })).toHaveLength(0);
  });

  it("keeps only rows OpenShift reports under a different name (ADR-0036)", () => {
    const fleet = [
      row({
        name: "ocp-toto-compute-01",
        openshift_reported_name: "ocp-tomer-compute-01",
      }),
      row({ name: "ocp-tlv-compute-02", openshift_reported_name: null }),
    ];
    expect(
      filterRows(fleet, { nameMismatch: true }).map((r) => r.name),
    ).toEqual(["ocp-toto-compute-01"]);
  });

  it("keeps only donors: maintenance whose reason says donor, in any case (ADR-0038)", () => {
    const fleet = [
      row({
        name: "donor-a",
        maintenance: { enabled: true, reason: "DONOR - DIMM B3 bad" },
      }),
      row({
        name: "psu-swap",
        maintenance: { enabled: true, reason: "psu swap" },
      }),
      row({
        name: "was-donor",
        maintenance: { enabled: false, reason: "donor" },
      }),
    ];
    expect(filterRows(fleet, { donor: true }).map((r) => r.name)).toEqual([
      "donor-a",
    ]);
  });
});

describe("searchRows", () => {
  it("finds a server by its ACI leaf name, leaf number or switch-port MAC", () => {
    const rows = [
      row({
        name: "dell-1",
        leaves: ["Leaf-625-F1-P2-R1-U08"],
        aci_macs: ["8c:44:a5:c1:af:50"],
      }),
      row({ name: "dell-2" }),
    ];

    for (const query of ["leaf-625", "625", "8c:44:a5:c1:af:50", "8c44a5c1af50", "/leaf-62\\d/"]) {
      expect(searchRows(rows, query).map((r) => r.name)).toEqual(["dell-1"]);
    }
  });

  it("finds every server connected to a fabric interconnect", () => {
    const rows = [
      row({ name: "cisco-1", fabrics: ["FI-TLV-12"] }),
      row({ name: "cisco-2", fabrics: ["fi-tlv-12", "fi-tlv-13"] }),
      row({ name: "cisco-3", fabrics: ["fi-tlv-120"] }),
      row({ name: "dell-1" }),
    ];

    expect(searchRows(rows, "fi-tlv-12").map((r) => r.name)).toEqual([
      "cisco-1",
      "cisco-2",
      "cisco-3",
    ]);
    expect(searchRows(rows, '"fi-tlv-12"').map((r) => r.name)).toEqual([
      "cisco-1",
      "cisco-2",
    ]);
  });

  it("ignores case in every search form and field", () => {
    const rows = [
      row({ name: "Cisco-1", fabrics: ["FI-TLV-12"], macs: ["AA:BB:CC:00:11:22"] }),
      row({ name: "dell-1" }),
    ];
    for (const query of [
      "fi-tlv-12",
      "Fi-Tlv-12",
      '"fi-TLV-12"',
      "/FI-tlv-\\d+/",
      "CISCO-1",
      "aa:bb:cc:00:11:22",
      "AABBCC001122",
    ]) {
      expect(searchRows(rows, query).map((r) => r.name)).toEqual(["Cisco-1"]);
    }
  });

  it("matches the same fields the API's token search indexes (vendor and site included)", () => {
    expect(searchRows(FLEET, "cisco").map((r) => r.name)).toEqual(["srv-2"]);
    expect(searchRows(FLEET, "tlv")).toHaveLength(2);
    expect(searchRows(FLEET, "upi")).toHaveLength(3);
  });

  it("is a case-insensitive substring over name, model, serial and BMC host", () => {
    expect(searchRows(FLEET, "RV-1").map((r) => r.name)).toEqual([
      "srv-10",
      "srv-1",
    ]);
    expect(searchRows(FLEET, "r76")).toHaveLength(3);
    expect(searchRows(FLEET, "sn1")).toHaveLength(3);
    expect(searchRows(FLEET, "bmc-1.ex")).toHaveLength(3);
    expect(searchRows(FLEET, "   ")).toBe(FLEET);
  });

  describe("explicit syntax", () => {
    const bmcs = [
      "10.0.0.1",
      "10.0.0.10",
      "10.0.0.11",
      "10.0.0.13",
      "10.0.0.17",
    ].map((bmc_host) => row({ name: `srv-${bmc_host}`, bmc_host }));
    const hosts = (query: string) =>
      searchRows(bmcs, query).map((r) => r.bmc_host);

    it("treats plain text as a substring, so 10.0.0.1 also finds .10 to .17", () => {
      expect(hosts("10.0.0.1")).toHaveLength(5);
    });

    it("treats text in quotes as a whole-value match", () => {
      expect(hosts('"10.0.0.1"')).toEqual(["10.0.0.1"]);
      expect(hosts('"10.0.0.1"')).not.toContain("10.0.0.10");
    });

    it("treats text between slashes as a case-insensitive regex", () => {
      expect(hosts(String.raw`/10\.0\.0\.(1|13)$/`)).toEqual([
        "10.0.0.1",
        "10.0.0.13",
      ]);
      expect(hosts(String.raw`/^10\.0\.0\.1[0-3]$/`)).toEqual([
        "10.0.0.10",
        "10.0.0.11",
        "10.0.0.13",
      ]);
      expect(searchRows([row({ name: "OCP-Dell" })], "/^ocp-/")).toHaveLength(
        1,
      );
    });

    it("matches an exact MAC, colon or bare", () => {
      const rows = [row({ macs: ["aa:bb:cc:dd:ee:ff"] })];
      expect(searchRows(rows, '"aa:bb:cc:dd:ee:ff"')).toHaveLength(1);
      expect(searchRows(rows, '"aabbccddeeff"')).toHaveLength(1);
      expect(searchRows(rows, '"aa:bb:cc"')).toHaveLength(0);
    });

    it("reports a bad regex and keeps every row instead of blanking the table", () => {
      expect(parseSearch("/10.0.0.(/").error).toMatch(/invalid regex/i);
      expect(searchRows(bmcs, "/10.0.0.(/")).toHaveLength(5);
      expect(parseSearch(`/${"a".repeat(65)}/`).error).toMatch(
        /longer than 64/,
      );
      expect(parseSearch("/10\\.0/").error).toBeNull();
    });
  });

  it("matches a MAC in colon or bare-hex form", () => {
    const rows = [
      row({ macs: ["aa:bb:cc:dd:ee:ff"] }),
      row({ name: "other", macs: [] }),
    ];
    expect(searchRows(rows, "bb:cc:dd")).toHaveLength(1);
    expect(searchRows(rows, "BBCCDD")).toHaveLength(1);
    expect(searchRows(rows, "aa-bb-cc")).toHaveLength(1);
    expect(searchRows(rows, "zz")).toHaveLength(0);
  });
});

describe("sortRows", () => {
  it("sorts health by severity, worst first when descending", () => {
    const fleet = [
      row({ name: "a", health: "WARNING" }),
      row({ name: "b", health: "CRITICAL" }),
      row({ name: "c", health: "HEALTHY" }),
      row({ name: "d", health: "UNKNOWN" }),
    ];
    expect(sortRows(fleet, "health", true).map((r) => r.health)).toEqual([
      "CRITICAL",
      "WARNING",
      "HEALTHY",
      "UNKNOWN",
    ]);
    expect(sortRows(fleet, "health", false).map((r) => r.health)).toEqual([
      "UNKNOWN",
      "HEALTHY",
      "WARNING",
      "CRITICAL",
    ]);
  });

  it("sorts naturally and does not mutate", () => {
    const sorted = sortRows(FLEET, "name", false).map((r) => r.name);
    expect(sorted).toEqual(["srv-1", "srv-2", "srv-10"]);
    expect(sortRows(FLEET, "name", true).map((r) => r.name)).toEqual([
      "srv-10",
      "srv-2",
      "srv-1",
    ]);
    expect(FLEET[0]?.name).toBe("srv-10");
  });

  it("sorts BMC addresses naturally with servers that have none last", () => {
    const fleet = [
      row({ name: "a", bmc_host: "10.0.0.10" }),
      row({ name: "b", bmc_host: null }),
      row({ name: "c", bmc_host: "10.0.0.2" }),
    ];
    expect(sortRows(fleet, "bmc_host", false).map((r) => r.bmc_host)).toEqual([
      "10.0.0.2",
      "10.0.0.10",
      null,
    ]);
    expect(sortRows(fleet, "bmc_host", true).map((r) => r.bmc_host)).toEqual([
      "10.0.0.10",
      "10.0.0.2",
      null,
    ]);
  });

  it("keeps nulls last in both directions", () => {
    expect(
      sortRows(FLEET, "cluster_name", false).map((r) => r.cluster_name),
    ).toEqual(["a", "b", null]);
    expect(
      sortRows(FLEET, "cluster_name", true).map((r) => r.cluster_name),
    ).toEqual(["b", "a", null]);
  });
});

function reason(
  policy_key: string,
  severity: HealthSeverity,
  policy_name = policy_key,
): RowHealthReason {
  return { policy_key, policy_name, severity, message: `${policy_key} fired` };
}

describe("the Reason filter", () => {
  const gpu = reason("gpu.failed", "CRITICAL", "GPU failed");
  const disk = reason("storage.data_disk_bad_warning", "WARNING", "Data disk degraded");
  const fleet = [
    row({ name: "both", health: "CRITICAL", health_reasons: [gpu, disk] }),
    row({ name: "disk", health: "WARNING", health_reasons: [disk] }),
    row({
      name: "gpu-paused",
      health: "CRITICAL",
      health_reasons: [gpu],
      maintenance: { enabled: true, reason: "rma" },
    }),
    row({ name: "ok" }),
  ];
  const names = (filters: Parameters<typeof filterRows>[1]) =>
    filterRows(fleet, filters).map((r) => r.name);

  it("keeps a row carrying any ticked policy, whatever its overall severity", () => {
    expect(names({ reason: ["storage.data_disk_bad_warning"] })).toEqual([
      "both",
      "disk",
    ]);
    expect(
      names({ reason: ["gpu.failed", "storage.data_disk_bad_warning"] }),
    ).toEqual(["both", "disk"]);
  });

  it("is ANDed with a ticked severity", () => {
    expect(
      names({ reason: ["storage.data_disk_bad_warning"], health: ["WARNING"] }),
    ).toEqual(["disk"]);
  });

  it("hides servers in maintenance unless Maintenance is ticked, like a severity", () => {
    expect(names({ reason: ["gpu.failed"] })).toEqual(["both"]);
    expect(names({ reason: ["gpu.failed"], maintenance: "only" })).toEqual([
      "gpu-paused",
    ]);
  });

  it("counts each option over the other filters, in service, so the number matches the rows", () => {
    expect(dropdownFacetCounts(fleet, {}).reason).toEqual({
      "gpu.failed": 1,
      "storage.data_disk_bad_warning": 2,
    });
    const ticked = dropdownFacetCounts(fleet, { reason: ["gpu.failed"] });
    expect(ticked.reason["storage.data_disk_bad_warning"]).toBe(2);
    expect(ticked.total).toBe(names({ reason: ["gpu.failed"] }).length);
    expect(
      dropdownFacetCounts(fleet, { health: ["WARNING"] }).reason,
    ).toEqual({ "storage.data_disk_bad_warning": 1 });
    expect(
      dropdownFacetCounts(fleet, { maintenance: "only" }).reason,
    ).toEqual({ "gpu.failed": 1 });
  });

  it("counts Maintenance and Health under a ticked reason the way the list shows them", () => {
    const counts = dropdownFacetCounts(fleet, { reason: ["gpu.failed"] });
    expect(counts.maintenance["true"]).toBe(
      names({ reason: ["gpu.failed"], maintenance: "only" }).length,
    );
    expect(counts.health).toEqual({ CRITICAL: 1 });
  });

  it("counts a row once per policy and ignores a reason with no key", () => {
    const twice = row({
      health: "MAJOR",
      health_reasons: [gpu, gpu, reason("", "MAJOR")],
    });
    expect(facetCounts([twice]).reason).toEqual({ "gpu.failed": 1 });
  });
});

describe("reasonOptions", () => {
  it("lists each fired policy once, worst first, then by name", () => {
    const fleet = [
      row({
        health_reasons: [
          reason("storage.data_disk_bad_warning", "WARNING", "Data disk degraded"),
          reason("raid.volume_degraded", "MAJOR", "Virtual drive degraded"),
        ],
      }),
      row({
        health_reasons: [
          reason("bmc.unreachable", "CRITICAL", "BMC unreachable"),
          reason("gpu.failed", "CRITICAL", "GPU failed"),
        ],
      }),
    ];
    expect(reasonOptions(fleet).map((o) => o.name)).toEqual([
      "BMC unreachable",
      "GPU failed",
      "Virtual drive degraded",
      "Data disk degraded",
    ]);
  });

  it("names a key shared by a site override after its most common name (ADR-0005)", () => {
    const fleet = [
      row({ health_reasons: [reason("fabric.down", "WARNING", "Fabric down (lab)")] }),
      row({ health_reasons: [reason("fabric.down", "CRITICAL", "Fabric down")] }),
      row({ health_reasons: [reason("fabric.down", "CRITICAL", "Fabric down")] }),
    ];
    expect(reasonOptions(fleet)).toEqual([
      { key: "fabric.down", name: "Fabric down", severity: "CRITICAL" },
    ]);
  });
});

describe("facetCounts", () => {
  it("counts each dimension, sites included, and omits options matching nothing", () => {
    const facets = facetCounts(FLEET);
    expect(facets.total).toBe(3);
    expect(facets.vendor).toEqual({ dell: 2, cisco: 1 });
    expect(facets.site_id).toEqual({ tlv: 2, unassigned: 1 });
    expect(facets.health).toEqual({ HEALTHY: 2, CRITICAL: 1 });
    expect(facets.maintenance).toEqual({ false: 2, true: 1 });
    expect(facets.stale).toEqual({ false: 2, true: 1 });
    expect(facets.vendor["hp"]).toBeUndefined();
  });
});

describe("paginate", () => {
  it("slices and clamps", () => {
    expect(paginate(FLEET, 1, 2)).toMatchObject({ page: 1, pageCount: 2 });
    expect(paginate(FLEET, 1, 2).items).toHaveLength(2);
    expect(paginate(FLEET, 2, 2).items.map((r) => r.name)).toEqual(["srv-1"]);
    expect(paginate(FLEET, 9, 2).page).toBe(2);
    expect(paginate(FLEET, 0, 2).page).toBe(1);
    expect(paginate([], 3, 2)).toEqual({ items: [], page: 1, pageCount: 1 });
  });
});

const CLUSTERS = [
  row({
    name: "h1",
    mce_name: "mce-a",
    cluster_name: "hosted-1",
    vendor: "dell",
  }),
  row({
    name: "h2",
    mce_name: "mce-a",
    cluster_name: "hosted-1",
    vendor: "cisco",
  }),
  row({ name: "h3", mce_name: "mce-b", cluster_name: "hosted-2" }),
  row({ name: "u1", cluster_name: "upi-1" }),
  row({ name: "i1", mce_name: "mce-a" }),
  row({ name: "free" }),
];

describe("filterRows by mce and cluster", () => {
  it("ORs within a param and ANDs across them and other filters", () => {
    const names = (f: Parameters<typeof filterRows>[1]) =>
      filterRows(CLUSTERS, f).map((r) => r.name);
    expect(names({ mce: ["mce-a"] })).toEqual(["h1", "h2", "i1"]);
    expect(names({ mce: ["mce-a", "mce-b"] })).toEqual([
      "h1",
      "h2",
      "h3",
      "i1",
    ]);
    expect(names({ cluster: ["hosted-2", "upi-1"] })).toEqual(["h3", "u1"]);
    expect(names({ mce: ["mce-a"], cluster: ["hosted-2"] })).toEqual([]);
    expect(names({ mce: ["mce-a"], vendor: ["cisco"] })).toEqual(["h2"]);
    expect(names({ mce: [], cluster: [] })).toHaveLength(6);
  });
});

describe("clusterFacets", () => {
  it("lists every server of a -seed- MCE under it, its own nodes and its hosted clusters", () => {
    const rows = withSeedMce([
      row({ id: "node", cluster_name: "ocp-seed-tlv" }),
      row({ id: "agent", mce_name: "ocp-seed-tlv", cluster_name: "hc-1" }),
    ]);
    const f = clusterFacets(rows, {});
    expect(f.mces.map((o) => [o.name, o.count])).toEqual([["ocp-seed-tlv", 2]]);
    expect(f.hosted.map((o) => o.name)).toEqual(["hc-1"]);
    expect(
      filterRows(rows, { mce: ["ocp-seed-tlv"] }).map((r) => r.id),
    ).toEqual(["node", "agent"]);
  });

  it("shows a -seed- cluster's servers under that MCE with no cluster, whatever their own names", () => {
    const rows = withSeedMce([
      row({ id: "s", cluster_name: "ocp-seed-tlv" }),
      row({ id: "u", name: "ocp-seed-worker-01", cluster_name: "upi-tlv" }),
    ]);
    expect(rows.map((r) => [r.mce_name, r.cluster_name])).toEqual([
      ["ocp-seed-tlv", null],
      [null, "upi-tlv"],
    ]);
    const f = clusterFacets(rows, {});
    expect(f.mces.map((o) => [o.name, o.count])).toEqual([["ocp-seed-tlv", 1]]);
    expect(f.upi.map((o) => o.name)).toEqual(["upi-tlv"]);
  });

  it("reads MCEs, hosted and UPI clusters off the rows, largest first", () => {
    const f = clusterFacets(CLUSTERS, {});
    expect(f.mces.map((o) => [o.name, o.count])).toEqual([
      ["mce-a", 3],
      ["mce-b", 1],
    ]);
    expect(f.hosted.map((o) => [o.name, o.mce, o.count])).toEqual([
      ["hosted-1", "mce-a", 2],
      ["hosted-2", "mce-b", 1],
    ]);
    expect(f.upi.map((o) => [o.name, o.count])).toEqual([["upi-1", 1]]);
  });

  it("counts each list under every other filter and keeps zero-count options", () => {
    const f = clusterFacets(CLUSTERS, {
      mce: ["mce-a"],
      cluster: ["hosted-1"],
    });
    // MCE counts ignore the MCE selection but honour the cluster one.
    expect(f.mces.map((o) => [o.name, o.count])).toEqual([
      ["mce-a", 2],
      ["mce-b", 0],
    ]);
    // Cluster counts ignore the cluster selection but honour the MCE one.
    expect(f.hosted.map((o) => [o.name, o.count])).toEqual([
      ["hosted-1", 2],
      ["hosted-2", 0],
    ]);
    expect(f.upi.map((o) => o.count)).toEqual([0]);
  });

  it("is empty when nothing is in a cluster", () => {
    expect(clusterFacets([row()], {})).toEqual({
      mces: [],
      hosted: [],
      upi: [],
    });
  });
});

describe("clusterFacets ordering", () => {
  it("sorts by server count, then by name", () => {
    const named = (cluster: string, n: number) =>
      Array.from({ length: n }, (_, i) =>
        row({ name: `${cluster}-${i}`, cluster_name: cluster }),
      );
    const f = clusterFacets(
      [...named("b-small", 1), ...named("z-big", 3), ...named("a-small", 1)],
      {},
    );
    expect(f.upi.map((o) => o.name)).toEqual(["z-big", "a-small", "b-small"]);
  });
});

describe("the install lock", () => {
  const RESERVED = row({
    name: "srv-installing",
    reservation: {
      held: true,
      holder: "install-server",
      mce_cluster: "ocp4-mce-alpha",
      infra_env: "dell-r650-tlv-64c-1024gb",
      expires_at: "2026-09-27T12:00:00Z",
    },
  });
  const FLEET_WITH_LOCK = [...FLEET, RESERVED];

  it("filters to only the servers an install is holding", () => {
    // "What is installing right now" should be one click, not a scan of the
    // whole fleet for a badge.
    expect(
      filterRows(FLEET_WITH_LOCK, { reserved: true }).map((r) => r.name),
    ).toEqual(["srv-installing"]);
  });

  it("leaves every row alone when the filter is off", () => {
    expect(filterRows(FLEET_WITH_LOCK, {})).toHaveLength(
      FLEET_WITH_LOCK.length,
    );
  });

  it("finds a server by the MCE it is being installed TO", () => {
    // Not the MCE it already lives in — searching a cluster should surface the
    // machines heading there, which is how a stuck install gets chased down.
    expect(
      filterRows(FLEET_WITH_LOCK, { search: "ocp4-mce-alpha" }).map(
        (r) => r.name,
      ),
    ).toEqual(["srv-installing"]);
  });

  it("does not match an expired lock's MCE", () => {
    // `held` is computed by the API against its own clock, so the browser
    // filters on it rather than comparing dates itself.
    const expired = row({
      name: "srv-was-installing",
      reservation: {
        held: false,
        holder: "install-server",
        mce_cluster: "ocp4-mce-beta",
        infra_env: "x",
        expires_at: "2020-01-01T00:00:00Z",
      },
    });
    expect(filterRows([expired], { reserved: true })).toEqual([]);
  });
});

describe("zone and conf type dropdown counts with another filter active", () => {
  it("counts each over the rows the other filters leave, unassigned included", () => {
    const fleet = [
      row({ name: "a", zone: "az1", conf_type: "c2", vendor: "dell" }),
      row({ name: "b", zone: "az2", conf_type: "c2.1", vendor: "cisco" }),
      row({ name: "c", zone: null, conf_type: null, vendor: "dell" }),
    ];
    const counts = dropdownFacetCounts(fleet, {
      vendor: ["dell"],
      conf_type: ["c2"],
    });
    expect(counts.zone).toEqual({ az1: 1 });
    expect(counts.conf_type).toEqual({ c2: 1, unassigned: 1 });
    expect(counts.total).toBe(1);
  });
});

describe("sorting by zone", () => {
  it("orders az1 to az3 and reverses, with unzoned servers last both ways", () => {
    const rows = [
      row({ name: "none", zone: null }),
      row({ name: "c", zone: "az3" }),
      row({ name: "a", zone: "az1" }),
    ];
    const names = (desc: boolean) => sortRows(rows, "zone", desc).map((r) => r.name);
    expect(names(false)).toEqual(["a", "c", "none"]);
    expect(names(true)).toEqual(["c", "a", "none"]);
  });
});

