import unittest

from agentscope.message import AssistantMsg, SystemMsg, ToolResultBlock, UserMsg

from app.application.harness.context import ContextBudget, ContextCapacityError


async def count(messages, tools):
    return sum(len(str(m.content)) for m in messages)


class ProjectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_project(self):
        messages = [
            SystemMsg("policy", "规则"),
            UserMsg("buyer", "旧问题"),
            AssistantMsg(
                "agent", [ToolResultBlock(id="a", name="search", output="x" * 3000)]
            ),
            UserMsg("buyer", "新问题"),
            AssistantMsg(
                "agent", [ToolResultBlock(id="b", name="search", output="y" * 350)]
            ),
        ]
        layer = ContextBudget(
            await count(messages, []) - 100,
            count,
            None,
            lambda: {"budget": {"value": 30, "source": "private"}},
        )
        view = await layer.project(messages, [])
        self.assertEqual(messages[2].content[0].output, "x" * 3000)
        self.assertIn("裁剪", view[2].content[0].output)
        self.assertEqual(view[0], messages[0])
        self.assertEqual(view[-2:], messages[-2:])
        self.assertNotIn("private", view[3].get_text_content())

    async def test_summary(self):
        messages = [
            SystemMsg("policy", "规则"),
            UserMsg("buyer", "旧问题" * 400),
            UserMsg("buyer", "新问题"),
        ]

        async def summarize(old):
            self.assertEqual(old, messages[1:2])
            return "摘要"

        layer = ContextBudget(800, count, summarize, dict)
        self.assertEqual((await layer.project(messages, []))[1].name, "history_summary")

        async def recursive(old):
            await layer.project(messages, [])

        layer.summarize = recursive
        with self.assertRaisesRegex(ContextCapacityError, "递归"):
            await layer.project(messages, [])
        layer.summarize = summarize
        layer.limit = 1
        with self.assertRaisesRegex(ContextCapacityError, "预算"):
            await layer.project(messages, [])
