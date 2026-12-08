import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import { ApiError } from "@/api/client";
import {
  SORTABLE_FIELDS,
  defaultSortField,
} from "@/features/inventory/sorting";
import type { SortableField } from "@/features/inventory/sorting";
import { ClusterSidebar } from "@/features/inventory/ClusterSidebar";
import { downloadXlsx, rowsToXlsx } from "@/features/inventory/xlsxExport";
import { InventoryTable } from "@/features/inventory/InventoryTable";
import { MultiSelect } from "@/features/inventory/MultiSelect";
import type { MultiSelectOption } from "@/features/inventory/MultiSelect";
import {
  SERVER_TYPES,
  siteOptions,
  SOURCE_PROVIDERS,
  UNASSIGNED_SITE_ID,
  VENDORS,
  ZONES,
} from "@/api/sites";
import { useLocalToday, useServerRowsQuery } from "@/features/inventory/hooks";
import {
  clusterFacets,
  dropdownFacetCounts,
  filterRows,
  paginate,
  parseSearch,
  reasonOptions,
  WARRANTY_LABELS,
  withSeedMce,
  withWarrantyStatus,
  sortRows,
} from "@/features/inventory/rows";
import type { RowFilters } from "@/features/inventory/rows";
import { useSitesQuery } from "@/features/sites/hooks";
import { formatTimestamp } from "@/lib/datetime";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import type { WarrantyStatus } from "@/types/server";

const INSTALLATION_TYPES = [
  "HOSTED_CLUSTER",
  "MCE",
  "UPI",
  "UNCLASSIFIED",
] as const;
const OPENSHIFT_STATES = [
  {
    value: "INSTALLED",
    label: "Installed",
    color: "var(--color-status-critical)",
  },
  {
    value: "INSTALLED_TO_INVENTORY",
    label: "In inventory",
    color: "var(--color-status-info)",
  },
  {
    value: "AVAILABLE",
    label: "Available",
    color: "var(--color-status-healthy)",
  },
] as const;
/** `maintenance=true` keeps only servers in maintenance (the Sites cards and older links use it);
 * `maintenance=exclude` in a URL still hides them, though no control sets it. */
type MaintenanceMode = "include" | "exclude" | "only";
const BUTTON_CLASS =
  "rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:border-[var(--border-strong)] disabled:cursor-not-allowed disabled:opacity-50";

/** The one-click health pills, worst first, with their dot colour. */
const HEALTH_PILLS = [
  ["CRITICAL", "Critical", "var(--color-status-critical)"],
  ["MAJOR", "Major", "oklch(0.64 0.19 45)"],
  ["WARNING", "Warning", "var(--color-status-warning)"],
  ["UNKNOWN", "Unknown", "var(--color-status-unknown)"],
  ["HEALTHY", "Healthy", "var(--color-status-healthy)"],
] as const;

const PAGE_SIZE = 50;

function isSortableField(value: string): value is SortableField {
  return (SORTABLE_FIELDS as readonly string[]).includes(value);
}

/** A one-click filter with its count; pressed while it is applied. */
function Pill({
  label,
  color,
  count,
  pressed,
  onClick,
}: {
  label: string;
  color: string;
  count: number | undefined;
  pressed: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      className={`flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs text-[var(--text-primary)] ${pressed ? "border-[var(--color-status-info)] bg-[var(--surface-hover)]" : "border-[var(--border-subtle)] bg-[var(--surface-raised)] hover:border-[var(--border-strong)]"}`}
    >
      <span
        aria-hidden="true"
        className="size-2 rounded-full"
        style={{ background: color }}
      />
      {label} <span className="tabular text-[var(--text-muted)]">{count}</span>
    </button>
  );
}

/** A value's text in a dropdown or chip: "unassigned" reads "Unassigned". */
function optionLabel(value: string): string {
  return value === UNASSIGNED_SITE_ID ? "Unassigned" : value;
}

/**
 * Dropdown options for a value-or-unassigned dimension: every known value, then "Unassigned".
 *
 * Args:
 *   values (string[]): The known values, in the order to show them.
 *   counts (Record<string, number> | undefined): Rows per value; undefined while loading.
 *   selected (string[]): Ticked values, kept visible even if no row carries them now.
 *
 * Returns:
 *   { value: string; label: string; count: number | undefined }[]: The options.
 */
function optionChoices(
  values: string[],
  counts: Record<string, number> | undefined,
  selected: string[],
): { value: string; label: string; count: number | undefined }[] {
  const known = [
    ...new Set([
      ...values,
      ...selected.filter((v) => v !== UNASSIGNED_SITE_ID),
    ]),
  ];
  return [...known, UNASSIGNED_SITE_ID].map((value) => ({
    value,
    label: optionLabel(value),
    count: counts ? (counts[value] ?? 0) : undefined,
  }));
}

/** The inventory table. All filter and pagination state lives in the URL,
 * so refresh and back both land where the user was — a project requirement.
 * The fleet arrives whole and is filtered, sorted and paged here (ADR-0033). */
export function InventoryPage() {
  const [searchParams, setSearchParams] = useSearchParams();

  const sites = siteOptions(useSitesQuery().data?.items);

  const urlSearch = searchParams.get("search") ?? "";
  const [searchInput, setSearchInput] = useState(urlSearch);
  const debouncedSearch = useDebouncedValue(searchInput, 300);
  const lastWrittenSearch = useRef(urlSearch);

  /* The box owns its text; the URL follows it after the debounce. A box
   * controlled by the URL goes through an async router round trip per key,
   * which reset the caret to the end and dropped fast keystrokes. */
  useEffect(() => {
    if (urlSearch !== lastWrittenSearch.current) {
      lastWrittenSearch.current = urlSearch;
      setSearchInput(urlSearch);
    }
  }, [urlSearch]);

  useEffect(() => {
    const live = new URLSearchParams(window.location.search).get("search");
    if ((live ?? "") === debouncedSearch) return;
    lastWrittenSearch.current = debouncedSearch;
    updateFilters({ search: debouncedSearch });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fire only when the debounced text changes
  }, [debouncedSearch]);

  const searchBox = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const slash = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement;
      if (event.key !== "/" || target.closest("input, textarea, select"))
        return;
      event.preventDefault();
      searchBox.current?.focus();
    };
    document.addEventListener("keydown", slash);
    return () => {
      document.removeEventListener("keydown", slash);
    };
  }, []);

  // Repeated params (`?vendor=dell&vendor=hp`); a single `?vendor=dell` link is one value.
  const vendors = useMemo(() => searchParams.getAll("vendor"), [searchParams]);
  const serverTypes = useMemo(
    () => searchParams.getAll("server_type"),
    [searchParams],
  );
  const siteIds = useMemo(() => searchParams.getAll("site_id"), [searchParams]);
  const zoneSel = useMemo(() => searchParams.getAll("zone"), [searchParams]);
  const confTypeSel = useMemo(
    () => searchParams.getAll("conf_type"),
    [searchParams],
  );
  const installationTypes = useMemo(
    () => searchParams.getAll("installation_type"),
    [searchParams],
  );
  const openshiftStates = useMemo(
    () => searchParams.getAll("openshift_state"),
    [searchParams],
  );
  const sourceProviders = useMemo(
    () => searchParams.getAll("source_provider"),
    [searchParams],
  );
  const maintenanceParam = searchParams.get("maintenance");
  const maintenanceMode: MaintenanceMode =
    maintenanceParam === "true" || maintenanceParam === "only"
      ? "only"
      : maintenanceParam === "exclude"
        ? "exclude"
        : "include";
  const healthSeverities = useMemo(
    () => searchParams.getAll("health_overall"),
    [searchParams],
  );
  const reasonKeys = useMemo(
    () => searchParams.getAll("reason"),
    [searchParams],
  );
  const warrantySel = useMemo(
    () => searchParams.getAll("warranty"),
    [searchParams],
  );
  const staleOnly = searchParams.get("stale") === "true";
  const duplicateOnly = searchParams.get("duplicate") === "true";
  const contestedOnly = searchParams.get("contested") === "true";
  const nameMismatchOnly = searchParams.get("name_mismatch") === "true";
  const donorOnly = searchParams.get("donor") === "true";
  const sortParam = searchParams.get("sort") ?? "";
  const sortField: SortableField = isSortableField(sortParam)
    ? sortParam
    : defaultSortField(urlSearch);
  const sortDesc = searchParams.get("sort_desc") === "true";
  const pageParam = Number(searchParams.get("page") ?? "1");
  const mceSel = useMemo(() => searchParams.getAll("mce"), [searchParams]);
  const clusterSel = useMemo(
    () => searchParams.getAll("cluster"),
    [searchParams],
  );

  const filters: RowFilters = useMemo(() => {
    // Built incrementally: `exactOptionalPropertyTypes` forbids assigning
    // `undefined` to an optional property outright.
    const next: RowFilters = {};
    if (debouncedSearch) next.search = debouncedSearch;
    if (vendors.length) next.vendor = vendors;
    if (serverTypes.length) next.server_type = serverTypes;
    if (siteIds.length) next.site_id = siteIds;
    if (zoneSel.length) next.zone = zoneSel;
    if (confTypeSel.length) next.conf_type = confTypeSel;
    if (sourceProviders.length) next.source_provider = sourceProviders;
    if (installationTypes.length) next.installation_type = installationTypes;
    if (openshiftStates.length) next.openshift_state = openshiftStates;
    if (healthSeverities.length) next.health = healthSeverities;
    if (reasonKeys.length) next.reason = reasonKeys;
    if (warrantySel.length) next.warranty = warrantySel;
    if (maintenanceMode !== "include") next.maintenance = maintenanceMode;
    if (staleOnly) next.stale = true;
    if (duplicateOnly) next.duplicate = true;
    if (contestedOnly) next.contested = true;
    if (nameMismatchOnly) next.nameMismatch = true;
    if (donorOnly) next.donor = true;
    if (mceSel.length) next.mce = mceSel;
    if (clusterSel.length) next.cluster = clusterSel;
    return next;
  }, [
    debouncedSearch,
    vendors,
    serverTypes,
    siteIds,
    zoneSel,
    confTypeSel,
    sourceProviders,
    installationTypes,
    openshiftStates,
    healthSeverities,
    reasonKeys,
    warrantySel,
    maintenanceMode,
    staleOnly,
    duplicateOnly,
    contestedOnly,
    nameMismatchOnly,
    donorOnly,
    mceSel,
    clusterSel,
  ]);

  const searchError = useMemo(
    () => parseSearch(searchInput).error,
    [searchInput],
  );

  const { data: response, isPending, isError, error } = useServerRowsQuery();
  const today = useLocalToday();
  /* Warranty status depends on today, so it is derived here, never sent (ADR-0070). */
  const data = useMemo(
    () =>
      response && {
        ...response,
        items: withWarrantyStatus(
          withSeedMce(response.items),
          response.warranty_expiring_days ?? 90,
          today,
        ),
      },
    [response, today],
  );
  const matched = useMemo(
    () => sortRows(filterRows(data?.items ?? [], filters), sortField, sortDesc),
    [data, filters, sortField, sortDesc],
  );
  const facets = useMemo(
    () => (data ? dropdownFacetCounts(data.items, filters) : undefined),
    [data, filters],
  );
  /* The distinct values are scanned over the whole fleet, so only when the rows change. Zones:
     the configured list, then any other the fleet carries. Conf types: read off the fleet
     (a new one appears with its first server), in natural order. */
  const zonesInFleet = useMemo(() => {
    const extra = new Set<string>();
    for (const row of data?.items ?? [])
      if (row.zone && !ZONES.includes(row.zone)) extra.add(row.zone);
    return [...ZONES, ...[...extra].sort()];
  }, [data]);
  const confTypesInFleet = useMemo(() => {
    const seen = new Set<string>();
    for (const row of data?.items ?? [])
      if (row.conf_type) seen.add(row.conf_type);
    return [...seen].sort((a, b) =>
      a.localeCompare(b, "en", { numeric: true }),
    );
  }, [data]);
  const zoneChoices = optionChoices(zonesInFleet, facets?.zone, zoneSel);
  const confTypeChoices = optionChoices(
    confTypesInFleet,
    facets?.conf_type,
    confTypeSel,
  );
  const warrantyChoices = (Object.keys(WARRANTY_LABELS) as WarrantyStatus[])
    .map((status) => ({
      value: status,
      label: WARRANTY_LABELS[status],
      count: facets ? (facets.warranty[status] ?? 0) : undefined,
    }))
    .filter(
      (option) =>
        option.count === undefined ||
        option.count > 0 ||
        warrantySel.includes(option.value),
    )
    .sort((a, b) => (b.count ?? 0) - (a.count ?? 0))
    .concat(
      warrantySel
        .filter((value) => !(value in WARRANTY_LABELS))
        .map((value) => ({
          value: value as WarrantyStatus,
          label: value,
          count: facets ? 0 : undefined,
        })),
    );
  const reasonCatalog = useMemo(() => reasonOptions(data?.items ?? []), [data]);
  /* Only reasons the other filters leave a row for, plus any ticked one, so it can be unticked.
     Most servers first; a tie keeps the catalog's worst-severity-then-name order (a stable sort). */
  const reasonChoices = [
    ...reasonCatalog
      .filter(
        (r) =>
          !facets ||
          (facets.reason[r.key] ?? 0) > 0 ||
          reasonKeys.includes(r.key),
      )
      .map((r) => ({
        value: r.key,
        label: r.name,
        count: facets ? (facets.reason[r.key] ?? 0) : undefined,
      }))
      .sort((a, b) => (b.count ?? 0) - (a.count ?? 0)),
    ...reasonKeys
      .filter((key) => !reasonCatalog.some((r) => r.key === key))
      .map((key) => ({
        value: key,
        label: key,
        count: facets ? 0 : undefined,
      })),
  ];
  /* Like the other pills: what pressing Donor would show under the other filters. */
  const donorCount = useMemo(
    () => data && filterRows(data.items, { ...filters, donor: true }).length,
    [data, filters],
  );
  const clusterOptions = useMemo(
    () => (data ? clusterFacets(data.items, filters) : undefined),
    [data, filters],
  );
  const {
    items: servers,
    page,
    pageCount,
  } = paginate(matched, pageParam, PAGE_SIZE);

  /** Apply a filter patch to the URL and go back to page 1. Built from the
   * live location, not the hook's `prev`: that is the last *render's* URL,
   * so two changes under ~100 ms apart would both start from it and the
   * second silently drop the first. `replace: true` keeps keystrokes out of
   * browser history; `flushSync` keeps the navigation out of a transition,
   * or a controlled checkbox snaps back until the deferred render lands. */
  function updateFilters(patch: Record<string, string | string[] | null>) {
    setSearchParams(
      () => {
        const next = new URLSearchParams(window.location.search);
        for (const [key, value] of Object.entries(patch)) {
          next.delete(key);
          for (const v of Array.isArray(value) ? value : [value]) {
            if (v !== null && v !== "") next.append(key, v);
          }
        }
        next.delete("page");
        return next;
      },
      { replace: true, flushSync: true },
    );
  }

  /** Tick or untick one value of a repeated param (`?mce=a&mce=b`, `?vendor=dell&vendor=hp`). */
  function toggleMulti(key: string, value: string) {
    const current = new URLSearchParams(window.location.search).getAll(key);
    const next = current.includes(value)
      ? current.filter((v) => v !== value)
      : [...current, value];
    updateFilters({ [key]: next });
  }

  /** Tick or untick the Maintenance pill, from the live URL like `toggleMulti`. */
  function toggleMaintenance() {
    const current = new URLSearchParams(window.location.search).get(
      "maintenance",
    );
    const only = current === "true" || current === "only";
    updateFilters({ maintenance: only ? null : "true" });
  }

  function handleSortChange(field: SortableField, desc: boolean) {
    updateFilters({ sort: field, sort_desc: desc ? "true" : null });
  }

  /** Exports every row matching the current filters — not just the current
   * page — in the same order shown, so the file reflects what's on screen. */
  function handleExportXlsx() {
    downloadXlsx(
      `inventory-${new Date().toISOString().slice(0, 10)}.xlsx`,
      rowsToXlsx(matched),
    );
  }

  function goToPage(target: number) {
    setSearchParams(
      () => {
        const next = new URLSearchParams(window.location.search);
        if (target <= 1) {
          next.delete("page");
        } else {
          next.set("page", String(target));
        }
        return next;
      },
      { replace: true, flushSync: true },
    );
  }

  const sidebarPicks = [
    ...mceSel.map((value) => ({ key: "mce", label: `MCE ${value}`, value })),
    ...clusterSel.map((value) => ({
      key: "cluster",
      label: `Cluster ${value}`,
      value,
    })),
  ];
  const filtered = Object.keys(filters).length > 0;

  /** A dropdown filter over one repeated URL param. */
  const dropdown = (
    param: string,
    id: string,
    label: string,
    selected: string[],
    options: MultiSelectOption[],
  ) => ({ param, id: `filter-${id}`, label, selected, options });
  const known = (counts: Record<string, number> | undefined, key: string) =>
    counts ? (counts[key] ?? 0) : undefined;
  const dropdowns = [
    dropdown(
      "vendor",
      "vendor",
      "Vendor",
      vendors,
      VENDORS.map((v) => ({
        value: v,
        label: v,
        count: known(facets?.vendor, v),
      })),
    ),
    dropdown(
      "site_id",
      "site",
      "Site",
      siteIds,
      sites.map((site) => ({
        ...site,
        count: known(facets?.site_id, site.value),
      })),
    ),
    dropdown("zone", "zone", "Zone", zoneSel, zoneChoices),
    dropdown("reason", "reason", "Reason", reasonKeys, reasonChoices),
    dropdown(
      "server_type",
      "type",
      "Type",
      serverTypes,
      SERVER_TYPES.map((t) => ({
        ...t,
        count: known(facets?.server_type, t.value),
      })),
    ),
    dropdown(
      "source_provider",
      "source",
      "Source",
      sourceProviders,
      SOURCE_PROVIDERS.map((o) => ({
        ...o,
        count: known(facets?.source_provider, o.value),
      })),
    ),
    dropdown(
      "conf_type",
      "conf-type",
      "Conf",
      confTypeSel,
      confTypeChoices,
    ),
    dropdown(
      "installation_type",
      "classification",
      "Classification",
      installationTypes,
      INSTALLATION_TYPES.map((t) => ({
        value: t,
        label: t,
        count: known(facets?.installation_type, t),
      })),
    ),
    dropdown("warranty", "warranty", "Warranty", warrantySel, warrantyChoices),
  ];
  const toggles = [
    {
      param: "stale",
      label: "Stale",
      on: staleOnly,
      title:
        "Not collected within the staleness window (INVENTORY_STALE_AFTER_SECONDS), or never",
    },
    {
      param: "duplicate",
      label: "Duplicate Name",
      on: duplicateOnly,
      title:
        "Shares its name with another server — a real platform bug (one machine, two documents) or two different machines with the same profile name",
    },
    {
      param: "contested",
      label: "Duplicate Server",
      on: contestedOnly,
      title:
        "Claimed by two OpenShift clusters at once — one physical server in two memberships",
    },
    {
      param: "name_mismatch",
      label: "Name mismatch",
      on: nameMismatchOnly,
      title:
        "Installed in OpenShift under a hostname the vendor manager no longer reports — a rename after install",
    },
    {
      param: "donor",
      label: "Donor",
      on: donorOnly,
      title:
        "In maintenance with “donor” in the reason — kept only for its parts",
    },
  ];

  /* Named for the empty state: "no servers match X" rather than "no servers". */
  const activeLabels = [
    ...(debouncedSearch ? [`Search "${debouncedSearch}"`] : []),
    ...dropdowns.flatMap((d) =>
      d.selected.map(
        (value) =>
          `${d.label} ${d.options.find((o) => o.value === value)?.label ?? value}`,
      ),
    ),
    ...openshiftStates.map(
      (value) =>
        `Installation ${OPENSHIFT_STATES.find((o) => o.value === value)?.label ?? value}`,
    ),
    ...healthSeverities.map((h) => `Health ${h}`),
    ...(maintenanceMode === "only" ? ["Maintenance only"] : []),
    ...(maintenanceMode === "exclude" ? ["Maintenance hidden"] : []),
    ...toggles.filter((t) => t.on).map((t) => t.label),
    ...sidebarPicks.map((f) => f.label),
  ];

  function clearFilters() {
    lastWrittenSearch.current = "";
    setSearchInput("");
    updateFilters({
      search: null,
      vendor: null,
      server_type: null,
      site_id: null,
      zone: null,
      conf_type: null,
      source_provider: null,
      installation_type: null,
      openshift_state: null,
      health_overall: null,
      reason: null,
      warranty: null,
      maintenance: null,
      stale: null,
      duplicate: null,
      contested: null,
      name_mismatch: null,
      donor: null,
      mce: null,
      cluster: null,
    });
  }

  return (
    /* Full width: the title sits over the cluster sidebar so the filters start at the top. */
    <main className="px-4 pt-7 pb-1 2xl:px-10">
      <div className="flex items-start gap-4">
        <div className="flex shrink-0 flex-col gap-3 self-start">
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-[var(--text-primary)]">
              Servers
            </h1>
            {data && (
              <p className="text-xs text-[var(--text-muted)]">
                Updated {formatTimestamp(data.generated_at)}
              </p>
            )}
          </div>
          {clusterOptions && (
            <ClusterSidebar
              facets={clusterOptions}
              mce={mceSel}
              cluster={clusterSel}
              onToggle={toggleMulti}
            />
          )}
        </div>
        <div className="min-w-0 flex-1">
          <div className="mb-5 space-y-3">
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
              }}
            >
              {/* The count and Export sit here: at the end of the filter row they wrapped onto an empty line of their own. */}
              <div className="flex items-center gap-3">
                <div className="relative flex-1">
                  <input
                    ref={searchBox}
                    type="text"
                    aria-label="Search"
                    aria-keyshortcuts="/"
                    value={searchInput}
                    onChange={(e) => {
                      setSearchInput(e.target.value);
                    }}
                    placeholder="Search name, serial, MAC, BMC, leaf, FI…"
                    title={
                      'Plain text matches anywhere. "10.0.0.1" in quotes must equal the whole value. /10\\.0\\.0\\.(1|13)$/ between slashes is a regular expression.'
                    }
                    aria-invalid={searchError !== null}
                    className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-raised)] py-2.5 pr-10 pl-3.5 text-sm text-[var(--text-primary)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--color-status-info)]"
                  />
                  <kbd
                    aria-hidden="true"
                    className="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 rounded border border-[var(--border-strong)] px-1.5 text-xs text-[var(--text-muted)]"
                  >
                    /
                  </kbd>
                </div>
                  <div className="flex shrink-0 items-center gap-3">
                    {facets && data && (
                      <p
                        role="status"
                        className="text-xs text-[var(--text-secondary)]"
                      >
                        {filtered ? `${facets.total} of ` : ""}
                        {data.items.length} server
                        {data.items.length === 1 ? "" : "s"}
                      </p>
                    )}
                    <button
                      type="button"
                      onClick={handleExportXlsx}
                      disabled={matched.length === 0}
                      className={BUTTON_CLASS}
                    >
                      Export Excel
                    </button>
                  </div>
              </div>
              {searchError && (
                <p
                  role="alert"
                  className="text-xs text-[var(--text-on-critical)]"
                >
                  {searchError}
                </p>
              )}
              <div
                role="group"
                aria-label="Health"
                className="flex flex-wrap items-center gap-x-2 gap-y-3"
              >
                {HEALTH_PILLS.map(([value, label, color]) => (
                  <Pill
                    key={value}
                    label={label}
                    color={color}
                    count={known(facets?.health, value)}
                    pressed={healthSeverities.includes(value)}
                    onClick={() => {
                      toggleMulti("health_overall", value);
                    }}
                  />
                ))}
                <Pill
                  label="Maintenance"
                  color="var(--color-status-maintenance)"
                  count={known(facets?.maintenance, "true")}
                  pressed={maintenanceMode === "only"}
                  onClick={toggleMaintenance}
                />
                <Pill
                  label="Donor"
                  color="var(--text-on-donor)"
                  count={donorCount}
                  pressed={donorOnly}
                  onClick={() => {
                    updateFilters({ donor: donorOnly ? null : "true" });
                  }}
                />
                {/* One group, so a narrow window wraps all three together, never one alone. */}
                <div className="flex items-center gap-2 border-[var(--border-strong)] min-[1700px]:border-l min-[1700px]:pl-3">
                  {OPENSHIFT_STATES.map((o) => (
                    <Pill
                      key={o.value}
                      label={o.label}
                      color={o.color}
                      count={known(facets?.openshift_state, o.value)}
                      pressed={openshiftStates.includes(o.value)}
                      onClick={() => {
                        toggleMulti("openshift_state", o.value);
                      }}
                    />
                  ))}
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-3">
                {dropdowns
                  .map((d) => (
                    <MultiSelect
                      key={d.id}
                      id={d.id}
                      label={d.label}
                      selected={d.selected}
                      options={d.options}
                      onToggle={(value) => {
                        toggleMulti(d.param, value);
                      }}
                      onClear={() => {
                        updateFilters({ [d.param]: null });
                      }}
                    />
                  ))}
                <div className="flex items-center gap-3 border-[var(--border-strong)] min-[1700px]:border-l min-[1700px]:pl-3">
                  {toggles
                    .filter((t) => t.param !== "donor")
                    .map((t) => (
                      <label
                        key={t.param}
                        title={t.title}
                        className={`relative rounded-md border px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[var(--color-status-info)] ${t.on ? "border-[var(--color-status-info)] bg-[var(--surface-hover)]" : "border-[var(--border-subtle)] bg-[var(--surface-raised)] hover:border-[var(--border-strong)]"}`}
                      >
                        <input
                          type="checkbox"
                          className="absolute inset-0 cursor-pointer opacity-0"
                          checked={t.on}
                          onChange={(e) => {
                            updateFilters({
                              [t.param]: e.target.checked ? "true" : null,
                            });
                          }}
                        />
                        {t.label}
                        {t.on && facets ? ` (${facets.total})` : ""}
                      </label>
                    ))}
                </div>
                {filtered && (
                  <button
                    type="button"
                    onClick={clearFilters}
                    className="px-1 text-xs text-[var(--color-status-info)] hover:underline"
                  >
                    Clear all
                  </button>
                )}
              </div>
            </form>
            {sidebarPicks.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-secondary)]">
                {sidebarPicks.map((f) => (
                  <button
                    key={`${f.key}:${f.value}`}
                    type="button"
                    onClick={() => {
                      toggleMulti(f.key, f.value);
                    }}
                    title="Remove this filter"
                    className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-2.5 py-1 hover:border-[var(--border-strong)]"
                  >
                    {f.label}
                    <span aria-hidden="true">×</span>
                  </button>
                ))}
              </div>
            )}
          </div>
          {isPending && (
            <p className="py-12 text-center text-sm text-[var(--text-muted)]">
              Loading servers…
            </p>
          )}

          {isError && (
            <p className="rounded border border-red-300 bg-red-50 p-3 text-red-700 dark:border-red-800 dark:bg-red-950 dark:text-red-300">
              {error instanceof ApiError
                ? error.problem.detail
                : error instanceof Error
                  ? error.message
                  : "Failed to load servers."}
            </p>
          )}

          {!isPending && !isError && (
            <>
              <InventoryTable
                servers={servers}
                withMce={matched.some((row) => row.mce_name)}
                fleet={data?.items ?? []}
                sortField={sortField}
                sortDesc={sortDesc}
                onSortChange={handleSortChange}
                {...(activeLabels.length > 0
                  ? {
                      emptyMessage: `No servers match: ${activeLabels.join(", ")}.`,
                    }
                  : {})}
              />

              <div className="mt-2 flex items-center gap-3">
                <button
                  type="button"
                  onClick={() => {
                    goToPage(page - 1);
                  }}
                  disabled={page <= 1}
                  className="rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3 py-1.5 text-sm text-[var(--text-primary)] transition-transform duration-[var(--duration-instant)] ease-[var(--ease-out-strong)] hover:border-[var(--border-strong)] active:scale-[0.97] disabled:cursor-not-allowed disabled:opacity-40 disabled:active:scale-100"
                >
                  Previous
                </button>
                <span className="text-sm text-[var(--text-secondary)]">
                  Page {page} of {pageCount}
                </span>
                <button
                  type="button"
                  onClick={() => {
                    goToPage(page + 1);
                  }}
                  disabled={page >= pageCount}
                  className="rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3 py-1.5 text-sm text-[var(--text-primary)] transition-transform duration-[var(--duration-instant)] ease-[var(--ease-out-strong)] hover:border-[var(--border-strong)] active:scale-[0.97] disabled:cursor-not-allowed disabled:opacity-40 disabled:active:scale-100"
                >
                  Next
                </button>
              </div>
            </>
          )}
        </div>
      </div>
    </main>
  );
}
