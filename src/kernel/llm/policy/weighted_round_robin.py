"""
实现了加权轮询策略（Weighted Round Robin Policy）用于选择模型进行请求处理。

与 RoundRobinPolicy 的区别在于支持为每个模型配置权重：
- 权重来源优先级：构造参数 ``weights``（按 model_entry 的 ``_config_name``
  查询）> model_entry 的 ``weight`` 字段 > 缺省 1。
- 采用在线平滑加权轮询（nginx 同款算法）：每次选择时对每个模型执行
  "当前权重累加有效权重 → 选累计最大者 → 扣除总权重"，调度状态为每个
  模型的一个整数游标，空间复杂度 O(N)，无需预生成调度序列。
- 调度状态按 model_set 指纹（模型标识 + 解析后权重的元组）共享：同一
  model_set 的请求跨会话平滑轮转；不同 model_set（即使 request_name
  相同）各自独立，互不串扰。
- 失败处理：先在同一模型上重试（受 ``max_retry`` 限制）；重试耗尽后切换
  时**优先选择本会话尚未尝试过的模型**，保证每个模型至少获得一次独立
  尝试额度；全部模型都试过后才允许回到已试过的模型（按在线平滑选择）。
  权重不参与最大尝试次数的计算，避免放大失败时的重试次数。
- 所有参数均在构造函数中声明并校验（fail-fast）。
"""

from __future__ import annotations

import threading
from typing import Any

from .base import Policy, RetrySessionBase


def _normalize_weight(value: object) -> int:
    """权重规范化：缺省/非法/非正值一律回退为 1。

    配置层已做 fail-fast 校验，这里兜底防御直接构造 model_set 的调用方。
    """
    try:
        weight = int(value) if value is not None else 1
    except (TypeError, ValueError, OverflowError):
        return 1
    return weight if weight > 0 else 1


class WeightedRoundRobinPolicy(Policy):
    """加权轮询：在 `model_set`（list[dict]）上按权重平滑选择。"""

    def __init__(self, *, weights: dict[str, int] | None = None) -> None:
        """
        初始化加权轮询策略。

        Args:
            weights: 模型权重字典，key 为模型配置名（model_entry 的
                ``_config_name``），value 为正整数；缺省或未命中的模型权重为 1。
                直接构造 model_set 的调用方也可在元素上写 ``weight`` 字段（优先级
                低于本参数）。

        Raises:
            ValueError: weights 不是字典，或含非正整数权重时。
        """
        if weights is not None:
            if not isinstance(weights, dict):
                raise ValueError(
                    "weighted_round_robin 的 weights 必须是字典"
                    "（key 为模型配置名，value 为正整数），"
                    f"收到: {weights!r}"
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
        self._weights_map: dict[str, int] | None = dict(weights) if weights else None
        self._lock = threading.Lock()
        # 按 model_set 指纹共享的在线调度状态（每模型的当前权重游标）。
        # 不同 model_set（即使 request_name 相同）各自独立，互不串扰。
        self._smooth_states: dict[tuple, list[int]] = {}

    def new_session(self, *, model_set: Any, request_name: str) -> RetrySessionBase:
        if not isinstance(model_set, list) or not model_set:
            raise ValueError("model_set 必须是非空 list[dict]")
        if not all(isinstance(x, dict) for x in model_set):
            raise ValueError("model_set 必须是 list[dict]")

        self._ensure_weights_match(model_set)
        fingerprint = self._fingerprint(model_set)
        with self._lock:
            state = self._smooth_states.get(fingerprint)
            if state is None:
                state = [0] * len(model_set)
                self._smooth_states[fingerprint] = state

        return _WeightedRoundRobinSession(
            policy=self,
            model_set=model_set,
            state=state,
            lock=self._lock,
        )

    def for_subset(
        self, *, configured: list[dict[str, Any]], candidates: list[dict[str, Any]],
    ) -> WeightedRoundRobinPolicy:
        """在完整配置上校验权重，允许受限候选集只包含使用默认权重的模型。

        Args:
            configured: 过滤前的任务模型集合。
            candidates: 本次续轮实际允许调度的模型子集。

        Returns:
            仍有显式权重可用时复用原策略，否则仅在该子集内使用条目权重或默认值。
        """
        if not self._weights_map or any(m.get("_config_name") in self._weights_map for m in candidates):
            return self
        self._ensure_weights_match(configured)
        return WeightedRoundRobinPolicy()

    def _fingerprint(self, model_set: list[dict[str, Any]]) -> tuple:
        """计算 model_set 指纹：(模型标识, 解析后权重) 的元组。

        指纹相同的 model_set 共享在线调度状态；不同集合各自独立，
        避免 request_name 冲突导致的序列串扰。
        """
        fingerprint: list[tuple[str, int]] = []
        for m in model_set:
            name = m.get("_config_name")
            if not isinstance(name, str) or not name:
                name = str(m.get("model_identifier", "unknown"))
            fingerprint.append((name, self._resolve_weight(m)))
        return tuple(fingerprint)

    def _resolve_weight(self, model: dict[str, Any]) -> int:
        """解析单个模型的权重：构造参数 weights 优先，entry["weight"] 回退，缺省 1。

        Raises:
            ValueError: entry["weight"] 存在但不是整数（如 2.9 会被拒绝而非截断）。
        """
        if self._weights_map is not None:
            config_name = model.get("_config_name")
            if isinstance(config_name, str) and config_name in self._weights_map:
                return self._weights_map[config_name]
        raw_weight = model.get("weight")
        if raw_weight is not None and not isinstance(raw_weight, int):
            if isinstance(raw_weight, bool) or not isinstance(raw_weight, float):
                return _normalize_weight(raw_weight)
            raise ValueError(
                f"model_entry['weight'] 必须是整数，收到: {raw_weight!r}"
                f"（模型: {model.get('_config_name', model.get('model_identifier'))}）；"
                f"如需非整数权重请改用配置层 policy_params.weights"
            )
        return _normalize_weight(raw_weight)

    def _pick_next_index(
        self, model_set: list[dict[str, Any]], state: list[int]
    ) -> int:
        """在线平滑加权轮询的单步选择（需在锁内调用）。

        每个模型的当前权重累加其有效权重，选累计最大者并扣除总权重。
        单一 model_set 的连续调用产出平滑穿插的选择顺序（如 2:1 权重
        产出 a b a a b a ... 循环，比例精确 2:1）。
        """
        total = 0
        best_idx = 0
        best_value = float("-inf")
        for idx, model in enumerate(model_set):
            weight = self._resolve_weight(model)
            total += weight
            state[idx] += weight
            if state[idx] > best_value:
                best_value = state[idx]
                best_idx = idx
        state[best_idx] -= total
        return best_idx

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
                "weighted_round_robin 的 weights 中没有任何模型配置名命中当前 "
                f"model_set 的 _config_name（weights keys = {sorted(self._weights_map)}，"
                f"model_set names = {sorted(str(n) for n in config_names)}）；"
                "请检查模型名拼写"
            )


class _WeightedRoundRobinSession(RetrySessionBase):
    """加权轮询会话：首选模型按在线平滑选择，失败转移优先未试过的模型。"""

    def __init__(
        self,
        *,
        policy: WeightedRoundRobinPolicy,
        model_set: list[dict[str, Any]],
        state: list[int],
        lock: threading.Lock,
    ) -> None:
        super().__init__(model_set=model_set)
        self._policy = policy
        self._state = state
        self._lock = lock
        # 本会话已尝试过的模型索引：失败转移时优先切换到未试过的模型，
        # 保证每个模型至少获得一次独立尝试额度。
        self._tried_indices: set[int] = set()

    def _select_first(self) -> int:
        """首选模型由在线平滑加权选择确定（跨请求共享轮转状态）。"""
        with self._lock:
            index = self._policy._pick_next_index(self._models, self._state)
        self._tried_indices.add(index)
        return index

    def _pick_switch_target(self) -> int:
        """失败转移的模型选择：未试过的优先，其次回退在线平滑选择。

        无论走哪条路径，选中的模型都会记入 ``_tried_indices``，避免
        "选中但未记录" 导致后续切换反复命中同一模型、抢占其他模型的
        尝试额度。
        """
        untried = [
            idx for idx in range(len(self._models)) if idx not in self._tried_indices
        ]
        if untried:
            index = untried[0]
        else:
            with self._lock:
                index = self._policy._pick_next_index(self._models, self._state)
        self._tried_indices.add(index)
        return index

    def _first_meta(self, index: int) -> dict[str, Any]:
        return {
            "model_index": index,
            "attempt": 1,
            "strategy": "weighted_round_robin",
        }
