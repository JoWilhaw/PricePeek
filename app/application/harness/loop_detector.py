"""按会话实例检测无进展的重复调用，检测结果仅用于提示。"""

import hashlib
import json
from collections import deque


def digest(value):
    payload = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def business_result(value):
    # 仅移除检索包装层的观测元数据，保留商品内有效期、价格和库存。
    if isinstance(value, list):
        return [business_result(item) for item in value]
    if isinstance(value, dict) and "hits" in value:
        return {
            k: v
            for k, v in value.items()
            if k
            not in {"observed_at", "elapsed_ms", "result_ref", "request_id", "trace_id"}
        }
    return value


class LoopDetector:
    def __init__(self, window=6, threshold=3):
        if not 1 <= threshold <= window:
            raise ValueError("重复阈值必须在窗口范围内")
        self.history = deque(maxlen=window)
        self.threshold = threshold

    def observe(self, tool, args, result, status="success"):
        if status not in ("success", "error"):
            return None
        request = (tool, digest(args))
        raw = digest(result)
        business = (
            digest(business_result(result)) if tool == "product_search_tool" else raw
        )
        self.history.append((request, status, raw, business))
        repeats = 0
        for key, previous, _, fingerprint in reversed(self.history):
            if key == request:
                if (previous, fingerprint) != (status, business):
                    break
                repeats += 1
        if repeats >= self.threshold:
            return f"{tool} 相同参数与业务结果已出现 {repeats} 次，请调整查询或基于现有证据回答。"
