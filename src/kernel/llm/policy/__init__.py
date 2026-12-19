"""LLM policy 导出与默认策略工厂。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from .base import ModelStep, Policy, RetrySessionBase
from .config import (
    POLICY_NAMES,
    LoadBalancedPolicyParams,
    PolicyName,
    PolicyParams,
    RoundRobinPolicyParams,
    WeightedRoundRobinPolicyParams,
)
from .load_balanced import LoadBalancedPolicy
from .round_robin import RoundRobinPolicy
from .weighted_round_robin import WeightedRoundRobinPolicy


@dataclass(frozen=True)
class PolicySpec:
    """单个调度策略的注册信息。"""

    name: str
    policy_cls: type[Policy]
    params_cls: type[PolicyParams]


POLICY_SPECS: dict[str, PolicySpec] = {
    "load_balanced": PolicySpec(
        name="load_balanced",
        policy_cls=LoadBalancedPolicy,
        params_cls=LoadBalancedPolicyParams,
    ),
    "round_robin": PolicySpec(
        name="round_robin",
        policy_cls=RoundRobinPolicy,
        params_cls=RoundRobinPolicyParams,
    ),
    "weighted_round_robin": PolicySpec(
        name="weighted_round_robin",
        policy_cls=WeightedRoundRobinPolicy,
        params_cls=WeightedRoundRobinPolicyParams,
    ),
}


def get_policy_spec(policy_name: str) -> PolicySpec:
    """按策略名获取注册信息，未知策略名直接报错。"""
    spec = POLICY_SPECS.get(policy_name)
    if spec is None:
        raise ValueError(f"Unsupported llm policy: {policy_name}")
    return spec


def validate_policy_params(
    policy_name: str,
    raw_params: Mapping[str, Any] | BaseModel | None = None,
) -> PolicyParams:
    """将原始参数字典校验为对应策略的参数模型。"""
    spec = get_policy_spec(policy_name)
    if raw_params is None:
        raw_params = {}
    if isinstance(raw_params, spec.params_cls):
        return raw_params
    if isinstance(raw_params, BaseModel):
        raw_params = raw_params.model_dump()
    return spec.params_cls.model_validate(raw_params)


def create_policy(
    policy_name: str,
    params: Mapping[str, Any] | BaseModel | None = None,
) -> Policy:
    """根据策略名称创建 policy 实例，参数经对应 Pydantic 模型校验。"""
    spec = get_policy_spec(policy_name)
    validated = validate_policy_params(policy_name, params)
    return spec.policy_cls(validated)


def _builtin_default_policy_factory() -> Policy:
    """内建默认 policy 工厂。"""
    return LoadBalancedPolicy()


_default_policy_factory: Callable[[], Policy] = _builtin_default_policy_factory
_default_policy_lock = threading.Lock()
_default_policy_instance: Policy | None = None

# 任务级 policy 实例缓存：(策略名, 规范化参数 JSON) -> Policy 实例。
# 同一批 (名, 参数) 共享实例，使轮询计数与负载统计跨请求生效；
# 不同配置的任务互不串扰。
_task_policy_lock = threading.Lock()
_task_policy_cache: dict[tuple[str, str], Policy] = {}

# model_set 元素上携带任务级策略信息的 stamp 键
POLICY_NAME_STAMP = "_policy_name"
POLICY_PARAMS_STAMP = "_policy_params"


def _canonical_params_key(params: PolicyParams) -> str:
    """生成参数的规范化 JSON 字符串，作为实例缓存键。"""
    return json.dumps(
        params.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def resolve_policy(model_set: Any) -> Policy:
    """根据 model_set 上的策略 stamp 解析出应使用的 Policy 实例。

    - model_set 元素带 ``_policy_name`` stamp 时，按 (策略名, 规范化参数) 取缓存实例；
      参数经对应 Pydantic 模型校验，非法参数直接抛错（fail-fast）。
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

    validated = validate_policy_params(policy_name, params)
    cache_key = (policy_name, _canonical_params_key(validated))
    with _task_policy_lock:
        policy = _task_policy_cache.get(cache_key)
        if policy is None:
            policy = create_policy(policy_name, validated)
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
    "PolicySpec",
    "POLICY_SPECS",
    "POLICY_NAMES",
    "PolicyName",
    "PolicyParams",
    "RoundRobinPolicyParams",
    "LoadBalancedPolicyParams",
    "WeightedRoundRobinPolicyParams",
    "get_policy_spec",
    "validate_policy_params",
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
