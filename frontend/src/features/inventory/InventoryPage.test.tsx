import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryRouter, RouterProvider } from "react-router";

import { InventoryPage } from "@/features/inventory/InventoryPage";
import type { ServerRow, ServerRowsResponse } from "@/types/server";

function makeServer(overrides: Partial<ServerRow> = {}): ServerRow {
  return {
    id: "srv_1",
    name: "ocp-dell-worker-001",
    vendor: "dell",
    server_type: "physical",
    model: "PowerEdge R760",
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
    openshift_state: "INSTALLED",
    cluster_name: "ocp4-tlv",
    mce_name: null,
    openshift_reported_name: null,
    contested_with: null,
    profile_template_name: null,
    last_seen_at: "2026-08-12T10:00:00Z",
    stale: false,
    reachable: true,
    serial: "SN001",
    bmc_host: "bmc-001.example",
    macs: ["aa:bb:cc:dd:ee:01"],
    ...overrides,
  };
}

function rowsResponse(items: ServerRow[]): ServerRowsResponse {
  return { items, generated_at: "2026-08-12T10:00:00Z" };
}

/** The pair every facet test uses: one Dell, one Cisco. */
const TWO_VENDORS = [
  makeServer(),
  makeServer({
    id: "srv_2",
    name: "ucs-cisco-worker-002",
    vendor: "cisco",
    model: "UCS C240",
    source_provider: "INTERSIGHT",
    openshift_state: "AVAILABLE",
    cluster_name: null,
  }),
];

/** Every test has to answer `GET /api/v1/sites` for the site filter. */
const SITES_RESPONSE = {
  items: [
    {
      site_id: "tlv",
      name: "Tel Aviv",
      total: 1,
      by_vendor: [],
      by_health: { UNKNOWN: 0, HEALTHY: 1, WARNING: 0, MAJOR: 0, CRITICAL: 0 },
      in_maintenance: 0,
    },
  ],
};

function jsonResponse(body: unknown) {
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve(body),
  });
}

function renderInventoryPage(initialEntry = "/") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const router = createMemoryRouter(
    [{ path: "/", element: <InventoryPage /> }],
    {
      initialEntries: [initialEntry],
    },
  );

  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );

  return { router };
}

function rowNames(): string[] {
  return screen
    .getAllByRole("row")
    .slice(1)
    .map((tr) => within(tr).getAllByRole("cell")[1]?.textContent ?? "");
}

/** Open a multi-select dropdown and tick one option by (a prefix of) its label. */
function pick(field: string, option: RegExp) {
  const button = screen.getByLabelText(field);
  if (button.getAttribute("aria-expanded") !== "true") fireEvent.click(button);
  fireEvent.click(
    within(screen.getByRole("group", { name: `${field} options` })).getByRole(
      "checkbox",
      {
        name: option,
      },
    ),
  );
}

describe("InventoryPage", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  /** Route the sites request to the fixed list, everything else to `handler`. */
  function mockRows(handler: (url: URL) => unknown) {
    fetchMock.mockImplementation((input: string) => {
      const url = new URL(input, "http://localhost");
      if (url.pathname === "/api/v1/sites") {
        return jsonResponse(SITES_RESPONSE);
      }
      return handler(url);
    });
  }

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
    vi.unstubAllGlobals();
  });

  it("renders rows from the mocked API response", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("ocp-dell-worker-001")).toBeInTheDocument();
    });
    expect(screen.getByText("ucs-cisco-worker-002")).toBeInTheDocument();
    expect(screen.getByText("UCS C240")).toBeInTheDocument();
    expect(screen.getAllByText("Healthy")).toHaveLength(3);
    expect(screen.getByText("2 servers")).toBeInTheDocument();
    expect(screen.getByText(/^Updated /)).toBeInTheDocument();
  });

  it("keeps the severity edge on the last row", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({ id: "a", name: "crit-a", health: "CRITICAL" }),
          makeServer({ id: "b", name: "crit-b", health: "CRITICAL" }),
        ]),
      ),
    );

    renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("crit-b")).toBeInTheDocument();
    });
    for (const tr of screen.getAllByRole("row").slice(1)) {
      expect(tr.className).toContain("border-l-[var(--color-status-critical)]");
      expect(tr.className).not.toMatch(/(^|\s)last:border-0(\s|$)/);
    }
  });

  it("links each row's BMC host to its own console, and renders nothing without one", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({ bmc_host: "10.2.3.4" }),
          makeServer({ id: "srv_2", name: "no-bmc-01", bmc_host: null }),
        ]),
      ),
    );

    renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("ocp-dell-worker-001")).toBeInTheDocument();
    });

    const bmcLink = screen.getByRole("link", {
      name: /open bmc console for ocp-dell-worker-001/i,
    });
    expect(bmcLink).toHaveAttribute("href", "https://10.2.3.4");
    expect(bmcLink).toHaveAttribute("target", "_blank");
    expect(
      screen.queryByRole("link", { name: /open bmc console for no-bmc-01/i }),
    ).not.toBeInTheDocument();
  });

  it("shows the cluster as a column, and hides MCE until a row has one", async () => {
    mockRows(() => jsonResponse(rowsResponse([makeServer()])));

    renderInventoryPage();

    await waitFor(() => {
      expect(
        screen.getByRole("columnheader", { name: /cluster/i }),
      ).toBeInTheDocument();
    });
    expect(screen.getAllByText("ocp4-tlv").length).toBeGreaterThan(0);
    expect(
      screen.queryByRole("columnheader", { name: /^mce$/i }),
    ).not.toBeInTheDocument();
  });

  it("shows a Zone column between BMC and Installation, with a dash when unset", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({ id: "srv_z", name: "ocp4-zoned", zone: "az2" }),
          makeServer({ id: "srv_n", name: "ocp4-unzoned", zone: null }),
        ]),
      ),
    );

    renderInventoryPage();

    await screen.findByRole("columnheader", { name: /^zone$/i });
    const headers = screen
      .getAllByRole("columnheader")
      .map((h) => h.textContent?.trim());
    const at = headers.indexOf("Zone");
    expect(headers[at - 1]).toMatch(/^BMC/);
    expect(headers[at + 1]).toMatch(/^Installation/);
    const cell = (name: string) =>
      screen.getByText(name).closest("tr")?.querySelectorAll("td")[at];
    expect(cell("ocp4-zoned")?.textContent).toBe("az2");
    expect(cell("ocp4-unzoned")?.textContent).toBe("—");
  });

  it("shows the MCE column as soon as one row reports one", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer(),
          makeServer({
            id: "srv_mce",
            name: "ocp4-hypershift-tlv-01",
            mce_name: "mce-tlv",
            cluster_name: "hc-tlv-01",
          }),
        ]),
      ),
    );

    renderInventoryPage();

    await waitFor(() => {
      expect(
        screen.getByRole("columnheader", { name: /^mce$/i }),
      ).toBeInTheDocument();
    });
    expect(
      within(screen.getByRole("table")).getByText("mce-tlv"),
    ).toBeInTheDocument();
  });

  it("sorts in place when the Installation header is clicked, and records it in the URL", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    const { router } = renderInventoryPage();

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByRole("button", {
          name: /installation/i,
        }),
      ).toBeInTheDocument();
    });
    expect(rowNames()).toEqual(["ocp-dell-worker-001", "ucs-cisco-worker-002"]);

    fireEvent.click(
      within(screen.getByRole("table")).getByRole("button", {
        name: /installation/i,
      }),
    );

    await waitFor(() => {
      expect(router.state.location.search).toContain("sort=openshift_state");
    });
    // AVAILABLE sorts before INSTALLED.
    expect(rowNames()).toEqual(["ucs-cisco-worker-002", "ocp-dell-worker-001"]);
    expect(
      fetchMock.mock.calls.filter(([input]) => String(input).includes("/rows")),
    ).toHaveLength(1);
  });

  it("sorts by BMC address, naturally, with servers that have none last", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({ id: "srv_a", name: "srv-a", bmc_host: "10.0.0.10" }),
          makeServer({ id: "srv_b", name: "srv-b", bmc_host: "10.0.0.2" }),
          makeServer({ id: "srv_c", name: "srv-c", bmc_host: null }),
        ]),
      ),
    );
    const { router } = renderInventoryPage();
    const header = await screen.findByRole("columnheader", { name: /^bmc/i });

    fireEvent.click(within(header).getByRole("button"));

    await waitFor(() => {
      expect(router.state.location.search).toContain("sort=bmc_host");
    });
    expect(rowNames()).toEqual(["srv-b", "srv-a", "srv-c"]);

    fireEvent.click(within(header).getByRole("button"));

    await waitFor(() => {
      expect(rowNames()).toEqual(["srv-a", "srv-b", "srv-c"]);
    });
  });

  it("lists a BMC address search in address order, unless a sort is chosen", async () => {
    const hosts = [
      ["srv-a", "10.0.0.11"],
      ["srv-b", "10.0.0.1"],
      ["srv-c", "10.0.0.10"],
    ] as const;
    mockRows(() =>
      jsonResponse(
        rowsResponse(
          hosts.map(([name, bmc_host]) =>
            makeServer({ id: name, name, bmc_host }),
          ),
        ),
      ),
    );
    const first = renderInventoryPage("/?search=10.0.0.1");
    await screen.findByRole("columnheader", { name: /^bmc/i });
    await waitFor(() => {
      expect(rowNames()).toEqual(["srv-b", "srv-c", "srv-a"]);
    });
    expect(first.router.state.location.search).not.toContain("sort=");
  });

  it("keeps an explicit sort over the address default", async () => {
    const hosts = [
      ["srv-a", "10.0.0.11"],
      ["srv-b", "10.0.0.1"],
      ["srv-c", "10.0.0.10"],
    ] as const;
    mockRows(() =>
      jsonResponse(
        rowsResponse(
          hosts.map(([name, bmc_host]) =>
            makeServer({ id: name, name, bmc_host }),
          ),
        ),
      ),
    );
    // The page rebuilds the URL from window.location, which a memory router does not move.
    window.history.replaceState(null, "", "/?search=10.0.0.1&sort=name");
    renderInventoryPage("/?search=10.0.0.1&sort=name");
    await screen.findByRole("columnheader", { name: /^bmc/i });
    await waitFor(() => {
      expect(rowNames()).toEqual(["srv-a", "srv-b", "srv-c"]);
    });
  });

  it("keeps the MCE column when the only MCE server is on another page", async () => {
    const many = Array.from({ length: 60 }, (_, i) =>
      makeServer({
        id: `srv_${String(i).padStart(2, "0")}`,
        name: `srv-${String(i).padStart(2, "0")}`,
        mce_name: i === 59 ? "mce-tlv" : null,
      }),
    );
    mockRows(() => jsonResponse(rowsResponse(many)));
    renderInventoryPage();

    await screen.findByRole("columnheader", { name: /^bmc/i });

    expect(
      screen.getByRole("columnheader", { name: /^mce$/i }),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("table")).queryByText("mce-tlv"),
    ).not.toBeInTheDocument();
  });

  it("filters in the browser and updates the URL when a filter changes", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    const { router } = renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("ocp-dell-worker-001")).toBeInTheDocument();
    });

    pick("Vendor", /^cisco/);

    await waitFor(() => {
      expect(router.state.location.search).toContain("vendor=cisco");
    });
    expect(screen.queryByText("ocp-dell-worker-001")).not.toBeInTheDocument();
    expect(screen.getByText("ucs-cisco-worker-002")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 servers")).toBeInTheDocument();
  });

  it("keeps only stale rows when Stale is ticked, and marks stale rows", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({ id: "srv_fresh", name: "fresh-01" }),
          makeServer({
            id: "srv_stale",
            name: "stale-01",
            stale: true,
            last_seen_at: new Date(Date.now() - 20 * 3600 * 1000).toISOString(),
          }),
        ]),
      ),
    );

    const { router } = renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("stale-01")).toBeInTheDocument();
    });
    // The chip marks the stale row even with no filter applied.
    expect(screen.getByText("Stale 20h")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText(/^Stale/));

    await waitFor(() => {
      expect(router.state.location.search).toContain("stale=true");
    });
    expect(screen.queryByText("fresh-01")).not.toBeInTheDocument();
    expect(screen.getByText("stale-01")).toBeInTheDocument();
    // The toggles count only while ticked — no "(21)" on an option nobody chose.
    expect(screen.getByLabelText(/^Stale \(1\)/)).toBeChecked();
    expect(screen.getByRole("button", { name: /^Healthy \d/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("keeps only rows sharing a name when Duplicate Name is ticked", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({
            id: "srv_hp",
            name: "ocp4-five-compute-06",
            vendor: "hp",
          }),
          makeServer({
            id: "srv_cisco",
            name: "ocp4-five-compute-06",
            vendor: "cisco",
          }),
          makeServer({ id: "srv_unique", name: "ocp4-five-compute-07" }),
        ]),
      ),
    );

    const { router } = renderInventoryPage();

    await waitFor(() => {
      expect(screen.getAllByText("ocp4-five-compute-06")).toHaveLength(2);
    });

    fireEvent.click(screen.getByLabelText(/^Duplicate Name/));

    await waitFor(() => {
      expect(router.state.location.search).toContain("duplicate=true");
    });
    expect(screen.getAllByText("ocp4-five-compute-06")).toHaveLength(2);
    expect(screen.queryByText("ocp4-five-compute-07")).not.toBeInTheDocument();
    expect(screen.getByLabelText(/^Duplicate Name \(2\)/)).toBeChecked();
  });

  it("keeps only contested rows when Duplicate Server is ticked", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({ id: "a", name: "srv-a", contested_with: "mce-b" }),
          makeServer({ id: "b", name: "srv-b" }),
        ]),
      ),
    );

    const { router } = renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("srv-b")).toBeInTheDocument();
    });
    expect(screen.getByText("Contested with mce-b")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText(/^Duplicate Server/));

    await waitFor(() => {
      expect(router.state.location.search).toContain("contested=true");
    });
    expect(screen.getByText("srv-a")).toBeInTheDocument();
    expect(screen.queryByText("srv-b")).not.toBeInTheDocument();
    expect(screen.getByLabelText(/^Duplicate Server \(1\)/)).toBeChecked();
  });

  it("keeps only rows OpenShift reports under a different name when Name mismatch is ticked (ADR-0036)", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({
            id: "srv_renamed",
            name: "ocp-toto-compute-01",
            openshift_reported_name: "ocp-tomer-compute-01",
          }),
          makeServer({ id: "srv_agrees", name: "ocp-tlv-compute-02" }),
        ]),
      ),
    );

    const { router } = renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("ocp-toto-compute-01")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByLabelText(/^Name mismatch/));

    await waitFor(() => {
      expect(router.state.location.search).toContain("name_mismatch=true");
    });
    expect(screen.getByText("ocp-toto-compute-01")).toBeInTheDocument();
    expect(screen.queryByText("ocp-tlv-compute-02")).not.toBeInTheDocument();
    expect(screen.getByLabelText(/^Name mismatch \(1\)/)).toBeChecked();
  });

  it("searches by substring across name, serial, BMC host and MAC", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    renderInventoryPage();
    await waitFor(() => {
      expect(screen.getByText("ucs-cisco-worker-002")).toBeInTheDocument();
    });

    fireEvent.change(
      screen.getByPlaceholderText("Search name, serial, MAC, BMC, leaf, FI…"),
      {
        target: { value: "isco" },
      },
    );
    await vi.advanceTimersByTimeAsync(300);

    await waitFor(() => {
      expect(screen.queryByText("ocp-dell-worker-001")).not.toBeInTheDocument();
    });
    expect(screen.getByText("ucs-cisco-worker-002")).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("empties the search box when the URL's search is cleared from outside", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));
    const { router } = renderInventoryPage();
    await waitFor(() => {
      expect(screen.getByText("ucs-cisco-worker-002")).toBeInTheDocument();
    });
    const box = screen.getByPlaceholderText<HTMLInputElement>(
      "Search name, serial, MAC, BMC, leaf, FI…",
    );
    fireEvent.change(box, { target: { value: "isco" } });
    await waitFor(() => {
      expect(router.state.location.search).toContain("search=isco");
    });

    fireEvent.click(screen.getByRole("button", { name: "Clear all" }));

    await waitFor(() => {
      expect(box.value).toBe("");
    });
  });

  it("pages through the sorted set and resets to page 1 when a filter changes", async () => {
    const fleet = Array.from({ length: 51 }, (_, i) =>
      makeServer({ id: `srv_${i}`, name: `srv-${String(i).padStart(3, "0")}` }),
    );
    fleet[50] = makeServer({ id: "srv_50", name: "srv-050", vendor: "cisco" });
    mockRows(() => jsonResponse(rowsResponse(fleet)));

    const { router } = renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("srv-000")).toBeInTheDocument();
    });
    expect(screen.getByText("Page 1 of 2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    expect(screen.queryByText("srv-050")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    await waitFor(() => {
      expect(router.state.location.search).toContain("page=2");
    });
    expect(screen.getByText("srv-050")).toBeInTheDocument();
    expect(screen.getByText("Page 2 of 2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();

    pick("Vendor", /^cisco/);

    await waitFor(() => {
      expect(router.state.location.search).not.toContain("page=");
    });
    expect(screen.getByText("Page 1 of 1")).toBeInTheDocument();
    expect(screen.getByText("srv-050")).toBeInTheDocument();
  });

  it("clamps an out-of-range page in the URL", async () => {
    mockRows(() => jsonResponse(rowsResponse([makeServer()])));

    renderInventoryPage("/?page=7");

    await waitFor(() => {
      expect(screen.getByText("ocp-dell-worker-001")).toBeInTheDocument();
    });
    expect(screen.getByText("Page 1 of 1")).toBeInTheDocument();
  });

  it("shows the API error detail when the request fails", async () => {
    mockRows(() =>
      Promise.resolve({
        ok: false,
        status: 503,
        json: () =>
          Promise.resolve({
            type: "/problems/service-unavailable",
            title: "Service Unavailable",
            status: 503,
            detail: "MongoDB is unreachable",
            instance: "/api/v1/servers/rows",
            code: "SERVICE_UNAVAILABLE",
            request_id: "req_123",
            details: {},
          }),
      }),
    );

    renderInventoryPage();

    await waitFor(() => {
      expect(screen.getByText("MongoDB is unreachable")).toBeInTheDocument();
    });
  });

  it("shows how many servers each filter option would match", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    renderInventoryPage();

    await screen.findByText("ucs-cisco-worker-002");
    fireEvent.click(screen.getByLabelText("Vendor"));
    expect(
      within(screen.getByRole("group", { name: "Vendor options" })).getByRole(
        "checkbox",
        {
          name: "dell 1",
        },
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Source"));
    expect(
      within(screen.getByRole("group", { name: "Source options" })).getByRole(
        "checkbox",
        {
          name: "OpenManage (Dell) 1",
        },
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Healthy 2" }),
    ).toBeInTheDocument();
  });

  it("shows 0 on an option matching nothing, and counts sites", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    renderInventoryPage();

    await screen.findByText("ucs-cisco-worker-002");
    fireEvent.click(screen.getByLabelText("Vendor"));
    expect(
      within(screen.getByRole("group", { name: "Vendor options" })).getByRole(
        "checkbox",
        {
          name: "hp 0",
        },
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Site"));
    expect(
      within(screen.getByRole("group", { name: "Site options" })).getByRole(
        "checkbox",
        {
          name: /^Tel Aviv \d+$/,
        },
      ),
    ).toBeInTheDocument();
  });

  it("counts each option over the other filters, including inside a ticked dropdown", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    renderInventoryPage("/?vendor=cisco");

    // Source honours the vendor filter: only the Cisco source has a server.
    await screen.findByText("ucs-cisco-worker-002");
    fireEvent.click(screen.getByLabelText("Source"));
    const source = within(
      screen.getByRole("group", { name: "Source options" }),
    );
    expect(
      source.getByRole("checkbox", { name: /Intersight.* 1$/ }),
    ).toBeInTheDocument();
    expect(
      source.getByRole("checkbox", { name: /OpenManage.* 0$/ }),
    ).toBeInTheDocument();

    // Vendor ignores its own filter, so ticking Dell as well shows what it would add.
    fireEvent.click(screen.getByLabelText("Vendor"));
    const vendor = within(
      screen.getByRole("group", { name: "Vendor options" }),
    );
    expect(
      vendor.getByRole("checkbox", { name: /^dell 1$/ }),
    ).toBeInTheDocument();
    expect(vendor.getByRole("checkbox", { name: /^cisco 1$/ })).toBeChecked();
  });

  it("shows all Dell and HP that are available: several values in one dropdown, ANDed with the Available pill", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({
            id: "d1",
            name: "dell-installed",
            vendor: "dell",
            openshift_state: "INSTALLED",
          }),
          makeServer({
            id: "d2",
            name: "dell-free",
            vendor: "dell",
            openshift_state: "AVAILABLE",
          }),
          makeServer({
            id: "h1",
            name: "hp-free",
            vendor: "hp",
            openshift_state: "AVAILABLE",
          }),
          makeServer({
            id: "c1",
            name: "cisco-free",
            vendor: "cisco",
            openshift_state: "AVAILABLE",
          }),
        ]),
      ),
    );
    const { router } = renderInventoryPage();
    await screen.findByText("dell-free");
    const mirror = () =>
      window.history.replaceState(null, "", `/${router.state.location.search}`);

    pick("Vendor", /^dell/);
    await waitFor(() => {
      expect(router.state.location.search).toContain("vendor=dell");
    });
    mirror();
    pick("Vendor", /^hp/);
    await waitFor(() => {
      expect(router.state.location.search).toContain("vendor=hp");
    });
    mirror();
    fireEvent.click(screen.getByRole("button", { name: /^Available \d/ }));
    await waitFor(() => {
      expect(router.state.location.search).toContain(
        "openshift_state=AVAILABLE",
      );
    });

    expect(router.state.location.search).toBe(
      "?vendor=dell&vendor=hp&openshift_state=AVAILABLE",
    );
    expect(screen.getByText("dell-free")).toBeInTheDocument();
    expect(screen.getByText("hp-free")).toBeInTheDocument();
    expect(screen.queryByText("dell-installed")).not.toBeInTheDocument();
    expect(screen.queryByText("cisco-free")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Vendor")).toHaveTextContent("dell, hp");
    // The button's × drops that one filter and leaves the others.
    mirror();
    fireEvent.click(
      screen.getByRole("button", { name: "Clear Vendor filter" }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toBe("?openshift_state=AVAILABLE");
    });
  });

  it("opens a bookmarked single-value link as one ticked value", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));

    renderInventoryPage("/?vendor=cisco&health_overall=HEALTHY");

    expect(await screen.findByLabelText("Vendor")).toHaveTextContent("cisco");
    await screen.findByRole("button", { name: /^Healthy \d/ });
    expect(screen.getByRole("button", { name: /^Healthy \d/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("offers a Maintenance pill, ANDed with the severities", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));
    const { router } = renderInventoryPage("/?health_overall=HEALTHY");
    await screen.findByRole("button", { name: /^Maintenance \d/ });
    // The page edits the live location; a memory router does not update it, so mirror it by hand.
    const mirror = () =>
      window.history.replaceState(null, "", `/${router.state.location.search}`);
    mirror();
    expect(
      screen.queryByRole("radiogroup", { name: "Maintenance" }),
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^Maintenance \d/ }));
    await waitFor(() => {
      expect(router.state.location.search).toBe(
        "?health_overall=HEALTHY&maintenance=true",
      );
    });
    expect(
      screen.getByRole("button", { name: /^Maintenance \d/ }),
    ).toHaveAttribute("aria-pressed", "true");
    mirror();

    fireEvent.click(screen.getByRole("button", { name: /^Maintenance \d/ }));
    await waitFor(() => {
      expect(router.state.location.search).toBe("?health_overall=HEALTHY");
    });
  });

  it("filters by a fired policy from the Reason dropdown, listing only policies some row fired", async () => {
    const gpu = {
      severity: "CRITICAL" as const,
      message: "2 of 8 GPUs failed",
      policy_key: "gpu.failed",
      policy_name: "GPU failed",
    };
    const disk = {
      severity: "WARNING" as const,
      message: "1 data disk(s) degraded or failed",
      policy_key: "storage.data_disk_bad_warning",
      policy_name: "Data disk degraded",
    };
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({ health: "CRITICAL", health_reasons: [gpu, disk] }),
          makeServer({
            id: "srv_2",
            name: "ucs-cisco-worker-002",
            health: "WARNING",
            health_reasons: [disk],
          }),
          makeServer({ id: "srv_3", name: "healthy-003" }),
        ]),
      ),
    );
    const { router } = renderInventoryPage("/");
    await screen.findByText("healthy-003");
    window.history.replaceState(null, "", "/");

    fireEvent.click(screen.getByLabelText("Reason"));
    const options = within(
      screen.getByRole("group", { name: "Reason options" }),
    ).getAllByRole("checkbox");
    // Most servers first, whatever the severity.
    expect(options.map((o) => o.closest("label")?.textContent)).toEqual([
      "Data disk degraded 2",
      "GPU failed 1",
    ]);

    pick("Reason", /^GPU failed/);
    await waitFor(() => {
      expect(router.state.location.search).toBe("?reason=gpu.failed");
    });
    expect(screen.queryByText("ucs-cisco-worker-002")).not.toBeInTheDocument();
    expect(screen.queryByText("healthy-003")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Clear Reason filter" }),
    ).toBeInTheDocument();
  });

  it("has a Type dropdown, and a server_type link filters and shows a removable chip", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer(),
          makeServer({
            id: "srv_vm",
            name: "kv-vm-001",
            vendor: "kubevirt",
            server_type: "vm",
          }),
        ]),
      ),
    );
    renderInventoryPage("/?server_type=vm");
    await screen.findByText("kv-vm-001");
    expect(document.getElementById("filter-type")).toBeInTheDocument();
    expect(screen.queryByText("ocp-dell-worker-001")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Clear Type filter" }),
    ).toBeInTheDocument();
  });

  it("shows only the servers in maintenance when Maintenance alone is ticked", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({
            id: "a",
            name: "in-maint",
            maintenance: { enabled: true, reason: "disk" },
          }),
          makeServer({ id: "b", name: "not-in-maint" }),
        ]),
      ),
    );
    renderInventoryPage("/?maintenance=true");

    expect(await screen.findByText("in-maint")).toBeInTheDocument();
    expect(screen.queryByText("not-in-maint")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /^Maintenance \d/ }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("Maintenance plus a severity shows that severity's servers that are in maintenance", async () => {
    const inMaint = { enabled: true, reason: "disk" };
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({
            id: "a",
            name: "crit-in-maint",
            health: "CRITICAL",
            maintenance: inMaint,
          }),
          makeServer({ id: "b", name: "crit-live", health: "CRITICAL" }),
          makeServer({
            id: "c",
            name: "ok-in-maint",
            health: "HEALTHY",
            maintenance: inMaint,
          }),
        ]),
      ),
    );
    renderInventoryPage("/?maintenance=true&health_overall=CRITICAL");

    expect(await screen.findByText("crit-in-maint")).toBeInTheDocument();
    expect(screen.queryByText("crit-live")).not.toBeInTheDocument();
    expect(screen.queryByText("ok-in-maint")).not.toBeInTheDocument();
  });

  it("reads the old maintenance=true link (the Sites card) as Maintenance ticked, severities untouched", async () => {
    mockRows(() => jsonResponse(rowsResponse(TWO_VENDORS)));
    renderInventoryPage("/?maintenance=true&health_overall=CRITICAL");

    await screen.findByRole("button", { name: /^Maintenance \d/ });
    for (const name of [/^Maintenance \d/, /^Critical \d/]) {
      expect(screen.getByRole("button", { name })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    }
  });

  it("asks why before putting a server into maintenance, and sends the reason", async () => {
    // Stateful like the real API: once PUT, the fleet reports the maintenance.
    let inMaintenance = false;
    mockRows((url) => {
      if (url.pathname === "/api/v1/servers/srv_1/maintenance") {
        inMaintenance = true;
      }
      const server = makeServer({
        maintenance: {
          enabled: inMaintenance,
          reason: inMaintenance ? "Replacing PSU 2" : null,
        },
      });
      return jsonResponse(
        url.pathname.endsWith("/rows") ? rowsResponse([server]) : server,
      );
    });

    const { router } = renderInventoryPage();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Put ocp-dell-worker-001 into maintenance",
      }),
    );

    const card = screen.getByRole("dialog");
    expect(
      (fetchMock.mock.calls as [string, RequestInit | undefined][]).some(
        ([, init]) => init?.method === "PUT",
      ),
    ).toBe(false);

    fireEvent.change(
      within(card).getByLabelText(/why is it going into maintenance/i),
      {
        target: { value: "  Replacing PSU 2  " },
      },
    );
    fireEvent.click(
      within(card).getByRole("button", { name: "Start maintenance" }),
    );

    await waitFor(() => {
      const put = (
        fetchMock.mock.calls as [string, RequestInit | undefined][]
      ).find(
        ([input, init]) =>
          init?.method === "PUT" &&
          input.endsWith("/api/v1/servers/srv_1/maintenance"),
      );
      expect(put).toBeDefined();
      expect(JSON.parse(put?.[1]?.body as string)).toEqual({
        reason: "Replacing PSU 2",
      });
    });
    // The row is patched from the response before any refetch lands.
    expect(
      await screen.findByRole("button", {
        name: "End maintenance on ocp-dell-worker-001",
      }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/");
  });

  it("cancels the maintenance card without writing anything", async () => {
    mockRows(() => jsonResponse(rowsResponse([makeServer()])));

    renderInventoryPage();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Put ocp-dell-worker-001 into maintenance",
      }),
    );
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Cancel",
      }),
    );

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(
      (fetchMock.mock.calls as [string, RequestInit | undefined][]).some(
        ([, init]) => init?.method === "PUT",
      ),
    ).toBe(false);
  });

  it("ends maintenance in one click, with no card", async () => {
    mockRows((url) =>
      url.pathname === "/api/v1/servers/srv_1/maintenance"
        ? jsonResponse(makeServer())
        : jsonResponse(
            rowsResponse([
              makeServer({
                maintenance: { enabled: true, reason: "disk swap" },
              }),
            ]),
          ),
    );

    renderInventoryPage();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "End maintenance on ocp-dell-worker-001",
      }),
    );

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => {
      const del = (
        fetchMock.mock.calls as [string, RequestInit | undefined][]
      ).find(
        ([input, init]) =>
          init?.method === "DELETE" &&
          input.endsWith("/api/v1/servers/srv_1/maintenance"),
      );
      expect(del).toBeDefined();
    });
  });
  it("filters by MCE and cluster from the sidebar, keeps them in the URL, and removes them from the chips", async () => {
    mockRows(() =>
      jsonResponse(
        rowsResponse([
          makeServer({
            id: "a",
            name: "srv-a",
            mce_name: "mce-a",
            cluster_name: "hosted-1",
            installation_type: "HOSTED_CLUSTER",
          }),
          makeServer({
            id: "b",
            name: "srv-b",
            mce_name: "mce-b",
            cluster_name: "hosted-2",
            installation_type: "HOSTED_CLUSTER",
          }),
          makeServer({
            id: "c",
            name: "srv-c",
            mce_name: null,
            cluster_name: "upi-1",
          }),
        ]),
      ),
    );

    const { router } = renderInventoryPage();
    await waitFor(() => {
      expect(screen.getByText("srv-a")).toBeInTheDocument();
    });

    const sidebar = screen.getByRole("complementary", {
      name: "Cluster filters",
    });
    expect(
      within(sidebar).getByRole("region", { name: "MCE" }),
    ).toBeInTheDocument();
    expect(
      within(sidebar).getByRole("region", { name: "Hosted clusters" }),
    ).toBeInTheDocument();
    expect(
      within(sidebar).getByRole("region", { name: "UPI clusters" }),
    ).toBeInTheDocument();

    const mces = within(within(sidebar).getByRole("region", { name: "MCE" }));
    fireEvent.click(mces.getByRole("checkbox", { name: /mce-a/ }));
    await waitFor(() => {
      expect(rowNames()).toEqual(["srv-a"]);
    });
    expect(router.state.location.search).toBe("?mce=mce-a");

    // The page reads the live window.location, which a memory router never touches.
    window.history.replaceState(null, "", `/${router.state.location.search}`);
    fireEvent.click(mces.getByRole("checkbox", { name: /mce-b/ }));
    await waitFor(() => {
      expect(rowNames()).toEqual(["srv-a", "srv-b"]);
    });

    window.history.replaceState(null, "", `/${router.state.location.search}`);
    fireEvent.click(screen.getByRole("button", { name: /^MCE mce-a/ }));
    await waitFor(() => {
      expect(router.state.location.search).toBe("?mce=mce-b");
    });
    window.history.replaceState(null, "", `/${router.state.location.search}`);

    fireEvent.click(within(sidebar).getByRole("checkbox", { name: /upi-1/ }));
    await waitFor(() => {
      expect(
        screen.getByText(/No servers match: MCE mce-b, Cluster upi-1/),
      ).toBeInTheDocument();
    });
    window.history.replaceState(null, "", "/");
  });
});
