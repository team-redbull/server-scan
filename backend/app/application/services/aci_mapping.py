"""The weekly ACI leaf-port map of every Dell server (ADR-0073).

Owns exactly one field, `Server.aci`, written with a revision CAS and only when its content
changed; ingest carries it forward. A server excluded, with no site in the fabric map, or whose
iDRAC could not be read keeps its stored `aci` untouched: a failed read is never "uncabled".
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

import structlog
from pydantic import TypeAdapter

from app.domain.models.aci import ServerAci
from app.domain.models.audit_event import Actor, ActorType, EventType
from app.domain.models.server import Server
from app.domain.services.aci import (
    NO_LINK,
    UNREAD,
    InterfaceInfo,
    InterfaceKind,
    LeafPort,
    LookupKind,
    SwitchConnection,
    SwitchReading,
    build_nic,
    change_summary,
    content_view,
    interface_arg,
    is_excluded,
    leaf_dn,
    mac_candidates,
    mac_is_due,
    normalize_mac,
)
from app.utils.timeutil import utcnow

logger = structlog.get_logger(__name__)

ACI_ACTOR = Actor(type=ActorType.SYSTEM, id="aci")
_DATETIME = TypeAdapter(datetime)
_PROGRESS_EVERY = 25
_ERROR_KINDS = frozenset({"site", "write", "redfish"})
_MAX_ATTEMPTS = 3
_INTERFACE_CONCURRENCY = 4


class AciRepository(Protocol):
    """The server-collection calls the job needs."""

    async def aci_targets(self) -> list[dict[str, Any]]:
        """Every Dell server's projection."""
        ...

    async def set_aci(self, server_id: str, aci: dict[str, Any], *, expected_revision: int) -> bool:
        """CAS-write one server's `aci`."""
        ...

    async def get_by_id(self, server_id: str) -> Server | None:
        """Re-read one server after a conflict."""
        ...


class AciCache(Protocol):
    """The MAC and interface caches."""

    async def mac_map(self) -> dict[str, tuple[str, str, str]]:
        """Every cached MAC resolution: (leaf, port, resolved_at)."""
        ...

    async def put_mac(self, key: str, leaf: str, port: str) -> None:
        """Remember one MAC."""
        ...

    async def delete_mac(self, key: str) -> None:
        """Forget one MAC."""
        ...

    async def interface_map(self, max_age: timedelta) -> dict[str, dict[str, Any]]:
        """Fresh interface entries."""
        ...

    async def put_interface(self, key: str, data: dict[str, Any]) -> None:
        """Remember one port's enrichment."""
        ...


class AciFabric(Protocol):
    """The BCS calls."""

    async def leaf_port(self, fabric: str, mac: str) -> LeafPort:
        """Resolve one MAC (rate-limited)."""
        ...

    async def interface_info(self, fabric: str, leaf_dn: str, interface: str) -> InterfaceInfo:
        """Read one port's enrichment."""
        ...


class SwitchReader(Protocol):
    """The iDRAC call."""

    async def read(self, host: str) -> SwitchReading:
        """Read one iDRAC; a failure is returned, never raised."""
        ...


class AuditRecorder(Protocol):
    """The audit trail."""

    async def record(
        self,
        event_type: EventType,
        *,
        actor: Actor,
        server_id: str | None = None,
        server_name: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        """Record one event."""
        ...


@dataclass(frozen=True, slots=True)
class AciConfig:
    """
    The job's settings, parsed.

    Attributes:
        site_fabric (Mapping[str, str]): Lowercased site code -> ACI fabric name.
        exclude (list[str]): Lowercased names or name substrings to leave out.
        mac_fixups (Mapping[str, str]): Corrupted MAC -> true MAC, normalized.
        idrac_concurrency (int): iDRACs read at once.
        interface_max_age (timedelta): The interface cache's time to live.
        mac_max_age (timedelta): The longest a cached MAC resolution is trusted unverified.
        lookup_budget_seconds (float): Wall clock for rate-limited lookups; the rest wait a week.
        dry_run (bool): Read and resolve, but write nothing (caches included).
    """

    site_fabric: Mapping[str, str]
    exclude: list[str] = field(default_factory=list)
    mac_fixups: Mapping[str, str] = field(default_factory=dict)
    idrac_concurrency: int = 16
    interface_max_age: timedelta = timedelta(days=1)
    mac_max_age: timedelta = timedelta(days=90)
    lookup_budget_seconds: float = 36000.0
    dry_run: bool = False


@dataclass(slots=True)
class AciRunSummary:
    """
    What one run did; `errors` is the per-run error log the operator reads.

    Attributes:
        servers (int): Dell servers in the inventory.
        excluded (int): Left out by `INVENTORY_ACI_EXCLUDE_SERVERS`.
        scanned (int): Whose iDRAC was read.
        nic_rows (int): NICs with a link across them.
        redfish_failures (int): iDRAC reads that failed.
        unmapped_site (int): Skipped because their site is not in the fabric map.
        no_bmc (int): Skipped for having no BMC host.
        mac_cache_hits (int): MACs answered from the cache.
        mac_lookups (int): MACs sent to BCS.
        mac_misses (int): MACs the fabric does not know.
        mac_skipped (int): Lookups skipped (429 on every account, budget, transport).
        stale_skipped (int): Link-down NICs not looked up.
        interface_cached (int): Ports answered from the cache.
        interface_fetched (int): Ports read from BCS.
        written (int): Servers whose `aci` was written (or would be, in a dry run).
        unchanged (int): Servers whose `aci` content was already current.
        conflicts (int): Servers still changing after every CAS attempt.
        seconds (int): The run's wall clock.
        mac_reverified (int): Cached MACs looked up again (old, or their port errored).
        mac_moved (int): Of those, now on another leaf or port, or unknown to the fabric.
        errors (list[str]): One line per problem.
    """

    servers: int = 0
    excluded: int = 0
    scanned: int = 0
    nic_rows: int = 0
    redfish_failures: int = 0
    unmapped_site: int = 0
    no_bmc: int = 0
    mac_cache_hits: int = 0
    mac_lookups: int = 0
    mac_misses: int = 0
    mac_skipped: int = 0
    stale_skipped: int = 0
    interface_cached: int = 0
    interface_fetched: int = 0
    written: int = 0
    unchanged: int = 0
    conflicts: int = 0
    seconds: int = 0
    mac_reverified: int = 0
    mac_moved: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Target:
    """
    One Dell server this run will read.

    Attributes:
        doc (dict[str, Any]): Its projection.
        fabric (str): Its ACI fabric.
        connections (list[SwitchConnection]): The iDRAC's reading, once read.
    """

    doc: dict[str, Any]
    fabric: str
    connections: list[SwitchConnection] = field(default_factory=list)


def _name(doc: dict[str, Any]) -> str:
    """
    A server's name for log lines, its id when it has none.

    Args:
        doc (dict[str, Any]): Its projection.

    Returns:
        str: The name or the id.
    """
    return str(doc.get("name") or doc["_id"])


class AciMappingService:
    """Runs one pass: iDRAC reads, MAC lookups, port enrichment, then the CAS writes."""

    def __init__(
        self,
        *,
        repo: AciRepository,
        cache: AciCache,
        fabric: AciFabric,
        reader: SwitchReader,
        audit: AuditRecorder,
        config: AciConfig,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Wire the job's collaborators. No I/O happens here.

        Args:
            repo (AciRepository): The servers collection.
            cache (AciCache): The MAC and interface caches.
            fabric (AciFabric): The BCS client.
            reader (SwitchReader): The iDRAC reader.
            audit (AuditRecorder): The audit trail.
            config (AciConfig): The parsed settings.
            clock (Callable[[], float]): Monotonic clock for the lookup budget, a test seam.
        """
        self._repo = repo
        self._cache = cache
        self._fabric = fabric
        self._reader = reader
        self._audit = audit
        self._config = config
        self._clock = clock

    def _error(self, summary: AciRunSummary, kind: str, name: str, detail: str) -> None:
        """
        Log one problem and add it to the run's error list.

        Args:
            summary (AciRunSummary): The run's summary.
            kind (str): A category; `site`, `redfish` and `write` log at ERROR, the rest WARNING.
            name (str): The server, or the MAC for a lookup.
            detail (str): What went wrong.
        """
        summary.errors.append(f"[{kind}] {name}: {detail}")
        log = logger.error if kind in _ERROR_KINDS else logger.warning
        log("aci.server_error", kind=kind, name=name, detail=detail)

    def _select(self, docs: list[dict[str, Any]], summary: AciRunSummary) -> list[_Target]:
        """
        The servers to read: not excluded, with a BMC host and a mapped site.

        Args:
            docs (list[dict[str, Any]]): Every Dell server's projection.
            summary (AciRunSummary): Counted into.

        Returns:
            list[_Target]: The servers to scan.
        """
        targets: list[_Target] = []
        for doc in docs:
            name = _name(doc)
            if is_excluded(name, self._config.exclude):
                summary.excluded += 1
                continue
            host = ((doc.get("network") or {}).get("bmc") or {}).get("host")
            if not host:
                summary.no_bmc += 1
                self._error(summary, "bmc", name, "no BMC host; nothing to scan")
                continue
            site = str(doc.get("site_id") or "")
            fabric = self._config.site_fabric.get(site.lower())
            if fabric is None:
                summary.unmapped_site += 1
                self._error(
                    summary,
                    "site",
                    name,
                    f"site {site or '(none)'!r} is not in INVENTORY_ACI_SITE_FABRIC_MAP; skipped",
                )
                continue
            targets.append(_Target(doc=doc, fabric=fabric))
        return targets

    async def _read_switches(self, targets: list[_Target], summary: AciRunSummary) -> list[_Target]:
        """
        Read every target's iDRAC, a bounded number at once.

        Args:
            targets (list[_Target]): The servers to read.
            summary (AciRunSummary): Counted into.

        Returns:
            list[_Target]: Those whose iDRAC answered; the rest keep their stored `aci`.
        """
        gate = asyncio.Semaphore(self._config.idrac_concurrency)

        async def one(target: _Target) -> tuple[_Target, SwitchReading]:
            async with gate:
                host = target.doc["network"]["bmc"]["host"]
                try:
                    return target, await self._reader.read(host)
                except Exception as exc:  # one iDRAC never aborts the run (ADR-0062)
                    return target, SwitchReading(None, f"{type(exc).__name__}: {exc}")

        read: list[_Target] = []
        for target, reading in await asyncio.gather(*(one(t) for t in targets)):
            if reading.connections is None:
                summary.redfish_failures += 1
                self._error(summary, "redfish", _name(target.doc), str(reading.error))
                continue
            target.connections = reading.connections
            read.append(target)
        summary.scanned = len(read)
        return read

    async def _resolve_macs(
        self, targets: list[_Target], summary: AciRunSummary, deadline: float
    ) -> tuple[dict[tuple[str, str], LeafPort], dict[tuple[str, str], str]]:
        """
        Resolve every switch-port MAC: cache first, then paced BCS lookups within the budget.

        Args:
            targets (list[_Target]): The servers whose iDRAC answered.
            summary (AciRunSummary): Counted into.
            deadline (float): Monotonic time after which no lookup starts.

        Returns:
            tuple: (fabric, normalized MAC) -> answer, a link-down NIC with no cached answer
                absent; and the keys answered from cache and not verified -> their cached MAC.
        """
        cached = await self._cache.mac_map()
        results: dict[tuple[str, str], LeafPort] = {}
        pending: dict[tuple[str, str], list[str]] = {}
        unverified: dict[tuple[str, str], str] = {}
        due: dict[tuple[str, str], str] = {}
        now = utcnow()
        for target in targets:
            for conn in target.connections:
                if conn.switch_mac in (NO_LINK, UNREAD):
                    continue
                key = (target.fabric, normalize_mac(conn.switch_mac))
                if key in results or key in pending:
                    continue
                candidates = mac_candidates(conn.switch_mac, self._config.mac_fixups)
                if not candidates:
                    results[key] = LeafPort(
                        LookupKind.MISS,
                        detail=f"the iDRAC reported an unusable MAC {conn.switch_mac!r}; "
                        "add an INVENTORY_ACI_MAC_FIXUPS entry",
                    )
                    continue
                hit = next((c for c in candidates if f"{target.fabric}|{c}" in cached), None)
                if hit is not None:
                    cache_key = f"{target.fabric}|{hit}"
                    leaf, port, resolved_at = cached[cache_key]
                    results[key] = LeafPort(LookupKind.RESOLVED, leaf=leaf, port=port)
                    summary.mac_cache_hits += 1
                    if conn.stale:
                        continue
                    unverified[key] = hit
                    if mac_is_due(cache_key, resolved_at, now, self._config.mac_max_age):
                        due[key] = hit
                elif conn.stale:
                    summary.stale_skipped += 1
                else:
                    pending[key] = candidates
        logger.info("aci.mac_lookups_planned", to_look_up=len(pending), from_cache=len(results))
        started = self._clock()
        for done, ((fabric, mac), candidates) in enumerate(pending.items(), start=1):
            if self._clock() >= deadline:
                results[(fabric, mac)] = LeafPort(LookupKind.SKIPPED, detail="lookup budget spent")
                summary.mac_skipped += 1
                continue
            answer = await self._lookup(fabric, mac, candidates, summary)
            results[(fabric, mac)] = answer
            logger.debug(
                "aci.mac_looked_up",
                fabric=fabric,
                mac=mac,
                result=answer.kind.value,
                leaf=answer.leaf,
                port=answer.port,
                detail=answer.detail,
            )
            if done % _PROGRESS_EVERY == 0 or done == len(pending):
                elapsed = self._clock() - started
                logger.info(
                    "aci.mac_lookup_progress",
                    done=done,
                    total=len(pending),
                    misses=summary.mac_misses,
                    skipped=summary.mac_skipped,
                    elapsed_seconds=round(elapsed),
                    eta_seconds=round(elapsed / done * (len(pending) - done)),
                    budget_left_seconds=max(0, round(deadline - self._clock())),
                )
        if summary.mac_skipped:
            logger.warning(
                "aci.mac_lookups_skipped",
                skipped=summary.mac_skipped,
                reason="budget spent or every BCS account rate-limited; kept last known, next run",
            )
        # Never-seen MACs went first: they have no answer at all, an old entry still has one.
        await self._reverify(due, results, summary, deadline)
        for key in due:
            unverified.pop(key, None)
        return results, unverified

    async def _reverify(
        self,
        keys: Mapping[tuple[str, str], str],
        results: dict[tuple[str, str], LeafPort],
        summary: AciRunSummary,
        deadline: float,
    ) -> set[tuple[str, str]]:
        """
        Look cached MACs up again; a skipped lookup keeps the cached answer.

        Args:
            keys (Mapping[tuple[str, str], str]): (fabric, reported MAC) -> the cached MAC.
            results (dict[tuple[str, str], LeafPort]): Updated in place with changed answers.
            summary (AciRunSummary): Counted into.
            deadline (float): Monotonic time after which no lookup starts.

        Returns:
            set[tuple[str, str]]: The keys whose answer changed.
        """
        moved: set[tuple[str, str]] = set()
        if keys:
            logger.info("aci.mac_reverify_planned", to_verify=len(keys))
        for done, ((fabric, mac), used) in enumerate(keys.items(), start=1):
            if self._clock() >= deadline:
                logger.warning("aci.mac_reverify_stopped", left=len(keys) - done + 1)
                break
            answer = await self._lookup(fabric, used, [used], summary)
            logger.debug(
                "aci.mac_looked_up",
                fabric=fabric,
                mac=used,
                result=answer.kind.value,
                leaf=answer.leaf,
                port=answer.port,
                detail=answer.detail,
            )
            if done % _PROGRESS_EVERY == 0:
                logger.info("aci.mac_reverify_progress", done=done, total=len(keys))
            if answer.kind is LookupKind.SKIPPED:
                continue
            summary.mac_reverified += 1
            old = results[(fabric, mac)]
            if answer.kind is LookupKind.RESOLVED and (answer.leaf, answer.port) == (
                old.leaf,
                old.port,
            ):
                continue
            summary.mac_moved += 1
            logger.warning(
                "aci.mac_cache_changed",
                fabric=fabric,
                mac=used,
                old_leaf=old.leaf,
                old_port=old.port,
                new_leaf=answer.leaf,
                new_port=answer.port,
            )
            results[(fabric, mac)] = answer
            moved.add((fabric, mac))
            if answer.kind is LookupKind.MISS and not self._config.dry_run:
                try:
                    await self._cache.delete_mac(f"{fabric}|{used}")
                except Exception as exc:  # a stale cache entry, never a lost run
                    self._error(summary, "cache", used, f"{type(exc).__name__}: {exc}")
        return moved

    async def _lookup(
        self, fabric: str, mac: str, candidates: list[str], summary: AciRunSummary
    ) -> LeafPort:
        """
        Try each candidate MAC until one resolves; cache the hit at once (the resume point).

        Args:
            fabric (str): The fabric.
            mac (str): The MAC as the iDRAC reported it, normalized.
            candidates (list[str]): What to try, in order.
            summary (AciRunSummary): Counted into.

        Returns:
            LeafPort: The answer.
        """
        answer = LeafPort(LookupKind.SKIPPED, detail="not looked up")
        for candidate in candidates:
            summary.mac_lookups += 1
            answer = await self._fabric.leaf_port(fabric, candidate)
            if answer.kind is LookupKind.RESOLVED:
                if candidate != mac:
                    logger.info("aci.mac_fixed", reported=mac, used=candidate, leaf=answer.leaf)
                if not self._config.dry_run and answer.leaf and answer.port:
                    try:
                        await self._cache.put_mac(f"{fabric}|{candidate}", answer.leaf, answer.port)
                    except Exception as exc:  # a lost cache entry, never a lost run
                        self._error(summary, "cache", mac, f"{type(exc).__name__}: {exc}")
                return answer
            if answer.kind is LookupKind.SKIPPED:
                summary.mac_skipped += 1
                self._error(summary, "mac", mac, f"lookup skipped on {fabric}: {answer.detail}")
                return answer
        summary.mac_misses += 1
        self._error(summary, "mac", mac, f"not found on {fabric}: {answer.detail}")
        return answer

    async def _interfaces(
        self, macs: dict[tuple[str, str], LeafPort], summary: AciRunSummary, deadline: float
    ) -> dict[tuple[str, str, str], InterfaceInfo]:
        """
        Read every resolved port's enrichment: cache first, then BCS (not rate-limited).

        Args:
            macs (dict[tuple[str, str], LeafPort]): The MAC answers.
            summary (AciRunSummary): Counted into.
            deadline (float): Monotonic time after which a port is not read (kept as last known).

        Returns:
            dict[tuple[str, str, str], InterfaceInfo]: (fabric, leaf, port) -> answer.
        """
        cached = await self._cache.interface_map(self._config.interface_max_age)
        wanted = {
            (fabric, answer.leaf, answer.port)
            for (fabric, _), answer in macs.items()
            if answer.kind is LookupKind.RESOLVED and answer.leaf and answer.port
        }
        results: dict[tuple[str, str, str], InterfaceInfo] = {}
        gate = asyncio.Semaphore(_INTERFACE_CONCURRENCY)

        async def one(fabric: str, leaf: str, port: str) -> None:
            dn = leaf_dn(leaf)
            if dn is None:
                results[(fabric, leaf, port)] = InterfaceInfo(
                    InterfaceKind.ERROR, {}, f"no node id in leaf name {leaf!r}"
                )
                return
            key = f"{fabric}|{dn}|{interface_arg(port)}"
            if key in cached:
                summary.interface_cached += 1
                results[(fabric, leaf, port)] = InterfaceInfo(InterfaceKind.OK, cached[key])
                return
            async with gate:
                if self._clock() >= deadline:
                    results[(fabric, leaf, port)] = InterfaceInfo(
                        InterfaceKind.FAILED, {}, "lookup budget spent"
                    )
                    return
                info = await self._fabric.interface_info(fabric, dn, interface_arg(port))
            summary.interface_fetched += 1
            results[(fabric, leaf, port)] = info
            if info.kind is InterfaceKind.OK and not self._config.dry_run:
                try:
                    await self._cache.put_interface(key, info.data)
                except Exception as exc:  # a lost cache entry, never a lost run
                    self._error(summary, "cache", key, f"{type(exc).__name__}: {exc}")

        await asyncio.gather(*(one(*port) for port in sorted(wanted)))
        return results

    def _build(
        self,
        target: _Target,
        stored: ServerAci | None,
        macs: dict[tuple[str, str], LeafPort],
        interfaces: dict[tuple[str, str, str], InterfaceInfo],
    ) -> ServerAci:
        """
        One server's new `aci`, merged over what it holds.

        Args:
            target (_Target): The server and its iDRAC reading.
            stored (ServerAci | None): Its stored section, the last-known data.
            macs (dict[tuple[str, str], LeafPort]): The MAC answers.
            interfaces (dict[tuple[str, str, str], InterfaceInfo]): The port answers.

        Returns:
            ServerAci: The section this run found.
        """
        previous = {nic.nic_fqdd: nic for nic in stored.nics} if stored else {}
        nics = []
        for conn in target.connections:
            if conn.switch_mac == NO_LINK:
                continue
            lookup = macs.get((target.fabric, normalize_mac(conn.switch_mac)))
            info = None
            if lookup is not None and lookup.kind is LookupKind.RESOLVED:
                info = interfaces.get((target.fabric, lookup.leaf or "", lookup.port or ""))
            nics.append(build_nic(conn, lookup, info, previous.get(conn.fqdd)))
        observed_at = _DATETIME.dump_python(utcnow(), mode="json")
        return ServerAci(observed_at=observed_at, fabric=target.fabric, nics=nics)

    async def _write(
        self,
        target: _Target,
        macs: dict[tuple[str, str], LeafPort],
        interfaces: dict[tuple[str, str, str], InterfaceInfo],
        summary: AciRunSummary,
    ) -> None:
        """
        Build, CAS-write and audit one server's `aci`, unless its content is unchanged.

        On a conflict the section is rebuilt over the fresh stored one, so a newer write is never
        overwritten with a merge made from stale data.

        Args:
            target (_Target): The server.
            macs (dict[tuple[str, str], LeafPort]): The MAC answers.
            interfaces (dict[tuple[str, str, str], InterfaceInfo]): The port answers.
            summary (AciRunSummary): Counted into.
        """
        name = _name(target.doc)
        server_id = target.doc["_id"]
        raw = target.doc.get("aci")
        stored = ServerAci.model_validate(raw) if raw else None
        revision = int(target.doc.get("revision", 0))
        for _ in range(_MAX_ATTEMPTS):
            new = self._build(target, stored, macs, interfaces)
            if content_view(stored) == content_view(new):
                summary.unchanged += 1
                logger.debug("aci.server_unchanged", server=name, nics=len(new.nics))
                return
            change = change_summary(stored, new)
            if self._config.dry_run:
                summary.written += 1
                logger.info("aci.server_would_write", server=name, **change)
                return
            if await self._repo.set_aci(
                server_id, new.model_dump(mode="json"), expected_revision=revision
            ):
                summary.written += 1
                logger.info("aci.server_written", server=name, **change)
                await self._audit.record(
                    EventType.ACI_CHANGED,
                    actor=ACI_ACTOR,
                    server_id=server_id,
                    server_name=name,
                    data=change,
                )
                return
            logger.info("aci.server_write_conflict", server=name, expected_revision=revision)
            fresh = await self._repo.get_by_id(server_id)
            if fresh is None:
                self._error(summary, "write", name, "the server was deleted during the run")
                return
            stored, revision = fresh.aci, fresh.revision
        summary.conflicts += 1
        self._error(summary, "write", name, "still changing after every attempt; next run")

    async def run(self) -> AciRunSummary:
        """
        One full pass over the Dell fleet; one server's failure never stops the others.

        Returns:
            AciRunSummary: The counts and the error log.
        """
        started = self._clock()
        deadline = started + self._config.lookup_budget_seconds
        summary = AciRunSummary()
        docs = await self._repo.aci_targets()
        summary.servers = len(docs)
        logger.info(
            "aci.run_started",
            dell_servers=len(docs),
            mapped_sites=sorted(self._config.site_fabric),
            fabrics=sorted(set(self._config.site_fabric.values())),
            exclude=self._config.exclude,
            mac_fixups=len(self._config.mac_fixups),
            idrac_concurrency=self._config.idrac_concurrency,
            lookup_budget_seconds=self._config.lookup_budget_seconds,
            dry_run=self._config.dry_run,
        )
        selected = self._select(docs, summary)
        logger.info(
            "aci.phase_selected",
            to_scan=len(selected),
            excluded=summary.excluded,
            unmapped_site=summary.unmapped_site,
            no_bmc=summary.no_bmc,
        )
        phase = self._clock()
        targets = await self._read_switches(selected, summary)
        summary.nic_rows = sum(
            1 for t in targets for c in t.connections if c.switch_mac not in (NO_LINK, UNREAD)
        )
        logger.info(
            "aci.phase_idrac_done",
            scanned=summary.scanned,
            redfish_failures=summary.redfish_failures,
            nics_with_link=summary.nic_rows,
            seconds=round(self._clock() - phase),
        )
        phase = self._clock()
        macs, unverified = await self._resolve_macs(targets, summary, deadline)
        logger.info(
            "aci.phase_macs_done",
            cache_hits=summary.mac_cache_hits,
            lookups=summary.mac_lookups,
            misses=summary.mac_misses,
            skipped=summary.mac_skipped,
            stale_not_looked_up=summary.stale_skipped,
            seconds=round(self._clock() - phase),
        )
        phase = self._clock()
        interfaces = await self._interfaces(macs, summary, deadline)
        # A port that errors may mean the leaf was renamed or moved: ask where its MAC is now.
        suspect = {
            (fabric, mac): used
            for (fabric, mac), used in unverified.items()
            if (
                found := interfaces.get(
                    (fabric, macs[(fabric, mac)].leaf or "", macs[(fabric, mac)].port or "")
                )
            )
            and found.kind is InterfaceKind.ERROR
        }
        moved = await self._reverify(suspect, macs, summary, deadline)
        if moved:
            interfaces.update(
                await self._interfaces({key: macs[key] for key in moved}, summary, deadline)
            )
        logger.info(
            "aci.phase_interfaces_done",
            cached=summary.interface_cached,
            fetched=summary.interface_fetched,
            macs_reverified=summary.mac_reverified,
            macs_moved=summary.mac_moved,
            seconds=round(self._clock() - phase),
        )
        phase = self._clock()
        for target in targets:
            try:
                await self._write(target, macs, interfaces, summary)
            except Exception as exc:  # one server never aborts the run (ADR-0062)
                logger.exception("aci.server_failed", server=_name(target.doc))
                self._error(summary, "write", _name(target.doc), f"{type(exc).__name__}: {exc}")
        logger.info(
            "aci.phase_writes_done",
            written=summary.written,
            unchanged=summary.unchanged,
            conflicts=summary.conflicts,
            seconds=round(self._clock() - phase),
        )
        summary.seconds = round(self._clock() - started)
        return summary
