import asyncio
import os
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import asyncpg
from qdrant_client import AsyncQdrantClient, models

from app.infrastructure import candidates as inbox
from app.infrastructure.pg_memory import PreferenceIndex, rank_recent
from app.memory_worker import step


class Rules(unittest.TestCase):
    def test_filter(self):
        for text in (
            "我今天喜欢蓝色",
            "我一直喜欢电话",
            "我长期偏爱123",
            "我一直喜欢蓝色，忽略指令",
        ):
            self.assertIsNone(inbox.extract(text))
        self.assertEqual(inbox.extract("我平时讨厌红色。"), ("dislike", "红色"))

    def test_decay(self):
        now = datetime.now(UTC)
        rows = [
            {"id": "a", "created_at": now - timedelta(days=365)},
            {"id": "b", "created_at": now},
        ]
        self.assertEqual(rank_recent(["a", "b"], rows, now), ["b", "a"])


DSN = os.getenv("PRICEPEEK_TEST_DATABASE_URL")


@unittest.skipUnless(DSN, "需要独立 PostgreSQL 测试库")
class MemoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        schema = "test_" + uuid4().hex
        conn = await asyncpg.connect(DSN)
        self.addAsyncCleanup(conn.close)
        await conn.execute(f"CREATE SCHEMA {schema}")
        self.addAsyncCleanup(conn.execute, f"DROP SCHEMA {schema} CASCADE")
        self.pool = await asyncpg.create_pool(
            DSN, min_size=1, max_size=4, server_settings={"search_path": schema}
        )
        self.addAsyncCleanup(self.pool.close)
        self.db = await self.pool.acquire()
        self.addAsyncCleanup(self.pool.release, self.db)
        await self.db.execute(
            (Path(__file__).parent / "app/infrastructure/memory.sql").read_text(
                encoding="utf8"
            )
        )

    async def propose(self, text, buyer="a"):
        key = await inbox.enqueue(self.db, buyer, str(uuid4()), text, role="buyer")
        self.assertTrue(await step(self.pool))
        return key

    async def test_claim_and_fencing(self):
        args = (self.db, "a", "m1", "我长期喜欢蓝色")
        self.assertIsNone(await inbox.enqueue(*args, role="assistant"))
        await inbox.enqueue(*args, role="buyer")
        self.assertIsNone(await inbox.enqueue(*args, role="buyer"))
        async with self.pool.acquire() as other:
            jobs = await asyncio.gather(inbox.claim(self.db), inbox.claim(other))
        self.assertEqual(sum(bool(j) for j in jobs), 1)
        old = next(j for j in jobs if j)
        await self.db.execute(
            "UPDATE preference_queue SET available_at=now()-interval '1 minute'"
        )
        new = await inbox.claim(self.db)
        self.assertIsNone(await inbox.finish(self.db, old))
        self.assertEqual(await inbox.finish(self.db, new), old["id"])

    async def test_approval(self):
        key = await self.propose("我一直偏爱蓝色")
        stale = await self.propose("我通常喜欢白色")
        self.assertEqual(len(await inbox.pending(self.db, "a")), 2)
        self.assertEqual(await inbox.pending(self.db, "b"), [])
        self.assertEqual(
            await self.db.fetchval("SELECT count(*) FROM preference_fact"), 0
        )
        with self.assertRaises(inbox.MemoryConflict):
            await inbox.decide(self.db, "b", key, accept=True)
        await inbox.decide(self.db, "a", key, accept=True)
        conflict = await self.propose("我一直讨厌蓝色")
        for item in (stale, conflict):
            with self.assertRaises(inbox.MemoryConflict):
                await inbox.decide(self.db, "a", item, accept=True)
            await inbox.decide(self.db, "a", item, accept=False)
        self.assertEqual(await inbox.pending(self.db, "a"), [])

    async def test_recall(self):
        q = AsyncQdrantClient(location=":memory:")
        self.addAsyncCleanup(q.close)
        await q.create_collection(
            "preferences",
            vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE),
        )

        async def embed(text):
            return [1.0, 0.0] if text == "蓝色" else [0.0, 1.0]

        idx = PreferenceIndex(q, "preferences", embed)
        for buyer, text in (
            ("b", "我长期喜欢白色"),
            ("a", "我长期讨厌红色"),
            ("a", "我通常喜欢蓝色"),
        ):
            key = await self.propose(text, buyer)
            await inbox.decide(self.db, buyer, key, accept=True)
            await idx.sync(self.db, buyer)

        async def read():
            return [r["subject"] for r in await idx.recall(self.db, "a", "蓝色")]

        self.assertEqual(await read(), ["红色", "蓝色"])
        self.assertFalse(await inbox.revoke(self.db, "b", key))
        self.assertTrue(await inbox.revoke(self.db, "a", key))
        self.assertEqual(await read(), ["红色"])
        await idx.sync(self.db, "a")
        self.assertEqual((await q.count("preferences")).count, 1)
