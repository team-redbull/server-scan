"""CLI: map every Dell server's NICs to their ACI leaf ports into `Server.aci` (ADR-0073).

Run weekly by the server-scan chart's `aci-map` CronJob (`concurrencyPolicy: Forbid`, so two
scheduled runs never overlap). The iDRAC login is its own (`INVENTORY_ACI_IDRAC_*`).

Usage:
    uv run python -m tools.collect_aci [--dry-run] [--purge-mac-cache]

Exit codes: 0 done (per-server problems are logged, not fatal), 1 no BCS account could log in or
no non-excluded Dell server was read (no BMC host, unmapped site or failed iDRAC read), 2 the
configuration is incomplete or malformed (a non-https BCS URL included).
"""

from __future__ import annotations

import argparse
import asyncio
import ssl
import sys
from collections import Counter

import structlog

from app.application.services.aci_mapping import AciMappingService, AciRunSummary
from app.application.services.aci_setup import (
    ConfigError,
    build_bcs,
    build_config,
    build_reader,
    build_tuning,
    credential_files,
)
from app.application.services.audit_service import AuditService
from app.application.services.health_policy_service import HealthPolicyService
from app.config import get_settings
from app.domain.services.health.metrics import build_default_registry
from app.infrastructure.aci.bcs_client import (
    BcsConfigError,
    BcsLoginError,
    parse_accounts,
)
from app.infrastructure.aci.credentials import (
    BCS_ACCOUNTS,
    BcsAccountsReloader,
)
from app.infrastructure.logging import configure_logging
from app.infrastructure.mongodb import MongoClientHolder
from app.infrastructure.mongodb.aci_cache_repository import MongoAciCacheRepository
from app.infrastructure.mongodb.audit_event_repository import MongoAuditEventRepository
from app.infrastructure.mongodb.health_policy_repository import MongoHealthPolicyRepository
from app.infrastructure.mongodb.server_repository import MongoServerRepository

logger = structlog.get_logger(__name__)

EXIT_OK = 0
EXIT_SYSTEMIC = 1
EXIT_CONFIG = 2


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """
    Parse the command line.

    Args:
        argv (list[str] | None): Arguments, or None for `sys.argv`.

    Returns:
        argparse.Namespace: `dry_run` and `purge_mac_cache`.
    """
    parser = argparse.ArgumentParser(prog="python -m tools.collect_aci", description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="read and resolve, write nothing (the cache included)",
    )
    parser.add_argument(
        "--purge-mac-cache",
        action="store_true",
        help="drop every cached MAC -> leaf/port first (after leaves were renamed or moved)",
    )
    return parser.parse_args(argv)


def _log_summary(summary: AciRunSummary) -> None:
    """
    Log the run's counts and how its problems break down; each one was logged as it happened.

    Args:
        summary (AciRunSummary): The run's summary.
    """
    by_kind = Counter(line[1 : line.index("]")] for line in summary.errors if "]" in line)
    logger.info(
        "aci.run_completed",
        seconds=summary.seconds,
        servers=summary.servers,
        excluded=summary.excluded,
        scanned=summary.scanned,
        nic_rows=summary.nic_rows,
        redfish_failures=summary.redfish_failures,
        unmapped_site=summary.unmapped_site,
        no_bmc=summary.no_bmc,
        mac_cache_hits=summary.mac_cache_hits,
        mac_lookups=summary.mac_lookups,
        mac_misses=summary.mac_misses,
        mac_reverified=summary.mac_reverified,
        mac_moved=summary.mac_moved,
        mac_skipped=summary.mac_skipped,
        mac_not_learned=summary.mac_not_learned,
        rate_limit_waits=summary.rate_limit_waits,
        rate_limit_wait_seconds=summary.rate_limit_wait_seconds,
        interface_fetched=summary.interface_fetched,
        written=summary.written,
        unchanged=summary.unchanged,
        conflicts=summary.conflicts,
        errors=len(summary.errors),
        errors_by_kind=dict(sorted(by_kind.items())),
    )


async def _run(args: argparse.Namespace) -> int:
    """
    One run against the configured databases, iDRACs and BCS.

    Args:
        args (argparse.Namespace): The parsed command line.

    Returns:
        int: The process exit code.
    """
    settings = get_settings()
    configure_logging(
        level=settings.log_level,
        service_name=settings.service_name,
        environment=settings.environment,
    )
    try:
        config = build_config(settings, dry_run=args.dry_run)
        files = credential_files(settings)
        raw_accounts = files.get(BCS_ACCOUNTS)
        accounts = parse_accounts(raw_accounts)
        tuning = build_tuning(settings)
        bcs = build_bcs(settings, accounts, tuning)
    except (ConfigError, BcsConfigError, OSError, ssl.SSLError) as exc:
        logger.error("aci.config_invalid", error=str(exc))  # noqa: TRY400 - the message is the cause
        return EXIT_CONFIG
    logger.info(
        "aci.config_loaded",
        bcs_url=settings.aci_bcs_url,
        bcs_accounts=len(accounts),
        credentials_dir=settings.aci_credentials_dir or None,
        bcs_verify_tls=settings.aci_bcs_verify_tls,
        bcs_ca_bundle=settings.aci_bcs_ca_bundle or None,
        idrac_verify_tls=settings.aci_idrac_verify_tls,
        idrac_ca_bundle=settings.redfish_ca_bundle or None,
        lookup_interval_seconds=settings.aci_lookup_interval_seconds,
        mac_cache_days=settings.aci_mac_cache_days,
        log_level=settings.log_level,
    )
    reader = build_reader(settings, files)
    mongo = MongoClientHolder(settings)
    await mongo.connect()
    try:
        cache = MongoAciCacheRepository(mongo)
        await bcs.login()
        if args.purge_mac_cache and args.dry_run:
            logger.warning("aci.mac_cache_purge_skipped", reason="--dry-run writes nothing")
        elif args.purge_mac_cache:
            logger.info("aci.mac_cache_purged", deleted=await cache.purge_macs())
        service = AciMappingService(
            repo=MongoServerRepository(mongo, cursor_secret=settings.cursor_secret),
            cache=cache,
            fabric=bcs,
            reader=reader,
            audit=AuditService(repo=MongoAuditEventRepository(mongo)),
            health=HealthPolicyService(
                policy_repo=MongoHealthPolicyRepository(mongo), registry=build_default_registry()
            ),
            config=config,
            reload=BcsAccountsReloader(files, bcs, raw_accounts),
            tuning=tuning,
        )
        summary = await service.run()
        if bcs.failed_logins:
            logger.error("aci.bcs_logins_failed", users=bcs.failed_logins)
    except BcsLoginError as exc:
        summary, unavailable = None, str(exc)
    else:
        unavailable = None
    finally:
        await bcs.aclose()
        await mongo.close()
    if summary is None:
        logger.error("aci.bcs_unavailable", error=unavailable)
        return EXIT_SYSTEMIC
    _log_summary(summary)
    if summary.scanned == 0 and summary.servers > summary.excluded:
        logger.error("aci.nothing_scanned", reason="see the aci.server_error lines above")
        return EXIT_SYSTEMIC
    return EXIT_OK


def main(argv: list[str] | None = None) -> None:
    """
    Entry point for `python -m tools.collect_aci`.

    Args:
        argv (list[str] | None): Arguments, or None for `sys.argv`.
    """
    sys.exit(asyncio.run(_run(_parse_args(argv))))


if __name__ == "__main__":
    main()
