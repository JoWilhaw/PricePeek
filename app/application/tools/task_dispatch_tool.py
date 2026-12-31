"""注册到主 Agent 的派发工具。证据仅由业务工具的服务端适配器提交。"""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from agentscope.agent import Agent, ReActConfig
from agentscope.message import TextBlock, ToolResultState, UserMsg
from agentscope.tool import FunctionTool, ToolChunk, Toolkit

from app.application.agents.isolated import Expert
from app.application.harness import p0
from app.application.harness.loop_detector import LoopDetector

_current = ContextVar("pricepeek_evidence", default=None)


@contextmanager
def session(state, plan=()):
    """每轮在主 Agent.reply 外绑定该会话自己的状态和计划。"""
    parent = p0.active_state.set(state)
    tasks = p0.active_plan.set(tuple(plan))
    try:
        yield
    finally:
        p0.active_plan.reset(tasks)
        p0.active_state.reset(parent)


def record_result(tool, args, payload, status="success"):
    """由可信工具调用。将返回的循环提示附加到工具响应中。"""
    current = _current.get()
    if current is None:
        raise RuntimeError("未进入专家执行范围")
    refs, ids, detector = current
    if status == "success":
        if payload.get("result_ref"):
            refs.add(payload["result_ref"])
        rows = [*payload.get("hits", []), *payload.get("order", {}).get("lines", [])]
        for row in rows:
            for item in (row, *row.get("skus", [])):
                ids.update(
                    str(item[k]) for k in ("product_id", "sku_id") if item.get(k)
                )
    return detector.observe(tool, args, payload, status)


def agent_factory(model_factory, prompts, *, middleware_factory=None):
    def build(role, tools):
        return Agent(
            name=role,
            model=model_factory(role),
            system_prompt=prompts[role],
            toolkit=Toolkit(tools=tools),
            middlewares=middleware_factory(role) if middleware_factory else [],
            react_config=ReActConfig(max_iters=6),
        )

    return build


def build_dispatch(build_agent, tools_for, *, fork=False):
    async def task_dispatch(
        subagent_type: Literal["search_agent", "trade_agent"],
        demands: str,
        plan_task_id: str = "",
    ) -> ToolChunk:
        """派发独立的商品检索或订单查询任务，主 Agent 需审核交付证据。

        Args:
            subagent_type (str): 专家角色。
            demands (str): 独立任务说明，不含用户凭据。
            plan_task_id (str): 可选的计划步骤 ID。
        """
        try:
            if (
                subagent_type not in ("search_agent", "trade_agent")
                or not demands.strip()
            ):
                raise ValueError("无效角色或空任务")
            tools = p0.expert_tools(subagent_type, tools_for(subagent_type))
            plan = p0.resolve_plan(plan_task_id)
        except (ValueError, PermissionError) as exc:
            return ToolChunk(
                content=[TextBlock(text=str(exc))], state=ToolResultState.ERROR
            )

        row = p0.begin(subagent_type, demands, plan)
        refs, ids = set(), set()
        token = _current.set((refs, ids, LoopDetector()))
        try:
            worker = Expert(
                build_agent(subagent_type, tools),
                fork and subagent_type == "search_agent",
            )
            response = await worker.reply([UserMsg("commerce_concierge", demands)])
            text = response.get_text_content() or ""
            mentioned = set(
                re.findall(r"(?<![A-Za-z0-9_])P\d{4}(?:-S\d+)?(?![A-Za-z0-9_])", text)
            )
            unknown = mentioned - ids
            verified = bool(text.strip() and (refs or ids) and not unknown)
            result = {
                "agent": subagent_type,
                "status": "completed" if verified else "unverified",
                "summary": text
                if verified
                else "缺少本轮证据或存在未核验的商品编号，请复核。",
                "evidence_refs": sorted(refs),
                "verified_product_ids": sorted(ids),
                "unverified_product_ids": sorted(unknown),
            }
            p0.finish(row, result, plan)
            return ToolChunk(
                content=[TextBlock(text=json.dumps(result, ensure_ascii=False))],
                state=ToolResultState.SUCCESS,
            )
        except BaseException:
            p0.finish(row, {"status": "failed"}, plan)
            raise
        finally:
            _current.reset(token)

    return FunctionTool(task_dispatch, is_concurrency_safe=True, is_read_only=True)
