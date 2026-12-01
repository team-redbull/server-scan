"""The ACI job's MAC cache (ADR-0073): only successes are ever stored.

`aci_mac_cache` maps `<fabric>|<mac>` to its leaf and port, with the time it was resolved so the
job can verify an old entry again.
Keys are `_id`, so the collection needs no index; timestamps are ISO strings like every other
stored datetime (ADR-0006). Port details are not cached: `/interface_info` is not rate-limited.
"""

from __future__ import annotations

from datetime import datetime

from app.infrastructure.mongodb.client import MongoClientHolder
from app.infrastructure.mongodb.indexes import ACI_MAC_CACHE_COLLECTION
from app.utils.timeutil import utcnow


def _iso(value: datetime) -> str:
    """
    A datetime as the ISO string the collections store.

    Args:
        value (datetime): An aware datetime.

    Returns:
        str: Its ISO 8601 form.
    """
    return value.isoformat()


class MongoAciCacheRepository:
    """Reads and writes the MAC cache."""

    def __init__(self, mongo: MongoClientHolder) -> None:
        """
        Store the connected client holder.

        Args:
            mongo (MongoClientHolder): The connected client holder.
        """
        self._mongo = mongo

    async def mac_map(self) -> dict[str, tuple[str, str, str]]:
        """
        Every cached MAC resolution.

        Returns:
            dict[str, tuple[str, str, str]]: `<fabric>|<mac>` -> (leaf, port, resolved_at).
        """
        docs = await self._mongo.db[ACI_MAC_CACHE_COLLECTION].find({}).to_list(length=None)
        return {doc["_id"]: (doc["leaf"], doc["port"], doc.get("resolved_at", "")) for doc in docs}

    async def put_mac(self, key: str, leaf: str, port: str) -> None:
        """
        Remember one resolved MAC; written at once, so a killed run resumes from here.

        Args:
            key (str): `<fabric>|<mac>`.
            leaf (str): The leaf name.
            port (str): The leaf port.
        """
        await self._mongo.db[ACI_MAC_CACHE_COLLECTION].replace_one(
            {"_id": key},
            {"leaf": leaf, "port": port, "resolved_at": _iso(utcnow())},
            upsert=True,
        )

    async def delete_mac(self, key: str) -> None:
        """
        Forget one MAC the fabric no longer knows.

        Args:
            key (str): `<fabric>|<mac>`.
        """
        await self._mongo.db[ACI_MAC_CACHE_COLLECTION].delete_one({"_id": key})

    async def purge_macs(self) -> int:
        """
        Drop every MAC entry, after leaves were renamed, renumbered or moved.

        Returns:
            int: How many entries were deleted.
        """
        result = await self._mongo.db[ACI_MAC_CACHE_COLLECTION].delete_many({})
        return result.deleted_count
