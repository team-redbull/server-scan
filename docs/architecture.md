# Architecture

## Purpose

A vendor-neutral inventory of record for a heterogeneous, air-gapped
bare-metal fleet: what servers exist, where, managed by what, classified
how, and how healthy — with every seam a real hardware-manager collector
(Dell OpenManage Enterprise, Cisco UCS Manager, Cisco Intersight, HPE
OneView) and a future OpenShift/MCE agent will need already in place, so
none of those integrations require touching the core.

## Layering

```
backend/app/
  domain/            pure business logic — no I/O, no framework imports
  application/       use-case orchestration over domain + ports
  infrastructure/    MongoDB, Redis, logging — implements domain ports
  api/                FastAPI routers — thin, no business logic
  middleware/         request-id + timing
  observability/      Prometheus metrics
```

Dependency direction is strictly inward: `domain` imports nothing from the
other layers; `infrastructure` implements `Protocol`s declared in `domain`.
This is what lets a real vendor collector, when it lands, become a new
`infrastructure/providers/<vendor>` module plus a `domain` port
implementation — not a change to the classification engine, the health
engine, or any route handler.

```
raw provider facts -> normalized server -> classification -> health policy
                                                    -> persisted state -> UI
```

The fake data generator (slice 1) feeds this same pipeline through a
`ServerInventoryProvider` implementation rather than writing MongoDB
documents directly, so the ingestion path is exercised end-to-end before
any real collector exists.

### The fake provider's shape

`app.infrastructure.providers.fake.generator` is what every dev
environment, demo and screenshot runs against (CLAUDE.md convention 10),
so its choices are recorded here rather than in the code. The seeded
figures and what to look at once seeded are in `docs/fake-data.md`;
the link-fault minority is `docs/adr/0027`'s "Seeded data".

**Epochs.** `generate_servers(epoch=N)` / `seed_inventory --epoch N` let a
later seed run change health so the audit trail shows
`HEALTH_CHANGED`. Epoch 0 (the default) is byte-identical to the
base fleet. For N > 0, `fake.epochs.apply_epoch` post-processes each server
(so no RNG draw shifts): a seed-stable ~6% of reachable servers are
"flappers", each with one fault kind for life (DIMM health, drives, PSUs,
NIC links, GPUs — all read by the default policies) and a per-epoch draw of
recovered, degraded or critical. The component is always emitted, healthy
when recovered, never `None` (which ingest would read as "unread" and carry
the old fault forward). Identity never changes, so ingest updates the same
documents. `--epoch auto` is `floor(unix_time / 21600) % 8`.

- **Managers are a small fixed set, independent of `seed`/`count`**
  (`COLLECTOR_TYPES`, one `Manager` per collector that exists, with the
  same `mgr_<type>` id `tools.run_collector.manager_for` writes on a real
  run). Re-seeding with a different seed or count must not create
  duplicate manager documents — there is a unique index on `name` — and a
  seeded fleet and a really-collected one must resolve `Server.manager_id`
  through the same document. Only the servers vary.
- **Sites come from the configured `SiteCatalog`, never a fixed list**, so
  a deployment that reconfigures `INVENTORY_SITES` gets fake data whose
  hostnames carry *its* site tokens. A `Site` document's id is the bare
  code, no prefix: a server's site is derived from its name and can only
  ever yield the bare code, and a mismatch between the two strings is
  exactly what once made filtering by site return nothing.
- **Which collector owns a server is decided the way the real ones split
  it** (`collector_for`): a Cisco B-series blade lives in a UCS domain and
  is `UCS_CENTRAL`, a Cisco rack unit is `INTERSIGHT` (mirroring the
  `ManagementMode` partition ADR-0017 enforces), HPE is `ONEVIEW`, Dell is
  `OPENMANAGE`, `kubevirt` is `KUBEVIRT`, and only `standalone` is left on its own BMC. Reading it
  back (`provider_type_for`) goes by `external_id`, which is the one thing
  a real collector stamps with its own identity (`kubevirt://` for a VM) — except Dell, where an
  OME-collected server carries the same `redfish://` id a standalone BMC
  would (ADR-0020), so the vendor separates them.
- **The last 4% of the fleet are KubeVirt VMs** (`kubevirt_count(count) = count * 40 // 1000`, ADR-0058),
  each drawn from its own `random.Random(f"kubevirt/{seed}/{index}")`, so servers `0 .. count - k` are
  byte-identical to a fleet seeded before the VMs existed. A VM is always reachable and has no PSU, GPU,
  template (`""`) or RAID verdict; 10% are stopped, so every link is `UNKNOWN` and the VM is `UNKNOWN`
  overall. VMs are never epoch-flapped: the facade's `Status` is always OK. A running VM's `vm_host` names a
  non-hypershift physical server of its own site in cluster `upi-<site>` (5% name a node that does not exist),
  drawn after every other draw so no earlier value moved (ADR-0059).
- **Hostnames span the estate's real shapes**, drawn from a weighted
  family list: `ocp4-hypershift[-data]-<site>-NN`,
  `ocp-<vendor>-<model>-<site>-<cores>c-<gib>gb-[<hw>-]<serial>`,
  `ocp4-mce-<site>-NN`, `ocp4[-<env>]-<site>-<role>-NN`, and a siteless
  `random-server-NNNN`. UPI outweighs hosted-cluster rather than tying it
  so the sites overview's fleet cards read as different numbers — several
  landing on the same count looks like a page bug rather than a fleet
  property — and MCE is a single-weight minority for the same reason. The
  siteless family is still called `unclassified` in the code but has not
  produced `UNCLASSIFIED` since UPI's default rule became `.*` on
  2026-09-10; what it exercises now is the "Unassigned site" state. Every
  other shape embeds the site code as a whole `-`-delimited token, since
  the name is what `parse_site_code` and the classification rules read.
  The `mce` name also matches the UPI catch-all on purpose; the rules'
  ordering is what keeps it out of UPI.
- **The vendor steps by site cycle, not by index.** There are as many
  vendors as default sites, so a plain `index % len(vendors)` locks each
  site to exactly one vendor and leaves every per-site vendor breakdown a
  single bar; a 15% random re-draw keeps it from being perfectly periodic.
- **A Dell hostname's hardware token names a PCIe slot**
  (`nic_slot_for`: `h100` -> slot 8, `h200` -> 33, `10tb-`/`5tb-` -> 2).
  No management API reports an OS-level interface name; systemd derives
  `ens<slot>f<function>np<port>` from PCI topology, so the slot is what
  one is derived from, and the token is the only thing that says which.
  Dell's PowerEdge onboard NIC is a two-port LOM, so a server with no
  add-in card has exactly two `NIC.Integrated.1-*` interfaces (which boot
  as `eno...`) and one with a card has four, onboard first — the order a
  BMC enumerates them, which is what makes "the third and fourth MACs"
  name the card's ports. Only the FQDD-shaped collectors (`OPENMANAGE`,
  `REDFISH_STANDALONE`) take the token, since only an FQDD-shaped
  interface can agree with it; UCS/Intersight servers get `eth<N>` with
  no location, no speed and `UNKNOWN` link state (ADR-0009's 99.75%
  figure), and OneView servers `<adapter> port <N>` with no location or
  speed, about one in 25 with its link states unread (as the real collector).
- **Component health speaks each collector's real vocabulary.** Drives
  and GPUs carry `HealthSeverity` (`HEALTHY`/`WARNING`/`CRITICAL`, the
  value every provider boundary normalizes to — the seeded storage policy
  counts CRITICAL drives), PSUs carry `UP`/`DOWN`/`DISABLED`/`UNKNOWN`
  with ~6% of servers given one DOWN bay so `power.failed_psu_count` has
  something to read locally, and `health_detail` is a cosmetic stand-in
  never read by anything.
- **GPU identifiers come in the spelling each management plane really
  uses**: Cisco a PID (`UCSC-GPU-L40S`), a BMC the vendor's model string
  plus memory type (`NVIDIA A100-PCIE-40GB`, `HBM2e`). `GpuCatalog`
  matches both, normalized, so the fleet carries both or the local view
  only proves half the catalog. A fifth of GPU-bearing servers draw a
  card the built-in catalog deliberately cannot answer for — a PID it was
  never taught (`UCSC-GPU-A100-40`), a bare `NVIDIA A100` it refuses as
  ambiguous, an absent `RTX A6000` — so "VRAM unknown" is visible in dev
  rather than discovered in production. `memory_bytes` is always `None`,
  as it is from every collector but Redfish.
- **Profile templates are illustrative, not vendor facts**: a template's
  name is an operator's own choice, so `_TEMPLATE_NAMES` carries a
  plausible set per collector that has the concept (UCS Central,
  Intersight, OneView, OpenManage — a leftover comment claiming the OME
  and OneView collectors "do not exist" was wrong and is gone) and ~10%
  of those servers get none, a profile applied ad hoc. `REDFISH_STANDALONE`
  is deliberately absent: a bare BMC has no template concept, and
  `OverviewTab`'s `PROFILE_TEMPLATE_LABELS` omits its row for exactly that
  reason (as it does `KUBEVIRT`'s, whose VMs report `""`). Only `UCS_CENTRAL` reports a `profile_dn` (`org-root/org-<site>/
  ls-<name>`), which `parse_site_code` falls back to for a siteless name;
  an Intersight `server.Profile` has no `Dn` at all, so a siteless name
  there really does resolve to no site — a real gap shown, not papered over.
  Since 2026-11-05 the order is BMC IP prefix, then name, then DN (ADR-0057, reversing ADR-0056):
  `INVENTORY_SITE_BMC_PREFIXES` names a site from the BMC IP's leading octets and that wins. Both
  answers are stored (`site_from_bmc`, `site_from_name`); a disagreement is the CRITICAL
  `name.site_conflict` health reason.
- **A zone and a conf type are placement fields, not collected ones** (ADR-0074). `Server.zone`
  (`az1`/`az2`/`az3`, the list is `placement.ZONES`) is written only by an admin through
  `PUT /servers/{id}/zone` and carried forward by ingest. `Server.conf_type` (`c203`, `c2.1`) is read from
  the name by `parse_conf_type` on every ingest unless an admin set `conf_type_override`
  (`PUT /servers/{id}/conf-type`; `null` returns it to the name). Both are `GET /servers` filters
  (`unassigned` for none), `ServerRow` fields and inventory dropdowns; the writes are
  `placement_service.PlacementService`, audited as `SERVER_ZONE_CHANGED` / `SERVER_CONF_TYPE_CHANGED`.
- **Attachments only from the two fabric-interconnect collectors**, the
  set the seeded `connectivity.fabric_paths_down` policies are scoped to
  (ADR-0030), reporting both the physical `adaptorExtEthIf` uplinks and
  the two `adaptorHostEthIf` vNICs carved out of each, distinguished by
  `interface_kind`, so dev sees the two kinds together.
- **Two partial-record shapes exist.** ~4% of the servers from each of
  `OPENMANAGE`, `REDFISH_STANDALONE` and `ONEVIEW` are `reachable=False`
  with an `unreachable_reason` (ADR-0037); an OpenManage or standalone
  one also has every hardware field `None` (the shape
  `OpenManageProvider._unreachable_server` produces), and a standalone one
  has no serial; the fake attaches an `unreachable_detail` text to these stubs (not to the OneView ones) but never seeds `COLLECTION_ERROR` (ADR-0062). A OneView one keeps its data: only the probe failed. A ProLiant Gen9
  carries an iLO 4, against which every OneView subresource call fails,
  so its drives, GPUs, PSUs and `nic_macs` are `None` — unread — while its
  identity is intact. Never `()` or `0`: an empty drive list reads as "no
  drives installed" and takes a healthy server to CRITICAL, the exact bug
  the `None`-means-unread contract exists to prevent. `nics` is the one
  exception, `()` rather than `None`, because it has no unread state — it
  is the richer view of the interfaces `nic_macs` lists, and a server
  whose MACs went unread cannot coherently report per-port detail.
- **Determinism**: every random choice for a physical server goes through one
  `random.Random(seed)` in a fixed order (a VM has its own, above) (`model` and `memory_gib` before
  `name`, because one hostname shape embeds both), so `(seed, count)`
  yields byte-identical output on every machine — asserted in
  `tests/unit/infrastructure/providers/test_generator.py`. Adding or
  removing an `rng` call anywhere in that path shifts every later draw
  and makes `docs/fake-data.md`'s quoted figures stale.

## Request lifecycle

1. `RequestContextMiddleware` assigns/reuses a request id, binds it into
   `structlog`'s contextvars, and logs one structured `request.completed`
   line per request (replacing uvicorn's plain-text access log).
2. Route handlers depend on services, never touch MongoDB/Redis clients
   directly.
3. Any error — expected (`AppError` subclasses) or not — is rendered by
   `app.exception_handlers` as an [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457)
   Problem Details body (`application/problem+json`), extended with a
   stable `code`, the `request_id`, and structured `details`. RFC 9457 was
   chosen over a bespoke envelope because it is the current IETF standard
   for HTTP API errors, not because any prior project used it. Every string
   in the body (`detail`, anything inside `details`) is cut to 1,000
   characters with a marker naming the `request_id` (ADR-0002, 2026-11-09):
   callers copy `detail` into their own errors, and an unbounded one once
   made a Temporal activity failure too large to record.

## Authentication and authorization (ADR-0034)

- **`app.dependencies.get_current_actor`** resolves the caller in one of
  three ways, in order: `Settings.auth_enabled=false` (this repo's own
  default — no AD reachable here) returns a fixed dev-admin `Actor` with no
  further checks; a `Authorization: Bearer` header matching
  `api_token_admin`/`api_token_auditor`/`api_token_viewer` (`hmac.compare_digest`) resolves to
  a `TOKEN` actor at that role, for a machine caller like the BMH generator
  that can't do an interactive AD login; otherwise a session cookie is
  verified. Anything else is 401. `require_admin` layers `role is
  Role.ADMIN` on top, applied to the eleven mutation endpoints in
  `servers.py` (maintenance, reservation, reclassify, health recalculate, `POST /servers/available`, refresh, `DELETE /servers/{id}`, `PUT` zone and conf-type), plus the switch-pair zone `PUT`/`DELETE` of ADR-0075 in `switch_zones.py`. **The audit trail is admin/auditor only** (ADR-0043):
  `events_router` carries `require_audit_access`, so a viewer gets 403 on `/events`,
  `/events/actors` and `/servers/{id}/events`; `AUDITOR` is read-only plus that. The SPA
  mirrors it with `useCanReadAudit()` (nav link, `AuditGate` on `/events`, the History tab).
  **Every authenticated login is on that trail** (ADR-0047): `LOGIN_SUCCEEDED` with the resolved
  role, `LOGIN_DENIED` for a valid AD account in no list (`NO_PERMISSION`) or on the blocked list
  (`BLOCKED`); a wrong password writes nothing, and the best-effort write never blocks the login.
  **`INVENTORY_BLOCKED_USERS`** (ADR-0072, `auth_service.blocked_usernames`, live file first) is checked
  after the bind and before every list; `get_current_actor` and `/auth/me` also refuse a blocked user's
  session or personal token, so blocking takes effect on the next request.
- **The session is a stateless, HMAC-signed cookie** (`app.domain.services.
  session`), the same scheme `app.domain.services.cursor` already uses for
  pagination cursors, with its own secret. Chosen over a Redis-backed
  session specifically because Redis here is cache-aside and non-
  persistent — a session store there would force-logout every operator on
  a Redis restart.
- **`AuthService`** (`app.application.services.auth_service`) orchestrates
  an LDAP bind (`app.infrastructure.ad.client.ldap_validate`, binding
  `DOMAIN\username` — the bind succeeding *is* the credential check) and,
  on success, checks the operator's four configured lists — admin users,
  admin groups, viewer users, viewer groups, in that priority — against
  the operator's own REST "AD API" for recursive group membership.
  Infrastructure failures (LDAP or the AD API down) always raise
  `ServiceUnavailableError` (503); they are never reported as a wrong
  password (401). Every call is bounded (ADR-0042): ldap3 gets
  `connect_timeout`/`receive_timeout` (without them its sync `recv()` blocks
  forever) and runs on `run_abandonable`; the AD API gets separate connect and
  read timeouts and one retry on a timeout, connection error or 502/503/504;
  the whole attempt has a deadline; recursive group membership is cached in
  Redis per group (`CachedGroupMembership`), never stale-on-error. The 503
  carries `dependency` and `reason`, logged by the exception handler.
- **The frontend shadows rather than hides.** A viewer sees the same
  maintenance button an admin does, disabled via `aria-disabled` (not the
  native `disabled` attribute, which would suppress the hover tooltip) with
  a tooltip explaining why; filtering by maintenance state is unaffected.
  `AppLayout` gates the whole SPA on `GET /auth/me`, the one call that
  tells it whether to show `LoginPage` at all.

## Persistence

- **MongoDB is the source of truth.** One `AsyncMongoClient` (PyMongo's
  native async driver — not Motor, which entered its deprecation window in
  May 2026) per process, created during FastAPI's `lifespan` with explicit
  pool and timeout settings, never per-request.
- **Redis is an ephemeral cache only**, cache-aside, with every read path
  falling back to MongoDB on any Redis error or timeout — a Redis outage
  degrades latency, never correctness or availability. `/health/ready`
  reflects this: MongoDB unreachable fails readiness (503); Redis
  unreachable is reported as `"degraded"` without failing it.

## Observability

- **Logging**: `structlog`, with stdlib logging (FastAPI/Uvicorn/PyMongo)
  routed through the same `ProcessorFormatter` pipeline so every log line —
  ours and the framework's — shares one JSON schema in production and one
  readable console format in development.
- **Metrics**: `prometheus-client`'s default registry, scraped at
  `/metrics`. `http_requests_total` and `http_request_duration_seconds`
  are recorded for every request; domain-specific counters (cache hit/miss,
  classification timeouts, etc.) are added alongside the engines that need
  them. The fleet-style gauges include the audit trail's size and oldest event
  (`audit_stats`, ADR-0029's 2026-10-07 update) and each collector run's
  unchanged-server count (ADR-0044).
- **Health**: `/health/live` (process liveness, no dependency checks) and
  `/health/ready` (MongoDB required, Redis reported but non-blocking) are
  deliberately unversioned — they're consumed by the container
  orchestrator, not API clients, and must not move if `/api/v1` ever
  becomes `/api/v2`.
- **The HTTP metrics' `path` label is the matched route template, never
  the raw URL.** `request.scope["route"]` is `None` on a 404, and the
  first version of the middleware fell back to the caller-supplied path —
  which let any unauthenticated caller mint unbounded label series
  (`GET /a1`, `/a2`, ...) on both the Counter and the Histogram. The
  unmatched case now gets the fixed sentinel `<unmatched>`, bounding
  cardinality to the routes this app declares, plus one.
- **External calls are timed and named in the log.** `dependency_call_duration_seconds
  {dependency,outcome}` (`ldap`, `ad_api`, `vendor_<manager>` for `/servers/available`'s live
  recheck) and `auth_logins_total{outcome}` exist because a fleet-wide p95 hides a few slow
  logins among thousands of probes (2026-10-06 incident). Log events to grep: `auth.login`
  (one per attempt: outcome, duration), `ldap.bind`/`ldap.bind_failed`, `ad_api.group_members`/
  `ad_api.attempt_failed`, `auth.group_cache`, `auth.role_resolved`, `auth.rejected`,
  `available.recheck`/`available.filled`/`available.candidate_rejected`.
- **Log scrubbing is recursive.** `logging.config._scrub` drops
  `_SENSITIVE_KEYS` (`password`, `token`, `authorization`, `secret`,
  `api_key`, `credential`) at any nesting depth, lists included. A
  top-level-only check catches `logger.info("x", password=...)` but not
  an exception's own `args`, a vendor API's error body, or a collector's
  per-host error list — exactly the shapes a credential arrives nested
  inside.

## Search, pagination, and caching (slice 1)

- **The inventory table is sorted and laid out in the browser** (2026-11-25): BMC is a sortable column (`bmc_host`, natural order,
  none last), a search that is an IPv4 address or the start of one sorts by it when the URL names no `sort`
  (`defaultSortField`), and the table is `table-fixed` with set column widths so a long name never resizes it; none of it
  reaches the API's `SORT_FIELDS`.
- **The inventory UI no longer uses any of this per interaction** (ADR-0033,
  2026-09-14): it loads the whole fleet as flat rows from
  `GET /servers/rows` — a Mongo projection through `ServerRow.from_doc`,
  never `Server.model_validate` (618 ms for 2,504 documents vs 27 ms) —
  cached as wire bytes under the same ADR-0028 invalidation, served with a
  weak ETag and `Cache-Control: no-cache`, and polled every 30 s (a 304
  when unchanged; `generated_at` is the newest `updated_at` or `last_seen_at`
  (ADR-0044), not the build time, precisely so the body is byte-stable between
  runs). Filter, sort, search
  (substring, `"exact"` or `/regex/`, ADR-0046), facet counts and paging then happen in the browser — including
  the left sidebar's MCE / hosted-cluster / UPI-cluster lists, which are
  read off the same rows, so a new cluster needs no configuration
  (ADR-0033, 2026-09-21 update). Everything
  below still holds for `GET /servers`, which API consumers and
  `/servers/available` use.

- **Search** never sends user input to MongoDB as raw regex. A query is
  lowercased, escaped, and matched as an anchored prefix against
  `search_tokens` (`{"$regex": "^" + re.escape(q)}`) — index-assisted via a
  multikey index, and structurally incapable of ReDoS or an unanchored
  collection scan, unlike unescaped or unanchored regex.
  `app.domain.services.search_tokens.build_search_tokens` builds that field
  at ingest time from name/serial/model/vendor/tags/MACs, ACI leaf names and looked-up MACs
  (MACs in both colon and bare-hex forms, so a PXE-script-style bare MAC and a colon-form MAC find
  the same server).

  Search also covers a server's fabric interconnect names (`connectivity.attachments[].fabric_name`), so `?search=fi-tlv-12`
  and the inventory box list that fabric's servers. UCS reports the domain's name, shared by FI-A and FI-B; Intersight reports
  none. `search_tokens` picks it up on a document's next ingest; `/servers/rows` has it at once (`fabrics`).

  Each value contributes **every suffix of itself that starts at a word
  boundary**, not its bare parts, so an anchored query still finds a
  fragment from the middle of a structured name: `cisco-m6` finds
  `ocp-cisco-m6-bat-yam-128c-1024gb-CIS0000010`. Matching from inside a
  word (`isco`) deliberately does not work — it would need an unanchored
  regex, measured at ~650ms per facet query on 52k servers against ~1-26ms
  for the anchored one. See
  `docs/adr/0025-search-tokens-are-word-boundary-suffixes.md`.

  `search_tokens` is written by `IngestService` (and rebuilt by the ACI job for a
  server whose `aci` it changed), so a token-shape change reaches other documents
  only on their next collection.
- **Pagination is keyset (cursor-based), never `skip`/`offset`.** The
  cursor is an opaque, HMAC-signed token
  (`app.domain.services.cursor`) binding the current filter/sort
  combination — changing a filter mid-pagination invalidates the old
  cursor with a clear error instead of silently returning wrong results.
  Verified end-to-end against 1,000 seeded servers: every server is
  returned exactly once across a full paginated walk, in any page size.

  **A nullable sort field needs more than `$gt`/`$lt`.** Mongo's range
  operators are type-bracketed — `{$gt: null}` matches nothing and
  `{$lt: "abc"}` skips every null — while the sort itself places nulls
  before every string ascending and after them descending. The two
  disagree, so a naive cursor strands rows silently: no error, just a
  short page. `_cursor_position_clause` carries the null-aware branches
  that make `cluster_name` and `mce_name` sortable
  (`docs/adr/0026-nullable-sort-fields.md`). Sortable fields today are
  `name`, `model`, `updated_at`, `last_seen_at`, `serial`,
  `openshift_state`, `cluster_name` and `mce_name`; each needs an entry in
  `SORT_FIELDS`, a matching `SORT_ACCESSORS` reader, and a compound index
  ending in `_id`.

  `FILTER_FIELDS` and `SORT_FIELDS` (`app.domain.services.search`) are
  explicit query-param-name → Mongo-path maps, deliberately not derived
  from the `Server` model's field names, so a domain rename cannot
  silently change or break the public query contract. Every sort target
  is a field that is always present with a safe default on every
  document (`name_normalized`/`serial_normalized`/`model_normalized` are
  `""`, never null — `app.domain.services.normalize`'s functions are
  total for that reason) — that is what keeps keyset pagination gap- and
  duplicate-free. `SORT_ACCESSORS` is how the repository reads the same
  value back off the last row of a page to build the next cursor, so the
  two must stay in lockstep; `last_seen_at` falls back to the Unix epoch
  when unset, because a cursor position must be a concrete, comparable
  value even though the model allows `None` there. The cursor payload
  tags each sort value as `str`, `datetime` or `null` so it round-trips
  with its type; a genuinely absent value is tagged rather than encoded
  as `""`, because the two sort to different places (ADR-0026).
  `openshift_state` sorts `AVAILABLE` / `INSTALLED` /
  `INSTALLED_TO_INVENTORY`, which is alphabetical and happens to read
  free-to-busy.
- **List responses are a lean projection** (`ServerSummary`), not the
  persistence model: no `hardware` subdocument, since at the platform's
  2.5k-today, 5k-ceiling estate (the API verified at 10k/50k), shipping full hardware detail on
  every row of a list response is pure waste. Full detail
  (`ServerDetail`) is fetched per-server on demand. Both are dedicated API
  schemas (`app/api/v1/schemas.py`), not `Server` returned as-is — this
  also keeps the MongoDB `_id` alias from ever leaking into a public
  response.
- **A retired index is dropped, not left to an operator.**
  `_create_indexes` reconciles on index *name*, so renaming one creates
  the new index beside the old rather than replacing it — which is how a
  `uniq_system_uuid` that had stopped being declared unique went on
  rejecting real servers. `indexes.RETIRED_INDEXES` names what this file
  no longer declares and `ensure_indexes` drops it on startup, logging
  `mongo.index_retired`. Renaming or removing an index means adding its
  old name there (ADR-0026).
- **Redis caching is cache-aside** with revision-keyed detail cache
  entries (`si:1:srv:{id}:r{revision}` — a write makes the old key
  unreachable without an explicit delete) and short-TTL list-page entries.
  Every `CacheClient` method catches Redis errors and returns a miss rather
  than raising, so a Redis outage degrades request latency, never
  correctness — verified with an integration test that points at an
  unreachable Redis and confirms `GET /servers` still serves correctly
  from MongoDB.
- **TTLs are per resource shape**, never one global default (the
  `INVENTORY_CACHE_DEFAULT_TTL_SECONDS` setting nothing read was deleted 2026-12-05):
  a server detail document is 60s (low churn, per document), a list page
  15s (any write to any server in the result set stales it, and it is
  cheap to recompute), and the whole-fleet `/servers/rows` body 15s for
  the same reason (facet counts, once a 60s aggregation, are computed in
  the browser since 2026-09-14). The site overview's `si:4:sites:stats` is 30s for the same
  reason: `site_breakdown` is a full collection scan with no index to
  help a grouping without a match stage, and six collectors change its
  numbers continuously, so there is no clean event to invalidate on.
  Thirty seconds keeps the landing page off the aggregation on every
  refresh while a maintenance toggle still shows on the next look. The
  `:4:` in that key is a schema version: a deploy that kept the old key
  would validate up to 30s of cached payloads against the new response
  model, and a new *required* field (`fleet` was one) fails validation
  outright rather than rendering as a zero — bump it on every shape
  change.
- **A cache hit is served as the stored bytes**, not decoded, validated
  and re-encoded. `CacheClient.get_raw` returns what `set()` stored,
  which is `response.model_dump(mode="json")` JSON-encoded — exactly the
  bytes FastAPI would produce again from a validated model. The skipped
  round trip measured 0.919 ms per cached list-page request and changed
  nothing on the wire (`docs/notes/2026-09-research-performance.md`
  §7.2, §6.1). `get_raw` is only for a body handed straight back; a value
  the caller inspects still goes through `get`. The detail endpoint's
  revision pointer is a bare int and is decoded normally — only the
  document behind it is worth the raw path.
- **Responses over 1 KB are gzipped when the client sends
  `Accept-Encoding: gzip`** (Starlette's `GZipMiddleware`, level 6). JSON
  with the same ~40 keys repeated per row compresses hard: a 200-row page
  measured 254 KB → 16 KB (15.8×) in 0.86 ms; a `ServerDetail` 9.1 KB →
  2.0 KB. Level 6 rather than the default 9 because 9 costs 1.57 ms for
  0.3 KB more; bodies ≥128 KiB are compressed in a worker thread, so the
  event loop is not held. It composes with the raw-bytes cache above —
  the cache stores plain JSON, the middleware compresses on the way out.
  Measured 2026-09-14 against 2,504 seeded servers.
- **Facet counts are computed in the browser, not by Mongo** (since
  2026-09-14). `GET /servers/facets` — one `$group` over a composite key
  of every filter dimension, cached 60 s, invalidated with the list pages
  — was deleted the same day the UI stopped calling it: `facetCounts` in
  `frontend/src/features/inventory/rows.ts` is one pass over the
  already-filtered rows (4.5 ms for 2,504) and gives the same numbers
  (verified option-by-option against the endpoint before its removal,
  ADR-0033). Keeping an unauthenticated route that lets anyone trigger a
  full-collection aggregation on demand had no remaining justification.
  Since the same day every option carries its count, `(0)` included, and
  sites are counted like every other dimension — the old endpoint left
  `site_id` out of its composite key for cardinality reasons that no
  longer apply.
- **`GET /sites` pivots one `$group` into a card per configured site**,
  seeding every site from `INVENTORY_SITES` first so the response shape
  never depends on what the database happens to hold — the UI renders a
  card per site without null-checking, and this endpoint is the *only*
  place the frontend learns which sites exist, so reconfiguring the
  catalog reaches the UI with no frontend change. The fleet-wide
  `FleetSummary` is folded from the same rows in the same pass, not
  summed from `items` client-side, so a second consumer gets the
  identical number. An enum value the API does not know lands in a
  catch-all bucket (`UNKNOWN` health, no vendor column, the `AVAILABLE`
  OpenShift slice) rather than being dropped, so slice totals always add
  up to the fleet.

## Classification engine (slice 2)

- **Resolution never relies on MongoDB's natural document order.**
  `app.domain.services.classification.classify` filters the ruleset to
  scope-matching, enabled rules, then sorts by
  `(priority DESC, specificity DESC, order ASC, id ASC)` — a total order
  computed in Python from data already fetched, so the result is
  byte-identical across processes, restarts, and however Mongo happens to
  have stored the documents. Verified by shuffling the same rule set 50
  times and asserting an identical winner every time.
- **Scope specificity is powers of two** (`site:4 + manager:2 + vendor:1`)
  so a more-specific scope strictly outranks a less-specific one
  regardless of how many dimensions are set — a site-scoped rule always
  beats a global rule at equal priority, never a coincidence of how many
  scope fields happen to be filled in. `id` is the final, always-available
  tiebreak: a uuid-based id gives a total order even when two rules are
  otherwise fully tied.
- **A rule matches one of five fields, and its priority lives in its
  source's band.** `CLASSIFIABLE_FIELDS` is the closed set `name`,
  `hostname`, `serial`, `model`, `site_id` — deliberately not an arbitrary
  dotted path into the document, which is what keeps a rule author from
  regexing over raw provider payloads or internal-only fields and keeps
  the UI's field picker finite. `classify` therefore takes a
  `ClassifiableServer` — a small struct of exactly those fields — rather
  than a `Server`, so the resolution algorithm's tests never construct a
  full document. `PRIORITY_BANDS` per `source` (`SITE_CUSTOM` 500-599,
  `MANAGER_CUSTOM` 400-499, `VENDOR_CUSTOM` 300-399, `GLOBAL_CUSTOM`
  200-299, `SYSTEM_DEFAULT` 100-199) are enforced at write time by the
  classification service, not by the model: the service layer owns
  cross-field business rules, so the check is not duplicated in every
  code path that constructs one.
- **Conflicts are recorded, never silently resolved by luck.** If two
  rules tied on precedence disagree about the outcome, the winner is still
  deterministic (lowest `id`), but the disagreement is persisted on the
  result (`conflicts[]`) rather than hidden — surfacing a rule authoring
  mistake instead of quietly picking one arbitrarily.
- **Regex only ever runs in Python**, never as a MongoDB `$regex`, via a
  `RegexEngine` port (`app.domain.services.regex_engine.RegexModuleEngine`)
  built on the third-party `regex` module's `timeout=` parameter — stdlib
  `re` has no way to bound match time at all. A pattern is rejected at
  *write* time if it can't clear a canary suite of pathological inputs
  within the timeout budget; a pattern that still times out during
  evaluation is skipped and counted, never allowed to stall an entire
  classification run. Empirically, `regex`'s backtracking resists classic
  ReDoS shapes far longer than stdlib `re` does (a `(a+)+$`-style pattern
  needs a ~1000+ character subject to blow up here, not ~40) — the canary
  inputs are sized accordingly; see `regex_engine.py`'s docstring.
- **Preview never sends the draft pattern to Mongo either.** It narrows
  candidates by the parts of `scope` Mongo *can* index (vendor, site_id),
  then evaluates the pattern in Python against the capped candidate set —
  same engine, same safety guarantee as the real classifier.
- **The four system defaults are broad, overlapping, order-dependent
  catch-alls** (`classification_rule_repository.default_system_rules`),
  not mutually exclusive by construction. They used to be four narrower,
  mutually exclusive, site-anchored shapes; on 2026-09-08, at the
  operator's request, they became plain prefix/substring matches with no
  site validation (`^ocp4-hypershift` and `^ocp-` for `HOSTED_CLUSTER`,
  an `mce` substring for `MCE`), and on 2026-09-10, also at the
  operator's request, UPI's pattern went from `^ocp4` to an unconditional
  `.*`. From that day classification is genuinely *order*-dependent, not
  just pattern-dependent: all four share a priority, so `order` (0/1/2/3)
  — the tie-break `classify()`'s `_sort_key` applies after priority and
  specificity — is the only thing keeping a hosted-cluster or MCE name
  from being swallowed by UPI, whose own pattern would claim it too.
  **2026-11-26 (operator's call):** MCE's pattern is `-(mce|seed)-` (an MCE hub's nodes and seed hosts,
  dashes required) and its rule moved to order 1, ahead of the `^ocp-` hosted-cluster rule (now 2), so
  `ocp-mce-...` is MCE; `^ocp4-hypershift` stays 0. Bootstrap re-syncs the stored rules on the next start.
  Reordering them is a behaviour change. All four are `system=True`
  (enabled-only edits) because they encode a fleet-wide naming
  convention, not a per-vendor preference; a vendor-scoped rule is what
  an operator adds on top at a higher priority band (`PRIORITY_BANDS`).
  `default_system_rules` mints fresh ids on every call and the collection
  has a unique `name` index, so it is seeded exactly once —
  `bootstrap.ensure_default_classification_rules` seeds by name, and a
  second raw insert fails loudly with `DuplicateKeyError` rather than
  double-inserting.

## Health policy engine (slice 3)

- **Five severities, not six: `INFO` was retired on 2026-09-13.**
  `HealthSeverity` is `UNKNOWN`/`HEALTHY`/`WARNING`/`MAJOR`/`CRITICAL`.
  `INFO` sat between HEALTHY and WARNING as a second positive verdict, and
  none of the 15 shipped policies (8 CRITICAL, 5 WARNING, 2 MAJOR) ever
  produced it; with policies read-only there was no other way to reach it,
  so it cost a filter option, a badge style and a tier in
  `GET /servers/available`'s ranking for nothing. Narrowing a persisted
  enum is a migration (ADR-0026): `Health` carries a `mode="before"`
  validator that decodes a stored `INFO` as `HEALTHY` on every severity
  field, and `tests/integration/test_server_repository.py` writes the old
  shape and reads it back. Do not remove that validator while any
  pre-2026-09-13 document can exist.
- **A category exists only if `evaluate.CATEGORIES` lists it.** The rollup
  iterates that tuple and nothing else; a policy whose `category` is not
  in it fires, records evidence, and is then dropped before the
  per-category and overall severities are computed. `gpu` was missing
  until 2026-09-13 — "GPU failed" (CRITICAL) fired and the server still
  read HEALTHY overall. The tuple is `memory`, `storage`, `network`,
  `connectivity`, `power`, `gpu`, `bmc`: `bmc` was added 2026-10-01
  (ADR-0037, one CRITICAL policy, `bmc.unreachable`) and `cpu` removed the
  same day, since no policy ever used it. Adding a category means `CATEGORIES`, a field on
  `domain.models.health.Health`, `pipeline.health_from_state`, and the
  frontend's `HealthSummary` + overview badges, together.
- **A policy's scope names a set of collectors, not one** (ADR-0030).
  `PolicyScope.manager_types` lists the `ManagerType` values a policy
  applies to; empty means every server. The two fabric-path defaults are
  scoped to `[UCS_CENTRAL, INTERSIGHT]` — servers a fabric interconnect
  owns — and every other default is general. `Server.source_provider` is
  what the engine compares against, so a manager-scoped policy really
  does match now; before ADR-0030 every evaluation passed `None` and such
  a policy matched nothing. The read-only page groups policies by scope
  ("General" first) and sorts each group CRITICAL → MAJOR → WARNING.
- **The override problem** — a site policy must be able to *replace* a
  global default, not just add another alert beside it, while unrelated
  policies keep firing independently — is solved by `policy_key` families
  (`app.domain.models.health_policy`, `app.domain.services.health.
  evaluate.resolve_families`). Policies sharing a `policy_key` compete for
  exactly one winner (highest specificity, then priority); different keys
  are fully independent and all evaluate. A disabled, high-precedence
  family member is how a scope switches a default off entirely — the
  family contributes nothing rather than falling through to the next
  member. Verified live: creating a `GLOBAL_CUSTOM` policy with the same
  `policy_key` as a `SYSTEM_DEFAULT` WARNING policy but a lower severity
  and a higher priority flipped a real seeded server's health from
  WARNING to that severity with zero code change (the test used `INFO`,
  a severity since retired — see below) — the platform spec's own
  "changing a threshold must flip the evaluation" requirement, proven
  against live data, not just a unit test.
- **The metric registry is code, not data**
  (`app.domain.services.health.metrics.MetricRegistry`) specifically so an
  operator/metric-type mismatch (`GT` against a list, `IN` with a
  non-list) is rejected when a policy is *saved*, never discovered
  mid-evaluation across the fleet. Extensible per module — a future vendor
  package registers its own metrics at import time; `register()` raises
  loudly on a name collision rather than silently shadowing.
- **Conditions are a closed declarative grammar**
  (`app.domain.services.health.conditions.Condition`) — `all_of`/`any_of`/
  `not`/leaf nodes only, depth- and size-capped, validated against the
  registry before evaluation. No `eval`, no `exec`, no stored code of any
  kind.
- **A value the collector could not read is never a verdict**
  (`docs/adr/0027-unknown-is-not-a-reading.md`). Every fact counts only
  definite readings: `power.failed_psu_count` counts `DOWN` and not
  `UNKNOWN`, `storage.failed_drive_count` counts `CRITICAL`, and so on.
  Network was the one place the comparison ran the other way — good
  readings against a denominator of *every* interface — which marked
  nearly every Cisco server CRITICAL for "no link up" once Cisco
  collectors started reporting vNICs, because UCS reports link state
  `UNKNOWN` on ~99.75% of them. Both link policies now use
  `network.links_known_count` as the denominator;
  `network.interface_count` keeps its literal meaning and rides along as
  evidence. The engine itself stays two-valued — the ADR says what would
  make three-valued evaluation worth it. UCS reading `UNKNOWN` there was
  the ceiling at the time, not a permanent one: since 2026-09-14 a UCS
  vNIC's link state comes from `operability` instead, a real signal
  `oper_state` never carried (ADR-0027's update, docs/cisco-collectors.md)
  — Intersight's vNICs still read `UNKNOWN`, unchanged.
- **A category nothing was read for is `UNKNOWN` and judges nothing**
  (ADR-0027, 2026-09-21). `extract_facts` emits `<category>.has_data`;
  `evaluate_health` skips every policy in a category where it is false, so
  a `-10tb` server whose storage was never read is no longer CRITICAL, and
  a server with only its BMC read is `UNKNOWN` overall (every category
  `UNKNOWN`) rather than HEALTHY. One category read is enough for a
  verdict — `UNKNOWN` ranks lowest and never drags a server down, with one
  exception: a server whose every listed NIC link state is `UNKNOWN` is
  `UNKNOWN` overall unless another category is worse (`network.all_unknown`;
  OneView is exempt because an all-`UNKNOWN` OneView server is one whose links
  were never read, e.g. iLO 4; ADR-0027, 2026-10-21 and 2026-11-26).
  Every listed drive health `UNKNOWN` (`storage.all_unknown`) only turns the
  **storage** row `UNKNOWN`; the server stays as healthy as its other
  categories say (ADR-0027, 2026-10-29).
- **`MAJOR` sits between `WARNING` and `CRITICAL`** (added 2026-09-06):
  redundancy is gone but the server is still serving, so the *next*
  failure takes it down — worth waking someone for in a way a degraded
  data disk is not, and not the same as being down already. Exactly two
  things are MAJOR: one network link up, and one bad OS disk.
  `HEALTH_SEVERITY_RANK` keeps the ranks explicit even though
  declaration order already agrees, because `HealthSeverity` is a
  `StrEnum` and a future alphabetical reorder would silently swap
  CRITICAL and MAJOR everywhere a worst-of is aggregated.
- **The facts vocabulary** (`app.domain.services.health.facts.
  extract_facts`) is the one place that reaches into the nested `Server`
  shape; everything downstream works on its flat dict. What each fact
  counts, and the live-data bug behind each choice:
  - `<category>.has_data` (`memory`, `storage`, `network`,
    `connectivity`, `power`, `gpu`, `bmc`; 2026-09-21) is whether anything was
    read for that category at all — memory bytes or DIMMs, drives
    or bytes, interfaces, fabric paths, PSUs, GPUs, a probed BMC. It is not a policy
    metric: `evaluate_health` reads it directly and skips every policy in a
    category where it is false, which is what keeps a `-10tb` server whose
    storage was never read from reading CRITICAL (ADR-0027's update).
  - `storage.failed_drive_count` counts `CRITICAL`, not `"FAILED"`: every
    collector normalizes a dead drive onto `HealthSeverity` at the
    provider boundary, so a policy counting `"FAILED"` counted nothing
    outside fake data. `storage.warning_drive_count` counts `WARNING`
    separately — predictive-failure lands there, which is why it is its
    own fact rather than a widening of the failed one.
  - `power.failed_psu_count` counts `DOWN`, not `"OK"`-negated: no
    collector populated `psus` before 2026-09-01, so the original
    `health != "OK"` comparison had never met real data. `Psu.health` is
    `normalize_oper_state`'s `UP`/`DOWN`/`DISABLED`/`UNKNOWN`; `"OK"` is
    never emitted, so the old check would have counted every healthy PSU
    as failed the moment a real run arrived.
  - `gpu.failed_count` counts **both** `CRITICAL` and `DOWN`
    (`facts._FAILED`), because GPU health arrives in two vocabularies:
    Redfish maps `Status.Health` onto `HealthSeverity`, while UCS
    Manager, UCS Central and Intersight all map `OperState` onto
    `UP`/`DOWN`. Normalizing the providers to agree would be cleaner but
    rewrites what is already stored on every collected server — and this
    file has twice been where a vocabulary mismatch became a check that
    counted nothing. `gpu.uncorrectable_error_count` is summed across
    the server's GPUs (one policy on the total is what an operator wants;
    per-card detail stays on the document), and only *uncorrectable* ECC
    counts — a correctable error is the mechanism working as designed.
  - **OS disks are the smallest capacity present** (`facts.
    _os_disk_capacities`): a boot mirror beside larger data drives. A
    server whose drives are all one size gets **no** OS disks rather than
    all of them — calling twenty-four identical NVMe drives "OS disks"
    would make one degraded data drive MAJOR on every storage node — and
    is covered by the data-disk checks instead. Drives reporting no
    capacity are never sorted. "Bad" (`facts._NOT_GOOD`) is degraded
    *or* failed, counted together, because on a two-disk mirror the
    distinction does not change what an operator does; `memory.
    degraded_dimm_count` uses the same set for the same reason.
  - **A storage build is read from the server's name**
    (`server.name_has_10tb`, `server.name_has_5tb`, case-insensitive): no
    field on the document says "this is a 10TB box", the same reason a
    site is parsed from the name. Each token is its own boolean fact
    because the condition grammar has no regex operator — "the name says
    10TB" has to already be a boolean by the time a policy sees it.
    **Matched as a whole `-`-delimited segment** (`facts._has_name_token`),
    not a substring — a real 35TB-class server false-positived as "5TB"
    until 2026-09-17, because `"5tb" in name` is also true of `"35tb"`.
    Unlike `parse_site_code`'s deliberate substring-within-a-token
    matching, nothing here asked for that; it was simply unguarded.
    **`storage.name_capacity_bytes`/`capacity_deviation_bytes`**
    (`facts._name_capacity_bytes`, 2026-09-17) is the separate, general
    version of the same idea — parses *any* `-<N>tb` segment into a
    number, for `storage.name_capacity_mismatch` below, rather than one
    boolean per hardcoded capacity.
  - Network counts links **up**, not links down: a server with unused
    NICs has DOWN links and is perfectly healthy, so "any link down" is a
    useless signal; "nothing is up" is the one that means something, and
    it needs `links_known_count` beside it (ADR-0027).
- **The system-default policies** (`app.domain.services.health.
  health_policy_defaults`, twenty-three as of 2026-11-22) are built, never
  persisted, by that module; `bootstrap` seeds and re-syncs them.
  Everything except the fabric, RAID and profile policies (each scoped to the collectors that read its fact) is vendor-neutral by
  construction — each reads a fact off the normalized `Server`, never a
  vendor payload. What each one is, and why it is the severity it is:

  | `policy_key` | Fires when | Severity |
  |---|---|---|
  | `connectivity.fabric_paths_down_warning` / `_critical` | exactly 1 / 2+ fabric paths down | WARNING / CRITICAL |
  | `power.psu_failed_major` | exactly 1 of 2+ fitted PSUs `DOWN` | MAJOR |
  | `power.psu_failed_critical` | 2+ PSUs `DOWN`, or a single-PSU server's only one is | CRITICAL |
  | `storage.os_disk_bad_major` | exactly 1 OS disk bad | MAJOR |
  | `storage.os_disk_bad_major_multiple` | 2+ OS disks bad, **none actually failed** (predictive/WARNING only) | MAJOR |
  | `storage.os_disk_bad_critical` | 2+ OS disks bad, **at least one actually failed** (CRITICAL) | CRITICAL |
  | `storage.data_disk_bad_large_warning` | 10TB-named node, exactly 1 data disk bad | WARNING |
  | `storage.data_disk_bad_large_major_multiple` | 10TB-named node, 2+ data disks bad, **none actually failed** | MAJOR |
  | `storage.data_disk_bad_large_critical` | 10TB-named node, 2+ data disks bad, **at least one actually failed** | CRITICAL |
  | `storage.data_disk_bad_warning` | any other node, 1+ data disks bad | WARNING |
  | `storage.name_capacity_mismatch` | `-<N>tb`-named node whose storage was read, total more than 1.5 TB off `N` TB either way; category `name` since 2026-11-05 (the key keeps its `storage.` prefix so alerts and dashboards keep matching) | CRITICAL |
  | `name.site_conflict` | the BMC IP prefix and the server's name name different sites (ADR-0057) | CRITICAL |
  | `memory.degraded_dimm` | a DIMM reports WARNING or CRITICAL | WARNING |
  | `network.all_links_down` | readable links ≥ 1, none up | CRITICAL |
  | `network.not_trunk` | **Dell only**: a `HOSTED_CLUSTER` server with a `NIC.*` port whose ACI mode is known `access` (ADR-0073) | CRITICAL |
  | `network.idrac_link_down` | **Dell only**: an `iDRAC.Embedded*` port is `link_down` in the ACI data (ADR-0073) | CRITICAL |
  | `network.aci_fewer_than_two_nics_up` | **Dell only**: fewer than two non-iDRAC NICs are not `link_down` in the ACI data (ADR-0073) | CRITICAL |
  | `network.single_link_up` | **the six physical manager types (not `KUBEVIRT`: a one-NIC VM is normal, ADR-0058)**: exactly one link up, however many were readable | CRITICAL |
  | `gpu.failed` | a GPU reports CRITICAL or DOWN | CRITICAL |
  | `gpu.uncorrectable_errors` | any uncorrectable ECC error | WARNING |
  | `profile.deployment_failed` | **OPENMANAGE**: the OME profile's last deployment run is Failed (`LastRunStatus` 2070); Completed (2060) is healthy and every other status is `UNKNOWN`, never a verdict (ADR-0066) | CRITICAL |
  | `raid.os_mirror_missing` | **OPENMANAGE, REDFISH_STANDALONE, UCS_CENTRAL and UCS_MANAGER**: the collector's RAID verdict is `ABSENT` (authoritative vendor tree read, no mirror); `UNKNOWN` (DGX, old BMCs) never fires (ADR-0048) | CRITICAL |
  | `raid.volume_degraded` | **UCS_CENTRAL, UCS_MANAGER**: a virtual drive reads WARNING (`degraded`, `partially-degraded`, `cache-degraded`, `rebuilding`); the verdict stays `PRESENT` (ADR-0068) | MAJOR |
  | `raid.drive_missing` | **UCS_CENTRAL, UCS_MANAGER**: a disk UCS lists as `missing` beside a non-optimal virtual drive (the mirror lost a leg); a disk still present but degraded stays under `raid.volume_degraded` (ADR-0068, 2026-11-25) | CRITICAL |
  | `raid.volume_failed` | **UCS_CENTRAL, UCS_MANAGER**: a virtual drive is `offline` (ADR-0068) | CRITICAL |

  - **Two uplinks are a platform requirement, not a preference
    (2026-09-26, operator's call).** Hosts join the fabric over an 802.3ad
    `bond0` and the switch ports are configured for it, so a server that
    cannot present two bonded uplinks cannot run — `network.single_link_up`
    therefore fires on *any* physical server with exactly one link up, including one
    that only has a single port (a KubeVirt VM is out of its scope, ADR-0058). Its condition previously required
    `links_known_count >= 2`, which made a single-port machine the one shape
    that passed by having too few NICs to fail. `EQ 1` rather than `< 2`
    keeps it disjoint from `network.all_links_down`, which owns the zero
    case; a server with one link up beside unreadable ones is CRITICAL too,
    because the second uplink has to be *observed*, not assumed.
  - **`network.has_data` requires a readable link state, not just an
    interface (2026-09-26).** OneView's portMap carries no link state (it
    reads link state from `/networkAdapters` since 2026-11-26) and
    most Intersight vNICs report none, so those servers arrive with
    interfaces present and every state `UNKNOWN`. That counted as data, so
    both network policies ran, neither could fire (each needs a readable
    link) and the category returned **HEALTHY from zero readings** — the
    exact thing ADR-0027 exists to prevent, and enough on its own to make
    `overall` HEALTHY, since `UNKNOWN` ranks below it and cannot raise the
    rollup. Such a server now reads `network: UNKNOWN`. Note what this did
    **not** do at the time: `UNKNOWN` could not lower `overall`, so a
    `?health=HEALTHY` draw could still return one of these servers (changed
    2026-10-21: every NIC `UNKNOWN`, other than OneView's, now makes
    `overall` `UNKNOWN`, ADR-0027). Keeping
    unbondable hardware out of an install pool is a job for an eligibility
    filter on `/servers/available`, not for the health rollup.
  - The two fabric policies use **different** `policy_key`s with mutually
    exclusive conditions (`EQ 1` / `GTE 2`): a shared key would make them
    compete for one winner (ADR-0005), and they are meant to coexist.
    They are scoped to `[UCS_CENTRAL, INTERSIGHT]` (ADR-0030) — only a
    fabric interconnect has fabric paths.
  - **`power.psu_failed_major`/`_critical` replaced a single always-
    CRITICAL `power.failed_psu`, 2026-09-17** — operator's own call,
    matching the OS-disk MAJOR/CRITICAL tier: a redundant PSU pair losing
    one supply is exactly what redundancy is *for* (MAJOR, not a page-
    someone event), while two or more down — or a single-PSU server's
    only one — leaves nothing redundant (CRITICAL). The single-PSU case
    is deliberate: without it, a non-redundant server's only supply
    failing would read as merely MAJOR, understating a real outage.
  - **There is deliberately no blanket "any failed drive is CRITICAL"
    default** — removed 2026-09-06 (`feat!`) when the OS/data split
    landed. Keeping both would make a failed OS disk fire MAJOR *and*
    CRITICAL at once; the worst-of rollup takes CRITICAL and the MAJOR
    tier would be unreachable for the exact case it was added for.
    `storage.failed_drive_count`/`warning_drive_count` stay registered so
    an operator can rebuild the old rule. Seeding never deletes, so a
    database seeded before that date keeps its "Failed drive present"
    policy until someone disables it.
  - One bad OS disk is MAJOR (the mirror is running unprotected; the next
    failure takes the server down). Data disks split by what the server
    is *for*, which only its name records: on a large-storage node a bad
    data disk escalates at two; elsewhere the local disks are incidental
    and one bad disk is a warning.
  - **Two-or-more bad disks split MAJOR/CRITICAL by whether one has
    actually failed, not just by count (2026-09-22, operator's request)**
    — the same tiering `power.psu_failed_major`/`_critical` already uses.
    `WARNING` on a drive means predictive failure (SMART/PFA), not a dead
    disk; two disks both merely predicting failure is still MAJOR
    (`storage.os_disk_bad_major_multiple` /
    `storage.data_disk_bad_large_major_multiple`), reading
    `storage.os_failed_disk_count`/`data_failed_disk_count` (CRITICAL-only
    counts, alongside the existing WARNING-or-CRITICAL `_bad_disk_count`).
    The moment even one of them is an actual CRITICAL failure, the
    `_critical` policy takes over. A single bad disk is unaffected either
    way — it was already MAJOR regardless of which severity it reported.
  - **`storage.name_capacity_mismatch` replaced two hardcoded, one-sided
    rules with one symmetric one, 2026-09-17** — a real 35TB-class server
    false-positived the old `name_5tb_oversized` rule, because that
    policy read `server.name_has_5tb` (a whole-segment match check, fixed
    the same day) rather than what the name actually promised. The new
    rule parses any `-<N>tb` segment into `storage.name_capacity_bytes`
    (decimal, `N * 10**12`) and fires when `storage.total_bytes` is more
    than 1.5 TB off that in *either* direction — one rule for 5TB, 10TB,
    20TB or any future capacity class, not two hand-picked ones with
    different one-sided thresholds (6 TB ceiling for 5TB, 8 TB floor for
    10TB). **Seeding never deletes**: a database seeded before this
    change keeps the old `storage.large_storage_undersized`/
    `name_5tb_oversized` policies (and the old, narrower thresholds) until
    an operator disables them — same as the failed-drive-default removal
    below.
  - A degraded DIMM is WARNING, not MAJOR: a scheduled swap, not lost
    redundancy — the server keeps running on the memory it has, and ECC
    is doing its job until it cannot. Only providers that read per-DIMM
    health populate the count (Redfish-sourced ones, as of 2026-09-06);
    the rest leave it at zero and the policy never fires.
  - `network.single_link_up` is `EQ 1`, not `LTE 1`: zero links up is
    `all_links_down`'s case, and a server must not report both.
  - **`network.single_link_up` moved from MAJOR to CRITICAL, 2026-09-23**
    (`docs/adr/0027`'s dated update) — operator's call: NICs are deployed
    bonded, so one link up means the bond itself is down, the same as
    every link being down, not merely degraded redundancy. No vendor
    exception among the physical collectors (a KubeVirt VM is out of scope, ADR-0058): a Cisco server with one real uplink beside real (not
    `UNKNOWN`) failures reads CRITICAL too, same as Dell/HPE/standalone.
  - GPU ECC is WARNING at the *first* uncorrectable error, not a
    threshold: memory the card could not repair is a documented
    predictor of a failing accelerator, not routine noise. Only Redfish
    reports the counts.
- **Message templates are rendered by explicit substitution**, never
  `str.format(**evidence)` — `str.format`'s field syntax reaches attribute
  and index access (`{obj.__class__}`, `{obj[0]}`) even on a template that
  was already validated to reject them, so *validating* the template isn't
  the enforcement, *never calling `.format()` on it at all* is
  (`app.domain.services.health.template`).
- **Preview answers "would this actually fire", not "does the condition
  match in isolation"** — a low-precedence draft can still be shadowed by
  an existing family member for a given server, so `HealthPolicyService.
  preview` splices the draft into the full active policy set and re-runs
  real resolution per candidate. Documented as materially more expensive
  than the classification preview (no Mongo-native condition compilation
  exists yet), bounded by the same scope-filtered, capped candidate scan.
- **Source/scope coherence is a write-time rule, not a model invariant.**
  `HealthPolicyService._SCOPE_REQUIREMENTS` maps each custom source to
  the one scope field it must set (`SITE_CUSTOM` -> `site_id`,
  `MANAGER_CUSTOM` -> `manager_types`, `VENDOR_CUSTOM` -> `vendor`;
  `GLOBAL_CUSTOM` must set none), mirroring the classification rules'
  own coherence check. It lives in the service rather than
  `domain.models.health_policy` because the model's validators enforce
  only structural invariants (priority band, mode validity).
  `validate_policy_write` runs it alongside condition and template
  validation, and `bootstrap` runs all of it on every shipped default
  before seeding. One wrinkle: the domain raises a single
  `ConditionValidationError` for every condition problem, so the service
  pattern-matches its message to pick between `UNKNOWN_METRIC`,
  `METRIC_OPERATOR_MISMATCH` and the generic `CONDITION_INVALID` — the
  only signal available without changing that fixed contract.

## Fleet gauges: the answer to "did the collector stop"

`app.observability.fleet_gauges` (ADR-0029). A CronJob pod is never
scraped, so no collector can report its own absence; the API does it
instead, from MongoDB, on each `/metrics` scrape throttled to once per
30s. One `$facet` aggregation
(`MongoServerRepository.fleet_snapshot`) yields per-collector totals,
stale counts (`last_seen_at` older than `INVENTORY_STALE_AFTER_SECONDS`,
or absent), unreachable counts and the newest `last_seen_at`; per-cluster
held counts and the newest `openshift.last_reported_at`; the health mix;
and the maintenance count. Timestamps are exported as Unix seconds
(`*_timestamp_seconds`), so `time() - metric` is age. A failed query
leaves the gauges at their last values and increments
`server_scan_fleet_snapshot_failures_total`. The Helm chart ships a
`ServiceMonitor` and a `PrometheusRule` for them, both opt-in.

Each collector run's own record (`Manager.last_run`) is exported as `collector_last_run_*{source_provider,manager}`.
`manager` is the manager id, so the KubeVirt collectors of different clusters (`mgr_kubevirt_<cluster>`, ADR-0060)
are separate series, and `ServerScanCollectorRunStale` fires for one that stopped while another still runs.

`openshift.last_reported_at` is only ever set on a *matched* hostname and only
when the membership changes (an unchanged one is not rewritten), so a job that
runs correctly but matches nobody or finds nothing new never advances it —
invisible to `cluster_last_reported_timestamp_seconds`, which is therefore not
a liveness signal. ADR-0029's
2026-09-24 update closes that: `tools.collect_openshift._record_run`
writes a `MembershipRun` into a new `membership_runs` collection on every
real run, read via a third source (`MembershipRunSource`, alongside
`FleetSnapshotSource` and `ManagerSource`) and exported as
`server_scan_membership_last_run_*`, present whatever the match rate was.
`server_scan_servers_pruned_24h{source_provider}` (ADR-0037) counts the
`SERVER_PRUNED` audit events of the last 24 h, and the Grafana dashboard
has total-servers and pruned-servers panels over it.

### Pruning servers a manager stopped listing (`tools/prune_servers.py`)

Nothing deleted a server a manager stopped listing; it only aged into the
Stale chip. `tools.prune_servers` (ADR-0037) deletes servers whose
`listed_at` is older than `INVENTORY_PRUNE_AFTER_SECONDS` (24 h). It is
**dry-run by default**; `--apply` or `INVENTORY_PRUNE_ENABLED=true`
deletes. Guards: every enabled manager of that `source_provider` must have
a clean, recent `last_run` (`INVENTORY_PRUNE_MAX_RUN_AGE_SECONDS`, 6 h),
and a collector whose pass would delete more than
`INVENTORY_PRUNE_MAX_FRACTION` (0.2) of its servers is skipped outright
(`tools.prune_servers.prune`), not trimmed to that share. Each deletion writes an `EventType.SERVER_PRUNED`
audit event (actor `SYSTEM`); list them with
`GET /api/v1/events?event_type=SERVER_PRUNED`. Documents written before
`listed_at` existed are stamped on the first applied run, never deleted by
it. The chart runs it as the `collectors.prune` CronJob, off and report-only by
default (`enabled`, `apply`); it can also be run by hand.

## Ingestion wires both engines together (slice 2 + 3 integration)

**A server that fails never aborts the run** (ADR-0062). `ingest()` guards `_ingest_one` per server, and every
provider guards the *mapping* of one server before it yields: the failure is logged (`<vendor>.server_failed`),
recorded in `collection_errors` and counted, and the server is written as a `reachable=False` stub with
`unreachable_reason=COLLECTION_ERROR` and `unreachable_detail` (the cause in words). The stub carries the server's
serial so ingest updates the same document, keeps every stored value, refreshes `listed_at` (pruning is unaffected)
and does not advance `last_seen_at`; the next good read clears the cause. The run exits 3, or 1 when at least 5 and
over 20 % of the fleet failed (`is_systemic_failure`, `app.domain.ports.provider`). A failed bulk step, the vendor
listing call and a rejected login still fail the run: they have no per-server unit.

`app.application.services.ingest.IngestService` classifies and
health-evaluates a server in the *same* upsert that ingests it (a revision-checked write for an existing server, ADR-0044) — not a
second write — when `classification_service`/`health_service` are
supplied (both optional, defaulting to `None`, so ingestion still works
before either engine exists and tests of the pipeline in isolation don't
need to construct them). `POST /servers/{id}/reclassify` and
`POST /servers/{id}/health/recalculate` re-run the same two engines
on demand, for "I edited a rule/policy, show me the effect on this server
now" without waiting for the next ingest cycle. `app.application.services.
bootstrap` seeds the platform spec's own acceptance-scenario rules and
policies (four `InstallationType` system defaults — `^ocp4-hypershift`
and `^ocp-` prefixes for `HOSTED_CLUSTER`, `-(mce|seed)-` for `MCE` (between the two since 2026-11-26),
and an unconditional `.*` catch-all for `UPI` (2026-09-10 — used to be
`^ocp4`), checked hypershift, MCE, `^ocp-`, UPI — Dell vendor overrides, the Cisco
one-path-down/two-paths-down fabric policies)
idempotently at startup, by name: a missing default is seeded and a drifted one
(pattern, order, ...) is rewritten in place, keeping only the admin-owned `enabled`
flag, so it survives every restart rather than being silently re-armed (this said
"seed only if missing" until 2026-11-26, already wrong since the re-sync landed). See "Classification
engine" above for why the patterns are broad, overlapping catch-alls
rather than mutually exclusive by construction, and why that makes
`order` load-bearing.

Verified against a live 1,000-server seeded dataset (regenerated
2026-09-08 against the current four-rule set, superseding an earlier
three-rule count from the same fixture): 349 classified `HOSTED_CLUSTER`,
101 `MCE`, 435 `UPI`, 115 `UNCLASSIFIED` (all via the correct rule); the
exact Cisco fabric acceptance scenario (one path down → WARNING, two
paths down → CRITICAL) reproduced on real seeded servers, not just
fixtures.

Ingest also does two things on every server that are easy to miss because
neither belongs to a collector:

- **It records what could not be read.** For each field a provider
  reported `None` for, `_carry_forward` keeps the stored value *and*
  appends that field's dotted API path to `Server.unread_fields`
  (`hardware.gpus`, `hardware.storage.drives`, `hardware.power.psus`,
  `identity.nic_macs`, …), returned by `GET /api/v1/servers/{id}`. The
  list is recomputed from scratch on every ingest and never merged — a
  path whose value is no longer `None` would otherwise stay flagged
  forever. It exists because carrying forward is not enough on a *first*
  ingest: `Hardware` has no "unknown" state, so an iLO-4 server that
  reported nothing stored `0` drives and rendered as a real, confident
  zero. "Never successfully read" is deliberately not expressible here.
- **It fills in GPU VRAM from the catalog.** No management plane this
  platform collects from reports a GPU's memory size — confirmed against
  both Cisco SDKs, Cisco's own metrics API, Redfish and OneView — so
  `GpuCatalog.enrich` supplies it from a built-in table of 30 NVIDIA and
  AMD datacenter cards, matched on a Cisco PID *or* a vendor model
  string. A value a provider actually read is never overridden; a card
  the table does not answer for keeps `memory_bytes: None` rather than a
  guess. `INVENTORY_GPU_MODELS` overrides the table per identifier; see
  `docs/adr/0021-built-in-gpu-catalog-with-model-matching.md`.

Separately, four hardware models — `StorageDrive`, `Psu`, `Gpu`,
`MemoryModule` — carry a `health_detail: str | None` alongside `health`,
added 2026-09-07. Every provider reduces its own vendor-specific
health/state vocabulary down to the platform's fixed `HEALTHY`/
`WARNING`/`CRITICAL`/`UNKNOWN` (or `UP`/`DOWN`/`DISABLED`/`UNKNOWN` for a
PSU) — deliberately, since that fixed vocabulary is what lets one health
policy count `CRITICAL` drives identically across five vendors' spellings
of "bad". But once reduced, two drives that are both `CRITICAL` can no
longer be told apart — `self-test-failed` and `unconfigured-bad` looked
identical, the exact ambiguity that came up diagnosing UCS/Intersight's
own vocabulary gaps the same day. `health_detail` carries the raw state
through, verbatim, purely for human diagnosis: `app.domain.services.
health` never reads it, only `health` itself. Wired into every provider
that populates `health` today; `MemoryModule.health_detail` exists for
when a collector eventually reports per-DIMM detail — none does yet,
`Memory.modules` is hardcoded empty in `IngestService`.

Smaller ingest facts, moved here from `ingest.py`'s comments 2026-09-13:

- **The ruleset and policy set are loaded once per run**, not per server
  (`ClassificationService.load_ruleset`, `HealthPolicyService.
  load_policies`, then `classify_with_ruleset`/`evaluate_with_policies`
  per server). Both are answers that cannot change mid-run, and
  re-reading them was ~2 uncached collection reads per server — ~20,000
  on a 10,000-server run — for nothing (P1 of
  `docs/notes/2026-09-audit.md`). `ClassificationService.load_ruleset`
  is also the one place `enabled_only=True` lives, so the filter cannot
  be forgotten at a call site.
- **There is no fallback vendor.** Every server arrives through a
  vendor-specific collector, so an unrecognized `ProviderServer.vendor`
  is a provider bug to surface — not something to file under "unknown"
  and pollute every per-vendor count with. `ingest()`'s per-server
  handler logs the string, counts it in `IngestSummary.errors` and moves
  on.
- **A write conflict is retried, not fatal** (ADR-0044). An existing
  server is written with `upsert_with_revision_check`, so a maintenance,
  reservation, membership or prune write that lands between ingest's read
  and its write is never overwritten. A `DuplicateKeyError` (a concurrent
  insert on `uniq_vendor_serial`; `system_uuid` has been non-unique since
  2026-09-09, ADR-0026), `RevisionConflictError` or `NotFoundError` makes
  `_ingest_one` re-read and rebuild, up to 3 attempts (`ingest.write_conflict`
  logged per retry); the last attempt re-raises and counts in
  `IngestSummary.errors`.
- **An unchanged server is not rewritten** (ADR-0044). `_stable_view` drops the per-run
  stamps (`revision`, `updated_at`, `last_seen_at`, `listed_at`, `health.evaluated_at`,
  `classification.classified_at`/`classification_version`, `connectivity.attachments[].last_seen`);
  if the rest is equal, `touch_seen` refreshes only the "last confirmed" stamps, conditional
  on the revision, and `revision`/`updated_at` stay put (they now mean "content last
  changed"). Anything not on that list that differs forces the full write.
  `IngestSummary.unchanged` and the `ingest.completed` log say how many were skipped.
- **Only two transitions are audited**: a server seen for the first time,
  and an engine verdict that actually changed — the same selectivity
  `POST /servers/{id}/reclassify` and `.../health/recalculate` apply.
  Every run touches `last_seen_at` on every server, so a generic
  "updated" event would be pure noise. Automated emissions use
  `SYSTEM_INGEST_ACTOR`, a fixed `actor.id` of `ingestion` rather than
  one minted per call, so "everything the pipeline has ever done" is a
  single `actor.id`-filtered query.
- **`last_seen_at` means "the server's own endpoint answered."** A
  `reachable=False` run keeps the stored value rather than bumping it,
  or a dead server would look freshly seen; `unreachable_since` is set
  on the first miss and held across repeated ones, and `unreachable_reason`
  is set and cleared with it. `listed_at` is the separate "a manager still
  lists it" clock that pruning reads (ADR-0037); a OneView server whose iLO
  probe failed still advances `last_seen_at`, since OneView read it.
- **A serial-less record is matched by BMC host.** Correlation is
  `(vendor, serial_normalized)`, but a `REDFISH_STANDALONE` stub for a host
  that failed has no serial, so `IngestService._find_by_bmc_host` finds the
  existing document by `(source_provider, BMC host)` and updates it in
  place (ADR-0037 decision 5); a never-answered host gets one document,
  given its serial when it first succeeds.
- **The carry-forward set is explicit**: `maintenance`, `reservation`, `openshift`
  and `aci` (ADR-0073) are carried verbatim (this module never writes any of them);
  `classification` and `health` are carried and then overwritten only
  when the matching engine service was supplied; a first-seen server
  takes each model's zero value. **Tracked debt (`# ponytail:` in
  `_build_server`)**: `connectivity.attachments` is the one collected sub-resource *not* in that set,
  and cannot be while `ProviderServer.attachments` is `tuple[...] = ()` — with no `None` state,
  "could not read" is indistinguishable from "read, none present", so carrying it forward would pin a
  genuinely emptied list forever. Every other sub-resource is three-state and goes through
  `_carry_forward`. **`network.interfaces` (2026-11-05)** has the same two-state `nics`, so it is
  carried forward (and listed as `network.interfaces` in `unread_fields`) only when the provider read
  neither NICs nor `nic_macs`: an unreachable server keeps its last NICs. An unreachable server also
  keeps its last BMC MAC (`network.bmc.mac`). The Network tab marks both "unconfirmed".
  **Link state alone (2026-11-26)**: a NIC whose link this run could not read is sent with
  `ProviderNic.link_state_read=False` (OneView's `/networkAdapters`, per port); it keeps its stored state by
  MAC (by name only when it has no MAC), is stored with `link_state_kept: true`, and
  `network.interfaces.link_state` is listed unread; the Network tab marks such a state "unconfirmed" and
  `/servers/available` serves it as `UNKNOWN` (ADR-0022, 2026-11-26). Upgrade path
  for the rest: `nics: tuple[ProviderNic, ...] | None = None`, the same for `attachments`.

## What's implemented vs. planned

**Slice 0**: configuration, error model, logging, request context,
Mongo/Redis lifecycle, health probes, metrics, the container image, and
the local dev stack.

**Slice 1**: the `Server`/`Site`/`Manager` domain model and value objects
(MAC normalization across colon/dash/Cisco-dotted/bare-hex forms; BMC
address parsing for the `idrac-virtualmedia://`/`redfish-virtualmedia://`/
`ipmi://` forms vendors actually report), the provider/repository port
contracts, MongoDB repositories and indexes, Redis caching, a deterministic
seeded fake-data generator feeding a real `IngestService` pipeline (not a
shortcut that writes documents directly), and the `GET /api/v1/servers` +
`GET /api/v1/servers/{id}` API with search/filter/sort/cursor pagination —
plus the matching frontend inventory table and server detail page,
including a Connectivity tab that renders a variable number of fabric
groups rather than assuming exactly two.

**Slices 2 and 3**: the classification engine and rules API, and the
health policy engine and policies API (see above), wired into ingestion
and exposed via reclassify/recalculate endpoints.

**Slice 4**: maintenance and an append-only audit trail (age-based retention: ADR-0045).

- `PUT`/`DELETE /api/v1/servers/{id}/maintenance` enable/disable a
  server's maintenance window (`app.application.services.
  maintenance_service.MaintenanceService`) — deliberately touching only
  `Server.maintenance`, never `classification`/`health`, so a server can
  be simultaneously HOSTED_CLUSTER, CRITICAL, and in maintenance without
  the three concepts interfering.
- **A switch pair's zone (ADR-0075) is its own small collection, not a server field**: `switch_pair_zones`, one document
  per pair keyed by the two lowercased, sorted names, read by `GET /switch-pairs/zone?switch=a&switch=b` and written by an
  admin `PUT`/`DELETE` on the same path (audit events with `server_id` null). No server's zone is derived from it.
- A zone or conf type write (ADR-0074) follows the same shape: a revision-checked upsert in
  `PlacementService`, an audit event, and the same detail and list cache invalidation.
- **A maintenance write clears the cached list pages, facet counts and the `/servers/rows` body**
  (`_invalidate_list_cache`, ADR-0028), as do a reservation, the `/servers/available` recheck and
  `POST /servers/{id}/refresh`: the operator-initiated writes. A collector run's ingest keeps paying the TTL. Without this the "Maintenance only" filter
  served a page computed before the write, so a server taken back out of
  maintenance kept appearing in a list whose whole meaning is that it is
  in maintenance.
- **Switched from the inventory list, and only from there**
  (2026-09-12): each row carries a switch
  (`features/inventory/MaintenanceToggle`) backed by a row-agnostic
  mutation — the server id is a mutation *variable*, since a hook cannot
  be called per row. Entering maintenance asks for a reason in a small
  card; leaving is one click. `OverviewTab` shows state and reason
  read-only — its own start/end controls were removed the same day at
  the operator's request, so there is one place this is done from and
  one flow to audit. It is the only cell in the table whose click does
  not open the server, so it stops propagation itself rather than
  relying on the row handler's anchor check.
- `audit_events` is append-only from every request path: `record()` is the
  only write the API and UI can reach. The two documented exceptions are
  `rename_legacy_event_types` (startup) and `purge_before`, the weekly
  age-based retention of ADR-0045 (`tools/prune_events.py`, the
  `collectors.auditRetention` CronJob, 180 days, report-only until
  `reportOnly: false`, one `AUDIT_PURGED` event per purge); a unit test
  keeps the purge out of `app/api`, `app/application` and `app/domain`.
  `AuditService.record()`
  is the one place every mutation (maintenance changes, and real
  classification/health transitions from `reclassify`/`recalculate`/
  ingestion/the ACI job) goes through. Classification-rule and health-policy CRUD are
  no longer in that list — both are read-only now, see Slice 5 below.
- Ingestion emits `SERVER_CREATED` for genuinely new servers and
  `CLASSIFICATION_CHANGED`/`HEALTH_CHANGED` only on a real
  transition (a `CLASSIFICATION_CHANGED` event's `data` is `{from, to,
  matched_rule, matched_field, matched_pattern}` — the rule's name, not its
  id, read from `Classification.matched_rule_name`; events written before
  2026-10 carry `matched_rule_id` instead, which the UI hides; `name_from`/`name_to` are added when the
  server was renamed in the same ingest) (a `HEALTH_CHANGED` event's `data` is `{from, to,
  from_reasons, to_reasons}` (renamed from `HEALTH_STATUS_CHANGED`: readers decode the old
  name, `GET /events?event_type=` matches either, and startup rewrites stored rows once), each a list of `{policy_key, policy_name,
  category, severity, message}`, worst first, capped at 10, no evidence.
  `to_reasons` is the new evaluation; `from_reasons` is the previous one,
  read from `Health.reasons` (the last evaluation's compact reasons, stored
  on the server only while something fires; absent on older documents), or
  for a legacy document rebuilt from `Health.active_policy_keys` and the
  policy list with `message` null. Built by `pipeline.health_change_data`;
  events written before this carry `reasons`/`resolved` instead) — never a generic "updated" event, since ingestion touches
  `last_seen_at` on every server on every run and a naive audit-on-every-
  write would be pure noise with no signal. `OPENSHIFT_STATE_CHANGED`
  follows the same rule: the membership jobs run every 5 minutes over
  the whole fleet, so an event per observation would be noise measured
  in millions, and the only interesting moment is the transition.
  `EventType` is a closed, append-only registry — values are added at
  the end and never renumbered or removed, since stored events reference
  them by string and old events must stay readable (`HEALTH_POLICY_DELETED`
  survives for that reason even though policy CRUD is gone; it was added
  for symmetry with `CLASSIFICATION_RULE_DELETED`, a deletion being a
  distinct, irreversible event from a disable). `AuditEvent.server_id` is
  nullable because rule/policy events are about no one server; the
  affected id lives in `data` instead, so the field is never overloaded
  to mean two things depending on `event_type`.
- `GET /api/v1/events` filters (AND-combined): `server_id`, `event_type`,
  `actor_id` (exact `actor.id`), `since` (inclusive) / `until` (exclusive)
  compared as stored ISO strings (ADR-0006; naive = UTC), and `server_name`,
  a case-insensitive substring matched against current servers'
  `name_normalized` (first 5000 ids) OR the name snapshotted on the event, so
  pruned servers still match. `server_name` also matches the serial and the BMC host (`identity.serial_normalized`, `network.bmc.host`, the event's
  `server_serial` / `server_bmc` snapshot, or legacy `data.serial` / `data.bmc`). Existing indexes serve all of them (the time
  window rides `created_at_id`); no index was added. Every item carries
  `server_name`: the `AuditEvent.server_name` snapshot every
  `AuditService.record(server_name=...)` caller writes, else (legacy events)
  one batched lookup per page against the servers collection, else null; the
  same goes for `server_serial` and `server_bmc`, which `record(server=...)`
  snapshots (so a `SERVER_PRUNED` event still shows them).
  `GET /api/v1/events/actors` lists distinct `actor.id`s (type/display from
  the latest event, `event_count`, busiest first, at most 200; a full
  `created_at`-ordered scan, fine at audit-log volumes). Actors: LDAP
  sessions `USER` with `id` = username and no `display` (the AD lookups read
  no display name); static tokens `TOKEN` `api-token-admin`/`api-token-viewer`;
  jobs `SYSTEM` `ingestion`, `prune`, `openshift:<reporter>`; auth-off dev is
  `USER` `dev`. The fleet row's `maintenance` flag also carries `created_by`.
- `GET /api/v1/events` and `GET /api/v1/servers/{id}/events` use a
  simpler, unsigned keyset cursor than `servers`' HMAC-signed one — the
  sort order here never varies (`created_at DESC, _id DESC`), and a
  forged/stale cursor on a read-only log has no consequence worse than
  seeing the wrong page. Finding and fixing the cursor was itself the
  most instructive bug this slice produced: every repository in this
  codebase stores `datetime` fields as ISO 8601 *strings* (`model_dump(...,
  mode="json")`), and the first cursor implementation compared a parsed
  Python `datetime` against that stored string in a MongoDB `$lt` query —
  a cross-BSON-type comparison that silently returns wrong results rather
  than raising. See `docs/adr/0006-audit-event-cursor-string-dates.md`.
- `Server.profile_template` — the reusable deployment/configuration
  template a server's profile was provisioned from: UCS Manager's Service
  Profile Template, Intersight's Server Profile Template, HPE OneView's
  Server Profile Template, or a Dell OME Deployment Template. Vendor-
  neutral (`name` + opaque `external_id`), landed alongside slice 4
  because it touches the same `ProviderServer` → `Server` ingestion path.
  Returned by the API from the start; **shown on the server detail
  Overview tab as of 2026-09-08**, labeled in each collector's own
  vendor terminology (`OverviewTab.tsx`'s `PROFILE_TEMPLATE_LABELS`) and
  omitted entirely for `REDFISH_STANDALONE`, which has no template
  concept to show. The same pass added carry-forward for both fields —
  they used to be the one optional pair in the whole ingest pipeline a
  provider's transient read failure could silently blank.

1084 backend tests (unit/integration/api) and the full frontend
lint/typecheck/test/build pipeline pass.

**Slice 5**, as originally built: the classification-rule and
health-policy admin UIs — a form per rule/policy, a debounced live
preview against the backend's preview endpoints, a `ConditionBuilder`
visual builder over the health-policy condition grammar, and a
`ShadowPanel` surfacing which sibling policies a draft would shadow
(ADR-0005). **That entire subsystem was subsequently removed.** Rules and
policies are seeded, code-defined, and ship with every deployment so that
every installation classifies and scores identically — nothing about them
is meant to be end-user-editable, which the write endpoints and their
editors existed to do. `classification_rules.py`/`health_policies.py`
expose only `GET` routes today; `frontend/src/features/rules/RulesPage.tsx`
is the one page, read-only, replacing both editors and their preview
panels. See CLAUDE.md's "Current status" section for the commits
(`f9ab059`, `27b20a8`) and `docs/notes/2026-09-audit-deploy-ci-docs.md`
§4 for how this section came to describe a subsystem that no longer
exists — the corrections there are the reason this paragraph reads the
way it does now rather than the original ~40-line writeup.

**Slice 6**: the 10k/50k performance pass — verifying, against real-scale
data rather than test fixtures, that the API holds far beyond the real
estate (2.5k today, 5k at most; those figures were corrected down on
2026-09-14, and the 10k/50k datasets are the headroom, not the target). See
`docs/adr/0007-scale-verification-and-request-coalescing.md` for the full
writeup; summary:

- `tools/seed_inventory.py` scales linearly (~5.5ms/server through the
  full classify+health-evaluate ingest pipeline) — seeded 50,000 servers
  in the dev database in under 5 minutes.
- `tools/verify_indexes.py` runs `.explain()` for every query shape
  `GET /api/v1/servers` (plus classification/health resolution and
  audit-event reads) can issue, against however many documents are
  currently seeded, and fails if a shape with a supporting index falls
  back to an unexpected `COLLSCAN`. Run against the 50k dataset, it found
  two real index gaps that small-fixture `.explain()` tests could not
  have caught: `last_seen_at`'s index was missing its `_id` tiebreak
  (broke keyset-sortable unfiltered `sort=last_seen_at`), and
  `maintenance.enabled` — a filter whitelisted in `FILTER_FIELDS` — had no
  compound index at all, contradicting `indexes.py`'s own stated design
  rule. Both fixed by adding the missing compound indexes
  (`last_seen_at_id`, `maintenance_enabled_name_id`).
- `tools/loadtest.py` measures real p50/p95/p99 latency under concurrent
  load. It surfaced a cache-stampede tail-latency problem — many
  concurrent identical `GET /api/v1/servers` requests each independently
  missing the 15-second list-page cache and each re-running the same
  expensive query, p99 up to ~4 seconds for a moderately common search
  term. Fixed with `app.infrastructure.singleflight.coalesce`, an
  in-process request-coalescing primitive: concurrent callers for the
  same cache key share one in-flight computation instead of each issuing
  their own. Re-measured p99 for the same scenario: ~156ms.
- A related but distinct tail-latency case — a search term matching zero
  or very few documents forces a full-collection scan since `list_page`'s
  early-stop `limit` never triggers — was found, quantified (~700-800ms
  p99 at 50k), and deliberately left open rather than risk-fixed under
  this slice's time budget; the real fix trades this problem for a
  different one (a blocking in-memory sort that scales with match count)
  whose net direction needs real search-term distribution data this
  platform doesn't have yet. See the ADR's "related, deliberately
  undecided finding" section.
- All of `GET /api/v1/servers`'s filter/sort/search combinations that do
  have a supporting index confirmed IXSCAN (not COLLSCAN) at true 50k
  scale after the fixes above; the unfiltered/`with_count=true` COLLSCANs
  that remain are expected and bounded (a `limit`-capped preview scan, or
  a count the frontend never actually requests).

**Slice 7**: Playwright E2E coverage of the critical admin flows, plus a
real gap it surfaced. See
`docs/adr/0008-e2e-tests-and-maintenance-ui.md` for the full writeup;
summary:

- Maintenance had a fully-built, audited backend (slice 4) but no
  frontend control — `OverviewTab` only ever displayed it read-only,
  since maintenance fell into the gap between slice 1 (inventory) and
  slice 5 (classification/health editors), neither of which owned it.
  Writing an E2E test for "the maintenance flow" is what surfaced there
  was no flow to test. Fixed: `app/api/servers.ts` gained
  `enableMaintenance`/`disableMaintenance`, `app/features/servers/
  hooks.ts` gained the matching mutations, and `OverviewTab` gained an
  inline start/end-maintenance control. (That control has since moved
  to the inventory list — see slice 4 above; the detail page is
  read-only for maintenance again, by request rather than by omission.)
- `frontend/e2e/` (Playwright) covers inventory search/detail/tabs,
  classification-rule create+preview+disable+delete, health-policy
  create+shadow-panel+delete, and maintenance enable/disable — run three
  times back to back with zero leftover test data (`test.afterEach`
  cleanup via direct API calls, keyed by a per-run unique name).
- A real, confirmed Chromium behavior broke the obvious `getByLabel`
  selector approach: a `<label>Text<select>…option…</select></label>`
  field's computed accessible name (and `textContent`) concatenates the
  label text with every option's text, so `getByLabel("Vendor")`
  intermittently matched the *Source* field instead (its option list
  contains `"VENDOR_CUSTOM"`). Fixed with `labeledField()`, an XPath
  `text()`-axis helper that matches only a label's own direct text node.
  Documented as an ADR, not just a code comment, since it will recur the
  moment a new form field is added and a future test reaches for
  `getByLabel` again.
- New `e2e` CI job: real backend + MongoDB + Redis + a small (300-server)
  seeded dataset + the frontend dev server, running the full suite
  headless with `--with-deps` Chromium.

**First real collector**: Cisco UCS Manager — the first vendor
integration that isn't `FakeProvider`. See
`docs/adr/0009-ucs-manager-collector.md` for the full writeup; summary:

- `app.infrastructure.providers.ucs_manager` implements the same
  `ServerInventoryProvider` seam `FakeProvider` already does, over
  Cisco's official `ucsmsdk` Python SDK (synchronous — wrapped in
  `asyncio.to_thread` throughout, since no async UCS SDK exists).
  Identity, hardware summary, service-profile/template resolution, NIC
  MACs, fabric attachments, and CIMC/BMC address are all wired up. CPU
  model string and per-drive storage detail started as explicit v1 scope
  cuts (see the ADR) but were built and, as of the 2026-09-07 live
  UCS Central run below, confirmed populated on real hardware — no
  longer a gap.
- A connection-resolution seam, `app.domain.ports.credentials.
  CredentialResolver`, and its one implementation,
  `EnvConnectionResolver` — one endpoint plus login per `ManagerType`,
  read from settings (`INVENTORY_UCS_CENTRAL_IP`/`_USERNAME`/`_PASSWORD`,
  and the same shape for OneView, OME and Intersight; KubeVirt's endpoint is a
  full URL, `INVENTORY_KUBEVIRT_URL`). That
  is the whole of a collector's connection config: no `Manager` document
  to create first, no credentials volume to mount. Resolution is keyed on
  the manager *type*, not a per-manager reference, because this platform
  runs one endpoint per vendor — UCS Manager's multi-domain story is the
  UCS Central collector enumerating its domains at collection time, which
  is also why `UCS_MANAGER` carries a login but no endpoint
  (`INVENTORY_UCS_MANAGER_USERNAME`/`_PASSWORD` only; see
  `docs/adr/0014`'s 2026-08-17 update).
  A half-configured vendor raises `ManagerNotConfiguredError` naming the
  missing variables rather than attempting a login that fails as "bad
  credentials", and `ManagerConnection.__repr__` redacts the password so
  it cannot leak through a traceback.
- `tools/run_collector.py --manager-type UCS_CENTRAL` — the CLI a
  Kubernetes `CronJob` invokes: resolves that type's connection, runs it
  through the same `IngestService` pipeline the fake-data seed script
  uses (classify, health-evaluate, audit, upsert — one write per server),
  and writes back a `Manager` document as a projection of the config so
  the API can resolve `Server.manager_id`. `--dry-run` prints what the
  provider reports and writes nothing; `--debug-xml` dumps every XML
  request/response.
- The `server-scan-collectors` chart's `collectors.*` values (ADR-0060) render into a single `Secret`,
  injected with `envFrom` so passwords are not readable in the pod spec;
  `collectors.existingSecret` defers to a Secret owned by Vault or
  External Secrets instead. The collector shares the API's own container
  image (`Containerfile` also copies `tools/`) rather than building a
  second one. The parallel plain-OpenShift manifest set was removed —
  it duplicated the chart with nothing checking the two agreed, and had
  already drifted; `helm template` covers that case on demand.
- **Validated end to end against a live Cisco UCS Platform Emulator**
  (UCSPE 4.2(2aS9)) — see ADR-0009's validation sections for what that
  proved, disproved and could not settle. Several defects were only
  visible against real hardware: a queried MO class that does not exist
  and aborted every run, a BMC filter that matched nothing, a whole
  class of adapter interface never collected (leaving most servers with
  no MACs or fabric attachments), fabric path counts that were always
  zero because UCS state strings were passed through unmapped, and
  servers named after their chassis slot rather than their service
  profile — which silently defeated both site parsing and
  classification.
- **Validated again, 2026-09-07, against the user's own real, air-gapped
  UCS Central domain** (`tools/run_collector.py --manager-type
  UCS_CENTRAL --dry-run`, plus a UI check of one server and an SSH `free`
  on its OpenShift node) — this closed every scope cut and open question
  the UCSPE run above could not settle on its own. `total_memory`'s MB
  assumption is now SETTLED correct: UCS's own UI reported the identical
  raw total the collector used, and the node's lower `free` reading is
  ordinary BIOS/kernel-reserved memory, not a units bug. `cpu_model` and
  per-drive storage detail are confirmed populated on real hardware, not
  just present in the mapping code. Fabric interconnect
  `fabric_model`/`fabric_serial` were already populated (previously
  undocumented), and `fabric_name` — the domain's own `topSystem.name`
  cluster name, since UCS Manager has no per-FI hostname of its own — was
  built and wired into every fabric attachment the same day, confirmed
  live; `fabric_id` still has no source and stays `None`. Sampling 18,117
  disks and 15,459 physical adapter interfaces found and fixed two real
  vocabulary gaps — `_DISK_HEALTH_MAP` was missing `offline` and
  `self-test-failed`, `_OPER_STATE_MAP` was missing five
  `AdaptorExtEthIf` values — while confirming `NA`/`unknown` (disk) and
  `indeterminate` (interface) are deliberately left unmapped: Cisco's own
  terms for "doesn't apply", "no verdict" and "cannot be determined", not
  gaps in the map. See ADR-0009's three 2026-09-07 update sections for
  the full write-up.
- Every `ManagerType` now has a collector except `UCS_MANAGER`, which
  deliberately has no entry point of its own (it is reached through
  `UCS_CENTRAL`); `tools.run_collector` says so in as many words rather
  than claiming a missing feature. Intersight reuses the same three
  settings with different meanings: it signs requests with an API key, so
  `username` is the API Key ID and `password` the secret key.
- **How `tools/run_collector.py` is put together** (the module carries
  one-line pointers here rather than the reasoning). **Since 2026-09-13
  the construction half lives in `app.infrastructure.providers.factory`**
  — `PROVIDER_FACTORIES`, the six `_<vendor>_provider` factories,
  `ENDPOINTLESS_TYPES`/`UNFILTERED_TYPES`/`NAME_PATTERN_FIELD`,
  `resolve_name_pattern`, `manager_for`, `build_provider` and
  `build_provider_for_manager_type` — because `/servers/available`
  (ADR-0032) needs the same resolution and `app` must never import
  `tools`: `tools/` is not an installed package, so the import worked in
  the container and CI only through uvicorn's default `--app-dir .` and
  broke the README's `--app-dir backend` command. `run_collector` imports
  from the factory and re-exports the old private names
  (`_build_provider`, `_ENDPOINTLESS_TYPES`, `_DEBUG_HTTP_VAR`) so its
  tests still monkeypatch them. What the CLI keeps is the run itself:
  argument parsing, `_NameFilteredProvider`, the dry-run printer,
  `_run_one_manager`, exit codes and `_record_run`.
  - `PROVIDER_FACTORIES` is the single source of truth for which
    collectors exist — one factory per `ManagerType`, each taking the
    same keyword set (`manager`, `credentials`, `timeout_seconds`,
    `settings`, `name_pattern`). It is public and read across the
    language boundary by `tests/unit/test_frontend_manager_types.py`,
    because the alternative — each consumer restating the list by hand —
    is what let the Dell and HPE collectors ship unfilterable in the UI
    while the guard written to catch exactly that drifted along with them
    and stayed green. `UCS_MANAGER` is deliberately absent (above); the
    `UcsManagerProvider` engine still runs once per domain under
    `UCS_CENTRAL`, so `_build_provider` raises a usage error naming that
    rather than "not implemented".
  - `_ENDPOINTLESS_TYPES` (`REDFISH_STANDALONE`) is the set resolved as a
    login only, with no `_IP` variable: its addresses come from the
    inventory file, and the `Manager` projection carries that file's path
    as its `endpoint` — the most informative answer to "where did these
    servers come from". `EnvConnectionResolver.resolve` would otherwise
    exit 2 naming a variable that cannot be set.
  - `_UNFILTERED_TYPES` (`REDFISH_STANDALONE`) is the set the *global*
    `INVENTORY_COLLECTOR_NAME_PATTERN` skips; a per-type override still
    applies. `_NAME_PATTERN_FIELD` maps each type to its own `Settings`
    override field, explicit rather than derived from the enum member
    name for the same reason `..credentials.env`'s maps are.
    `resolve_name_pattern` is the one place global, override and
    exemption are reconciled: override (even an empty one) wins, then
    the exemption, then the global. Every reader goes through it and the
    result is threaded into each factory, because three collectors prune
    on the pattern *before* the wrapper sees anything — OME skips BMCs,
    UCS Central skips domains, OneView skips its per-server
    `/powerSupplies`, `/processors` and `/networkAdapters` calls — and a factory reading
    `Settings` for itself could prune on the global while the wrapper
    filtered on the override, silently collecting the intersection.
  - `_NameFilteredProvider` is the authoritative filter, applied as a
    wrapper around every collector rather than as a guard inside
    `IngestService`: *which servers to collect* is a collection concern,
    not the pipeline's — `tools/seed_inventory.py` shares the pipeline
    and its fake servers have no manager to be filtered out of — and
    `--dry-run` bypasses `IngestService` on purpose, so a filter there
    would print servers a real run would never write. Two details are
    load-bearing: `collection_errors` delegates to the wrapped provider
    (the wrapper never records errors itself, so the inherited list would
    always read back empty), and the inner `collect()` is held in
    `contextlib.aclosing` so a consumer stopping early (`--dry-run
    --limit`) tears the inner provider down — cancels its host/domain
    tasks, logs out of its sessions — now rather than at asyncgen
    finalization. It logs `collector.name_filter_applied` even when both
    counts are zero: "0 kept, 0 skipped" is the signature of a wrong
    endpoint, "0 kept, 900 skipped" of a wrong pattern, and an otherwise
    successful empty run looks identical without it.
  - The `Manager` document is a projection of configuration
    (`manager_for`), never its source: a deterministic id
    (`mgr_<type>`) so re-runs update one document and every server keeps
    a stable `manager_id`. It is written by passing `managers=[manager]`
    to `IngestService.ingest` — omitting that argument is the bug
    ADR-0016 recorded, where every collected server pointed at a document
    that was never created. No explicit `provider.health_check()` is made
    before `ingest()`, which already calls it as its first step: a UCS
    login is ~4 sequential round trips (auth plus the SDK's
    is-this-UCSM/version/domain-name probes), and a second call would
    double that per manager and burn a second session against UCS
    Manager's per-user session cap for nothing.
  - **Exit codes** are the CronJob's only signal: `0` complete, `1` the
    manager failed outright (logged, `FAILED (see logs)`) or
    `is_systemic_failure(server_failures, servers_seen)` (at least 5 and over
    20 % of the servers seen, ADR-0062; decided before the PARTIAL rule), `2` not
    configured (`ManagerNotConfiguredError`, printed with the variable
    names to set), `3` PARTIAL — some servers written, but not the whole
    fleet. Configuration is pre-flighted before any connection so a
    half-configured deployment gets exit 2 with the variable names rather
    than a per-BMC 401 that reads like a fleet of bad passwords; that
    includes `UCS_CENTRAL`'s second login (`INVENTORY_UCS_MANAGER_*`),
    checked beside the endpoint resolution because the factory raises
    the same error later, by which point the dry-run/ingest paths have
    turned it into a generic exit 1. PARTIAL is decided by
    `_is_benign_collection_error`: a plain unreachable host or a rejected
    login (`UNREACHABLE_MARKER`/`AUTH_REJECTED_MARKER`, since 2026-09-10)
    is printed but exits 0. Since 2026-10-01 (ADR-0037) every failed host
    on `REDFISH_STANDALONE` and `OPENMANAGE` also becomes a stub document
    with an `unreachable_reason`, but TLS, budget and protocol failures are
    still recorded and make the run PARTIAL.
    ADR-0016's dated updates have the reasoning. `--dry-run` never opens a MongoDB connection: it talks
    only to the vendor manager, and connecting unconditionally used to
    let an unreachable Mongo fail a dry run that was never going to touch
    it. The run is timed around `_run_one_manager` rather than inside it
    (that function swallows a failed run into `None`), with the duration
    computed in `finally` so a run that dies partway still reports how
    long it took; `collector.run_complete` carries `seconds` as a raw
    float for dashboards and `took` formatted for eyes. `manager_type`
    is bound as a structlog contextvar for the whole run so lines deep
    inside `IngestService` — `ingest.completed` has no field of its own
    for it — still say which collector produced them.

### The provider contract (`app.domain.ports.provider`)

`ServerInventoryProvider` (an ABC — ADR-0023 says why, and why
`_list_servers` must be a plain `def` returning an `AsyncGenerator`) and
`ProviderServer` are the seam every collector implements and produces;
`IngestService` is the one caller. `ProviderServer` is deliberately
flatter than `Server`: the raw-ish shape a collector naturally produces,
already vendor-normalized (MACs, BMC addresses) but not yet correlated,
classified or health-evaluated — nothing downstream re-parses a vendor
format. The field-level rules a new collector has to honour:

- **`None` means "could not read this run"; an empty tuple or zero means
  "read, and there are none".** `IngestService` carries the stored value
  forward for a `None` and overwrites for a real value, and records the
  path in `Server.unread_fields`. Without the distinction a provider
  whose sub-resource query failed (a Redfish `Storage` collection
  returning 404) reported zeros that overwrote good data — which
  silently cleared the seeded failed-drive policy, because zero drives
  means zero failed drives (ADR-0016). This applies to every optional
  field: `nic_macs`, the CPU/memory/storage scalars, `storage_drives`,
  `gpus`, `psus`, `memory_modules`.
- **`reachable=False`** means the provider could not reach this server's
  BMC this run, or listed it but could not process its record
  (`COLLECTION_ERROR`, with `unreachable_detail`, ADR-0062), with an `unreachable_reason` (`Server.reachable`,
  `unreachable_since`, `unreachable_reason`). The provider need not know
  the identity: a `REDFISH_STANDALONE` stub has `serial=None` and is
  matched by BMC host at ingest. Every optional field is `None` on such a
  record, so nothing is blanked.
- **There is no `site_id`.** A provider does not get to declare a
  server's site; it is derived from the name at ingest
  (`parse_site_code`), because a misconfigured manager would otherwise
  mislabel every server it collects with nothing downstream able to
  tell.
- **`nic_macs` is the minimum; `nics` is the richer view.** The flat MAC
  tuple is what identity correlation keys on and every provider must
  supply; `nics` (one `ProviderNic` per interface: name, MAC, speed,
  link state, location) populates `NetworkInfo.interfaces` when a
  provider has it and is empty when it reports only MACs. A
  `ProviderNic` is a NIC on the server as an OS sees it; a
  `ProviderAttachment` is a link to a fabric the server hangs off. Both
  keep `link_state`/`oper_state` as plain strings in `LinkState`'s
  closed set — the provider boundary stays free of domain enums, and
  ingest maps them. `ProviderNic.location` is the BMC's own placement
  identifier (an iDRAC FQDD, `NIC.Integrated.1-1-1`), which a
  vendor-specific collector may rewrite into readable form (Dell renders
  `controller/port/partition`, `1/1/1`); `None` when the BMC reports
  nothing to place the NIC by.
- **`ProviderAttachment.interface_kind`** is `"PHYSICAL"` for a cabled
  uplink (Cisco's `adaptorExtEthIf`) or `"VNIC"` for an OS-facing virtual
  NIC carved out of one (`adaptorHostEthIf`). Both report the same
  `fabric`, so only the physical ones are fabric *paths*
  (`compute_connectivity_facts`); counting both would report a 2-up
  server as having six fabric paths and, when a port drops, six down,
  which the fabric-path policies would read as a far worse outage than
  happened. It defaults to `"PHYSICAL"` so a provider that does not
  distinguish (the fake generator) needs no change.
- **`profile_dn`** is the service/deployment profile's own identity —
  UCS Manager's DN, which doubles as its org path
  (`org-root/org-five/ls-worker-01`) and is the site fallback. Distinct
  from `profile_template_name`/`_external_id`, which name the reusable
  template the profile was created from (UCS Manager's Service Profile
  Template via `srcTemplName`, Intersight's `server.ProfileTemplate` via
  `SrcTemplate`, OneView's via `serverProfileTemplateUri`, an OME
  Deployment Template via `TemplateId`). `external_id` is kept opaque —
  a template name, a MoID, a URI — the same "store what the vendor gave
  us" rule as `Identity.external_ids`; which platform it came from is
  already recoverable through `Server.manager_id`. `profile_dn` is not
  persisted past the dry-run print (`docs/cisco-collectors.md`).
- **`gpus`, `psus`, `memory_modules`** are tuples of dicts whose keys
  mirror `hardware.Gpu`/`Psu`/`MemoryModule`. GPU `memory_bytes` is
  already in bytes — Redfish reports GPU memory in MiB while system
  memory is GiB, and the port boundary is where vendor units are
  normalized. `psus` was added 2026-09-01 and `memory_modules` 2026-09-06
  for the same reason: the domain model and the health metrics had
  existed since the first slice but `IngestService` hardcoded
  `Power(psus=[])`/`Memory(modules=[])`, so a dead PSU or a degraded
  DIMM was unrepresentable whatever a BMC reported.
- **`collect()` is the template method.** It resets `collection_errors`
  for the run and wraps `_list_servers()` in `contextlib.aclosing`, so a
  caller that stops early (an exception, `--limit`, a cancelled task)
  still closes the generator and whatever session it opened. A subclass
  calls `_record_error()` for a failure that means part of the fleet was
  not collected — `tools.run_collector` turns a non-empty list into exit
  code 3 (PARTIAL); the message should name the endpoint/domain/host and
  the numbers, since that is what an operator reads to tell a lost
  connection from a paging ceiling. A subclass also guards one server's
  mapping and calls `_contain_server_failure(...)` (logs, records, counts,
  returns the stub, or `None` without a serial; ADR-0062); wrappers delegate
  `servers_seen`/`server_failures` like `collection_errors`. Subclasses with
  their own `__init__` must call `super().__init__()`.
- **`get_one(ServerIdentity) -> ProviderServer | None`** (ADR-0032) is the
  sixth abstract method, added for `/servers/available`'s live
  recheck (the `POST`, ADR-0063). `ServerIdentity` carries whichever field a provider correlates
  on (`serial`, `external_id`, `host`, `name`); the contract is a
  single-object fetch — a scoped query, a direct-by-URI/DN read, or a
  single-host recollect — never `_list_servers()` re-run and filtered.
  `app.infrastructure.providers.factory.build_provider_for_manager_type`
  is the one place that turns a `ManagerType` into a constructed provider
  for this path, shared with the CLI's own resolution. OneView `get_one`
  raises on anything but a 404 and KubeVirt `get_one` raises a non-Redfish
  bug (the caller reports a recheck failure); a silent `None` return is logged.

`ConnectivityFacts` (`fabric_paths_total/up/down`, `fabrics_present`)
are derived from the attachments once at ingest and stored, so health
policies read scalars rather than re-aggregating on every evaluation;
`total != up + down` is possible and deliberate, since an `UNKNOWN` or
`DEGRADED` attachment counts toward neither. The connectivity model is
not Cisco-specific despite UCS being the motivating case: `attachments`
is an unbounded list, since OneView, Intersight and non-FI topologies may
report one, four or zero.

### Standalone Redfish collector (`REDFISH_STANDALONE`)

The second real collector, and the first that points at no manager at
all. It reaches a BMC directly over DMTF Redfish — any conformant one, so
a Cisco CIMC that Intersight cannot yet manage sits alongside an iDRAC
and a current iLO. HPE iLO 4 is excluded on *conformance* grounds rather
than vendor grounds: it answers `/redfish/v1` with pre-Redfish property
spellings, and the collector rejects it at the service root before
sending a credential.

`app.infrastructure.providers.redfish` mirrors `ucs_manager`'s split —
`client.py` (I/O, session lifecycle, TLS, the retry taxonomy),
`mapping.py` (pure payload -> `ProviderServer`), `provider.py` (fan-out
and budgets) — plus `targets.py`, which has no analogue elsewhere because
no other collector has a fleet list to parse. Nothing is shared with
`ucs_common`: that module is DN structure and Cisco SDK presence
semantics, and Redfish has neither.

**Three properties invert what the other collectors assume.**

*The fleet list is input, not discovery.* Nothing enumerates standalone
machines, so a mounted TOML inventory does. It is normally the only
collection filter — the shared `INVENTORY_COLLECTOR_NAME_PATTERN` is
deliberately not applied, because a BMC does not know the server's
`ocp4-...` name and `^ocp` would discard every listed host. Only this
collector's own `INVENTORY_REDFISH_NAME_PATTERN` overrides that; every
manager type has such an override, reconciled with the shared default in
`app.infrastructure.providers.factory.resolve_name_pattern`. Credentials resolve
host -> host-named -> group -> defaults -> a fleet-wide fallback, and the
whole file is validated before a single connection opens: an unknown
group, an undefined credential, a duplicate host, an address carrying
credentials, or a TLS opt-out with no written reason each fail the run
naming what to fix. Failing closed matters more than it looks — a
typo'd group name that fell through to the default credential would send
a shared service account to a machine it was never meant for.

*A serial can come from outside Redfish.* On ATEN-based iLO4-class BMCs Redfish reports the SMBIOS *Version*
string as `SerialNumber`, so a host opted in with `smbios_serial = true` also reads the real one from the
BMC's legacy CGI API (`aten.py`, one login per host, no retries). It wins over the Redfish chain in
`mapping._resolve_serial`, and any failure falls back to Redfish's with a warning (ADR-0016, 2026-12-06).

*Cost is per server.* A UCS Central run costs ~11 round trips for the
whole Cisco fleet; this costs ~25 against each BMC, on embedded hardware
that degrades when polled. Bounded fleet concurrency, a per-host
wall-clock budget and an in-process run budget are therefore correctness
requirements. The run budget must trip before the CronJob's
`activeDeadlineSeconds`, or the pod is killed with no summary at all.
Hosts are shuffled each run so a truncated sweep does not starve the same
slow hosts forever, and servers stream out as each host finishes rather
than being gathered, so a killed run has already persisted what completed.

*Failure is routine.* Some of several hundred independent BMCs are always
down, so per-host failures accumulate in `collection_errors` and the run
continues. A plain unreachable host or a rejected login is logged at
ERROR and printed but no longer makes the run PARTIAL (exit 0, since
2026-09-10). Since 2026-10-01 (ADR-0037) every failed host, whatever the
cause (TLS, budget, protocol included), also yields a stub
`ProviderServer` with `reachable=False`, no serial, `bmc_address_raw`
`redfish://<host>` and an `unreachable_reason`, so it appears in the UI
(named from the inventory file's `name`, else the host); the failure is
still recorded, so a TLS, budget or protocol failure still makes the run
PARTIAL (exit 3); ingest matches the stub to an existing document by BMC host.
Nothing stops the run any more: the credential
circuit breaker that once disabled a credential after enough distinct
hosts rejected it was removed 2026-09-12 at the operator's request, so
every listed host is attempted every run and the lockout risk is the
operator's — ADR-0016's dated updates record both changes.

Two guards exist because the collector parses JSON from a device it does
not fully trust: an `@odata.id` that is not a relative path under
`/redfish/v1` is refused rather than followed, and redirects are never
followed — both would retarget the next request, which carries the
session token.

Full design, evidence and open questions: `docs/adr/0016`. Runbook:
`docs/test-redfish-standalone-collector.md`.

### KubeVirt (`KUBEVIRT`)

The sixth collector, and the only one that inventories VMs: OpenShift Virtualization VMs read through
kubevirt-redfish, a Redfish facade over KubeVirt (a namespace is a Chassis, a VM a ComputerSystem), in the
team's fork that serves per-System `Memory`, `Processors`, `Storage/Drives`, `EthernetInterfaces` and the VM's
firmware serial/UUID. `app.infrastructure.providers.kubevirt` keeps the Redfish split (`client.py`,
`mapping.py`, `provider.py`) and reuses the Redfish exception hierarchy and pure mapping helpers, but not
`RedfishClient`: the facade is HTTP Basic only, with no Sessions and no `RedfishVersion`.

- **One 401 per run, never retried.** The facade blocks an IP for 15 minutes after 10 failed logins in 5.
  `health_check` reads only the unauthenticated service root, and one authenticated `GET /redfish/v1/Systems`
  comes before any concurrency, so a wrong password costs one request; a 401 anywhere stops the run. The listing
  follows `Members@odata.nextLink` (capped at 100 pages; a repeated page is a recorded error).
- **Failure split.** The listing failing (unreachable, TLS, 401, any error status) is exit 1. One VM failing is
  recorded and the run continues (exit 3); a 404 on a VM is "deleted since the listing" and skipped silently.
- **No `reachable=False` stub for a facade fault.** The "BMC" is the shared facade, so a VM is reachable and the
  `bmc` category is UNKNOWN (not checked). The one exception is a VM whose System was read and then failed to map:
  a `COLLECTION_ERROR` stub keyed by the same serial (ADR-0062). A stopped VM's links are `UNKNOWN`, not `DOWN`, so it is `UNKNOWN` overall and
  `/servers/available` never offers it; a running VM's `NoLink` stays `DOWN`.
- **Tunables:** `INVENTORY_KUBEVIRT_CONCURRENCY` (4, bounded by the facade's client-go 5 qps / burst 10),
  `_READ_TIMEOUT_SECONDS` (35, just above the Route's 30 s), `_VM_BUDGET_SECONDS` (60),
  `_RUN_BUDGET_SECONDS` (1800, inside the CronJob's 2400 s `activeDeadlineSeconds`), `_VERIFY_TLS`,
  `_CA_BUNDLE`.
- **`get_one`** re-reads one System by the path in its `external_id` (`kubevirt://<host>/redfish/v1/Systems/...`),
  against the configured `INVENTORY_KUBEVIRT_URL`, never a host taken from the id. An id naming another facade
  raises `NotThisManagersServerError` with no request, and `POST /servers/available` answers from Mongo
  (`skipped_foreign`). The hub API is not configured for `KUBEVIRT` at all, so in production no VM is rechecked.
- **One collector per KubeVirt cluster** (ADR-0060): a `server-scan-collectors` release in each cluster, the hub's
  included. Its manager is `mgr_kubevirt_<slug>` (`kubevirt_cluster_slug(INVENTORY_KUBEVIRT_CLUSTER_NAME)`, which is
  required); the first run on that image, or the fake seeder, deletes the old shared `mgr_kubevirt`.
- **Where a VM runs** (ADR-0059): the fork's `Oem.KubeVirt.NodeName`, cleaned with `clean_hostname`, and
  `INVENTORY_KUBEVIRT_CLUSTER_NAME` are stored as `Server.vm_host` (names only; `node_name` is `None` when
  stopped, carried forward when a running VM names none), returned by the detail and the `GET /servers` items.
  `GET /servers/{id}/vm-host` resolves the node to its bare-metal server when read: the `nodes-status`
  membership first, then the server name; never cached, never copied onto the VM. `host-model`/`host-passthrough`
  are CPU modes, stored as no model.

Decision and consequences: `docs/adr/0058`, `docs/adr/0059`. Verified facts from the live pass: `docs/kubevirt-collectors.md`.

### Cisco Intersight (`INTERSIGHT`)

The third collector, and the first whose cost does not scale with the
fleet: every child managed object carries an inverse reference to its
owner, so each sub-resource is listed once for the whole estate and
joined in memory — on the order of 120 requests for 10,000 servers,
against the Redfish collector's ~25 *per BMC*. The trade is memory: the
join tables are held for the length of the run and grow with the fleet,
which no other collector's do, and `$select` on every query is what keeps
that affordable.

It is not a login. Intersight has no username/password path for its REST
API at all — every request is HTTP-Signature signed — so its credentials
are `INVENTORY_INTERSIGHT_API_KEY_ID` and `_API_KEY_PEM`, with the PEM
riding in the environment variable rather than a mounted file. Signing is
hand-rolled on `httpx` + `cryptography` rather than pulling the official
SDK, a 57.6 MB wheel of 10,112 generated modules for the eight we would
touch; the RSA construction was verified byte-identical against it.

It deliberately does not collect `ManagementMode == UCSM` servers: those
are exactly the ones `UCS_CENTRAL` owns, and since ingest correlates on
`(vendor, serial_normalized)`, collecting both would make one document's
`source_provider` and every mapped field flip on whichever CronJob ran
last. `docs/adr/0017-intersight-collector.md` has the design.

**Validated against the user's on-prem Private Virtual Appliance, twice**
(2026-09-01, then again 2026-09-07). Auth, name resolution, and the
`TotalMemory`-as-MiB assumption were confirmed on the first run, along
with `cpu_model` and per-drive storage once a `ComputeBoard` join gap
that had zeroed out both was found and fixed. The second run found and
fixed two more real gaps: the GPU catalog never matched Intersight's own
product-name spelling (a form-factor word before the capacity, plus a
trailing wattage figure neither had a rule for), and
`equipment.Psu.OperState`/`storage.PhysicalDisk.Health` both report a
plain `"OK"` — a spelling neither UCS's own vocabulary map had, so PSUs
and drives were silently reading `UNKNOWN` instead of `UP`/`HEALTHY`.
Both are fixed. What remains unconfirmed is narrower than before: the
DOWN/CRITICAL counterpart of that same vocabulary, since no PSU, GPU or
drive on that tenant has ever reported a failure state. See
`docs/adr/0017-intersight-collector.md`'s "A second field pass
(2026-09-07, same tenant)" section.

### Dell (`OPENMANAGE`) — identity from OME, hardware from each iDRAC

The one collector that reads from two places on purpose. Two bulk REST
calls against the single OpenManage Enterprise appliance enumerate every
server profile and managed device, which is where the operator's name,
the deployment template, the service tag and the iDRAC address come from;
the hardware behind those addresses is then read from each server's own
BMC over Redfish, reusing `app.infrastructure.providers.redfish` rather
than a second mapping. The split is on provenance, not convenience: only
OME knows the name that site parsing and classification need, and only
the BMC reports measured values.

It is therefore the one collector that needs **two** logins —
`INVENTORY_OME_USERNAME`/`_PASSWORD` for the appliance and
`INVENTORY_OME_BMC_USERNAME`/`_PASSWORD` for a shared read-only iDRAC
account — and the run refuses to start without both, naming the
variables. Full design: `docs/adr/0020-dell-identity-from-ome-hardware-
from-redfish.md`; verified field facts: `docs/dell-collectors.md`.

**It is also the one collector run that can write to a BMC** (ADR-0050). When a reachable server's every disk
or every NIC reads UNKNOWN (`reset_trigger`), `BmcResetService` (fed through a background queue worked by five concurrent workers, so a slow one never delays the next server) has `IdracResetter` check the iDRAC's job
queue and, if nothing is unfinished, `POST Manager.Reset {"ResetType": "GracefulRestart"}`: the iDRAC restarts,
the host does not (a host reading `PowerState: Off` is first powered on with `ComputerSystem.Reset {"ResetType":
"On"}` and awaited for up to 120 s; one in maintenance is left off), and the next run reads the recovered status. Report-only by default; a 12 h cooldown (read
from the audit trail), 10 per run and the same shared iDRAC login (now needing Configure Manager) bound it; each
attempt is an `IDRAC_RESET` event `{trigger, outcome, bmc_host, detail, active_jobs, powered_on, power_state}`. Helm:
`collectors.ome.idracReset`.

**Has never been run against a live appliance.** The hardware half
reuses `app.infrastructure.providers.redfish`'s mapping, so it inherits
`REDFISH_STANDALONE`'s own validation for that half only — the OME
identity/name-resolution half has no live-hardware proof of its own. With
UCS Manager/Central, Intersight and OneView all now validated against
real equipment (see above and below), `OPENMANAGE` is the one collector
left with no live-hardware pass at all.

### HPE (`ONEVIEW`) — one source, at every iLO generation

The fourth vendor collector, and the one whose shape is most likely to be
guessed wrong. The estate runs iLO 4, 5 and 6 in the same racks, and iLO
4 predates useful Redfish coverage. Copying the Dell split would put a
per-generation branch in the collection path and give one vendor's
servers two different sets of field provenance, so **the user's explicit
decision was one collection standard for all HP hardware: OneView, for
every server, whatever its iLO generation.** No Redfish pass, no
`RedfishTarget`, no BMC credentials, no branch on `mpModel`. What OneView
cannot report for an older machine is `None` — carried forward by ingest,
and listed in `Server.unread_fields` — never zero.

The cost is three bulk calls per appliance: `GET /rest/server-hardware`
returns the complete object per member rather than a summary, and
`expand=all` folds each server's DIMMs, drives, GPUs and PCI devices into
the same response. The exceptions are power supplies, processors (for
`cpu_threads`) and network adapters (for NIC link state): each is read from
the expanded payload where it is there and otherwise costs one request per
server (`INVENTORY_ONEVIEW_COLLECT_PSUS` and `_COLLECT_CPU_THREADS`, on by
default; link state has no switch and is always read,
`INVENTORY_ONEVIEW_NIC_LINKS_CONCURRENCY` (default 8) at a time).

Four traps are worth knowing before touching the mapping, each with its
HPE source in `docs/hpe-collectors.md`:

- **The name comes from the server profile.** `server-hardware.name` is
  the enclosure-and-bay location, and `serverName` is an OS hostname via
  HPE's Agentless Management Service — both are decoys, the same trap
  ADR-0009 records for UCS blades named after their chassis slot. Hardware
  with no assigned profile is skipped and counted.
- **`processorCoreCount` is per processor**, so `cpu_cores` is
  `processorCount * processorCoreCount`. Passing it through unmultiplied
  halves every two-socket server, silently.
- **`memoryMb` is MiB, and HPE says so inline** — no assumption, unlike
  Intersight's undocumented `TotalMemory`.
- **`count=-1` means 64, not "all"**, on `/rest/server-profiles`, with a
  256 ceiling and truncation HPE documents without saying whether paging
  passes it. An explicit `count` is always sent and a short read is logged
  at ERROR rather than hidden.

**Validated against a live appliance 2026-09-07** (821 servers) — core
count and profile paging both confirmed correct, and a real storage
mapping bug found and fixed the same day (`LocalStorage`'s data is a list
of per-controller objects, not a flat drive list). See
`docs/adr/0022-oneview-only-hpe-collector.md`'s "Results, 2026-09-07".
GPU field mapping remains unverified — that estate has no GPU-bearing
HPE server.

**BMC reachability probe (2026-10-01, ADR-0037).** OneView never touches
iLO, so a dead iLO read HEALTHY. `infrastructure/bmc_probe.py` wraps the
provider and sends one unauthenticated `GET /redfish/v1` (port 443, 5 s
timeout, concurrency 64, stamped in batches of 64) to each yielded server's
`bmc_address_raw` host, setting `reachable`/`unreachable_reason`. Any HTTP
answer, or a TLS failure, counts as reachable; only refused, timeout and
no-route do not. It sends no credentials, so ADR-0022's no-BMC-credentials
decision stands and the probe can never report `auth_rejected`. A failed
probe step or an invalid host yields `COLLECTION_ERROR` (counted and recorded),
a server the collector already marked unreachable is not re-probed,
`parse_bmc_address` never raises, and an inner failure flushes the buffered
batch (ADR-0062). The
timeout and concurrency are estimates, not yet measured against the
821-server appliance.

### Every collector now reports power supplies

`ProviderServer.psus` was added on 2026-09-01 and was dead for a while:
the health engine's `power.psu_count` and `power.failed_psu_count`
metrics had nothing to read, so a server with a dead PSU reported HEALTHY
on power exactly like one with two good ones. It is now populated by all
five physical collectors — Intersight and UCS Manager/Central for rack units (a
blade's supplies belong to its shared chassis, not to the blade), the
shared Redfish mapping's `psus_from_supplies` for Dell and every
standalone BMC, and OneView for HPE. `KUBEVIRT` sends `()`: a VM has none.

Two rules are shared across every one of those mappings:

- **An absent supply is dropped, never counted as failed.** A four-bay
  chassis with two supplies fitted is not a server with two failed PSUs,
  and counting it as one would permanently misreport
  `power.failed_psu_count` for every partially populated chassis.
- **A PSU's `health` is `UP`/`DOWN`/`DISABLED`/`UNKNOWN`, not a
  `HealthSeverity`.** A policy written against `power.failed_psu_count`
  is comparing against `"DOWN"`, not `"FAILED"`. Redfish's `Warning`
  deliberately maps to `UNKNOWN` rather than `DOWN`: a degraded supply
  still delivering power has not lost redundancy, and counting it would
  raise CRITICAL on a healthy server.

### Cluster membership (the `nodes-status` jobs): a second kind of job, and a reconcile

Every collector above answers "what hardware exists". None can answer "is
anything using it": a vendor manager sees a blade as `associated` whether
it runs production or nothing at all. Before 2026-09-09 the only cluster
signal was `Classification.installation_type`, a regex verdict on the
hostname — which says what a machine was *named* to be, so a freed server
and a running one were indistinguishable.

`tools/collect_openshift.py` runs *inside* a cluster and writes
`Server.openshift` and nothing else. Two sources: `--source nodes` on
every cluster (its own worker nodes) and `--source agents` on an MCE hub
(its Agents, `INSTALLED` when bound to a cluster,
`INSTALLED_TO_INVENTORY` when bound to nothing). Correlation is by
hostname; `spec.hostname` wins and `status.inventory.hostname` is the
fallback, which is what makes it work across Cisco and Dell alike.

Three things are worth carrying:

- **It reconciles a set, it does not write what it saw.** Nothing in
  Kubernetes reports a removal — a freed server just stops appearing — so
  a job that only wrote observations would leave every server it ever saw
  `INSTALLED` forever. Each run therefore also frees the servers still
  naming its cluster that it did *not* see this time.
- **The scope of that free is the safety property.** A job may only ever
  release servers that already name its own cluster. That is what lets
  one job per cluster run independently: a broken one cannot free
  another cluster's machines.
- **It refuses twice.** A failed read exits non-zero and writes nothing;
  a *successful* read returning nothing also refuses, because an empty
  answer is far more likely a broken selector or an RBAC change than a
  genuinely emptied cluster — and acting on it would free everything.

Deployment is one Helm release per cluster
(`deploy/helm/nodes-status`), separate from the platform's own
chart because these run somewhere else entirely. Design and the field
trim that took `OpenShiftLifecycle` to five fields:
`docs/adr/0024-openshift-cluster-membership.md`.

**Hostname correlation has one fallback: the machine's own hardware
serial.** A server renamed in its vendor manager after being installed
keeps the same `Server` document (ingest correlates on
`(vendor, serial_normalized)`) but stops matching the hostname OpenShift
still reports — and the same arbitrary-pick problem shows up when two
servers happen to share a name. Whenever a reported hostname is not a
*unique* match, `OpenShiftMembershipService` resolves the real hardware
serial instead — over SSH (`SshSerialReader`, `asyncssh`) for a node,
straight from the Agent CR's own inventory for an agent — and matches on
`identity.serial_normalized`. A resolved match stays `INSTALLED` and
records what the cluster actually called it
(`OpenShiftLifecycle.reported_name`) rather than being freed as absent;
an unreadable serial holds back only its own ambiguous candidates from
freeing, not the whole run (2026-09-27 correction, after one permanently
unreachable node was found blocking release of an entire cluster). Full
mechanism and the alternatives it ruled out (BareMetalHost, `oc debug`,
the UCS service-profile UUID): `docs/adr/0036-openshift-membership-serial-fallback.md`.

**Contested claims (ADR-0041).** `openshift` holds one membership, so a stale
artifact left by a reinstall (an old Agent CR on an MCE, a NotReady node) makes two
jobs claim one server and flip it every cron period. `OpenShiftMembershipService`
keeps `previous_reporter`/`claim_changed_at`; a writer that held the server before
the current claimant, within one hour, sets `contested_with`. A single move never
flips back and is never flagged. An Agent is identified by its CR `metadata.uid`
(`agent_uid`), so one Agent unbinding and rebinding is not a contest. Detection only: it logs
`openshift.contested_claim`, sets the `server_scan_openshift_contested_servers`
gauge and `ServerRow.contested_with` (inventory filter "Duplicate Server").

**The Claude skill page (ADR-0052).** `/skill` shows how to install `.claude/skills/server-scan-api`
and its source. `GET /api/v1/skill` (`app.application.services.skill_bundle`) reads the folder on
every call and `GET /api/v1/skill/download` zips it with this origin as `BASE_URL`; nothing about
the skill is written in the SPA. A signed-in user also creates their **personal API token** there (ADR-0053):
one per user, read-only, hashed in `api_tokens`, resolved in `get_current_actor` after the static tokens and
recorded as `token:<username>`.

**The MCP server (ADR-0054).** `tools/mcp_server` exposes eight read-only tools over streamable HTTP at `/mcp`
(Helm `mcp.enabled`, frontend nginx forwards the path). It calls the REST API with the caller's own
`Authorization` header and imports nothing from `app`; the API decides access and audits.

### CI supply chain

Every GitHub Action is pinned to a commit SHA rather than a tag, because
a tag can be re-pointed by whoever controls the action's repository and
this repo's `publish` job holds `contents: write` plus a GHCR token. The
release-tagging step is `PaulHatch/semantic-version` (node24) followed by
an explicit `git tag && git push`, with a guard between them that refuses
an empty, duplicate or backwards version — it replaced an action that
declares the now-removed node20 and had no upgrade available.

Nothing updates itself: Dependabot was configured and removed after it
edited `requirements.txt`, a generated air-gap export, as though it were
a source manifest. Keeping the pins current is a documented manual pass
(`CLAUDE.md`'s "Keeping CI current"), and the reasoning behind all of it
is `docs/adr/0013`.

### Staleness detection is the collector's missing half

**Since 2026-09-10 this covers the membership jobs too, where it bites
harder.** A collector that stops running leaves stale hardware facts; a
membership job that stops running leaves every server it holds
`INSTALLED` forever, because `AVAILABLE` is only ever reached by that
job's own reconcile. The inventory then quietly overstates how much of
the fleet is in use — and the sites page's Available card, the one an
operator would act on, is exactly what goes wrong.


A CronJob pod lives minutes and exits, so Prometheus never scrapes it —
no metric the Redfish collector emits could report its own *absence*,
which is exactly the failure that matters when hosts quietly stop
answering. The answer is gauges derived from MongoDB's `last_seen_at`
(written on every ingest, currently read by nothing) exported by the API
process. Until that lands, staleness is a documented manual query, and
`docs/test-redfish-standalone-collector.md` §6 carries it rather than
implying coverage that does not exist.

Real authentication landed 2026-09-22 — see "Authentication and
authorization" above and ADR-0034, rather than the placeholder this
paragraph used to be.

## Warranty (ADR-0070)

A physical server's warranty end date comes from the operator's `warranty-excel-new` collection
(`MongoDB-Nitur`), which Server Scan only reads (`app.infrastructure.mongodb.warranty_source`, one shared
client per event loop, `_id` never read). It is matched by normalized serial; the latest of several
documents wins; an empty or non-`DD-MM-YYYY` date is "not read" (`warranty.date_unread`). It is stored as
`Server.warranty` (`found`, `expires_on`) and looked up only when a collector creates a server (or adopts a
serial-less stub), on "Fetch now" (`ingest_one(refresh_warranty=True)`), and by the monthly
`tools.sync_warranty` CronJob (revision CAS, writes only a changed server, refuses an empty collection);
every other run carries it forward. A source that fails once stops trying for the rest of its run. A VM never has one. Expiry is derived in
the UI from today's date (`withWarrantyStatus`, window `INVENTORY_WARRANTY_EXPIRING_DAYS` served on
`GET /servers/rows`) and is never a health reason, so it cannot change a server's State.

## Fleet rename sweep (ADR-0071)

`tools.rename_fleet` (CronJob `rename-fleet`, every 5 minutes) reads free (`AVAILABLE`), reachable,
out-of-maintenance Dell and Cisco servers (`MongoServerRepository.rename_candidates`), then skips in Python, counting
each: a name containing an excluded string (`INVENTORY_RENAMER_SKIP_NAME_CONTAINS`, default `-mce-,-seed-`), a name already matching `app.domain.value_objects.fleet_name`, a collector the renamer does not manage (only
`OPENMANAGE` and `UCS_CENTRAL`/`UCS_MANAGER`), a live reservation, a Dell without an IP BMC host, a server in
cooldown, and anything past `maxPerRun`. It calls the renamer's batch routes through
`app.infrastructure.renamer.client` (HTTP Basic, `chunkSize` per request; a connect failure is retried twice, a read timeout never, as the renamer may have acted)
with `dry_run` = report-only, and records one `RENAME_REQUESTED` per answered server. The cooldown is
`AuditService.server_ids_with_event_since` (one `distinct` on the `event_type_created_at_id` index); a chunk whose
request failed as a whole, or a server the answer left out, is not recorded, so it is retried next run. Each chunk is
re-read just before it is sent (a server reserved, claimed or paused since selection is dropped) and recorded as soon
as it returns; no new chunk starts after `runBudgetSeconds`. The job never builds a name.

## ACI leaf-port map (ADR-0073)

`tools.collect_aci` (server-scan chart CronJob `aci-map`, weekly, off by default) is a job, not a collector: no
provider, no `IngestService`. Every iDRAC is read first. Each server is then written as soon as
it is resolved: fully cached ones first (4 at once), then one at a time those with new MACs, those with a cached port
that errors, and the due cache re-checks, so a long run shows results as it goes. The BCS
accounts and iDRAC login are re-read from `INVENTORY_ACI_CREDENTIALS_DIR` while it runs
(`app.infrastructure.aci.credentials`). `AciMappingService` (`app.application.services.aci_mapping`) takes every Dell
(`MongoServerRepository.aci_targets`) minus `INVENTORY_ACI_EXCLUDE_SERVERS`, maps its site to a fabric through
`INVENTORY_ACI_SITE_FABRIC_MAP` only (unmapped = logged, skipped), reads each iDRAC's `DellSwitchConnections` with the
job's own iDRAC login (`app.infrastructure.aci.idrac_switch`, `INVENTORY_ACI_IDRAC_CONCURRENCY` at once; eight other knobs, among them the cached-server width, are re-read mid-run from the mounted `aci-tuning` ConfigMap through `app.infrastructure.aci.tuning.AciTuning`), repairs
known MAC corruptions (`app.domain.services.aci.mac_candidates`), resolves each switch-port MAC through the MAC cache
and then BCS `/leaf_port_by_mac` (`app.infrastructure.aci.bcs_client`: one JWT and pacing state per account, a 429
rotates to the next one, and when all are limited the job waits and retries the MAC, within
`INVENTORY_ACI_LOOKUP_BUDGET_SECONDS`), and reads each resolved port's AEP, policy,
bindings and neighbours from `/interface_info` (never cached). The one cache is
`aci_mac_cache` (`app.infrastructure.mongodb.aci_cache_repository`), successes only. Each lookup opens a new
connection with no cookies, because the limit is counted per BCS pod; a temporary failure is retried once. A MAC
older than `INVENTORY_ACI_MAC_CACHE_DAYS` (spread, `mac_is_due`), or whose port errors, is looked up again (ADR-0073 on invalidation). A link-down NIC is looked up too and keeps its details.
Each server's new `aci` is built by `build_nic`, which keeps last-known data for a skipped lookup or a failed port
read, then written by `set_aci` with a revision CAS only when its content (all but `observed_at`) changed, with one
`ACI_CHANGED` event; the job then rebuilds that server's search tokens and health. A server whose iDRAC
read failed keeps its stored `aci`. An iDRAC with no switch-connection view (404, and no switch port on the newer path) is read by its NICs' own MACs
through `/mac_location` (uncached, same limit; `vpc_dual_homed` / `mac_not_learned`), and a hosted-cluster Dell
server with a known access-mode NIC port is CRITICAL (`network.not_trunk`); a down iDRAC port, or fewer than two
NICs up in the fabric view, is CRITICAL too. Ingest carries the field forward; "Fetch now" and the live recheck of
`/servers/available` re-read it through `AciLiveRefresh` when `aci.liveRecheck.enabled`: the iDRAC, cached MAC
answers and `interface_info`, never a limited BCS call. The Connectivity tab renders one card per NIC, host NICs first and
the iDRAC port last (`AciConnectivity.tsx`). Edge cases and their source
are in the ADR.

## Confs: server configurations (ADR-0061)

`GET /api/v1/confs` and `GET /api/v1/confs/{conf_id}` read the `confs` collection,
which another system writes; Server Scan never writes it outside the fake seeder.
`app.domain.models.conf.Conf` reproduces the writer's shape field for field, except `server_count` and the conf's name (`conf_name`), which are not read: a stored one is ignored.
`MongoConfRepository` projects `_id` away and looks a conf up by its `conf_id`
field (indexed, not unique, and the index is best-effort: an existing writer
index or a missing `createIndex` grant is logged, never dropped or fatal). The list is read whole, validated per document and
sorted naturally (`conf_sort_key`); a document that fails validation is logged and
named in the response's `unreadable`, never allowed to fail the list. Nothing is
cached, so an external write shows on the next request. The SPA's `/confs` page
(`features/confs/`) filters in the browser, sums the GPU list per model (falling
back to `gpu_count` when the list is empty), shows a disk group as count, size
and type and an adapter group as count, ports and speed (the writer records no
disk or adapter model), and shows `ram.total_gib` 0 as a failed scan, not 0 GiB. The optional `rack_units` (height in U, `null` when the writer stores none) is a Size column, `2U`, and is searched.

## Available servers: read it, or take it (ADR-0032, ADR-0063)

Two verbs on `/api/v1/servers/available`, both selecting by exactly one of `name` or `pattern` and by
`max_health` (the worst acceptable tier, every better one allowed; UNKNOWN never):

- **`GET`** ranks and draws from the stored documents, best tier first, up to `count`. No vendor call, no lock.
- **`POST`** (admin) takes one server. Per candidate: claim it with the `revision` compare-and-set (a probe
  lease of `max(120 s, longest recheck + 60 s)`), live-recheck it through `get_one()` + `IngestService.ingest_one`
  while it is locked, then either extend the lock to `ttl_seconds` and return it, or release it and draw the next.
  At most `INVENTORY_AVAILABLE_MAX_ATTEMPTS` (default 5) candidates are live-checked per request; a candidate
  another request locked first costs no attempt. A miss of any kind is a 503 `NO_AVAILABLE_SERVER` with
  `details.reasons`. Only the final lock is audited. The code is `app.application.services.available_servers`
  (the loop, `_lock_and_verify`) over `ReservationService.try_claim` / `extend_claim` / `release_claim`.

## Running a CronJob from the UI (ADR-0055)

`GET /api/v1/jobs`, `POST /api/v1/jobs/{cronjob}/run` and `GET /api/v1/jobs/{cronjob}/runs/{job}/pods/{pod}/logs`
(`app/api/v1/jobs.py`), all behind `require_admin`. The `JobRunner` port (`app/domain/ports/job_runner.py`) has
two adapters in `app/infrastructure/jobs/`: `KubernetesJobRunner` (plain `httpx` with the ServiceAccount token;
`manifest.py` builds the Job from `spec.jobTemplate` as `kubectl create job --from` does) and `FakeJobRunner`
(dev and tests). `INVENTORY_JOBS_BACKEND` (`kubernetes`/`fake`/`off`, `app/config/jobs.py`) picks one in the
lifespan; `off` makes `GET /jobs` answer `enabled: false` and the others 404. A CronJob is triggerable only with
the label `server-scan.io/triggerable: "true"` and only in the API pod's namespace (the prunes, the warranty sync, the rename sweep, and the collectors
of a `server-scan-collectors` release in that namespace, ADR-0060); a running Job gives 409.
`JobTriggerService` records `JOB_TRIGGERED`. `?no_cache=true`
appends the CronJob's `server-scan.io/no-cache-args` annotation to the Job (only `aci-map` has one; 409 elsewhere). The SPA's `/jobs` page (`features/jobs/`, hidden from non-admins by
`useIsAdmin()`, which is not the control) lists CronJobs, their Jobs and pods, a confirm dialog and a log pane
that refreshes every 3 s while the Job is active. A collector's Job is retried under `backoffLimit` by a second pod of
the *same* Job, so the Job's own start and end span every attempt: each pod button shows its attempt's own start, end and
length (`PodInfo.finished_at`, read from the terminated container), and a Job with several pods says so (ADR-0055 update).

## Fetching one server now (ADR-0064)

`POST /api/v1/servers/{id}/refresh` (`require_admin`; the detail page's "Fetch now" button, `features/servers/RefreshButton`)
runs `ServerRefreshService` (`app/application/services/server_refresh.py`): `build_provider_for_manager_type` for the
server's `source_provider`, then `available_servers.fetch_live` (`get_one()` + `IngestService.ingest_one`, the same core
as `/servers/available`'s live recheck), then a `SERVER_REFRESHED` event (`manager_type`, `changed`). Calls for one server
share a read (`coalesce`). Unlike the recheck it never degrades: no connection on the API pod, a foreign server or a
missing source is 409 `SERVER_REFRESH_UNSUPPORTED`, a server the manager no longer lists 409 `SERVER_NOT_AT_MANAGER`, a
vendor failure 503. In development `INVENTORY_FAKE_MANAGERS=seed:count[:epoch]` points every live read at the fake fleet.

## Deleting one server (ADR-0065)

`DELETE /api/v1/servers/{id}[?force=true]` (`require_admin`; the detail page's "Remove", `features/servers/DeleteServerButton`)
runs `ServerDeleteService` (`app/application/services/server_delete.py`): `delete_blockers` names why the server is in use
(OpenShift state other than `AVAILABLE`, a live reservation, maintenance), a block without `force` is 409
`SERVER_DELETE_BLOCKED` with the reasons in `details.blockers`, then a `SERVER_DELETED` event (`forced`, `overridden`), then
`ServerRepository.delete`; the route drops the detail and list caches. A server its manager still lists is recreated by the
next collector run.

## Retiring a destroyed cluster (ADR-0067)

A membership job lives inside its cluster, so a destroyed cluster leaves servers `INSTALLED`, a `membership_runs` record
and two firing alerts. `GET /api/v1/openshift/clusters` (`ClusterDecommissionService.list_jobs`; the whole router is admin only) lists each job with its
held servers and `silent` (no run for `INVENTORY_OPENSHIFT_SILENT_AFTER_SECONDS`, 7 days); `POST .../{kind}/{name}/decommission`
(`require_admin`) calls `OpenShiftMembershipService.release(scope)` (the job's own `_free`), deletes the run record
(`MongoMembershipRunRepository.delete`) and records `CLUSTER_DECOMMISSIONED`. A timer in the API process
(`INVENTORY_OPENSHIFT_SILENT_CHECK_SECONDS`, `notify_silent`) records `CLUSTER_NOT_REPORTING` once when a job first passes the threshold (an atomic
mark on the run record, cleared by the next real run). The UI is the Clusters page (count, type and status filters, name search, most servers held first) plus a banner on
Sites and on the detail page of a server whose cluster is silent.

## Audit trail UI

The server detail page has a **History** tab (`GET /servers/{id}/events`)
and the nav a global **Events** page at `/events` (`GET /events`), both
read-only and open to the viewer role. They share `features/events/`:
`EventTimeline` renders a newest-first table whose "What happened" cell is
ONLY the event-type chip (no sentence, no message): an event with a status
change (`CLASSIFICATION_CHANGED`, `OPENSHIFT_STATE_CHANGED`) adds a muted
`FROM → TO` under it, and the human sentence (`describeEvent`) plus the raw
`data` are behind the Details button (a `CLASSIFICATION_CHANGED` shows
labelled `Matched rule` / `Matched on` above the JSON, which hides the
legacy `ticket` and `matched_rule_id` keys; the server Overview tab shows
`Matched rule: name (field ~ pattern)`); a
`HEALTH_CHANGED` row shows instead `FROM → TO` as severity chips
directly under the type chip and nothing else, and its Details show a
`FROM <severity>` section then a `TO <severity>` section, each showing only
its single most severe reason (the first recorded on a tie; `topReason`) as
a labelled block (policy key, policy name, category, severity chip, message;
an em dash for a missing value, "nothing failing" when empty) above the raw
JSON, which keeps every reason; a legacy event with only `reasons` shows the TO
section, one with neither shows the JSON alone), `describeEvent` builds
the sentence from the `data` keys each backend writer records, and an
unknown `event_type` falls back to its raw name. Both page by cursor behind a
Previous / "Page N of M" / Next pager like `/servers` (the API adds `page.total`, the filtered count, to the
first page only; a later page is fetched on Next and kept for Previous). The Events filters, in bar order, all in the URL: **Event
type** (All, then the types the backend writes; an old
`?event_type=HEALTH_STATUS_CHANGED` URL maps to `HEALTH_CHANGED`), **Server** (free text sent as `server_name`,
a case-insensitive substring of the name, serial or BMC address, done by the API, so `ocp-dell` lists
every server containing it; there is no client-side name resolution
any more), **User** (options from `GET /events/actors`, sent as
`actor_id`) and **Time range** (presets Last hour / 24 hours / 7 days /
30 days, or Custom: two `DD/MM/YYYY [HH:MM]` text inputs read as Israel
time and sent as `since` inclusive / `until` exclusive, in UTC ISO). The
table columns are Server (the API's `server_name`, linking to the
server, name only; the expandable Details JSON starts with `server_id`, `server_name`, `server_serial` and `server_bmc`, then the event `data`; a legacy event whose server is gone shows a muted "Unknown server"
with the id only in its tooltip, never the raw id as text), What happened,
When and User (the History tab drops Server). Raw ids appear only inside
the expandable Details JSON. Every timestamp
goes through `lib/datetime.ts` (en-GB, 24 h, Asia/Jerusalem).

An actor is shown by `lib/actor.ts`'s `actorLabel` everywhere (table,
dropdown, History tab): a person by display name (else id) with a `user`
chip; the static API tokens as `API token (admin)` / `(viewer)` with a
`token` chip; the system as `System (<id>)` with a `system` chip.
`describeEvent` also names the actor in maintenance sentences ("Put into
maintenance by alice: <reason>", "Marked as parts donor by ..."), and the
inventory's Maint/Donor badge title and the detail Overview's maintenance
row say "by <who>" from `maintenance.created_by`.

## Architecture diagrams (interactive)

The `/architecture` page (nav, after Rules & Policies) opens on **How it works**, a
plain-language tour for someone new (`features/architecture/HowItWorks.tsx`: the problem, the five steps, health
policies, stale, pruning, events, what else talks to the API). It holds no counts the diagrams own, embeds two small
diagrams of its own (`how-it-works-flow`, `server-lifecycle`; they are not tabs) and links on to the diagram tabs, which are eight
self-contained, pan/zoom/search HTML diagrams generated with the
`archify` Claude Code skill: one full-flow overview
(`runtime-architecture`, now including the prune CronJob, Prometheus and AD
login) and one sequence diagram per collector (UCS Central, Intersight,
OpenManage, OneView, standalone Redfish, KubeVirt) and the `nodes-status` jobs. Every
message and card fact is sourced from an ADR or the provider file it
names — see each diagram's own cards for the pointer. Data refreshed
2026-11-22: ADR-0044 (unchanged servers are touched), 0048/0050/0066/0068 (RAID reads, the iDRAC reset, profile status, degraded virtual drives), 0058-0060 (KubeVirt, the collectors chart), 0062 (per-server stubs) and 0067; a runtime-diagram node needs a viewBox no wider than about 1390 or its text drops below the readable size.

**Source of truth is `docs/diagrams/*.json`**, not the rendered HTML: a
spec regenerates deterministically via
`node bin/archify.mjs deliver <type> <spec>.json <output>.html --quality showcase`
from the archify skill package. The rendered `.html` files live under
`frontend/public/architecture/` (served as static assets, ~700 KB each)
because nothing in this repo's own build can regenerate them — they are
committed artifacts, like a vendored asset, refreshed by hand when a
collector's real sequence changes enough to matter. Each viewer loads a
Google Fonts stylesheet asynchronously and falls back to a system font
without blocking first paint if that fails, so it degrades gracefully
air-gapped rather than depending on it.

### Diagrams

Linked for readers of this file (`docs/diagrams/*.json` are the specs; the
page order matches this list):

- [runtime-architecture.html](../frontend/public/architecture/runtime-architecture.html) — vendors,
  collector / prune / `nodes-status` CronJobs, API, MongoDB, Redis, UI,
  Prometheus and AD login.
- [ucs-central.html](../frontend/public/architecture/ucs-central.html) — Central lists
  domains; each domain's UCS Manager supplies servers; Cisco BMCs not probed.
- [intersight.html](../frontend/public/architecture/intersight.html) — signed API reads
  joined in memory; UCSM-managed servers skipped.
- [openmanage.html](../frontend/public/architecture/openmanage.html) — OME identity plus
  iDRAC Redfish hardware; a failed iDRAC becomes a stub with a reason.
- [oneview.html](../frontend/public/architecture/oneview.html) — three bulk calls,
  per-server fallbacks and the unauthenticated iLO probe (`BmcProbedProvider`).
- [redfish-standalone.html](../frontend/public/architecture/redfish-standalone.html) —
  inventory TOML to direct BMC reads; failures become serial-less stubs.
- [kubevirt.html](../frontend/public/architecture/kubevirt.html) — one collector per
  KubeVirt cluster, VMs read as Redfish Systems through the kubevirt-redfish facade.
- [nodes-status.html](../frontend/public/architecture/nodes-status.html) — cluster read,
  hostname then serial match, reconcile with protected ids.
- [how-it-works-flow.html](../frontend/public/architecture/how-it-works-flow.html) and
  [server-lifecycle.html](../frontend/public/architecture/server-lifecycle.html) — not tabs: the two small diagrams
  embedded in the How it works tab (collect to serve; a server going degraded, Stale, pruned).

## Further reading

- `docs/arc42.md` — the structured architecture overview (arc42): goals,
  constraints, context, deployment view, quality scenarios, and the
  risk/technical-debt register. It links *into* this document for the
  subsystem detail rather than restating it, so start there for the shape
  of the system and come back here for how a part works.
- `docs/adr/` — architecture decision records, added as decisions are made
  (not written speculatively ahead of the code).
- `deploy/` — OpenShift and Helm deployment manifests, including
  `deploy/helm/nodes-status/README.md` for the per-cluster jobs.
- `scripts/check_comment_density.py` — the CI gate behind CLAUDE.md's
  convention 8, with its baseline of pre-existing debt beside it.
