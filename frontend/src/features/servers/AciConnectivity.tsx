import { formatRelative, formatTimestamp } from "@/lib/datetime";
import type { AciNic, AciNicStatus, ServerAci } from "@/types/server";

const STATUS_LABEL: Record<AciNicStatus, string> = {
  ok: "OK",
  link_down: "Link down",
  unresolved: "Not in fabric",
  interface_error: "Port error",
  vpc_dual_homed: "Dual-homed (VPC)",
  mac_not_learned: "MAC not learned",
};

const STATUS_STYLE: Record<AciNicStatus, string> = {
  ok: "bg-green-100 text-green-800 dark:bg-green-900/40 dark:text-green-300",
  link_down: "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300",
  unresolved: "bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300",
  interface_error: "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300",
  vpc_dual_homed: "bg-blue-100 text-blue-800 dark:bg-blue-900/40 dark:text-blue-300",
  mac_not_learned: "bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300",
};

const STATUS_DOT: Record<AciNicStatus, string> = {
  ok: "bg-green-500",
  link_down: "bg-red-500",
  unresolved: "bg-gray-400",
  interface_error: "bg-amber-500",
  vpc_dual_homed: "bg-blue-500",
  mac_not_learned: "bg-gray-400",
};

interface LeafGroup {
  leaf: string | null;
  leafDn: string | null;
  nics: AciNic[];
}

/** Groups NICs by leaf in first-seen order; a NIC with no leaf goes into a trailing group. */
function groupByLeaf(nics: AciNic[]): LeafGroup[] {
  const groups = new Map<string, LeafGroup>();
  const unresolved: AciNic[] = [];
  for (const nic of nics) {
    if (nic.leaf === null) {
      unresolved.push(nic);
      continue;
    }
    const group = groups.get(nic.leaf);
    if (group) {
      group.nics.push(nic);
    } else {
      groups.set(nic.leaf, { leaf: nic.leaf, leafDn: nic.leaf_dn, nics: [nic] });
    }
  }
  const result = [...groups.values()];
  if (unresolved.length > 0) {
    result.push({ leaf: null, leafDn: null, nics: unresolved });
  }
  return result;
}

export function AciConnectivity({ aci }: { aci: ServerAci | null | undefined }) {
  if (!aci) {
    return (
      <p className="text-gray-500">
        Not scanned yet: the weekly ACI job has not read this server's leaf ports.
      </p>
    );
  }

  const ok = aci.nics.filter(
    (nic) => nic.status === "ok" || nic.status === "vpc_dual_homed",
  ).length;
  const groups = groupByLeaf(aci.nics);
  const rows = Math.max(0, ...groups.map((group) => group.nics.length));
  const leaves = new Set(aci.nics.map((nic) => nic.leaf).filter((leaf) => leaf !== null));

  return (
    <div className="space-y-6">
      <p className="text-sm text-gray-500">
        ACI fabric <span className="font-medium text-gray-300">{aci.fabric ?? "unknown"}</span>
        {" · "}
        {ok}/{aci.nics.length} NICs resolved on {leaves.size} {leaves.size === 1 ? "leaf" : "leaves"}
        {" · "}
        <span title={`Last change found by the weekly ACI job: ${formatTimestamp(aci.observed_at)}`}>
          changed {formatRelative(aci.observed_at)}
        </span>
      </p>

      {aci.nics.length === 0 ? (
        <p className="text-gray-500">Scanned: no NIC with a link was found.</p>
      ) : (
        <div className="grid grid-cols-1 gap-x-4 md:grid-cols-2">
          {groups.map((group) => (
            <LeafCard key={group.leaf ?? "__unresolved__"} group={group} rows={rows} />
          ))}
        </div>
      )}
    </div>
  );
}

/** Cards share their grid rows (subgrid), so the n-th NIC of every leaf starts on the same line. */
function LeafCard({ group, rows }: { group: LeafGroup; rows: number }) {
  return (
    <div
      className="mb-4 grid grid-rows-subgrid gap-y-3 rounded-lg border border-gray-200 p-4 dark:border-gray-700"
      style={{ gridRow: `span ${rows + 1}` }}
      data-testid="leaf-group"
    >
      <div>
        <h3 className="text-sm font-semibold">{group.leaf ?? "Not resolved in the fabric"}</h3>
        {group.leafDn && <p className="text-xs text-gray-500">{group.leafDn}</p>}
      </div>
      <ul className="grid grid-rows-subgrid gap-y-3" style={{ gridRow: `span ${rows}` }}>
        {group.nics.map((nic) => (
          <AciNicItem key={nic.nic_fqdd} nic={nic} />
        ))}
      </ul>
    </div>
  );
}

function AciNicItem({ nic }: { nic: AciNic }) {
  return (
    <li className="rounded border border-gray-100 p-3 text-sm dark:border-gray-800">
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium">
          {nic.nic_fqdd}
          {nic.port && <span className="text-gray-500"> → port {nic.port}</span>}
        </span>
        <AciStatusBadge status={nic.status} />
      </div>
      {nic.stale && nic.leaf && (
        <p className="mt-1 text-xs text-gray-500">
          {nic.status === "mac_not_learned"
            ? "The fabric no longer sees this MAC: last-known switch information shown."
            : "Link down: last-known switch information shown."}
        </p>
      )}
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs text-gray-600 dark:text-gray-400">
        {nic.error && (
          <>
            <dt className="text-gray-400 dark:text-gray-500">Error</dt>
            <dd className="break-words text-amber-700 dark:text-amber-300">{nic.error}</dd>
          </>
        )}
        {nic.switch_port_label && <DetailRow label="Switch port" value={nic.switch_port_label} />}
        {nic.speed && <DetailRow label="Speed" value={nic.speed} />}
        {nic.gbic && <DetailRow label="Optic" value={nic.gbic} />}
        {nic.mode && <DetailRow label="Mode" value={nic.mode} />}
        {nic.aep && <DetailRow label="AEP" value={nic.aep} />}
        {nic.vpc_policy && <DetailRow label="VPC policy" value={nic.vpc_policy} />}
        {nic.static_bindings.length > 0 && (
          <>
            <dt className="text-gray-400 dark:text-gray-500">Static bindings</dt>
            <dd>
              <ul>
                {nic.static_bindings.map((binding) => (
                  <li key={binding} className="break-all">
                    {binding}
                  </li>
                ))}
              </ul>
            </dd>
          </>
        )}
        {nic.lldp && <DetailRow label="LLDP" value={nic.lldp} />}
        {nic.switch_port_mac && <DetailRow label="Switch-port MAC" value={nic.switch_port_mac} />}
        {nic.server_mac && <DetailRow label="NIC MAC" value={nic.server_mac} />}
      </dl>
    </li>
  );
}

function AciStatusBadge({ status }: { status: AciNicStatus }) {
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[status]}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${STATUS_DOT[status]}`} aria-hidden="true" />
      {STATUS_LABEL[status]}
    </span>
  );
}

function DetailRow({ label, value }: { label: string; value: string }) {
  return (
    <>
      <dt className="text-gray-400 dark:text-gray-500">{label}</dt>
      <dd className="break-words">{value}</dd>
    </>
  );
}
