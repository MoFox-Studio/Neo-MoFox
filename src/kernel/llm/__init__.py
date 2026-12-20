"""LLM request framework.

对齐《MoFox 重构指导总览》中 kernel/llm 设计稿：
- `LLMRequest`：构建 payloads 并发起请求
- `LLMResponse`：同时支持 `await`（收集全量）与 `async for`（流式）
- `LLMPayload`：`role + content` 的标准消息单元

本模块不依赖 core/config 的实现细节；上层需要传入 `model_set`：
- `list[dict]`，每个元素表示一个“模型实例”的完整配置（api_provider/base_url/model_identifier/api_key/...）。

负载均衡与重试策略由 `kernel.llm.policy` 承担。
"""

from .roles import ROLE
from .context import LLMContextManager, ReminderSourceSpec
from .request import LLMRequest
from .response import LLMResponse
from .model_client import StreamEvent
from .lister import list_provider_models, preflight_provider
from .embedding_request import EmbeddingRequest
from .embedding_response import EmbeddingResponse
from .rerank_request import RerankRequest
from .rerank_response import RerankItem, RerankResponse
from .types import ModelEntry, ModelEntryMeta, ModelSet, RequestType

from .payload import (
	Audio,
	Content,
	Image,
	LLMPayload,
	LLMUsable,
	LLMUsableExecution,
	LLMUsableExecutionStatus,
	ReasoningText,
	Text,
	ToolCall,
	ToolResult,
	ToolRegistry,
	Video,
)

from .monitor import (
	RequestMetrics,
	ModelStats,
	MetricsCollector,
	RequestTimer,
	get_global_collector,
)

from .stats import (
    LLMStatsCollector,
    LLMRequestRecord,
    LLMStatsConfig,
    init_llm_stats,
    get_llm_stats_collector,
    close_llm_stats_db,
)

from .request_inspector import (
    CapturedRequest,
    RequestInspector,
    build_render_view,
    get_inspector,
)

from .exceptions import (
	LLMError,
	LLMContextError,
	LLMConfigurationError,
	LLMProviderUnavailableError,
	LLMResponseConsumedError,
	LLMRateLimitError,
	LLMTimeoutError,
	LLMContentFilterError,
	LLMTokenLimitError,
	LLMAuthenticationError,
	LLMAPIError,
	classify_exception,
)

__all__ = [
	# 核心类
	"ROLE",
	"LLMRequest",
	"EmbeddingRequest",
	"RerankRequest",
	"LLMContextManager",
	"ReminderSourceSpec",
	"LLMResponse",
	"StreamEvent",
	"list_provider_models",
	"preflight_provider",
	"EmbeddingResponse",
	"RerankResponse",
	"RerankItem",
	"LLMPayload",
	# 类型定义
	"RequestType",
	"ModelEntry",
	"ModelEntryMeta",
	"ModelSet",
	# 内容类型
	"Content",
	"ReasoningText",
	"Text",
	"Image",
	"Audio",
	"Video",
	# 工具相关
	"ToolResult",
	"ToolCall",
	"LLMUsable",
	"LLMUsableExecution",
	"LLMUsableExecutionStatus",
	"ToolRegistry",
	# 监控相关
	"RequestMetrics",
	"ModelStats",
	"MetricsCollector",
	"RequestTimer",
	"get_global_collector",
	# 统计相关
	"LLMStatsCollector",
	"LLMRequestRecord",
	"LLMStatsConfig",
	"init_llm_stats",
	"get_llm_stats_collector",
	"close_llm_stats_db",
	# 请求检视器相关
	"CapturedRequest",
	"RequestInspector",
	"build_render_view",
	"get_inspector",
	# 异常相关
	"LLMError",
	"LLMContextError",
	"LLMConfigurationError",
	"LLMProviderUnavailableError",
	"LLMResponseConsumedError",
	"LLMRateLimitError",
	"LLMTimeoutError",
	"LLMContentFilterError",
	"LLMTokenLimitError",
	"LLMAuthenticationError",
	"LLMAPIError",
	"classify_exception",
]
