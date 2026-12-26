# 模型列表公共能力

`ModelLister` 是模型客户端的可选能力，用于查询模型供应商可列出的模型。它与聊天请求分离，不改变 `ChatModelClient` 协议，也不会借用聊天生成的客户端连接池。

## 公共契约

通过 `src.kernel.llm.model_client` 导入 `ProviderModelInfo`、`ModelLister` 和 `ModelClientRegistry`：

```python
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

@dataclass(frozen=True, slots=True)
class ProviderModelInfo:
    """单个供应商模型的统一信息视图。"""

    model_id: str
    display_name: str | None = None
    owned_by: str | None = None
    created_at: int | None = None  # Unix epoch 秒

@runtime_checkable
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

`get_model_lister(client_type)` 只根据客户端类型和别名分发表构造无状态的 `OpenAIModelLister`（含 Responses）、`AnthropicModelLister` 或 `GeminiModelLister`，不创建聊天客户端，也不参与启动测活。聊天客户端原有的 `list_models` 方法委托给相同实现。注册表只对自己装配且未被替换的默认实例使用工厂；注入实例必须自行实现可调用的 `list_models`。已识别的 Bedrock 返回 `None`，未知类型直接报错。

默认供应商清单入口位于 `src/kernel/llm/lister.py`：

```python
from src.kernel.llm.model_client import ProviderModelInfo
from src.kernel.llm.lister import list_provider_models

models: list[ProviderModelInfo] = await list_provider_models(
    provider, timeout=10.0, trust_env=False,
)
```

`provider` 只需提供 `client_type`、`get_api_key()` 与 `build_transport_entry(key=..., extra_params=...)`。入口先按 `client_type` 确认默认适配器支持清单，再读取密钥并构造默认传输条目，因此不支持的协议不会读取或轮询凭据。该入口位于内核层，不依赖 Core/App 的配置实现，也不经过启动测活；HTTP 与 SDK 错误原样传播。

## 内置适配器与边界

| 客户端类型 | 实现方式 | 行为 |
|---|---|---|
| OpenAI Chat Completions | OpenAI SDK | 返回统一模型条目并支持分页 |
| OpenAI Responses | 继承 OpenAI 适配器能力 | 复用 OpenAI SDK 模型列表实现 |
| Gemini Developer API | Google GenAI SDK | 完整清单使用 `page_size=100` 并支持分页；去除模型 ID 的 `models/` 前缀 |
| Anthropic 官方 API | 单次列表调用复用的临时 HTTP 客户端 | 使用 SDK 一致的 `x-api-key` 与 `anthropic-version` 认证头并支持分页 |
| Anthropic 兼容网关 | 单次列表调用复用的临时 HTTP 客户端 | 保留 Bearer 认证约定并支持分页 |

模型列表请求使用独占的临时传输资源，不借用生成侧连接池；调用完成或失败后由本次操作释放资源。Anthropic 全部页面共享同一个临时 HTTP 客户端。`timeout` 和供应商配置中的超时取较小值，作为整次分页查询共用的预算；每页请求传入剩余预算，超时不会返回部分清单。

`list_models` 始终查询完整清单。每一页都要有合法的 JSON 容器：OpenAI 与 Anthropic 要求 `data` 为列表，Gemini 要求 `models` 为列表。空列表有效，`{}` 无效。非法或重复的续页游标会抛错；Gemini 的 `nextPageToken` 为 `null`、缺失或空串表示结束。失败时不返回已收集的部分结果。

插件可直接用 [`llm_api.list_provider_models()`](../../guides/plugin-authoring/10-llm-api.md#按供应商配置节发现远端模型) 传入供应商配置节（如已保存配置节或未保存的页面草稿构造的 `APIProviderSection`），无需自行组装包含凭据的 `model_set`，也不要求本地已有模型；插件入口使用传入配置节调用 Kernel 的默认清单入口。

分页由 SDK 或供应商响应协议决定。不能假定 OpenAI 兼容网关遵循某个固定官方游标格式；网关是否能分页取决于它实际返回的分页协议。若网关未提供可继续的分页信息，只能得到其响应所含条目。

Jev、Vertex AI 和无效 `client_type` 不提供此公共模型列表能力。已识别的 Bedrock 保留启动测活的公共 HTTP 探测路径，但不因此获得 `ModelLister` 能力。

## 与启动测活的关系

[启动测活](./provider_probe.md)不调用 `list_models`，只检查首次响应的 HTTP 状态和资源清理结果。Gemini 直接请求 `pageSize=1`，不经过清单分页器。HTTP 403 会得到 `unverified`；HTTP 200 加 `{}` 可以通过测活，却会在插件查询完整清单时抛出协议错误。

## 离线示例

从仓库根目录运行 `uv run python examples/src/kernel/llm/model_listing_example.py`。示例向 `ModelClientRegistry` 注入仅在内存中返回固定结果的替身客户端；替身同时实现 `create` 与 `list_models`，不读取真实配置、不创建供应商 SDK、不访问网关或网络。结果只用于说明调用契约，不代表任何真实账户的模型清单。

## 相关文档

- [Model Client 模块](./README.md)
- [启动探测与默认资源边界](./provider_probe.md)
- [LLM 模块总览](../README.md)
