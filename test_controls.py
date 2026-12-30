import asyncio
import os
import unittest
import uuid
from types import SimpleNamespace

from redis.asyncio import Redis

from app.infrastructure.atomic_breaker import AtomicBreaker
from app.infrastructure.p1_quota import DailyBudget


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Redis(host="127.0.0.1", port=int(os.getenv("PRICEPEEK_TEST_PORT", "6379")),
                            password=os.getenv("PRICEPEEK_TEST_PASSWORD"), socket_connect_timeout=2, socket_timeout=5)
        self.prefix = "pricepeek:test:" + uuid.uuid4().hex
        self.addAsyncCleanup(self.client.aclose)
        await self.client.ping()

    async def remove_key(self, key):
        await self.client.delete(key)

    async def test_concurrent_budget_and_duplicate_settlement(self):
        budget = DailyBudget(self.client, 100, self.prefix)
        self.addAsyncCleanup(self.remove_key, await budget.key())
        tickets = await asyncio.gather(*(budget.reserve(30) for _ in range(10)))
        valid = [t for t in tickets if t]
        self.assertEqual(len(valid), 3)
        await asyncio.gather(*(budget.settle(t, 20, 5, 15) for t in valid))
        await budget.settle(valid[0], 20, 5, 15)
        stats = await budget.snapshot()
        self.assertEqual((stats["charged"], stats["reserved"], stats["denied"]), (60, 0, 7))
        self.assertEqual(stats["settled"], 3)

    async def test_half_open_and_expired_probe(self):
        registry = SimpleNamespace(_cache=SimpleNamespace(client=self.client),
                                   _key=lambda name: self.prefix + ":" + name,
                                   reset_seconds=10, failure_threshold=1, _ttl=600)
        self.addAsyncCleanup(self.remove_key, registry._key("search"))
        breaker = AtomicBreaker(registry)
        self.assertTrue(await breaker.apply("admit", "search", 100))
        await breaker.apply("failure", "search", 101)
        self.assertFalse(await breaker.apply("admit", "search", 105))
        self.assertTrue(await breaker.apply("admit", "search", 112))
        probes = [AtomicBreaker(registry) for _ in range(10)]
        admitted = await asyncio.gather(*(p.apply("admit", "search", 323) for p in probes))
        self.assertEqual(sum(admitted), 1)
        await breaker.apply("success", "search", 324)
        self.assertFalse(await breaker.apply("admit", "search", 325))
        self.assertTrue(await breaker.apply("admit", "search", 534))
        await breaker.apply("success", "search", 535)
        self.assertTrue(await breaker.apply("admit", "search", 536))
