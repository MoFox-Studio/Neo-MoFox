"""LLM 模块类型定义

提供 LLM 模块使用的类型别名和 TypedDict 定义。
"""

from enum import Enum
from typing import Any, TypeAlias, TypedDict


class RequestType(str, Enum):
    """LLM 请求类型。"""

    COMPLETIONS = "completions"
    EMBEDDINGS = "embeddings"
    RERANK = "rerank"


class ModelEntryMeta(TypedDict, total=False):
    """模型配置条目的可选元数据键。

    由配置层（``get_task()``）或策略 stamp 机制填充，直接构造 model_set
    的调用方可省略：

    - ``weight``: 调度权重（正整数），weighted_round_robin 的回退来源之一
    - ``_config_name``: 模型配置名，策略按此查询 policy_params 中的 per-model 参数
    - ``_policy_name``: 任务级调度策略名（stamp）
    - ``_policy_params``: 任务级策略参数（stamp），按策略 Pydantic 参数模型校验后透传
    """

    weight: int
    _config_name: str
    _policy_name: str
    _policy_params: dict[str, Any]


class ModelEntry(ModelEntryMeta, total=True):
    """模型配置条目

    定义单个 LLM 模型的完整配置信息。
    """

    api_provider: str
    base_url: str
    model_identifier: str
    api_key: str
    client_type: str
    max_retry: int
    timeout: float
    retry_interval: float
    price_in: float
    cache_hit_price_in: float
    price_out: float
    temperature: float
    max_tokens: int
    max_context: int
    tool_call_compat: bool
    force_stream_mode: bool
    extra_params: dict[str, Any]


# 模型集合类型：一组可用的模型配置
ModelSet: TypeAlias = list[ModelEntry]


__all__ = [
    "RequestType",
    "ModelEntry",
    "ModelEntryMeta",
    "ModelSet",
]
