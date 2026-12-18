# 模型列表公共能力

`ModelLister` 是模型客户端的可选能力，用于查询模型供应商可列出的模型。它与聊天请求分离，不改变 `ChatModelClient` 协议，也不会借用聊天生成的客户端连接池。

## 公共契约

通过 `src.kernel.llm.model_client` 导入 `ProviderModelInfo`、`ModelLister` 和 `ModelClientRegistry`：

```python
from dataclasses import dataclass
from typing import Any, Protocol

@dataclass(frozen=True, slots=True)
class ProviderModelInfo:
    """单个供应商模型的统一信息视图。"""

    model_id: str
    display_name: str | None = None
    owned_by: str | None = None
    created_at: int | None = None  # Unix epoch 秒

class ModelLister(Protocol):
    """可选能力：列出模型供应商返回的模型。"""

    async def list_models(
        self, *, model_set: Any, timeout: float
    ) -> list[ProviderModelInfo]:
        """列出模型；调用方传入本次模型配置与超时预算。"""
        ...
```

`ProviderModelInfo` 为 frozen、slots 数据类。`model_id` 是规范模型标识：Gemini 条目去掉 `models/` 前缀，OpenAI 与 Anthropic 保留供应商返回的 ID；其余元数据由供应商响应提供，缺少时为 `None`。`created_at` 使用 epoch 秒。

registry 提供异步公开入口：

```python
from src.kernel.llm.model_client import ModelClientRegistry, ProviderModelInfo
from src.kernel.llm.types import ModelEntry

async def list_models(
    registry: ModelClientRegistry,
    model: ModelEntry,
) -> list[ProviderModelInfo]:
    """列出当前 registry 客户端支持的模型。"""
    return await registry.list_models_for_model(model, timeout=10.0)
```

`timeout` 是关键字参数，默认值为 `10.0` 秒。registry 按模型的 `client_type` 归一化规则定位实际注入的客户端，并检查该客户端是否实现可选 `list_models` 能力；它不会因为类型相同就绕过被注入的替身或自定义客户端。未实现该能力时抛出 `LLMProviderUnavailableError`，不会静默改走其他协议。HTTP 与 SDK 错误不会被吞掉或伪装成空列表。

`get_model_lister(client_type: object)` 可查询内置默认适配器是否提供列表能力；不支持时返回 `None`。它与 registry 使用相同的客户端类型归一化和别名映射。对自定义注入客户端，实际调用仍由该 registry 的客户端实例决定。

## 内置适配器与边界

| 客户端类型 | 实现方式 | 行为 |
|---|---|---|
| OpenAI Chat Completions | OpenAI SDK | 返回统一模型条目并支持分页 |
| OpenAI Responses | 继承 OpenAI 适配器能力 | 复用 OpenAI SDK 模型列表实现 |
| Gemini Developer API | Google GenAI SDK | 完整清单使用 `page_size=100` 并支持分页；去除模型 ID 的 `models/` 前缀 |
| Anthropic 官方 API | 单次列表调用复用的临时 HTTP 客户端 | 使用 SDK 一致的 `x-api-key` 与 `anthropic-version` 认证头并支持分页 |
| Anthropic 兼容网关 | 单次列表调用复用的临时 HTTP 客户端 | 保留 Bearer 认证约定并支持分页 |

模型列表请求使用独占的临时传输资源，不借用生成侧连接池；调用完成或失败后由本次操作释放资源。Anthropic 全部页面共享同一个临时 HTTP 客户端。`timeout` 和供应商配置中的超时取较小值，作为整次分页查询共用的预算；每页请求传入剩余预算，超时不会返回部分清单。

`ModelLister.list_models(..., first_page_only=True)` 是可选的首页探测参数，ProviderProbe 用它表达只检查首个 HTTP 响应；常规清单调用默认遍历所有可用分页。该控制参数与业务配置字典分离。

插件可直接用 [`llm_api.list_provider_models()`](../../guides/plugin-authoring/10-llm-api.md#按供应商名称发现远端模型) 按供应商名称列举模型，无需自行组装包含凭据的 `model_set`，也不要求本地已有模型。

分页由 SDK 或供应商响应协议决定。不能假定 OpenAI 兼容网关遵循某个固定官方游标格式；网关是否能分页取决于它实际返回的分页协议。若网关未提供可继续的分页信息，只能得到其响应所含条目。

Jev、Vertex AI 和无效 `client_type` 不提供此公共模型列表能力。已识别的 Bedrock 保留启动测活的 legacy 路径，但不因此获得新的 `ModelLister` 能力。

## 与启动测活的关系

启动测活通过 registry 复用适配器的模型列表实现，但测活只用于检查首个响应，不向测活结果或日志报告完整模型清单。Gemini 测活使用 `page_size=1`，不会为了健康检查遍历清单或发送生成请求。既有 OpenAI、Anthropic 路径保留 HTTP 状态可达性判断：例如 HTTP 403 表示端点给出了响应，不表示认证、模型生成或账户配额可用。

测活结果仍表示非生成探测状态，而不是模型清单，也不保证指定模型可生成、认证和计费均正常。无效类型、Jev 与 Vertex 在发出网络请求前拒绝；已识别 Bedrock 使用现存 legacy 测活实现。`ProviderProbeResult` 不因列表能力而增加字段。

## 离线示例

从仓库根目录运行 `uv run python examples/src/kernel/llm/model_listing_example.py`。示例向 `ModelClientRegistry` 注入仅在内存中返回固定结果的替身客户端；替身同时实现 `create` 与 `list_models`，不读取真实配置、不创建供应商 SDK、不访问网关或网络。结果只用于说明调用契约，不代表任何真实账户的模型清单。

## 相关文档

- [Model Client 模块](./README.md)
- [启动探测与默认资源边界](./provider_probe.md)
- [LLM 模块总览](../README.md)
