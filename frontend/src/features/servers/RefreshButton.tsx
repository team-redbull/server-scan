import { useAuth } from "@/features/auth/useAuth";
import { RefreshIcon } from "@/components/RefreshIcon";
import { errorMessage } from "@/features/servers/refreshError";
import { useRefreshServerMutation } from "@/features/servers/hooks";
import { showToast } from "@/lib/toast";
import type { ServerDetail } from "@/types/server";

const ADMIN_ONLY_TITLE = "Only admins can fetch a server's data";
const TITLE = "Read this server from its vendor manager now, instead of waiting for the collector";

/** The detail header's "Fetch now": one server read from its manager, not the whole
 * collector run (ADR-0064). Admin only, gated like `MaintenanceToggle`. */
export function RefreshButton({ server }: { server: ServerDetail }) {
  const { data: me } = useAuth();
  const isAdmin = me?.role !== "VIEWER" && me?.role !== "AUDITOR";
  const refresh = useRefreshServerMutation();
  const pending = refresh.isPending;

  function fetchNow() {
    // `aria-disabled`, not `disabled`, for a viewer, so the tooltip still shows.
    if (!isAdmin) return;
    const before = server.revision;
    refresh.mutate(server.id, {
      onSuccess: (fresh) => {
        showToast({
          title: `Fetched ${fresh.name}`,
          detail: `From ${fresh.source_provider ?? "its manager"}${
            fresh.revision === before ? " — no changes" : " — data updated"
          }`,
          ok: true,
        });
      },
      onError: () => {
        showToast({ title: "Fetch failed", detail: server.name, ok: false });
      },
    });
  }

  return (
    // `contents`, so the error takes its own line under the whole header row, not between the buttons.
    <span className="contents">
      <button
        type="button"
        title={isAdmin ? TITLE : ADMIN_ONLY_TITLE}
        aria-label={isAdmin ? "Fetch this server's data now" : ADMIN_ONLY_TITLE}
        aria-disabled={!isAdmin || undefined}
        disabled={pending}
        onClick={fetchNow}
        className={`inline-flex h-7 items-center justify-center gap-1.5 rounded-md border border-[var(--border-subtle)] px-2.5 text-xs font-medium text-[var(--text-muted)] transition-colors duration-[var(--duration-instant)] ease-[var(--ease-out-strong)] hover:border-[var(--border-strong)] hover:text-[var(--text-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-status-info)] disabled:cursor-wait disabled:opacity-60 ${
          !isAdmin
            ? "cursor-not-allowed opacity-40 hover:border-[var(--border-subtle)] hover:text-[var(--text-muted)]"
            : ""
        }`}
      >
        <RefreshIcon spinning={pending} />
        {pending ? "Fetching…" : "Fetch now"}
      </button>
      {/* Inline as well as the toast: the reason (e.g. "run its collector job instead") outlives 2 s. */}
      {refresh.isError && (
        <span role="alert" className="order-last basis-full text-xs text-[var(--text-on-critical)]">
          {errorMessage(refresh.error)}
        </span>
      )}
    </span>
  );
}
