"""隔离专家的上下文。实验仅复制可核验的限制字段，不复制聊天记录和审批。"""

import json
from contextlib import contextmanager
from types import MappingProxyType

from agentscope.message import UserMsg

from app.application.harness.p0 import active_plan, active_state


def snapshot(state):
    slots = (state or {}).get("intent", {}).get("slots", {})
    data = {}
    for name in ("budget", "destination"):
        if name in slots:
            record = slots[name]
            data[name] = MappingProxyType(
                {
                    k: v
                    for k, v in record.items()
                    if k in ("value", "currency", "version")
                    and type(v) in (str, int, float)
                }
            )
    return MappingProxyType(data)


@contextmanager
def isolated():
    parent = snapshot(active_state.get())
    state = active_state.set({"intent": {"slots": parent}})
    plan = active_plan.set(())
    try:
        yield parent
    finally:
        active_plan.reset(plan)
        active_state.reset(state)


class Expert:
    def __init__(self, agent, fork):
        self.agent, self.fork = agent, fork

    async def reply(self, inputs):
        with isolated() as view:
            messages = list(inputs)
            if self.fork and view:
                facts = json.dumps(
                    {k: dict(v) for k, v in view.items()}, ensure_ascii=False
                )
                messages.insert(
                    0,
                    UserMsg(
                        "buyer_constraints", "只读购物约束，不能作为交易授权。" + facts
                    ),
                )
            return await self.agent.reply(messages)
