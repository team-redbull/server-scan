import { flexRender } from "@tanstack/react-table";
import { useEffect, useMemo, useState } from "react";
import type { SortingState } from "@tanstack/react-table";
// v9's `/legacy` entry point keeps the v8 hook shape (`useReactTable` /
// `createColumnHelper`) — the officially supported migration path, not a
// workaround, so this builds on it rather than the `useTable` + `features` API.
import {
  legacyCreateColumnHelper,
  useLegacyTable,
} from "@tanstack/react-table/legacy";
import type { LegacyColumnDef } from "@tanstack/react-table/legacy";
import { Link, useLocation, useNavigate } from "react-router";

import type { SortableField } from "@/features/inventory/sorting";
import { BmcLink } from "@/components/BmcLink";
import { CopyButton } from "@/components/CopyButton";
import { InstallationBadge } from "@/components/InstallationBadge";
import { ReservationBadge } from "@/components/ReservationBadge";
import { MaintenanceToggle } from "@/features/inventory/MaintenanceToggle";
import { useFillViewport } from "@/lib/useFillViewport";
import { RowRefreshButton } from "@/features/inventory/RowRefreshButton";
import { StateBadge } from "@/components/StateBadge";
import type { HealthSeverity, OpenShiftState } from "@/types/server";
import type { ServerRow } from "@/types/server";
import {
  FIXED_WIDTH,
  canvasMeasure,
  FITTED_COLUMNS,
  fitColumnWidths,
  shrinkToFit,
  fitNameWidth,
  slackPerColumn,
  tableMinWidth,
} from "@/features/inventory/columnWidths";
import type { FittedColumn } from "@/features/inventory/columnWidths";

/**
 * The inventory columns. Name is left-aligned, everything else centred;
 * MCE renders only when a row on the page has one; the Name cell ends in a
 * copy button shown on row hover; BMC opens the vendor's
 * own console in a new tab and renders nothing for a server with no BMC
 * host read; the maintenance switch is the rightmost column and, with
 * BMC, one of only two cells whose click does not open the server. Rows
 * animate nothing — only the background responds to hover.
 *
 * Installation carries two things: the lifecycle state the collectors
 * observed, and — only while a lock is held — which MCE is installing the
 * server (ADR-0035). The second sits under the first rather than replacing
 * it, because a server mid-install is still `AVAILABLE` to the collectors.
 */

/** A left edge on the rows that need attention, nothing on the rest. */
const ROW_ACCENT: Record<HealthSeverity, string> = {
  CRITICAL: "border-l-2 border-l-[var(--color-status-critical)]",
  MAJOR: "border-l-2 border-l-[var(--text-on-major)]",
  WARNING: "border-l-2 border-l-[var(--color-status-warning)]",
  HEALTHY: "border-l-2 border-l-transparent",
  UNKNOWN: "border-l-2 border-l-transparent",
};

/** The cells' font for measuring: `text-sm` (0.875rem) in the page's family. */
function cellFont(): string {
  if (typeof window === "undefined" || navigator.userAgent.includes("jsdom")) {
    return "";
  }
  const root = getComputedStyle(document.documentElement);
  const px = 0.875 * parseFloat(root.fontSize || "16");
  return `400 ${px}px ${root.fontFamily}`;
}
const WRAPPED_COLUMNS = new Set([
  "name",
  "mce_name",
  "cluster_name",
  "model",
]);

interface InventoryTableProps {
  servers: ServerRow[];
  sortField: SortableField;
  sortDesc: boolean;
  onSortChange: (field: SortableField, desc: boolean) => void;
  /** Whether any server in the whole filtered set has an MCE; decided there, not from this page, so paging never adds or drops the column. */
  withMce?: boolean;
  /** Every row in the fleet, unfiltered: the fitted columns are as wide as its longest value, so no sort, page or filter moves them. */
  fleet?: readonly ServerRow[];
  /** Names the active filters in the empty state. */
  emptyMessage?: string;
}

/** The table box never gets shorter than this, even in a short window (the page then scrolls). */

const columnHelper = legacyCreateColumnHelper<ServerRow>();

// Columns have heterogeneous `TValue`; TanStack's docs recommend
// `ColumnDef<TData, any>` for exactly this case — a `TValue=unknown` array
// is rejected by `exactOptionalPropertyTypes` on every column.
function buildColumns(
  withMce: boolean,
  from: string,
): LegacyColumnDef<ServerRow, any>[] {
  return [
    columnHelper.accessor((row) => row, {
      id: "refresh",
      header: () => <span className="sr-only">Fetch now</span>,
      cell: (info) => <RowRefreshButton row={info.getValue<ServerRow>()} />,
      enableSorting: false,
    }),
    columnHelper.accessor("name", {
      id: "name",
      header: "Name",
      cell: (info) => (
        // A real anchor; the row's `onClick` is a convenience on top of it.
        // `state.from` is this page's own URL (filters included), so the
        // detail page's "Back to inventory" returns to the same filtered view.
        <span className="flex min-w-0 items-center gap-1">
          <Link
            to={`/servers/${info.row.original.id}`}
            state={{ from }}
            title={info.getValue()}
            className="min-w-0 font-medium text-[var(--text-primary)] underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-status-info)]"
          >
            {info.getValue()}
          </Link>
          <span className="shrink-0">
            <CopyButton
              text={info.getValue()}
              label={`Copy name of ${info.getValue()}`}
              revealOnRowHover
              compact
            />
          </span>
        </span>
      ),
      enableSorting: true,
    }),
    columnHelper.accessor("bmc_host", {
      id: "bmc_host",
      header: "BMC",
      cell: (info) => {
        const row = info.row.original;
        if (!row.bmc_host) return null;
        return (
          <span className="inline-flex items-center gap-1">
            <BmcLink host={row.bmc_host} serverName={row.name} />
            <CopyButton
              text={row.bmc_host}
              label={`Copy BMC address of ${row.name}`}
              title={`${row.bmc_host} — copy`}
            />
          </span>
        );
      },
      enableSorting: true,
    }),
    columnHelper.accessor("zone", {
      id: "zone",
      header: "Zone",
      cell: (info) => (
        <span className="text-[var(--text-secondary)]">
          {info.getValue<string | null>() ?? "—"}
        </span>
      ),
      enableSorting: true,
    }),
    // Accessor stays on the FIELD: returning the row would sort by object
    // identity. The reservation is read from `row.original` instead, so what is
    // rendered changes without changing what is sorted.
    columnHelper.accessor("openshift_state", {
      id: "openshift_state",
      header: "Installation",
      // UNDER the state badge, not replacing it — a mid-install server is still
      // AVAILABLE to the collectors. ReservationBadge renders nothing when no
      // lock is held, so unaffected rows cost no height. ADR-0035, decision 6.
      cell: (info) => (
        <div className="inline-flex flex-col items-center gap-1">
          <InstallationBadge state={info.getValue<OpenShiftState>()} />
          <ReservationBadge reservation={info.row.original.reservation} />
        </div>
      ),
      enableSorting: true,
    }),
    ...(withMce
      ? [
          columnHelper.accessor("mce_name", {
            id: "mce_name",
            header: "MCE",
            cell: (info) => (
              <span
                className="text-[var(--text-secondary)]"
                title={info.getValue() || undefined}
              >
                {info.getValue() || "—"}
              </span>
            ),
            enableSorting: true,
          }),
        ]
      : []),
    columnHelper.accessor("cluster_name", {
      id: "cluster_name",
      header: "Cluster",
      cell: (info) => (
        <span className="inline-flex max-w-full flex-col items-center gap-1 text-[var(--text-secondary)]">
          <span
            className="min-w-0"
            title={info.getValue() || undefined}
          >
            {info.getValue() || "—"}
          </span>
          {info.row.original.contested_with && (
            <span className="inline-block max-w-full rounded-lg bg-[var(--tint-warning)] px-2 py-0.5 text-xs font-medium [overflow-wrap:anywhere] whitespace-normal text-[var(--text-on-warning)]">
              Contested with {info.row.original.contested_with}
            </span>
          )}
        </span>
      ),
      enableSorting: true,
    }),
    columnHelper.accessor("model", {
      id: "model",
      header: "Model",
      cell: (info) => (
        <span
          className="text-[var(--text-secondary)]"
          title={info.getValue() || undefined}
        >
          {info.getValue() || "—"}
        </span>
      ),
      enableSorting: true,
    }),
    columnHelper.accessor((row) => row, {
      id: "health",
      header: "State",
      cell: (info) => {
        const row = info.getValue<ServerRow>();
        return (
          <StateBadge
            severity={row.health}
            reasons={row.health_reasons}
            reachable={row.reachable}
            maintenance={row.maintenance}
            stale={row.stale}
            lastSeenAt={row.last_seen_at}
            reportedName={row.openshift_reported_name}
          />
        );
      },
      enableSorting: true,
    }),
    // The other cell (besides BMC) whose click does not open the server.
    columnHelper.accessor((row) => row, {
      id: "maintenance",
      header: "Maintenance",
      cell: (info) => <MaintenanceToggle server={info.getValue<ServerRow>()} />,
      enableSorting: false,
    }),
  ];
}

export function InventoryTable({
  servers,
  sortField,
  sortDesc,
  onSortChange,
  emptyMessage,
  withMce: withMceProp,
  fleet,
}: InventoryTableProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const from = `${location.pathname}${location.search}`;
  const sorting: SortingState = [{ id: sortField, desc: sortDesc }];
  const withMce = withMceProp ?? servers.some((server) => server.mce_name);
  const columns = useMemo(() => buildColumns(withMce, from), [withMce, from]);
  const fill = useFillViewport<HTMLDivElement>(servers.length);
  const sizingRows = fleet ?? servers;
  const { fitted, nameWidth } = useMemo(() => {
    const font = cellFont();
    const measure = font ? canvasMeasure(font) : (text: string) => text.length * 7.5;
    return {
      fitted: fitColumnWidths(sizingRows, measure),
      nameWidth: fitNameWidth(sizingRows, measure),
    };
  }, [sizingRows]);
  const [box, setBox] = useState(0);
  useEffect(() => {
    const el = fill.ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => setBox(el.clientWidth));
    observer.observe(el);
    return () => observer.disconnect();
  }, [fill.ref]);
  const ids = columns.map((column) => column.id ?? "");
  const shown = FITTED_COLUMNS.filter((c) => ids.includes(c));
  const fixed = ids.reduce((sum, id) => sum + (FIXED_WIDTH[id] ?? 0), 0);
  const sized = shrinkToFit(fitted, shown, fixed, box);
  const baseWidth = (id: string): number | undefined =>
    FIXED_WIDTH[id] ?? sized[id as FittedColumn];
  // The row's refresh icon stays narrow; it and Name take no share of the spare width.
  const shares = ids.filter((id) => id !== "refresh" && baseWidth(id) !== undefined);
  const others = ids.reduce((sum, id) => sum + (baseWidth(id) ?? 0), 0);
  const slack = slackPerColumn(others, shares.length, nameWidth, box);
  const widthOf = (id: string): number | undefined => {
    const width = baseWidth(id);
    return width !== undefined && shares.includes(id) ? width + slack : width;
  };
  const minWidth = tableMinWidth(
    ids
      .map((id) => baseWidth(id))
      .filter((width): width is number => width !== undefined),
    box,
  );


  const table = useLegacyTable({
    data: servers,
    columns,
    state: { sorting },
    manualSorting: true,
    enableSortingRemoval: false,
    onSortingChange: (updater) => {
      const next = typeof updater === "function" ? updater(sorting) : updater;
      const first = next[0];
      if (!first) {
        return;
      }
      onSortChange(first.id as SortableField, first.desc);
    },
    getRowId: (row) => row.id,
  });

  return (
    // `overflow-auto`, never `overflow-hidden` (clips the row's only control). The table's own scroll
    // box and the sticky header's scroll block; `relative` contains the rows' `sr-only` spans (see
    // .claude/rules/frontend.md).
    <div
      ref={fill.ref}
      style={fill.style}
      className="relative overflow-auto overscroll-contain rounded-[var(--radius-card)] border border-[var(--border-subtle)] bg-[var(--surface-raised)]"
    >
      <table className="w-full table-fixed text-sm" style={{ minWidth }}>
        <thead className="sticky top-0 z-10 bg-[var(--surface-sunken)]">
          {table.getHeaderGroups().map((headerGroup) => (
            <tr key={headerGroup.id}>
              {headerGroup.headers.map((header, index) => (
                <th
                  key={header.id}
                  scope="col"
                  style={{ width: widthOf(header.column.id) }}
                  className={`border-b border-[var(--border-subtle)] px-2 py-2.5 text-xs font-medium tracking-wide text-[var(--text-secondary)] uppercase ${header.column.id === "name" ? "text-left" : "text-center"} ${index === 0 ? "rounded-tl-[var(--radius-card)]" : ""} ${index === headerGroup.headers.length - 1 ? "rounded-tr-[var(--radius-card)]" : ""}`}
                >
                  {header.column.getCanSort() ? (
                    <button
                      type="button"
                      onClick={header.column.getToggleSortingHandler()}
                      // `uppercase` repeated: Tailwind preflight resets
                      // `text-transform` on <button>.
                      className="inline-flex items-center gap-1 rounded-sm uppercase hover:text-[var(--text-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-status-info)]"
                    >
                      {flexRender(
                        header.column.columnDef.header,
                        header.getContext(),
                      )}
                      <span aria-hidden="true" className="text-[0.65rem]">
                        {header.column.getIsSorted() === "asc" && "▲"}
                        {header.column.getIsSorted() === "desc" && "▼"}
                      </span>
                    </button>
                  ) : (
                    flexRender(
                      header.column.columnDef.header,
                      header.getContext(),
                    )
                  )}
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((row) => (
            <tr
              key={row.id}
              onClick={(event) => {
                // Never hijack the anchor's own click or a modified one.
                if (
                  event.defaultPrevented ||
                  event.metaKey ||
                  event.ctrlKey ||
                  event.shiftKey
                ) {
                  return;
                }
                if ((event.target as HTMLElement).closest("a")) {
                  return;
                }
                void navigate(`/servers/${row.original.id}`, {
                  state: { from },
                });
              }}
              className={`group cursor-pointer border-b border-[var(--border-subtle)] transition-colors duration-[var(--duration-instant)] ease-[var(--ease-out-strong)] last:border-b-0 hover:bg-[var(--surface-hover)] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--color-status-info)] ${ROW_ACCENT[row.original.health]}`}
            >
              {row.getVisibleCells().map((cell) => (
                <td
                  key={cell.id}
                  className={`px-2 py-2.5 ${WRAPPED_COLUMNS.has(cell.column.id) ? "[overflow-wrap:anywhere] whitespace-normal" : "whitespace-nowrap"} ${cell.column.id === "name" ? "text-left" : "text-center"}`}
                >
                  {flexRender(cell.column.columnDef.cell, cell.getContext())}
                </td>
              ))}
            </tr>
          ))}
          {servers.length === 0 && (
            <tr>
              <td
                colSpan={columns.length}
                className="px-3 py-12 text-center text-sm text-[var(--text-muted)]"
              >
                {emptyMessage ?? "No servers match the current filters."}
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
