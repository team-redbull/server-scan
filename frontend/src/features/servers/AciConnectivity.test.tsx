import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AciConnectivity } from "@/features/servers/AciConnectivity";
import type { AciNic, ServerAci } from "@/types/server";

function makeNic(overrides: Partial<AciNic> = {}): AciNic {
  return {
    nic_fqdd: "NIC.Integrated.1-1-1",
    switch_port_mac: "00:11:22:33:44:55",
    switch_port_label: "eth1/17",
    leaf: "Leaf-101",
    leaf_dn: "topology/pod-1/node-101",
    port: "eth1/17",
    speed: "25G",
    gbic: "SFP-25G-SR-S",
    aep: "AEP-Servers",
    mode: "trunk",
    vpc_policy: null,
    static_bindings: [],
    lldp: null,
    cdp: null,
    stale: false,
    status: "ok",
    error: null,
    ...overrides,
  };
}

function makeAci(nics: AciNic[]): ServerAci {
  return { observed_at: "2026-11-20T06:00:00Z", fabric: "Fabric-A", nics };
}

describe("AciConnectivity", () => {
  it.each([null, undefined])(
    "says the server was never scanned when aci is %s",
    (aci) => {
      render(<AciConnectivity aci={aci} />);
      expect(screen.getByText(/^Not scanned yet/)).toBeInTheDocument();
      expect(screen.queryAllByTestId("leaf-group")).toHaveLength(0);
    },
  );

  it("says no NIC was found for a scan with no NICs", () => {
    render(<AciConnectivity aci={makeAci([])} />);
    expect(
      screen.getByText("Scanned: no NIC with a link was found."),
    ).toBeInTheDocument();
    expect(screen.queryAllByTestId("leaf-group")).toHaveLength(0);
  });

  it("says when the content last changed, with the full timestamp in the tooltip", () => {
    render(<AciConnectivity aci={makeAci([makeNic()])} />);
    const changed = screen.getByText(/^changed /);
    expect(changed.getAttribute("title")).toMatch(
      /^Last change found by the weekly ACI job: /,
    );
    expect(screen.queryByText(/scanned/)).not.toBeInTheDocument();
  });

  function order(nics: AciNic[]): string[] {
    render(<AciConnectivity aci={makeAci(nics)} />);
    return screen
      .getAllByTestId("leaf-group")
      .map(
        (card) => within(card).getAllByRole("listitem")[0]!.textContent ?? "",
      );
  }

  it("shows one card per NIC with the leaf as its heading", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({ nic_fqdd: "NIC.Integrated.1-1-1", leaf: "Leaf-101" }),
          makeNic({ nic_fqdd: "NIC.Slot.2-1-1", leaf: "Leaf-102" }),
        ])}
      />,
    );
    const cards = screen.getAllByTestId("leaf-group");
    expect(cards).toHaveLength(2);
    expect(within(cards[0]!).getByText("Leaf-101")).toBeInTheDocument();
    expect(
      within(cards[0]!).getByText("topology/pod-1/node-101"),
    ).toBeInTheDocument();
    expect(within(cards[1]!).getByText("Leaf-102")).toBeInTheDocument();
  });

  it("orders host NICs by name, then the iDRAC, whatever the leaf or link state", () => {
    const names = order([
      makeNic({ nic_fqdd: "iDRAC.Embedded.1-1", leaf: "Leaf-001" }),
      makeNic({ nic_fqdd: "NIC.Slot.2-1-1", leaf: "Leaf-101" }),
      makeNic({
        nic_fqdd: "NIC.Integrated.1-1-1",
        leaf: null,
        leaf_dn: null,
        status: "link_down",
      }),
      makeNic({ nic_fqdd: "IDRAC.Embedded.1", leaf: "Leaf-002" }),
    ]);
    expect(names.map((text) => text.split(/[ →]/)[0])).toEqual([
      "NIC.Integrated.1-1-1",
      "NIC.Slot.2-1-1",
      "IDRAC.Embedded.1",
      "iDRAC.Embedded.1-1",
    ]);
  });

  it("keeps a down NIC in its place and the iDRAC last with more than two host NICs", () => {
    const names = order([
      makeNic({ nic_fqdd: "iDRAC.Embedded.1" }),
      makeNic({ nic_fqdd: "NIC.Slot.3-1-1" }),
      makeNic({ nic_fqdd: "NIC.Slot.1-1-1", status: "link_down", stale: true }),
      makeNic({ nic_fqdd: "NIC.Slot.2-1-1" }),
    ]);
    expect(names.map((text) => text.split(/[ →]/)[0])).toEqual([
      "NIC.Slot.1-1-1",
      "NIC.Slot.2-1-1",
      "NIC.Slot.3-1-1",
      "iDRAC.Embedded.1",
    ]);
  });

  it("starts the iDRAC card in the first column when the host NICs leave an odd cell", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({ nic_fqdd: "NIC.Slot.1-1-1" }),
          makeNic({ nic_fqdd: "iDRAC.Embedded.1" }),
        ])}
      />,
    );
    const cards = screen.getAllByTestId("leaf-group");
    expect(cards[0]!.className).not.toContain("md:col-start-1");
    expect(cards[1]!.className).toContain("md:col-start-1");
  });

  it("shows a link-down NIC's switch details", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({ stale: true, status: "link_down", aep: "AEP-Last" }),
        ])}
      />,
    );
    expect(screen.getByText("AEP-Last")).toBeInTheDocument();
    expect(screen.getByText("eth1/17")).toBeInTheDocument();
  });

  it("titles a NIC with no leaf as not resolved", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({
            nic_fqdd: "NIC.Slot.3-1-1",
            leaf: null,
            leaf_dn: null,
            status: "unresolved",
          }),
        ])}
      />,
    );
    expect(screen.getByText("Not resolved in the fabric")).toBeInTheDocument();
  });

  it("labels each status", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({ nic_fqdd: "a", status: "ok" }),
          makeNic({ nic_fqdd: "b", status: "link_down" }),
          makeNic({ nic_fqdd: "c", status: "unresolved", leaf: null }),
          makeNic({ nic_fqdd: "d", status: "interface_error" }),
        ])}
      />,
    );
    for (const label of ["OK", "Link down", "Not in fabric", "Port error"]) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
  });

  it("shows the fabric's error text only when there is one", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({
            nic_fqdd: "NIC.Slot.2-1-1",
            status: "interface_error",
            error: "might not be ethernet or might be breakout port",
          }),
          makeNic({ nic_fqdd: "NIC.Integrated.1-1-1" }),
        ])}
      />,
    );
    expect(screen.getAllByText("Error")).toHaveLength(1);
    expect(
      screen.getByText("might not be ethernet or might be breakout port"),
    ).toBeInTheDocument();
  });

  it("notes a stale NIC shows last-known switch information", () => {
    render(
      <AciConnectivity
        aci={makeAci([makeNic({ stale: true, status: "link_down" })])}
      />,
    );
    expect(
      screen.getByText(
        "Link down. The switch details below are from the last reading.",
      ),
    ).toBeInTheDocument();
  });
});
