"""只将向量与买家散列写入独立的 Qdrant 集合，展示前回查 PostgreSQL。"""

import hashlib
from datetime import UTC, datetime

from qdrant_client import models


def owner(buyer):
    return hashlib.sha256(buyer.encode()).hexdigest()


def rank_recent(ids, rows, now):
    weights = {}
    for row in rows:
        age = max(0, (now - row["created_at"]).total_seconds() / 86400)
        weights[str(row["id"])] = 0.5 ** (age / 180)
    return [
        key
        for _, key in sorted(
            enumerate(ids), key=lambda pair: -weights.get(pair[1], 0) / (1 + pair[0])
        )
    ]


class PreferenceIndex:
    def __init__(self, client, collection, embed):
        self.client, self.collection, self.embed = client, collection, embed

    def scope(self, buyer):
        return models.Filter(
            must=[
                models.FieldCondition(
                    key="owner", match=models.MatchValue(value=owner(buyer))
                )
            ]
        )

    async def sync(self, db, buyer):
        """按买家串行调用。集合仅供此索引使用，向量维度须与 embed 对齐。"""
        rows = await db.fetch(
            "SELECT id,subject FROM preference_fact WHERE buyer=$1 AND kind='like'",
            buyer,
        )
        points = [
            models.PointStruct(
                id=str(r["id"]),
                vector=await self.embed(r["subject"]),
                payload={"owner": owner(buyer)},
            )
            for r in rows
        ]
        if points:
            await self.client.upsert(self.collection, points, wait=True)
        stale = self.scope(buyer)
        if points:
            stale.must_not = [models.HasIdCondition(has_id=[p.id for p in points])]
        await self.client.delete(
            self.collection,
            points_selector=models.FilterSelector(filter=stale),
            wait=True,
        )

    async def recall(self, db, buyer, query, top_k=5):
        ids = []
        if top_k > 0:
            result = await self.client.query_points(
                self.collection,
                query=await self.embed(query),
                query_filter=self.scope(buyer),
                limit=4 * top_k,
                with_payload=False,
            )
            ids = [str(p.id) for p in result.points]
        rows = await db.fetch(
            "SELECT id,subject,kind,created_at FROM preference_fact WHERE buyer=$1 ORDER BY id",
            buyer,
        )
        positive = {str(r["id"]): r for r in rows if r["kind"] == "like"}
        order = rank_recent(
            [i for i in ids if i in positive], rows, datetime.now(UTC)
        )
        return [r for r in rows if r["kind"] == "dislike"] + [
            positive[i] for i in order[: max(0, top_k)]
        ]
