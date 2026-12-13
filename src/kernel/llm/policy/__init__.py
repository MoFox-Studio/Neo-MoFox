"""LLM policy 导出与默认策略工厂。"""

from __future__ import annotations

import inspect
import threading
from collections.abc import Callable
from typing import Any

from .base import ModelStep, Policy, RetrySessionBase
from .load_balanced import LoadBalancedPolicy
from .round_robin import RoundRobinPolicy
from .weighted_round_robin import WeightedRoundRobinPolicy


def create_policy(policy_name: str, **params: Any) -> Policy:
    """根据策略名称创建 policy 实例，参数透传给策略构造函数。

    参数名先经构造函数签名校验（fail-fast），未知参数名直接报错，
    避免"打错字 → 静默用默认值"。
    """
    if policy_name not in create_policy_supported_types:
        raise ValueError(f"Unsupported llm policy: {policy_name}")
    _validate_policy_params(policy_name, params)
    return create_policy_supported_types[policy_name](**params)


def _validate_policy_params(policy_name: str, params: dict[str, Any]) -> None:
    """校验策略参数名是否存在于对应构造函数签名中（fail-fast）。

    Args:
        policy_name: 策略名称
        params: 待透传的参数字典

    Raises:
        ValueError: 参数名不受支持时。
    """
    if not params:
        return
    signature = inspect.signature(create_policy_supported_types[policy_name])
    accepted = {
        name
        for name, param in signature.parameters.items()
        if param.kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    if any(
        name == "kwargs" and param.kind == inspect.Parameter.VAR_KEYWORD
        for name, param in signature.parameters.items()
    ):
        return
    unknown = set(params) - accepted
    if unknown:
        raise ValueError(
            f"策略 '{policy_name}' 不支持参数: {sorted(unknown)}，"
            f"可用参数: {sorted(accepted)}"
        )


# 策略名 -> 策略类，用于参数签名校验
create_policy_supported_types: dict[str, type] = {
    "round_robin": RoundRobinPolicy,
    "load_balanced": LoadBalancedPolicy,
    "weighted_round_robin": WeightedRoundRobinPolicy,
}


def _builtin_default_policy_factory() -> Policy:
    """内建默认 policy 工厂。"""
    return LoadBalancedPolicy()


_default_policy_factory: Callable[[], Policy] = _builtin_default_policy_factory
_default_policy_lock = threading.Lock()
_default_policy_instance: Policy | None = None

# 任务级 policy 实例缓存：(策略名, 排序后的参数元组) -> Policy 实例。
# 同一批 (名, 参数) 共享实例，使轮询计数与负载统计跨请求生效；
# 不同配置的任务互不串扰。
_task_policy_lock = threading.Lock()
_task_policy_cache: dict[tuple[str, tuple[tuple[str, Any], ...]], Policy] = {}

# model_set 元素上携带任务级策略信息的 stamp 键
POLICY_NAME_STAMP = "_policy_name"
POLICY_PARAMS_STAMP = "_policy_params"


def _normalize_cache_value(value: Any) -> Any:
    """将参数值递归转换为可哈希形态，用于实例缓存 key。

    bool -> 带类型标记的元组（避免 True 与 1 哈希相等导致缓存碰撞）；
    dict -> 排序后的嵌套元组；list/tuple -> 元组；其余原样。
    """
    if isinstance(value, bool):
        return ("__bool__", value)
    if isinstance(value, dict):
        return tuple(
            (k, _normalize_cache_value(v))
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
        )
    if isinstance(value, (list, tuple)):
        return tuple(_normalize_cache_value(v) for v in value)
    return value


def resolve_policy(model_set: Any) -> Policy:
    """根据 model_set 上的策略 stamp 解析出应使用的 Policy 实例。

    - model_set 元素带 ``_policy_name`` stamp 时，按 (策略名, 参数) 取缓存实例；
      参数经构造函数签名校验，未知参数名直接抛错（fail-fast）。
    - 无 stamp 时回退到全局默认策略（``create_default_policy()``）。

    Args:
        model_set: 模型集合（list[dict]），元素可携带策略 stamp。

    Returns:
        Policy: 可跨请求复用的 policy 实例。
    """
    if not isinstance(model_set, list) or not model_set:
        return create_default_policy()

    first = model_set[0]
    if not isinstance(first, dict):
        return create_default_policy()

    policy_name = first.get(POLICY_NAME_STAMP)
    if not policy_name:
        return create_default_policy()

    policy_name = str(policy_name)
    raw_params = first.get(POLICY_PARAMS_STAMP)
    params: dict[str, Any] = dict(raw_params) if isinstance(raw_params, dict) else {}

    if policy_name not in create_policy_supported_types:
        raise ValueError(f"Unsupported llm policy: {policy_name}")
    _validate_policy_params(policy_name, params)

    cache_key = (
        policy_name,
        tuple(
            (k, _normalize_cache_value(v))
            for k, v in sorted(params.items(), key=lambda kv: kv[0])
        ),
    )
    with _task_policy_lock:
        policy = _task_policy_cache.get(cache_key)
        if policy is None:
            policy = create_policy(policy_name, **params)
            _task_policy_cache[cache_key] = policy
        return policy


def set_default_policy_factory(factory: Callable[[], Policy] | None) -> None:
    """设置默认 policy 工厂。

    上层可在初始化阶段通过依赖注入传入自定义工厂；传入 None 时恢复内建默认。
    """
    global _default_policy_factory, _default_policy_instance
    with _default_policy_lock:
        _default_policy_factory = factory or _builtin_default_policy_factory
        _default_policy_instance = None


def create_default_policy() -> Policy:
    """创建默认 policy。

    由上层通过依赖注入提供默认 policy 工厂；若未注入，则回退到内建默认
    load_balanced。同一默认工厂会复用一个 policy 实例，使轮询计数与负载均衡
    统计能够跨请求生效。调用 set_default_policy_factory 会重置该缓存。
    """
    global _default_policy_instance
    with _default_policy_lock:
        if _default_policy_instance is None:
            _default_policy_instance = _default_policy_factory()
        return _default_policy_instance


__all__ = [
    "Policy",
    "RetrySessionBase",
    "ModelStep",
    "LoadBalancedPolicy",
    "RoundRobinPolicy",
    "WeightedRoundRobinPolicy",
    "create_policy",
    "create_default_policy",
    "set_default_policy_factory",
    "resolve_policy",
    "POLICY_NAME_STAMP",
    "POLICY_PARAMS_STAMP",
]
