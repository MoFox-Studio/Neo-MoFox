"""
实现了一个简单的轮询策略（Round Robin Policy）用于选择模型进行请求处理。
每个请求会在提供的模型列表中循环选择，支持对每个模型进行一定次数的重试，并在重试后切换到下一个模型。
"""
from __future__ import annotations

import itertools
import threading
from typing import Any

from .base import Policy, RetrySessionBase
from .config import RoundRobinPolicyParams


class RoundRobinPolicy(Policy):
    """简单轮询：在 `model_set`（list[dict]）上循环选择。

    当前无可配置参数，参数模型为 ``RoundRobinPolicyParams``。
    """

    params_model = RoundRobinPolicyParams

    def __init__(self, params: RoundRobinPolicyParams | None = None) -> None:
        self._params = params or RoundRobinPolicyParams()
        self._lock = threading.Lock()
        self._counters: dict[str, itertools.count] = {}

    def new_session(self, *, model_set: Any, request_name: str) -> RetrySessionBase:
        if not isinstance(model_set, list) or not model_set:
            raise ValueError("model_set 必须是非空 list[dict]")
        if not all(isinstance(x, dict) for x in model_set):
            raise ValueError("model_set 必须是 list[dict]")

        key = request_name or "__default__"
        with self._lock:
            counter = self._counters.get(key)
            if counter is None:
                counter = itertools.count(0)
                self._counters[key] = counter
            start_idx = next(counter)

        return _RoundRobinSession(model_set=model_set, start_index=start_idx)


class _RoundRobinSession(RetrySessionBase):
    """简单轮询会话：从起始索引开始循环，失败时切换到下一个模型。"""

    def __init__(self, *, model_set: list[dict[str, Any]], start_index: int) -> None:
        super().__init__(model_set=model_set)
        self._current_index = start_index % len(model_set)

    def _select_first(self) -> int:
        return self._current_index

    def _pick_switch_target(self) -> int:
        return (self._current_index + 1) % len(self._models)
