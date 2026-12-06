"""`/api/v1/switch-pairs/zone`: which zone a pair of switches (leaves or FIs) is in (ADR-0075).

Anyone signed in may look a pair up; an admin maps and unmaps pairs, each change audited.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.v1.switch_zones_schemas import SwitchPairZone, SwitchPairZoneRequest
from app.application.services.audit_service import AuditService
from app.dependencies import get_mongo_holder, get_request_id, require_admin
from app.domain.models.audit_event import Actor, EventType
from app.domain.value_objects.placement import normalize_switch_pair
from app.errors import NotFoundError, ValidationAppError
from app.infrastructure.mongodb.audit_event_repository import MongoAuditEventRepository
from app.infrastructure.mongodb.client import MongoClientHolder
from app.infrastructure.mongodb.switch_pair_zone_repository import MongoSwitchPairZoneRepository

router = APIRouter(prefix="/api/v1", tags=["switch-pairs"])

_Switches = Annotated[
    list[str],
    Query(
        alias="switch",
        min_length=2,
        max_length=2,
        description="Repeat twice: `?switch=leaf-1140&switch=leaf-1141` (any order, any case).",
    ),
]


async def _repo(
    mongo: Annotated[MongoClientHolder, Depends(get_mongo_holder)],
) -> MongoSwitchPairZoneRepository:
    """
    Build the switch-pair repository for one request.

    Args:
        mongo (MongoClientHolder): The shared Mongo client holder.

    Returns:
        MongoSwitchPairZoneRepository: A repository bound to that client.
    """
    return MongoSwitchPairZoneRepository(mongo)


async def _audit(
    mongo: Annotated[MongoClientHolder, Depends(get_mongo_holder)],
) -> AuditService:
    """
    Build the audit service for one request.

    Args:
        mongo (MongoClientHolder): The shared Mongo client holder.

    Returns:
        AuditService: A service bound to that client.
    """
    return AuditService(repo=MongoAuditEventRepository(mongo))


def _pair(switches: list[str]) -> tuple[str, str]:
    """
    Normalize the two query names.

    Args:
        switches (list[str]): Exactly two names.

    Returns:
        tuple[str, str]: The normalized pair.

    Raises:
        ValidationAppError: If a name is blank or both are the same switch.
    """
    pair = normalize_switch_pair(switches[0], switches[1])
    if pair is None:
        raise ValidationAppError("switch must be given twice, with two different non-blank names")
    return pair


@router.get("/switch-pairs/zone", response_model=SwitchPairZone)
async def get_switch_pair_zone(
    switches: _Switches,
    repo: Annotated[MongoSwitchPairZoneRepository, Depends(_repo)],
) -> SwitchPairZone:
    """
    Get the zone of a pair of switches, in either order.

    Args:
        switches (list[str]): The two switch names.
        repo (MongoSwitchPairZoneRepository): The pair repository.

    Returns:
        SwitchPairZone: The pair and its zone.

    Raises:
        NotFoundError: The pair is not mapped.
    """
    pair = _pair(switches)
    zone = await repo.get_zone(pair)
    if zone is None:
        raise NotFoundError(f"no zone is set for {pair[0]} and {pair[1]}")
    return SwitchPairZone(switches=list(pair), zone=zone)


@router.put("/switch-pairs/zone", response_model=SwitchPairZone)
async def set_switch_pair_zone(
    payload: SwitchPairZoneRequest,
    repo: Annotated[MongoSwitchPairZoneRepository, Depends(_repo)],
    audit: Annotated[AuditService, Depends(_audit)],
    actor: Annotated[Actor, Depends(require_admin)],
    request_id: Annotated[str | None, Depends(get_request_id)],
) -> SwitchPairZone:
    """
    Map a pair of switches to a zone, replacing an earlier one (admin only).

    Args:
        payload (SwitchPairZoneRequest): The two switch names and `az1`, `az2` or `az3`.
        repo (MongoSwitchPairZoneRepository): The pair repository.
        audit (AuditService): Records the change.
        actor (Actor): The admin.
        request_id (str | None): The request id, for the audit event.

    Returns:
        SwitchPairZone: The pair and its zone.
    """
    pair = (payload.switches[0], payload.switches[1])
    before = await repo.set_zone(pair, payload.zone, actor)
    if before != payload.zone:
        await audit.record(
            EventType.SWITCH_PAIR_ZONE_SET,
            actor=actor,
            request_id=request_id,
            data={"switches": list(pair), "before": before, "after": payload.zone},
        )
    return SwitchPairZone(switches=list(pair), zone=payload.zone)


@router.delete("/switch-pairs/zone", status_code=status.HTTP_204_NO_CONTENT)
async def delete_switch_pair_zone(
    switches: _Switches,
    repo: Annotated[MongoSwitchPairZoneRepository, Depends(_repo)],
    audit: Annotated[AuditService, Depends(_audit)],
    actor: Annotated[Actor, Depends(require_admin)],
    request_id: Annotated[str | None, Depends(get_request_id)],
) -> Response:
    """
    Remove a pair's zone (admin only).

    Args:
        switches (list[str]): The two switch names.
        repo (MongoSwitchPairZoneRepository): The pair repository.
        audit (AuditService): Records the removal.
        actor (Actor): The admin.
        request_id (str | None): The request id, for the audit event.

    Returns:
        Response: An empty 204.

    Raises:
        NotFoundError: The pair is not mapped.
    """
    pair = _pair(switches)
    before = await repo.delete(pair)
    if before is None:
        raise NotFoundError(f"no zone is set for {pair[0]} and {pair[1]}")
    await audit.record(
        EventType.SWITCH_PAIR_ZONE_REMOVED,
        actor=actor,
        request_id=request_id,
        data={"switches": list(pair), "before": before},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
