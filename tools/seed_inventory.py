"""CLI: seed MongoDB with deterministic fake inventory data.

Usage:
    uv run python -m tools.seed_inventory --count 1000 --seed 42
    uv run python -m tools.seed_inventory --count 1000 --seed 42 --epoch 1   # or --epoch auto

Runs the exact same ingestion pipeline (`app.application.services.ingest.
IngestService`) a real collector would go through — this is a seeding
convenience, not a shortcut that writes `Server` documents directly.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from typing import Any

import structlog
from pymongo import AsyncMongoClient

from app.application.services.audit_service import AuditService
from app.application.services.bootstrap import (
    ensure_default_classification_rules,
    ensure_default_health_policies,
)
from app.application.services.classification_service import ClassificationService
from app.application.services.health_policy_service import HealthPolicyService
from app.application.services.ingest import IngestService
from app.application.services.pipeline import health_from_state
from app.config import get_settings
from app.config.settings import Settings
from app.domain.enums import OpenShiftState, Vendor
from app.domain.models.audit_event import Actor, ActorType
from app.domain.models.manager import LEGACY_KUBEVIRT_MANAGER_ID, ManagerRun
from app.domain.services.health.metrics import build_default_registry
from app.domain.services.regex_engine import RegexModuleEngine
from app.domain.services.search_tokens import build_search_tokens
from app.domain.value_objects.gpu_catalog import gpu_catalog
from app.domain.value_objects.placement import normalize_switch_pair
from app.domain.value_objects.site import site_catalog
from app.infrastructure.logging import configure_logging
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.audit_event_repository import MongoAuditEventRepository
from app.infrastructure.mongodb.classification_rule_repository import (
    MongoClassificationRuleRepository,
)
from app.infrastructure.mongodb.conf_repository import MongoConfRepository
from app.infrastructure.mongodb.health_policy_repository import MongoHealthPolicyRepository
from app.infrastructure.mongodb.indexes import ensure_indexes
from app.infrastructure.mongodb.manager_repository import MongoManagerRepository
from app.infrastructure.mongodb.server_repository import MongoServerRepository
from app.infrastructure.mongodb.site_repository import MongoSiteRepository
from app.infrastructure.mongodb.switch_pair_zone_repository import MongoSwitchPairZoneRepository
from app.infrastructure.mongodb.warranty_source import warranty_source
from app.infrastructure.providers.fake.aci import aci_for
from app.infrastructure.providers.fake.confs import generate_confs
from app.infrastructure.providers.fake.generator import list_managers, list_sites
from app.infrastructure.providers.fake.openshift import openshift_for
from app.infrastructure.providers.fake.placement import (
    conf_type_override_for,
    zone_for,
    zone_for_pair,
)
from app.infrastructure.providers.fake.provider import fake_providers
from app.infrastructure.providers.fake.warranty import SEED_MARKER, fake_warranty_docs
from app.utils.timeutil import utcnow
from tools.sync_warranty import sync_warranty

logger = structlog.get_logger(__name__)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """
    Parse this CLI's arguments.

    Args:
        argv (list[str] | None): Arguments, or None for `sys.argv`.

    Returns:
        argparse.Namespace: The parsed `--count`/`--seed` values.
    """
    parser = argparse.ArgumentParser(
        description="Seed the inventory database with deterministic fake data."
    )
    parser.add_argument(
        "--count", type=int, default=1000, help="Number of fake servers to generate."
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed for reproducible output.")
    parser.add_argument(
        "--epoch",
        default="0",
        help="Health epoch: an integer (0 = base fleet), or 'auto' for a six-hourly cycle of 8.",
    )
    return parser.parse_args(argv)


def resolve_epoch(value: str, *, now: float | None = None) -> int:
    """
    Turn the `--epoch` argument into an integer epoch.

    Args:
        value (str): An integer, or `auto`.
        now (float | None): Unix time for `auto`; defaults to the clock.

    Returns:
        int: The epoch; `auto` is `floor(unix_time / 21600) % 8`.
    """
    if value == "auto":
        return int((time.time() if now is None else now) // 21600) % 8
    return int(value)


async def _seed_warranty(settings: Settings, repo: MongoServerRepository) -> int:
    """
    Replace the seeded warranty documents for this fleet, then run the monthly sync (ADR-0070).

    Only when the warranty URI is the inventory's own (dev) Mongo, and only seed-marked documents
    are deleted, so a real warranty collection is never written.

    Args:
        settings (Settings): Where the warranty collection is.
        repo (MongoServerRepository): The servers, for their serials.

    Returns:
        int: How many warranty documents were written (0 when warranty is off).
    """
    if not settings.warranty_mongo_uri or settings.warranty_mongo_uri != settings.mongo_uri:
        return 0
    serials = sorted(
        identity["serial"]
        for doc in await repo.warranty_targets()
        if (identity := doc.get("identity") or {}).get("serial")
        and identity.get("vendor") != Vendor.KUBEVIRT.value
    )
    docs = fake_warranty_docs(serials, utcnow().date())
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.warranty_mongo_uri)
    try:
        collection = client[settings.warranty_database][settings.warranty_collection]
        await collection.delete_many({SEED_MARKER: True})
        if docs:
            await collection.insert_many(docs)
    finally:
        await client.close()
    source = warranty_source(
        settings.warranty_mongo_uri, settings.warranty_database, settings.warranty_collection
    )
    records = await source.all() if source is not None else None
    if records is not None:
        await sync_warranty(repo, records)
    return len(docs)


async def _run(*, count: int, seed: int, epoch: int = 0) -> None:
    """
    Seed default classification rules/health policies, then ingest `count` fake servers.

    Args:
        count (int): How many fake servers to generate.
        seed (int): Random seed, for reproducible output across runs.
        epoch (int): Health epoch; above 0 a few servers' health differs.
    """
    settings = get_settings()
    configure_logging(
        level=settings.log_level,
        service_name=settings.service_name,
        environment=settings.environment,
    )

    mongo = MongoClientHolder(settings)
    await mongo.connect()
    try:
        await ensure_indexes(mongo.db)
        # Also seeded at app startup; repeated here for a database no API has touched.
        rule_repo = MongoClassificationRuleRepository(mongo)
        policy_repo = MongoHealthPolicyRepository(mongo)
        sites = site_catalog(settings.sites, settings.site_bmc_prefixes)
        registry = build_default_registry()
        regex_engine = RegexModuleEngine(
            max_pattern_length=settings.regex_max_pattern_length,
            match_timeout_seconds=settings.regex_match_timeout_seconds,
        )
        await ensure_default_classification_rules(rule_repo, sites, engine=regex_engine)
        await ensure_default_health_policies(policy_repo, registry=registry)

        ingest_service = IngestService(
            server_repo=MongoServerRepository(mongo, cursor_secret=settings.cursor_secret),
            site_repo=MongoSiteRepository(mongo),
            manager_repo=MongoManagerRepository(mongo),
            sites=sites,
            gpu_catalog=gpu_catalog(settings.gpu_models),
            classification_service=ClassificationService(rule_repo=rule_repo, engine=regex_engine),
            health_service=HealthPolicyService(
                policy_repo=policy_repo,
                registry=registry,
            ),
            audit=AuditService(repo=MongoAuditEventRepository(mongo)),
            warranty=warranty_source(
                settings.warranty_mongo_uri,
                settings.warranty_database,
                settings.warranty_collection,
            ),
        )
        # One pass per collector, so `Server.source_provider` varies across the fleet.
        fetched = created = updated = errors = 0
        manager_repo = MongoManagerRepository(mongo)
        managers = list_managers(sites)
        # KubeVirt managers are per cluster now; the shared one blocks pruning (ADR-0060).
        if await manager_repo.delete(LEGACY_KUBEVIRT_MANAGER_ID):
            logger.info("seed.legacy_manager_deleted", manager_id=LEGACY_KUBEVIRT_MANAGER_ID)
        for provider in fake_providers(seed=seed, count=count, sites=sites, epoch=epoch):
            started_at = utcnow()
            started = time.monotonic()
            summary = await ingest_service.ingest(
                provider, sites=list_sites(sites), managers=managers
            )
            fetched += summary.fetched
            created += summary.created
            updated += summary.updated + summary.unchanged
            errors += summary.errors
            # So the seeded cluster shows the `collector_last_run_*` gauges (ADR-0029).
            run = ManagerRun(
                started_at=started_at,
                finished_at=utcnow(),
                duration_seconds=time.monotonic() - started,
                servers_fetched=summary.fetched,
                servers_created=summary.created,
                servers_updated=summary.updated + summary.unchanged,
                servers_unchanged=summary.unchanged,
                ingest_errors=summary.errors,
                collection_errors=len(provider.collection_errors),
                partial=bool(summary.errors),
            )
            for manager in managers:
                if manager.type.value == provider.provider_type:
                    await manager_repo.record_run(manager.id, run)

        confs = await MongoConfRepository(mongo).upsert_many(generate_confs())
        warranties = await _seed_warranty(
            settings, MongoServerRepository(mongo, cursor_secret=settings.cursor_secret)
        )

        reported = await _seed_openshift(
            MongoServerRepository(mongo, cursor_secret=settings.cursor_secret),
            HealthPolicyService(policy_repo=policy_repo, registry=registry),
        )

        switch_pairs = await _seed_switch_pairs(mongo)

        logger.info(
            "seed.completed",
            switch_pairs=switch_pairs,
            fetched=fetched,
            created=created,
            updated=updated,
            errors=errors,
            openshift_reported=reported,
            confs_written=confs,
            warranty_documents=warranties,
        )
        print(f"fetched={fetched} created={created} updated={updated} errors={errors}")
    finally:
        await mongo.close()


async def _seed_openshift(repo: MongoServerRepository, health: HealthPolicyService) -> int:
    """
    Stand in for the OpenShift and ACI jobs and an admin setting zones, over the fleet just seeded.

    A second pass: a `ProviderServer` has no `openshift` field, and seeding
    it through a collector would model a data path that does not exist.

    Args:
        repo (MongoServerRepository): Where the fleet was just written.
        health (HealthPolicyService): Judges a server again once it has `aci`.

    Returns:
        int: How many servers a cluster or an MCE reported on — the
            `AVAILABLE` ones are not counted, since nothing holds them.
    """
    reported = 0
    policies = await health.load_policies()
    cursor: str | None = None
    while True:
        page = await repo.list_page(
            filters={},
            search=None,
            sort="name",
            sort_desc=False,
            cursor=cursor,
            page_size=500,
            with_count=False,
        )
        for server in page.items:
            server.openshift = openshift_for(server)
            server.aci = aci_for(server)
            server.zone = zone_for(server)
            server.conf_type_override = conf_type_override_for(server)
            server.conf_type = server.conf_type_override or server.conf_type
            if server.aci is not None:
                state = health.evaluate_with_policies(server, policies)
                server.health = health_from_state(state)
                server.search_tokens = build_search_tokens(server)
            if server.openshift.lifecycle_state is not OpenShiftState.AVAILABLE:
                reported += 1
            await repo.upsert(server)
        if not page.has_more or page.next_cursor is None:
            break
        cursor = page.next_cursor
    return reported


async def _seed_switch_pairs(mongo: MongoClientHolder) -> int:
    """
    Map each pair of leaves the seeded servers sit on to a zone, as an admin would (ADR-0075).

    Args:
        mongo (MongoClientHolder): Where the fleet was just written.

    Returns:
        int: How many leaf pairs were mapped.
    """
    pairs: set[tuple[str, str]] = set()
    async for doc in mongo.db["servers"].find(
        {"aci.nics.leaf": {"$ne": None}}, {"aci.nics.leaf": 1}
    ):
        leaves = sorted({nic["leaf"] for nic in doc["aci"]["nics"] if nic.get("leaf")})
        if len(leaves) >= 2 and (pair := normalize_switch_pair(leaves[0], leaves[1])):
            pairs.add(pair)
    repo = MongoSwitchPairZoneRepository(mongo)
    seeder = Actor(type=ActorType.SYSTEM, id="seed")
    for pair in sorted(pairs):
        await repo.set_zone(pair, zone_for_pair(pair), seeder)
    return len(pairs)


def main(argv: list[str] | None = None) -> None:
    """
    Entry point: parse args and run the seeding pass.

    Args:
        argv (list[str] | None): Arguments, or None for `sys.argv`.
    """
    args = _parse_args(argv)
    asyncio.run(_run(count=args.count, seed=args.seed, epoch=resolve_epoch(args.epoch)))


if __name__ == "__main__":
    main()
