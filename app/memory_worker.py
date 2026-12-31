"""从独立测试数据库消费候选任务。"""

import asyncio
import logging
import os

import asyncpg

from app.infrastructure.candidates import claim, finish


async def step(pool):
    async with pool.acquire() as db:
        job = await claim(db)
        if job is None:
            return False
        await finish(db, job)
        return True


async def run():
    async with asyncpg.create_pool(
        os.environ["PRICEPEEK_DATABASE_URL"], min_size=1, max_size=3
    ) as pool:
        while True:
            try:
                if not await step(pool):
                    await asyncio.sleep(2)
            except (
                asyncpg.PostgresError,
                asyncpg.InterfaceError,
                OSError,
                ValueError,
                TypeError,
            ) as exc:
                logging.getLogger(__name__).warning(
                    "偏好任务处理失败 %s", type(exc).__name__
                )
                await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(run())
