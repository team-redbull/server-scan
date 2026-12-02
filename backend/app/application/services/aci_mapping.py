"""The weekly ACI leaf-port map of every Dell server (ADR-0073).

Each server is written as soon as it is resolved: fully cached ones first (several at once), then,
one at a time, those with new MACs, those with a port error, and re-checks of old cache entries.
Owns one field, `Server.aci`, written with a revision CAS and only when its content changed, then
rebuilds that server's search tokens and health; ingest carries `aci` forward. A server excluded,
with no site in the fabric map, or whose iDRAC could not be read keeps its stored `aci` untouched:
a failed read is never "uncabled".
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

import structlog
from pydantic import TypeAdapter

from app.application.services.pipeline import health_change_data, health_from_state
from app.domain.models.aci import AciNic, AciNicStatus, ServerAci
from app.domain.models.audit_event import Actor, ActorType, EventType
from app.domain.models.health_policy import HealthPolicy
from app.domain.models.server import Server
from app.domain.services.aci import (
    NO_LINK,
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
from app.domain.services.health.evaluate import HealthState
from app.domain.services.search_tokens import build_search_tokens
from app.errors import ConflictError
from app.infrastructure.aci.tuning import MAX_CACHED_SERVER_CONCURRENCY, AciTuning
from app.utils.timeutil import utcnow

logger = structlog.get_logger(__name__)

ACI_ACTOR = Actor(type=ActorType.SYSTEM, id="aci")
_DATETIME = TypeAdapter(datetime)
_PROGRESS_EVERY = 25
_ERROR_KINDS = frozenset({"site", "write", "redfish"})


class AciRepository(Protocol):
    """The server-collection calls the job needs."""

    async def aci_targets(self) -> list[dict[str, Any]]:
        """Every Dell server's projection."""
        ...

    async def upsert_with_revision_check(self, server: Server, *, expected_revision: int) -> Server:
        """Replace one server, only at that revision."""
        ...

    async def set_aci(self, server_id: str, aci: dict[str, Any], *, expected_revision: int) -> bool:
        """CAS-write one server's `aci`."""
        ...

    async def get_by_id(self, server_id: str) -> Server | None:
        """Re-read one server after a conflict."""
        ...


class AciCache(Protocol):
    """The MAC cache."""

    async def mac_map(self) -> dict[str, tuple[str, str, str]]:
        """Every cached MAC resolution: (leaf, port, resolved_at)."""
        ...

    async def put_mac(self, key: str, leaf: str, port: str) -> None:
        """Remember one MAC."""
        ...

    async def delete_mac(self, key: str) -> None:
        """Forget one MAC."""
        ...


class AciFabric(Protocol):
    """The BCS calls."""

    async def mac_location(self, fabric: str, mac: str, not_after: float) -> LeafPort:
        """Where the fabric learned a server's own MAC (rate-limited)."""
        ...

    async def leaf_port(self, fabric: str, mac: str, not_after: float) -> LeafPort:
        """Resolve one MAC (rate-limited), sending nothing at or after `not_after`."""
        ...

    async def interface_info(
        self, fabric: str, leaf_dn: str, interface: str, not_after: float
    ) -> InterfaceInfo:
        """Read one port's enrichment, retrying nothing at or after `not_after`."""
        ...


class HealthJudge(Protocol):
    """The health engine, as `HealthPolicyService` offers it."""

    async def load_policies(self) -> list[HealthPolicy]:
        """Every stored policy."""
        ...

    def evaluate_with_policies(self, server: Server, policies: list[HealthPolicy]) -> HealthState:
        """One server's verdict."""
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
        mac_max_age (timedelta): The longest a cached MAC resolution is trusted unverified.
        lookup_budget_seconds (float): Wall clock for rate-limited lookups and their waits.
        dry_run (bool): Read and resolve, but write nothing (the cache included).
    """

    site_fabric: Mapping[str, str]
    exclude: list[str] = field(default_factory=list)
    mac_fixups: Mapping[str, str] = field(default_factory=dict)
    idrac_concurrency: int = 16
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
        interface_fetched (int): Ports read from BCS.
        written (int): Servers whose `aci` was written (or would be, in a dry run).
        unchanged (int): Servers whose `aci` content was already current.
        conflicts (int): Servers still changing after every CAS attempt.
        seconds (int): The run's wall clock.
        mac_reverified (int): Cached MACs looked up again (old, or their port errored).
        mac_moved (int): Of those, now on another leaf or port, or unknown to the fabric.
        mac_not_learned (int): Server MACs `/mac_location` does not know (not installed).
        rate_limit_waits (int): Pauses taken because every account was rate-limited.
        rate_limit_wait_seconds (int): Their total length.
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
    interface_fetched: int = 0
    written: int = 0
    unchanged: int = 0
    conflicts: int = 0
    seconds: int = 0
    mac_reverified: int = 0
    mac_moved: int = 0
    mac_not_learned: int = 0
    rate_limit_waits: int = 0
    rate_limit_wait_seconds: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Target:
    """
    One Dell server this run will read.

    Attributes:
        doc (dict[str, Any]): Its projection.
        fabric (str): Its ACI fabric.
        connections (list[SwitchConnection]): The iDRAC's reading, once read.
        keys (list[tuple[str, str]]): Its linked NICs' (fabric, normalized MAC).
        counted (set[str]): The summary counters this server is already in.
        original (list[AciNic]): The NICs it held when the run started.
    """

    doc: dict[str, Any]
    fabric: str
    connections: list[SwitchConnection] = field(default_factory=list)
    keys: list[tuple[str, str]] = field(default_factory=list)
    counted: set[str] = field(default_factory=set)
    original: list[AciNic] = field(default_factory=list)

    @property
    def cabled(self) -> set[str]:
        """
        The FQDDs this server's stored `aci` already lists.

        Returns:
            set[str]: A link-down port is looked up only when it is one of these.
        """
        return {nic.nic_fqdd for nic in self.original}


class _Gate:
    """A concurrency limit whose width is asked again on every entry, so it can change mid-run."""

    def __init__(self, limit: Callable[[], int]) -> None:
        """
        Remember how to ask for the width.

        Args:
            limit (Callable[[], int]): The current width, at least 1.
        """
        self._limit = limit
        self._active = 0
        self._cond = asyncio.Condition()

    async def __aenter__(self) -> None:
        """Wait until fewer than the current width are inside, then enter."""
        async with self._cond:
            await self._cond.wait_for(lambda: self._active < max(1, self._limit()))
            self._active += 1

    async def __aexit__(self, *exc: object) -> None:
        """
        Leave and wake the waiters.

        Args:
            *exc (object): The exception, ignored.
        """
        async with self._cond:
            self._active -= 1
            self._cond.notify_all()


@dataclass(slots=True)
class _Run:
    """
    The state one pass shares between servers.

    Attributes:
        summary (AciRunSummary): Counted into.
        deadline (float): Monotonic time after which no BCS read starts.
        macs (dict): (fabric, MAC) -> answer so far; a MAC not yet answered is absent.
        pending (dict): Never-seen (fabric, MAC) still to look up -> candidate MACs.
        unverified (dict): Answered from cache and not re-checked -> the cached MAC.
        due (dict): Of those, old enough to re-check this run.
        ports (dict): (fabric, leaf, port) -> the one read of it this run.
        by_location (set): Pending keys that are a server's own MAC: asked every run, never cached.
        lookups_planned (int): How many never-seen MACs there were.
        lookups_done (int): How many have been handled.
        deferred (list[_Target]): Left unwritten until their errored ports' MACs are re-checked.
        port_gate (_Gate): Bounds concurrent interface reads, at the live width.
    """

    summary: AciRunSummary
    deadline: float
    macs: dict[tuple[str, str], LeafPort] = field(default_factory=dict)
    pending: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    unverified: dict[tuple[str, str], str] = field(default_factory=dict)
    due: dict[tuple[str, str], str] = field(default_factory=dict)
    by_location: set[tuple[str, str]] = field(default_factory=set)
    ports: dict[tuple[str, str, str], asyncio.Task[InterfaceInfo]] = field(default_factory=dict)
    lookups_planned: int = 0
    lookups_done: int = 0
    deferred: list[_Target] = field(default_factory=list)
    port_gate: _Gate = field(default_factory=lambda: _Gate(lambda: 4))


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
    """Runs one pass: every iDRAC read, then each server resolved and CAS-written in turn."""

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
        reload: Callable[[], Awaitable[bool | None]] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        health: HealthJudge | None = None,
        tuning: AciTuning | None = None,
    ) -> None:
        """
        Wire the job's collaborators. No I/O happens here.

        Args:
            repo (AciRepository): The servers collection.
            cache (AciCache): The MAC cache.
            fabric (AciFabric): The BCS client.
            reader (SwitchReader): The iDRAC reader.
            audit (AuditRecorder): The audit trail.
            config (AciConfig): The parsed settings.
            clock (Callable[[], float]): Monotonic clock for the lookup budget, a test seam.
            reload (Callable[[], Awaitable[bool | None]] | None): Picks up changed credentials,
                True when it did; awaited before each server and lookup, and while waiting.
            sleep (Callable[[float], Awaitable[None]]): Sleep, a test seam.
            health (HealthJudge | None): When given, a written server's health is judged again.
            tuning (AciTuning | None): The live-editable knobs; the built-in defaults when None.
        """
        self._tuning = tuning or AciTuning()
        self._repo = repo
        self._cache = cache
        self._fabric = fabric
        self._reader = reader
        self._audit = audit
        self._config = config
        self._clock = clock
        self._reload = reload
        self._sleep = sleep
        self._health = health
        self._policies: list[HealthPolicy] | None = None

    async def _refresh(self) -> bool:
        """
        Pick up changed credentials; a failure keeps the current ones.

        Returns:
            bool: Whether something changed.
        """
        if self._reload is None:
            return False
        try:
            return bool(await self._reload())
        except Exception:  # a reload problem never stops the run
            logger.exception("aci.credentials_reload_failed")
            return False

    async def _pause(self, seconds: float) -> None:
        """
        Wait for BCS to accept lookups again, ending early when the credentials change.

        Args:
            seconds (float): The longest to wait.
        """
        left = seconds
        while left > 0:
            step = min(left, self._tuning.credential_reload_seconds())
            await self._sleep(step)
            left -= step
            if await self._refresh():
                return

    async def _leaf_port(
        self,
        fabric: str,
        mac: str,
        summary: AciRunSummary,
        deadline: float,
        ask: Callable[[str, str, float], Awaitable[LeafPort]] | None = None,
    ) -> LeafPort:
        """
        One lookup, waiting out a rate limit on every account rather than skipping the MAC.

        Args:
            fabric (str): The fabric.
            mac (str): The MAC to send.
            summary (AciRunSummary): The waits are counted into it.
            deadline (float): Monotonic time no wait may reach past.
            ask (Callable | None): Which lookup to send; `leaf_port` by default.

        Returns:
            LeafPort: The answer; still rate-limited when the budget leaves no room to wait.
        """
        waits = 0
        while True:
            answer = await (ask or self._fabric.leaf_port)(fabric, mac, deadline)
            if not answer.rate_limited:
                return answer
            schedule = self._tuning.rate_limit_waits()
            seconds = schedule[min(waits, len(schedule) - 1)]
            left = deadline - self._clock()
            if left <= seconds:
                return answer
            waits += 1
            summary.rate_limit_waits += 1
            logger.warning(
                "aci.waiting_for_rate_limit",
                mac=mac,
                wait_seconds=seconds,
                budget_left_seconds=round(left),
                reason="every BCS account is rate-limited; the same MAC is tried again",
            )
            started = self._clock()
            await self._pause(seconds)
            summary.rate_limit_wait_seconds += round(self._clock() - started)
            if self._clock() >= deadline:  # a slow credential reload can outlast the pause
                return answer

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
            raw = doc.get("aci")
            try:
                original = ServerAci.model_validate(raw).nics if raw else []
            except ValueError:  # `_write` reports it for this server alone
                original = []
            targets.append(_Target(doc=doc, fabric=fabric, original=original))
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

    async def _plan(self, targets: list[_Target], run: _Run) -> None:
        """
        Answer what the cache can, and list what must be looked up or re-checked.

        Args:
            targets (list[_Target]): The servers whose iDRAC answered; their `keys` are set.
            run (_Run): Filled in.
        """
        cached = await self._cache.mac_map()
        now = utcnow()
        for target in targets:
            for conn in target.connections:
                if conn.lookup_mac is None:
                    continue
                key = (target.fabric, normalize_mac(conn.lookup_mac))
                if conn.server_mac is not None:
                    if conn.stale and conn.fqdd not in target.cabled:
                        continue
                    target.keys.append(key)
                    run.pending.setdefault(key, [key[1]])
                    run.by_location.add(key)
                    continue
                target.keys.append(key)
                if key in run.macs or key in run.pending:
                    continue
                candidates = mac_candidates(conn.switch_mac, self._config.mac_fixups)
                if not candidates:
                    run.macs[key] = LeafPort(
                        LookupKind.MISS,
                        detail=f"the iDRAC reported an unusable MAC {conn.switch_mac!r}; "
                        "add an INVENTORY_ACI_MAC_FIXUPS entry",
                    )
                    continue
                hit = next((c for c in candidates if f"{target.fabric}|{c}" in cached), None)
                if hit is not None:
                    cache_key = f"{target.fabric}|{hit}"
                    leaf, port, resolved_at = cached[cache_key]
                    run.macs[key] = LeafPort(LookupKind.RESOLVED, leaf=leaf, port=port)
                    run.summary.mac_cache_hits += 1
                    if conn.stale:
                        continue
                    run.unverified[key] = hit
                    if mac_is_due(cache_key, resolved_at, now, self._config.mac_max_age):
                        run.due[key] = hit
                else:
                    run.pending[key] = candidates
        run.lookups_planned = len(run.pending)

    async def _resolve(self, key: tuple[str, str], run: _Run, started: float) -> None:
        """
        Look one never-seen MAC up, unless the budget is spent. Never called concurrently.

        Args:
            key (tuple[str, str]): (fabric, reported MAC).
            run (_Run): Updated.
            started (float): When the lookups began, for the ETA.
        """
        candidates = run.pending.get(key)
        if candidates is None:
            return
        fabric, mac = key
        if self._clock() >= run.deadline:
            answer = LeafPort(LookupKind.SKIPPED, detail="lookup budget spent")
            run.summary.mac_skipped += 1
        else:
            await self._refresh()
            if key in run.by_location:
                answer = await self._locate(fabric, mac, run)
            else:
                answer = await self._lookup(fabric, mac, candidates, run)
            logger.debug(
                "aci.mac_looked_up",
                fabric=fabric,
                mac=mac,
                result=answer.kind.value,
                leaf=answer.leaf,
                port=answer.port,
                detail=answer.detail,
            )
        run.macs[key] = answer
        del run.pending[key]
        run.lookups_done += 1
        done, total = run.lookups_done, run.lookups_planned
        if done % _PROGRESS_EVERY == 0 or done == total:
            elapsed = self._clock() - started
            logger.info(
                "aci.mac_lookup_progress",
                done=done,
                total=total,
                misses=run.summary.mac_misses,
                skipped=run.summary.mac_skipped,
                servers_written=run.summary.written,
                elapsed_seconds=round(elapsed),
                eta_seconds=round(elapsed / done * (total - done)),
                budget_left_seconds=max(0, round(run.deadline - self._clock())),
            )

    async def _reverify_one(self, key: tuple[str, str], used: str, run: _Run) -> bool:
        """
        Look one cached MAC up again; a skipped lookup keeps the cached answer.

        Never called concurrently: every rate-limited lookup is in a one-at-a-time phase.

        Args:
            key (tuple[str, str]): (fabric, reported MAC).
            used (str): The cached MAC.
            run (_Run): A changed answer is stored in it.

        Returns:
            bool: Whether the answer changed.
        """
        if self._clock() >= run.deadline:
            return False
        fabric = key[0]
        summary = run.summary
        await self._refresh()
        answer = await self._lookup(fabric, used, [used], run)
        logger.debug(
            "aci.mac_looked_up",
            fabric=fabric,
            mac=used,
            result=answer.kind.value,
            leaf=answer.leaf,
            port=answer.port,
            detail=answer.detail,
        )
        if answer.kind is LookupKind.SKIPPED:
            return False
        summary.mac_reverified += 1
        old = run.macs[key]
        if answer.kind is LookupKind.RESOLVED and (answer.leaf, answer.port) == (
            old.leaf,
            old.port,
        ):
            return False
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
        run.macs[key] = answer
        if answer.kind is LookupKind.MISS and not self._config.dry_run:
            try:
                await self._cache.delete_mac(f"{fabric}|{used}")
            except Exception as exc:  # a stale cache entry, never a lost run
                self._error(summary, "cache", used, f"{type(exc).__name__}: {exc}")
        return True

    async def _lookup(self, fabric: str, mac: str, candidates: list[str], run: _Run) -> LeafPort:
        """
        Try each candidate MAC until one resolves; cache the hit at once (the resume point).

        Args:
            fabric (str): The fabric.
            mac (str): The MAC as the iDRAC reported it, normalized.
            candidates (list[str]): What to try, in order.
            run (_Run): The budget and the counters.

        Returns:
            LeafPort: The answer.
        """
        summary = run.summary
        answer = LeafPort(LookupKind.SKIPPED, detail="not looked up")
        for candidate in candidates:
            summary.mac_lookups += 1
            answer = await self._leaf_port(fabric, candidate, summary, run.deadline)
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

    async def _locate(self, fabric: str, mac: str, run: _Run) -> LeafPort:
        """
        Ask where the fabric learned a server's MAC; never cached, a moved cable keeps the MAC.

        "Not learned" is normal for a server that is not installed, so it is not an error.

        Args:
            fabric (str): The fabric.
            mac (str): The server's MAC.
            run (_Run): The budget and the counters.

        Returns:
            LeafPort: The answer.
        """
        summary = run.summary
        summary.mac_lookups += 1
        ask = self._fabric.mac_location
        answer = await self._leaf_port(fabric, mac, summary, run.deadline, ask)
        if answer.kind is LookupKind.SKIPPED:
            summary.mac_skipped += 1
            self._error(summary, "mac", mac, f"lookup skipped on {fabric}: {answer.detail}")
        elif answer.kind is LookupKind.MISS:
            summary.mac_not_learned += 1
            logger.info("aci.mac_not_learned", fabric=fabric, mac=mac, detail=answer.detail)
        return answer

    async def _port(self, fabric: str, leaf: str, port: str, run: _Run) -> InterfaceInfo:
        """
        Read one port's enrichment from BCS (not rate-limited, so never cached).

        Args:
            fabric (str): The fabric.
            leaf (str): The leaf name.
            port (str): The port.
            run (_Run): The budget and the counters.

        Returns:
            InterfaceInfo: The answer.
        """
        dn = leaf_dn(leaf)
        if dn is None:
            return InterfaceInfo(InterfaceKind.ERROR, {}, f"no node id in leaf name {leaf!r}")
        async with run.port_gate:
            # Ports are not rate-limited: waits may spend the whole budget, so allow a little more.
            not_after = run.deadline + self._tuning.port_error_grace_seconds()
            if self._clock() >= not_after:
                return InterfaceInfo(InterfaceKind.FAILED, {}, "lookup budget spent")
            info = await self._fabric.interface_info(fabric, dn, interface_arg(port), not_after)
        run.summary.interface_fetched += 1
        return info

    async def _interfaces(
        self, target: _Target, run: _Run
    ) -> dict[tuple[str, str, str], InterfaceInfo]:
        """
        Every resolved port of one server, each port read once per run.

        Args:
            target (_Target): The server.
            run (_Run): The MAC answers and the shared port reads.

        Returns:
            dict[tuple[str, str, str], InterfaceInfo]: (fabric, leaf, port) -> answer.
        """
        wanted: dict[tuple[str, str, str], asyncio.Task[InterfaceInfo]] = {}
        for key in target.keys:
            answer = run.macs.get(key)
            if answer is None or answer.kind is not LookupKind.RESOLVED:
                continue
            if not (answer.leaf and answer.port):
                continue
            port = (key[0], answer.leaf, answer.port)
            if port not in run.ports:
                run.ports[port] = asyncio.create_task(self._port(*port, run))
            wanted[port] = run.ports[port]
        await asyncio.gather(*wanted.values())
        return {port: task.result() for port, task in wanted.items()}

    @staticmethod
    def _suspects(
        target: _Target, run: _Run, interfaces: dict[tuple[str, str, str], InterfaceInfo]
    ) -> dict[tuple[str, str], str]:
        """
        Cached MACs whose port errors: the leaf may be renamed or moved.

        Args:
            target (_Target): The server.
            run (_Run): The shared state.
            interfaces (dict[tuple[str, str, str], InterfaceInfo]): Its port answers.

        Returns:
            dict[tuple[str, str], str]: (fabric, reported MAC) -> the cached MAC to look up again.
        """
        suspect = {}
        for key in target.keys:
            used = run.unverified.get(key)
            if used is None:
                continue
            answer = run.macs[key]
            found = interfaces.get((key[0], answer.leaf or "", answer.port or ""))
            if found and found.kind is InterfaceKind.ERROR:
                suspect[key] = used
        return suspect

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
        original = {nic.nic_fqdd: nic for nic in target.original}
        nics = []
        for conn in target.connections:
            if conn.server_mac is None and conn.switch_mac == NO_LINK:
                continue
            # A down port never seen cabled is an unused one, as `No Link` is.
            if conn.server_mac is not None and conn.stale and conn.fqdd not in previous:
                continue
            lookup = macs.get((target.fabric, normalize_mac(conn.lookup_mac or "")))
            info = None
            if lookup is not None and lookup.kind is LookupKind.RESOLVED:
                info = interfaces.get((target.fabric, lookup.leaf or "", lookup.port or ""))
            known = previous.get(conn.fqdd)
            first = original.get(conn.fqdd)
            if lookup is not None and lookup.kind is LookupKind.RESOLVED and first is not None:
                # An earlier write of this run may have replaced the details of this very port.
                port = (lookup.leaf, lookup.port)
                if (first.leaf, first.port) == port and (
                    known is None or (known.leaf, known.port) != port
                ):
                    known = first
            nics.append(build_nic(conn, lookup, info, known))
        observed_at = _DATETIME.dump_python(utcnow(), mode="json")
        return ServerAci(observed_at=observed_at, fabric=target.fabric, nics=nics)

    def _count(self, target: _Target, outcome: str, summary: AciRunSummary) -> None:
        """
        Count a server once per counter; `unchanged` only while nothing else happened to it.

        Args:
            target (_Target): The server.
            outcome (str): `written`, `unchanged` or `conflict`.
            summary (AciRunSummary): Counted into.
        """
        if outcome in target.counted or (outcome == "unchanged" and target.counted):
            return
        if "unchanged" in target.counted:
            target.counted.discard("unchanged")
            summary.unchanged -= 1
        target.counted.add(outcome)
        if outcome == "written":
            summary.written += 1
        elif outcome == "unchanged":
            summary.unchanged += 1
        else:
            summary.conflicts += 1

    async def _write(
        self,
        target: _Target,
        macs: dict[tuple[str, str], LeafPort],
        interfaces: dict[tuple[str, str, str], InterfaceInfo],
        summary: AciRunSummary,
    ) -> None:
        """
        Build, CAS-write and audit one server's `aci`, unless its content is unchanged.

        On a conflict, or a second write of the same server, the section is rebuilt over the fresh
        stored one, so a newer write is never overwritten with a merge made from stale data.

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
        if target.counted:
            fresh = await self._repo.get_by_id(server_id)
            if fresh is None:
                self._error(summary, "write", name, "the server was deleted during the run")
                return
            stored, revision = fresh.aci, fresh.revision
        for _ in range(self._tuning.write_attempts()):
            new = self._build(target, stored, macs, interfaces)
            if content_view(stored) == content_view(new):
                self._count(target, "unchanged", summary)
                logger.debug("aci.server_unchanged", server=name, nics=len(new.nics))
                return
            change = change_summary(stored, new)
            if self._config.dry_run:
                self._count(target, "written", summary)
                logger.info("aci.server_would_write", server=name, **change)
                return
            if await self._repo.set_aci(
                server_id, new.model_dump(mode="json"), expected_revision=revision
            ):
                self._count(target, "written", summary)
                logger.info("aci.server_written", server=name, **change)
                await self._audit.record(
                    EventType.ACI_CHANGED,
                    actor=ACI_ACTOR,
                    server_id=server_id,
                    server_name=name,
                    data=change,
                )
                await self._derive(server_id, name)
                return
            logger.info("aci.server_write_conflict", server=name, expected_revision=revision)
            fresh = await self._repo.get_by_id(server_id)
            if fresh is None:
                self._error(summary, "write", name, "the server was deleted during the run")
                return
            stored, revision = fresh.aci, fresh.revision
        self._count(target, "conflict", summary)
        self._error(summary, "write", name, "still changing after every attempt; next run")

    async def _derive(self, server_id: str, name: str) -> None:
        """
        Rebuild what follows from a written `aci`: the search tokens, and the health.

        A concurrent write loses nothing: the next collector run derives both from the stored `aci`.

        Args:
            server_id (str): The server.
            name (str): Its name, for the log.
        """
        server = await self._repo.get_by_id(server_id)
        if server is None:
            return
        tokens = build_search_tokens(server)
        changed = tokens != server.search_tokens
        state = None
        previous = server.health
        if self._health is not None:
            if self._policies is None:
                self._policies = await self._health.load_policies()
            state = self._health.evaluate_with_policies(server, self._policies)
            health = health_from_state(state)
            if health.model_dump(exclude={"evaluated_at"}) != previous.model_dump(
                exclude={"evaluated_at"}
            ):
                server.health, changed = health, True
        if not changed:
            return
        expected = server.revision
        server.search_tokens = tokens
        server.revision += 1
        server.updated_at = utcnow()
        try:
            await self._repo.upsert_with_revision_check(server, expected_revision=expected)
        except ConflictError:
            logger.info("aci.server_derive_conflict", server=name)
            return
        if state is not None and server.health.overall != previous.overall:
            logger.info("aci.server_health", server=name, health=server.health.overall.value)
            await self._audit.record(
                EventType.HEALTH_CHANGED,
                actor=ACI_ACTOR,
                server_id=server_id,
                server_name=name,
                data=health_change_data(previous, state, self._policies or []),
            )

    async def _finish(self, target: _Target, run: _Run, started: float, *, recheck: bool) -> None:
        """
        Resolve one server's MACs and ports and write it; its failure stops only itself.

        Args:
            target (_Target): The server.
            run (_Run): The shared state.
            started (float): When the phase began, for the lookup ETA.
            recheck (bool): Look a port error's MAC up again now; otherwise leave the server
                unwritten in `run.deferred`. Only a one-at-a-time phase may pass True.
        """
        try:
            await self._refresh()
            for key in target.keys:
                await self._resolve(key, run, started)
            interfaces = await self._interfaces(target, run)
            suspect = self._suspects(target, run, interfaces)
            if suspect and not recheck:
                run.deferred.append(target)
                return
            for key, used in suspect.items():
                del run.unverified[key]
                run.due.pop(key, None)
                await self._reverify_one(key, used, run)
            if suspect:
                interfaces = await self._interfaces(target, run)
            await self._write(target, run.macs, interfaces, run.summary)
        except Exception as exc:  # one server never aborts the run (ADR-0062)
            logger.exception("aci.server_failed", server=_name(target.doc))
            self._error(run.summary, "write", _name(target.doc), f"{type(exc).__name__}: {exc}")

    async def refresh_server(self, server: Server, *, timeout_seconds: float) -> Server | None:
        """
        Re-read one Dell server's iDRAC and port details now, asking BCS nothing rate-limited.

        A MAC the cache knows keeps its port, a port is read again (not limited), and a MAC the
        job has never resolved keeps its stored answer until the weekly run (ADR-0073).

        Args:
            server (Server): The stored server.
            timeout_seconds (float): The budget for the port reads.

        Returns:
            Server | None: The server as stored after a rewrite, or None when nothing changed.
        """
        self._policies = None
        doc = {
            "_id": server.id,
            "name": server.name,
            "site_id": server.site_id,
            "network": {"bmc": {"host": server.network.bmc.host}},
            "revision": server.revision,
            "aci": server.aci.model_dump(mode="json") if server.aci else None,
        }
        summary = AciRunSummary()
        run = _Run(summary=summary, deadline=self._clock() + timeout_seconds)
        run.port_gate = _Gate(self._tuning.interface_concurrency)
        try:
            async with asyncio.timeout(timeout_seconds):
                target = await self._read_live(doc, run)
                interfaces = await self._interfaces(target, run) if target else {}
        except TimeoutError:
            logger.warning("aci.live_refresh_timeout", server=server.name)
            return None
        if target is None:
            return None
        await asyncio.shield(self._write(target, run.macs, interfaces, summary))
        return await self._repo.get_by_id(server.id) if summary.written else None

    async def _read_live(self, doc: dict[str, Any], run: _Run) -> _Target | None:
        """
        Read one server's iDRAC and answer its MACs from the cache and its stored `aci` only.

        Args:
            doc (dict[str, Any]): The server's projection.
            run (_Run): Filled in; every uncached MAC is `SKIPPED`.

        Returns:
            _Target | None: The server, or None when it cannot be scanned.
        """
        summary = run.summary
        targets = await self._read_switches(self._select([doc], summary), summary)
        if not targets:
            return None
        target = targets[0]
        await self._plan(targets, run)
        stored = {nic.server_mac: nic for nic in target.original if nic.server_mac}
        for key in list(run.pending):
            nic = stored.get(key[1])
            if key in run.by_location and nic and nic.status is AciNicStatus.OK and nic.port:
                run.macs[key] = LeafPort(LookupKind.RESOLVED, leaf=nic.leaf, port=nic.port)
            else:
                run.macs[key] = LeafPort(LookupKind.SKIPPED, detail="live recheck: no BCS lookup")
        run.pending.clear()
        run.due.clear()
        run.unverified.clear()
        await self._refresh()
        return target

    async def _recheck_due(self, targets: list[_Target], run: _Run) -> None:
        """
        Re-check old cache entries one by one, rewriting a changed server at once.

        Args:
            targets (list[_Target]): Every scanned server.
            run (_Run): The shared state.
        """
        due = list(run.due.items())
        if due:
            logger.info("aci.mac_reverify_planned", to_verify=len(due))
        started = self._clock()
        for done, (key, used) in enumerate(due, start=1):
            if self._clock() >= run.deadline:
                logger.warning("aci.mac_reverify_stopped", left=len(due) - done + 1)
                return
            run.unverified.pop(key, None)
            try:
                moved = await self._reverify_one(key, used, run)
            except Exception as exc:  # one entry never aborts the run
                logger.exception("aci.mac_reverify_failed", mac=used)
                self._error(run.summary, "mac", used, f"{type(exc).__name__}: {exc}")
                continue
            if moved:
                for target in targets:
                    if key in target.keys:
                        await self._finish(target, run, started, recheck=True)
            if done % _PROGRESS_EVERY == 0:
                logger.info("aci.mac_reverify_progress", done=done, total=len(due))

    def _phase_done(self, event: str, run: _Run, since: float, **extra: Any) -> None:
        """
        Log the running totals at the end of a phase.

        Args:
            event (str): The log event.
            run (_Run): The shared state.
            since (float): When the phase began.
            **extra (Any): More fields.
        """
        summary = run.summary
        logger.info(
            event,
            written=summary.written,
            unchanged=summary.unchanged,
            conflicts=summary.conflicts,
            seconds=round(self._clock() - since),
            **extra,
        )

    async def run(self) -> AciRunSummary:
        """
        One pass over the Dell fleet, writing each server as soon as it is resolved.

        Returns:
            AciRunSummary: The counts and the error log.
        """
        started = self._clock()
        summary = AciRunSummary()
        run = _Run(summary=summary, deadline=started + self._config.lookup_budget_seconds)
        run.port_gate = _Gate(self._tuning.interface_concurrency)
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
            1
            for t in targets
            for c in t.connections
            if c.lookup_mac and not (c.server_mac and c.stale and c.fqdd not in t.cabled)
        )
        logger.info(
            "aci.phase_idrac_done",
            scanned=summary.scanned,
            redfish_failures=summary.redfish_failures,
            nics_with_link=summary.nic_rows,
            seconds=round(self._clock() - phase),
        )
        await self._plan(targets, run)
        ready = [t for t in targets if not any(k in run.pending for k in t.keys)]
        waiting = [t for t in targets if any(k in run.pending for k in t.keys)]
        logger.info(
            "aci.phase_planned",
            servers_from_cache=len(ready),
            servers_needing_lookups=len(waiting),
            to_look_up=len(run.pending),
            from_cache=len(run.macs),
            to_recheck=len(run.due),
        )

        phase = self._clock()
        queue = deque(ready)

        async def worker(index: int) -> None:
            while queue:
                if index >= self._tuning.cached_server_concurrency():
                    await asyncio.sleep(1)
                    continue
                await self._finish(queue.popleft(), run, phase, recheck=False)

        workers = min(MAX_CACHED_SERVER_CONCURRENCY, len(ready))
        await asyncio.gather(*(worker(i) for i in range(workers)))
        self._phase_done("aci.phase_cached_servers_done", run, phase)

        phase = self._clock()
        for target in waiting:
            await self._finish(target, run, phase, recheck=False)
        self._phase_done(
            "aci.phase_lookup_servers_done",
            run,
            phase,
            lookups=summary.mac_lookups,
            misses=summary.mac_misses,
        )
        if summary.mac_skipped:
            logger.warning(
                "aci.mac_lookups_skipped",
                skipped=summary.mac_skipped,
                reason="lookup budget spent, or no account could answer; kept last known, next run",
            )

        # After the never-seen MACs: these already have an answer.
        phase = self._clock()
        for target in run.deferred:
            await self._finish(target, run, phase, recheck=True)
        self._phase_done("aci.phase_port_errors_done", run, phase, servers=len(run.deferred))

        phase = self._clock()
        await self._recheck_due(targets, run)
        self._phase_done(
            "aci.phase_rechecks_done",
            run,
            phase,
            macs_reverified=summary.mac_reverified,
            macs_moved=summary.mac_moved,
            interfaces_fetched=summary.interface_fetched,
        )
        summary.seconds = round(self._clock() - started)
        return summary
