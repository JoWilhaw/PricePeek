"""对同一 Redis key 原子决策。进程被终止后可重新领取超时的半开探测。"""

import uuid
from contextvars import ContextVar

SCRIPT = """
local raw=redis.call('GET',KEYS[1])
local state=raw and cjson.decode(raw) or {failures=0,opened_at=0,half_open=0}
local op=ARGV[1]
local t=redis.call('TIME')
local now=tonumber(ARGV[2]) or (tonumber(t[1])+tonumber(t[2])/1000000)
local function save()
  redis.call('SET',KEYS[1],cjson.encode(state),'EX',ARGV[5])
end
local opened=state.opened_at and (state.opened_at~=0 or state.failures>=tonumber(ARGV[4]))
if op=='admit' then
  if not opened then return state.epoch or 'normal' end
  if now-state.opened_at<tonumber(ARGV[3]) or (state.until_at or 0)>now then return '' end
  state.half_open=1
  state.probe=ARGV[6]
  state.until_at=now+tonumber(ARGV[7])
  save()
  return ARGV[6]
end
if opened then
  if not state.probe or state.probe~=ARGV[6] or state.until_at<=now then return 'stale' end
elseif ARGV[6]~=(state.epoch or 'normal') then return 'stale' end
if op=='success' then
  if opened then
    state={failures=0,opened_at=0,half_open=0,epoch="closed:"..ARGV[6]}
  elseif state.failures==0 then return 'ok'
  else state.failures=0 end
else
  state.failures=state.failures+1
  if opened or state.failures>=tonumber(ARGV[4]) then
    state.opened_at=now
    state.half_open=0
    state.probe=nil
    state.until_at=nil
  end
end
save()
return 'ok'
"""


class AtomicBreaker:
    def __init__(self, registry):
        self.registry = registry
        self.owners = ContextVar("breaker_owners", default=None)

    async def apply(self, op, name, now=None):
        r = self.registry
        tickets = dict(self.owners.get() or {})
        token = uuid.uuid4().hex if op == "admit" else tickets.pop(name, "normal")
        value = await r._cache.client.eval(
            SCRIPT,
            1,
            r._key(name),
            op,
            "" if now is None else now,
            r.reset_seconds,
            r.failure_threshold,
            max(420, r._ttl),
            token,
            210,
        )
        if op == "admit":
            tickets[name] = value.decode() if isinstance(value, bytes) else value
        self.owners.set(tickets)
        return bool(value)
