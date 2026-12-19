"""策略参数的 Pydantic 配置模型。

每个策略通过 ``params_model`` 声明自己的参数模型；配置层与
``create_policy`` / ``resolve_policy`` 统一使用这些模型完成校验与规范化。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

POLICY_NAMES: tuple[str, ...] = (
    "load_balanced",
    "round_robin",
    "weighted_round_robin",
)

PolicyName = Literal["load_balanced", "round_robin", "weighted_round_robin"]

NonNegativeFloat = Annotated[
    float,
    Field(strict=True, ge=0, allow_inf_nan=False),
]
PositiveInt = Annotated[
    int,
    Field(strict=True, gt=0),
]


class PolicyParams(BaseModel):
    """策略参数模型基类：禁止未知字段，实例不可变。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class RoundRobinPolicyParams(PolicyParams):
    """简单轮询策略参数（无配置项）。"""


class LoadBalancedPolicyParams(PolicyParams):
    """负载均衡策略参数。"""

    critical_penalty_multiplier: NonNegativeFloat = Field(
        default=5.0,
        description="严重错误的惩罚倍数",
        json_schema_extra={"step": 0.1},
    )
    default_penalty_increment: NonNegativeFloat = Field(
        default=1.0,
        description="默认惩罚增量",
        json_schema_extra={"step": 0.1},
    )
    latency_weight: NonNegativeFloat = Field(
        default=200.0,
        description="延迟权重",
        json_schema_extra={"step": 1},
    )
    penalty_weight: NonNegativeFloat = Field(
        default=300.0,
        description="失败惩罚权重",
        json_schema_extra={"step": 1},
    )
    usage_penalty_weight: NonNegativeFloat = Field(
        default=1000.0,
        description="使用惩罚权重",
        json_schema_extra={"step": 1},
    )


class WeightedRoundRobinPolicyParams(PolicyParams):
    """加权轮询策略参数。"""

    weights: dict[str, PositiveInt] = Field(
        default_factory=dict,
        description="模型权重字典，key 为模型配置名，value 为正整数",
        json_schema_extra={"kind": "model_weights", "step": 1},
    )


__all__ = [
    "POLICY_NAMES",
    "PolicyName",
    "NonNegativeFloat",
    "PositiveInt",
    "PolicyParams",
    "RoundRobinPolicyParams",
    "LoadBalancedPolicyParams",
    "WeightedRoundRobinPolicyParams",
]
