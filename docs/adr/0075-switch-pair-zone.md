# ADR-0075: A pair of switches (leaves or fabric interconnects) maps to a zone, kept in Mongo

**Status:** Accepted, implemented 2026-12-06.

## Context

The operator wants to ask "which zone are `leaf-1140` and `leaf-1141` in?" and get `az1`. A server's zone
(ADR-0074) is set per server by an admin; nothing ties a switch to a zone, and the weekly ACI job (ADR-0073) only
records which leaves a server's NICs sit on. A zone is a property of the switch pair (the two leaves a rack's
servers dual-home to, or a Cisco FI-A/FI-B pair), so it is stored once per pair, not derived from servers (which
only know a zone once an admin has set it, and could disagree).

## Decision

1. **A new collection, `switch_pair_zones`**, one document per pair: `_id` = the two names lowercased, stripped and
   sorted, joined by `|` (`leaf-1140|leaf-1141`), plus `switches` (the same two names), `zone`, `updated_at` (ISO
   string) and `updated_by`. The id makes a pair unique whatever order or case a caller used, so no unique index is
   needed. The name is whatever the operator calls the switch (a leaf's ACI name, `Leaf-127-F1-P1-R2-U14`, or an FI):
   matching is exact on the normalized text, never a prefix or substring.
2. **`GET /api/v1/switch-pairs/zone?switch=<a>&switch=<b>`** (any signed-in caller) answers `{switches, zone}`, or
   404 `NOT_FOUND` for a pair nobody mapped, 422 for one name, three, a blank or the same switch twice.
3. **`PUT /api/v1/switch-pairs/zone`** (admin) takes `{"switches": [a, b], "zone": "az1"}`, validates the zone against
   `ZONES` (ADR-0074's list, so one place to edit), replaces an earlier zone and answers the same body.
   **`DELETE`** takes the same query as the GET (admin; 404 if unmapped). Both are audited
   (`SWITCH_PAIR_ZONE_SET` with `before`/`after`, `SWITCH_PAIR_ZONE_REMOVED` with `before`; `server_id` is null and the
   switches are in `data`); setting the zone a pair already has records nothing.
4. **Nothing reads this collection yet**: a server's `zone` is not derived from it. Joining the two (a server whose
   leaves map to `az1` getting `az1`) is a separate decision, because a server's two leaves may disagree.
5. Fake data (convention 10): `tools.seed_inventory` maps every pair of leaves the seeded servers sit on
   (`fake.placement.zone_for_pair`, deterministic).

## Consequences

- A mistyped name is a different pair: the PUT does not check that a switch exists, since the fleet has no switch
  inventory (ACI names come from the weekly job and FIs from UCS). The audit trail shows who set what.
- The collection is small (tens to a few hundred pairs), unindexed beyond `_id`, uncached and unpaginated; there is no
  list endpoint, only a lookup by pair.
- A rollback to an older image cannot decode the two new event types in the events list (as with ADR-0074's).
