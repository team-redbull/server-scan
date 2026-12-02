import type { KeyboardEvent, MouseEvent, ReactNode } from "react";
import { Link, useNavigate } from "react-router";

import { UNASSIGNED_SITE_ID, vendorLabel } from "@/api/sites";
import type { Breakdown, FleetSummary, SiteStats } from "@/api/sites";
import { SEVERITY_GLYPH } from "@/components/severity";
import { SilentClustersBanner } from "@/features/clusters/SilentClustersBanner";
import { useSitesQuery } from "@/features/sites/hooks";
import type { HealthSeverity, OpenShiftState } from "@/types/server";

/** The landing page: a fleet-wide row of cards above one card per site,
 * each a link that pre-filters the inventory list. */

/** What one card renders; every card on the page is the same component. */
interface CardSpec {
  key: string;
  name: string;
  subtitle: string;
  to: string;
  stats: Breakdown;
  /** Only set for per-site cards — the fleet row already has its own
   * dedicated Installed/Available cards. */
  byOpenshiftState?: Record<OpenShiftState, Breakdown>;
}

/**
 * The fleet-wide cards, read straight off the backend's `fleet` summary
 * (`app.api.v1.sites._pivot`) rather than summed from `items` here.
 *
 * Args:
 *   fleet: the fleet-wide summary as returned by `GET /api/v1/sites`.
 *
 * Returns:
 *   CardSpec[]: the top row, in fixed order.
 */
function fleetCards(fleet: FleetSummary): CardSpec[] {
  return [
    {
      key: "__all__",
      name: "Across all sites",
      subtitle: "servers, every site",
      to: "/servers",
      stats: fleet,
    },
    {
      key: "UPI",
      name: "UPI",
      subtitle: "servers, every site",
      to: "/servers?installation_type=UPI",
      stats: fleet.by_installation_type.UPI,
    },
    {
      key: "HOSTED_CLUSTER",
      name: "Hosted cluster",
      subtitle: "servers, every site",
      to: "/servers?installation_type=HOSTED_CLUSTER",
      stats: fleet.by_installation_type.HOSTED_CLUSTER,
    },
    {
      key: "MCE",
      name: "MCE",
      subtitle: "servers, every site",
      to: "/servers?installation_type=MCE",
      stats: fleet.by_installation_type.MCE,
    },
    {
      key: "AVAILABLE",
      name: "Available",
      subtitle: "no cluster holds these",
      to: "/servers?openshift_state=AVAILABLE",
      stats: fleet.by_openshift_state.AVAILABLE,
    },
    {
      key: "INSTALLED",
      name: "Installed",
      subtitle: "in use by a cluster",
      to: "/servers?openshift_state=INSTALLED",
      stats: fleet.by_openshift_state.INSTALLED,
    },
  ];
}

/**
 * One card per configured site, in the order the backend returned them.
 *
 * Args:
 *   items: the per-site records as returned by `GET /api/v1/sites`.
 *
 * Returns:
 *   CardSpec[]: the per-site row.
 */
function siteCards(items: SiteStats[]): CardSpec[] {
  // Unassigned is dropped when empty; a configured site still renders at zero.
  return items
    .filter((site) => site.site_id !== UNASSIGNED_SITE_ID || site.total > 0)
    .map((site) => ({
      key: site.site_id,
      name: site.name,
      subtitle:
        site.site_id === UNASSIGNED_SITE_ID ? "no site in hostname" : "servers",
      to: `/servers?site_id=${site.site_id}`,
      stats: site,
      byOpenshiftState: site.by_openshift_state,
    }));
}

/** Worst first, so the red end is always at the left edge of the bar. Maintenance sits before
 * Healthy: `by_health` counts servers in service only, so these segments add up to the total. */
const HEALTH_SEGMENTS: {
  key: HealthSeverity | "MAINTENANCE";
  color: string;
}[] = [
  { key: "CRITICAL", color: "var(--color-status-critical)" },
  { key: "MAJOR", color: "oklch(0.64 0.19 45)" },
  { key: "WARNING", color: "oklch(0.86 0.16 95)" },
  { key: "UNKNOWN", color: "var(--color-status-unknown)" },
  { key: "MAINTENANCE", color: "var(--color-status-maintenance)" },
  { key: "HEALTHY", color: "var(--color-status-healthy)" },
];

/** One stacked bar per card: each health tier's share of the card's servers.
 * A nonzero tier keeps a 3px minimum so one critical server in 500 is still visible. */
function HealthBar({ stats }: { stats: Breakdown }) {
  if (stats.total === 0) {
    return null;
  }
  const segments = HEALTH_SEGMENTS.map((s) => ({
    ...s,
    count:
      s.key === "MAINTENANCE" ? stats.in_maintenance : stats.by_health[s.key],
  })).filter((s) => s.count > 0);
  const summary = segments
    .map((s) => `${s.count} ${s.key.toLowerCase()}`)
    .join(", ");
  return (
    <div
      role="img"
      aria-label={`Health: ${summary}`}
      title={summary}
      className="mt-4 flex h-2 gap-px overflow-hidden rounded-full bg-[var(--surface-sunken)]"
    >
      {segments.map((s) => (
        <span
          key={s.key}
          className="h-full"
          style={{
            flexGrow: s.count,
            flexBasis: 0,
            minWidth: 3,
            backgroundColor: s.color,
          }}
        />
      ))}
    </div>
  );
}

/** One labelled bar; the width is the row's share of the card's own total. A nonzero
 * row links to the inventory with `to` (the card's own filters plus this one); a zero
 * row is plain text, as for the health counts. */
function CountRow({
  label,
  count,
  total,
  to,
}: {
  label: string;
  count: number;
  total: number;
  to: string;
}) {
  const percent = Math.round((count / total) * 100);
  const body = (
    <>
      <span className="w-16 shrink-0 text-[var(--text-secondary)] group-hover/row:underline">
        {label}
      </span>
      <span
        className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--surface-sunken)]"
        aria-hidden="true"
      >
        <span
          className="block h-full rounded-full bg-[var(--border-strong)]"
          style={{ width: `${percent}%` }}
        />
      </span>
      <span className="tabular w-9 shrink-0 text-right text-[var(--text-secondary)]">
        {count}
      </span>
    </>
  );
  const row = "group/row flex items-center gap-2.5 text-xs";
  return (
    <CountLink to={to} className={`${row} cursor-pointer underline-offset-2`}>
      {body}
    </CountLink>
  );
}

/** Physical, then VM, then each physical vendor. `kubevirt` is the VM row, so it has no
 * vendor row of its own. Widths are proportional to the card's own total. */
function VendorBar({ stats, to }: { stats: Breakdown; to: string }) {
  if (stats.total === 0) {
    return null;
  }
  const vm = stats.by_vendor.find((v) => v.vendor === "kubevirt")?.count ?? 0;
  return (
    <div className="mt-4 space-y-1.5">
      <CountRow
        label="Physical"
        count={stats.total - vm}
        total={stats.total}
        to={withParam(to, "server_type", "physical")}
      />
      <CountRow
        label="VM"
        count={vm}
        total={stats.total}
        to={withParam(to, "server_type", "vm")}
      />
      <div className="space-y-1.5 pt-1.5">
        {stats.by_vendor
          .filter((entry) => entry.vendor !== "kubevirt")
          .map((entry) => (
            <CountRow
              key={entry.vendor}
              label={vendorLabel(entry.vendor)}
              count={entry.count}
              total={stats.total}
              to={withParam(to, "vendor", entry.vendor)}
            />
          ))}
      </div>
    </div>
  );
}

/** Adds one query param to a card's link. */
function withParam(to: string, key: string, value: string): string {
  return `${to}${to.includes("?") ? "&" : "?"}${key}=${value}`;
}

/** The card's link plus `health_overall`, so "3 critical" goes to those 3. */
function withHealthFilter(to: string, severity: HealthSeverity): string {
  return `${to}${to.includes("?") ? "&" : "?"}health_overall=${severity}`;
}

/** Same pattern as `withHealthFilter`, for `openshift_state`. */
function withOpenshiftFilter(to: string, state: OpenShiftState): string {
  return `${to}${to.includes("?") ? "&" : "?"}openshift_state=${state}`;
}

/** A drill-in count nested inside the card's `<Link>` — anchors cannot
 * nest, so this is a `role="link"` span that navigates itself. */
function CountLink({
  to,
  className,
  children,
}: {
  to: string;
  className: string;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  function go(e: MouseEvent | KeyboardEvent) {
    e.preventDefault();
    e.stopPropagation();
    void navigate(to);
  }
  return (
    <span
      role="link"
      tabIndex={0}
      className={className}
      onClick={go}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") go(e);
      }}
    >
      {children}
    </span>
  );
}

/** Installed vs available, per site. Deliberately not `InstallationBadge`'s
 * red/green palette: this card already spends red/orange/yellow on health
 * severity, and reusing them here would read as more alarms rather than
 * "in use vs free". */
function InstalledAvailableCounts({
  byOpenshiftState,
  to,
}: {
  byOpenshiftState: Record<OpenShiftState, Breakdown>;
  to: string;
}) {
  const installed = byOpenshiftState.INSTALLED.total;
  const available = byOpenshiftState.AVAILABLE.total;
  if (installed === 0 && available === 0) {
    return null;
  }
  return (
    <div className="mt-3 flex items-center gap-x-3 text-xs text-[var(--text-secondary)]">
      {installed > 0 && (
        <CountLink
          to={withOpenshiftFilter(to, "INSTALLED")}
          className="cursor-pointer underline-offset-2 hover:underline"
        >
          <span className="tabular font-medium">{installed}</span> installed
        </CountLink>
      )}
      {available > 0 && (
        <CountLink
          to={withOpenshiftFilter(to, "AVAILABLE")}
          className="cursor-pointer underline-offset-2 hover:underline"
        >
          <span className="tabular font-medium">{available}</span> available
        </CountLink>
      )}
    </div>
  );
}

/** `emphasis` marks the fleet-wide row with a stronger border. */
function SiteCard({ card, emphasis }: { card: CardSpec; emphasis?: boolean }) {
  const { stats } = card;
  const critical = stats.by_health.CRITICAL;
  const major = stats.by_health.MAJOR;
  const warning = stats.by_health.WARNING;
  const unknown = stats.by_health.UNKNOWN;

  return (
    <Link
      to={card.to}
      className={`group block rounded-[var(--radius-card)] border bg-[var(--surface-raised)] p-5 transition-[border-color,transform] duration-[var(--duration-fast)] ease-[var(--ease-out-strong)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-status-info)] active:scale-[0.995] ${
        emphasis
          ? "border-[var(--border-strong)] hover:border-[var(--text-muted)]"
          : "border-[var(--border-subtle)] hover:border-[var(--border-strong)]"
      }`}
    >
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-semibold tracking-tight text-[var(--text-primary)]">
          {card.name}
        </h3>
        <span
          data-testid="card-total"
          className="tabular text-2xl font-semibold text-[var(--text-primary)]"
        >
          {stats.total.toLocaleString()}
        </span>
      </div>

      <p className="mt-0.5 text-xs text-[var(--text-muted)]">{card.subtitle}</p>

      {/* Only nonzero counts: a row of zeroes trains people to skip the card. */}
      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
        {critical > 0 && (
          <CountLink
            to={withHealthFilter(card.to, "CRITICAL")}
            className="inline-flex cursor-pointer items-center gap-1.5 font-medium text-[var(--text-on-critical)] underline-offset-2 hover:underline"
          >
            <span aria-hidden="true">{SEVERITY_GLYPH.CRITICAL}</span>
            <span className="tabular">{critical}</span> critical
          </CountLink>
        )}
        {major > 0 && (
          <CountLink
            to={withHealthFilter(card.to, "MAJOR")}
            className="inline-flex cursor-pointer items-center gap-1.5 font-medium text-[var(--text-on-major)] underline-offset-2 hover:underline"
          >
            <span aria-hidden="true">{SEVERITY_GLYPH.MAJOR}</span>
            <span className="tabular">{major}</span> major
          </CountLink>
        )}
        {warning > 0 && (
          <CountLink
            to={withHealthFilter(card.to, "WARNING")}
            className="inline-flex cursor-pointer items-center gap-1.5 font-medium text-[var(--text-on-warning)] underline-offset-2 hover:underline"
          >
            <span aria-hidden="true">{SEVERITY_GLYPH.WARNING}</span>
            <span className="tabular">{warning}</span> warning
          </CountLink>
        )}
        {stats.in_maintenance > 0 && (
          <CountLink
            to={`${card.to}${card.to.includes("?") ? "&" : "?"}maintenance=true`}
            className="inline-flex cursor-pointer items-center gap-1.5 font-medium text-[var(--text-on-maintenance)] underline-offset-2 hover:underline"
          >
            <span aria-hidden="true">⏸</span>
            <span className="tabular">{stats.in_maintenance}</span> in
            maintenance
          </CountLink>
        )}
        {unknown > 0 && (
          <CountLink
            to={withHealthFilter(card.to, "UNKNOWN")}
            className="inline-flex cursor-pointer items-center gap-1.5 font-medium text-[var(--text-on-unknown)] underline-offset-2 hover:underline"
          >
            <span aria-hidden="true">{SEVERITY_GLYPH.UNKNOWN}</span>
            <span className="tabular">{unknown}</span> unknown
          </CountLink>
        )}
        {/* Every server evaluated HEALTHY — not merely zero critical/warning,
         * which is also true of a site nothing has evaluated yet. */}
        {stats.total > stats.in_maintenance &&
          stats.by_health.HEALTHY === stats.total - stats.in_maintenance && (
            <span className="inline-flex items-center gap-1.5 text-[var(--text-on-healthy)]">
              <span aria-hidden="true">{SEVERITY_GLYPH.HEALTHY}</span> all
              healthy
            </span>
          )}
        {stats.total === 0 && (
          <span className="text-[var(--text-muted)]">empty</span>
        )}
      </div>

      {card.byOpenshiftState && (
        <InstalledAvailableCounts
          byOpenshiftState={card.byOpenshiftState}
          to={card.to}
        />
      )}

      <HealthBar stats={stats} />
      <VendorBar stats={stats} to={card.to} />
    </Link>
  );
}

function SkeletonCard() {
  return (
    <div
      className="h-[184px] rounded-[var(--radius-card)] border border-[var(--border-subtle)] bg-[var(--surface-raised)]"
      aria-hidden="true"
    />
  );
}

function SectionHeading({ children }: { children: string }) {
  return (
    <h2 className="mb-3 text-xs font-medium tracking-wide text-[var(--text-muted)] uppercase">
      {children}
    </h2>
  );
}

export function SitesOverviewPage() {
  const { data, isPending, isError, error } = useSitesQuery();

  const fleet = data ? fleetCards(data.fleet) : [];
  const sites = data ? siteCards(data.items) : [];
  const fleetTotal = fleet[0]?.stats.total ?? 0;

  return (
    <main className="mx-auto max-w-7xl px-8 py-8">
      <header className="mb-6">
        <h1 className="text-xl font-semibold tracking-tight text-[var(--text-primary)]">
          Sites
        </h1>
        <p className="mt-1 text-sm text-[var(--text-secondary)]">
          {isPending ? (
            "Loading fleet…"
          ) : (
            <>
              <span className="tabular font-medium text-[var(--text-primary)]">
                {fleetTotal.toLocaleString()}
              </span>{" "}
              servers across{" "}
              {data?.items.filter((s) => s.site_id !== UNASSIGNED_SITE_ID)
                .length ?? 0}{" "}
              sites
            </>
          )}
        </p>
      </header>

      <SilentClustersBanner />

      {isError && (
        <p
          role="alert"
          className="rounded-[var(--radius-card)] border border-[var(--border-subtle)] bg-[var(--tint-critical)] px-4 py-3 text-sm text-[var(--text-on-critical)]"
        >
          Could not load sites:{" "}
          {error instanceof Error ? error.message : "unknown error"}
        </p>
      )}

      <section className="mb-8">
        <SectionHeading>Fleet</SectionHeading>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {isPending
            ? [0, 1, 2].map((i) => <SkeletonCard key={i} />)
            : fleet.map((card) => (
                <SiteCard key={card.key} card={card} emphasis />
              ))}
        </div>
      </section>

      <section>
        <SectionHeading>Sites</SectionHeading>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {isPending
            ? [0, 1, 2, 3, 4, 5].map((i) => <SkeletonCard key={i} />)
            : sites.map((card) => <SiteCard key={card.key} card={card} />)}
        </div>
      </section>
    </main>
  );
}
