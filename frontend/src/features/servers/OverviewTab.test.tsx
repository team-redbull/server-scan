import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { OverviewTab } from "@/features/servers/OverviewTab";
import type { ServerDetail, VmHostResponse } from "@/types/server";

function makeServer(overrides: Partial<ServerDetail> = {}): ServerDetail {
  return {
    id: "srv_1",
    name: "ocp-dell-worker-000",
    model: "PowerEdge R6515",
    server_type: "physical",
    profile_template: { name: null, external_id: null },
    identity: {
      vendor: "dell",
      serial: "SN123",
      system_uuid: null,
      nic_macs: [],
    },
    hardware: {
      cpu: { sockets: 2, cores: 32, threads: 64, model: "Xeon Gold 6338" },
      memory: { total_bytes: 0, modules: [] },
      storage: { total_bytes: 0, drives: [] },
      gpus: [],
      power: { psus: [] },
    },
    network: {
      bmc: {
        address_raw: null,
        scheme: null,
        host: null,
        port: null,
        mac: null,
      },
      interfaces: [],
    },
    connectivity: {
      attachments: [],
      facts: {
        fabric_paths_total: 0,
        fabric_paths_up: 0,
        fabric_paths_down: 0,
        fabrics_present: [],
      },
    },
    classification: {
      installation_type: "HOSTED_CLUSTER",
      matched_rule_id: null,
    },
    health: {
      overall: "HEALTHY",
      memory: "HEALTHY",
      storage: "HEALTHY",
      raid: "UNKNOWN",
      network: "HEALTHY",
      connectivity: "HEALTHY",
      power: "HEALTHY",
      gpu: "UNKNOWN",
      bmc: "UNKNOWN",
      name: "UNKNOWN",
      profile: "UNKNOWN",
    },
    maintenance: { enabled: false, reason: null },
    reservation: {
      held: false,
      holder: null,
      mce_cluster: null,
      infra_env: null,
      expires_at: null,
    },
    unread_fields: [],
    nic_os_names: {},
    openshift: {
      lifecycle_state: "AVAILABLE",
      mce_name: null,
      cluster_name: null,
      last_reported_at: null,
      reported_by_agent_id: null,
      reported_name: null,
      contested_with: null,
      contested_name: null,
    },
    vm_host: null,
    tags: [],
    created_at: "2026-08-13T10:00:00Z",
    site_id: "tlv",
    zone: null,
    conf_type: null,
    conf_type_override: null,
    manager_id: "mgr_1",
    source_provider: "UCS_CENTRAL",
    last_seen_at: "2026-08-13T10:00:00Z",
    stale: false,
    reachable: true,
    unreachable_since: null,
    unreachable_reason: null,
    unreachable_detail: null,
    revision: 1,
    updated_at: "2026-08-13T10:00:00Z",
    ...overrides,
  };
}

describe("OverviewTab matched rule", () => {
  it("names the rule and what it matched on", () => {
    render(
      <OverviewTab
        server={makeServer({
          classification: {
            installation_type: "UPI",
            matched_rule_id: "r1",
            matched_rule_name: "Hypershift",
            matched_field: "name",
            matched_pattern: "^ocp4-hypershift",
          },
        })}
      />,
    );
    expect(
      screen.getByText("Hypershift (name ~ ^ocp4-hypershift)"),
    ).toBeInTheDocument();
  });

  it("shows nothing for a legacy classification", () => {
    render(<OverviewTab server={makeServer()} />);
    expect(screen.queryByText("Matched rule")).not.toBeInTheDocument();
  });
});

describe("OverviewTab zone and conf type", () => {
  it("shows a dash for both until something sets them", () => {
    render(<OverviewTab server={makeServer()} />);
    const zone = screen.getByText("Zone").parentElement as HTMLElement;
    const conf = screen.getByText("Conf type").parentElement as HTMLElement;
    expect(within(zone).getByText("—")).toBeInTheDocument();
    expect(within(conf).getByText("—")).toBeInTheDocument();
  });

  it("shows the zone and a conf type read from the name", () => {
    render(
      <OverviewTab server={makeServer({ zone: "az2", conf_type: "c2.1" })} />,
    );
    expect(screen.getByText("az2")).toBeInTheDocument();
    expect(screen.getByText("c2.1")).toBeInTheDocument();
    expect(screen.queryByText(/set by an admin/)).not.toBeInTheDocument();
  });

  it("says when an admin set the conf type", () => {
    render(
      <OverviewTab
        server={makeServer({ conf_type: "c300", conf_type_override: "c300" })}
      />,
    );
    expect(screen.getByText("c300 (set by an admin)")).toBeInTheDocument();
  });
});

describe("OverviewTab unreachable reason", () => {
  it("names a target that is not an iDRAC", () => {
    render(
      <OverviewTab
        server={makeServer({
          reachable: false,
          unreachable_reason: "not_an_idrac",
        })}
      />,
    );

    expect(screen.getByText("Not an iDRAC")).toBeInTheDocument();
  });
});

describe("OverviewTab health breakdown", () => {
  it("says why a category is critical, e.g. a storage total that contradicts the name", () => {
    const server = makeServer({
      health: {
        ...makeServer().health,
        overall: "CRITICAL",
        storage: "CRITICAL",
        reasons: [
          {
            policy_key: "storage.name_capacity_mismatch",
            policy_name: "Storage doesn't match the server's own name",
            category: "storage",
            severity: "CRITICAL",
            message: "5 TB of storage, but the name promises 10 TB",
          },
        ],
      },
    });
    render(<OverviewTab server={server} />);

    const why = screen.getByRole("list", { name: "Why this health" });
    expect(within(why).getByText("Storage")).toBeInTheDocument();
    expect(
      within(why).getByText("5 TB of storage, but the name promises 10 TB"),
    ).toBeInTheDocument();
  });

  it("shows the Name badge only when there is something to compare", () => {
    const { rerender } = render(<OverviewTab server={makeServer()} />);
    const before = screen.getAllByText("Name").length; // the field label of the server's own name

    rerender(
      <OverviewTab
        server={makeServer({
          health: { ...makeServer().health, name: "HEALTHY" },
        })}
      />,
    );
    expect(screen.getAllByText("Name")).toHaveLength(before + 1);
  });

  it("shows no reasons list for a healthy server", () => {
    render(<OverviewTab server={makeServer()} />);

    expect(
      screen.queryByRole("list", { name: "Why this health" }),
    ).not.toBeInTheDocument();
  });

  it("hides the GPU row on a server without GPUs", () => {
    render(<OverviewTab server={makeServer()} />);
    expect(screen.queryByText("GPU")).not.toBeInTheDocument();
  });

  it("shows no BMC, RAID, Connectivity or Power row for a KubeVirt VM, which has none of them", () => {
    const vm = makeServer({
      identity: { ...makeServer().identity, vendor: "kubevirt" },
      source_provider: "KUBEVIRT",
    });
    render(<OverviewTab server={vm} />);

    expect(screen.queryByText("BMC")).not.toBeInTheDocument();
    expect(screen.queryByText("RAID")).not.toBeInTheDocument();
    expect(screen.queryByText("Connectivity")).not.toBeInTheDocument();
    expect(screen.queryByText("Power")).not.toBeInTheDocument();
    expect(screen.getByText("Memory")).toBeInTheDocument();
    expect(screen.queryByText(/profile template|Deployment template/)).not.toBeInTheDocument();
  });

  it("keeps the BMC and RAID rows for a Dell server, where the check ran", () => {
    render(<OverviewTab server={makeServer({ source_provider: "OPENMANAGE" })} />);

    expect(screen.getByText("BMC")).toBeInTheDocument();
    expect(screen.getByText("RAID")).toBeInTheDocument();
    expect(screen.getByText("Power")).toBeInTheDocument();
  });

  it("shows the Profile row and the failed deployment for a Dell server, and no other vendor's", () => {
    const failed = makeServer({
      source_provider: "OPENMANAGE",
      profile_deployment: { last_run_status: 2070, last_run_status_name: "Failed" },
    });
    failed.health.profile = "CRITICAL";
    const { unmount } = render(<OverviewTab server={failed} />);
    expect(screen.getByText("Profile")).toBeInTheDocument();
    expect(screen.getByText("Profile deployment")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    unmount();

    render(<OverviewTab server={makeServer({ source_provider: "UCS_CENTRAL" })} />);
    expect(screen.queryByText("Profile")).not.toBeInTheDocument();
    expect(screen.queryByText("Profile deployment")).not.toBeInTheDocument();
  });
});

describe("OverviewTab model", () => {
  it("shows the chassis's own model when it read one", () => {
    render(<OverviewTab server={makeServer({ model: "PowerEdge R6515" })} />);
    expect(screen.getByText("PowerEdge R6515")).toBeInTheDocument();
    expect(screen.queryByText(/from GPU/)).not.toBeInTheDocument();
  });

  it("shows a labeled GPU-derived hint when the chassis never reported a model", () => {
    const server = makeServer({ model: null });
    server.hardware.gpus = [
      {
        vendor: "NVIDIA",
        model: "NVIDIA A100 80GB",
        serial: null,
        memory_bytes: null,
        health: null,
        health_detail: null,
        pci_address: null,
        firmware_version: null,
        memory_type: null,
        ecc_mode_enabled: null,
        correctable_error_count: null,
        uncorrectable_error_count: null,
        temperature_celsius: null,
        power_watts: null,
      },
    ];

    render(<OverviewTab server={server} />);

    expect(screen.getByText("A100")).toBeInTheDocument();
    expect(screen.getByText("(from GPU)")).toBeInTheDocument();
  });

  it("falls back to a dash when neither the chassis nor a GPU reported a model", () => {
    render(<OverviewTab server={makeServer({ model: null })} />);
    expect(screen.getByText("Model").nextElementSibling).toHaveTextContent("—");
  });
});

describe("OverviewTab maintenance", () => {
  it("says a server is not in maintenance, and offers no way to change that", () => {
    render(<OverviewTab server={makeServer()} />);
    expect(screen.getByText("Not in maintenance")).toBeInTheDocument();
    // Maintenance is switched from the inventory list only.
    expect(
      screen.queryByRole("button", { name: /maintenance/i }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("shows the reason when in maintenance, still with no control", () => {
    render(
      <OverviewTab
        server={makeServer({
          maintenance: { enabled: true, reason: "disk replacement" },
        })}
      />,
    );
    expect(screen.getByText("disk replacement")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /maintenance/i }),
    ).not.toBeInTheDocument();
  });
});

describe("OverviewTab OpenShift membership", () => {
  it("shows a server no cluster holds as available, not as a gap in the data", () => {
    // AVAILABLE is the default; it must never borrow the classification.
    render(<OverviewTab server={makeServer()} />);

    expect(screen.getByText("Available")).toBeInTheDocument();
  });

  it("names the hosted cluster and the MCE that reported it", () => {
    const server = makeServer();
    server.openshift = {
      ...server.openshift,
      lifecycle_state: "INSTALLED",
      mce_name: "mce-tlv",
      cluster_name: "hc-tlv-02",
    };

    render(<OverviewTab server={server} />);

    expect(screen.getByText("Installed")).toBeInTheDocument();
    expect(screen.getByText("hc-tlv-02")).toBeInTheDocument();
    expect(screen.getByText(/mce-tlv/)).toBeInTheDocument();
  });

  it("names a plain cluster without an MCE, which does not manage one", () => {
    const server = makeServer();
    server.openshift = {
      ...server.openshift,
      lifecycle_state: "INSTALLED",
      cluster_name: "upi-tlv",
    };

    render(<OverviewTab server={server} />);

    expect(screen.getByText("Installed")).toBeInTheDocument();
    expect(screen.getByText("upi-tlv")).toBeInTheDocument();
    expect(screen.queryByText(/MCE /)).not.toBeInTheDocument();
  });

  it("shows an unbound agent as held by its MCE, with no cluster name", () => {
    const server = makeServer();
    server.openshift = {
      ...server.openshift,
      lifecycle_state: "INSTALLED_TO_INVENTORY",
      mce_name: "mce-nyc",
    };

    render(<OverviewTab server={server} />);

    expect(screen.getByText("Installed to inventory")).toBeInTheDocument();
    expect(screen.getByText(/mce-nyc/)).toBeInTheDocument();
  });

  it("shows a disagreement with the classification rather than hiding it", () => {
    // A misnamed server is only noticeable when both values are visible.
    const server = makeServer();
    server.classification.installation_type = "UNCLASSIFIED";
    server.openshift = {
      ...server.openshift,
      lifecycle_state: "INSTALLED",
      cluster_name: "hc-nyc-01",
      mce_name: "mce-nyc",
    };

    render(<OverviewTab server={server} />);

    expect(screen.getByText("UNCLASSIFIED")).toBeInTheDocument();
    expect(screen.getByText("Installed")).toBeInTheDocument();
  });

  it("flags a name reported by OpenShift that differs from the inventory name", () => {
    // ADR-0036: a vendor-side rename after install must not hide as silently freed.
    const server = makeServer();
    server.openshift = {
      ...server.openshift,
      lifecycle_state: "INSTALLED",
      cluster_name: "ocp4-tlv",
      reported_name: "ocp-tomer-compute-01",
    };

    render(<OverviewTab server={server} />);

    expect(screen.getByText("Name mismatch")).toBeInTheDocument();
    expect(screen.getByText("ocp-tomer-compute-01")).toBeInTheDocument();
  });

  it("names the other claimant, and the hostname it uses, when a server is contested", () => {
    const server = makeServer();
    server.openshift = {
      ...server.openshift,
      lifecycle_state: "INSTALLED",
      cluster_name: "ocp4-tlv",
      contested_with: "upi-tlv",
      contested_name: "ocp-old-node-07",
    };

    render(<OverviewTab server={server} />);

    expect(screen.getByText("Duplicate server")).toBeInTheDocument();
    expect(screen.getByText("upi-tlv")).toBeInTheDocument();
    expect(screen.getByText("ocp-old-node-07")).toBeInTheDocument();
  });

  it("shows no mismatch chip when the reported name agrees", () => {
    render(<OverviewTab server={makeServer()} />);
    expect(screen.queryByText("Name mismatch")).not.toBeInTheDocument();
  });
});

describe("OverviewTab profile template", () => {
  it("labels it in the collector's own vendor terminology", () => {
    const cases: [string, string][] = [
      ["UCS_CENTRAL", "Service profile template"],
      ["INTERSIGHT", "Server profile template"],
      ["ONEVIEW", "Server profile template"],
      ["OPENMANAGE", "Deployment template"],
    ];
    for (const [sourceProvider, label] of cases) {
      const server = makeServer({
        source_provider: sourceProvider,
        profile_template: {
          name: "worker-profile-tmpl",
          external_id: "tmpl-001",
        },
      });

      const { unmount } = render(<OverviewTab server={server} />);

      expect(screen.getByText(label)).toBeInTheDocument();
      expect(screen.getByText("worker-profile-tmpl")).toBeInTheDocument();
      unmount();
    }
  });

  it("shows a dash rather than hiding the row when the vendor supports templates but none was read", () => {
    const server = makeServer({
      source_provider: "OPENMANAGE",
      profile_template: { name: null, external_id: null },
    });

    render(<OverviewTab server={server} />);

    expect(screen.getByText("Deployment template")).toBeInTheDocument();
  });

  it("omits the row entirely for a standalone server — a bare BMC has no template concept", () => {
    const server = makeServer({
      source_provider: "REDFISH_STANDALONE",
      profile_template: { name: null, external_id: null },
    });

    render(<OverviewTab server={server} />);

    expect(
      screen.queryByText(/profile template|deployment template/i),
    ).not.toBeInTheDocument();
  });

  it("omits the row when the server has no source provider at all", () => {
    const server = makeServer({ source_provider: null });

    render(<OverviewTab server={server} />);

    expect(
      screen.queryByText(/profile template|deployment template/i),
    ).not.toBeInTheDocument();
  });
});

describe("OverviewTab collection status", () => {
  it("shows nothing extra for a reachable server", () => {
    const server = makeServer({ reachable: true, unreachable_since: null });

    render(<OverviewTab server={server} />);

    expect(
      screen.queryByText("Unreachable", { exact: false }),
    ).not.toBeInTheDocument();
  });

  it("flags an unreachable server with how long it has been down", () => {
    const server = makeServer({
      reachable: false,
      unreachable_since: "2026-09-09T10:00:00Z",
    });

    render(<OverviewTab server={server} />);

    expect(screen.getByText(/Unreachable since/)).toBeInTheDocument();
  });

  it("says wrong credentials when the BMC rejected the login", () => {
    const server = makeServer({
      reachable: false,
      unreachable_since: "2026-09-09T10:00:00Z",
      unreachable_reason: "auth_rejected",
    });

    render(<OverviewTab server={server} />);

    expect(screen.getByText(/Wrong credentials since/)).toBeInTheDocument();
  });

  it.each(["UCS_CENTRAL", "INTERSIGHT"])(
    "hides the BMC row for a %s server",
    (provider) => {
      render(
        <OverviewTab server={makeServer({ source_provider: provider })} />,
      );

      expect(screen.queryByText("BMC")).not.toBeInTheDocument();
    },
  );

  it.each(["OPENMANAGE", "ONEVIEW", "REDFISH_STANDALONE"])(
    "keeps the BMC row for a %s server even when it is Unknown",
    (provider) => {
      render(
        <OverviewTab server={makeServer({ source_provider: provider })} />,
      );

      expect(screen.getByText("BMC")).toBeInTheDocument();
    },
  );

  it.each(["UCS_CENTRAL", "UCS_MANAGER", "INTERSIGHT"])(
    "shows the Connectivity row for a %s server",
    (provider) => {
      render(
        <OverviewTab server={makeServer({ source_provider: provider })} />,
      );

      expect(screen.getByText("Connectivity")).toBeInTheDocument();
    },
  );

  it.each(["OPENMANAGE", "ONEVIEW", "REDFISH_STANDALONE"])(
    "hides the Connectivity row for a %s server",
    (provider) => {
      render(
        <OverviewTab server={makeServer({ source_provider: provider })} />,
      );

      expect(screen.queryByText("Connectivity")).not.toBeInTheDocument();
    },
  );

  it("shows the RAID row for the Dell, standalone and UCS collectors only", () => {
    for (const provider of [
      "OPENMANAGE",
      "REDFISH_STANDALONE",
      "UCS_CENTRAL",
      "UCS_MANAGER",
    ]) {
      const view = render(
        <OverviewTab server={makeServer({ source_provider: provider })} />,
      );
      expect(screen.getByText("RAID")).toBeInTheDocument();
      view.unmount();
    }

    for (const provider of ["ONEVIEW", "INTERSIGHT"]) {
      const view = render(
        <OverviewTab server={makeServer({ source_provider: provider })} />,
      );
      expect(screen.queryByText("RAID")).not.toBeInTheDocument();
      view.unmount();
    }
  });

  it("says why RAID is Unknown and which BMC method answered", () => {
    const base = makeServer({ source_provider: "REDFISH_STANDALONE" });
    const server = {
      ...base,
      hardware: {
        ...base.hardware,
        storage: {
          ...base.hardware.storage,
          raid: {
            state: "UNKNOWN" as const,
            method: "redfish_storage",
            bmc: "NVIDIA DGX",
            reason: "software RAID is invisible to the BMC",
          },
        },
      },
    };

    render(<OverviewTab server={server} />);

    expect(
      screen.getByText(/NVIDIA DGX · redfish_storage/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/software RAID is invisible to the BMC/),
    ).toBeInTheDocument();
  });

  it("shows no RAID note when the document predates detection", () => {
    render(
      <OverviewTab
        server={makeServer({ source_provider: "REDFISH_STANDALONE" })}
      />,
    );

    expect(screen.queryByText(/redfish_storage/)).not.toBeInTheDocument();
  });

  it("lists BMC in the health breakdown and leaves CPU out", () => {
    render(
      <OverviewTab server={makeServer({ source_provider: "OPENMANAGE" })} />,
    );

    expect(screen.getByText("BMC")).toBeInTheDocument();
    expect(screen.queryByText("CPU")).not.toBeInTheDocument();
  });

  it("still flags an unreachable server with no known start time", () => {
    const server = makeServer({ reachable: false, unreachable_since: null });

    render(<OverviewTab server={server} />);

    expect(screen.getByText("Unreachable")).toBeInTheDocument();
  });

  it("says which MCE is installing the server, when one is", () => {
    // The detail page spells the target out in full; the inventory row has to
    // fit a table cell and shows the cluster alone.
    render(
      <OverviewTab
        server={makeServer({
          reservation: {
            held: true,
            holder: "install-server",
            mce_cluster: "ocp4-mce-alpha",
            infra_env: "dell-r650-tlv-64c-1024gb",
            expires_at: "2026-09-27T12:00:00Z",
          },
        })}
      />,
    );
    expect(
      screen.getByText("Installing to ocp4-mce-alpha"),
    ).toBeInTheDocument();
  });

  it("shows no install lock on a server nobody is installing", () => {
    render(<OverviewTab server={makeServer()} />);
    expect(screen.queryByText(/Installing to/)).not.toBeInTheDocument();
  });
});

describe("OverviewTab VM host", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function stubVmHost(body: VmHostResponse) {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: () => Promise.resolve(body),
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  function renderWithClient(server: ServerDetail) {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <OverviewTab server={server} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  function makeVm(nodeName: string | null): ServerDetail {
    return makeServer({
      id: "vm_1",
      name: "vm-tlv-01",
      identity: { ...makeServer().identity, vendor: "kubevirt" },
      source_provider: "KUBEVIRT",
      vm_host: { cluster_name: "ocp4-tlv", node_name: nodeName },
    });
  }

  it("shows the node, a link to the host server and its CPU model", async () => {
    const fetchMock = stubVmHost({
      cluster_name: "ocp4-tlv",
      node_name: "worker-3",
      match: "MEMBERSHIP",
      host: {
        id: "srv_host",
        name: "ocp4-tlv-worker-3",
        vendor: "dell",
        model: "PowerEdge R650",
        site_id: "tlv",
        cpu: { sockets: 2, cores: 64, threads: 128, model: "Xeon Gold 6348" },
        memory_total_bytes: 549755813888,
        health: "WARNING",
        maintenance: false,
        cluster_name: "ocp4-tlv",
      },
    });

    renderWithClient(makeVm("worker-3"));

    expect(screen.getByText("Host")).toBeInTheDocument();
    expect(screen.getByText("worker-3")).toBeInTheDocument();
    expect(screen.getByText(/cluster ocp4-tlv/)).toBeInTheDocument();
    const link = await screen.findByRole("link", { name: "ocp4-tlv-worker-3" });
    expect(link).toHaveAttribute("href", "/servers/srv_host");
    expect(screen.getByText(/Xeon Gold 6348/)).toBeInTheDocument();
    expect(screen.queryByText(/matched by name only/)).not.toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      "/api/v1/servers/vm_1/vm-host",
    );
  });

  it("says a host matched by name only is less certain", async () => {
    stubVmHost({
      cluster_name: "ocp4-tlv",
      node_name: "worker-3",
      match: "NAME",
      host: {
        id: "srv_host",
        name: "worker-3",
        vendor: "hp",
        model: null,
        site_id: null,
        cpu: { sockets: 2, cores: 48, threads: 96, model: "EPYC 7443" },
        memory_total_bytes: null,
        health: "HEALTHY",
        maintenance: false,
        cluster_name: null,
      },
    });

    renderWithClient(makeVm("worker-3"));

    expect(await screen.findByText(/matched by name only/)).toBeInTheDocument();
  });

  it("says a stopped VM is not running", async () => {
    const fetchMock = stubVmHost({
      cluster_name: "ocp4-tlv",
      node_name: null,
      match: "NOT_RUNNING",
      host: null,
    });

    renderWithClient(makeVm(null));

    expect(screen.getByText("Not running")).toBeInTheDocument();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("names a node the inventory does not hold", async () => {
    stubVmHost({
      cluster_name: "ocp4-tlv",
      node_name: "worker-9",
      match: "NOT_IN_INVENTORY",
      host: null,
    });

    renderWithClient(makeVm("worker-9"));

    expect(
      await screen.findByText("Node worker-9 is not in the inventory"),
    ).toBeInTheDocument();
  });

  it("keeps the Overview when the lookup fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 500,
        statusText: "Internal Server Error",
        json: () => Promise.resolve({ detail: "boom" }),
        text: () => Promise.resolve("boom"),
      }),
    );

    renderWithClient(makeVm("worker-3"));

    expect(
      await screen.findByText("Could not look up the host"),
    ).toBeInTheDocument();
    expect(screen.getByText("worker-3")).toBeInTheDocument();
    expect(screen.getByText("Memory")).toBeInTheDocument();
  });

  it("never asks for a host, and shows no Host row, for a physical server", () => {
    const fetchMock = stubVmHost({
      cluster_name: null,
      node_name: null,
      match: "NOT_RUNNING",
      host: null,
    });

    renderWithClient(makeServer());

    expect(screen.queryByText("Host")).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
