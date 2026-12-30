"""会话内部的结构化事实与派发记录，原始版本历史不进入模型前缀。"""

import uuid
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Literal

active_plan = ContextVar("active_plan", default=())
active_state = ContextVar("active_dispatch_state", default=None)


@dataclass(frozen=True)
class Slot:
    name: str
    value: object
    source: str
    message_id: str
    version: int
    currency: str | None
    scope: str
    supersedes: int | None


def update_slots(state, work, reset):
    ledger = state.setdefault("intent", {"revision": 0, "slots": {}, "conflicts": []})
    ledger["revision"] += 1
    if reset:
        ledger.update(slots={}, conflicts=[])
    slots = ledger["slots"]
    for key, raw in work["constraints"].items():
        old = slots.get(key)
        if old and old["message_id"] == raw["message_id"]:
            continue
        value = raw.get("value", raw.get("excerpts", raw["source"]))
        conflict = old and (old["value"], old["currency"]) != (
            value,
            raw.get("currency"),
        )
        if conflict:
            ledger["conflicts"] = (
                ledger["conflicts"]
                + [
                    {
                        "previous": old,
                        "resolution": "latest_explicit",
                        "revision": ledger["revision"],
                    }
                ]
            )[-32:]
        slots[key] = asdict(
            Slot(
                key,
                value,
                raw["source"],
                raw["message_id"],
                ledger["revision"],
                raw.get("currency"),
                raw["scope"],
                old["version"] if old else None,
            )
        )
    ledger.update(
        goal=work["goal"],
        message_id=work["source_message_id"],
        referenced=work["referenced"],
        selected=work["selected"],
        excluded=work["excluded"],
        comparisons=work["comparisons"],
    )


@dataclass(frozen=True)
class Task:
    task_id: str
    agent: str
    demands: str
    permission: Literal["read_only"]
    intent_revision: int
    plan_task_id: str


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    task_id: str
    number: int


@dataclass(frozen=True)
class Result:
    attempt_id: str
    status: str
    summary: str
    evidence_refs: list[str]
    verified_product_ids: list[str]
    unverified_product_ids: list[str]


def expert_tools(role, tools):
    tools = list(tools)
    if role == "search_agent" and all(tool.is_read_only for tool in tools):
        return tools
    if role == "trade_agent" and all(
        tool.is_read_only and tool.name == "query_order_tool" for tool in tools
    ):
        return tools
    raise PermissionError("专家工具超出角色授权范围")


def resolve_plan(identifier):
    if not identifier:
        return None
    tasks = {t.id: t for t in active_plan.get()}
    task = tasks.get(identifier)
    if not task or task.state == "completed" or task.metadata.get("active_attempt"):
        raise ValueError("任务不存在、已完成或已有执行者")
    if any(i not in tasks or tasks[i].state != "completed" for i in task.blocked_by):
        raise ValueError("前置任务尚未完成")
    return task


def begin(agent, demands, plan=None):
    state = active_state.get()
    if state is None:
        raise RuntimeError("派发前需要绑定会话状态")
    plan_id = plan.id if plan else ""
    tasks = state.setdefault("dispatches", [])
    revision = state.get("intent", {}).get("revision", 0)
    item = next(
        (
            r
            for r in reversed(tasks)
            if r["task"]["agent"] == agent
            and r["task"].get("plan_task_id", "") == plan_id
            and r["task"]["demands"] == demands
            and r["task"]["intent_revision"] == revision
            and r["attempts"][-1]["status"] in ("failed", "unverified")
        ),
        None,
    )
    if item is None:
        task = Task(
            uuid.uuid4().hex,
            agent,
            demands,
            "read_only",
            revision,
            plan_id,
        )
        item = {"task": asdict(task), "attempts": []}
        tasks.append(item)
        if len(tasks) > 64:
            done = next(
                (r for r in tasks[:-1] if r["attempts"][-1]["status"] != "running"),
                None,
            )
            if done:
                tasks.remove(done)
    attempts = item["attempts"]
    number = attempts[-1]["attempt"]["number"] + 1 if attempts else 1
    attempt = Attempt(uuid.uuid4().hex, item["task"]["task_id"], number)
    row = {"attempt": asdict(attempt), "status": "running"}
    attempts.append(row)
    del attempts[:-8]
    if plan:
        plan.state = "in_progress"
        plan.metadata["active_attempt"] = attempt.attempt_id
    return row


def finish(row, decision, plan=None):
    if row is None:
        return
    attempt = row["attempt"]
    result = Result(
        attempt["attempt_id"],
        decision["status"],
        decision.get("summary", "")[:2000],
        decision.get("evidence_refs", []),
        decision.get("verified_product_ids", []),
        decision.get("unverified_product_ids", []),
    )
    row.update(status=result.status, result=asdict(result))
    decision.update(task_id=attempt["task_id"], attempt_id=result.attempt_id)
    if plan and plan.metadata.get("active_attempt") == result.attempt_id:
        plan.metadata.pop("active_attempt")
        plan.metadata.update(dispatch_id=attempt["task_id"], result=asdict(result))
        decision["plan_task_id"] = plan.id
        # 已核验的交付仍需主 Agent 审核。
        if result.status != "completed":
            plan.state = "pending"
