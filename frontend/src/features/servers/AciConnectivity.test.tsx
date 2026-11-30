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
  it.each([null, undefined])("says the server was never scanned when aci is %s", (aci) => {
    render(<AciConnectivity aci={aci} />);
    expect(screen.getByText(/^Not scanned yet/)).toBeInTheDocument();
    expect(screen.queryAllByTestId("leaf-group")).toHaveLength(0);
  });

  it("says no NIC was found for a scan with no NICs", () => {
    render(<AciConnectivity aci={makeAci([])} />);
    expect(screen.getByText("Scanned: no NIC with a link was found.")).toBeInTheDocument();
    expect(screen.queryAllByTestId("leaf-group")).toHaveLength(0);
  });

  it("says when the content last changed, with the full timestamp in the tooltip", () => {
    render(<AciConnectivity aci={makeAci([makeNic()])} />);
    const changed = screen.getByText(/^changed /);
    expect(changed.getAttribute("title")).toMatch(/^Last change found by the weekly ACI job: /);
    expect(screen.queryByText(/scanned/)).not.toBeInTheDocument();
  });

  it("groups NICs by leaf", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({ nic_fqdd: "NIC.Integrated.1-1-1", leaf: "Leaf-101" }),
          makeNic({ nic_fqdd: "NIC.Slot.2-1-1", leaf: "Leaf-102" }),
          makeNic({ nic_fqdd: "NIC.Integrated.1-2-1", leaf: "Leaf-101" }),
        ])}
      />,
    );
    const groups = screen.getAllByTestId("leaf-group");
    expect(groups).toHaveLength(2);
    expect(within(groups[0]!).getByText("Leaf-101")).toBeInTheDocument();
    expect(within(groups[0]!).getAllByRole("listitem")).toHaveLength(2);
    expect(within(groups[1]!).getByText("Leaf-102")).toBeInTheDocument();
  });

  it("puts an unresolved NIC in a trailing group", () => {
    render(
      <AciConnectivity
        aci={makeAci([
          makeNic({ nic_fqdd: "NIC.Slot.3-1-1", leaf: null, leaf_dn: null, status: "unresolved" }),
          makeNic({ nic_fqdd: "NIC.Integrated.1-1-1", leaf: "Leaf-101" }),
        ])}
      />,
    );
    const groups = screen.getAllByTestId("leaf-group");
    expect(groups).toHaveLength(2);
    expect(within(groups[1]!).getByText("Not resolved in the fabric")).toBeInTheDocument();
    expect(within(groups[1]!).getByText("NIC.Slot.3-1-1")).toBeInTheDocument();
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
    expect(screen.getByText("might not be ethernet or might be breakout port")).toBeInTheDocument();
  });

  it("notes a stale NIC shows last-known switch information", () => {
    render(<AciConnectivity aci={makeAci([makeNic({ stale: true, status: "link_down" })])} />);
    expect(screen.getByText("Link down: last-known switch information shown.")).toBeInTheDocument();
  });
});
