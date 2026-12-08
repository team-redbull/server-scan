# Session log — what each unit of work shipped and surfaced

CLAUDE.md's "Where to continue right now" keeps only the single most
recent unit of work. When you finish one, move the entry that is there
down to the top of this file and write yours in its place — newest first.
`git log` and the ADR each entry names are the authoritative record; this
is the narrative a session reads to pick up where the last one stopped.

---

**2026-12-08 — fix: slow PCIe GPU scan and the 60 s proxy 504 on "Fetch now"; inventory spacing and logo.**
Branch `feat/inventory-spacing`. Each PCIe device is read once, 3 at a time (`pcieGpuConcurrency`, ADR-0016); `$expand` is used for PCIe and memory
where it returns whole bodies. Not yet
tried on the slow hardware; `/api/` in the frontend nginx waits `route.timeoutSeconds`. Collectors need the new image too.
Moved to `docs/notes/session-log.md`: the PR #58 entry.

**2026-12-08 — fix: `nodes-status` truncated `ocp-c2.1-...` hostnames to `ocp-c2` (ADR-0024 update).**
Branch `fix/dotted-conf-hostname`. Needs each `nodes-status` release (and KubeVirt collectors, which share `clean_hostname`) on the new image.
Same branch: `parse_conf_type` now reads a single letter suffix as part of the conf type (`c2.2d`, `c206d`; ADR-0074).
Also on it: the inventory filters are two rows of six (they were cut at 1440), and search finds a fabric interconnect's servers
(`ServerRow.fabrics`; UCS domain name only, Intersight has none). Also: full-width inventory with a sortable Zone column,
`?pattern=` ignores case, and Helm `recheck.redfishStandalone.enabled` (off by default, ADR-0064) lets "Fetch now" read standalone
servers; never tried against a real BMC. Moved to `docs/notes/session-log.md`: the 2026-12-06 entry (PR #57).

**2026-12-06 — three features in one PR: `smbios_serial` (ADR-0016 update), a server's zone and conf type (ADR-0074) and a switch pair's zone (ADR-0075).**
Moved to `docs/notes/session-log.md`: `Conf.rack_units` (PR #54).

**Branch `feat/aten-smbios-serial`.** (1) `smbios_serial = true` in the redfish inventory (host/group/defaults, off by default) makes
`aten.py` read `SYSTEM/@SN` from `/cgi/ipmi.cgi` and `mapping._resolve_serial` prefer it; any failure only warns. It also names the
failure stub. **Turning it on mints new documents: 27 old ones (25 `hp` board-`Version` serials + 2 serial-less stubs) are the
operator's to delete by id after the first flagged run.** Not covered: the BMC's concurrent-session ceiling (never probed).
(2) `Server.zone` (admin only, `PUT /servers/{id}/zone`, list `ZONES`) and `Server.conf_type` (read from the name, or the admin's
`conf_type_override` via `PUT /servers/{id}/conf-type`), both filters and inventory dropdowns, empty until set. No edit control in the UI yet. (3) `GET|PUT|DELETE /switch-pairs/zone` (ADR-0075): the zone of a pair of leaves or FIs, in a new `switch_pair_zones` collection.

**2026-12-02 — `Conf.rack_units`, an optional height in U (ADR-0061 added 2026-12-02).**
Shipped as PR #54 (merged). `Conf.rack_units: int | None = None`: absent or `null` loads fine and is
never `unreadable`; the writer must store it. `/confs` has a Size column (`2U`), a Height line under Identity and searches by
it; the fake confs store it by model. No server link: a conf is still not tied to a server.

**2026-12-02 — eight ACI job knobs are Helm values and live-editable (ADR-0073 update 2026-12-02).**
Moved to `docs/notes/session-log.md`: down NICs keep their data, the two Dell critical rules, the live ACI recheck (PR #52).

**Branch `feat/aci-cached-server-concurrency`** (stacked on PR #52). `aci.cachedServerConcurrency`, `interfaceConcurrency`,
`rateLimitWaitsSeconds`, `portErrorGraceSeconds`, `writeAttempts`, `credentialReloadSeconds`, `maxBadLogins` and
`bcsTimeoutSeconds` render ConfigMap `<release>-aci-tuning` (mounted at `/etc/aci-tuning`, no subPath); `AciTuning`
re-reads each file on every use, so `oc edit configmap` changes a running job. Argo or `helm upgrade` resets it. A new
knob goes in `app.infrastructure.aci.tuning`, `serverScan.aciTuning` (`_helpers.tpl`), `values.yaml`, `.env.example`, ADR-0073.

**2026-12-02 — down NICs keep their data, two critical rules, live ACI recheck (ADR-0073 update 2026-12-02).**
Moved to `docs/notes/session-log.md`: the first-live-run fixes (PR #51, released as 7.5.0: `/mac_location` fallback,
`network.not_trunk`, search by leaf; upgrade collectors before server-scan once, drop `aci_interface_cache`).

**Branch `feat/aci-down-nics-live-recheck`.** A link-down NIC is looked up and keeps its details; the Connectivity tab
shows host NICs then the iDRAC port; `network.idrac_link_down` and `network.aci_fewer_than_two_nics_up` (Dell, CRITICAL);
"Fetch now" and `/servers/available` re-read `aci` through `AciLiveRefresh` when `aci.liveRecheck.enabled` (off by
default: it mounts the BCS accounts into the API pod). Not verified on real hardware.

**2026-12-01 — fixes from the first live ACI run (PR #51, 7.5.0).** Plain ports sent whole, a new connection per lookup
with a 36 s gap, one retry, the interface cache removed; `/mac_location` fallback for iDRACs with no switch view
(`vpc_dual_homed`, `mac_not_learned`); `network.not_trunk` for Dell hosted-cluster servers; `/servers` search by leaf and
MAC; unknown policy metrics skipped. Upgrade the collectors release first, drop `aci_interface_cache` once.

**2026-12-01 — the ACI job writes server by server and re-reads its credentials (ADR-0073 update).**

**Branch `feat/aci-per-server-writes`.** `AciMappingService` writes each server as soon as it is resolved. The CronJob
mounts its credentials as files (`INVENTORY_ACI_CREDENTIALS_DIR`), so a BCS user added mid-run is picked up; every
failed BCS login is ERROR, rejected or retried only after a cooldown. A rate limit on every account is waited out
(70 s, 300 s, 600 s) instead of skipping the MAC. Reviewed by Codex and four agents; their
findings are fixed (ADR-0073 update). `httpcore` is pinned to INFO: its DEBUG trace printed Redfish session tokens.

**Open:** BCS is unverified live (the first live run hit the rate limit; watch `aci.bcs_rate_limited` and `aci.waiting_for_rate_limit`). **Next, agreed
with the operator:** a live Dell recheck on refresh and `/servers/available` (iDRAC plus `/interface_info` only, never
`/leaf_port_by_mac`) and a CRITICAL health policy for a `HOSTED_CLUSTER` server with any linked NIC in `access` mode.

**2026-11-30 — the ACI job moved to the `server-scan` chart (ADR-0073 update).**

CronJob `<release>-aci-map`, values `aci.*` (was `collectors.aci` in `server-scan-collectors`): the collectors chart is
only for what collects servers (operator). It has its own required iDRAC login, `aci.idracUsername`/`idracPassword`
(`INVENTORY_ACI_IDRAC_*`), with no OpenManage fallback (operator). Pushed straight to `main` at the operator's request.

**Open:** BCS is unverified live (the first real run is its field pass; watch `aci.bcs_rate_limited`).
`aci.siteFabricMap` must be filled before enabling. **Next, agreed with the operator:** a live Dell recheck on refresh
and `/servers/available` (iDRAC plus `/interface_info` only, never `/leaf_port_by_mac`) and a CRITICAL health policy
for a `HOSTED_CLUSTER` server with any linked NIC in `access` mode (supersedes ADR-0073's "no per-server refresh").

**2026-11-30 — ACI leaf-port map for Dell servers (ADR-0073).**

**Branch `feat/aci-leaf-mapping`.** New weekly job `tools.collect_aci` (collectors chart `collectors.aci`, off by default,
`INVENTORY_ACI_*`): iDRAC `DellSwitchConnections` (OME iDRAC login) -> BCS `/leaf_port_by_mac` (paced, multi-account) and
`/interface_info` -> `Server.aci` (leaf, port, AEP, trunk/access, vPC policy, bindings, LLDP/CDP per NIC), Mongo caches
`aci_mac_cache`/`aci_interface_cache`, `ACI_CHANGED` events, a Dell Connectivity tab grouped by leaf, seeded fake data.

**Open:** BCS (bodies, token-expiry marker, rate limit) is unverified live by this repo: the first real run is its field
pass (watch `aci.bcs_rate_limited`; the default pacing is above the documented 50/h). A cold first run takes hours.
`collectors.aci.siteFabricMap` must be filled before enabling (empty = exit 2). Operator decided 2026-11-30: every role
sees `aci`, bmhgen does not consume it (ADR-0073). Added the same day: MAC-cache invalidation (`--purge-mac-cache`,
`macCacheDays`), a 1-day interface cache, aligned leaf cards, and the Jobs page's "Run without cache" (ADR-0055). **Next, agreed with the operator, a second PR:** a live
Dell recheck on refresh and `/servers/available` (iDRAC plus `/interface_info` only, never `/leaf_port_by_mac`) and a
CRITICAL health policy for a `HOSTED_CLUSTER` server with any linked NIC in `access` mode. That replaces ADR-0073's
"no per-server refresh".

**2026-11-26 — Blocked users (ADR-0072), the renamer's name skip list, and MCE = `-mce-`/`-seed-`.**
Moved to `docs/notes/session-log.md`: the fleet rename sweep (ADR-0071, PRs #46/#47).

**PR #48, branch `feat/blocked-users-and-rename-skip`.** `INVENTORY_BLOCKED_USERS` (Helm `auth.blockedUsers`) refuses a
listed user after the bind, and their session and personal token per request; `DOMAIN\user`/`user@domain` entries are
reduced to `user`. `renamer.job.skipNameContains` (default `-mce-,-seed-`) keeps a server away from the renamer, at
selection and again before each chunk. The system MCE rule is `-(mce|seed)-` at order 1, ahead of `^ocp-` (2); bootstrap
re-syncs existing databases. Reviewed by Codex, security, Python, docs-drift, stored-shape, Helm and `/code-review`.

**Open:** a name with `mce` but no dash on each side (`mce-hub-01`) is now UPI and no longer skipped by the renamer; list
current MCE servers lacking `-mce-`/`-seed-` before deploying. The fake fleet has no `-seed-` name.

**2026-11-26 — Fleet rename sweep (ADR-0071), and `cluster-monitoring-config` removed from the chart.**
Moved to `docs/notes/session-log.md`: warranty (ADR-0070) and the Reason dropdown sorted by count.

**Shipped as PR #46 (v7.0.0), then `renamer.caPem` as PR #47 (v7.1.0).** The server-scan chart no
longer renders `cluster-monitoring-config` (`metrics.userWorkloadMonitoring` removed; cluster-wide, belongs to whoever
configures the cluster). New `tools.rename_fleet` + CronJob `rename-fleet` every 5 minutes (Helm `renamer.*`,
`INVENTORY_RENAMER_*`), report-only by default, `RENAME_REQUESTED` events with a 24 h cooldown.

**Open:** the renamer's batch response is assumed to key each result by `idrac_ip` (Cisco profile names too); verify
against the live renamer in report-only before setting `reportOnly: false`.

**2026-11-26 — Warranty from the operator's collection (ADR-0070), and the Reason dropdown sorted by count.**
Moved to `docs/notes/session-log.md`: the inventory column-width unit (PR #42).

**Shipped in PR #44 and PR #45 (v6.14.0).** The Reason options are
most servers first. Each physical server's warranty end date is copied from `MongoDB-Nitur.warranty-excel-new`
(`INVENTORY_WARRANTY_*`, Helm `warranty.*`), looked up on create, "Fetch now" and a monthly `warranty-sync` CronJob, stored as
`Server.warranty`; the UI derives Expired / Expiring soon (90 days) / Active / Date not read / No record, a Warranty filter and a
line on the Overview tab; never health. Reviewed by five agents (Python, TypeScript, stored shape, Helm, Codex) and fixed.

**Decided:** the Warranty filter stays separate from Reason; the collectors chart got its own `warranty.mongoUri`/`existingSecret` (PR #45).

**2026-11-26 — The inventory table wraps long names instead of cutting them (`.claude/rules/frontend.md`).**

**Shipped (branch `fix/table-column-widths`):** fixed 112-128 px MCE/Cluster/Model columns cut real names. They are now as wide as their
longest value in the whole fleet (`features/inventory/columnWidths.ts`, canvas-measured), and because the ~1090 px box at 1440 px cannot hold
every value on one line, Name, MCE, Cluster and Model **wrap** rather than truncate: Name keeps at least 220 px and `shrinkToFit` narrows the
widest of the other three first, so nothing is cut and nothing scrolls sideways. The "Contested with" chip wraps under the cluster name instead
of spilling into Model (a bug on `main` too). Rows with a long name are two lines tall, so about 8 rows show at 1440x900 instead of 10.

**Open:** the operator's real names are longer than the seeded ones; if most rows end up two lines tall, a collapsible cluster sidebar
(~250 px) is the next lever. The Clusters page was not changed (its Name column has ~540 px).

**2026-11-26 — OneView reports NIC link state from `/networkAdapters` (ADR-0022 and ADR-0027 updates).**
Moved to `docs/notes/session-log.md`: the OME exact-match unit (ADR-0069), with its /servers and /clusters work and the Cisco missing-disk policy.

**Shipped (branch `feat/oneview-nic-link-state`):** `portMap` has no link state, so each HP server's `/networkAdapters` (verified live by
the operator, `X-Api-Version: 6000`) is read as a third bounded per-server fan-out (`_Fanout`, shared with PSUs and processors; always on — the on/off switch shipped in PR #41
was removed the same day at the operator's request; `_NIC_LINKS_CONCURRENCY` / Helm `nicLinksConcurrency`, default 8, stays), in `get_one` too.
`Ports[].LinkStatus` is joined onto the `portMap` NICs by MAC, then by a unique `deviceName`/`portNumber`; the NIC list and `nic_macs` are
untouched. **Unread is per port** (`ProviderNic.link_state_read=False`): ingest keeps that port's stored state and lists
`network.interfaces.link_state` unread; the interface is stored `link_state_kept: true`, the Network tab marks it "unconfirmed" and
`/servers/available` serves it as `UNKNOWN` (operator's call). The reviewers caught that a per-server flag let one stub
adapter flap a bonded server CRITICAL. The `network.all_unknown` OneView exemption is kept on purpose (rollout order, ADR-0027 update).

**Open:** how many HP servers turn CRITICAL on the first run (all links down or exactly one up) is unknown until it runs against the real
estate; a `--dry-run` there would tell (operator accepted). The fake keeps the same ~1 in 25 OneView servers unread every epoch, so a kept state never shows in dev.
`tools/verify_oneview.py` has no `/networkAdapters` probe.

**2026-11-25 — The live OME lookup matches exactly and joins on `TargetId` (ADR-0069).**

**Shipped (branch `fix/ome-exact-profile-match`):** on the operator's OME, `$filter=TargetName eq '10.0.0.1'` is a **prefix match** returning
`10.0.0.1` and `10.0.0.10`-`.18` unsorted, and `OpenManageProvider._discover_one` (the `get_one` behind "Fetch now" and the
`/servers/available` recheck) took `profiles[0]`, so a refresh could name a server after its neighbour. Now every filtered result is
re-checked for equality (`_exact`), the profile joins its device by `TargetId == Device.Id` (OME cannot filter on `TargetId`: 501
`CGEN1006`), and an ambiguous match is refused. The scheduled collector joins in Python and was never affected. **A vendor
`$filter eq` result is a candidate list, never `[0]`.**

**Also on this branch:** /servers sorts by BMC (`bmc_host`; an address search defaults to it) and the inventory and Clusters tables use fixed column widths so a long name no longer resizes them (`.claude/rules/frontend.md`); the Clusters page got a cluster count, a type filter (cluster nodes / MCE agents), a status filter, a name search and the order most servers held first (ties alphabetical), all client-side.

**Cisco:** a `missing` UCS disk is now CRITICAL (`raid.drive_missing`, ADR-0068 update) and leads the reasons; a degraded-but-present disk stays MAJOR; a present disk that is itself failed is still MAJOR (open question for the operator).

**Open:** the id equivalence was checked on one server; the audit left the UCS Central name fallback, Redfish `servers[0]`, the UCSM serial
check and Intersight `Serial eq` first-wins (ADR-0069, "Other lookups audited"), each its own decision.

---

**2026-11-24 — A Reason dropdown filters the inventory by fired health policy; the Type dropdown is gone (ADR-0033 update).**

**Shipped (branch `feat/health-reason-filter`):** each `ServerRow.health_reasons` entry carries `policy_key`/`policy_name`;
the inventory's last dropdown, **Reason** (`?reason=<policy_key>`, repeated), lists every policy fired in the fleet
(`rows.ts` `reasonOptions`, no endpoint) with counts, and keeps a row carrying any ticked one, ANDed with Health and
following its in-service rule. The Type dropdown was removed; `?server_type=` still filters via the Sites links.

**Open:** a reason option shows no severity marker (the list is only ordered worst first); an Unknown still has no reason
to filter on (`network.all_unknown` records none).

**2026-11-24 — Hovering a non-Healthy State badge lists its health reasons (ADR-0033 update).**

**Shipped (branch `feat/health-reason-hover`):** `ServerRow.health_reasons` (`{severity, message}` per fired policy,
projected from `health.reasons`) and a native `title` on `StateBadge`'s severity pill, most severe first, like the Maint
chip's reason. Healthy has none; an Unknown with no fired policy shows a generic line (unreachable, or no definite reading).

**Open:** an Unknown's cause is not on the row (`network.all_unknown` records no reason), so its hover cannot name it; the
detail page's Overview still has the per-category breakdown.

**2026-11-22 — A degraded Cisco virtual drive is a finding, and its missing disk is reported (ADR-0068).**

**Shipped (branch `fix/cisco-missing-disk-degraded-vd`):** rack-unit-21 showed HEALTHY with `vd-1000` degraded and
`disk-2` `presence=missing`: `_storage_drives` dropped the disk and no fact read the volume's health. Now a `missing`
disk beside a non-optimal virtual drive on its controller is a CRITICAL drive (`health_detail=missing`), and new
facts `raid.degraded_volume_count`/`raid.failed_volume_count` drive `raid.volume_degraded` (MAJOR) and
`raid.volume_failed` (CRITICAL), UCS collectors only. The RAID verdict stays `PRESENT`; Dell/HPE are unchanged.

**Updated 2026-11-25:** a `missing` disk is now CRITICAL via `raid.drive_missing` (fact `raid.missing_drive_count`), leading the
reasons; a degraded-but-present disk stays MAJOR; a present disk that is itself failed is still MAJOR (open). ADR-0068 update.

**Also on this branch (2026-11-23):** the Architecture page opens on a hand-written **How it works** tab with two embedded
diagrams (`how-it-works-flow`, `server-lifecycle`); and `/jobs` shows each attempt of a retried collector Job with its own
start, end and length (`PodInfo.finished_at`, ADR-0055 update), because `backoffLimit: 1` retries inside the same Job.

**Open:** one live capture only (other `presence` values of a lost disk, blades, a rebuild in progress, unverified);
Intersight does not read virtual drives; the missing leg is kept out of the OS/data disk buckets (`_LOST_LEG` in `facts.py`).

**2026-11-19 — Retire a destroyed cluster: `GET /openshift/clusters`, `POST .../decommission`, the Clusters page (ADR-0067).**
**Shipped (branch `feat/cluster-decommission`):** a membership job dies with its cluster, leaving servers `INSTALLED`, a
`membership_runs` record and two firing alerts. Jobs are listed with `silent` (no run for 7 days,
`INVENTORY_OPENSHIFT_SILENT_AFTER_SECONDS`) and a timer in the API (`INVENTORY_OPENSHIFT_SILENT_CHECK_SECONDS`) records
`CLUSTER_NOT_REPORTING` once per silent stretch; an admin decommissions one (frees its servers, drops its record, audits
`CLUSTER_DECOMMISSIONED`); the Clusters page, a banner on Sites and on a silent cluster's server detail.

**Open:** no automatic release (deliberate); a cluster no job ever wrote a record for is not listed; the threshold is not a Helm value.


**2026-11-19 — Delete a server: `DELETE /api/v1/servers/{id}[?force=true]` (ADR-0065).**
**Shipped (branch `feat/delete-server`):** admin-only delete; 409 `SERVER_DELETE_BLOCKED` (reasons in `details.blockers`)
while the server is in use by OpenShift, holds a live reservation or is in maintenance, unless `force=true`;
`SERVER_DELETED` audited with `forced`/`overridden`; the detail page's "Remove" (type-the-name dialog, "Remove anyway").

**Open:** a server its manager still lists comes back on the next collector run (no ignore list); no bulk delete or undo.

---

**2026-11-17 — "Fetch now": `POST /api/v1/servers/{id}/refresh` reads one server from its manager (ADR-0064).**
**Shipped (branch `feat/server-refresh`):** `POST /api/v1/servers/{id}/refresh` (admin) runs
`available_servers.fetch_live` (now shared with the `/servers/available` recheck) for one server, 409
`SERVER_REFRESH_UNSUPPORTED` / `SERVER_NOT_AT_MANAGER`, 503 on a vendor failure, `SERVER_REFRESHED` audited; the detail
page's "Fetch now" button (`RefreshButton`). `INVENTORY_FAKE_MANAGERS=seed:count[:epoch]` (development only) makes every
live read answer from the fake fleet.

**Open:** a refresh is one more `get_one()` caller with no per-manager cap (still parked, item 1 below "Explicitly NOT
done yet"); `REDFISH_STANDALONE` and a hub's `KUBEVIRT` servers cannot be refreshed from the API (409 by design).

---

**2026-11-17 — inventory: BMC copy button, Type filter (`server_type`), Sites card health bar and Physical/VM/vendor links, every severity hides maintenance.**
**Shipped (branch `feat/server-type`):** the BMC cell has an open and a copy icon (hover shows the address); `server_type` (`physical`|`vm`, derived from
the vendor by `server_type_of`, only `KUBEVIRT` is a VM) is on `ServerRow`/`ServerDetail`, under the model on the detail page, and a **Type** dropdown sits
between Source and Site; each Sites card has a stacked health bar (maintenance included) and Physical, VM, Dell, Cisco, HPE, Standalone rows that link into
`/servers`; a ticked health severity now lists only servers in service (Maintenance ticked brings them back; ADR-0046 2026-11-17), and `GET /sites`
`by_health` counts in-service servers only so a card's count equals its list.

**Open:** nothing measured in a browser (no Chromium could launch): the BMC column's added width at 1440 px and Playwright were not run locally; there is no
API `server_type` filter on `GET /servers` (frontend filter only).

**2026-11-16 — `POST /servers/available` locks, checks and returns one server; `max_health` replaces `health` (ADR-0063).**
**Shipped (branch `feat/available-reserve-and-verify`):** `GET /servers/available` reads Mongo only and takes `max_health` (the old `health` is a 400);
the new `POST /servers/available` (admin) claims a candidate with a probe lease (`ReservationService.try_claim`), live-rechecks it while
locked, then extends it to `ttl_seconds` and audits `SERVER_RESERVED`, or releases it (`release_claim`, no event) and draws the next, at most
`INVENTORY_AVAILABLE_MAX_ATTEMPTS` (5) live checks per request; every miss is a 503 `NO_AVAILABLE_SERVER` with `details.reasons`.

**Open:** the per-manager concurrency cap on live rechecks is still parked; the POST is not idempotent by `workflow_id` (a retry takes another
server, the first frees itself at its TTL); the Temporal workflows must move to the POST and to `max_health`.

**2026-11-15 — one failed server never aborts a run: a `COLLECTION_ERROR` stub with the cause (ADR-0062).**
**Shipped:** every provider guards one server's mapping (`ServerInventoryProvider._contain_server_failure`: log
`<vendor>.server_failed`, `_record_error`, count) and yields a `reachable=False` stub (`unreachable_reason=COLLECTION_ERROR`, new
`unreachable_detail`, in `ServerSummary`/`ServerDetail`, the UI Overview and the skill docs) that carries the serial so ingest
updates the same document. Exit 3, or exit 1 when at least 5 and over 20 % of the fleet failed (`is_systemic_failure`). Also:
`parse_bmc_address` never raises, UCS Central keeps a failing domain's collected servers, Redfish drops only a bad
`ComputerSystem`, the BMC probe never loses a batch, OneView `get_one` raises on anything but a 404, UCS `_as_int` returns `None`
for an unreadable count, per-server log lines carry host/system/path, silent `get_one` `None`s are logged.

**Open:** `BmcProbedProvider` does not count its own probe failures in `server_failures`; `RedfishStandaloneProvider.get_one`
can now return a `COLLECTION_ERROR` stub that `/servers/available` persists; the systemic threshold (5 / 20 %) is a judgment, not measured.

**2026-11-11 — a Confs tab: server configurations read from a `confs` collection (ADR-0061).**
**Shipped (branch `feat/confs-tab`):** `GET /api/v1/confs` and `/confs/{conf_id}` (any role, unpaginated, uncached, natural `conf_id`
order); `Conf` reproduces the operator's schema field for field, `_id` never read, `conf_id` indexed non-unique, a malformed document
skipped and named in `unreadable`; `/confs` page ("Confs" after "Servers") with search and expandable rows; 20 fake confs replaced by `conf_id`
by `tools.seed_inventory` (`providers/fake/confs.py`). **`server_count` is not read** (operator, 2026-11-12): no
field, no column; a stored one is ignored. **Revised the same day to the writer's second schema:** the name (`conf_name`, was `name`)
is not read either (operator), so the table's column is Part number, "Unmapped" when `null`; new `gpu_vram_gb` (VRAM per GPU);
`ram.total_gib` 0 shown as a failed scan; cache keys read as `l1/l2/l3` *or* `11/12/13` (`AliasChoices`). **Third schema, same
day:** disks are `{count, type, capacity_tb}` (no model/protocol), adapters `{count, ports, speed}` (no model), GPUs grouped by
model, no `detected` wrapper (one document per conf, confirmed).

**Open, for the operator to confirm:** who writes `confs` (Server Scan assumes another system and never writes it); that adapter
`speed` is Gb/s (the UI says so); whether `gpus: []` beside a non-zero `gpu_count` still occurs; a conf is not linked to a server.

**2026-11-10 — collectors split into their own chart, `deploy/helm/server-scan-collectors`; one KubeVirt collector per cluster (ADR-0060).**
Moved to `docs/notes/session-log.md`: the bounded-error-detail unit (ADR-0002 addendum).

**Shipped and deployed:** server-scan 5.0.0 (PR #18) moved every collector CronJob, the credentials Secret and the Redfish inventory
into the new chart (server-scan keeps API, UI, prunes and a `recheck` block). Same image; CI pins only server-scan, collectors are
bumped by hand after it. `KUBEVIRT` managers are `mgr_kubevirt_<slug>` (cluster name required); run gauges have a `manager` label
and `ServerScanCollectorRunStale`; the hub API never rechecks a VM (`skipped_foreign` guard). Live on cluster-2qsc5: Argo app
`server-scan-collectors` (redbull-platform#13, image 5.0.0, `fake` only) in namespace `server-scan`, run from the Jobs page.
Tested end to end on cluster-64spr first (both shapes, real VMs). The fake seeder now also deletes the legacy `mgr_kubevirt`
(a fake-only hub has no KubeVirt run to do it).

**Open:** bump redbull-platform's `gitops/charts/server-scan-collectors` `image.tag`/`appVersion` to the release carrying the seeder
fix (until then the hub keeps a stale `mgr_kubevirt`). No KubeVirt-cluster Application exists yet, and the hub's own KubeVirt
collection is off (its facade login would need `collectors.existingSecret`, not a plaintext value). `deploy/grafana` panels still
split collectors by `source_provider` only.

---

**2026-11-09 — every string in an error body is cut to 1,000 characters (ADR-0002, 2026-11-09 addendum).**
Moved to `docs/notes/session-log.md`: the VM-host unit (ADR-0059).

**Shipped:** `app.exception_handlers._problem_response` cuts `detail` and every string inside `details` to `MAX_ERROR_TEXT_CHARS`
(1,000) with a `… [N more characters cut …; see the server log for request_id …]` marker and a `request.error_detail_truncated` log line;
`recheck_failure_reason` bounds a vendor's exception text to 500 in the `/servers/available` 503 (full text in `available.recheck_failed`).
Why: the workflows' add-server-to-mce failed with Temporal's "Failure exceeds size limit." after its client copied an error body over
2 MiB whole; the workflows repo caps what it copies too (its own PR).

**Open:** which response was over 2 MiB is still unknown — the failed run's ServerFailure `cause` (first 512 KiB) names its status;
`main`'s 404 cannot be that large. Merged as PR #17.

---

**2026-11-08 — a KubeVirt VM records the node it runs on, resolved to its bare-metal server when read (ADR-0059).**
Moved to `docs/notes/session-log.md`: the `KUBEVIRT` collector unit (ADR-0058).

**Shipped:** the fork's `Oem.KubeVirt.NodeName` (change 11, `139404d` on fork `main`); `Server.vm_host` (`cluster_name`, `node_name`, names
only), `INVENTORY_KUBEVIRT_CLUSTER_NAME` / Helm `collectors.kubevirt.clusterName`; uncached `GET /servers/{id}/vm-host` (membership, then name);
the Overview "Host" row with the host's CPU; `host-model`/`host-passthrough` stored as no CPU model; fake VMs on same-site hosts. Live on
cluster-2qsc5 (`docs/kubevirt-collectors.md`, second pass): the platform's Argo `kubevirt-redfish` app now runs the fork image (redbull-platform).

**Open:** `MEMBERSHIP` resolution was never seen live (cluster-2qsc5's nodes are AWS instances, not inventoried). Test release `ssk` in
`server-scan-kubevirt` and VMs in `server-scan-vms` on cluster-2qsc5 (`helm uninstall ssk -n server-scan-kubevirt`, `oc delete ns` both).
`frontend/Containerfile` fails under buildah (`npm ci` EACCES on a root-owned `/app`); CI's BuildKit is unaffected. Branch not merged to `main`.

**2026-11-08 — a sixth collector, `KUBEVIRT`: OpenShift Virtualization VMs through the kubevirt-redfish fork (ADR-0058).**
Moved to `docs/notes/session-log.md`: the Jobs page / BMC-IP site fallback unit (ADR-0055, 0056).

**Shipped:** `providers/kubevirt/` (HTTP Basic client, one 401 per run, no stub, stopped VM = links UNKNOWN), `Vendor.KUBEVIRT`,
`INVENTORY_KUBEVIRT_*`, Helm `collectors.kubevirt` (CA mounted in the CronJob and the API pod), `network.single_link_up` scoped to physical
collectors, a 4% VM tail in the fake fleet. The fork gained `SerialNumber`/`UUID`/`Manufacturer`/`Model` on branch `feat/system-identity-fields`
(`1ba743c`, pushed, no PR). Live pass on OCP Virt 4.22.12 (`docs/kubevirt-collectors.md`): run 2 `unchanged=3`, wrong password = one 401.

**Open:** whether `/servers/available` should offer a stopped VM (it never does: UNKNOWN health). `PowerState` has no field. No
Architecture-page diagram for KubeVirt. The test facade and VMs live in namespace `server-scan-kubevirt-test` (`oc delete project` removes all).

**2026-11-04 — an admin "Run job" page (ADR-0055), a BMC-IP site fallback (ADR-0056), nodes-status every 5 minutes, and a severity-edge fix.**
Moved to `docs/notes/session-log.md`: the "Claude" page, personal tokens and MCP server unit (ADR-0052-0054).

**Shipped:** `/api/v1/jobs` (admin-only, real Jobs from a CronJob's `jobTemplate` via httpx, 409 while one is unfinished, logs in a card, `enabled`
per job from the chart's `jobs-catalog` ConfigMap); `INVENTORY_SITE_BMC_PREFIXES` as the last site fallback; `nodes.schedule`/`agents.schedule`
`*/5`; the last inventory row keeps its severity edge (`last:border-b-0`).

**Open:** the Kubernetes path was only tested against a mocked API: on a real cluster with `jobTrigger.enabled` check the CA path, `limitBytes` and
RBAC. Two admins within the same second can both pass the 409 check. `membershipSilentForSeconds` (1800) was left at six missed cycles.
The Jobs page and the BMC fallback were never exercised against real hardware; fake servers all carry a site in their name.

**2026-11-01 — a "Claude" page (`/skill`) with the live-read skill, personal API tokens and a read-only MCP server (ADR-0052, 0053, 0054).**
Moved to `docs/notes/session-log.md`: the MCE Agent UID unit (ADR-0041 update).

**Shipped:** `GET /api/v1/skill` (+ `/download`, reads `INVENTORY_SKILL_DIR` / `/app/skill` per request, the image copies the
skill); one hashed, read-only personal token per user (`/api/v1/auth/token`, `api_tokens`, 90 days, acts as
`token:<username>`, `TOKEN_CREATED`/`TOKEN_REVOKED`); `tools/mcp_server` (eight read tools, `/mcp`, Helm `mcp.enabled`).

**Open:** the page was never seen in a browser here (no usable Chromium in this WSL), and the MCP was not connected from a real Claude
Code over HTTP. Check the air-gapped mirror carries `mcp==1.30.0`. Refused writes by a token are not audited; membership is not re-checked.

**2026-11-01 — an MCE Agent is identified by its CR `metadata.uid`, and a run writes a server once (ADR-0041 update).**
Moved to `docs/notes/session-log.md`: the rename-event and byte-units unit (ADR-0051).

**Shipped:** `agent_uid`/`previous_agent_uid` on `OpenShiftLifecycle`, `_claim_history`/`_same_claimant` keyed on the UID
(one Agent unbinding and rebinding is no longer "contested" with its own MCE), `_apply_all` chaining several claims on
one serial in memory so a run writes once and the stored state settles on `INSTALLED`, fake-fleet UIDs, tests.

**Open:** not seen on real data. Two MCEs holding one serial still flip the state every run (detection only, no
precedence rule; the fix is deleting the stale Agent CR); the first Agent write over a pre-UID value clears its history once.

**2026-11-01 — a server rename is its own `SERVER_RENAMED` audit event; storage shows as decimal TB, memory/VRAM as GiB, and policy templates gain `{x:tb}`/`{x:gib}`/`{x:tib}` (ADR-0051).**
Moved to `docs/notes/session-log.md`: the iDRAC-reset unit (ADR-0050).

**Shipped:** `EventType.SERVER_RENAMED` from `IngestService._emit_transition_events`, the Events UI sentence and
filter, byte-unit format specs in `health/template.py`, the `storage.name_capacity_mismatch` message in TB, the
Hardware tab's `formatMemory`/`formatStorage` (it labelled base-1024 values KB..TB), tests, the API skill's event enum.

**Open:** events written before this keep the "bytes" wording (append-only); the fake fleet never renames a server.

**2026-10-28 — the OPENMANAGE collector restarts the iDRAC of a Dell server whose disks or NICs are all UNKNOWN; `CLASSIFICATION_CHANGED` carries the rename (ADR-0050).**
Moved to `docs/notes/session-log.md`: the CI speed-up unit (ADR-0049).

**Shipped:** `BmcResetService` (called from `IngestService.ingest()`), `reset_trigger`, `IdracResetter` over a new
never-retrying `RedfishClient.post`, `EventType.IDRAC_RESET`, `INVENTORY_IDRAC_RESET_*` / Helm
`collectors.ome.idracReset` (report-only, 12 h, 10 per run), `name_from`/`name_to` on `CLASSIFICATION_CHANGED`, the
Events UI sentence, unit tests plus `tests/integration/test_ingest_idrac_reset.py`.

**Open:** nothing has touched a real iDRAC. Before `reportOnly: false`, read a real run's `idrac_reset.not_sent`
lines and confirm the `JobState` values, that `$expand=*($levels=1)` on `/redfish/v1/JobService/Jobs` is honoured, and
that the shared account holds Configure Manager. The seeded fake fleet has no all-UNKNOWN Dell (convention 10: not added).

**2026-10-25 — CI 6m11s to 2m21s (measured): tests do not sleep or wait for a poll, pytest runs `-n 4`, images prebuild in parallel (ADR-0049).**
Moved to `docs/notes/session-log.md`: the all-UNKNOWN NICs/disks unit.

**Shipped:** `_no_backoff` in `test_redfish_collector.py` and a 0.01 s `serve_forever` poll in `RedfishFixture`
(131 s to 51 s sequential locally, 18 s with `-n 4`); per-worker Mongo/Redis in `tests/conftest.py`;
`pytest-xdist==3.8.0`; coverage only on `main`; health checks every 1 s; the Playwright cache keyed on its version;
a main-only `prebuild` job that `publish` needs. Also on `main` the same session: the Sites "unknown" link and
Fleet hover, and the Include/Hide/Only maintenance control (ADR-0046 update), the setuptools and npm audit fixes.

**Open:** E2E (86 s, of which 22 s is pulling and starting Mongo/Redis) is now the longest job and the next
target; test is 80 s, publish 36 s; the 3D datacenter proof of concept lives only on
the `datacenter-3d` branch.

---

**2026-10-21 — all-UNKNOWN NICs or disks make a server UNKNOWN overall, NICs sorted by name (ADR-0027 and ADR-0032 updates).**
Moved to `docs/notes/session-log.md`: the RAID health category / ADR-0048 unit.

**Shipped:** `facts.py` emits `network.all_unknown` / `storage.all_unknown`; `evaluate_health` turns overall
HEALTHY into UNKNOWN when either is true (a worse category still wins; OneView is exempt from the NIC half
because it never reads link state). `ServerDetail.network.interfaces` and `/servers/available` `interfaces[]` are
returned in natural order of `name`, never `os_name` (Cisco `enoN` stay positional over the stored order).
`/servers/available` already excluded UNKNOWN, so those servers drop out of the pool. Audits fixed in the same
push: `certifi` 2026.10.19 (PYSEC-2026-4320), `vite` via `npm audit fix`.

**Open:** Intersight and standalone Redfish with no `LinkStatus` are NOT exempt, so their all-UNKNOWN-NIC servers read
UNKNOWN (operator may want Intersight exempted); a server with no interface listed is not covered
(`?min_nic_macs=` stays that gate); fleet counts and Grafana shift on the next collector run.

**2026-10-13 — RAID health category, three-state RAID 1 detection for OpenManage and standalone Redfish, Connectivity hidden outside Cisco (ADR-0048).**
Moved to `docs/notes/session-log.md`: the `/servers/available` timeouts / stored-DN UCS recheck unit.

**Shipped (uncommitted until reviewed):** new `raid` health category; the Redfish collector reads each `Storage`
member's `Volumes` (plus HPE `SmartStorage`) and stores `hardware.storage.raid = {state, method, bmc, reason}`:
PRESENT (any RAID1), ABSENT (Dell and HPE trees only, fully read) or UNKNOWN (DGX software RAID, Supermicro, old
BMCs, errors; never a fault). `raid.os_mirror_missing` is CRITICAL on ABSENT, scoped to OPENMANAGE and
REDFISH_STANDALONE. Overview breakdown: RAID row for those two collectors (BMC label, method, reason), Connectivity
only for UCS_CENTRAL/UCS_MANAGER/INTERSIGHT. Grafana: "Servers without RAID" stat after Contested servers, alert
`ServerScanServersWithoutRaid`, "Logins per day" / "Logins per hour" bars.

**Open:** nothing run on real hardware: HPE `Oem.Hpe.Links` names and `Raid` strings, a configured BOSS mirror under
`$expand`, iDRAC10 BOSS ids, a Dell with S150/S160 software RAID (would read ABSENT), the login day boundary is UTC.
Research notes: `docs/notes/2026-10-13-*.md`.

**Also (2026-10-13):** UCS (`UCS_CENTRAL`/`UCS_MANAGER`) now reports the RAID verdict too, from `storageController` and
`storageVirtualDrive` (`type="mirror"` = RAID 1; `ucs_manager/raid.py`, ADR-0048 update). Unverified: the format of
`raid_support` and old UCSM releases without the class (would read ABSENT on a RAID card).

**2026-10-11 (later) — `/servers/available` per-manager timeouts, stored-DN UCS recheck, 503 on a vendor failure (ADR-0032 update).**
Moved to `docs/notes/session-log.md`: the inventory search / Maintenance-in-Health unit.

**Shipped (uncommitted until the operator releases):** the API pod had the 15 s default while the UCS Central
CronJob runs 240 s, so a Cisco recheck died on `lsServer` as a 500. Now `INVENTORY_AVAILABLE_RECHECK_TIMEOUTS`
(Helm `serverScan.recheckTimeouts`, from each collector's own values; new optional `oneview.timeoutSeconds`/
`ome.timeoutSeconds`) gives each manager its collector's timeout; `UcsCentralProvider.get_one` reads the domain
from the stored DN (no `lsServer`, name search is the fallback); a vendor failure is `VendorRecheckError` ->
503 `SERVICE_UNAVAILABLE` naming the manager (pattern mode skips a failing candidate). Also uncommitted from
earlier: Grafana annotation `enable: false`, shorter search placeholder, `ClusterSidebar` scrollbar-gutter.

**Also (2026-10-12):** `/servers/available` 404s now say why (`is not available: it is already installed in
cluster 'x'`, `... in maintenance (reason)`; a pattern gets counts per reason; `details.reasons` carries codes
like `INSTALLED`/`MAINTENANCE`), answering from the stored document before any vendor call for installed,
claimed, maintenance and reserved servers. And every authenticated login is an audit event, `LOGIN_SUCCEEDED`
with the role or `LOGIN_DENIED` (`NO_PERMISSION`), ADR-0047.

**Also (2026-10-12, latest):** the inventory's Vendor/Source/Site/Classification/Installation/Health filters take
several values (`MultiSelect`, repeated URL params, counts over the other filters, ADR-0033 update); frontend only.

**Also (2026-10-12, later):** removing a server from its SPT left the old template (and the same shape of bug in
other fields): a mapper sent `None` for "none" and ingest keeps `None`. Now "read, none" is `""`/`()`/`0`
(Cisco, OneView, OME, Intersight templates; OneView/Intersight storage total; Redfish memory total) and three
failed-read wipes are closed (Redfish drive GETs, Intersight board join and vNIC MACs); ADR-0016 update lists what
is still open. Cisco `/servers/available` verified working by the operator after the earlier fix.

**Also (2026-10-12):** the Cisco recheck had emptied the stored document (hardware, NICs, BMC) because
`UcsManagerProvider.get_one` bucketed MOs by the SDK's CamelCase `_class_id` and skipped the profile-DN management
IP; fixed and tested against a scan (ADR-0032 update). Affected documents heal on the next UCS Central run.

**Also:** the generator calls through the Route, so `route.timeoutSeconds` (default 300) now sets the Route's
`haproxy.router.openshift.io/timeout` and a longer nginx `proxy_read_timeout` for `/api/v1/servers/available` only.

**Open:** not run against a live Central (direct single-domain lookup unverified); a load balancer in front of the
Route, if any, is outside the chart; the earlier open items stand (retention report-only flip, recheck concurrency
cap, stale Agent CR/node).

---

**2026-10-11 — inventory search exact/regex, Maintenance in Health, two UI fixes (ADR-0046).** Moved to
`docs/notes/session-log.md`: ingest write discipline and audit retention.

**Shipped (frontend only, no API change, so `server-scan-api` is unchanged):** (1) the search box takes
`"exact"` and `/regex/` besides plain substring (`parseSearch`; a bad regex shows an error and keeps every
row); (2) the Health dropdown ends with **Maintenance**, exclusive with a severity (the checkbox is gone;
E2E uses `#filter-health`), and the Sites cards' "N in maintenance" links to `?maintenance=true`;
(3) the cluster sidebar's search box stays pinned while its lists scroll, and its height is capped at the
space under its own top edge so the last cluster is reachable; (4) `MaintenanceToggle`'s reason card is a
portal on `document.body` (a one-row result clipped it inside the table's scroll box).

**Open:** Playwright (`maintenance.spec.ts`, `inventory.spec.ts`) was edited but not run locally (no browser
libs in this WSL); the sidebar height fix was reasoned, not measured; the earlier open items from
2026-10-07 stand (retention report-only flip, recheck concurrency cap, stale Agent CR/node).

---

**2026-10-07 — ingest write discipline (ADR-0044) and audit-event retention (ADR-0045).**

**Shipped:** (1) ingest writes an existing server with a revision CAS (3 retries, then `ConflictError`),
so a maintenance/reservation/membership write made mid-run is never overwritten; (2) a server whose
content is unchanged is only `touch_seen`d (`_stable_view` minus the per-run stamps; `revision`/
`updated_at` now mean "content changed"; old-shape documents are rewritten via `_has_unset_fields`;
`IngestSummary.unchanged`, `unchanged=` in the logs; rows `generated_at` = newest of `updated_at`/
`last_seen_at`; detail page label "Last changed"); (3) `tools/prune_events.py` + CronJob
`collectors.auditRetention` (Sun 03:30, 180 days, **report-only**, 0 = forever, `AUDIT_PURGED` event,
UI `describeEvent` case); (4) the Hardware tab lists drives smallest first (`features/servers/drives.ts`). (5) Grafana/Prometheus for the above: gauges `server_scan_audit_events`, `server_scan_audit_oldest_event_timestamp_seconds`, `server_scan_collector_last_run_servers_unchanged`, alert `ServerScanAuditRetentionBehind` (only rendered once retention is not report-only), two dashboard rows incl. 403s by path. (6) API/frontend pod rules, then corrected the same evening after the operator's live finding (ADR-0029, 2026-10-07 evening): the PrometheusRule now carries `openshift.io/prometheus-rule-evaluation-scope: leaf-prometheus` by default (`metrics.prometheusRule.evaluationScope`; unlabelled rules go to a Thanos Ruler that may evaluate into a void), the default pod rules use only app-visible series (`up`, `absent_over_time(up)`, `process_start_time_seconds`), the kube-state-metrics rules (`_ready`, not the non-existent `_available`) render only with `thanos-ruler`, and every dashboard expression dedupes the HA Prometheus pair with `max without (prometheus, prometheus_replica)`; the namespace is a hidden constant variable. Each change was reviewed by independent agents (code, stored-shape, docs, Helm)
before its commit. Also earlier today: pymongo 4.18.2 / `source-map-js` audit fixes and the pre-push
audit rule in convention 7.

**Open:** the operator reads the first `audit_retention.report_only` log line (after checking
`countDocuments({created_at: {$not: /Z$/}})` is 0), then sets `collectors.auditRetention.reportOnly:
false`; the new `unchanged` count shows the real skip rate after the first runs; the AD API's own logs
for 2026-10-05 17:26 UTC (which backend stalled); still to delete the stale Agent CR / NotReady node
(outside this repo); parked recheck concurrency cap; operator is checking the OneView probe and that cap.

---

**2026-10-07 — auditor role and audit-trail access (ADR-0043).** Moved to `docs/notes/session-log.md`:
the copy-server-name button unit.

**Shipped:** a third role `AUDITOR` (read-only plus the audit trail) beside `ADMIN` and `VIEWER`, from
`auth.auditorGroups`/`auditorUsers` (Helm; `INVENTORY_AUDITOR_*`, live-mounted `_FILE` variants) or
`auth.apiTokens.auditor`; precedence admin > auditor > viewer. `events_router` is mounted with
`require_audit_access`, so `/events`, `/events/actors` and `/servers/{id}/events` are 403 for a viewer
(API-enforced, not just hidden); the SPA hides the Events link, guards `/events` (`AuditGate`) and drops the
History tab (`useCanReadAudit`). The three `INVENTORY_API_TOKEN_*` must differ. The `server-scan-api`
skill now uses `AUDITOR_TOKEN` (was `VIEW_TOKEN`) and its wrong `/auth/me`-checks-a-token line is fixed.
Rules & Policies and Architecture stay open to every role (operator's call).

**2026-10-06 — copy-server-name button.** Moved to `docs/notes/session-log.md`: the ADR-0042 login unit.

**Shipped:** `CopyButton` (`frontend/src/components/`, `lib/clipboard.ts` with an `execCommand` fallback
for a non-secure context): in the server detail header beside the name, and in the inventory's Name
cell (`compact`, hidden until row hover or focus, always shown on touch, `stopPropagation` so the row
does not open). Built with the apple-design skill: press feedback on pointer-down, no overshoot, a plain
fade under reduced motion. It costs ~28 px of Name-column width (measured, see `.claude/rules/frontend.md`).
Frontend only: no API, stored-shape or fake-provider change.

**2026-10-06 — bounded, observable login path (ADR-0042).** Moved earlier to `docs/notes/session-log.md`:
the ADR-0041 contested-claims and `/redoc` proxy unit. Same day: pymongo 4.18.2 and `source-map-js`
fixes after CI's audits failed, and CLAUDE.md convention 7 now requires the three audits before every push.

**Shipped:** after a 25 s login caused by one AD API stall (15 s timeout, no retry, 503 log without
its cause), the login path is bounded: ldap3 `connect_timeout`/`receive_timeout` (an **int**, ldap3
`struct.pack`s it) on `run_abandonable` with `get_info=NONE`; the AD API gets connect/read timeouts
(3 s/4 s) and one jittered retry on a timeout, connection error or 502-504; `auth_login_deadline_seconds`
caps the attempt; group membership is cached in Redis per group (`CachedGroupMembership`, 120 s, never
stale-on-error, so a role change takes up to the TTL). A 503 logs `dependency` and `reason`; one
`auth.login` line per attempt; metrics `dependency_call_duration_seconds` and `auth_logins_total`.
Same outcome/timing logs on `/servers/available`'s live recheck, `auth.rejected` in
`get_current_actor`, and the Redis ping and BMC probe failure paths. New `INVENTORY_*` settings are in
`.env.example` and Helm `auth.*` (rendered only when present). Deployed with the metrics: a
`server-scan.auth.rules` recording-rule group, three alerts (`ServerScanLoginDependencyFailing`,
`ServerScanLoginSlow`, `ServerScanAvailableRecheckFailing`) and a dashboard row.

**2026-10-05 — contested OpenShift claims (ADR-0041) and the `/redoc` proxy fix.**
Moved to `docs/notes/session-log.md`: the README / login-throttle unit.

**Shipped:** (1) `/redoc` and `/docs` were blank on OpenShift because the SPA nginx's
`location ~* \.(css|js|svg|woff2?)$` beat the chart's plain `/api/` prefix and 404'd
`/api/docs-assets/*.js`; the proxy locations are now `^~` (commit 6253a6f), and Swagger UI gets
`validatorUrl: null` for the air gap. (2) A server two jobs keep flipping between (2026-10-04: a stale
unbound Agent CR vs the real node) is flagged `OpenShiftLifecycle.contested_with` when the writer is
the one who held it before the current claimant, within an hour; a single move is never flagged.
Surfaced as the `openshift.contested_claim` log, gauge `server_scan_openshift_contested_servers`,
`ServerRow.contested_with` and the inventory's **Duplicate Server** filter (`?contested=true`) beside
**Duplicate Name** (`?duplicate=true`). Detection only, no precedence rule.

**2026-10-03 — README shortened, CLAUDE.md condensed, `server-scan-api` skill added
(uncommitted when written).** Moved to `docs/notes/session-log.md`: the ADR-0037
BMC-reachability unit.

**Shipped:** `README.md` cut from 647 to ~130 lines (what it is, architecture sketch, quick
start, API/auth/config/deploy pointers); the seeded-fleet section moved verbatim to
`docs/fake-data.md`; `CLAUDE.md` condensed 657 -> ~415 lines with the full prior text in
`docs/notes/2026-10-03-claude-md-archive.md`; `.claude/skills/server-scan-api` (SKILL.md +
`references/endpoints.md`) teaches Claude to query the REST API, with `BASE_URL`/`VIEW_TOKEN`
lines the operator edits in the air gap.

**Also done (`.claude/` audit):** hook `timeout` values are seconds (5/5/30); the trailer
hook covers `gh pr create|edit` and `-F`/`--body-file`; `settings.local.json` is untracked;
`/gate` is user-invoked only; shared `permissions.allow` for ruff/ty/pytest/npm.

**Login throttle (ADR-0039, uncommitted):** per-username Redis counter on `POST /auth/login`,
429 + `Retry-After` before any LDAP bind, fails open without Redis; `INVENTORY_LOGIN_MAX_FAILURES`
/ `_LOCKOUT_SECONDS` (Helm `auth.loginMaxFailures` / `loginLockoutSeconds`); tests on `tests/fake_redis.py`.
Open: parked recheck concurrency cap; operator is checking the OneView probe and that cap.


**2026-10-01 — BMC reachability is a health category (ADR-0037).** Moved to
`docs/notes/session-log.md`: ADR-0036's scoped freeze-on-unresolved unit.

**Shipped (uncommitted when written):** a `bmc` health category (CRITICAL
`bmc.unreachable`; `cpu` category removed); `Server.unreachable_reason` and
`Server.listed_at`; `REDFISH_STANDALONE` failed hosts become serial-less stubs
matched by BMC host; OneView gets an unauthenticated `GET /redfish/v1` probe
(`infrastructure/bmc_probe.py`); `tools/prune_servers.py` (dry-run default,
`INVENTORY_PRUNE_*`, `SERVER_PRUNED` audit, `server_scan_servers_pruned_24h`
and Grafana panels); the fake provider seeds ~4% unreachable on three
collectors. On both `OPENMANAGE` and `REDFISH_STANDALONE` every failed host is a stub
with a reason; an unreachable host or rejected login exits 0, while TLS, budget
and protocol errors are still recorded and make the run PARTIAL (3). Exit codes
are unchanged from before ADR-0037.
**Pruning** ships as the `collectors.prune` Helm CronJob, off and report-only by default
(`collectors.prune.enabled`/`apply`).

**Also shipped:** donors (ADR-0038, a maintenance reason containing "donor":
badge + inventory filter, frontend only), the `collectors.prune` CronJob, and the
Architecture page's seven diagrams refreshed in the original style (specs in `docs/diagrams/*.json`).

**Next:** measure the probe's
concurrency (64) and timeout (5 s) against the 821-server OneView appliance.

---

**2026-09-27 — ADR-0036's freeze-on-unresolved was too blunt; scoped to
what's actually ambiguous.** Moved to `docs/notes/session-log.md`: the
OpenShift hardware-serial fallback / UI mismatch-chip unit this corrects.

**The incident:** hours after ADR-0036 shipped, a UPI cluster had one
`NotReady` node (`compute-80`) that never answered SSH. The original rule
— any unresolved serial skips the **entire** cluster's free-on-absence
pass — meant every 15-minute run blocked release of *every* server in
that cluster, indefinitely, because of one unrelated broken node.
Meanwhile that same cluster had a genuine duplicate name
(`ocp-tomer-compute-06`/`ocp-tomer-compute-6`, one HP one Cisco) that a
pre-ADR-0036 run had wrongly claimed onto the HP box; the fallback was
correctly resolving it to the right (Cisco) server every run, but the
stale HP claim could never be released, because `compute-80`'s unrelated
failure blocked all freeing.

**Fix:** `OpenShiftMembershipService._resolve` now threads a
`protected_ids: set[str]` accumulator instead of the summary-level
`if summary.unresolved: skip everything` gate. A **duplicate** whose
serial can't be read adds its own (already-known) candidate ids to it —
those specific servers, and only those, are held back from freeing this
run. A **miss** (zero hostname candidates) has no candidate to add — it
protects nothing beyond itself, since there is no way to narrow an
unidentified single machine's risk to a specific server. Every other
server in scope is freed normally regardless of what else was unresolved
that run. `MembershipSummary.unresolved`/`MembershipRun.unresolved` still
record every unresolved hostname for the gauges/logs — they just no
longer gate freeing by themselves. Full incident writeup, the residual
accepted risk (a rename landing on the exact same run an SSH outage hits
that same node — self-corrects next successful read), and rejected
alternatives (N-consecutive-runs confirmation needs new per-server stored
state; excluding long-`NotReady` nodes doesn't cover an SSH failure on a
`Ready` node) are in ADR-0036's 2026-09-27 update.

**Known gap, unchanged from before, recorded in ADR-0036:** a rename
*onto* another server's exact existing name still hostname-matches the
wrong one, since the serial fallback only triggers on a miss or a
duplicate, never on an already-unique match.

**2026-09-27 — OpenShift membership gets a hardware-serial fallback, and
the UI flags a name mismatch.** Moved to `docs/notes/session-log.md`: the
membership-job run gauges / Grafana dashboard unit.

**The bug this closes:** a server renamed in its vendor manager (UCS/OME/
OneView) after being installed keeps the same `Server` document (ingest
correlates on `(vendor, serial_normalized)`) but its OpenShift-reported
hostname stops matching `Server.name` — the reconcile then frees it as
absent (ADR-0024), so an actually-installed server looked `AVAILABLE` and
`GET /servers/available` could hand it out. Same arbitrary-pick problem
existed for two servers sharing one name.

**Fix (ADR-0036):** `OpenShiftMembershipService._find_by_hostname` now
asks for up to two candidates. Exactly one is unchanged. Zero or two-plus
falls back to the machine's real hardware serial — `SshSerialReader`
(new, `app.infrastructure.openshift.node_serial`, `asyncssh` not the
`ssh` binary, because the image has no `openssh-clients`, runs under an
arbitrary non-root UID with no passwd entry, and its root filesystem is
read-only) over SSH to the node's `InternalIP` for a plain `Node`
(`sudo cat /sys/class/dmi/id/product_serial`, RHCOS `core`'s default
passwordless sudo), or straight off `status.inventory.systemVendor.
serialNumber` for an Agent (no SSH needed there at all) — and matches on
`identity.serial_normalized`. A resolved match stays `INSTALLED` and
records the cluster's conflicting hostname on the new
`OpenShiftLifecycle.reported_name`. Rejected alternatives, with real
reasons each is a dead end for this estate: `BareMetalHost` (doesn't exist
on this operator's UPI clusters), `oc debug node/` (can't schedule on a
`NotReady` node — precisely the case that matters), `Node.status.
nodeInfo.systemUUID`/`identity.system_uuid` (a live UCS domain already
proved two real servers can share one, ADR-0016's 2026-09-09 update — see
full reasoning in ADR-0036).

**New:** `asyncssh==2.24.0` dependency (exports regenerated); four
`INVENTORY_OPENSHIFT_SSH_*` settings (empty key file disables the whole
fallback); `MembershipRun.matched_by_serial`/`.unresolved` and their
Prometheus gauges; `FleetSnapshot.openshift_name_mismatches` /
`server_scan_openshift_name_mismatch_servers`; `ServerRow.
openshift_reported_name`. `PLACEHOLDER_SERIALS`/`is_placeholder_serial`
moved out of Redfish's `mapping.py` into `app.domain.services.normalize`
as a shared source of truth, since the SSH fallback needed the same
placeholder-BIOS-value check Redfish already had. `backend/app/
infrastructure/providers/fake/openshift.py` seeds ~2% of installed
servers with a mismatch (convention 10) so a fleet with no real cluster
still shows the UI's chip/filter.

**Helm and frontend work landed in the same session, as parallel units**
— see their own commits for the nodes-status chart's SSH-key Secret and
the inventory UI's mismatch chip/filter/detail line.

**Same-day correction, hit in production within hours (see CLAUDE.md's
current "Where to continue" entry for the fix): the original "any
unresolved serial skips freeing for the whole run" rule was too blunt** —
one permanently-unreachable node blocked release of the whole cluster's
servers indefinitely, including a genuine duplicate-name pair the
fallback was otherwise correctly resolving every run. ADR-0036's
2026-09-27 update has the full incident and the scoped fix.

**Known gap, recorded in ADR-0036, not fixed:** a rename *onto* another
server's exact existing name still hostname-matches the wrong one, since
the serial fallback only triggers on a miss or a duplicate, never on an
already-unique match.

---

**2026-09-24 — Membership-job run gauges, closing the "100% unmatched"
blind spot, plus a Grafana dashboard.** Moved to
`docs/notes/session-log.md`: the Redfish conformance gate / `network.
single_link_up`-to-CRITICAL unit.

**Membership run gauges (ADR-0029's 2026-09-24 update):** the nodes-status/
agents-status CronJobs are fire-and-forget — nothing scrapes a pod that
exits after one run — and `server_scan_cluster_last_reported_timestamp_
seconds` is only ever set on a *matched* hostname, so a job that runs
correctly every time but matches nobody (broken naming convention, an
inventory the vendor collectors have not caught up to) never sets that
gauge at all and `ServerScanClusterSilent` silently never fires — a
series that has never existed produces no alert. Fixed the same way the
vendor collectors already solve this: `tools.collect_openshift._record_run`
now writes a `MembershipRun` (`app.domain.models.openshift`) into a new
`membership_runs` collection (`MongoMembershipRunRepository`, keyed
`kind:reported_by`) at the end of every real run; `FleetGaugeRefresher`
reads it via a third `MembershipRunSource` alongside `ManagerSource` and
exports `server_scan_membership_last_run_{timestamp_seconds,
duration_seconds,observed,matched,unmatched,partial}`. Two new alerts,
both off by default: `ServerScanMembershipRunSilent` (the job itself has
gone quiet, independent of match rate) and `ServerScanMembershipUnmatched`
(`membershipUnmatchedThreshold`, default 0 — the job is fine but is
reporting hosts nothing has ingested). `ServerScanClusterSilent` is
unchanged and still the per-*server* view; the new alert is the per-*job*
view. Considered and rejected: a Prometheus Pushgateway (new infra for one
job type) and relying on `kube_job_status_failed` alone (only sees a hard
crash — this job's unmatched case is a legitimate exit 3, not a failure).
New integration test `tests/integration/test_membership_run_repository.py`;
`tests/integration/conftest.py`'s `_TEST_COLLECTIONS` needed
`membership_runs` added or the new tests polluted each other.

**Grafana dashboard:** `deploy/grafana/server-scan-dashboard.json`, new —
a full dashboard built from the metrics above plus everything already in
`metrics.py`/`backend-prometheusrule.yaml`: fleet totals, per-collector
staleness/run health, the new membership-job gauges, top firing health
policies, and API/Mongo/Redis metrics. A plain importable export, not
wired into the chart — no `GrafanaDashboard` CR exists here.

**Two follow-up fixes, same session, both from the first push's CI run:**

1. **CI's `Deploy (bump redbull-platform)` job failed** — `helm template`
   against the gitops repo's hand-maintained
   `gitops/charts/server-scan/values.yaml` rejected the new `required`
   `membershipUnmatchedThreshold`/`membershipSilentForSeconds` (below)
   because that file is a separate copy this chart's own CI only
   `rsync`s `templates/`/`files/` into, never `values.yaml` — the exact
   same class of gap as the auth-block miss earlier this week. Fixed by
   editing and pushing `team-redbull/redbull-platform` directly, the
   established precedent for this failure mode. **Any `required` value
   this chart adds needs the same manual add to that repo's
   `values.yaml`, every time** — nothing automates it.
2. **`silentForSeconds` was one shared threshold for two very different
   cadences** — the operator pointed out their `nodes-status` jobs run
   every 15 minutes while the vendor collectors run every 6 hours (the
   platform's own defaults, not just this estate's config:
   `nodes.schedule`/`agents.schedule` vs `collectors.*.schedule`).
   43200s (sized for 6h collectors) meant `ServerScanClusterSilent` and
   the new `ServerScanMembershipRunSilent` would each tolerate 48 missed
   membership-job runs before firing. Split into a second `required`
   value, `metrics.prometheusRule.membershipSilentForSeconds` (default
   1800s = 2 of the 15-minute cycles), used by both those alerts;
   `silentForSeconds` now backs `ServerScanCollectorSilent` alone. See
   ADR-0029's 2026-09-24 update for the full reasoning.

**Open:** confirm the pushed `redbull-platform` commit's own CI (helm
lint/template against the corrected values.yaml) actually goes green —
not yet observed at the time this entry was written.

---

**2026-09-24 — Redfish conformance gate false positive, and
`network.single_link_up` moved to CRITICAL.** Moved to
`docs/notes/session-log.md`: the AD API insecure-TLS / CSV export /
collector-CronJob-auth-secret / config-hot-reload unit.

**Redfish gate (docs/adr/0016's 2026-09-23 update):** 16 HPE-labeled
Apollo sx40 nodes — actually a Supermicro/ASPEED BMC, the fleet's first —
were rejected as "pre-Redfish, HPE iLO 4 out of scope" by
`RedfishClient._assert_conformant`, though fully reachable and readable by
`curl`: real, old (`RedfishVersion: 1.0.1`), unversioned-`@odata.type`
Redfish, not the iLO 4 dialect. The gate required `".v1_" in @odata.type`
as a proxy for "not iLO 4"; the proxy was wrong — DSP0266 defines
`RedfishVersion` as the identifying field, and genuine iLO 4's "HP RESTful
API" dialect has no such key at all (confirmed against this repo's own
`test_a_non_conformant_service_fails_before_any_login` fixture). The gate
now checks only that `RedfishVersion` is a non-empty string;
`@odata.type`'s version segment is no longer part of the decision (still
in the rejection message for diagnostics). Nothing else needed a change:
`_sessions_uri()` already separately verifies a login path exists, and
every optional sub-resource fetch (`_drives`, `_psus`, `_pcie_gpus`,
`_bmc_mac`, `_optional`) already degrades to `None`/skip on 404/503 rather
than failing the host. One new test,
`test_an_old_but_conformant_unversioned_service_root_is_collected`; the
real-iLO-4 rejection test is untouched and still passes.

**`network.single_link_up` (docs/adr/0027's 2026-09-23 update):**
severity changed from MAJOR to CRITICAL in `health_policy_defaults.py`,
unscoped — operator's call, prompted by Dell's bonded NICs: one link up
is the bond down, not merely degraded redundancy, and the server cannot
be installed on it. No vendor exception — a scoped Cisco-only override
(`PolicyScope(vendor=...)`, ADR-0005's shadowing mechanism) was drafted
and then explicitly rejected in favor of treating every vendor the same
as `all_links_down` already does. The `links_known_count` gate ADR-0027
exists for is unchanged: a server with only one *readable* link state
still does not satisfy `GTE 2` and still does not fire, for any vendor.
`test_one_up_of_two_real_readings_is_critical` (renamed/updated from
`..._is_still_major`) pins it.

**Open:** none from this session.

---

**2026-09-23 — AD API insecure-TLS escape hatch, and an inventory CSV
export.** Moved to `docs/notes/session-log.md`: the AD login / roles /
session-cookie / API-tokens unit.

**AD API TLS (docs/adr/0034):** new `Settings.ad_api_verify_tls: bool =
True`. `build_ad_api_http_client` (`app.infrastructure.ad.client`) now
resolves `verify` as `False` when `ad_api_verify_tls` is false — overriding
even a configured `ad_api_ca_bundle` — else the existing `ca_bundle or
True`. `INVENTORY_AD_API_VERIFY_TLS` in `.env.example` and `auth.adApi.
verifyTls` (`values.yaml` + `backend-configmap.yaml`), both default
`true`; turning it off is an explicit, documented insecurity for a
lab/self-signed AD API with no CA bundle obtainable, not a new default.
`ldap_use_ssl` is untouched — this is the AD API leg only, not the LDAP
bind.

**CSV export:** `GET /servers/rows`'s `ServerRow` gained
`profile_template_name` (`_ROW_PROJECTION`'s `profile_template.name`,
`ServerRow.from_doc`) — the "SPT" the operator wanted in the export;
untouched anywhere else. Frontend: `features/inventory/csvExport.ts`
(`rowsToCsv`/`downloadCsv`, unit-tested) exports Name/BMC address/
Installation/MCE/Cluster/Model/Serial/SPT/State for every row currently
matching the inventory's filters — `matched`, not the paginated page — in
one client-side download, no new endpoint. The "Export CSV" button sits in
`InventoryPage`'s toggle row (`ml-auto`, same line as Maintenance/Stale/
Duplicate), which puts it directly under the Health filter column at the
row above — both of the operator's placement asks from one button, not two.

**Collector CronJobs crashed with `auth.enabled` on (docs/adr/0034):** all
six collector CronJob templates (`ucs-central`, `intersight`, `openmanage`,
`oneview`, `redfish-standalone`, `fake`) mounted `<release>-collector-
credentials` but not `<release>-auth-credentials`, so `INVENTORY_SESSION_
SECRET` never reached them — `Settings`' fail-fast refused to start once
`auth.enabled`+`INVENTORY_ENVIRONMENT=production` were both true, the
same check `backend-deployment.yaml` already satisfied. Fixed by adding
the same `auth.existingSecret`-or-default `secretRef` each CronJob now
carries, reported live by the operator against a real OpenShift deploy.

**`Deploy (bump redbull-platform)` had been red on every push since
2026-09-22 22:02** (`gh run list` confirmed all ten), a `nil pointer
evaluating interface {}.existingSecret` panic because `auth:` was wholly
absent from `redbull-platform`'s hand-maintained `values.yaml` — one level
above the already-documented "key missing from a downstream values.yaml"
trap (`deploy/README.md`, "Configuration notes"), so `.Values.auth.*`
panicked instead of failing `required`'s clean way. Fixed two ways, see
that doc's new entry for the full reasoning: every template reading
`.Values.auth`/`.ldap`/`.adApi`/`.apiTokens` now guards each with `|
default dict` first (converts the panic into `required`'s normal error for
any future block too), and `redbull-platform`'s `values.yaml` got the
`auth:` block by hand (`enabled: false`, unchanged behavior), pushed
directly (`90e5eed`) — that job had never reached its commit step, so that
cluster's image was stuck on 4.5.0 the whole time. Confirmed fixed: the
next push's `Deploy (bump redbull-platform)` CI job went green
(run 35840222696), the first success since 2026-09-22 22:02.

**Admin/viewer group and user lists no longer need an API pod restart
(docs/adr/0034's 2026-09-23 update):** the operator reported that editing
`auth.adminGroups`/`viewGroups`/`adminUsers`/`viewerUsers` and running
`helm upgrade` had no effect until pods restarted — expected, since
`envFrom`/`env` never live-update in a running container, only a
volume-mounted file does. `AuthService._list` now prefers
`Settings.<field>_file` (read fresh on every login) over the static,
process-lifetime `Settings.<field>`; `backend-deployment.yaml` mounts the
existing `api-config` ConfigMap as a volume at `/etc/server-scan/config`
and points four new `INVENTORY_*_FILE` env vars at it — CronJobs untouched,
they never call `AuthService`. Scoped to just these four values on
purpose; `ldap.*`/`adApi.*`/secrets stay restart-required.

**Open:** none from this session.

---

**2026-09-22 — AD login: admin/viewer roles, a stateless session cookie,
and two API tokens (`docs/adr/0034-ad-login-roles-and-api-tokens.md`).**
Moved to `docs/notes/session-log.md`: the nodes-status chart rename /
node-agent selection / disk-severity tiering / sites-page counts unit.

**Backend:** `Role` (`ADMIN`/`VIEWER`) on `app.domain.models.audit_event.
Actor`; `app.domain.services.session` (stateless HMAC cookie, same scheme
as `cursor.py`, its own secret); `app.infrastructure.ad.client`
(`ldap_validate` + `AdApiClient`, constructor-injected `httpx.AsyncClient`
like `InClusterClient`, so it's `MockTransport`-testable); `app.
application.services.auth_service.AuthService` (credentials first, admin
before viewer, a user's own list before its group list); new `POST /auth/
login`, `POST /auth/logout`, `GET /auth/me`. `app.dependencies.
get_current_actor` now resolves the dev bypass, a bearer API token, or the
session cookie, in that order; `require_admin` gates the four mutation
endpoints in `servers.py`. Every router except `health`/`auth`/`metrics`
is mounted with `Depends(get_current_actor)` in `app.main`.

**Frontend:** `AppLayout` gates the whole SPA on `GET /auth/me`;
`MaintenanceToggle` shadows (not hides) for a viewer — `aria-disabled`,
not `disabled`, because the tooltip needs the hover event a real disabled
button suppresses. `LoginPage`'s visual design (wordmark, floating
server-rack icons, red/black accent replacing the app's usual blue) was
iterated live against the running dev server at the operator's direction.

**Helm/env:** new `auth:` values block, `backend-auth-secret.yaml`
(mirrors `collector-credentials-secret.yaml`'s `existingSecret` pattern),
one more unconditional `envFrom` on the API Deployment, every new
`INVENTORY_*` var in `.env.example`. `auth.enabled` defaults `false`
everywhere, so no existing deployment's behavior changes.

**Attempted and abandoned:** a real local Samba AD DC for genuine
`DOMAIN\username` LDAP-bind testing (plain OpenLDAP doesn't accept that
bind format) — two runs of `docker.io/nowsci/samba-domain` crashed
mid-provisioning with `Security context active token stack underflow!`,
a known Samba ACL/xattr fault under rootless podman, not fixed by
`--privileged`. Fell back to mocking `ldap3`/`httpx` directly (39 new
backend tests) plus a hand-signed session cookie to preview the real
frontend in both roles against the seeded dev stack.

**Open:** none from this session.

---

**2026-09-22 — nodes-status chart (renamed from openshift-membership),
its jobs now list every node with no worker-role selector, and a two-tier
MAJOR/CRITICAL split for multiple bad OS/data disks.** Moved to
`docs/notes/session-log.md`: the BMC button / cluster sidebar / filter
block / has_data UNKNOWN unit.

**Deploy (operator's own air-gapped, private-repo environment; values in
git accepted there):** `deploy/helm/openshift-membership` renamed to
`deploy/helm/nodes-status` (path, Chart name, `openshiftMembership.*` ->
`nodesStatus.*` helpers — breaking, update each cluster's ArgoCD
Application). Both charts can now render their own Secrets from plaintext
values instead of `oc create secret` (`db.mongoUri`/`db.redisUri`/
`db.cursorSecret` -> `templates/db-secret.yaml`), and `db.dbName` (default
`server-scan`, **not** `required()` — that broke redbull-platform's
hand-maintained values.yaml, which doesn't sync from this repo) exposes
`INVENTORY_MONGO_DB`, previously only settable via `.env`. `nodes-status`
also gained `jobTtlSeconds` (default 1800) on both CronJobs.

**Node/agent selection (ADR-0024 updates):** `OpenShiftClient.
worker_nodes()` dropped the `node-role.kubernetes.io/worker` label
selector entirely — some of the operator's worker nodes don't carry it,
so the label was silently dropping real capacity. Name exclusion
(default gained `master`) is now the *only* filter, applying identically
to `agents` too: the check moved out of `client.py` into a pure
`records.name_excluded()`, applied once by `tools.collect_openshift.
_observe` to `ClusterObservation.hostname` (each source's already-
resolved hostname, not its raw field) rather than duplicated per source.
Same rule, but **two independent chart values** —
`nodes.excludeNameParts` / `agents.excludeNameParts`, each defaulting to
`infra,control-plane,master` — after a brief detour through one shared
top-level value the operator asked to split back apart, since a term
right for a node name isn't guaranteed right for an Agent's hostname.
Both CronJobs now set `INVENTORY_OPENSHIFT_EXCLUDE_NAME_PARTS` from their
own value (previously only `nodes` ever set it at all). There is no
longer a structural guarantee that a wrongly-named control-plane node or
non-capacity Agent is excluded; that's entirely on the operator's two
lists per cluster now.

**Health (operator's request):** two-or-more bad OS/data disks now split
MAJOR/CRITICAL by whether one has *actually* failed, not just by count —
`storage.os_failed_disk_count`/`data_failed_disk_count` (CRITICAL-only)
alongside the existing WARNING-or-CRITICAL `_bad_disk_count`. Two disks
both merely predictive-failure (`WARNING`) is MAJOR
(`storage.os_disk_bad_major_multiple` /
`storage.data_disk_bad_large_major_multiple`); the `_critical` policies
now require `_failed_disk_count GTE 1`. Same tiering `power.psu_failed_
major`/`_critical` already used. Verified against the real UCS
`predictive-failure` -> `WARNING` mapping end-to-end, not just a synthetic
health string. 17 system-default policies now, up from 15.

**Sites page (operator's request):** each site card now also shows
Installed/Available counts (`SiteStats.by_openshift_state`, already
computed backend-side — no backend change needed), linking to
`/servers?site_id=<id>&openshift_state=<state>`. Deliberately not
`InstallationBadge`'s red/green palette: the card already spends
red/orange/yellow on health severity. Per-site vendor counts
(`VendorBar`) already existed.

**Open:** none from this session.

---

**2026-09-21 — BMC button on the server detail header; an MCE /
hosted-cluster / UPI filter sidebar; the filter block above the table; a
category nothing was read for is UNKNOWN.** Moved to
`docs/notes/session-log.md`: the Redfish mid-run session re-login unit.

**Built:** `BmcLink` (`components/`) is the one BMC anchor — icon-only in
the table, labelled in `ServerDetailPage`'s header. `ClusterSidebar`
filters by MCE, hosted clusters and UPI clusters, read off the polled rows
(`rows.clusterFacets`), OR within a list and AND across, repeated URL
params (ADR-0033's 2026-09-21 update has the semantics and measured
widths). Search, the six selects and the Maintenance/Stale/Duplicate
toggles are one block in the table's column, edge to edge with it.

**Health (ADR-0027 update, backend):** a `-10tb` server with no storage
read was CRITICAL because `storage.name_capacity_mismatch` compared a
zero total with the name. `extract_facts` now emits `<category>.has_data`
and `evaluate_health` skips a no-data category's policies, so the category
is `UNKNOWN`; a server with only its BMC read is `UNKNOWN` overall, one
category read is enough for a verdict. The mismatch policy also needs
`storage.total_bytes GT 0`. Seeded: 10 unreachable OpenManage servers are
now `UNKNOWN` overall. `/servers/available` already excluded `UNKNOWN`, so
a reachable BMC-only server is no longer a candidate. Stored health
updates on each server's next collection.

**Also:** the OpenShift membership jobs now log each unmatched host as an
`ERROR` (`openshift.host_not_in_inventory`); exit 3 as before (ADR-0024's
update).

**Open:** **Stale ghost records** (a profile reassigned, the old name
lingers) — parked; the questions to settle (which vendor, whether an
unreachable-but-listed server may be pruned, whether maintenance or
`INSTALLED` servers are exempt, the window) are in the conversation that
produced this entry.

---

**2026-09-17 — a Redfish session dying mid-run (not a rejected login)
now re-establishes once instead of dropping the host.** Moved to
`docs/notes/session-log.md`: the PSU MAJOR/CRITICAL split, the storage
capacity-mismatch generalization, the BMC column unit, and the earlier
name-token/Overview-layout/back-link unit.

**Live evidence, from a real DGX**: a healthy login completed ~140
authenticated requests over ~5 minutes, then one `$expand=PCIeDevices`
query (~130 members, ~35s server-side) 401'd mid-flight — the BMC's own
`SessionService.SessionTimeout` is 30s, and the idle timer expired while
it was still composing the answer. The credential was never wrong
(confirmed live). The code turned this into a lie twice: `client._
request` raised `RedfishAuthError` for *any* 401, and `provider._
collect_host`'s handler logged `"login failed for credential
'dgxadmin'"` and dropped the whole host.

**The tested never-retry-a-401 rule survives intact** — it's about
*session creation* specifically, not every 401 a BMC can return:

| 401 on... | Behaviour |
|---|---|
| Session creation (`_login`) | Unchanged — `RedfishAuthError`, never retried |
| An authenticated request after login | New — re-login once, retry that one request |

**Built, entirely in `client.py`**: `_request` on an authenticated 401
now calls `_login()` again and retries the same request once (`_send`
builds headers from `self._token` at call time, so the retry
automatically carries the fresh token). `_MAX_REAUTHS = 3` lives on the
`RedfishClient` **instance** — since `_collect_host` builds a fresh
client per target, this is a per-host budget, not a whole-run one (an
operator question worth settling explicitly: 5 flaky BMCs each get
their own 3 re-logins, never sharing or depleting one another's).
Outcomes: re-login itself rejected → `RedfishAuthError` (genuinely a
credential problem now); re-login succeeds but the retry still 401s, or
the budget's exhausted → `RedfishProtocolError` (PARTIAL, not a lying
"login failed"). Emits `redfish.session_reestablished` (host, path,
re-auth count) on each recovery. **`provider.py` needed no change** —
the mislabeling disappears without touching the code that was actually
wrong. Rejected alternative: restarting the whole host collection on
expiry — multiplies BMC load and risks the host budget for no benefit
over a single request-level retry.

**Fixture**: added `expire_tokens_after` (kill exactly the Nth
authorized GET's own token, once — recoverable) and `reject_login_after`
(reject a session-creation POST past the Nth success — for a rejected
re-login specifically) to `tests/redfish_fixture.py`, alongside the
existing `session_valid=False` (a BMC that never recovers, already
covered the failure path). One existing test's own name and assertion
(`test_an_expired_session_mid_run_is_an_auth_error`) encoded the old,
now-wrong behavior as a requirement — renamed and re-asserted rather
than left stale.

Full backend gate clean (1426 tests). New `TestSessionReestablishment`:
the recovery case, budget-exhausted/never-recovers case, rejected-
relogin case, and a direct instance-independence check for the budget.
ADR-0016 has a new 2026-09-17 update with the full evidence and design
table; `.claude/rules/collectors.md` has the one-line fact.

**Open:** unchanged from prior entries — the serial-less ingest
correlation guard and Mongo cleanup of the two `ocp4-five-bpod-
compute-06` documents (parked pending an operator decision); whether any
real BMC populates `InputPowerWatts`; whether `$expand` is actually
honored beyond what's advertised.

---

**2026-09-17 — one failed PSU is MAJOR, not CRITICAL, unless it's the
server's only one.**

**The ask, and the refinement:** operator's own call — a single PSU
report shouldn't page someone the way it used to. Split the old, always-
CRITICAL `power.failed_psu` into `power.psu_failed_major` (exactly 1 of
2+ fitted PSUs down) and `power.psu_failed_critical` (2+ down, **or** a
single-PSU server's only one down) — mirroring the existing OS-disk
MAJOR/CRITICAL tier exactly. The single-PSU carve-out wasn't asked for
explicitly but is load-bearing: without it, a non-redundant server
losing its only supply would read as merely MAJOR, understating a real
outage — flagged and implemented rather than asked, since it's a
correctness gap in the literal request, not a design preference.

**Built:** two `HealthPolicy`s replacing one, same `power.failed_psu_
count`/`power.psu_count` facts (no new facts needed — the condition tree
itself does the `EQ 1 AND GT 1` / `GTE 2 OR (EQ 1 AND LTE 1)` split,
nested `all_of`/`any_of`, well within the depth/node limits). Same
"seeding never deletes" precedent as the storage-rule change: an
existing database keeps the old always-CRITICAL `power.failed_psu`
until an operator disables it.

Full backend gate clean. New `TestPsuFailureTiers` in
`test_health_defaults_coverage.py`: one-of-two down (MAJOR), two-of-two
down (CRITICAL), the single-PSU-server case (CRITICAL, the deliberate
refinement), and the all-healthy no-fire case.

---

**2026-09-17 — the 5TB/10TB storage policies became one generic,
symmetric rule for any `-<N>tb` name token.**

**Why:** confirmed with the operator after flagging a real concern —
their first proposal (±1.5 GiB tolerance) was tighter than any real
drive/RAID combination could land inside, which would have replaced one
false-positive-storm bug with another. Settled on **±1.5 TB**, generic
over any `-<N>tb` token, both directions — replacing the two hand-picked,
one-sided defaults (`name_5tb_oversized`: only flagged over 6 TB;
`large_storage_undersized`: only flagged under 8 TB for a 10TB node).

**Built:**
- `facts._name_capacity_bytes`: parses any whole `-<N>tb` segment (reuses
  the same day's earlier whole-segment-matching fix, not a substring
  check) into `N * 10**12` decimal bytes.
- Two new facts/metrics: `storage.name_capacity_bytes` (the parsed
  nominal capacity, or `None`) and `storage.capacity_deviation_bytes`
  (`abs(total_bytes - name_capacity_bytes)`, or `None` without a token) —
  both nullable `INT`s, since the condition grammar has no fact-vs-fact
  arithmetic, so the deviation has to be precomputed.
- One new policy, `storage.name_capacity_mismatch` (CRITICAL): `EXISTS`
  on the capacity fact, `GT` 1.5 TB on the deviation.
- **`server.name_has_5tb`/`_10tb` themselves are untouched** — the
  disk-failure escalation policies (`data_disk_bad_large_*`) still key
  off those booleans specifically; a different concern (how severe a bad
  data disk is) from the capacity-mismatch check, so left alone.
- **Seeding never deletes** (same precedent as the 2026-09-06 failed-
  drive-default removal): a database seeded before this change keeps the
  two old policies, with their old narrower thresholds, until an
  operator disables them.

Full backend gate clean. New `TestNameCapacityMismatch` in
`test_health_storage_tiers.py`: any-token parsing, both directions of
mismatch, the real 35TB-class server's own case (now correctly silent),
and the no-token no-fire case. Checked `fake/generator.py` per
convention 10 — its storage sizing was never wired to the name token at
all, so no change needed there.

---

**2026-09-17 — a "BMC" column between Name and Installation opens each
server's own console; broke CI's E2E job a third time on the way.**

**Built:** `InventoryTable.tsx`'s new narrow icon-only "BMC" column
(`ServerRow.bmc_host` already existed — "search parity only, never
rendered" until now, no backend change needed) opens
`https://<bmc_host>` in a new tab, `size-7` matching `MaintenanceToggle`'s
own button so it costs no more width than that already-accepted column.
Verified the 1440px width constraint directly (headless Chromium,
`document.body.scrollWidth` vs `window.innerWidth`, both BMC and MCE
columns showing at once) rather than by eye.

**Postscript: broke CI's E2E job, same root cause as the earlier
Maintenance-label one.** `npm run lint/typecheck/test/build` never runs
Playwright, so pushing without a local `npx playwright test` run reached
CI, not review — again. A row now carries two `<a>`s (Name, BMC), so
`row.getByRole("link")` and `getByRole("link", { name: server.name })`
both went ambiguous — the BMC link's aria-label contains the plain
server name as a substring. Fixed by scoping the row-level query to the
Name `<td>` and adding `exact: true` to the page-level one.
`.claude/rules/frontend.md` now says plainly: any element added inside a
table row needs a real local `npx playwright test` run before pushing.

**Separately, an unrelated hazard surfaced mid-fix**: amending and
force-pushing the previous commit (`9a62f55` → `b7ce589`, to fix its
undersold subject line) happened *after* CI had already tagged and
published `v2.11.1` from `9a62f55` — that tag now points at a commit
unreachable from `main`. The release itself is fine (identical tree,
just a better commit message); the very next `feat:` commit (the BMC
column) moved the computed version to `v2.12.0` and published cleanly,
confirming the collision was self-resolving. **Lesson: never
amend+force-push a commit once its own CI run has started** — confirm
it failed/was cancelled first, or fix forward with a new commit.

---

**2026-09-17 — three unrelated operator-reported bugs fixed in one pass:
a name-token false positive, the standalone Overview layout, and the
detail page's "Back to inventory" link.**

**1. `server.name_has_5tb`/`_10tb` were a naive substring check**
(`facts.py`) — `"5tb" in name.lower()` matches inside `"35tb"`, so a real
35TB-class server (`...-1536gb-35tb-<serial>`) false-positived the
`storage.name_5tb_oversized` CRITICAL policy the moment it had more than
6 TB, which it always would. Fixed with `_has_name_token`: the token
must be one of `name`'s whole `-`-delimited segments, not a substring
anywhere. New tests pin both this exact case and the `"10tb"`/`"110tb"`
analogue.

**2. The standalone server's Overview tab had a visibly different
layout from every other vendor's.** Root cause: `OverviewTab` was one
`grid-cols-2` auto-flowing over a flat field list, and
`REDFISH_STANDALONE` is the one vendor with no profile-template row —
one field short, so *every* field after it silently shifted into the
other visual column. Fixed by splitting into two explicit `<dl>`s (a
fixed left array, a fixed right array) so a vendor missing an optional
field (the template row, or "Collection" when reachable) just leaves
that one slot empty instead of reflowing its neighbors. Also closes the
same latent bug for "Collection" (unreachable badge), unnoticed before
because nobody had compared a reachable and unreachable server's layout.

**3. "Back to inventory" went to `/` (the sites overview), and lost
whatever filter the operator had active.** Fixed two ways at once:
`InventoryTable`'s `<Link>` and row-click `navigate()` now both pass
`state: { from: pathname+search }` into `/servers/:id`; `ServerDetailPage`
reads it back for the link's target, falling back to `/servers` (not
`/`) for a direct visit. `?vendor=cisco` survives the round trip exactly
like every other inventory filter, since `from` is the real URL, not a
reconstructed one.

Full gate clean everywhere (backend 1410 tests, frontend 123 tests +
build, plus the full local Playwright suite — 12/12, including two new
E2E cases for the back-link fix, since nothing else exercises real
router `state`). `.claude/rules/frontend.md` has both new frontend
facts; `docs/architecture.md`'s facts-vocabulary entry has the name-token
fix.

---

**2026-09-16 — a `Duplicate` inventory filter and two fleet gauges for
name collisions, plus the "Maintenance only"/"Stale only" label
cleanup.** The same duplicate-server investigation that found the real
serial bug also confirmed six other duplicate-name pairs as **not**
bugs — distinct machines sharing a name across vendors/domains, correct
`(vendor, serial_normalized)` correlation. Both classes deserve
visibility either way, so the operator asked for a way to see every
name collision in the UI and a metric for it, on top of the code fix.

**Built:**
- `features/inventory/rows.ts`'s `filterRows` gained a `duplicate`
  filter: `nameCounts()` counts rows per `name` over the *whole* fleet
  given (not an already-filtered subset — a pair split by another active
  filter would each look unique otherwise), entirely client-side, no new
  endpoint (ADR-0033). A `Duplicate` checkbox sits beside Maintenance/
  Stale in `InventoryPage.tsx`.
- Renamed "Maintenance only"/"Stale only" to "Maintenance"/"Stale" (no
  product meaning change — three consistent labels, the operator found
  "only" redundant once there were three toggles).
- Two new unlabeled Prometheus gauges, `server_scan_duplicate_name_
  groups`/`_servers`, computed in the same `fleet_snapshot` `$facet`
  pipeline as everything else in ADR-0029 (`$group` by `name`, `$match`
  on `count > 1`) — plus matching `:max` recording rules in the chart's
  `PrometheusRule`. No alert yet: a collision isn't inherently urgent
  (6 of 7 in the investigation were fine).

ADR-0029 has a new dated update with the full table; ADR-0016's
2026-09-16 "continued" update has the serial-fallback research and
citations this follows.

**Postscript, same day: this unit's label rename broke CI's E2E job.**
`frontend/e2e/maintenance.spec.ts` still used `getByLabel("Maintenance
only")`, which no longer exists — the local frontend gate does not run
Playwright (`npm run test:e2e` needs a live backend+frontend, not part
of `npm run lint/typecheck/test/build`), so this reached CI, not review.
Fixing it surfaced a second, previously-latent `getByLabel` trap now in
`.claude/rules/frontend.md`: a bare `getByLabel("Maintenance")` is a
51-element strict-mode violation because it matches every row's `Put X
into maintenance`/`End maintenance on X` button `aria-label`, not just
the checkbox — `getByRole("checkbox", { name: "Maintenance" })` is the
fix. Verified by actually running the full local Playwright suite
rather than trusting the text-diff alone — 10/10 E2E passing before
pushing. **Lesson for next time a filter label changes: grep
`frontend/e2e/*.spec.ts` for the old text before calling a rename
done**, since nothing else catches it before CI.

---

**2026-09-16 — a blank Redfish `SerialNumber` falls back to
`Chassis.SerialNumber`, closing the real duplicate-document bug the
Model fallback's sibling investigation found.** The operator's own live
testing found a DGX host reporting `SerialNumber: ""` (unprogrammed
SMBIOS, not a transient failure) — `serial_normalized` empty means
correlation never finds `existing`, so the collector's two runs at
investigation time each minted a fresh document (`ocp4-five-
bpod-compute-06`, two `_id`s, same BMC). Six other duplicate-name pairs
in the same report were confirmed as **not** bugs — genuinely distinct
machines sharing a name across vendors/domains, correct
`(vendor, serial_normalized)` correlation behavior.

**Researched against DMTF's schema before fixing** (the operator asked
for this explicitly): `ComputerSystem.SerialNumber` and
`Chassis.SerialNumber` are documented as two different things that can
legitimately disagree; `Chassis.Links.ComputerSystems` can name more
than one system, in which case that chassis's own serial cannot be
safely attributed to just one of them. `mapping._chassis_serial` checks
that reverse link and refuses the fallback above one system. `_dell_serial(
system) or _clean_serial(system.get("SerialNumber")) or _chassis_serial(
chassis)` — same precedence as before, one source appended.
`_chassis_fallback()` (was `_chassis_product_name()`) now fetches the
chassis for either a blank `Model` or `SerialNumber`; a record still
serial-less after all three logs `redfish.no_serial` (previously
silent). ADR-0016 has a second 2026-09-16 update ("continued") with the
full citations.

**Deliberately not done, pending an operator decision**: a serial-less
ingest correlation guard (`(source_provider, network.bmc.host)` as a
fallback key) and cleanup of the two documents this host had already
accumulated — both bigger, riskier changes than what was asked for.

Full backend gate clean, 1407 tests passing. New/renamed
`test_redfish_chassis_fallback.py` (pure `_model`/`_chassis_serial`
unit tests) plus an expanded `TestChassisFallback` in
`test_redfish_collector.py` (absent/blank/whitespace/real-value for
both fields, the multi-system collision guard, and the no-extra-request
guarantee).
**Open:** the ingest correlation guard and Mongo cleanup above; unchanged
from prior entries — whether any real BMC populates `InputPowerWatts`,
and whether `$expand` is actually honored beyond what's advertised.

---

**2026-09-16 — the server detail page shows a GPU-derived Model hint when
the chassis never reported one, then a real fix landed for the more
common case.** A DGX/HGX-class host's BMC often omits
`ComputerSystem.Model` entirely, so the detail page showed "—" even
though the same server's GPUs were already correctly enriched via
`GpuCatalog`. First shipped a UI-only fallback (`frontend/src/lib/
gpuModel.ts`'s `inferredGpuModel`, labeled "(from GPU)", `Server.model`
itself untouched — ADR-0021's second 2026-09-16 update).

**Then the operator found the real fix**, testing against the air-gapped
fleet: some of these hosts report `Model` as empty/whitespace but their
`Chassis` resource carries the true value in `ProductName` (confirmed
via `curl .../Chassis/Self | jq '.ProductName'`). Built
`mapping._model(system, chassis_product_name)`: a real, non-blank
`Model` always wins; the chassis fetch happens only when `Model` is
already unusable, via a `_chassis()` helper extracted from `_psus`/
`_pcie_gpus`'s existing duplicated `Links.Chassis` walk. This actually
fills `Server.model` — no fabrication, the chassis genuinely reports the
model on a different resource — so the frontend hint above now only
matters for a host where even `Chassis.ProductName` is blank. ADR-0016's
2026-09-16 update (a second one, after the PCI-table entry) has the
detail. Full gate clean; new `test_redfish_model_fallback.py` plus a
`TestModelFallback` class in `test_redfish_collector.py` cover the
absent/blank/whitespace/real-model cases and the no-extra-request
guarantee.

**Open:** unchanged — whether any real BMC populates `InputPowerWatts`,
and whether `$expand` is actually honored beyond what's advertised, both
need further live runs to settle.

---

**2026-09-16 — the PCIeDevice GPU-model table is now operator-extensible,
same as `INVENTORY_GPU_MODELS` already is for `GpuCatalog`.** The
operator asked, reasonably, why the PCI ID table
(`_NVIDIA_PCI_DEVICE_MODELS` at the time) was hardcoded when
`GpuCatalog`'s own equivalent is not.

**Built:** `INVENTORY_REDFISH_PCIE_GPU_MODELS` (`"vendor_id:device_id:Model
Name"`, comma-separated), parsed by `parse_pcie_gpu_models` and merged
over the built-in table by `factory._pcie_gpu_models` — mirroring
`gpu_catalog(settings.gpu_models)`'s own merge over `GpuCatalog`'s
built-in table exactly. Renamed the built-in table
`_BUILTIN_PCI_DEVICE_MODELS` and rekeyed it `(vendor_id, device_id) ->
model` (was NVIDIA-only, keyed by device ID alone) so an operator entry
can name **any** vendor — directly closing the "AMD/Intel unresearched"
gap without this codebase researching them itself.

**Also expanded the built-in table** with every plausible device ID
from the original research pass: Tesla P100 12GB/16GB (already
catalog-matchable), A800 40GB/80GB, H800, and A10G. The latter three
needed new `gpu_models.py` rows/aliases — A800 40GB sourced from
NVIDIA's own datasheet, A800/H800 80GB from Lenovo's OEM product guide
(neither has a public NVIDIA page — confirmed), A10G as a new alias on
the existing A10 row per AWS's own datasheet confirming the identical
24GB. Pre-Pascal Tesla IDs (Fermi/Kepler/Maxwell) deliberately excluded
— out of scope for the DGX/HGX-class fleet this feature targets, and
`gpu_models.py`'s own sourcing standard forbids guessing VRAM for
hardware this platform has no evidence any real estate still runs.

Helm/`.env.example` wired: `INVENTORY_REDFISH_PCIE_GPU_MODELS` in both
`values.yaml` (`collectors.redfishStandalone.pcieGpuModels`) and both
CronJobs, and a real, sourced example in `.env.example` (an AMD ID, the
one class the built-in table still can't resolve on its own).

Full gate clean; `test_redfish_pci_ids.py` covers the parser, the
operator-override-wins-over-built-in case, and an end-to-end
`GpuCatalog.enrich()` proof (the real catalog, not a stub) that a
resolved model string actually enriches VRAM.

Separately shipped the same day (d25cdf4, no CLAUDE.md entry at the
time): `values.yaml`'s PCIe GPU defaults flipped to fleet-appropriate —
`pcieGpuDetection: true`, `pcieGpuMaxDevices: 250` (real hosts measured
133-214), `hostBudgetSeconds: 600` (a slow-path host measured ~6.5 min).

**Open at the time:** whether any real BMC populates `InputPowerWatts`,
and whether `$expand` is actually honored beyond what's advertised —
both needed further live runs to settle.

---

**2026-09-15/16 — PSU draw and PCIeDevice GPU model both went from
"unknown" to real data; the PCI ID table then made operator-extensible.**
Continuing the same day's GPU-baseboard-tray and PCIeDevice-fallback
work (ADR-0016's 2026-09-15 updates carry that narrative). Helm gap
closed: `INVENTORY_REDFISH_PCIE_GPU_DETECTION`/`_MAX_DEVICES`/
`_MAX_GPUS` had no chart wiring — added to `values.yaml` and both the
`REDFISH_STANDALONE` and OpenManage CronJobs (OpenManage
cross-references `redfishStandalone`'s own values, matching the
existing `caBundle` precedent).

**PSU `power_watts`** was `None` "by construction, not yet researched" —
DMTF's `PowerSupply.v1_5_1`/`PowerSupplyMetrics.v1_1_2` schemas confirm
real-time input power lives on a separate linked `PowerSupplyMetrics`
resource (`InputPowerWatts`), never on `PowerSupply` itself — the same
"telemetry one link away" pattern GPUs already used. Built
`_psu_telemetry` (mirrors `_gpu_telemetry`).

**Every PCIeDevice-sourced GPU showed the generic `"10DE VGA"`/`VRAM
unknown`.** `Manufacturer` (`"10DE20B2"`) packs the PCI-SIG vendor ID and
device ID as 8 raw hex digits. The operator asked for "an official Cisco
list" — there isn't one; PCI vendor/device IDs are PCI-SIG's registry,
unrelated to Cisco. The real authority is the **PCI ID Repository**
(pci-ids.ucw.cz). `20B2` resolves to `GA100 [A100 SXM4 80GB]`, confirmed
against three independent sources and matching the operator's own EPYC
7742 + 2048GiB fleet exactly. Built `_pci_ids_from_manufacturer` +
a built-in table mapping only to strings `GpuCatalog` already carries as
aliases, so `GpuCatalog.enrich()` fills in VRAM automatically — zero
changes to `GpuCatalog` itself.

**Then made operator-extensible**, at the operator's own suggestion —
the same override relationship `INVENTORY_GPU_MODELS` already has with
`GpuCatalog`'s own table didn't exist for this new, smaller table.
`INVENTORY_REDFISH_PCIE_GPU_MODELS` (`"vendor_id:device_id:Model
Name"`, comma-separated) is parsed by `parse_pcie_gpu_models` and merged
over the built-in table (renamed `_BUILTIN_PCI_DEVICE_MODELS`, rekeyed
`(vendor_id, device_id) -> model` so it is no longer NVIDIA-only) —
directly closing the AMD/Intel gap without this codebase researching
those vendors itself. Also expanded the built-in table itself with
every plausible device ID surfaced during the original research:
Tesla P100 12GB/16GB, A800 40GB/80GB, H800, and A10G — the latter three
needed new `gpu_models.py` rows (A800/H800, sourced from NVIDIA's own
40GB datasheet plus Lenovo's OEM product guide for the 80GB variants
neither has a public NVIDIA page for; A10G as a new alias on the
existing A10 row, per AWS's own datasheet confirming the identical
24GB). Pre-Pascal Tesla IDs (Fermi/Kepler/Maxwell) were deliberately
left out — out of scope for the DGX/HGX-class fleet this feature
targets, and gpu_models.py's own sourcing standard forbids guessing VRAM
for hardware this platform has no evidence any real estate still runs.

Full gate clean throughout; `test_redfish_pci_ids.py` covers the parser,
the operator-override-wins-over-built-in case, and an end-to-end
`GpuCatalog.enrich()` proof (not a stub) that a resolved model string
actually enriches VRAM.
**Open:** whether any real BMC populates `InputPowerWatts`, and whether
`$expand` is actually honored beyond what's advertised — both need
further live runs to settle.

---

**2026-09-15 — two real Redfish standalone defects from the operator's
air-gapped estate, both shipped.** The operator pasted a live finding
write-up (from a separate session against real hardware) for review and
re-implementation here, not a verbatim diff to trust — research caught
one real bug in it before it shipped.

**1. A GPU-baseboard tray with a non-CPU companion (an FPGA) was
rejected as a tray.** `has_only_gpu_processors` required *every*
processor to be a GPU; redefined to "at least one GPU, none a CPU" — a
non-CPU, non-GPU companion (FPGA, NVSwitch, ...) no longer disqualifies
it. Caught in review: the pasted fix used `p.get("ProcessorType", "")`
for the CPU check, silently breaking `cpu_summary`'s own established
convention that a `Processor` with no `ProcessorType` at all is a CPU —
fixed to `p.get("ProcessorType", "CPU")` before shipping, or a normal
host with unmarked CPUs and a GPU add-in card would have misclassified
as an all-GPU tray. `docs/adr/0016`'s 2026-09-15 update.

**2. A GPU reported only as a `PCIeDevice`, never `Processors`, read as
0 GPUs.** Confirmed live: `Manufacturer` carries a PCI-SIG vendor ID
concatenated with a device ID (`"10DE20B2"`, NVIDIA), `Description` is
the closest thing to a model name (`"10DE VGA"`) — real hardware,
despite `DeviceType: "Simulated"` being a genuine, confusing BMC quirk.
Built as an opt-in fallback (`INVENTORY_REDFISH_PCIE_GPU_DETECTION`,
off by default, triggered only when `Processors` reports no GPU):
`is_gpu_pcie_device` requires a known vendor ID *and* a display-shaped
`Description` (NVIDIA/10DE confirmed live; AMD/Intel included but
unresearched). Before implementing the pasted design's brute-force
per-device scan (measured ~6.5 min for 214 devices), researched DSP0266
directly: `$expand=.($levels=1)` is combinable with `$select` and
collapses a whole collection into a handful of requests when advertised
via `ProtocolFeaturesSupported.ExpandQuery`. The operator checked their
fleet live and confirmed most BMCs (Redfish 1.7) advertise
`ExpandQuery.NoLinks: true`. Built `_paged_members` to try `$expand`
first and transparently degrade to the original per-device `$select`
scan when a BMC doesn't honor it.

**The "is `$expand` actually honored" question got answered live, and
the answer was no, for a case this design hadn't covered.** The
operator tested a DGX H100: its `Systems/DGX.PCIeDevices` is a direct
link array on the `ComputerSystem` itself — a second real shape,
distinct from `Chassis.PCIeDevices`'s actual collection resource — and
`$expand=PCIeDevices` (the named-property form) silently returned 0 of
133 real entries. Fixed: `pcie_device_refs` reads the array shape
directly (no collection exists to `$expand`); both shapes are now
checked and merged; `_paged_members` detects the DGX's exact failure
signature (`Members@odata.count > 0` with zero `Members` returned) and
retries without `$expand`.

**Two more fixes from the same fleet, same day:** the Helm chart never
got the three new `INVENTORY_REDFISH_PCIE_GPU_*` settings wired in —
added to `values.yaml` and both the REDFISH_STANDALONE and OpenManage
CronJobs (the latter cross-references `redfishStandalone`'s own values,
matching the existing `caBundle` precedent, rather than a second set of
knobs). Then the operator reported every PSU showing `draw unknown` and
every PCIeDevice-GPU showing the generic `10DE VGA`/`VRAM unknown` —
both researched and fixed: PSU real-time draw lives on a separate linked
`PowerSupplyMetrics.InputPowerWatts`, the same "telemetry one link away"
pattern GPUs already used (`_psu_telemetry` mirrors `_gpu_telemetry`);
a PCIeDevice's `Manufacturer` decodes to a real PCI vendor+device ID
pair (`10DE20B2` → NVIDIA, device `20B2`), confirmed against the PCI ID
Repository (pci-ids.ucw.cz — not a Cisco list) as `GA100 [A100 SXM4
80GB]`, matching the catalog's own `"A100-SXM4-80GB"` alias exactly —
`_NVIDIA_PCI_DEVICE_MODELS` resolves it so `GpuCatalog.enrich()` fills
in VRAM automatically at ingest, no changes to `GpuCatalog` itself.

Full gate clean throughout; new `test_redfish_gpu_baseboard.py`,
`test_redfish_pci_ids.py`, an expanded `TestPcieDeviceGpuFallback`, and
a new `TestPsuTelemetry`/`TestPowerWatts`.
**Open:** AMD/Intel PCIeDevice GPU vendor IDs remain unresearched — only
NVIDIA/10DE is confirmed live. Whether a real BMC populates
`PowerSupplyMetrics.InputPowerWatts` at all is unconfirmed — same
caveat GPU telemetry carried before its own live run settled it.

---

**2026-09-14, later — both UCS Central findings shipped, plus a live
data-quality bug found and fixed along the way.** Continuing the same
day's PSU/vNIC investigation: the operator ran `verify_ucs_central.py`
live and confirmed both open questions. Section 9 (query one domain's
own UCS Manager directly, bypassing Central) got 42 `equipmentPsu` / 2
`equipmentRackUnitPsuStats` back — settling that Central's own API never
proxies statistics classes at all, independent of any domain policy.
**Shipped:** `Psu.power_watts` (real-time input power, alongside — never
replacing — the existing rated `capacity_watts`), read through
`UcsManagerProvider`'s new 14th domain-wide query and DN-joined onto its
owning PSU in `_psus`; Intersight/OneView/Redfish set it `None` with a
one-line pointer, matching `Gpu.power_watts`'s existing per-vendor
pattern; the fake provider populates it ~5% of the time for UCS_CENTRAL
only, echoing the confirmed 2-of-42 live ratio. **Also shipped:** vNIC
`link_state` (both `_nics` and a `VNIC`-kind `_attachments` call) now
reads `operability` instead of `oper_state` via a new
`_vnic_link_state` — this reopens the exact false-CRITICAL case
ADR-0027 fixed on 2026-09-12, but safely: that fix's
`network.links_known_count` gate stays, so a mostly-`operable` fleet
just now has a real non-zero denominator instead of a permanent zero
one. ADR-0027 and `docs/architecture.md` both got dated updates rather
than silent rewrites.

**Caught mid-session, before it shipped:** the fake generator's first
`power_watts` draft used `rng.random()` conditionally on
`collector is UCS_CENTRAL` inside `_build_psus` — exactly the landmine
ADR-0027's own "Seeded data" section already named for `_link_states`
(a vendor-conditional draw on the one shared `rng` stream shifts every
later server's fields for the same seed, corrupting the whole fleet mix).
Caught by actually re-seeding and measuring rather than trusting the
diff — fixed by keying the decision off `index` via `zlib.crc32`
instead, matching `_link_states`'s own pattern; re-verified the site
distribution (211/224/224/220/121) came back byte-identical after the
fix. **The user also asked to make disk `na`/`unknown`, physical
`indeterminate`, and disk `offline`/`self-test-failed` all "known"** —
declined for the first three (ADR-0009/0027's deliberately-unmapped
no-verdict states, pinned by tests; forcing a severity would be exactly
the fabrication `None`-means-unread exists to prevent) and explained why;
the fourth turned out to already be correctly mapped to CRITICAL in
production — only `verify_ucs_central.py`'s own separate hand-copied
`_DISK_HEALTH_MAP` mirror had drifted and was reporting false gaps, fixed
by importing the real `_disk_health` directly so it cannot drift again
(ADR-0009 updated).

**README re-measured live**, not estimated: same seed/count, network
policy counts moved from 22 CRITICAL/17 MAJOR to 25/20 (+3/+3, all from
UCS Central; Intersight still 0/0, unchanged and still exempt — no
equivalent field researched for it). Full gate (backend, frontend, helm
lint, 1337 tests with the dev stack up) clean throughout.

---

**2026-09-14 — two UI reports from the operator's own UCS Central fleet
turned into two previewed-not-wired findings, plus a chart timeout gap
closed.** The operator reported PSU wattage showing `0W` in the UI
despite the PSU's own model naming a wattage (e.g. `UCSC-PSU1-770W`), and
vNIC state showing `UNKNOWN` almost everywhere despite UCS Manager's GUI
showing "Operability: Operable" per vNIC. Neither was fixed blind.
Re-checking the installed `ucsmsdk` source (not assuming last time's
research still holds, per convention 1) found: `Psu.capacity_watts`
already reads `equipmentPsu.psu_wattage` correctly — the GUI's real
number lives on a wholly separate child MO,
`equipmentRackUnitPsuStats.input_power`, fed by the stats poller; and
`AdaptorHostEthIf` (vNICs) has a **second** property, `operability`,
distinct from the `oper_state` ADR-0009 already found mostly-UNKNOWN and
concluded (wrongly, it now looks like) had "no better signal" — same
enum, present since UCS Manager 1.0(1e), and it is `operability` the GUI
actually labels "Operability". Following the exact precedent ADR-0009
set for `fabric_name` ("preview it live before wiring anything in"),
`tools/verify_ucs_central.py` gained sections 7 and 8 to print both
fields against the operator's real domains before any domain-model or
mapping change — both are documented in `docs/cisco-collectors.md` as
open, unconfirmed-live findings, not yet fixes. **Separately fixed:**
`collectors.ucsCentral` had no connect-timeout override in the Helm
chart even though `INVENTORY_COLLECTOR_CONNECT_TIMEOUT_SECONDS` already
governs its UCS Manager logins per-domain (Intersight already exposed
its own); added `collectors.ucsCentral.timeoutSeconds` (240s).
**The operator ran sections 7-8 live** (5586 PSUs / 12583 vNICs, real
fleet): `psu_wattage` reads `0` on 4770 of 5582 equipped PSUs (real,
non-zero on the rest — the field is not universally broken) while
`equipmentRackUnitPsuStats` returned **zero** MOs through Central for any
of them; `operability` reads `operable` on **100%** of vNICs against
`oper_state`'s 99.75% UNKNOWN (12551/12583), confirming it is a real,
populated signal. **A materially bigger finding surfaced checking what
consumes it**: `health_policy_defaults.py`'s `network.all_links_down`
(CRITICAL) and `network.single_link_up` (MAJOR) both gate on
`links_known_count`, and `_nics` returns vNICs whenever a server has
any (host-preferred over physical, `docs/cisco-collectors.md` "Which MAC
the OS actually sees") — so for essentially every *associated* UCS
server, `links_known_count` is silently ~0 today and **neither policy
has ever been able to fire for the UCS fleet**, not a display-only bug.
Added **section 9** (queries one domain's own UCS Manager directly,
bypassing Central) to settle whether Central itself is what blocks
`input_power` — not yet run. Checked `_OPER_STATE_MAP`: an unrecognized
`operability` value falls to UNKNOWN, never a false DOWN, so switching
`_nics`' vNIC `link_state` to it cannot manufacture a false CRITICAL from
an exotic transient state (`config`/`discovery`/...) — the one thing
still genuinely unconfirmed is whether UCS Manager ever actually reports
a non-`operable` value for a vNIC with a real problem, since this fleet
has zero negative examples so far.

---

**Before that, 2026-09-14 — the inventory page moved into the browser (ADR-0033), and
the delivery path got its compression.** The operator corrected the
scale to **2,500 today, 5,000 at most in one to two years** (10k/50k are
test headroom), and asked for a first-principles answer to "why not
filter in the UI?". The research and measurements are in the ADR; the
short version: the fleet as flat rows is 187 KB gzipped, every browser
operation is under a frame, and the API's own list path would cost 618 ms
per fleet-sized request because it validates `Server` per document — so
a new `GET /servers/rows` reads a Mongo projection into a flat
`ServerRow`, is cached as wire bytes under ADR-0028's invalidation, and
carries a weak ETag (body byte-stable: `generated_at` is the newest
`updated_at`, not the build time — the first version got that wrong and
the idle benchmark window caught it). The frontend polls it every 30 s
and does filter/search/sort/facets/paging in `features/inventory/rows.ts`;
`cursor` became `page`; search is substring; sort is natural. Before/after
was measured with a Playwright harness on the same seeded fleet (medians
in the ADR): filter clicks 66–102 ms → 15–30 ms event-to-DOM, 11 API
requests per session → 2, wall-display idle now refreshes on 304s.
Shipped alongside: the API gzips responses over 1 KB (level 6, measured),
nginx gzips the bundle (494 → 143 KB) and serves `index.html` as
`no-cache`. The same harness at 10k and 50k is in the ADR (fine at 10k,
wrong at 50k — 2.4 s first load; the operator's ceiling is 5k). A
pre-commit verification pass (API hammer + UI walk, both in the ADR)
caught a search-parity gap and a reflowing filter row, both fixed. Then
at the operator's request: `GET /servers/facets` deleted (nothing called
it; `feat!:`), every dropdown option counts — `(0)` included, sites too —
the State column sorts by severity, and a pre-existing bug where two
filter changes under ~100 ms apart lost the first was fixed by building
the next URL from the live location.

---

**Before that, 2026-09-13, evening — the stale filter, `INFO` retired, and a layering fix.**
The inventory gained `?stale=true` (a `$$NOW`-based `$expr` so the cursor
binding stays constant — `.claude/rules/mongodb.md`), a `stale` flag on
every server response, a `stale` facet, a `Stale 20h` chip in the State
column and a relative `Last seen` on the detail page (ADR-0029 update).
`HealthSeverity.INFO` is gone: no shipped policy ever produced it; a
stored `INFO` decodes as `HEALTHY`. And the morning's commit had made
`app.api` import `tools.run_collector` — the CLI layer above it — which
worked in the container and CI only because uvicorn's default `--app-dir .`
puts the repo root on `sys.path`, and broke the README's documented
`--app-dir backend` command; provider construction now lives in
`app.infrastructure.providers.factory` and both callers import it from
there. Verified in a real browser (Playwright against the seeded dev
stack): a `Seen` column was built, measured to push Maintenance off a
1440px viewport, and removed. Earlier the same day:

**2026-09-13 — `GET /api/v1/servers/available`** (ADR-0032). A read API for
`BareMetalHostUCS`'s BMH-creation flow to call instead of querying HP
OneView / Cisco UCS Central / Dell OME / Cisco Intersight live itself:
`?name=` for one exact server; `?pattern=` (a real MongoDB regex,
capacity-token-aliased — `5tb` also matches a bare `hypershift` server,
`10tb` a `hypershift-data` one) for a health-tiered, randomly drawn,
`?count=`-bounded set; `?vendor=`/`?source_provider=` to narrow either.
Each item is a purpose-built `AvailableServerItem` carrying only what
`bmh-generator-operator` consumes (second commit, same day, after reading
its generators). Candidates come from Mongo; only the few being returned are live-verified,
via a new sixth abstract method `get_one(ServerIdentity)` on
`ServerInventoryProvider` (implemented in all seven providers) and a new
`IngestService.ingest_one`. The API pod now mounts the
collector-credentials Secret for this; an unconfigured vendor degrades to
trusting Mongo. Shipped with it: `INVENTORY_MAX_AVAILABLE_COUNT` and
`INVENTORY_CAPACITY_ALIASES` (Helm `config.maxAvailableCount`/
`.capacityAliases`), a `flake8-bugbear` allow for FastAPI `Query`/`Depends`
defaults, and this CLAUDE.md restructure — three path-scoped rules under
`.claude/rules/`, the history moved to `docs/notes/`. **Open:** Intersight's
`get_one()` owner-relation `$filter`s have never run against a live tenant
— the next `verify_intersight` pass should exercise one.

**Before that, 2026-09-13, late — the comment sweep.** Eight parallel
agents cleared every one of the 701 comment-density violations and then
deleted every short comment that merely restated the code: 193 files,
−3,600 lines net, the baseline now empty (convention 8). Every displaced
fact went to its topical doc — `docs/cisco-collectors.md`,
`docs/dell-collectors.md` (new "NICs" section), `docs/hpe-collectors.md`,
ADR-0016's dated update (Redfish implementation facts), ADR-0007/0012/0026
updates, `docs/architecture.md` (the fake provider's shape, the provider
contract, the default-policy table, how `run_collector.py` is put
together, the `default_system_rules` ordering history), `deploy/README.md`
and `.env.example`. Six stale statements were corrected on the way. Two
things it surfaced: `Manager` carried five never-written, never-read
fields (`site_id`, `parent_manager_id`, `bmc_credential_ref`, `metadata`,
`ALLOWED_PARENT_TYPES`) plus an index on one of them — removed the same
night, index retired via `RETIRED_INDEXES`, old documents load unchanged
(`tests/integration/test_manager_repository.py`); and keyset paging
on `updated_at`/`last_seen_at` returned an empty second page (a real
`datetime` in `$gt` against ISO strings — ADR-0006's trap), confirmed
live and fixed in the commit after the sweep.

**Before that, 2026-09-13, night — releases deploy themselves** (ADR-0031).
CI gained a `deploy` job after `publish`: it checks out redbull-platform
with `REDBULL_WRITE_TOKEN`, `rsync`s the chart's templates/files into
`gitops/charts/server-scan`, `yq`s the two image tags and `appVersion`,
renders offline, and pushes one `chore(server-scan): pin images to X`
commit with a rebase-retry. The gitops `values.yaml` is never replaced.
Also that evening: the GPU category was never rolled into overall health
(a DOWN GPU read HEALTHY) — fixed in v1.1.3, see "Key technical facts".

**Before that, 2026-09-13, evening — v1.1.0** — health policies are scoped
to a *set* of collectors and the Rules & Policies page groups them by
scope (ADR-0030). `PolicyScope.manager_types` (list, empty = everyone)
replaces `manager_type`; the two UCS fabric-path defaults are scoped to
`vendor=cisco, manager_types=[UCS_CENTRAL, INTERSIGHT]`, everything else
is general; the page shows "General" first, then "Cisco — UCS Central,
Intersight", each sorted CRITICAL → MAJOR → WARNING. The real fix
underneath: **a manager-scoped policy had never matched any server** —
every evaluation call site passed `manager_type=None` — and
`Server.source_provider` is now threaded through as that value. See the
"Key technical facts" entry. Same evening: `/gate` lost its
`disable-model-invocation` flag so a session can run it itself, which
was the point of it.

**Before that, 2026-09-13, later** — **the repository is
`team-redbull/server-scan`**, renamed from `server_scan`. Every `v*` tag
and GitHub Release up to v17.4.3 was deleted at the operator's direction
and versioning restarted: the first release under the new name is
**v1.0.0**, and the images are `ghcr.io/team-redbull/server-scan-api` /
`-frontend` (the old `server_scan-*` packages are deleted from GHCR).
ADR-0010's dated update records it. Two things came out of the same
afternoon: the publish job is now re-runnable after a failed step — a
GitHub API outage left a tag with no release and no images, and the
"version moves forward" guard then refused the re-run until the tag was
deleted by hand — and redbull-platform was pinned to `1.0.0` and
deployed (Synced/Healthy). The operator also stated the real estate:
**~5,000 servers today, up to 10,000** — the scale statements in this
file, `README.md`, `docs/architecture.md` and `docs/arc42.md` now say
that, with the 50k verification kept as the measured headroom.

**Before that, 2026-09-13** — the Claude Code setup itself: `/gate`,
`/docs-sweep`, three enforcing hooks and two review agents, all under
`.claude/` (tracked, per convention 4); MCP servers stay user-level. See convention 7 for what each does. Nothing in the
platform changed.

**Before that, 2026-09-12, later the same day** — staleness
detection (ADR-0029), item 0 of the not-done list: fleet gauges on
`/metrics`, a `ServiceMonitor` + `PrometheusRule` in the chart, and the
frontend's nginx collapsed to three `location` blocks. Also the same day:
maintenance is switched only from the inventory list now (the detail page
is read-only for it), the Name column is left-aligned with everything
else centred, and the Helm chart's fake collector seeds 2,500 servers to
match the operator's real estate.

**Earlier the same day** — eight operator-requested changes, all
shipped. The deployment ones first:

- **The Helm chart is `deploy/helm/server-scan`**, renamed from
  `server-inventory`, along with `app.kubernetes.io/part-of`, the
  `serverScan.*` template helpers, the project name in `pyproject.toml`,
  `INVENTORY_SERVICE_NAME`, `scripts/dev-up.sh`'s pod name, and **the
  Mongo database and user, both now `server-scan`**. The database rename
  was made at the operator's explicit direction after the orphaning risk
  was raised: **an existing deployment's data stays in the old
  `server_inventory` database and must be moved by hand** — `mongodump
  --db server_inventory` then `mongorestore --nsFrom 'server_inventory.*'
  --nsTo 'server-scan.*'`. A hyphen in a Mongo database name is legal and
  was verified against a real server, not assumed; only the `mongosh`
  shell needs `db.getSiblingDB("server-scan")` rather than dotted access,
  since `db.server-scan` parses as subtraction.
- **Exactly one Route, and it does not gain one per endpoint.** The Route
  only gets traffic into the cluster; the frontend's nginx decides which
  paths belong to the API and forwards them to its Service
  (`frontend-api-proxy-configmap.yaml`, mounted at
  `/etc/nginx/api-proxy.d`, which `frontend/nginx.conf` includes). So
  `route.apiPaths` and the five path-scoped API Routes are gone, and
  **exposing another API path is one `location` block there** — no second
  Route, no second hostname. Currently forwarded: `/api/`, `/health/`,
  `/metrics`, `/docs`, `/redoc`, `/openapi.json`. It is a list rather
  than a catch-all because the SPA owns `/` and has its own client-side
  routes (`/servers`, `/rules`, `/health-policies`) that must not be
  proxied.
- **The standalone Redfish TOMLs live in the chart**, at
  `deploy/helm/server-scan/files/redfish/`, read with `.Files.Get`
  (`collectors.redfishStandalone.inventoryFile`/`credentialsFile`). The
  inventory file is the default source; **the credentials file is opt-in
  and empty by default because rendering it puts BMC passwords in git**,
  and `credentialsSecret` still wins.
- **`helm template` passing proves nothing about a missing value.** Helm
  renders an absent `.Values.x` as an empty string with no warning, so a
  mis-nested values file (a block inserted between a map's `enabled` and
  its other keys — done twice on 2026-09-13, in this repo's own
  `values.yaml` and again in redbull-platform's copy) rendered
  `expr: server_scan:collector_silent_seconds >` and sailed through
  `helm lint`, `helm template` and `promtool`. Only OpenShift's
  `prometheusrules.openshift.io` admission webhook rejected it, at Argo
  sync time. Two things now stand in the way: every threshold the
  PrometheusRule reads is wrapped in `required`, so the render fails
  with a message naming the key; and **before pushing a chart change,
  run it against the real cluster** — `helm template ... | oc apply
  --dry-run=server -f -` exercises every admission webhook, which nothing
  offline can.
- **CI has a `helm` job** that lints every chart under `deploy/helm`
  (discovered, not listed) and `helm template`s each one under the value
  combinations the defaults never reach. It uses the runner's
  preinstalled helm rather than `azure/setup-helm`, so ADR-0013's
  SHA-pinning obligation gains nothing new to maintain.

And the four application ones: the Unassigned site card is hidden while empty (a configured
site still shows at zero); the Redfish credential circuit breaker is
deleted so every BMC is attempted every run, with `OPENMANAGE` now
writing a `reachable=False` placeholder for a rejected login as well as a
dead one; the inventory table gained a one-click per-row maintenance
switch; and UNKNOWN stopped counting as a health verdict (ADR-0027 —
this was a real fleet-wide false CRITICAL on Cisco, not a hypothetical).
See the "Key technical facts" entries for the last two.

**Work before that, 2026-09-10** — cluster membership, finished and
documented. `Server.openshift` is now written by two real CronJobs
(`docs/adr/0024-openshift-cluster-membership.md`), `OpenShiftLifecycle`
was trimmed from ten fields to five at the user's direction,
`OpenShiftState` narrowed to AVAILABLE / INSTALLED /
INSTALLED_TO_INVENTORY, and the kustomize tree at `cronjobs/` was replaced
by a Helm chart at `deploy/helm/openshift-membership` (one release per
cluster, for ArgoCD). Three UI changes landed with it: search now finds
mid-name fragments (`docs/adr/0025-...`), the sites landing page gained
Available/Installed cards, and `?site_id=unassigned` works — it never had,
so the site overview's own Unassigned card had always linked to an empty
list.

That commit also fixed the five CI failures the previous one shipped red,
plus a real runtime bug `ty` caught only because CI never got that far:
`AuditService(...)` called positionally against a keyword-only parameter,
which would have raised `TypeError` on every real collector run.

**Convention 8 is now a CI gate**, not the honor system — see the
convention itself. `scripts/check_comment_density.py` with a baseline of
701 pre-existing violations that may only shrink.

The most recent user direction before that was: real vendor collectors
first, deployment/CD gaps and auth deliberately parked. **Every planned vendor
collector now exists, and as of 2026-09-08 every one of them has had a
live field pass against real hardware, every one finding at least one
real defect** — `UCS_MANAGER`/`UCS_CENTRAL` against UCSPE, `ONEVIEW`
against a live appliance (ADR-0022's "Results, 2026-09-07"), `INTERSIGHT`
against the user's on-prem Private Virtual Appliance, both
`verify_intersight` and `--dry-run` itself (ADR-0017's "second field pass"
section — auth, name resolution, `TotalMemory`'s MiB unit, and five real
defects found and fixed: the `ComputeBoard`-only join gap, a GPU catalog
matcher that couldn't recognize Intersight's own product-name spelling,
and `"OK"` reading UNKNOWN instead of UP/HEALTHY across PSU health,
GPU/NIC `oper_state`, and drive health), and, last to close, `OPENMANAGE`
against a live OME appliance and several iDRAC9 servers on 2026-09-08
(ADR-0020's own flagged "highest-consequence unverified assumption" —
that iDRAC's `SerialNumber` is the Service Tag OME correlates on — turned
out wrong; the real one is `Oem.Dell.DellSystem.NodeID`, fixed the same
day). The natural next steps:

1. **UCS's own leftovers — settled 2026-09-07 by a live UCS Central dry
   run**, see ADR-0009's two "Update (2026-09-07)" sections. **Settled:**
   `total_memory`'s MB assumption is correct (confirmed against the UCS
   UI's own figure, and this also backs Intersight's identical
   assumption); `cpu_model` and per-drive storage detail are confirmed
   populated on real hardware, not just present in the mapping code;
   fabric `fabric_model`/`fabric_serial` are confirmed populated too
   (this was already implemented, just never recorded in the ADR until
   now); and the `health`/`oper=UNKNOWN` question is fully settled —
   `_DISK_HEALTH_MAP` was missing two real failure states (`offline`,
   `self-test-failed`, both now CRITICAL) and `_OPER_STATE_MAP` was
   missing five real `AdaptorExtEthIf` values, both closed against the
   installed `ucsmsdk`'s authoritative enums rather than only what this
   fleet happened to show. Three more raw values were confirmed to be
   correct as UNKNOWN, not gaps: disk `NA`/`unknown` genuinely mean
   "doesn't apply"/"no verdict" in Cisco's own terms, and interface
   `indeterminate` (24% of this fleet's physical ports — common) is
   Cisco's own name for "cannot be determined". A fourth finding wasn't a
   bug at all: `AdaptorHostEthIf.oper_state` (vNICs) turned out to be a
   generic equipment-operability enum, not a link-state one, so reading
   `"unknown"` on 99.75% of vNICs is expected given what the field
   actually measures — no fix exists to make there. **`fabric_name` is
   now built and confirmed live** — `topSystem.name` (the domain's shared
   cluster name; UCS Manager has no per-FI hostname), previewed first in
   `verify_ucs_central`'s section 6, then independently confirmed by the
   user running a short `ucsmsdk` script directly against a real
   air-gapped domain before it was wired in. One more domain-singleton
   query per domain (`ucs_manager/provider.py`), threaded through
   `_attachments`'s new `cluster_name` param. See ADR-0009's second
   "Update (2026-09-07)". **Still open:** `fabric_id` (no source exists)
   and a fully *associated* service profile (nothing tested has gone past
   `config-failure` for want of a boot policy, vNICs and a UUID pool).

2. **OpenManage's own remaining narrow item**: `Oem.Dell.DellSystem.
   NodeID` is confirmed only on iDRAC9. Worth a quick check on any iDRAC7/8
   hardware this estate still runs — those generations may not carry the
   OEM block the same way, and `mapping._dell_serial` falling through to
   `SerialNumber` there would silently reintroduce the wrong serial for
   that generation only.

3. **The Dell iDRAC GPU VRAM check** (`docs/field-test-checklist.md`
   part 3) — one `curl`, opportunistic, only if a Dell server with a GPU
   fitted is ever to hand. Settles whether the built-in GPU catalog needs
   to carry Dell's own spellings or Redfish's `MemorySummary` already
   covers it.

4. **Intersight's own remaining narrow items**, none blocking: the
   DOWN/CRITICAL counterpart to Intersight's `"OK"` vocabulary
   (`normalize_oper_state` and `_drive_health` both), unconfirmed because
   nothing on the tested tenant has actually failed; boot-optimized
   storage (`FlexUtil`/`FlexFlash`), confirmed real but not implemented;
   and the smaller ADR-0017 UNVERIFIED-list items (CPU-name field, BMC
   address precedence, clock skew, account region). Worth another
   `verify_intersight` pass opportunistically, not a scheduled action.

5. **Then the deployment/CD and auth gaps above**, which are the rest of
   what "production and really run" means for this platform — staleness
   detection first, since it is item 0 of the not-done list and nothing
   else answers "40 hosts have been failing for two weeks". Ask the user
   before assuming this is the next phase; the ordering above is the
   direction they have been steering toward, not a plan they have signed
   off on.

~~Give the Dell collector a seeded shape~~ — **already done, kept here as
a standing caution rather than deleted.** `_UNSEEDED_COLLECTORS` is
empty, `COLLECTOR_TYPES` shapes all five collectors including
`OPENMANAGE`, and `provider_type_for` discriminates Dell by
`server.vendor` rather than by `external_id` prefix. Verified 2026-09-07
(Phase 11 of `docs/notes/2026-09-refactor-plan.md`) — this exact item was
stale once before a session caught it, so double-check before trusting it
a third time.
