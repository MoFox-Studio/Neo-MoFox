"""
实现了一个简单的轮询策略（Round Robin Policy）用于选择模型进行请求处理。
每个请求会在提供的模型列表中循环选择，支持对每个模型进行一定次数的重试，并在重试后切换到下一个模型。
"""
from __future__ import annotations

import itertools
import threading
from typing import Any

from .utils import normalize_max_retry, retry_delay
from .base import ModelStep, Policy, PolicySession


class RoundRobinPolicy(Policy):
    """简单轮询：在 `model_set`（list[dict]）上循环选择。

    当前无可配置参数；policy_params 为空字典或未配置即可。
    未来新增参数时在此构造函数声明并校验（fail-fast），配置侧 policy_params
    原样透传，无需改动其他层。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, itertools.count] = {}

    def new_session(self, *, model_set: Any, request_name: str) -> PolicySession:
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


class _RoundRobinSession(PolicySession):
    def __init__(self, *, model_set: list[dict[str, Any]], start_index: int) -> None:
        self._models = model_set
        self._idx = start_index % len(model_set)
        self._model_retry_used = 0

        # 尝试次数上限：每个模型至少试 1 次，并允许 max_retry 次重试。
        self._max_total_attempts = 0
        for m in model_set:
            self._max_total_attempts += 1 + normalize_max_retry(m.get("max_retry"))
        if self._max_total_attempts <= 0:
            self._max_total_attempts = len(model_set)

        self._attempts_used = 0

    def first(self) -> ModelStep:
        self._attempts_used = 1
        return ModelStep(model=self._models[self._idx], meta={"model_index": self._idx, "attempt": 1})

    def next_after_error(self, error: BaseException) -> ModelStep:
        if self._attempts_used >= self._max_total_attempts:
            return ModelStep(model=None, meta={"reason": "exhausted"})

        model = self._models[self._idx]
        max_retry_int = normalize_max_retry(model.get("max_retry"))

        # 同模型重试
        if self._model_retry_used < max_retry_int:
            self._model_retry_used += 1
            self._attempts_used += 1
            delay = retry_delay(
                model=model,
                error=error,
                retry_ordinal=self._model_retry_used,
            )
            return ModelStep(
                model=model,
                delay_seconds=delay,
                meta={"model_index": self._idx, "attempt": self._attempts_used, "retry": self._model_retry_used},
            )

        # 换下一个模型
        switch_ordinal = max(1, self._model_retry_used + 1)
        delay = retry_delay(
            model=model,
            error=error,
            retry_ordinal=switch_ordinal,
        )
        self._idx = (self._idx + 1) % len(self._models)
        self._model_retry_used = 0
        self._attempts_used += 1
        return ModelStep(
            model=self._models[self._idx],
            delay_seconds=delay,
            meta={"model_index": self._idx, "attempt": self._attempts_used, "switch": True},
        )

    def record_success(self, *, latency: float = 0.0, tokens: int = 0) -> None:
        return None
