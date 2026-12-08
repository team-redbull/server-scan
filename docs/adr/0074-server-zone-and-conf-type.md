# ADR-0074: A server's zone (set by an admin) and conf type (read from the name, overridable)

**Status:** Accepted, implemented 2026-12-06.

## Context

The operator wants to filter the fleet by availability zone (`az1`, `az2`, `az3`) and by conf type (`c203`,
`c2`, `c2.1`: the hardware configuration a server was built to). Nothing a collector reads carries either, so
neither can come from a vendor API. Real names carry the conf type: `ocp-c2-mtl-nyc-<serial>`,
`ocp-c206-mtl-tlv-<serial>`, `ocp-c2.1-mtl-<site>-<serial>`. For now only an admin can set a zone; there is
no rule to derive it. Confs (ADR-0061) are still not linked to servers, and this does not link them.

## Decision

1. **Three new `Server` fields:** `zone` (`str | None`), `conf_type` (`str | None`, the effective value, the one
   filtered on) and `conf_type_override` (`str | None`, the admin's own). All three are `None` until something sets
   them; an existing document loads unchanged. `zone` is a plain string validated against
   `app.domain.value_objects.placement.ZONES`, the one list to edit when a zone is added (the frontend's `ZONES` in
   `api/sites.ts` must follow; zones a fleet already carries are shown regardless).
2. **A zone is only ever written by an admin.** `PUT /api/v1/servers/{id}/zone` takes `{"zone": "az1"|"az2"|"az3"|null}`
   (null clears it; anything else is a 422). Ingest **carries it forward** like `reservation` and `aci`; a collector,
   the rename sweep and the seed pass of a provider never set it.
3. **A conf type is read from the name on every ingest unless an admin overrode it** (`parse_conf_type`): `c`, digits,
   at most one `.digits` and at most one trailing letter (`c2.2d`, `c206d`; updated 2026-12-08: the letter is part of the
   conf type, so `c2.2d` is not `c2.2`), standing alone in the name (so `abc2031` and `c2xx` are not
   one, and `c2.1.3` is not one; an FQDN's `c203.example.com` is `c203`). No match or two different matches is `None`,
   the rule a site follows. `PUT /api/v1/servers/{id}/conf-type` takes `{"conf_type": "c203"|"c2.1"|...|null}` (stored
   lowercase; a malformed value is a 422); `null` removes the override and the name speaks again. **The override is a
   separate field because the name is re-read every run**: one field would be overwritten by the next collection.
4. **Both writes are admin only** (`require_admin`; a personal token is never admin, so 403), revision-checked, audited
   (`SERVER_ZONE_CHANGED` with `before`/`after`; `SERVER_CONF_TYPE_CHANGED` with `before`/`after`/`override`) and clear
   the detail and list caches. Setting the value a server already has changes and records nothing.
5. **Both are `GET /servers` filters** (`zone`, `conf_type`, each with `unassigned` for none), have an index
   `(field, name_normalized, _id)` like every `FILTER_FIELDS` entry, are on `ServerSummary`, `ServerRow` and
   `ServerDetail` (the detail also returns `conf_type_override`), and are two inventory dropdowns (Zone, Conf type) with
   counts and an Unassigned option, shown on the detail Overview and in the XLSX export. No edit control in the UI yet.
6. **Fake data** (convention 10): `tools.seed_inventory` assigns about two thirds of the fleet a zone in its second pass
   (`fake.placement`, deterministic by server id), names every third `upi`-shaped server with a conf token chosen by index
   (no random draw, so the seeded figures do not move), and gives about 3 % an override `c300`.

## Consequences

- A rename that adds, changes or removes the token moves `conf_type` on the next collection (unless overridden); a
  server whose name has two different tokens, such as a serial that itself looks like `c12`, has no conf type: set one.
- Existing documents have both fields empty until an admin sets a zone; `conf_type` fills in on the next collector run.
- The 422 handler no longer fails on a validator's `ValueError` in the error context (it returned a 500).
- There is no per-server history of a zone beyond the audit trail.
- The first collector run after upgrading rewrites every document once (the new keys are absent, so skip-unchanged cannot
  apply, ADR-0044); the run after it only touches `last_seen_at`. Until a manager's first run, `?conf_type=` misses its old
  documents and `conf_type=unassigned` matches them.
- **A new document starts with no zone and no override.** When the ATEN serial (ADR-0016, 2026-12-06) mints a new document
  for a host, the admin-set zone, override, maintenance and reservation stay on the old one: re-apply the zone and override
  to the new document before deleting the old one.
- Rolling back to an image older than this one: its audit-event decoder does not know `SERVER_ZONE_CHANGED` or
  `SERVER_CONF_TYPE_CHANGED`, so a read of the events after an admin set a zone can fail. Server documents still load.
- A serial in the name that itself looks like a conf type (`...-C12`) makes the name ambiguous; set the conf type by hand.
