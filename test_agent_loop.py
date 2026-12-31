"""离线跑通主 Agent → 检索专家 → 工具 → 专家 → 主 Agent。"""

import json
import unittest

from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock, ToolResultBlock, UserMsg
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.tool import FunctionTool, ToolChunk
from pydantic import BaseModel

from app.application.harness.context import ContextBudget
from app.application.tools.task_dispatch_tool import (
    agent_factory,
    build_dispatch,
    record_result,
    session,
)


class Parameters(BaseModel):
    pass


class ScriptedModel(ChatModelBase):
    def __init__(self, role, calls):
        super().__init__(
            credential=None, model=role, parameters=Parameters(), stream=False
        )
        self.formatter = OpenAIChatFormatter()
        self.calls = calls
        self.first = True

    async def count_tokens(self, *args, **kwargs):
        return 100

    async def _call_api(self, model_name, messages, **kwargs):
        self.calls.append(self.model)
        constraints = [m for m in messages if m.name == "buyer_constraints"]
        if len(constraints) != int(self.model == "main"):
            raise AssertionError("约束注入缺失、重复或泄露到专家")
        if self.first:
            self.first = False
            if self.model == "main":
                name, args = (
                    "task_dispatch",
                    {"subagent_type": "search_agent", "demands": "查 P1001-S1"},
                )
            else:
                name, args = "product_search_tool", {"sku": "P1001-S1"}
            block = ToolCallBlock(
                id="call_" + self.model, name=name, input=json.dumps(args)
            )
        else:
            results = [
                b
                for msg in messages
                for b in msg.content
                if isinstance(b, ToolResultBlock)
            ]
            data = json.loads(results[-1].output[0].text)
            text = (
                data["summary"]
                if self.model == "main"
                else data["hits"][0]["sku_id"] + " 在售"
            )
            block = TextBlock(text=text)
        return ChatResponse(content=[block], is_last=True)


async def product_search_tool(sku: str) -> ToolChunk:
    """按 SKU 查询合成商品。"""
    payload = {
        "hits": [{"product_id": "P1001", "skus": [{"sku_id": sku}], "sku_id": sku}],
        "result_ref": "demo-1",
    }
    record_result("product_search_tool", {"sku": sku}, payload)
    return ToolChunk(content=[TextBlock(text=json.dumps(payload))])


class LoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_four_calls(self):
        calls, state = [], {}

        async def count(messages, tools):
            return 100

        def middleware(role):
            return (
                [ContextBudget(1000, count, None, lambda: {"budget": {"value": 100}})]
                if role == "main"
                else []
            )

        build = agent_factory(
            lambda role: ScriptedModel(role, calls),
            {"main": "派发检索", "search_agent": "核对商品"},
            middleware_factory=middleware,
        )
        dispatch = build_dispatch(
            build, lambda _: [FunctionTool(product_search_tool, is_read_only=True)]
        )
        main = build("main", [dispatch])
        with session(state):
            reply = await main.reply([UserMsg("buyer", "查 P1001-S1")])
        self.assertEqual(calls, ["main", "search_agent", "search_agent", "main"])
        self.assertEqual(reply.get_text_content(), "P1001-S1 在售")
        self.assertEqual(
            state["dispatches"][0]["attempts"][0]["result"]["evidence_refs"], ["demo-1"]
        )
