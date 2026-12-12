"""
实现了加权轮询策略（Weighted Round Robin Policy）用于选择模型进行请求处理。

与 RoundRobinPolicy 的区别在于支持为每个模型配置权重：
- 权重来源优先级：构造参数 ``weights``（按 model_entry 的 ``_config_name``
  查询）> model_entry 的 ``weight`` 字段 > 缺省 1。
- 支持 ``smooth``（平滑加权轮询，nginx 同款算法）与 ``sequence``
  （按权重展开成固定序列循环）两种算法变体，通过构造函数 ``algorithm`` 参数选择。
- 所有参数（algorithm/weights）均在构造函数中声明并校验（fail-fast）。
- 轮转状态挂在 policy 实例上按 request_name 共享：生产环境中每个请求都会
  新建 session，跨请求的权重分布由共享计数器保证。
- 失败处理与 RoundRobinPolicy 一致：先在同一模型上重试（受 ``max_retry``
  限制），重试耗尽后按加权序列切换到下一个模型；权重不影响最大尝试次数的计算。
"""

from __future__ import annotations

import itertools
import threading
from typing import Any, Literal

from .utils import normalize_max_retry, retry_delay
from .base import ModelStep, Policy, PolicySession

WeightedAlgorithm = Literal["smooth", "sequence"]

_VALID_ALGORITHMS = ("smooth", "sequence")


def _normalize_weight(value: object) -> int:
    """权重规范化：缺省/非法/非正值一律回退为 1。

    配置层已做 fail-fast 校验，这里兜底防御直接构造 model_set 的调用方。
    """
    try:
        weight = int(value) if value is not None else 1
    except (TypeError, ValueError, OverflowError):
        return 1
    return weight if weight > 0 else 1


def _build_smooth_sequence(weights: list[int]) -> list[int]:
    """生成平滑加权轮询（nginx 同款算法）的确定性选择序列。

    序列周期为权重总和；例如 2:1 的权重产生 [0, 0, 1, 0, 0, 1, ...] 的
    平滑穿插顺序。全部权重相等时退化为普通轮询顺序。
    """
    total = sum(weights)
    current = [0] * len(weights)
    sequence: list[int] = []
    for _ in range(total):
        best_idx = 0
        best_value = float("-inf")
        for idx, weight in enumerate(weights):
            current[idx] += weight
            if current[idx] > best_value:
                best_value = current[idx]
                best_idx = idx
        current[best_idx] -= total
        sequence.append(best_idx)
    return sequence


class WeightedRoundRobinPolicy(Policy):
    """加权轮询：在 `model_set`（list[dict]）上按权重循环选择。"""

    def __init__(
        self,
        *,
        algorithm: WeightedAlgorithm = "smooth",
        weights: dict[str, int] | None = None,
    ) -> None:
        """
        初始化加权轮询策略。

        Args:
            algorithm: 轮询算法变体。
                - smooth: 平滑加权轮询（默认），请求序列穿插均匀。
                - sequence: 按权重展开成固定序列循环，行为最直观。
            weights: 模型权重字典，key 为模型配置名（model_entry 的
                ``_config_name``），value 为正整数；缺省或未命中的模型权重为 1。
                直接构造 model_set 的调用方也可在元素上写 ``weight`` 字段（优先级
                低于本参数）。

        Raises:
            ValueError: weights 不是字典，或含非正整数权重时。
        """
        if algorithm not in _VALID_ALGORITHMS:
            raise ValueError(
                f"weighted_round_robin 的 algorithm 必须是 {_VALID_ALGORITHMS} 之一，"
                f"收到: {algorithm!r}"
            )
        if weights is not None:
            if not isinstance(weights, dict):
                raise ValueError(
                    f"weighted_round_robin 的 weights 必须是字典"
                    f"（key 为模型配置名，value 为正整数），收到: {weights!r}"
                )
            for name, weight in weights.items():
                if (
                    isinstance(weight, bool)
                    or not isinstance(weight, int)
                    or weight <= 0
                ):
                    raise ValueError(
                        f"weighted_round_robin 的 weights['{name}'] 必须是正整数，"
                        f"收到: {weight!r}"
                    )
        self._algorithm: WeightedAlgorithm = algorithm
        self._weights_map: dict[str, int] | None = dict(weights) if weights else None
        self._lock = threading.Lock()
        # 按 request_name 共享的轮转计数器与序列缓存（跨请求生效）。
        # 序列取决于 model_set 的权重，首个会话到达时按其权重生成并缓存。
        self._counters: dict[str, itertools.count] = {}
        self._sequences: dict[str, list[int]] = {}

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
            start_pos = next(counter)

            sequence = self._sequences.get(key)
            if sequence is None:
                weights = [self._resolve_weight(m) for m in model_set]
                self._ensure_weights_match(model_set)
                if self._algorithm == "sequence":
                    sequence = [idx for idx, w in enumerate(weights) for _ in range(w)]
                else:
                    sequence = _build_smooth_sequence(weights)
                self._sequences[key] = sequence

        return _WeightedRoundRobinSession(
            model_set=model_set,
            sequence=sequence,
            start_pos=start_pos,
        )

    def _resolve_weight(self, model: dict[str, Any]) -> int:
        """解析单个模型的权重：构造参数 weights 优先，entry["weight"] 回退，缺省 1。"""
        if self._weights_map is not None:
            config_name = model.get("_config_name")
            if isinstance(config_name, str) and config_name in self._weights_map:
                return self._weights_map[config_name]
        return _normalize_weight(model.get("weight"))

    def _ensure_weights_match(self, model_set: list[dict[str, Any]]) -> None:
        """校验构造参数 weights 与 model_set 的匹配性（fail-fast）。

        配置了 weights 但没有任何 entry 的 _config_name 命中时，说明模型名拼写
        错误或 model_set 未携带 _config_name——权重将被静默忽略，因此直接报错。
        """
        if not self._weights_map:
            return
        config_names = {m.get("_config_name") for m in model_set}
        if not any(name in self._weights_map for name in config_names):
            raise ValueError(
                f"weighted_round_robin 的 weights 中没有任何模型配置名命中当前 "
                f"model_set 的 _config_name（weights keys = {sorted(self._weights_map)}，"
                f"model_set names = {sorted(str(n) for n in config_names)}）；"
                f"请检查模型名拼写"
            )


class _WeightedRoundRobinSession(PolicySession):
    def __init__(
        self,
        *,
        model_set: list[dict[str, Any]],
        sequence: list[int],
        start_pos: int,
    ) -> None:
        self._models = model_set
        self._sequence = sequence
        self._pos = start_pos
        self._idx = sequence[start_pos % len(sequence)]
        self._model_retry_used = 0

        # 尝试次数上限：每个模型至少试 1 次，并允许 max_retry 次重试。
        # 权重不参与该计算，避免放大失败时的重试次数。
        self._max_total_attempts = 0
        for m in model_set:
            self._max_total_attempts += 1 + normalize_max_retry(m.get("max_retry"))
        if self._max_total_attempts <= 0:
            self._max_total_attempts = len(model_set)

        self._attempts_used = 0

    def _pick_next_index(self) -> int:
        """从加权序列中取下一个模型索引（会话内推进，不影响共享计数器）。

        切换场景下跳过与当前模型相同的连续项：加权序列中同一模型可能连续
        出现多次，但失败切换的语义是"换一个模型"，重试次数已由 max_retry
        单独控制。
        """
        current = self._models[self._idx]
        if all(m is current for m in self._models):
            # 单模型（或全部同模型）时无需跳过，直接推进。
            self._pos += 1
            return self._sequence[self._pos % len(self._sequence)]
        while True:
            self._pos += 1
            next_idx = self._sequence[self._pos % len(self._sequence)]
            if self._models[next_idx] is not current:
                return next_idx

    def first(self) -> ModelStep:
        self._attempts_used = 1
        return ModelStep(
            model=self._models[self._idx],
            meta={
                "model_index": self._idx,
                "attempt": 1,
                "strategy": "weighted_round_robin",
            },
        )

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
                meta={
                    "model_index": self._idx,
                    "attempt": self._attempts_used,
                    "retry": self._model_retry_used,
                },
            )

        # 换下一个模型（按加权序列推进）
        switch_ordinal = max(1, self._model_retry_used + 1)
        delay = retry_delay(
            model=model,
            error=error,
            retry_ordinal=switch_ordinal,
        )
        self._idx = self._pick_next_index()
        self._model_retry_used = 0
        self._attempts_used += 1
        return ModelStep(
            model=self._models[self._idx],
            delay_seconds=delay,
            meta={
                "model_index": self._idx,
                "attempt": self._attempts_used,
                "switch": True,
            },
        )

    def record_success(self, *, latency: float = 0.0, tokens: int = 0) -> None:
        return None
