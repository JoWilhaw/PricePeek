"""合成工具结果和专家回复，使用实际 AgentScope 消息和 FunctionTool。"""

import asyncio
import json
import unittest
from types import SimpleNamespace as Obj

from agentscope.message import AssistantMsg, ToolResultState

from app.application.harness import p0
from app.application.harness.loop_detector import LoopDetector
from app.application.tools.task_dispatch_tool import (
    build_dispatch,
    record_result,
    session,
)


def update(state, number, value):
    p0.update_slots(
        state,
        {
            "constraints": {
                "budget": {
                    "value": value,
                    "currency": "CNY",
                    "source": "explicit",
                    "message_id": number,
                    "scope": "session",
                }
            },
            "goal": "查价",
            "source_message_id": number,
            "referenced": [],
            "selected": [],
            "excluded": [],
            "comparisons": [],
        },
        reset=False,
    )


def dispatcher(reply, **options):
    return build_dispatch(
        lambda role, tools: Obj(reply=reply), lambda role: [], **options
    )


def result(chunk):
    return json.loads(chunk.content[0].text)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_isolation(self):
        state = {"private": "parent"}
        update(state, "a", 100)
        update(state, "b", 80)
        intent = state["intent"]
        self.assertEqual(intent["conflicts"][0]["previous"]["value"], 100)
        self.assertEqual(intent["slots"]["budget"]["supersedes"], 1)
        barrier = asyncio.Barrier(2)

        async def reply(messages):
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0].name, "buyer_constraints")
            self.assertNotIn("private", p0.active_state.get())
            self.assertEqual(p0.active_plan.get(), ())
            with self.assertRaises(TypeError):
                p0.active_state.get()["intent"]["slots"]["budget"]["value"] = 0
            sku = messages[1].get_text_content()
            record_result(
                "product_search_tool",
                {"sku": sku},
                {"hits": [{"skus": [{"sku_id": sku}]}], "result_ref": sku},
            )
            await asyncio.wait_for(barrier.wait(), 2)
            return AssistantMsg("expert", sku)

        dispatch = dispatcher(reply, fork=True)
        ids = ["P1001-S1", "P1002-S1"]
        with session(state):
            chunks = await asyncio.gather(
                *(dispatch(subagent_type="search_agent", demands=i) for i in ids)
            )
            self.assertIs(p0.active_state.get(), state)
        self.assertIsNone(p0.active_state.get())
        self.assertEqual(
            [result(c)["evidence_refs"] for c in chunks], [[i] for i in ids]
        )
        self.assertEqual([result(c)["status"] for c in chunks], ["completed"] * 2)

    async def test_evidence_and_retry(self):
        state = {}

        async def reply(messages):
            self.assertEqual(len(messages), 1)
            record_result(
                "product_search_tool", {}, {"hits": [{"product_id": "P1001"}]}
            )
            return AssistantMsg(
                "expert",
                "推荐P9999给你"
                if len(state["dispatches"][0]["attempts"]) == 1
                else "P1001",
            )

        tool = dispatcher(reply)
        with session(state):
            first, second = [
                result(await tool(subagent_type="search_agent", demands="查价"))
                for _ in range(2)
            ]
        self.assertEqual(first["unverified_product_ids"], ["P9999"])
        self.assertEqual(first["status"], "unverified")
        self.assertEqual(second["status"], "completed")
        self.assertEqual(first["task_id"], second["task_id"])
        self.assertNotEqual(first["attempt_id"], second["attempt_id"])

    async def test_plan_and_cancellation(self):
        state = {}
        first = Obj(id="A", state="pending")
        step = Obj(id="B", state="pending", blocked_by=["A"], metadata={})

        async def reply(messages):
            with self.assertRaises(ValueError):
                p0.resolve_plan("B")
            raise asyncio.CancelledError()

        tool = dispatcher(reply)
        args = {"subagent_type": "search_agent", "demands": "背包", "plan_task_id": "B"}
        with session(state, [first, step]):
            self.assertEqual((await tool(**args)).state, ToolResultState.ERROR)
            self.assertNotIn("dispatches", state)
            first.state = "completed"
            with self.assertRaises(asyncio.CancelledError):
                await tool(**args)
        self.assertNotIn("active_attempt", step.metadata)
        self.assertEqual(step.state, "pending")
        self.assertEqual(step.metadata["result"]["status"], "failed")

    async def test_no_write_tools(self):
        for role in ("search_agent", "trade_agent"):
            tool = build_dispatch(
                None, lambda _: [Obj(name="create_order_tool", is_read_only=False)]
            )
            self.assertEqual(
                (await tool(subagent_type=role, demands="下单")).state,
                ToolResultState.ERROR,
            )

    async def test_query_order(self):
        async def reply(messages):
            record_result(
                "query_order_tool", {}, {"order": {"lines": [{"sku_id": "P1001-S1"}]}}
            )
            return AssistantMsg("trade_agent", "P1001-S1")

        tool = build_dispatch(
            lambda role, tools: Obj(reply=reply),
            lambda _: [Obj(name="query_order_tool", is_read_only=True)],
        )
        with session({}):
            self.assertEqual(
                result(await tool(subagent_type="trade_agent", demands="查单"))[
                    "status"
                ],
                "completed",
            )

    def test_fingerprints(self):
        detector = LoopDetector()

        def check(i, price=25, page=1):
            return detector.observe(
                "product_search_tool",
                {"page": page},
                {"hits": [{"price": price}], "trace_id": i},
            )

        self.assertIsNone(check(1))
        self.assertIsNone(check(2))
        self.assertIsNotNone(check(3))
        self.assertNotEqual(detector.history[0][2], detector.history[1][2])
        self.assertIsNone(check(4, price=24))
        self.assertIsNone(check(5, page=2))
        self.assertIsNone(check(6))
