---
paths:
  - "backend/app/infrastructure/mongodb/**"
  - "backend/app/infrastructure/redis/**"
  - "backend/app/domain/models/**"
  - "backend/app/domain/services/search*.py"
  - "backend/app/domain/services/cursor.py"
  - "backend/app/observability/**"
---

# Stored shape, queries and the cache — read before touching a repository

Loaded only when a storage-side file is open. Each item names its ADR.

- **Every `datetime` is stored as an ISO 8601 string** (`model_dump(mode="json")`),
  never a BSON date. Any range/cursor/`$lt` comparison must render its
  value through `TypeAdapter(datetime).dump_python(mode="json")` first — a
  real `datetime` in `$gt` matches *nothing*, silently (ADR-0006; bit twice,
  the second time an empty page two on `updated_at`/`last_seen_at` sorts).
- **A change correct on a fresh database is not automatically correct on
  an existing one** — three times on one day (a narrowed enum, an index
  rename that left the old unique constraint enforcing, a nullable sort
  field), each green because every test ran against a database the new
  code had just created. **Write the old shape into a real database and
  read it back before shipping.** Mechanisms: a `mode="before"` validator
  for a retired enum value; **renaming or removing an index means adding
  its old name to `indexes.RETIRED_INDEXES`**, or a deployed database keeps
  enforcing it forever (ADR-0026). `PolicyScope`'s old `scope.manager_type`
  key is still folded in the same way — do not remove while any pre-1.1.0
  database exists (ADR-0030).
- **`audit_events` has exactly two non-`record()` writes** (`rename_legacy_event_types`, and
  `purge_before` for retention, ADR-0045): the purge compares the `created_at` *string* with `_iso()`
  (no TTL index is possible), takes only a cutoff, refuses one inside 7 days, and must stay out of
  `app/api`, `app/application` and `app/domain` (a unit test fails otherwise).
- **Sorting on a nullable field needs the null-aware cursor** (ADR-0026):
  `{$gt: null}` matches nothing and `{$lt: "abc"}` skips every null while
  the sort orders nulls first — a naive keyset clause drops rows with no
  error. `cluster_name` and `mce_name` today.
- **Search tokens are word-boundary suffixes** (ADR-0025), which is what
  lets an *anchored* `^` regex find `cisco-m6` mid-name. Do not drop the
  anchor: unanchored costs ~650ms per facet query at 52k servers against
  1–26ms, because it scans the whole multikey index. `search_tokens` is
  written by `IngestService`, so a change reaches a document on its next
  collection. `GET /servers/available`'s `?pattern=` is a deliberate,
  bounded exception — a real `$regex` on `name` (ADR-0032).
- **The list cache is invalidated by operator writes and nothing else**
  (ADR-0028): `/servers` pages (15s) and the `/servers/rows` body (15s,
  ADR-0033) get no invalidation on the ingest path, since five CronJobs
  write continuously.
  Maintenance, reservation, `POST /servers/available`'s live recheck and `POST /servers/{id}/refresh` call
  `_invalidate_list_cache`. **Do not extend this to ingest.** `SCAN MATCH`
  has no brace alternation (`{a,b}` matches nothing), and it must
  never become `KEYS`.
- **Redis is cache-aside only**; every read degrades to Mongo on any Redis
  failure. Never make it a correctness dependency. Pagination is keyset
  (HMAC-signed cursor), never `skip`.
- **`Server.site_id` is a plain `str`**, not an enum, so a document outlives
  a site being renamed away. **`Server.unread_fields` is recomputed from
  scratch every ingest and never merged.**
- **`?stale=` is the one filter whose clause is an `$expr`, and it must
  stay `$$NOW`-based** (`search.stale_cutoff_expr`, ADR-0029 update): the
  keyset cursor is HMAC-bound to the filter document, so a cutoff rendered
  on the API side would differ per request and fail page two with
  `CURSOR_FILTER_MISMATCH`. Mongo evaluates "now" itself; the `stale`
  *flag* on responses is the API's clock (`schemas.is_stale`). Verified
  live: `find`, `count_documents` and `$group` all take the expression.
- **`HealthSeverity.INFO` is retired (2026-09-13)** and `Health` decodes a
  stored `INFO` as `HEALTHY` through a `mode="before"` validator — the same
  narrowed-enum mechanism as `OpenShiftLifecycle`. Keep it while any
  pre-2026-09-13 document can exist.
- **The fleet gauges are computed from MongoDB on scrape, throttled**
  (ADR-0029, `FleetGaugeRefresher`): the staleness cutoff is rendered as a
  string (above); a never-seen server (`last_seen_at` absent) counts as
  **stale** because BSON sorts missing below any string; collector
  liveness is `max(last_seen_at)`, never `min`; a retired collector's
  label set is cleared each refresh; `servers_partial` ignores a field
  unread on *every* one of a collector's servers. **`Manager.last_run`
  survives `upsert`** because that is a `$set`, not a replace — keep it so.
  **A server is replaced whole, so every writer must be a revision CAS** (ADR-0044): ingest
  once did a blind `replace_one` and silently overwrote maintenance/reservation/membership
  writes made mid-run. `ingest` now uses `upsert_with_revision_check` and retries (3 attempts);
  a new writer of a server document does the same, never a bare `upsert`.
  **Ingest skips a server whose content did not change** and only `touch_seen`s its "last
  confirmed" stamps (`revision`/`updated_at` stay): a new per-run timestamp added to
  `_build_server` must join `ingest._VOLATILE_TOP_LEVEL` / `_stable_view`, or every server
  looks changed and the guard test `test_ingest_skip_unchanged` fails. A **live reading** (PSU/GPU
  watts, GPU temperature) must also be refreshed in `_seen_fields`, or it goes stale; the fake fleet
  is deterministic so the guard cannot see it, and `ingest.completed.top_changed_paths` names the culprit.
  **`duplicate_name_groups`/`_servers`** (2026-09-16) are one more facet
  in the same `$facet` pipeline — `$group` by `name`, `$match` on
  `count > 1` — deliberately unlabeled like `servers_in_maintenance`,
  since a name collision has no dimension worth breaking out yet.
  **`membership_runs`** (2026-09-24) is a separate collection, not part of
  `fleet_snapshot`'s `$facet` — one small document per `kind:reported_by`
  (`MongoMembershipRunRepository`, keyed that way so a `nodes` cluster and
  an `agents` MCE sharing a name cannot collide), `$set` on every real
  `tools.collect_openshift` run, read via a plain `list_all()` the same
  way `ManagerSource` is.
- **`Manager` carries only what is read**: five never-written fields and
  an index on one were removed 2026-09-13; the index is in
  `RETIRED_INDEXES`.
- **`OpenShiftLifecycle.previous_reporter`/`.claim_changed_at`/`.contested_with`/
  `.agent_uid`/`.previous_agent_uid`** (ADR-0041) default `None`, so older documents decode unchanged.
- **`OpenShiftLifecycle.reported_name` and `MembershipRun.matched_by_serial`/
  `.unresolved`** (ADR-0036, 2026-09-27) all default (`None`/`0`), so a
  document or run record written before this field existed decodes
  unchanged — the same "narrowing/extending a persisted shape needs a
  default, not a migration" rule this file already states above.
- **`confs` belongs to another writer** (ADR-0061): Server Scan only reads it (the fake seeder's
  `upsert_many`, a whole-document replace, is the one write). Every `find` projects `{"_id": 0}` and looks up by the `conf_id`
  *field*; its index stays non-unique and goes through `_create_foreign_indexes` (never the
  drop-and-recreate path, never fatal: a writer's own unique index must survive); vocabulary fields stay plain strings. A shape change from the
  writer surfaces as `unreadable` ids, not a 500 on the list.
- **A `Server` field only an operator writes must be carried forward in `IngestService._build_server`** (ADR-0074: `zone`, `conf_type_override`, as `reservation` and `aci` are), or the next collector run wipes it; a derived one (`conf_type`) is part of `_stable_view`, so its first run after an upgrade writes every document once. A new `FILTER_FIELDS` entry needs an index ending in `name_normalized, _id`, a `_ROW_PROJECTION` key if the inventory shows it, and `unassigned` handling in `build_filter_query` when it can be null.
- **`switch_pair_zones` (ADR-0075) is keyed by `_id`, the two normalized names sorted and joined by `|`** (`normalize_switch_pair`, `pair_key`): a write is an upsert, so there is no unique index, and a caller must normalize before building the id. `updated_at` is an ISO string like every datetime.
