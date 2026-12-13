"""
定义了一个用于 LLM 重试策略的基础模块，
包括 ModelStep 数据类、RetrySessionBase 重试骨架基类和 Policy 协议接口。

这些组件用于描述和执行基于模型输出的重试计划。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .utils import normalize_max_retry, retry_delay


@dataclass(frozen=True, slots=True)
class ModelStep:
    """下一步执行计划。

    - model=None 表示策略耗尽，应停止重试并把最后一次异常抛给上层。
    - delay_seconds 由 policy 决定（例如 retry_interval）。
    """

    model: dict[str, Any] | None
    delay_seconds: float = 0.0
    meta: dict[str, Any] | None = None


class RetrySessionBase:
    """重试骨架基类：同模型重试 → 切换模型 → 耗尽，全项目唯一一份实现。

    所有策略会话（round_robin / weighted_round_robin / load_balanced）
    继承本类，只需决定两件事：
    - 首选/切换模型怎么选：实现 ``_select_first()`` 与
      ``_pick_switch_target()``（返回模型索引）
    - 状态/统计挂钩：按需覆写 ``_after_first`` / ``_before_error_handling`` /
      ``_after_switch`` / ``_retry_allowed`` / ``_on_exhausted`` 等空钩子

    meta 结构约定：``model_index``（当前模型索引）、``attempt``（第几次尝试）、
    ``retry``（当前模型第几次重试）、``switch``（本次是否切换了模型）。
    """

    def __init__(self, *, model_set: list[dict[str, Any]]) -> None:
        self._models = model_set
        # 当前尝试的模型索引（first()/切换时更新）
        self._current_index = 0
        self._model_retry_used = 0
        self._attempts_used = 0

        # 尝试次数上限：每个模型至少试 1 次，并允许各自 max_retry 次重试。
        self._max_total_attempts = 0
        for m in model_set:
            self._max_total_attempts += 1 + normalize_max_retry(m.get("max_retry"))
        if self._max_total_attempts <= 0:
            self._max_total_attempts = len(model_set)

    # ------------------------------------------------------------------
    # 子类钩子
    # ------------------------------------------------------------------

    def _select_first(self) -> int:
        """选择首选模型索引。"""
        raise NotImplementedError

    def _pick_switch_target(self) -> int:
        """重试耗尽后选择切换目标模型索引。"""
        raise NotImplementedError

    def _first_meta(self, index: int) -> dict[str, Any]:
        """first() 的 meta 扩展点，子类可覆写追加字段。"""
        return {"model_index": index, "attempt": 1}

    def _retry_allowed(self, model: dict[str, Any], max_retry: int) -> bool:
        """是否允许当前模型继续重试，子类可覆写收紧条件。"""
        return self._model_retry_used < max_retry

    def _before_error_handling(
        self, model: dict[str, Any], error: BaseException
    ) -> None:
        """next_after_error 进入时的挂钩（如 LB 的失败罚分），默认无操作。"""

    def _after_first(self, index: int, model: dict[str, Any]) -> None:
        """first() 选中模型后的挂钩，默认无操作。"""

    def _after_switch(self, index: int, model: dict[str, Any]) -> None:
        """切换到新模型后的挂钩，默认无操作。"""

    def _on_exhausted(self) -> None:
        """尝试耗尽返回 exhausted 前的挂钩（如 LB 释放占用），默认无操作。"""

    # ------------------------------------------------------------------
    # 骨架
    # ------------------------------------------------------------------

    def first(self) -> ModelStep:
        """发起首次尝试：首选模型由 ``_select_first()`` 确定。"""
        self._current_index = self._select_first()
        self._model_retry_used = 0
        self._attempts_used = 1
        model = self._models[self._current_index]
        self._after_first(self._current_index, model)
        return ModelStep(model=model, meta=self._first_meta(self._current_index))

    def next_after_error(self, error: BaseException) -> ModelStep:
        if self._attempts_used >= self._max_total_attempts:
            # 与旧实现保持一致：即使本次尝试不再推进，失败罚分等错误
            # 处理挂钩仍然执行（LB 依赖这一点在耗尽时记录罚分并释放占用）。
            self._before_error_handling(
                self._models[self._current_index], error
            )
            self._on_exhausted()
            return ModelStep(model=None, meta={"reason": "exhausted"})

        index = self._current_index
        model = self._models[index]
        self._before_error_handling(model, error)

        max_retry_int = normalize_max_retry(model.get("max_retry"))

        # 同模型重试
        if self._retry_allowed(model, max_retry_int):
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
                    "model_index": index,
                    "attempt": self._attempts_used,
                    "retry": self._model_retry_used,
                },
            )

        # 换下一个模型
        switch_ordinal = max(1, self._model_retry_used + 1)
        delay = retry_delay(
            model=model,
            error=error,
            retry_ordinal=switch_ordinal,
        )
        self._current_index = self._pick_switch_target()
        self._model_retry_used = 0
        self._attempts_used += 1
        new_model = self._models[self._current_index]
        self._after_switch(self._current_index, new_model)
        return ModelStep(
            model=new_model,
            delay_seconds=delay,
            meta={
                "model_index": self._current_index,
                "attempt": self._attempts_used,
                "switch": True,
            },
        )

    def record_success(self, *, latency: float = 0.0, tokens: int = 0) -> None:
        """成功反馈挂钩，默认无操作；需要统计的策略（如 LB）覆写。"""
        return None


class Policy(Protocol):
    def new_session(
        self, *, model_set: Any, request_name: str
    ) -> RetrySessionBase:
        ...
