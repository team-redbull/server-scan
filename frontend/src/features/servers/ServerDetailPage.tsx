import { useState } from "react";
import { Link, useLocation, useParams } from "react-router";

import { ApiError } from "@/api/client";
import { BmcLink } from "@/components/BmcLink";
import { CopyButton } from "@/components/CopyButton";
import { useCanReadAudit } from "@/features/auth/useAuth";
import { HistoryTab } from "@/features/events/HistoryTab";
import { ConnectivityTab } from "@/features/servers/ConnectivityTab";
import { HardwareTab } from "@/features/servers/HardwareTab";
import { useServerDetailQuery } from "@/features/servers/hooks";
import { NetworkTab } from "@/features/servers/NetworkTab";
import { OverviewTab } from "@/features/servers/OverviewTab";
import { SilentClustersBanner } from "@/features/clusters/SilentClustersBanner";
import { DeleteServerButton } from "@/features/servers/DeleteServerButton";
import { RefreshButton } from "@/features/servers/RefreshButton";
import { inferredGpuModel } from "@/lib/gpuModel";
import type { GpuInfo } from "@/types/server";

/** The header's Model line — a short GPU-derived hint when the chassis
 * never reported one, never written back to `Server.model` itself. */
function modelHint(gpus: GpuInfo[]): string {
  const inferred = inferredGpuModel(gpus);
  return inferred ? `${inferred} (from GPU)` : "—";
}

const TABS = [
  "overview",
  "hardware",
  "network",
  "connectivity",
  "history",
] as const;
type TabId = (typeof TABS)[number];

const TAB_LABELS: Record<TabId, string> = {
  overview: "Overview",
  hardware: "Hardware",
  network: "Network",
  connectivity: "Connectivity",
  history: "History",
};

export function ServerDetailPage() {
  const { id } = useParams<{ id: string }>();
  const location = useLocation();
  const [activeTab, setActiveTab] = useState<TabId>("overview");
  const canReadAudit = useCanReadAudit();
  const tabs = TABS.filter((tab) => tab !== "history" || canReadAudit);

  const { data, isPending, isError, error } = useServerDetailQuery(id ?? "");

  // The inventory row that linked here passes its own URL (filters
  // included) as router state; a direct visit has none, so land on the
  // unfiltered list rather than the sites overview at "/".
  const backTo = (location.state as { from?: string } | null)?.from ?? "/servers";

  return (
    <main className="mx-auto max-w-5xl p-8">
      <Link to={backTo} className="text-sm text-blue-600 hover:underline dark:text-blue-400">
        ← Back to inventory
      </Link>

      {isPending && <p className="mt-4 text-gray-500">Loading server…</p>}

      {isError && (
        <p className="mt-4 rounded border border-red-300 bg-red-50 p-3 text-red-700 dark:border-red-800 dark:bg-red-950 dark:text-red-300">
          {error instanceof ApiError
            ? error.problem.detail
            : error instanceof Error
              ? error.message
              : "Failed to load server."}
        </p>
      )}

      {data && (
        <>
          <div className="mt-4 empty:hidden">
            <SilentClustersBanner
              only={(job) =>
                job.kind === "nodes"
                  ? job.name === data.openshift.cluster_name
                  : job.name === data.openshift.mce_name
              }
            />
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <h1 className="text-2xl font-semibold">{data.name}</h1>
              <CopyButton text={data.name} label="Copy server name" />
            </div>
            <BmcLink host={data.network.bmc.host} serverName={data.name} labeled />
            <RefreshButton server={data} />
            <DeleteServerButton server={data} />
          </div>
          <p className="text-sm text-gray-500">{data.model ?? modelHint(data.hardware.gpus)}</p>
          <p className="text-sm text-gray-500" data-testid="server-type">
            {data.server_type === "vm" ? "VM" : "Physical"}
          </p>

          <div className="mt-6 border-b border-gray-200 dark:border-gray-700">
            <nav className="-mb-px flex gap-4" aria-label="Server detail tabs">
              {tabs.map((tab) => (
                <button
                  key={tab}
                  type="button"
                  onClick={() => {
                    setActiveTab(tab);
                  }}
                  aria-current={activeTab === tab ? "page" : undefined}
                  className={`border-b-2 px-1 py-2 text-sm font-medium ${
                    activeTab === tab
                      ? "border-blue-600 text-blue-600 dark:border-blue-400 dark:text-blue-400"
                      : "border-transparent text-gray-500 hover:text-gray-700 dark:hover:text-gray-300"
                  }`}
                >
                  {TAB_LABELS[tab]}
                </button>
              ))}
            </nav>
          </div>

          <div className="mt-6">
            {activeTab === "overview" && (
              <OverviewTab server={data} />
            )}
            {activeTab === "hardware" && (
              <HardwareTab hardware={data.hardware} unreadFields={data.unread_fields} />
            )}
            {activeTab === "network" && (
              <NetworkTab
                network={data.network}
                osNames={data.nic_os_names}
                unreadFields={data.unread_fields}
              />
            )}
            {activeTab === "connectivity" && (
              <ConnectivityTab
                connectivity={data.connectivity}
                vendor={data.identity.vendor}
                aci={data.aci}
              />
            )}
            {activeTab === "history" && canReadAudit && <HistoryTab serverId={data.id} />}
          </div>
        </>
      )}
    </main>
  );
}
