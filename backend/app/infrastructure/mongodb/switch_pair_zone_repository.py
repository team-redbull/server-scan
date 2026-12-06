"""MongoDB repository for `switch_pair_zones`: which zone a pair of switches is in (ADR-0075).

A document's `_id` is the two normalized names joined by `|`, so a pair has one document whatever
order or case a caller used, and a write is an upsert with no unique index needed.
"""

from __future__ import annotations

from typing import Any

from pymongo.asynchronous.collection import AsyncCollection

from app.domain.models.audit_event import Actor
from app.infrastructure.mongodb.client import MongoClientHolder
from app.infrastructure.mongodb.indexes import SWITCH_PAIR_ZONES_COLLECTION
from app.utils.timeutil import utcnow

_Document = dict[str, Any]


def pair_key(pair: tuple[str, str]) -> str:
    """
    The document id of a normalized pair.

    Args:
        pair (tuple[str, str]): The two normalized switch names.

    Returns:
        str: `first|second`.
    """
    return f"{pair[0]}|{pair[1]}"


class MongoSwitchPairZoneRepository:
    """Reads and writes the zone of a switch pair."""

    def __init__(self, mongo: MongoClientHolder) -> None:
        """
        Store the shared Mongo client holder.

        Args:
            mongo (MongoClientHolder): The connected client holder.
        """
        self._mongo = mongo

    @property
    def _collection(self) -> AsyncCollection[_Document]:
        return self._mongo.db[SWITCH_PAIR_ZONES_COLLECTION]

    async def get_zone(self, pair: tuple[str, str]) -> str | None:
        """
        Read a pair's zone.

        Args:
            pair (tuple[str, str]): The normalized pair.

        Returns:
            str | None: The zone, `None` when the pair is not mapped.
        """
        doc = await self._collection.find_one({"_id": pair_key(pair)}, {"zone": 1})
        return doc["zone"] if doc else None

    async def set_zone(self, pair: tuple[str, str], zone: str, actor: Actor) -> str | None:
        """
        Map a pair to a zone, replacing any earlier one.

        Args:
            pair (tuple[str, str]): The normalized pair.
            zone (str): A value of `ZONES`, already validated.
            actor (Actor): Who set it, stored as `updated_by`.

        Returns:
            str | None: The zone the pair had before, `None` for a new pair.
        """
        before = await self._collection.find_one_and_update(
            {"_id": pair_key(pair)},
            {
                "$set": {
                    "switches": list(pair),
                    "zone": zone,
                    "updated_at": utcnow().isoformat(),
                    "updated_by": f"{actor.type}:{actor.id}",
                }
            },
            projection={"zone": 1},
            upsert=True,
        )
        return before["zone"] if before else None

    async def delete(self, pair: tuple[str, str]) -> str | None:
        """
        Remove a pair's mapping.

        Args:
            pair (tuple[str, str]): The normalized pair.

        Returns:
            str | None: The zone it had, `None` when it was not mapped.
        """
        before = await self._collection.find_one_and_delete(
            {"_id": pair_key(pair)}, projection={"zone": 1}
        )
        return before["zone"] if before else None
