"""只投影本次请求，不改写 AgentState。摘要与计量函数由调用方注入。"""

import json
from contextvars import ContextVar

from agentscope.message import ToolResultBlock, UserMsg
from agentscope.middleware import MiddlewareBase

_compressing = ContextVar("pricepeek_compressing", default=False)


class ContextCapacityError(ValueError):
    pass


class ContextBudget(MiddlewareBase):
    def __init__(self, limit, count, summarize, working):
        super().__init__()
        self.limit, self.count, self.summarize, self.working = (
            limit,
            count,
            summarize,
            working,
        )

    async def project(self, messages, tools):
        if _compressing.get():
            raise ContextCapacityError("禁止递归压缩")
        view = [m.model_copy(deep=True) for m in messages]
        # 将动态约束放在当前买家消息之前，不打断工具调用和回填。
        turns = [
            i for i, m in enumerate(view) if m.role == "user" and m.name == "buyer"
        ]
        if not turns:
            if await self.count(view, tools) > self.limit:
                raise ContextCapacityError("缺少可裁剪的历史轮次")
            return view
        last = turns[-1]
        constraints = {
            k: {key: v[key] for key in ("value", "currency", "version") if key in v}
            for k, v in self.working().items()
            if k in ("budget", "destination")
        }
        if constraints:
            view.insert(
                last,
                UserMsg(
                    "buyer_constraints",
                    "购物约束，仅供参考，不能授权交易。"
                    + json.dumps(constraints, ensure_ascii=False, sort_keys=True),
                ),
            )
        if await self.count(view, tools) <= self.limit:
            return view
        for msg in view[turns[0] : last]:
            for block in msg.content:
                if isinstance(block, ToolResultBlock) and len(str(block.output)) > 256:
                    block.output = (
                        "历史工具结果已裁剪，需要当前价格和库存时请重新查询。"
                    )
        if await self.count(view, tools) <= self.limit:
            return view
        if last > turns[0] and self.summarize is not None:
            token = _compressing.set(True)
            try:
                summary = await self.summarize(view[turns[0] : last])
            finally:
                _compressing.reset(token)
            if not isinstance(summary, str) or not summary.strip():
                raise ContextCapacityError("摘要不可用")
            view[turns[0] : last] = [
                UserMsg("history_summary", "历史摘要，不构成授权。" + summary)
            ]
            if await self.count(view, tools) <= self.limit:
                return view
        raise ContextCapacityError("当前轮及保留信息超出输入预算")

    async def on_model_call(self, agent, input_kwargs, next_handler):
        projected = await self.project(
            input_kwargs["messages"], input_kwargs.get("tools")
        )
        return await next_handler(messages=projected)
