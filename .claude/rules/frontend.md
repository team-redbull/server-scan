---
paths:
  - "frontend/**"
---

# Frontend — read before touching the SPA

Loaded only when a `frontend/` file is open.

- **The UI is dark only, and four things enforce it together**: the dark
  values are the only token values in `index.css` (no
  `prefers-color-scheme` block), `color-scheme: dark` carries the browser's
  own scrollbars and controls, `index.html` sets a `color-scheme` meta plus
  an `html` background so the pre-stylesheet frame is not white, and
  `@custom-variant dark (&)` makes Tailwind's `dark:` utilities
  unconditional — the easy miss: 49 `dark:` classes across 13 components
  are media-query gated by default, so without it a dark page wears light
  badges on a light OS. **The check worth repeating:
  `grep -c prefers-color-scheme frontend/dist/assets/*.css` must be 0.**
- **The inventory page owns the whole fleet** (ADR-0033): one polled
  `GET /servers/rows`, then `features/inventory/rows.ts`'s pure functions
  do filter/search/sort/facets/paging. Do not reintroduce a per-filter
  request or a server-side page — a client-side filter over a server-side
  page silently filters only the loaded rows (the TanStack guide's one
  hard rule). A new row field goes in `ServerRow` on both sides and in
  `_ROW_PROJECTION`; the row must stay small (~520 B, more for an unhealthy server since
  `health_reasons`, 2026-11-24, ADR-0033) and the body
  byte-stable for an unchanged fleet, or the ETag/304 stops working.
- **Maintenance is switched only from the inventory list** (per-row
  switch); the detail page shows it read-only. One place, on purpose.
  A maintenance whose reason says "donor" is a parts donor (ADR-0038):
  `lib/donor.ts` drives the Donor badge and the Donor filter, frontend only.
- **`OverviewTab`'s two columns are two explicit `<dl>`s, not one
  auto-flowing grid** (2026-09-17) — a single `grid-cols-2` over a flat
  field list means a vendor missing one conditional field (the profile
  template row `REDFISH_STANDALONE` never has, or "Collection" on a
  reachable server) reflows every field after it into the other visual
  column, so a standalone server's Overview looked structurally
  different from every other vendor's even though the field list is the
  same. Add a new field to the fixed left or right array, never back to
  one flat list.
- **A row's link into `/servers/:id` passes `state: { from }`** (its own
  `pathname + search`, 2026-09-17) so the detail page's "Back to
  inventory" returns to the same filtered view, not a blank one. Falls
  back to `/servers` — **not `/`**, the sites overview — for a direct
  visit with no router state. Both `InventoryTable`'s `<Link>` and its
  row `onClick`'s `navigate()` must pass it; either one bypassing it
  loses the filter for that click path only, silently.
- **The inventory and Clusters tables are `table-fixed` with set column widths** (2026-11-25): with `table-layout: auto` a column is as wide as
  its widest cell among the rows showing, so a sort that brought `ocp-eres-sfdf-q-rer-gs--ser-s` into view resized every column. Widths are px
  `style`s on the `th`: icon/badge columns fixed (`FIXED_WIDTH`), and since 2026-11-26 MCE, Cluster and Model **fitted to their longest value in
  the whole fleet** (`features/inventory/columnWidths.ts`, canvas `measureText` in the cell font, + padding, cap 224 px), never the page or
  filtered set, so no sort, page or filter moves them. The box beside the cluster sidebar cannot always hold every value
  on one line, so **Name, MCE, Cluster and Model wrap instead of truncating** (break at hyphens, `overflow-wrap:anywhere` for a long token):
  Name keeps at least its floor (below), and `shrinkToFit` (a `ResizeObserver` on the box) narrows the widest of the three first, never
  below its floor, so the table never scrolls sideways. The "Contested with" chip wraps under the cluster name (it once spilled into Model). The MCE column is decided by the whole filtered set
  (`withMce` prop), never the current page. Measured in Chromium at 1440 px (2026-11-26): one width set across sorts and pages, no sideways scroll, nothing cut. A new column needs a width there. **BMC
  is sortable** (`bmc_host`, natural order, servers with none last), and a search that is an IPv4 address or the start of one (`10.0.0.1`) sorts by it
  when the URL names no `sort` (`defaultSortField`); an explicit `?sort=` wins.
- **The inventory page is full width, title over the cluster sidebar** (2026-12-08, no `max-w` on its `main`), so the filters start at
  the top. A Zone column (64 px, `—` when unset, sortable like BMC, unzoned last both ways) sits between BMC and Installation. Name's floor is `NAME_MIN_WIDE` (250)
  once the table box is 1100 px or more, else `NAME_MIN` (220); re-measure in Chromium at 1280/1440/1920 after any new column.
  The 1440 px figures in the next bullets predate this.
- **Spare table width is shared, not left after Name** (2026-12-08): `fitNameWidth` sizes Name to the 95th percentile of the
  fleet's names (the longest few wrap; sizing to the longest changed nothing), `slackPerColumn` splits the rest over every column but
  Name and the refresh icon. Zero below about 1500 px of window.
- **The inventory table has no width to spare at 1440px** — with the MCE
  column showing it overflowed its wrapper by ~14px (measured 2026-09, under `table-layout: auto`; since 2026-11-26 the row is sized to the box, so a new column now costs Name and the wrapped columns their width). A new column
  pushes Maintenance off-screen (a `Seen` column was built, measured and
  removed for exactly that on 2026-09-13); put row-level signals in the
  State cell as a chip that wraps under the badge (`StateBadge`'s
  `flex-wrap`), the way `Maint` and `Stale 20h` do. `stale` comes from the
  API as a flag; the frontend never knows the threshold. **A narrow
  icon-only column fits where a text column doesn't**: the "BMC" column
  (2026-09-17, opens `https://<bmc_host>` in a new tab, `size-7` like
  `MaintenanceToggle`'s own button) measured zero horizontal overflow at
  1440px with MCE showing too — verified with a real headless Chromium
  run (`document.body.scrollWidth` vs `window.innerWidth`), not by eye.
  Renders nothing for a server with no `bmc_host` read. **The BMC cell holds two icons since 2026-11-17** (hover shows the address first:
  `10.12.2.118 — open BMC console` / `— copy`, a native `title`; the aria-labels are unchanged): open
  (`BmcLink`) and a `CopyButton` that copies the bare `bmc_host` (label "Copy BMC address of X"), always visible
  (not `revealOnRowHover`). The extra ~32 px was **not measured** at 1440 (no browser could launch in that session):
  re-measure, and if Maintenance is pushed off-screen make the copy button hover-only.
- **Each Sites card carries a stacked health bar** (`HealthBar` in `SitesOverviewPage.tsx`, 2026-11-17): critical, major,
  warning, unknown, maintenance, healthy left to right, widths by count, a 3 px minimum per nonzero tier. Major and warning use
  bar-local `oklch` values (a deeper orange, a brighter yellow), not the `--text-on-*` tokens the count text uses. The
  gray `VendorBar` stays under it because the API has health per card, not per vendor. **`VendorBar` lists Physical, VM,
  then Dell/Cisco/HPE/Standalone** (no KubeVirt row: VM is the `kubevirt` count, Physical the total minus it), and every
  row is a `CountLink` into `/servers` with `server_type=` or `vendor=` added to the card's own filters.
- **Zone and conf type (ADR-0074)** are `ServerRow` fields and two dropdowns beside Site (`?zone=`, `?conf_type=`, `unassigned` = none). Zone options are
  `ZONES` in `api/sites.ts` (mirror of the backend list) plus any zone the fleet carries; conf types are read off the rows in natural order. The detail
  Overview shows both, and the XLSX export has both columns; there is no edit control yet, only the admin endpoints. The switch-pair zone (ADR-0075) has no UI at all; its two event types are in `WRITTEN_EVENT_TYPES` ("Switches a + b: zone none -> az1").
- **`server_type` (`physical`|`vm`) is derived from the vendor** (`server_type_of`, only `KUBEVIRT` is `vm`), never stored:
  on `ServerRow`/`ServerDetail` and shown under the model on the detail page. It has a **Type dropdown** again since 2026-12-02 (operator's call; it was removed 2026-11-24): ticks `?server_type=` like the other
  filters, so the filter row held nine dropdowns (eleven since the Zone and Conf type dropdowns of 2026-12-06, ADR-0074; on one row they were 77 px each and every value was cut at 1440: the 2026-12-06 "100 px" figure was measured before the rows and sidebar had loaded, so wait for a table row before measuring); a Sites card's Physical/VM/vendor rows are links even at 0 (an empty list, not the card's own link).
- **The inventory table scrolls inside its own box and the page does not** (2026-11-18, `InventoryTable`): the wrapper is
  `relative overflow-auto overscroll-contain` with a `maxHeight` of `innerHeight` minus its absolute top minus everything under it
  (the rest of its column, `main`'s bottom padding, the footer), re-measured on resize and by a `ResizeObserver` on the column, never from
  the scroll position (that fed back: scrolling grew the box, which lengthened the page). Three traps, each measured in Chromium:
  the rows' `sr-only` spans are absolutely positioned and **escape a non-`relative` scroll box**, stretching the page to thousands of px of
  blank scroll (hence `relative`); `ClusterSidebar` can be the taller item of the flex row, so it reserves the same bottom room (padding +
  footer) and `below` is measured on the table's column, not `main`; and a window under about 600 px tall keeps the 240 px minimum, so the
  page scrolls a little. The sticky `thead` now pins inside the box. `e2e/inventory.spec.ts` guards it (page height <= window, wheel
  scrolls the box, not the page). The measuring is `lib/useFillViewport` (ref + `style`), shared with `/confs` (2026-12-09) and `/events` (`EventTimeline fill`,
  sticky `thead`; the per-server History tab does not pass `fill`). Spacing under the table is deliberately tight (`main` `pb-1`,
  pager `mt-2`, footer `pt-1 pb-3`): the operator asked for the table to run close to the copyright line.
- **The Clusters page (`/clusters`, ADR-0067) is admin only** (nav link, `AdminGate title=`, and `useClusterJobsQuery` is `enabled` only for an admin, so a viewer's banner makes no request). It lists membership jobs from `GET /openshift/clusters`, client-side: a count ("N clusters", "X of N" when filtered), a type filter (cluster nodes / MCE agents), a status filter (reporting / not reporting), a case-insensitive name search, and the order most servers held first, ties alphabetical; a job silent past the API's
  threshold (7 days) is flagged, and `SilentClustersBanner` shows on Sites (all silent jobs) and on a server's detail
  (`only` = that server's own cluster/MCE). Decommission is the same type-the-name dialog as "Remove";
  its success invalidates `openshift`, `servers`, `sites` and `events`.
- **"Remove" on the detail header deletes the server** (`DeleteServerButton`, ADR-0065): admin only, greyed for a viewer/auditor like
  "Fetch now". The dialog needs the typed name; the **API decides** whether the server is in use (409 `SERVER_DELETE_BLOCKED`,
  `details.blockers`), so the client never duplicates that rule, and the retry carries `?force=true` after "Remove anyway". On success
  the detail query is `removeQueries`d (not refetched: it would 404) and the app returns to `/servers`. `e2e/server-delete.spec.ts`
  removes the *last* seeded server so no other spec's "first row" is the one that goes.
- **The inventory's first column is the row's "Fetch now"** (`RowRefreshButton`, icon-only `size-6`, 41 px; shares `RefreshIcon` and
  `errorMessage` with the detail page's `RefreshButton`): admin only, greyed with a title for a viewer/auditor, `stopPropagation`. At
  1440 px the table already overflows its box sideways (Maintenance needs a horizontal scroll); a new column worsens it, so measure.
- **The MCE / hosted / UPI sidebar (`ClusterSidebar`, 2026-09-21)** is
  derived from the rows (`clusterFacets`), never configured — ADR-0033's
  2026-09-21 update has the semantics and the measured widths. Its two
  params are *repeated* (`?mce=a&mce=b`), the only multi-valued ones;
  `toggleMulti` reads the live `window.location` like every filter change,
  so a memory-router unit test must mirror the router URL into
  `window.history` between two toggles. **In Playwright use `click()` +
  `expect(box).toBeChecked()`, not `check()`** — the router applies the
  URL a tick after the click and `check()` reads the state at once.
  `BmcLink` (`components/`) is the one BMC anchor: icon-only in the table,
  `labeled` in the detail header.
- **The Hardware tab lists drives smallest first** (`features/servers/drives.ts`
  `sortDrivesByCapacity`, 2026-10-07): an unread (`null`) capacity sorts last, never as a
  zero at the top, and equal capacities keep the collector's order. Any new view of
  `storage.drives` should reuse it.
- **`CopyButton` (`components/`, 2026-10-06) copies a server name**: `size-7` in the detail
  header next to the name; in the inventory it ends the Name cell (`compact`, `size-6`, hidden
  until row hover/focus, always shown on touch) and `stopPropagation`s so the row's
  click-to-open does not fire. It costs ~28 px of Name-column width (measured at 1440 with MCE
  showing: wrapper overflow 105 -> 133 px on the long seeded names) — a second added control
  there needs the same measurement. `navigator.clipboard` is secure-context only, so
  `lib/clipboard.ts` falls back to `execCommand`. Its label ("Copy name of X") deliberately
  avoids the words "maintenance" and a link role, which E2E queries match on.
  A click also fires `lib/toast.ts`'s `showToast` ("Copied <name>", bottom right); `Toaster` is
  mounted once in `AppLayout` and is `aria-hidden` because the button's own live region announces it.
- **The inventory search has three forms** (`parseSearch`, ADR-0046): plain substring, `"exact"`,
  `/regex/`; it also matches `ServerRow.fabrics` (fabric interconnect names, 2026-12-08; the UCS domain name, none from Intersight); a bad regex sets an error under the box and keeps every row. **The box owns its text in
  local state and the URL follows it after the 300 ms debounce** (2026-11-11): a box whose `value` was the
  URL's `?search=` went through an async router round trip per key, so deleting mid-text threw the caret to
  the end and fast typing lost characters (`1.2.3.4` became `?search=4`). The URL only flows back into the box
  when something else changed it (chip, Clear filters, a pasted link). jsdom cannot reproduce the caret jump
  (a unit test passed on the broken code), so the guard is the `inventory.spec.ts` e2e. **The dropdown filters are `MultiSelect` buttons** taking several values (repeated URL
  params, OR within, AND across; ADR-0033 2026-10-12): a tick is applied to the live URL via `toggleMulti`, never
  to the rendered list. **Health, Maintenance and Installation are pills** (2026-12-09): Maintenance sets
  `maintenance=true` (the Sites cards link it) and is ANDed with any severity pressed. A URL's
  `maintenance=exclude` still hides them, but no control sets it. Its count ignores the maintenance filter
  itself (`dropdownFacetCounts`), every other count follows it. **A ticked
  severity excludes servers in maintenance** (`rows.ts` `matchesHealth`; Healthy only 2026-11-11, every severity 2026-11-17,
  with or without Site/Installation filters): they show only with Maintenance ticked, and each severity's count follows the same
  rule. The Sites cards' `by_health` counts the same way (in service only, `in_maintenance` separate), so a card's "5 critical" opens 5 rows. **`MaintenanceToggle`'s reason card is a portal
  on `document.body`**, positioned from the button: inside the table's `overflow-x-auto` it was clipped
  (one-row result). `ClusterSidebar` caps its height at `innerHeight - own top`, not `100vh`. Its list scroller has `scrollbar-gutter: stable`: Firefox sizes a `w-max` box without a classic
  scrollbar's ~15 px, so the scrollbar squeezed the names and sat 4 px from the 3-digit counts (measured with
  headed Playwright Firefox + `GTK_OVERLAY_SCROLLING=0`; headless Firefox always uses overlay scrollbars).
- **The Reason dropdown filters on fired policies by `policy_key`** (`?reason=`, ADR-0033 2026-11-24 update), never
  on the message (per-server text). Options come from the rows (`reasonOptions`), **most servers first** (the count shown,
  under the other filters; 2026-11-26), ties worst severity then name; a ticked reason
  follows `matchesHealth`'s in-service rule like a severity. `MultiSelect` opens its list leftwards near the window's right edge.
- **The Warranty dropdown (ADR-0070) is the last of the dropdowns.** Its status is derived in the browser from `warranty_expires_on`, the viewer's local date (`useLocalToday`,
  re-read every minute, a dependency of the derived rows so a tab open past midnight moves on) and the response's
  `warranty_expiring_days`; it is never sent and never touches health or State. Options sorted by count; a VM or a
  server never looked up has no status and matches no option. The detail page's Warranty line reads the window from
  `ServerDetail.warranty_expiring_days`, never the fleet query.
- **The inventory's filter block** (2026-12-09, ADR-0033 update; supersedes the labelled grid and the layout words in the
  bullets above and below): Search (`/` focuses it) with the count and Export beside it; a line of `aria-pressed` pills
  (the five severities, Maintenance, Donor in `--text-on-donor`, then Installed / In inventory / Available, which wrap as
  one group); a line of `MultiSelect` buttons (Vendor ... Warranty), then Stale, Duplicate Name, Duplicate Server and Name
  mismatch as buttons (each an invisible checkbox, so they stay `role=checkbox`). A picked filter reads `Vendor: hp` with
  a `Clear Vendor filter` ×. Only sidebar MCE/cluster picks still get chips. The group dividers show from 1700 px, so none
  starts a wrapped line. Keep the count and Export out of the filter line: there they wrapped onto an empty line once
  filters grew. In Playwright a pill is `getByRole("group", { name: "Health" })` + a button; a dropdown is `#filter-<name>`.
- **A server installed in a UPI cluster with `-seed-` in its name shows that name as its MCE, with no Cluster**
  (`rows.ts` `withSeedMce`, 2026-12-09), so the table, sidebar, filters and export agree. By the cluster name, never the
  server's. A server with a `-seed-` MCE *and* a cluster is not listed or filtered under that MCE (`listedMce`). Inventory page only: the API still returns it as `cluster_name`.
- **`HealthSeverity` has five values** — `INFO` was retired 2026-09-13;
  `SEVERITY_GLYPH`, `SEVERITY_ORDER`, `StateBadge`, `HealthBadge` and the
  inventory's Health filter list must stay in step with the enum.
- **A new health category** touches `evaluate.CATEGORIES`, `Health`,
  `health_from_state` *and* the frontend's `HealthSummary`/`OverviewTab`
  — the frontend's `POLICY_CATEGORIES` (deleted 2026-12-05, nothing read it) listing `gpu` while the rollup skipped it is how
  a failed GPU read HEALTHY overall until 2026-09-13. Current set: memory,
  storage, `raid` (2026-10-13), network, connectivity, power, gpu, `bmc` (added 2026-10-01), `name` (2026-11-05, ADR-0057: capacity-vs-name and BMC-vs-name site; `name.has_data` is false with nothing to compare, and the row is hidden while Unknown);
  `cpu` was removed then. The Overview breakdown shows Connectivity only for the fabric collectors
  (UCS_CENTRAL/UCS_MANAGER/INTERSIGHT) and RAID only for OPENMANAGE, REDFISH_STANDALONE, UCS_CENTRAL and UCS_MANAGER; a KUBEVIRT VM shows no BMC or Power row (ADR-0058); RAID carries the BMC label,
  method and (when Unknown) the reason beside the badge from `hardware.storage.raid`.
- **A KubeVirt VM's Overview "Host" row fetches `GET /servers/{id}/vm-host` from `HostValue`**, a child mounted only
  when `vm_host` is non-null (ADR-0059): `OverviewTab` itself holds no query, so a physical server never calls it and
  the tab's tests render without a `QueryClientProvider`. Keep a new fetch there the same way.
- **Playwright: if you add a page with sibling `<select>` fields, do not
  use `getByLabel`.** A real Chromium quirk makes a `<label>`'s computed
  name include every nested `<option>`'s text, so "Source" resolves to
  `"SourceSITE_CUSTOMMANAGER_CUSTOMVENDOR_CUSTOM…"` and collides with the
  Vendor field. ADR-0008 has the XPath workaround; the `labeledField`
  helper that implemented it was removed with the editor pages, so the
  next form page will hit this cold. **A second `getByLabel` trap, hit
  renaming "Maintenance only" to "Maintenance" (2026-09-16, broke CI):**
  `getByLabel` matches any accessible name, not just a `<label>` — the
  inventory row's `aria-label="Put X into maintenance"` buttons made a
  bare `getByLabel("Maintenance")` a 51-element strict-mode violation.
  Scope with `getByRole("checkbox", { name: ... })` for a toggle, or
  the Maintenance pill in the "Health" group. `role: "checkbox"` excludes every button. **A third one, same day
  the BMC column shipped (also broke CI, also missed locally because
  `npm run test/lint/typecheck/build` never runs Playwright — only
  `npx playwright test` does):** an inventory row now carries two
  `<a>`s (Name, BMC), so `row.getByRole("link")` and
  `getByRole("link", { name: server.name })` both go ambiguous — the
  BMC link's `aria-label` ("Open BMC console for `<name>`") contains
  the plain name as a substring. Scope a row-level link query to
  `row.locator("td").nth(1)` (the Name cell; the first holds the row's Fetch button); scope a page-level one
  with `{ name, exact: true }`. **Any new element added inside a table
  row is a candidate for this — re-run `npx playwright test` locally,
  not just the unit/lint/build gate, before pushing a row change.**
- **The Architecture page (`/architecture`) embeds pre-generated static
  HTML**, never live data: `frontend/public/architecture/*.html`, built
  from `docs/diagrams/*.json` with the `archify` skill
  (`node bin/archify.mjs deliver <type> <spec>.json <output>.html
  --quality showcase`). Adding a collector's diagram means a new spec, a
  new entry in `features/architecture/diagrams.ts`, and delivering the
  HTML into `public/architecture/` — nothing in this repo's own build
  regenerates them. An `architecture`-type spec needs `--repo-root <checkout>` on `validate`/`deliver`, and its
  viewBox must stay at about 1390 wide or node text drops under the readable size (a wider one failed
  `desktop-readability`). **The first tab, "How it works" (`HowItWorks.tsx`), is hand-written text**, not a diagram: it embeds
  `how-it-works-flow` and `server-lifecycle` by slug (they are deliberately not in `DIAGRAMS`, so not tabs, but the
  file-exists test lists them) and must not quote counts or intervals a diagram owns. **The tab bar is a full tab pattern**: one Tab stop (roving `tabIndex`), arrow keys/Home/End move and wrap, and `#architecture-panel` is the `tabpanel` labelled by the active tab; keep that when adding a tab. `docs/architecture.md`, "Architecture diagrams" has
  the full contract.
- The gate for any frontend change is
  `cd frontend && npm run lint && npm run knip && npm run typecheck && npm run test -- --run && npm run build`
  (`/gate --frontend`). knip (2026-12-05, `knip.jsonc`) fails on an unused file, export or dependency: delete it, or
  un-export a symbol only its own module uses; a file run by hand rather than imported goes in `scripts/*.mjs` (its
  `entry`). E2E (`npm run test:e2e`; seed `--epoch 0` then `--epoch 1` so health-change events exist) needs the backend and dev
  server running.
- **Every count on a Sites card is a link into the inventory** (critical, major, warning, unknown,
  maintenance, installed, available; `CountLink`, a `role="link"` span because anchors cannot nest).
  A card whose hover border equals its resting border looks dead: the Fleet row's `emphasis` border was
  `--border-strong`, the same as the hover, so those cards had no hover until it brightened to `--text-muted`.
- **The detail header holds a second control, "Fetch now"** (`features/servers/RefreshButton`, ADR-0064,
  `aria-label` "Fetch this server's data now"): its accessible name must keep avoiding "maintenance" (the E2E asserts
  the detail page has no maintenance control) and the plain server name. Admin-gated like `MaintenanceToggle`; a
  failure also shows the API's `detail` inline (`role="alert"`), since the reason outlives the 2 s toast.
- **The audit trail UI is `features/events/`** (History tab + `/events`):
  `describeEvent`'s sentences mirror the `data` keys each backend writer
  records (ingest, maintenance, reservation, openshift_membership, prune, audit
  retention `AUDIT_PURGED`);
  a new `EventType` or renamed `data` key needs a case and test there and
  an entry in `WRITTEN_EVENT_TYPES`. The Events page filters (Event type, Server, User, Time range,
  in that order) are all API params in the URL: `server_name` is a
  server-side substring, never resolved client-side; `since`/`until` are
  UTC ISO built from Israel-time `DD/MM/YYYY` input (`parseIsraelInput`);
  every actor is rendered by `lib/actor.ts`'s `actorLabel`.
- **The nav calls `/skill` "Claude"** (before Architecture); the page also holds the personal token (ADR-0053) and the
  `claude mcp add` command (ADR-0054, `McpSection`).
- **The `/skill` page (`features/skill/`, ADR-0052) holds no skill text**: version, prompts, files and
  allowed tools all come from `GET /api/v1/skill`, which reads the folder per request. Do not paste skill
  content into the SPA; the example prompts are the quoted phrases in the skill's `description`.
