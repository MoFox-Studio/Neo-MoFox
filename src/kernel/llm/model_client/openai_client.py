"""
OpenAI 模型客户端实现。

实现了 ChatModelClient、EmbeddingModelClient、RerankModelClient 协议，
基于 openai>=2.x SDK，支持异步聊天、流式输出、embedding 与 rerank。
"""

from __future__ import annotations

# 这个模块把内部 payload 模型适配到 OpenAI 兼容的 chat、embedding 和 rerank
# 接口上。timeout、schema 和请求观测等共享逻辑直接来自 ``model_client.shared``，
# 这样当前文件可以更聚焦在 provider 特有的 payload 映射和 SDK 行为上。

import asyncio
import httpx
import json
import math
import pybase64 as base64
import threading
from openai import AsyncOpenAI
from openai.pagination import AsyncCursorPage
from openai.types import Model
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

from src.kernel.llm.payload.tooling import LLMUsable
from src.kernel.llm.tool_call_compat import (
    build_tool_call_compat_prompt,
    parse_tool_call_compat_response,
)
from src.kernel.network import build_httpx_transport

from ..exceptions import (
    LLMAPIError,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMContentFilterError,
    LLMRateLimitError,
    LLMTimeoutError,
    parse_retry_after,
)
from ..payload import Image, LLMPayload, ReasoningText, Text, ToolCall, ToolResult, Video
from ..roles import ROLE
from ..token_counter import count_payload_tokens
from .base import ProviderModelInfo, StreamEvent
from ..request_trace import provider_attempt, start_provider
from .shared import (
    build_httpx_timeout,
    callable_accepts_reason,
    extract_model_transport_params,
    log_provider_request_body,
    normalize_schema_for_grammar,
)


def _is_data_url(value: str) -> bool:
    """判断字符串是否为 data URL 格式。

    Args:
        value: 待判断字符串。

    Returns:
        是 data URL 则返回 True，否则 False。
    """
    return value.startswith("data:")


def _image_to_data_url(value: str) -> str:
    """将各种图片表示转换为 data URL 字符串。

    支持以下格式：
    - ``base64|<b64>``：已有 base64 内容
    - ``data:...``：已是 data URL，直接返回
    - 文件路径：读取并编码
    - 纯 base64 字符串

    Args:
        value: 图片表示字符串。

    Returns:
        ``data:image/png;base64,...`` 格式的 data URL。

    Raises:
        FileNotFoundError: 无法识别或文件不存在时抛出。
    """
    if value.startswith("base64|"):
        b64 = value.split("|", 1)[1]
        return f"data:image/png;base64,{b64}"

    if _is_data_url(value):
        return value

    # 尝试作为纯 base64 字符串处理（Image.value 规范化后为纯 base64）
    try:
        base64.b64decode(value, validate=True)
        return f"data:image/png;base64,{value}"
    except Exception:
        pass

    path = Path(value)
    try:
        if path.exists() and path.is_file():
            data = path.read_bytes()
            b64 = base64.b64encode(data).decode("ascii")
            return f"data:image/png;base64,{b64}"
    except OSError:
        pass

    raise FileNotFoundError(f"Image file not found: {value}")


def _to_openai_tool(tool: Any) -> dict[str, Any]:
    """将单个 LLMUsable 工具转换为 OpenAI tools 格式。

    自动注入 ``reason`` 必填参数，帮助模型说明选用该工具的原因。

    Args:
        tool: 实现了 ``to_schema()`` 的工具对象。

    Returns:
        符合 OpenAI tools 格式的 dict。
    """
    schema = tool.to_schema()
    # 兼容两类 schema：
    # 1) 已经是 OpenAI tools 格式：{"type":"function","function":{...}}
    # 2) 仅 function schema：{"name":...,"description":...,"parameters":...}
    if schema.get("type") == "function" and "function" in schema:
        result: dict[str, Any] = schema
    else:
        result = {"type": "function", "function": schema}

    func = result.get("function", {})
    params = func.get("parameters", {})
    if isinstance(params, dict):
        # 面向 provider 的 schema 清理统一放在 shared helper 中，避免不同
        # 适配器在工具 schema 的序列化上逐渐不一致。
        normalize_schema_for_grammar(params)
    props = params.get("properties", {})
    schema_has_reason = isinstance(props, dict) and "reason" in props
    execute_has_reason = callable_accepts_reason(getattr(tool, "execute", None))
    if not schema_has_reason and not execute_has_reason:
        props["reason"] = {
            "type": "string",
            "description": "说明你选择此动作/工具的原因",
        }
        params["properties"] = props
        required: list[str] = params.get("required", [])
        if "reason" not in required:
            required.append("reason")
        params["required"] = required
        func["parameters"] = params
        result["function"] = func

    return result
def _payloads_to_openai_messages(
    payloads: list[LLMPayload],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """将内部 LLMPayload 列表转换为 OpenAI messages 与 tools 格式。

    Args:
        payloads: 待转换的 payload 列表。

    Returns:
        二元组 (messages, tools)，均为 OpenAI API 所需的 dict 列表。
    """
    messages: list[dict[str, Any]] = []
    tools: list[dict[str, Any]] = []
    canonical_tool_call_ids: dict[str, str] = {}
    assistant_tool_call_group = 0

    for payload in payloads:
        if payload.role == ROLE.TOOL:
            # TOOL role 不进入 messages；只收集 tools schema
            for item in payload.content:
                tools.append(_to_openai_tool(item))
            continue

        if payload.role == ROLE.TOOL_RESULT:
            tool_payloads: list[tuple[str | None, str]] = []
            fallback_text: str | None = None

            for part in payload.content:
                if isinstance(part, ToolResult):
                    stable_call_id = canonical_tool_call_ids.get(part.call_id, part.call_id)
                    tool_payloads.append((stable_call_id, part.to_text()))
                    continue

                if isinstance(part, Text) and fallback_text is None:
                    fallback_text = part.text
                    continue

                call_id_value = getattr(part, "call_id", None)
                call_id = call_id_value if isinstance(call_id_value, str) and call_id_value else None
                stable_call_id = canonical_tool_call_ids.get(call_id, call_id)

                to_text = getattr(part, "to_text", None)
                if callable(to_text):
                    try:
                        text_value = to_text()
                        text = text_value if isinstance(text_value, str) else str(text_value)
                    except Exception:
                        text = ""
                    tool_payloads.append((stable_call_id, text))

            if tool_payloads:
                for tool_call_id, content_text in tool_payloads:
                    messages.append(
                        {
                            "role": "tool",
                            "content": content_text,
                            **({"tool_call_id": tool_call_id} if tool_call_id else {}),
                        }
                    )
            else:
                messages.append(
                    {
                        "role": "tool",
                        "content": fallback_text or "",
                    }
                )
            continue

        role = payload.role.value

        if payload.role == ROLE.ASSISTANT:
            tool_calls_list: list[dict[str, Any]] = []
            text_parts: list[str] = []
            reasoning_parts: list[str] = []
            tool_call_index = 0

            for part in payload.content:
                if isinstance(part, ToolCall):
                    args_text = (
                        json.dumps(part.args, ensure_ascii=False)
                        if isinstance(part.args, dict)
                        else str(part.args)
                    )
                    call_id = f"call_{assistant_tool_call_group}_{tool_call_index}"
                    tool_call_index += 1
                    if part.id:
                        canonical_tool_call_ids[part.id] = call_id
                    tool_calls_list.append(
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": part.name,
                                "arguments": args_text,
                            },
                        }
                    )
                    continue

                if isinstance(part, ReasoningText):
                    reasoning_parts.append(part.text)
                    continue

                if isinstance(part, Text):
                    text_parts.append(part.text)
                    continue

            reasoning_content = "".join(reasoning_parts)
            if tool_calls_list:
                assistant_tool_call_group += 1
                message: dict[str, Any] = {
                    "role": role,
                    "content": "".join(text_parts),
                    "tool_calls": tool_calls_list,
                }
                if reasoning_content:
                    message["reasoning_content"] = reasoning_content
                messages.append(message)
                continue

            if all(isinstance(part, (Text, ReasoningText)) for part in payload.content):
                message = {"role": role, "content": "".join(text_parts)}
                if reasoning_content:
                    message["reasoning_content"] = reasoning_content
                messages.append(message)
                continue

        # 单纯文本消息走简洁格式
        if len(payload.content) == 1 and isinstance(payload.content[0], Text):
            messages.append({"role": role, "content": payload.content[0].text})
            continue

        # 多模态内容
        parts: list[dict[str, Any]] = []
        reasoning_parts: list[str] = []
        for part in payload.content:
            if isinstance(part, Text):
                parts.append({"type": "text", "text": part.text})
            elif isinstance(part, ReasoningText):
                reasoning_parts.append(part.text)
            elif isinstance(part, Image):
                url = _image_to_data_url(part.value)
                parts.append({"type": "image_url", "image_url": {"url": url}})
            elif isinstance(part, Video):
                data_url = f"data:{part.mime_type};base64,{part.value}"
                parts.append({"type": "image_url", "image_url": {"url": data_url}})
            else:
                parts.append({"type": "text", "text": str(part)})

        message = {"role": role, "content": parts}
        if payload.role == ROLE.ASSISTANT and reasoning_parts:
            message["reasoning_content"] = "".join(reasoning_parts)
        messages.append(message)

    return messages, tools


def _parse_completion_message(
    msg: Any,
) -> tuple[str, list[dict[str, Any]], str | None]:
    """从 OpenAI 响应消息对象中提取文本内容与工具调用列表。

    Args:
        msg: OpenAI ``ChatCompletionMessage`` 对象。

    Returns:
        三元组 (message_content, tool_calls, reasoning_content)。
        tool_calls 中每个元素形如 ``{"id": ..., "name": ..., "args": ...}``。
    """
    message_content: str = msg.content or ""
    tool_calls: list[dict[str, Any]] = []
    reasoning_content = _extract_reasoning_content(msg)

    if getattr(msg, "tool_calls", None):
        for tc in msg.tool_calls:
            try:
                args = (
                    json.loads(tc.function.arguments)
                    if tc.function.arguments
                    else {}
                )
            except Exception:
                args = tc.function.arguments
            tool_calls.append(
                {
                    "id": tc.id,
                    "name": tc.function.name,
                    "args": args,
                }
            )

    # 兼容旧式 function_call（部分提供商）
    fn_call = getattr(msg, "function_call", None)
    fn_name = getattr(fn_call, "name", None) if fn_call is not None else None
    if not tool_calls and isinstance(fn_name, str) and fn_name:
        fn_args_raw = getattr(fn_call, "arguments", None)
        try:
            args = json.loads(fn_args_raw) if fn_args_raw else {}
        except Exception:
            args = fn_args_raw
        tool_calls.append(
            {
                "id": None,
                "name": fn_name,
                "args": args,
            }
        )

    return message_content, tool_calls, reasoning_content


def _extract_reasoning_content(message: Any) -> str | None:
    """从 provider 响应对象中提取 reasoning_content。"""
    for attr_name in ("reasoning_content", "reasoning"):
        normalized = _normalize_reasoning_value(getattr(message, attr_name, None))
        if normalized:
            return normalized
    return None


def _normalize_reasoning_value(value: Any) -> str | None:
    """将不同 provider 的 reasoning 字段统一归一化为字符串。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        chunks: list[str] = []
        for item in value:
            normalized = _normalize_reasoning_value(item)
            if normalized:
                chunks.append(normalized)
        return "".join(chunks) or None

    text = getattr(value, "text", None)
    if isinstance(text, str):
        return text

    content = getattr(value, "content", None)
    if isinstance(content, str):
        return content

    if isinstance(value, dict):
        for key in ("text", "content", "reasoning_content", "reasoning"):
            normalized = _normalize_reasoning_value(value.get(key))
            if normalized:
                return normalized

    return None


def _should_backfill_reasoning_content(messages: list[dict[str, Any]]) -> bool:
    """当上下文中已存在 reasoning_content 时，为缺失的 assistant 历史统一回填。"""
    for message in messages:
        if message.get("role") != "assistant":
            continue
        reasoning_content = message.get("reasoning_content")
        if isinstance(reasoning_content, str) and reasoning_content.strip():
            return True
    return False


# reasoning_content 历史回传模式：
# - ``on_tool``（默认）：仅当本次请求携带 tools 时回传，满足 DeepSeek 思考模式的硬性要求。
# - ``all``：所有 assistant 历史都回传，适用于 Kimi 等强制保留思考的模型。
_REASONING_HISTORY_MODE_ALL = "all"
_REASONING_HISTORY_MODE_ON_TOOL = "on_tool"


def _thinking_enabled(model_set: dict[str, Any]) -> bool:
    """判断当前模型请求是否显式开启了 thinking / reasoning 模式。"""
    extra_params = model_set.get("extra_params")
    if not isinstance(extra_params, dict):
        return False

    if extra_params.get("enable_thinking") is True:
        return True

    thinking = extra_params.get("thinking")
    if thinking is True:
        return True
    if isinstance(thinking, dict):
        enabled = thinking.get("enabled")
        if enabled is not False:
            return True

    reasoning_effort = extra_params.get("reasoning_effort")
    if isinstance(reasoning_effort, str) and reasoning_effort.lower() != "none":
        return True

    reasoning = extra_params.get("reasoning")
    if isinstance(reasoning, dict):
        effort = reasoning.get("effort")
        if isinstance(effort, str) and effort.lower() != "none":
            return True

    return False


_USAGE_FIELD_MISSING = object()


def _get_usage_field(usage_obj: Any, field_name: str, default: Any = 0) -> Any:
    """从 usage 对象或映射中读取字段。

    兼容 OpenAI SDK 对象、Pydantic model 以及部分兼容供应商返回的嵌套 dict。

    Args:
        usage_obj: usage 对象或 dict。
        field_name: 字段名。
        default: 字段缺失时返回的默认值。

    Returns:
        读取到的字段值；若不存在或为 None，则返回 default。
    """
    if usage_obj is None:
        return default

    value: Any = _USAGE_FIELD_MISSING
    if isinstance(usage_obj, dict):
        value = usage_obj.get(field_name, _USAGE_FIELD_MISSING)
    else:
        value = getattr(usage_obj, field_name, _USAGE_FIELD_MISSING)
        if value is _USAGE_FIELD_MISSING:
            model_extra = getattr(usage_obj, "model_extra", None)
            if isinstance(model_extra, dict):
                value = model_extra.get(field_name, _USAGE_FIELD_MISSING)
        if value is _USAGE_FIELD_MISSING:
            model_dump = getattr(usage_obj, "model_dump", None)
            if callable(model_dump):
                try:
                    dumped = model_dump()
                except Exception:
                    dumped = None
                if isinstance(dumped, dict):
                    value = dumped.get(field_name, _USAGE_FIELD_MISSING)

    if value is _USAGE_FIELD_MISSING or value is None:
        return default
    return value


def _has_usage_field(usage_obj: Any, field_name: str) -> bool:
    """判断 usage 对象中是否存在指定字段。"""
    return _get_usage_field(usage_obj, field_name, _USAGE_FIELD_MISSING) is not _USAGE_FIELD_MISSING


def _coerce_usage_number(value: Any, default: int = 0) -> int:
    """将 usage 字段归一化为整数，过滤掉 mock/非数值对象。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    return default


def _looks_like_usage_obj(usage_obj: Any) -> bool:
    """判断对象是否为真正的 usage 结构"""
    if isinstance(usage_obj, dict):
        return True
    for attr in (
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "input_tokens",
        "output_tokens",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    ):
        value = getattr(usage_obj, attr, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
    return False


def _extract_usage_from_obj(usage_obj: Any) -> dict[str, Any]:
    """从 OpenAI usage 对象中提取统计信息。

    提取 prompt_tokens、completion_tokens、total_tokens 以及缓存和
    reasoning 相关的细分字段。OpenAI 的 completion_tokens 默认已包含
    reasoning_tokens，因此设置 ``completion_includes_reasoning=True`` 标记
    以避免下游重复计算。
    """
    if usage_obj is None or not _looks_like_usage_obj(usage_obj):
        return {}

    result: dict[str, Any] = {
        "prompt_tokens": _coerce_usage_number(_get_usage_field(usage_obj, "prompt_tokens", 0)),
        "completion_tokens": _coerce_usage_number(_get_usage_field(usage_obj, "completion_tokens", 0)),
        "total_tokens": _coerce_usage_number(_get_usage_field(usage_obj, "total_tokens", 0)),
        "cache_hit_tokens": 0,
        "cache_miss_tokens": 0,
    }

    details = _get_usage_field(usage_obj, "prompt_tokens_details", None)
    if details is None:
        details = _get_usage_field(usage_obj, "input_tokens_details", None)
    if details is not None:
        result["cache_hit_tokens"] = _coerce_usage_number(_get_usage_field(details, "cached_tokens", 0))

    explicit_cache_hit = (
        _coerce_usage_number(_get_usage_field(usage_obj, "prompt_cache_hit_tokens", 0))
        or _coerce_usage_number(_get_usage_field(usage_obj, "cache_read_input_tokens", 0))
        or 0
    )
    explicit_cache_miss = _coerce_usage_number(_get_usage_field(usage_obj, "prompt_cache_miss_tokens", 0))
    result["cache_hit_tokens"] = result["cache_hit_tokens"] or explicit_cache_hit
    result["cache_miss_tokens"] = explicit_cache_miss
    result["cache_write_tokens"] = _coerce_usage_number(_get_usage_field(usage_obj, "cache_creation_input_tokens", 0))

    has_cache_signal = (
        _has_usage_field(usage_obj, "prompt_cache_hit_tokens")
        or _has_usage_field(usage_obj, "prompt_cache_miss_tokens")
        or _has_usage_field(usage_obj, "cache_read_input_tokens")
        or (details is not None and _has_usage_field(details, "cached_tokens"))
    )
    if (
        has_cache_signal
        and result["cache_miss_tokens"] <= 0
        and result["prompt_tokens"] >= result["cache_hit_tokens"]
    ):
        result["cache_miss_tokens"] = result["prompt_tokens"] - result["cache_hit_tokens"]

    # ── reasoning_tokens 提取 ──
    # OpenAI 的 completion_tokens_details.reasoning_tokens 表示模型推理消耗的
    # output token 数。completion_tokens 已包含 reasoning_tokens，因此设置
    # completion_includes_reasoning=True 以避免下游重复计算成本。
    completion_details = _get_usage_field(usage_obj, "completion_tokens_details", None)
    if completion_details is None:
        completion_details = _get_usage_field(usage_obj, "output_tokens_details", None)
    if completion_details is not None:
        reasoning_tokens = _coerce_usage_number(_get_usage_field(completion_details, "reasoning_tokens", 0))
        if reasoning_tokens:
            result["reasoning_tokens"] = reasoning_tokens
            result["completion_includes_reasoning"] = True

    return result


def _extract_usage(resp: Any) -> dict[str, Any]:
    """从 OpenAI 响应对象中提取 usage 统计信息。

    解析 prompt_tokens、completion_tokens、total_tokens，
    以及 prompt_tokens_details 中的 cached_tokens（缓存命中）。
    兼容 DeepSeek 等提供商的 prompt_cache_hit_tokens / prompt_cache_miss_tokens。

    Args:
        resp: OpenAI ChatCompletion 响应对象。

    Returns:
        包含 token 统计的字典；若无 usage 字段则返回空 dict。
    """
    return _extract_usage_from_obj(_get_usage_field(resp, "usage", None))


# 客户端缓存键：(api_key, base_url, loop_id, timeout, trust_env, force_ipv4)
_ClientCacheKey = tuple[str, str | None, int, float | None, bool, bool]


class OpenAIChatClient:
    """OpenAI 聊天、embedding 与 rerank 客户端。

    依赖 openai>=2.x，纯异步实现。

    配置来源：由上层传入的单个模型配置 dict（见 ``LLMRequest`` 的 model_set 约束）。

    支持的 extra_params 保留键（不传递给 API）：

    - ``trust_env``：是否信任系统代理环境变量，默认 True。
    - ``force_ipv4``：是否强制使用 IPv4 出口，默认 False。
    - ``context_reserve_ratio`` / ``context_reserve_tokens``：由上层策略使用，此处忽略。
    - ``force_sync_http``：已废弃，忽略。

    支持的 extra_params HTTP 层特殊键：

    - ``headers``：dict[str, str]，注入到 HTTP 请求头（透传给 OpenAI SDK 的 extra_headers）。
    - ``query``：dict[str, Any]，注入到 URL 查询参数（透传给 OpenAI SDK 的 extra_query）。
    - ``body``：dict[str, Any]，合并到请求体字段（透传给 OpenAI SDK 的 extra_body）。

    这三个特殊键不存在时，其余参数行为与历史一致；同时存在时，特殊键优先
    于非标准参数（即 ``body`` 会覆盖同名非标准参数）。
    """

    def __init__(self) -> None:
        """初始化客户端，建立内部缓存与锁."""
        self._lock = threading.Lock()
        self._clients: dict[_ClientCacheKey, Any] = {}
        self._platform_info: Any = None

    # ------------------------------------------------------------------
    # 内部工具方法
    # ------------------------------------------------------------------

    def _get_loop_key(self) -> int:
        """获取当前事件循环的唯一标识，无循环时返回 0。

        Returns:
            事件循环对象的 id，或 0。
        """
        import asyncio

        try:
            loop = asyncio.get_running_loop()
            return id(loop)
        except RuntimeError:
            return 0

    def _ensure_platform_info(self) -> Any:
        """懒加载并缓存 openai SDK 的平台信息，用于减少重复计算。

        Returns:
            平台信息对象，若获取失败则返回 None。
        """
        with self._lock:
            if self._platform_info is not None:
                return self._platform_info

        try:
            from openai._base_client import get_platform

            platform_info = get_platform()
        except Exception:
            platform_info = None

        with self._lock:
            if self._platform_info is None:
                self._platform_info = platform_info
        return self._platform_info

    def _get_client(
        self,
        *,
        api_key: str,
        base_url: str | None,
        timeout: float | None,
        trust_env: bool,
        force_ipv4: bool,
    ) -> Any:
        """获取或创建异步 AsyncOpenAI 客户端（按循环缓存）。

        Args:
            api_key: OpenAI 兼容 API 密钥。
            base_url: 自定义 base URL，None 表示使用默认。
            timeout: 总超时秒数，None 表示不限。
            trust_env: 是否信任系统代理环境变量。
            force_ipv4: 是否强制使用 IPv4 出口。

        Returns:
            AsyncOpenAI 实例。
        """
        loop_key = self._get_loop_key()
        timeout_key = float(timeout) if isinstance(timeout, (int, float)) else None
        cache_key: _ClientCacheKey = (
            api_key, base_url, loop_key, timeout_key, trust_env, force_ipv4
        )

        with self._lock:
            cached = self._clients.get(cache_key)
            if cached is not None:
                return cached

        from openai import AsyncOpenAI
        import httpx

        limits = httpx.Limits(
            max_connections=100,
            max_keepalive_connections=5,
            keepalive_expiry=10.0,
        )
        # 统一复用共享 timeout builder，确保所有 provider 客户端应用同一套
        # httpx timeout 策略。
        timeout_config = build_httpx_timeout(timeout)
        # 传 None 让 httpx 继续装载 trust_env 解析出的环境代理；只有强制 IPv4
        # 时才显式指定 transport（显式 transport 会禁用环境代理）。
        base_transport = build_httpx_transport(force_ipv4=force_ipv4)
        http_client_kwargs: dict[str, Any] = {
            "transport": base_transport,
            "trust_env": trust_env,
            "limits": limits,
        }
        if timeout_config is not None:
            http_client_kwargs["timeout"] = timeout_config

        http_client = httpx.AsyncClient(**http_client_kwargs)

        kwargs: dict[str, Any] = {"api_key": api_key, "http_client": http_client}
        if base_url:
            kwargs["base_url"] = base_url
        if isinstance(timeout, (int, float)):
            kwargs["timeout"] = float(timeout)
        # 重要：重试策略完全由 policy 控制，provider 侧必须禁用自动重试。
        kwargs["max_retries"] = 0

        client = AsyncOpenAI(**kwargs)
        try:
            platform_info = self._ensure_platform_info()
            if platform_info is not None:
                client._platform = platform_info
        except Exception:
            pass

        with self._lock:
            self._clients[cache_key] = client
        return client

    def _evict_client(
        self,
        *,
        api_key: str,
        base_url: str | None,
        timeout: float | None,
        trust_env: bool,
        force_ipv4: bool,
    ) -> Any | None:
        """从缓存中移除并返回对应的异步客户端（用于连接错误后强制重建）。

        Args:
            api_key: API 密钥。
            base_url: 自定义 base URL。
            timeout: 超时秒数。
            trust_env: 是否信任代理环境变量。
            force_ipv4: 是否强制 IPv4。

        Returns:
            被移除的客户端实例，若不存在则为 None。
        """
        loop_key = self._get_loop_key()
        timeout_key = float(timeout) if isinstance(timeout, (int, float)) else None
        cache_key: _ClientCacheKey = (
            api_key, base_url, loop_key, timeout_key, trust_env, force_ipv4
        )
        with self._lock:
            return self._clients.pop(cache_key, None)

    def _extract_model_params(
        self, model_set: dict[str, Any]
    ) -> tuple[
        str,
        str | None,
        float | None,
        bool,
        bool,
        dict[str, Any],
        dict[str, str],
        dict[str, Any],
        dict[str, Any],
    ]:
        """从 model_set 提取传输层参数，含 headers/query/body 三个特殊键。"""
        try:
            (
                api_key,
                base_url,
                timeout,
                trust_env,
                force_ipv4,
                extra_params,
                extra_headers,
                extra_query,
                extra_body,
            ) = extract_model_transport_params(model_set)
        except ValueError as exc:
            message = str(exc)
            if message == "model.api_key cannot be empty":
                raise ValueError("model.api_key 不能为空") from exc
            if message == "model.extra_params must be a dict":
                raise ValueError("model.extra_params 必须是 dict") from exc
            raise
        return (
            api_key,
            base_url,
            timeout,
            trust_env,
            force_ipv4,
            dict(extra_params),
            dict(extra_headers),
            dict(extra_query),
            dict(extra_body),
        )


    async def list_models(
        self,
        *,
        model_set: Any,
        timeout: float,
        first_page_only: bool = False,
    ) -> list[ProviderModelInfo]:
        """用独占 OpenAI SDK 客户端完整列出当前模型。

        Args:
            model_set: 单个模型的传输配置，读取凭据、端点与 HTTP 覆盖项。
            timeout: 整次清单查询的秒级预算，会与模型配置取较小值。
            first_page_only: 仅获取首页，用于供应商可达性检查。

        Returns:
            按 SDK 分页顺序排列的统一模型条目；合法空页返回空列表。

        Raises:
            TypeError: model_set 不是单个模型配置字典。
            ValueError: 凭据、端点或超时配置不合法。
            TimeoutError: 全部页面共用的查询预算耗尽。
            Exception: OpenAI SDK 或底层 HTTP 请求失败。
        """
        if not isinstance(model_set, dict):
            raise TypeError("OpenAIChatClient 期望 model_set 为单个模型配置 dict")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("model listing timeout must be a positive finite number")
        if not math.isfinite(float(timeout)) or float(timeout) <= 0:
            raise ValueError("model listing timeout must be a positive finite number")

        (
            api_key,
            base_url,
            model_timeout,
            trust_env,
            force_ipv4,
            _extra_params,
            extra_headers,
            extra_query,
            _extra_body,
        ) = self._extract_model_params(model_set)
        if model_timeout is not None and (
            not math.isfinite(model_timeout) or model_timeout <= 0
        ):
            raise ValueError("model timeout must be a positive finite number")
        effective_timeout = min(float(timeout), model_timeout) if model_timeout is not None else float(timeout)

        http_client = httpx.AsyncClient(
            timeout=build_httpx_timeout(effective_timeout),
            trust_env=trust_env,
            transport=build_httpx_transport(force_ipv4=force_ipv4),
            follow_redirects=False,
        )
        sdk: AsyncOpenAI | None = None
        try:
            kwargs: dict[str, Any] = {
                "api_key": api_key,
                "http_client": http_client,
                "max_retries": 0,
                "timeout": effective_timeout,
            }
            if base_url:
                kwargs["base_url"] = base_url
            sdk = AsyncOpenAI(**kwargs)
            models: list[ProviderModelInfo] = []
            query = dict(extra_query)
            seen_cursors: set[str] = set()
            deadline = asyncio.get_running_loop().time() + effective_timeout
            while True:
                request_options: dict[str, Any] = {
                    "params": query,
                    "timeout": max(0.001, deadline - asyncio.get_running_loop().time()),
                }
                if extra_headers:
                    request_options["headers"] = extra_headers
                async with asyncio.timeout_at(deadline):
                    page: Any = await sdk.get(
                        "/models",
                        cast_to=AsyncCursorPage[Model],
                        options=request_options,
                    )
                if first_page_only:
                    break
                if page.data is None:
                    raise LLMAPIError("OpenAI model listing returned an invalid response")
                for item in page.data:
                    model_id = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
                    if not model_id:
                        continue
                    owned_by = item.get("owned_by") if isinstance(item, dict) else getattr(item, "owned_by", None)
                    created = item.get("created") if isinstance(item, dict) else getattr(item, "created", None)
                    models.append(
                        ProviderModelInfo(
                            model_id=str(model_id),
                            owned_by=str(owned_by) if owned_by is not None else None,
                            created_at=(
                                int(created)
                                if isinstance(created, int) and not isinstance(created, bool)
                                else None
                            ),
                        )
                    )
                if not page.has_more:
                    break
                last_item = page.data[-1] if page.data else None
                next_cursor = (
                    last_item.get("id")
                    if isinstance(last_item, dict)
                    else getattr(last_item, "id", None)
                )
                if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                    raise LLMAPIError("OpenAI model listing returned an invalid pagination cursor")
                seen_cursors.add(next_cursor)
                query["after"] = next_cursor
            return models
        finally:
            if sdk is not None:
                await sdk.close()
            else:
                await http_client.aclose()

    # ------------------------------------------------------------------
    # 公开接口
    # ------------------------------------------------------------------

    async def create(
        self,
        *,
        model_name: str,
        payloads: list[LLMPayload],
        tools: list[LLMUsable],
        request_name: str,
        model_set: Any,
        stream: bool,
    ) -> tuple[str | None, list[dict[str, Any]] | None, AsyncIterator[StreamEvent] | None, str | None, dict[str, Any] | None]:
        """发起一次聊天请求。

        Args:
            model_name: 模型名称（如 ``gpt-4o``）。
            payloads: 消息负载列表。
            tools: 工具定义列表（保持协议兼容，实际通过 payloads 中 ROLE.TOOL 传入）。
            request_name: 请求名称，用于追踪，此处不使用。
            model_set: 单个模型配置 dict。
            stream: 是否开启流式输出。

        Returns:
            四元组 ``(message, tool_calls, stream_iter, reasoning_content)``：

            - 非流时：``(完整文本, 工具调用列表, None, 推理内容)``
            - 流式时：``(None, None, AsyncIterator[StreamEvent], None)``

        Raises:
            TypeError: model_set 不是 dict 时抛出。
            ValueError: api_key 为空或 extra_params 非 dict 时抛出。
            LLMContentFilterError: 模型返回空 choices 时抛出。
        """
        with provider_attempt("chat.completions.create", model_set, request_name, kind="chat", stream=stream):
            del tools  # 通过 payloads 中 ROLE.TOOL 传入，此参数保持协议兼容

            if not isinstance(model_set, dict):
                raise TypeError("OpenAIChatClient 期望 model_set 为单个模型配置 dict")

            api_key, base_url, timeout, trust_env, force_ipv4, extra_params, extra_headers, extra_query, explicit_body = (
                self._extract_model_params(model_set)
            )
            # force_sync_http 已废弃，移除后不传给 API
            extra_params.pop("force_sync_http", None)
            # 控制是否向兼容供应商发送 reasoning_content 历史字段
            reasoning_history_mode = extra_params.pop(
                "reasoning_history_mode", _REASONING_HISTORY_MODE_ON_TOOL
            )

            client = self._get_client(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
                trust_env=trust_env,
                force_ipv4=force_ipv4,
            )
            messages, openai_tools = _payloads_to_openai_messages(payloads)

            tool_call_compat = bool(model_set.get("tool_call_compat", False))
            # DeepSeek 等供应商的判定条件是“本次请求是否携带 tools 参数”：
            # tool_call_compat 模式下工具通过提示词注入，对 provider 而言并没有 tools，
            # 因此不视为工具请求。
            request_has_tools = bool(openai_tools) and not tool_call_compat
            if reasoning_history_mode == _REASONING_HISTORY_MODE_ON_TOOL:
                allow_reasoning_history = request_has_tools
            else:
                # all 始终回传；已有布尔值和 deepseek/kimi/auto 等字符串配置
                # 保留原有真值语义，回填条件仍由下方的模式与历史内容判定。
                allow_reasoning_history = bool(reasoning_history_mode)

            # 不回传时移除 assistant 历史中的非标准 reasoning_content 字段，
            # 避免污染请求结构或触发拒绝未知字段的兼容端点。
            if not allow_reasoning_history:
                for msg in messages:
                    if msg.get("role") == "assistant":
                        msg.pop("reasoning_content", None)
            # 回传时，为缺失字段的 assistant 历史统一回填：
            # DeepSeek 在携带 tools 时要求历史每一轮都带 reasoning_content，
            # 即使该轮没有实际发起工具调用。文本消息用自身 content 兜底，
            # 多模态/空内容消息回填空串。
            #
            # ``all`` 模式无条件回填；``on_tool`` 仅在检测到思考模式或历史中已有
            # reasoning_content 时回填，避免向不带思考能力的模型注入该字段。
            elif reasoning_history_mode == _REASONING_HISTORY_MODE_ALL or (
                _thinking_enabled(model_set) or _should_backfill_reasoning_content(messages)
            ):
                for msg in messages:
                    if (
                        msg.get("role") == "assistant"
                        and "reasoning_content" not in msg
                    ):
                        content = msg.get("content")
                        msg["reasoning_content"] = content if isinstance(content, str) else ""

            if tool_call_compat and openai_tools:
                compat_prompt = build_tool_call_compat_prompt(openai_tools)
                messages = [*messages, {"role": "user", "content": compat_prompt}]

            max_tokens = model_set.get("max_tokens")
            temperature = model_set.get("temperature")

            params: dict[str, Any] = {
                "model": model_name,
                "messages": messages,
            }
            if isinstance(max_tokens, int):
                params["max_tokens"] = max_tokens
            if isinstance(temperature, (int, float)):
                params["temperature"] = float(temperature)

            # 允许每模型注入额外参数（如 top_p/response_format/tool_choice 等）
            # 未显式配置 tool_choice 时保留 SDK/provider 默认策略。
            params.update(extra_params)
            if openai_tools and not tool_call_compat:
                params["tools"] = openai_tools
            else:
                params.pop("tool_choice", None)

            # 区分标准参数与非标准参数（统一走 extra_body，避免 openai SDK 因未知参数报错）
            # extra_headers/extra_query 是 OpenAI SDK 原生支持的 HTTP 层透传键，不要被
            # 当成非标准参数塞进 extra_body。
            standard_params = {
                "model", "messages", "max_tokens", "temperature", "top_p", "n", "stream",
                "stop", "presence_penalty", "frequency_penalty", "logit_bias", "user",
                "tools", "tool_choice", "response_format", "seed", "parallel_tool_calls",
                "functions", "function_call", "extra_body", "stream_options",
                "reasoning_effort", "extra_headers", "extra_query",
            }
            non_standard_body: dict[str, Any] = {}
            for key in list(params.keys()):
                if key not in standard_params:
                    non_standard_body[key] = params.pop(key)

            # 合并非标准参数与用户显式声明的 body 字段：
            # 用户显式声明的 body 优先级高于非标准参数（即同名时以用户 body 为准），
            # 这样可以保证用户对请求体的精确控制。
            merged_body: dict[str, Any] = {}
            if non_standard_body:
                merged_body.update(non_standard_body)
            if explicit_body:
                merged_body.update(explicit_body)

            if merged_body:
                existing = params.get("extra_body")
                if isinstance(existing, dict):
                    # 程序化设置的 extra_body 优先级最高，避免被用户配置覆盖
                    params["extra_body"] = {**merged_body, **existing}
                else:
                    params["extra_body"] = merged_body

            # 应用 HTTP 层参数：headers 走 extra_headers、query 走 extra_query，
            # 由 OpenAI SDK 在底层注入到实际 HTTP 请求中。
            if extra_headers:
                params["extra_headers"] = extra_headers
            if extra_query:
                params["extra_query"] = extra_query

            # 请求检查和 token 估算统一走共享观测 seam，这里只负责上报原始请求体。
            log_provider_request_body(
                "chat.completions.create",
                params,
                model_set=model_set,
                payloads=payloads,
                request_name=request_name,
                token_counter=count_payload_tokens,
            )

            if not stream:
                return await self._create_non_stream(
                    client=client,
                    params=params,
                    tool_call_compat=tool_call_compat,
                    openai_tools=openai_tools,
                    api_key=api_key,
                    base_url=base_url,
                    timeout=timeout,
                    trust_env=trust_env,
                    force_ipv4=force_ipv4,
                    model_name=model_name,
                )

            return await self._create_stream(client=client, params=params)

    async def _create_non_stream(
        self,
        *,
        client: Any,
        params: dict[str, Any],
        tool_call_compat: bool,
        openai_tools: list[dict[str, Any]],
        api_key: str,
        base_url: str | None,
        timeout: float | None,
        trust_env: bool,
        force_ipv4: bool,
        model_name: str,
    ) -> tuple[str | None, list[dict[str, Any]] | None, None, str | None, dict[str, Any] | None]:
        """执行非流式聊天请求并返回解析结果。

        遇到网络/超时异常时会驱逐缓存的客户端，以便下次请求重建连接。

        Args:
            client: AsyncOpenAI 实例。
            params: 请求参数 dict。
            tool_call_compat: 是否使用工具调用兼容模式。
            openai_tools: 已转换的 tools 列表。
            api_key: API 密钥（用于驱逐缓存）。
            base_url: base URL（用于驱逐缓存）。
            timeout: 超时（用于驱逐缓存）。
            trust_env: 代理环境变量开关（用于驱逐缓存）。
            force_ipv4: IPv4 强制标志（用于驱逐缓存）。
            model_name: 模型名称（用于错误信息）。

        Returns:
            四元组 ``(message_content, tool_calls, None, reasoning_content)``。

        Raises:
            LLMContentFilterError: 模型返回空 choices 时抛出。
        """
        trace = start_provider("chat.completions.create", params)
        try:
            resp = await client.chat.completions.create(**params)
        except Exception as e:
            err_name = type(e).__name__.lower()
            err_text = str(e).lower()
            if any(
                kw in err_name or kw in err_text
                for kw in ("timeout", "connect", "network", "transport")
            ):
                stale = self._evict_client(
                    api_key=api_key,
                    base_url=base_url,
                    timeout=timeout,
                    trust_env=trust_env,
                    force_ipv4=force_ipv4,
                )
                if stale is not None:
                    try:
                        await stale.close()
                    except Exception:
                        pass
            raise

        if trace is not None:
            trace.raw(resp)
        if not resp.choices:
            raise LLMContentFilterError(
                f"模型返回空响应（可能触发了安全过滤器）。Response: {resp}",
                filter_type="empty_choices",
                model=model_name,
            )

        msg = resp.choices[0].message
        message_content, tool_calls, reasoning_content = _parse_completion_message(msg)

        if tool_call_compat and openai_tools and not tool_calls:
            parsed_message, parsed_calls = parse_tool_call_compat_response(
                message_content
            )
            usage = _extract_usage(resp)
            if trace is not None:
                trace.result(
                    message=parsed_message,
                    tool_calls=parsed_calls,
                    reasoning_content=reasoning_content,
                    usage=usage,
                    stop_reason=getattr(resp.choices[0], "finish_reason", None),
                )
            return parsed_message, parsed_calls, None, reasoning_content, usage

        usage = _extract_usage(resp)
        if trace is not None:
            trace.result(
                message=message_content,
                tool_calls=tool_calls,
                reasoning_content=reasoning_content,
                usage=usage,
                stop_reason=getattr(resp.choices[0], "finish_reason", None),
            )
        return message_content, tool_calls, None, reasoning_content, usage

    async def _create_stream(
        self,
        *,
        client: Any,
        params: dict[str, Any],
    ) -> tuple[None, None, AsyncIterator[StreamEvent], None, dict[str, Any] | None]:
        """执行流式聊天请求并返回事件迭代器。

        Args:
            client: AsyncOpenAI 实例。
            params: 请求参数 dict（不含 ``stream`` 键）。

        Returns:
            五元组 ``(None, None, AsyncIterator[StreamEvent], None, None)``。
        """
        stream_params = dict(params)
        stream_params["stream"] = True
        stream_params.setdefault("stream_options", {"include_usage": True})
        trace = start_provider("chat.completions.create", stream_params, stream=True)
        stream_resp = await client.chat.completions.create(**stream_params)
        if trace is not None:
            trace.opened(stream_resp)

        async def iter_events() -> AsyncIterator[StreamEvent]:
            """逐块迭代流式响应，产出 StreamEvent。

            OpenAI 标准流格式：首包携带 tool_call id，后续增量包 id 为 None，
            通过 index 归属。使用 ``index_to_id`` 维护映射关系。
            """
            if trace is not None:
                with trace.consume():
                    index_to_id: dict[int, str] = {}

                    try:
                        # 内部启动占位使清理作用域先于返回生效，不读取任何 SDK 事件。
                        yield StreamEvent()
                        async for chunk in stream_resp:
                            trace.raw(chunk, event=True)
                            usage = _extract_usage_from_obj(_get_usage_field(chunk, "usage", None))
                            if usage:
                                yield trace.event(StreamEvent(usage=usage))

                            if not chunk.choices:
                                continue
                            choice = chunk.choices[0]
                            finish_reason = getattr(choice, "finish_reason", None)
                            if isinstance(finish_reason, str) and finish_reason:
                                yield trace.event(StreamEvent(finish_reason=finish_reason))

                            delta = choice.delta

                            content = getattr(delta, "content", None)
                            if content:
                                yield trace.event(StreamEvent(text_delta=content))

                            reasoning_content = _extract_reasoning_content(delta)
                            if reasoning_content:
                                yield trace.event(StreamEvent(reasoning_delta=reasoning_content))

                            tool_calls_delta = getattr(delta, "tool_calls", None)
                            if tool_calls_delta:
                                for tc in tool_calls_delta:
                                    fn = getattr(tc, "function", None)
                                    tc_id: str | None = getattr(tc, "id", None)
                                    tc_index: int | None = getattr(tc, "index", None)

                                    if tc_index is not None:
                                        effective_id = index_to_id.get(tc_index)
                                        if effective_id is None:
                                            effective_id = tc_id or f"call_stream_{tc_index}"
                                            index_to_id[tc_index] = effective_id
                                    else:
                                        effective_id = tc_id or "call_stream_0"

                                    yield trace.event(StreamEvent(
                                        tool_call_id=effective_id,
                                        tool_name=getattr(fn, "name", None) if fn else None,
                                        tool_args_delta=(
                                            getattr(fn, "arguments", None) if fn else None
                                        ),
                                    ))

                            function_call_delta = getattr(delta, "function_call", None)
                            if function_call_delta and not tool_calls_delta:
                                yield trace.event(StreamEvent(
                                    tool_call_id="function_call",
                                    tool_name=getattr(function_call_delta, "name", None),
                                    tool_args_delta=getattr(
                                        function_call_delta, "arguments", None
                                    ),
                                ))
                    finally:
                        await trace.close_resource()
            else:
                # 无trace时简化路径
                yield StreamEvent()
                async for chunk in stream_resp:
                    usage = _extract_usage_from_obj(_get_usage_field(chunk, "usage", None))
                    if usage:
                        yield StreamEvent(usage=usage)
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    finish_reason = getattr(choice, "finish_reason", None)
                    if isinstance(finish_reason, str) and finish_reason:
                        yield StreamEvent(finish_reason=finish_reason)
                    delta = choice.delta
                    content = getattr(delta, "content", None)
                    if content:
                        yield StreamEvent(text_delta=content)

        stream_iter = iter_events()
        await anext(stream_iter)  # 仅消费内部启动占位，不向调用方产出空事件。
        return None, None, stream_iter, None, None

    async def create_embedding(
        self,
        *,
        model_name: str,
        inputs: list[str],
        request_name: str,
        model_set: Any,
    ) -> list[list[float]]:
        """发起 embedding 请求，返回向量列表。

        Args:
            model_name: embedding 模型名称。
            inputs: 待向量化的文本列表，不能为空。
            request_name: 请求名称，用于追踪，此处不使用。
            model_set: 单个模型配置 dict。

        Returns:
            与 ``inputs`` 等长的向量列表，每个向量为 float 列表。

        Raises:
            TypeError: model_set 不是 dict 时抛出。
            ValueError: api_key 为空、inputs 为空或 extra_params 非 dict 时抛出。
        """
        with provider_attempt("embeddings.create", model_set, request_name, kind="embedding", stream=False):

            if not isinstance(model_set, dict):
                raise TypeError("OpenAIChatClient 期望 model_set 为单个模型配置 dict")
            if not inputs:
                raise ValueError("inputs 不能为空")

            api_key, base_url, timeout, trust_env, force_ipv4, extra_params, extra_headers, extra_query, explicit_body = (
                self._extract_model_params(model_set)
            )
            client = self._get_client(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
                trust_env=trust_env,
                force_ipv4=force_ipv4,
            )

            params: dict[str, Any] = {
                "model": model_name,
                "input": inputs,
            }
            params.update(extra_params)

            # 应用 extra_params 中的特殊键：headers/query/body
            # 与 chat completions 一致，body 走 extra_body，headers/query 走 SDK 透传。
            if explicit_body:
                existing = params.get("extra_body")
                if isinstance(existing, dict):
                    params["extra_body"] = {**explicit_body, **existing}
                else:
                    params["extra_body"] = explicit_body
            if extra_headers:
                params["extra_headers"] = extra_headers
            if extra_query:
                params["extra_query"] = extra_query

            log_provider_request_body(
                "embeddings.create",
                params,
                model_set=model_set, request_name=request_name,
                token_counter=count_payload_tokens,
            )
            trace = start_provider("embeddings.create", params, kind="embedding")
            resp = await client.embeddings.create(**params)
            if trace is not None:
                trace.raw(resp)
            data = getattr(resp, "data", None)
            if not data:
                if trace is not None:
                    trace.result(embeddings=[], usage=_extract_usage(resp))
                return []

            out: list[list[float]] = []
            for item in data:
                vec = getattr(item, "embedding", None)
                if isinstance(vec, list):
                    out.append([float(v) for v in vec])
            if trace is not None:
                trace.result(embeddings=out, usage=_extract_usage(resp))
            return out

    async def create_rerank(
        self,
        *,
        model_name: str,
        query: str,
        documents: list[Any],
        top_n: int | None,
        request_name: str,
        model_set: Any,
    ) -> list[dict[str, Any]]:
        """通过兼容 rerank HTTP 契约的 endpoint 发起排序请求。

        OpenAI SDK 并没有通用的 ``rerank`` namespace，调用 ``client.rerank.create``
        永远走不通，因此这里直接发起异步 HTTP 请求：endpoint 依次取模型配置中的
        ``rerank_url`` / ``rerank_endpoint``（模型级或 ``extra_params`` 级），
        否则由 ``base_url`` 拼接 ``/rerank``。

        请求体固定为 ``{model, query, documents, top_n?}``，并按 OpenAI 兼容的
        rerank 契约解析响应（``results`` 或 ``data``，``relevance_score`` 或
        ``score``），最终按 score 降序排序并截断到 ``top_n``。认证、限流、超时、
        传输失败和协议错误都映射为标准 LLM 异常，便于上层 policy 决定是否 failover。

        Args:
            model_name: rerank 模型名称。
            query: 查询文本，不能为空。
            documents: 待排序的文档列表（str 或 dict），不能为空。
            top_n: 返回结果数量上限，None 或非正数表示全部返回。
            request_name: 请求名称，用于追踪，此处不使用。
            model_set: 单个模型配置 dict。

        Returns:
            每个元素为 ``{"index": int, "score": float, "document": Any}``，
            按 score 降序排列。

        Raises:
            TypeError: model_set 不是 dict 时抛出。
            ValueError: query/documents 为空或 extra_params 非 dict 时抛出。
            LLMAuthenticationError: API key 被 provider 拒绝（HTTP 401/403）。
            LLMRateLimitError: provider 限流（HTTP 429）。
            LLMTimeoutError: 请求超时。
            ConnectionError: 网络传输层失败。
            LLMAPIError: 其他 HTTP 错误或响应协议错误。
        """
        with provider_attempt("rerank.create", model_set, request_name, kind="rerank", stream=False):

            if not isinstance(model_set, dict):
                raise TypeError("OpenAIChatClient 期望 model_set 为单个模型配置 dict")
            if not query:
                raise ValueError("query 不能为空")
            if not documents:
                raise ValueError("documents 不能为空")

            api_key, base_url, timeout, trust_env, force_ipv4, extra_params, extra_headers, extra_query, explicit_body = (
                self._extract_model_params(model_set)
            )
            limited_top_n = self._normalize_rerank_top_n(top_n)

            params: dict[str, Any] = {
                "model": model_name,
                "query": query,
                "documents": documents,
            }
            if limited_top_n is not None:
                params["top_n"] = limited_top_n
            # rerank 请求体字段集合固定：extra_params.body 只能补充额外字段，
            # 不能覆盖 model/query/documents 这三个由调用方决定的核心字段。
            reserved_body_fields = {"model", "query", "documents"}
            params.update(
                {
                    key: value
                    for key, value in explicit_body.items()
                    if key not in reserved_body_fields
                }
            )
            # endpoint 配置只用于路由，不应泄漏到请求体里。
            params.pop("rerank_url", None)
            params.pop("rerank_endpoint", None)

            endpoint = self._resolve_rerank_endpoint(
                model_set=model_set,
                base_url=base_url,
                extra_params=extra_params,
            )

            log_provider_request_body(
                "rerank.create",
                params,
                token_counter=count_payload_tokens,
            )

            import httpx

            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            # extra_headers 只能补充请求头，不能覆盖认证与内容类型契约：
            # 允许覆盖 Authorization 等于允许把 API key 发往攻击者指定的主机。
            headers.update(
                {
                    key: value
                    for key, value in extra_headers.items()
                    if key.casefold() not in {"authorization", "content-type"}
                }
            )

            # 统一复用共享 timeout builder，与其他 provider 客户端保持同一套超时策略。
            timeout_config = build_httpx_timeout(timeout)
            transport = build_httpx_transport(force_ipv4=force_ipv4)

            trace = start_provider("rerank.create", params, kind="rerank")
            try:
                async with httpx.AsyncClient(
                    timeout=timeout_config,
                    trust_env=trust_env,
                    transport=transport,
                ) as http_client:
                    response = await http_client.post(
                        endpoint,
                        params=extra_query,
                        headers=headers,
                        json=params,
                    )
            except httpx.TimeoutException as exc:
                raise LLMTimeoutError(
                    "Rerank API request timed out", timeout=timeout, model=model_name
                ) from exc
            except httpx.TransportError as exc:
                raise ConnectionError(
                    f"Rerank API transport failed: {type(exc).__name__}"
                ) from exc
            except httpx.HTTPError as exc:
                raise LLMConfigurationError(
                    f"Rerank API request configuration failed: {type(exc).__name__}"
                ) from exc

            if trace is not None:
                try:
                    trace.raw(response.json())
                except ValueError:
                    trace.raw({"status_code": response.status_code})
            self._raise_for_rerank_status(response, model_name=model_name)
            ranked = self._parse_rerank_payload(response, model_name=model_name)
            for item in ranked:
                index = item["index"]
                item["document"] = documents[index] if 0 <= index < len(documents) else None
            ranked.sort(key=lambda item: item["score"], reverse=True)
            if limited_top_n is not None:
                ranked = ranked[:limited_top_n]
            if trace is not None:
                trace.result(results=ranked, usage=_extract_usage(response.json()))
            return ranked

    @staticmethod
    def _normalize_rerank_top_n(top_n: int | None) -> int | None:
        """把 top_n 归一化为正整数，bool 与非正数视为"不限制"。"""
        if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n <= 0:
            return None
        return top_n

    @staticmethod
    def _resolve_rerank_endpoint(
        *,
        model_set: dict[str, Any],
        base_url: str | None,
        extra_params: dict[str, Any],
    ) -> str:
        """解析 rerank endpoint：显式 URL 优先，其次 base_url 拼接 /rerank。

        显式 URL 必须是合法的 HTTP(S) 地址且不含 userinfo：
        rerank 请求会携带 Authorization 头，允许 ``file://`` 之类的地址或
        内嵌凭据会导致密钥被发往非预期目标。

        Raises:
            LLMConfigurationError: endpoint 格式非法时抛出。
        """
        configured = model_set.get("rerank_url") or model_set.get("rerank_endpoint")
        if not configured:
            configured = extra_params.get("rerank_url") or extra_params.get(
                "rerank_endpoint"
            )
        if configured:
            endpoint = str(configured)
            parsed = urlsplit(endpoint)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise LLMConfigurationError(
                    "rerank endpoint 必须是合法的 http(s) URL"
                )
            if parsed.username or parsed.password:
                raise LLMConfigurationError(
                    "rerank endpoint 不允许包含用户名或密码"
                )
            return endpoint
        return f"{(base_url or 'https://api.openai.com/v1').rstrip('/')}/rerank"

    @staticmethod
    def _raise_for_rerank_status(response: Any, *, model_name: str) -> None:
        """把 rerank HTTP 状态码映射为标准 LLM 异常。"""
        status_code = response.status_code
        if status_code in {401, 403}:
            raise LLMAuthenticationError(
                f"Rerank API authentication failed (HTTP {status_code})",
                model=model_name,
            )
        if status_code == 429:
            raise LLMRateLimitError(
                "Rerank API rate limit exceeded",
                retry_after=parse_retry_after(getattr(response, "headers", None)),
                model=model_name,
            )
        if not response.is_success:
            raise LLMAPIError(
                f"Rerank API returned HTTP {status_code}",
                status_code=status_code,
                model=model_name,
            )

    @staticmethod
    def _parse_rerank_payload(response: Any, *, model_name: str) -> list[dict[str, Any]]:
        """校验并解析 rerank 响应体，返回未排序的 index/score 列表。"""

        def protocol_error(message: str) -> LLMAPIError:
            """构造带 HTTP 状态码和模型名的 rerank 响应协议错误。

            Args:
                message: 响应违反协议的具体原因。
            """
            return LLMAPIError(
                message, status_code=response.status_code, model=model_name
            )

        try:
            payload = response.json()
        except (ValueError, TypeError) as exc:
            raise protocol_error("Rerank API response must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise protocol_error("Rerank API response must be a JSON object")
        if "results" not in payload and "data" not in payload:
            raise protocol_error("Rerank API response lacks results/data")

        data = payload.get("results", payload.get("data"))
        if data is None:
            data = []
        if not isinstance(data, list):
            raise protocol_error("Rerank API response results must be a list")

        ranked: list[dict[str, Any]] = []
        for record in data:
            if not isinstance(record, dict):
                raise protocol_error("Rerank API result item must be an object")
            index = record.get("index")
            if isinstance(index, bool) or not isinstance(index, int):
                raise protocol_error("Rerank API result index must be an integer")
            score = record.get("relevance_score")
            if score is None:
                score = record.get("score")
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                raise protocol_error("Rerank API result score must be numeric")
            ranked.append({"index": index, "score": float(score), "document": None})
        return ranked

    async def create_transcription(
        self,
        *,
        model_name: str,
        audio_bytes: bytes,
        request_name: str,
        model_set: Any,
    ) -> str:
        """发起语音转文字请求（OpenAI audio/transcriptions 接口）。

        Args:
            model_name: ASR 模型名称。
            audio_bytes: WAV 格式的音频字节数据。
            request_name: 请求名称，用于追踪，此处不使用。
            model_set: 单个模型配置 dict。

        Returns:
            识别出的文字内容。

        Raises:
            TypeError: model_set 不是 dict 时抛出。
            ValueError: api_key 为空或 extra_params 非 dict 时抛出。
        """
        import io

        del request_name

        if not isinstance(model_set, dict):
            raise TypeError("OpenAIChatClient 期望 model_set 为单个模型配置 dict")

        api_key, base_url, timeout, trust_env, force_ipv4, _, extra_headers, extra_query, explicit_body = (
            self._extract_model_params(model_set)
        )
        client = self._get_client(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            trust_env=trust_env,
            force_ipv4=force_ipv4,
        )

        kwargs: dict[str, Any] = {
            "model": model_name,
            "file": ("audio.wav", io.BytesIO(audio_bytes), "audio/wav"),
        }
        # 应用 HTTP 层参数：headers/query/body
        if explicit_body:
            kwargs["extra_body"] = explicit_body
        if extra_headers:
            kwargs["extra_headers"] = extra_headers
        if extra_query:
            kwargs["extra_query"] = extra_query

        resp = await client.audio.transcriptions.create(**kwargs)
        text = getattr(resp, "text", None)
        return text if isinstance(text, str) else str(resp)
