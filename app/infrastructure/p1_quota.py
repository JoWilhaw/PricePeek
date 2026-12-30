"""Redis 原子预约与按次结算，跨所有 API/Worker 共用 UTC 日限额。"""

import uuid
from datetime import UTC, datetime

RESERVE = """
local k=KEYS[1]
local amount=tonumber(ARGV[2])
local limit=tonumber(ARGV[3])
local configured=redis.call('HGET', k, 'limit')
if configured and tonumber(configured) ~= limit then return -1 end
local total=tonumber(redis.call('HGET',k,'charged') or 0)
if total+amount>limit then
 redis.call('HINCRBY',k,'denied',1)
 redis.call('EXPIRE',k,172800)
 return 0
end
if redis.call('HSETNX',k,ARGV[1],amount)==0 then return -1 end
redis.call('HSET',k,'limit',limit)
redis.call('HINCRBY',k,'charged',amount)
redis.call('HINCRBY',k,'reserved',amount)
redis.call('EXPIRE',k,172800)
return 1
"""
SETTLE = """
local k=KEYS[1]
local hold=redis.call('HGET',k,ARGV[1])
if not hold then return 0 end
local actual=tonumber(ARGV[2])
if actual<0 then
 actual=tonumber(hold)
 redis.call('HINCRBY',k,'estimated_calls',1)
end
redis.call('HINCRBY',k,'charged',actual-tonumber(hold))
redis.call('HINCRBY',k,'reserved',-tonumber(hold))
redis.call('HINCRBY',k,'settled',1)
if tonumber(ARGV[3])<0 then redis.call('HINCRBY',k,'unknown_cache',1)
else redis.call('HINCRBY',k,'cache_read',ARGV[3]) end
if tonumber(ARGV[4])>=0 then redis.call('HINCRBY',k,'input',ARGV[4])
else redis.call('HINCRBY',k,'unknown_input',1) end
redis.call('HDEL',k,ARGV[1])
return 1
"""


class DailyBudget:
    fields = (
        "limit",
        "charged",
        "reserved",
        "settled",
        "estimated_calls",
        "denied",
        "cache_read",
        "unknown_cache",
        "input",
        "unknown_input",
    )

    def __init__(self, client, limit, prefix="pricepeek:p1:tokens"):
        if not 0 < limit < 10**12:
            raise ValueError("请设置有效的正整数日预算")
        self.client, self.limit, self.prefix = client, limit, prefix

    async def key(self):
        seconds, _ = await self.client.time()
        day = datetime.fromtimestamp(seconds, UTC).date()
        return f"{self.prefix}:{day}"

    async def reserve(self, amount):
        if not isinstance(amount, int) or amount <= 0:
            raise ValueError("预留量必须为正整数")
        key, token = await self.key(), uuid.uuid4().hex
        result = await self.client.eval(RESERVE, 1, key, token, amount, self.limit)
        if result < 0:
            raise RuntimeError("分布式日预算配置不一致")
        return (key, token) if result else None

    async def settle(self, ticket, actual, cached=None, inputs=None):
        key, token = ticket
        return await self.client.eval(
            SETTLE,
            1,
            key,
            token,
            actual if type(actual) is int and actual >= 0 else -1,
            cached if type(cached) is int and cached >= 0 else -1,
            inputs if type(inputs) is int and inputs >= 0 else -1,
        )

    async def snapshot(self):
        values = await self.client.hmget(await self.key(), self.fields)
        result = {k: int(v or 0) for k, v in zip(self.fields, values)}
        result["limit"] = result["limit"] or self.limit
        result["cache_read_fraction"] = (
            result["cache_read"] / result["input"]
            if result["input"]
            and not result["unknown_cache"]
            and not result["unknown_input"]
            and result["cache_read"] <= result["input"]
            else None
        )
        return result
