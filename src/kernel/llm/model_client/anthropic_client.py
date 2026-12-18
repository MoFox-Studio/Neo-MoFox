"""
Anthropic 模型客户端实现。

实现 ChatModelClient 协议，基于 anthropic SDK 提供异步聊天、流式输出、
工具调用和 thinking/reasoning 内容支持。
"""

from __future__ import annotations

# 这个模块把内部 payload 模型适配到 Anthropic 的 message 和 tool 格式。
# timeout、schema 和请求观测等共享逻辑直接来自 ``model_client.shared``，
# 这样当前文件可以更聚焦在 Anthropic 特有的转换规则和流处理上。

import asyncio
import json
import math
import threading
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx
from datetime import datetime, timezone
from typing import Any, AsyncIterator, cast

from src.kernel.llm.payload.tooling import LLMUsable
from src.kernel.network import build_httpx_transport

from ..exceptions import LLMAPIError, LLMConfigurationError
from ..payload import Image, LLMPayload, ReasoningText, Text, ToolCall, ToolResult
from ..roles import ROLE
from ..token_counter import count_payload_tokens
from .base import ProviderModelInfo, StreamEvent
from ..request_trace import provider_attempt, start_provider
from .shared import (
    build_httpx_timeout,
    extract_model_transport_params,
    inject_reason_parameter,
    log_provider_request_body,
    normalize_schema_for_grammar,
)


_ClientCacheKey = tuple[str, str | None, int, float | None, bool, bool]
_ProviderPayload = dict[str, object]


def _get_attr(data: Any, name: str, default: object | None = None) -> Any:
    """从对象或字典中读取属性。"""
    if isinstance(data, dict):
        return data.get(name, default)
    return getattr(data, name, default)


def _to_anthropic_tool(tool: LLMUsable) -> _ProviderPayload:
    """将单个 LLMUsable 工具转换为 Anthropic tools 格式。"""
    schema = tool.to_schema()
    if schema.get("type") == "function" and "function" in schema:
        function_schema = dict(schema["function"])
    else:
        function_schema = dict(schema)

    input_schema = function_schema.get("parameters", {})
    if isinstance(input_schema, dict):
        input_schema = dict(input_schema)
        # grammar 清理和 reason 注入统一集中处理，避免不同 provider 适配器
        # 在工具 schema 行为上逐渐分叉。
        normalize_schema_for_grammar(input_schema)
        input_schema = inject_reason_parameter(tool, input_schema)

    return {
        "name": str(function_schema.get("name") or "tool"),
        "description": str(function_schema.get("description") or ""),
        "input_schema": input_schema,
    }


def _to_openai_compatible_tool(tool: LLMUsable) -> _ProviderPayload:
    """将工具转换为 OpenAI 风格的 tools 格式。"""
    schema = tool.to_schema()
    if schema.get("type") == "function" and "function" in schema:
        function_schema = dict(schema["function"])
    else:
        function_schema = dict(schema)

    parameters = function_schema.get("parameters", {})
    if isinstance(parameters, dict):
        parameters = dict(parameters)
        normalize_schema_for_grammar(parameters)

    return {
        "type": "function",
        "function": {
            "name": str(function_schema.get("name") or "tool"),
            "description": str(function_schema.get("description") or ""),
            "parameters": parameters,
        },
    }


def _image_to_anthropic_source(image: Image) -> dict[str, str]:
    """将内部 Image 转换为 Anthropic image source。"""
    return {
        "type": "base64",
        "media_type": "image/png",
        "data": image.value,
    }


def _to_plain_text(parts: list[object]) -> str:
    """把内容片段尽量转成纯文本。"""
    chunks: list[str] = []
    for part in parts:
        if isinstance(part, Text):
            chunks.append(part.text)
            continue
        if isinstance(part, ReasoningText):
            continue
        to_text = getattr(part, "to_text", None)
        if callable(to_text):
            try:
                value = to_text()
            except Exception:
                value = ""
            chunks.append(value if isinstance(value, str) else str(value))
            continue
        chunks.append(str(part))
    return "".join(chunks)


def _reasoning_part_to_anthropic_block(part: ReasoningText) -> _ProviderPayload | None:
    """将带元数据的 ReasoningText 转换为 Anthropic thinking block。"""
    if isinstance(part.redacted_data, str) and part.redacted_data:
        return {
            "type": "redacted_thinking",
            "data": part.redacted_data,
        }

    if isinstance(part.signature, str):
        return {
            "type": "thinking",
            "thinking": part.text,
            "signature": part.signature,
        }

    return None


def _extract_anthropic_reasoning_parts(message: object) -> list[ReasoningText]:
    """从 Anthropic 响应中提取可回传的 thinking block。"""
    reasoning_parts: list[ReasoningText] = []
    content = _get_attr(message, "content", [])
    if not isinstance(content, list):
        return reasoning_parts

    for block in content:
        block_type = _get_attr(block, "type")
        if block_type == "thinking":
            thinking_text = _get_attr(block, "thinking", "")
            signature = _get_attr(block, "signature")
            reasoning_parts.append(
                ReasoningText(
                    thinking_text if isinstance(thinking_text, str) else "",
                    signature=str(signature) if isinstance(signature, str) else None,
                )
            )
            continue
        if block_type == "redacted_thinking":
            data = _get_attr(block, "data")
            if isinstance(data, str):
                reasoning_parts.append(ReasoningText("", redacted_data=data))

    return reasoning_parts


def _extract_anthropic_usage(usage_obj: object) -> dict[str, Any]:
    """从 Anthropic usage 对象中提取标准化统计信息。

    Anthropic 的 usage 字段包含：
    - input_tokens / output_tokens：基础 token 计数
    - cache_creation_input_tokens / cache_read_input_tokens：缓存相关

    Anthropic 的 output_tokens 已包含 reasoning tokens，因此设置
    ``completion_includes_reasoning=True`` 以避免下游重复计算成本。
    """
    if usage_obj is None:
        return {}

    prompt_tokens = _get_attr(usage_obj, "input_tokens", 0) or 0
    completion_tokens = _get_attr(usage_obj, "output_tokens", 0) or 0
    cache_write_tokens = _get_attr(usage_obj, "cache_creation_input_tokens", 0) or 0
    cache_hit_tokens = _get_attr(usage_obj, "cache_read_input_tokens", 0) or 0

    result: dict[str, Any] = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cache_hit_tokens": cache_hit_tokens,
        "cache_miss_tokens": max(prompt_tokens - cache_hit_tokens, 0),
        "cache_write_tokens": cache_write_tokens,
        "completion_includes_reasoning": True,
    }
    return result


def _payloads_to_anthropic_messages(
    payloads: list[LLMPayload],
    *,
    tool_format: str = "anthropic",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """将内部 LLMPayload 列表转换为 Anthropic messages、tools 与 system。"""
    system_blocks: list[_ProviderPayload] = []
    messages: list[_ProviderPayload] = []
    tools: list[_ProviderPayload] = []
    for payload in payloads:
        if payload.role == ROLE.TOOL:
            for item in payload.content:
                if hasattr(item, "to_schema"):
                    tool = cast(LLMUsable, item)
                    if tool_format == "openai":
                        tools.append(_to_openai_compatible_tool(tool))
                    else:
                        tools.append(_to_anthropic_tool(tool))
            continue

        if payload.role == ROLE.SYSTEM:
            for part in payload.content:
                if isinstance(part, Text):
                    system_blocks.append({"type": "text", "text": part.text})
                else:
                    system_blocks.append({"type": "text", "text": str(part)})
            continue

        if payload.role == ROLE.TOOL_RESULT:
            content_blocks: list[_ProviderPayload] = []
            fallback_parts: list[object] = []
            for part in payload.content:
                if isinstance(part, ToolResult):
                    tool_content = part.to_text()
                    block: _ProviderPayload = {
                        "type": "tool_result",
                        "content": tool_content,
                    }
                    if part.call_id:
                        block["tool_use_id"] = part.call_id
                    content_blocks.append(block)
                    continue
                fallback_parts.append(part)

            fallback_text = _to_plain_text(fallback_parts)
            if fallback_text:
                content_blocks.append({"type": "text", "text": fallback_text})

            messages.append({
                "role": "user",
                "content": content_blocks or [{"type": "text", "text": ""}],
            })
            continue

        role = "assistant" if payload.role == ROLE.ASSISTANT else "user"
        content_blocks: list[_ProviderPayload] = []
        text_chunks: list[str] = []
        for index, part in enumerate(payload.content):
            if isinstance(part, Text):
                content_blocks.append({"type": "text", "text": part.text})
                text_chunks.append(part.text)
                continue

            if isinstance(part, Image):
                content_blocks.append(
                    {
                        "type": "image",
                        "source": _image_to_anthropic_source(part),
                    }
                )
                continue

            if isinstance(part, ToolCall) and role == "assistant":
                raw_args = part.args
                if isinstance(raw_args, dict):
                    parsed_args: dict[str, object] = raw_args
                elif isinstance(raw_args, str):
                    try:
                        loaded = json.loads(raw_args)
                    except Exception:
                        loaded = {"input": raw_args}
                    parsed_args = (
                        {str(key): value for key, value in loaded.items()}
                        if isinstance(loaded, dict)
                        else {"input": loaded}
                    )
                else:
                    parsed_args = {"input": str(raw_args)}

                content_blocks.append(
                    {
                        "type": "tool_use",
                        "id": part.id or f"toolu_{index}",
                        "name": part.name,
                        "input": parsed_args,
                    }
                )
                continue

            if isinstance(part, ReasoningText):
                if role == "assistant":
                    reasoning_block = _reasoning_part_to_anthropic_block(part)
                    if reasoning_block is not None:
                        content_blocks.append(reasoning_block)
                continue

            to_text = getattr(part, "to_text", None)
            if callable(to_text):
                try:
                    value = to_text()
                except Exception:
                    value = ""
                content_blocks.append({"type": "text", "text": value if isinstance(value, str) else str(value)})
                continue

            content_blocks.append({"type": "text", "text": str(part)})

        messages.append({
            "role": role,
            "content": content_blocks or [{"type": "text", "text": ""}],
        })

    return messages, tools, system_blocks


def _parse_anthropic_message(message: object) -> tuple[str, list[dict[str, Any]], str | None]:
    """从 Anthropic 响应中提取文本、工具调用与 reasoning 内容。"""
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[_ProviderPayload] = []

    content = _get_attr(message, "content", [])
    if not isinstance(content, list):
        content = []

    for block in content:
        block_type = _get_attr(block, "type")
        if block_type == "text":
            text_parts.append(str(_get_attr(block, "text", "")))
            continue
        if block_type == "thinking":
            thinking_text = _get_attr(block, "thinking", "")
            if isinstance(thinking_text, str) and thinking_text:
                reasoning_parts.append(thinking_text)
            continue
        if block_type == "tool_use":
            tool_calls.append(
                {
                    "id": _get_attr(block, "id"),
                    "name": str(_get_attr(block, "name", "")),
                    "args": _get_attr(block, "input", {}),
                }
            )

    reasoning_content = "".join(reasoning_parts) or None
    return "".join(text_parts), tool_calls, reasoning_content


class AnthropicChatClient:
    """Anthropic 聊天客户端。"""

    def __init__(self) -> None:
        """初始化客户端缓存。"""
        self._lock = threading.Lock()
        self._clients: dict[_ClientCacheKey, object] = {}

    def _get_loop_key(self) -> int:
        """获取当前事件循环的唯一标识。"""
        import asyncio

        try:
            loop = asyncio.get_running_loop()
            return id(loop)
        except RuntimeError:
            return 0

    def _extract_model_params(
        self, model_set: Mapping[str, object]
    ) -> tuple[
        str,
        str | None,
        float | None,
        bool,
        bool,
        dict[str, object],
        dict[str, str],
        dict[str, object],
        dict[str, object],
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

    def _get_client(
        self,
        *,
        api_key: str,
        base_url: str | None,
        timeout: float | None,
        trust_env: bool,
        force_ipv4: bool,
    ) -> object:
        """获取或创建 AsyncAnthropic 客户端。"""
        loop_key = self._get_loop_key()
        timeout_key = float(timeout) if isinstance(timeout, (int, float)) else None
        cache_key: _ClientCacheKey = (
            api_key,
            base_url,
            loop_key,
            timeout_key,
            trust_env,
            force_ipv4,
        )

        with self._lock:
            cached = self._clients.get(cache_key)
            if cached is not None:
                return cached

        try:
            from anthropic import AsyncAnthropic  # type: ignore[reportMissingImports]
        except ImportError as exc:
            raise LLMConfigurationError("Anthropic SDK 未安装，请先安装 anthropic 依赖") from exc

        # 统一复用共享 timeout builder，确保所有 provider 客户端应用同一套
        # httpx timeout 策略。
        timeout_config = build_httpx_timeout(timeout)
        # 传 None 让 httpx 继续装载 trust_env 解析出的环境代理；只有强制 IPv4
        # 时才显式指定 transport（显式 transport 会禁用环境代理）。
        transport = build_httpx_transport(force_ipv4=force_ipv4)
        http_client_kwargs: dict[str, Any] = {
            "transport": transport,
            "trust_env": trust_env,
        }
        if timeout_config is not None:
            http_client_kwargs["timeout"] = timeout_config

        http_client = httpx.AsyncClient(**http_client_kwargs)
        kwargs: dict[str, Any] = {"api_key": api_key, "http_client": http_client, "max_retries": 0}
        if base_url:
            kwargs["base_url"] = base_url
        if isinstance(timeout, (int, float)):
            kwargs["timeout"] = float(timeout)

        client = AsyncAnthropic(**kwargs)
        with self._lock:
            self._clients[cache_key] = client
        return client

    async def list_models(
        self,
        *,
        model_set: Any,
        timeout: float,
        first_page_only: bool = False,
    ) -> list[ProviderModelInfo]:
        """用独占 HTTP 客户端列出 Anthropic ``/models`` 的完整分页。

        Args:
            model_set: 单个模型的传输配置，读取凭据、端点与 HTTP 选项。
            timeout: 整次清单查询的秒级预算，会与模型配置取较小值。
            first_page_only: 仅获取首页，用于供应商可达性检查。

        Returns:
            按远端分页顺序排列的统一模型条目；合法空列表返回空数组。

        Raises:
            TypeError: model_set 不是单个模型配置字典。
            ValueError: 凭据、端点或超时配置不合法。
            LLMAPIError: 远端返回非成功状态或非法分页响应。
            TimeoutError: 全部页面共用的查询预算耗尽。
        """
        if not isinstance(model_set, dict):
            raise TypeError("AnthropicChatClient 期望 model_set 为单个模型配置 dict")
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
        endpoint = base_url or "https://api.anthropic.com/v1"
        is_official_api = urlsplit(endpoint).hostname == "api.anthropic.com"
        headers = {
            key: value
            for key, value in extra_headers.items()
            if key.casefold() not in {"authorization", "x-api-key", "anthropic-version"}
        }
        if is_official_api:
            headers.update({"x-api-key": api_key, "anthropic-version": "2023-06-01"})
        elif api_key:
            # OpenAI-compatible custom gateways historically use Bearer authentication.
            headers["Authorization"] = f"Bearer {api_key}"

        models: list[ProviderModelInfo] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        deadline = asyncio.get_running_loop().time() + effective_timeout
        client_kwargs: dict[str, Any] = {
            "timeout": build_httpx_timeout(effective_timeout),
            "trust_env": trust_env,
            "follow_redirects": False,
        }
        transport = build_httpx_transport(force_ipv4=force_ipv4)
        if transport is not None:
            client_kwargs["transport"] = transport
        async with httpx.AsyncClient(**client_kwargs) as client:
            while True:
                query = dict(extra_query)
                if cursor is not None:
                    query["after_id"] = cursor
                remaining = max(0.001, deadline - asyncio.get_running_loop().time())
                async with asyncio.timeout_at(deadline):
                    response = await client.get(
                        endpoint.rstrip("/") + "/models",
                        headers=headers,
                        params=query,
                        timeout=build_httpx_timeout(remaining),
                    )
                if response.status_code < 200 or response.status_code >= 300:
                    raise LLMAPIError(
                        f"Anthropic model listing failed with HTTP {response.status_code}",
                        status_code=response.status_code,
                    )
                try:
                    payload = response.json()
                except ValueError as error:
                    raise LLMAPIError("Anthropic model listing returned invalid JSON") from error
                if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                    raise LLMAPIError("Anthropic model listing returned an invalid response")
                if first_page_only:
                    break
                for item in payload["data"]:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    created_raw = item.get("created_at")
                    created_at: int | None = None
                    if isinstance(created_raw, int) and not isinstance(created_raw, bool):
                        created_at = created_raw
                    elif isinstance(created_raw, str):
                        try:
                            parsed = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                            if parsed.tzinfo is None:
                                parsed = parsed.replace(tzinfo=timezone.utc)
                            created_at = int(parsed.timestamp())
                        except ValueError:
                            created_at = None
                    models.append(
                        ProviderModelInfo(
                            model_id=str(item["id"]),
                            display_name=(
                                str(item["display_name"])
                                if item.get("display_name") is not None
                                else None
                            ),
                            created_at=created_at,
                        )
                    )
                if not payload.get("has_more"):
                    break
                next_cursor = payload.get("last_id") or payload.get("after_id")
                if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                    raise LLMAPIError("Anthropic model listing returned an invalid pagination cursor")
                seen_cursors.add(next_cursor)
                cursor = next_cursor
        return models

    async def create(
        self,
        *,
        model_name: str,
        payloads: list[LLMPayload],
        tools: list[LLMUsable],
        request_name: str,
        model_set: object,
        stream: bool,
    ) -> tuple[
        str | None,
        list[dict[str, Any]] | None,
        AsyncIterator[StreamEvent] | None,
        str | list[ReasoningText] | None,
        dict[str, Any] | None,
    ]:
        """发起一次 Anthropic 消息请求。"""
        with provider_attempt("messages.create", model_set, request_name, kind="chat", stream=stream):
            del tools

            if not isinstance(model_set, dict):
                raise TypeError("AnthropicChatClient 期望 model_set 为单个模型配置 dict")

            api_key, base_url, timeout, trust_env, force_ipv4, extra_params, extra_headers, extra_query, explicit_body = self._extract_model_params(model_set)
            tool_format = str(extra_params.pop("tool_format", "anthropic"))
            # 提取 Anthropic 原生 thinking 参数，由 SDK 负责校验和序列化
            thinking = extra_params.pop("thinking", None)
            client = self._get_client(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
                trust_env=trust_env,
                force_ipv4=force_ipv4,
            )

            messages, anthropic_tools, system_blocks = _payloads_to_anthropic_messages(
                payloads,
                tool_format=tool_format,
            )
            params: dict[str, object] = {
                "model": model_name,
                "messages": messages,
                "max_tokens": int(model_set.get("max_tokens") or 1024),
            }
            if system_blocks:
                params["system"] = system_blocks
            if anthropic_tools:
                params["tools"] = anthropic_tools
                params.setdefault("tool_choice", {"type": "auto"})

            temperature = model_set.get("temperature")
            if isinstance(temperature, (int, float)) and thinking is None:
                params["temperature"] = float(temperature)

            if thinking is not None:
                params["thinking"] = thinking

            params.update(extra_params)

            # 应用 extra_params 中的 HTTP 层特殊键：headers/query/body
            # Anthropic SDK 原生支持 extra_headers/extra_query/extra_body，
            # 这些参数直接注入到实际 HTTP 请求中，与普通请求体字段区分开。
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

            # 请求检查和 token 估算统一走共享观测 seam，这里只负责上报原始请求体。
            log_provider_request_body(
                "messages.create",
                params,
                model_set=model_set,
                payloads=payloads,
                request_name=request_name,
                token_counter=count_payload_tokens,
            )

            if stream:
                return await self._create_stream(client=client, params=params)
            return await self._create_non_stream(client=client, params=params)

    async def _create_non_stream(
        self,
        *,
        client: Any,
        params: dict[str, object],
    ) -> tuple[str | None, list[dict[str, Any]] | None, None, list[ReasoningText] | None, dict[str, Any] | None]:
        """执行非流式 Anthropic 请求。"""
        trace = start_provider("messages.create", params)
        response = await client.messages.create(**params)
        trace.raw(response)
        message_text, tool_calls, reasoning_content = _parse_anthropic_message(response)
        reasoning_parts = _extract_anthropic_reasoning_parts(response)
        if not reasoning_parts and reasoning_content:
            reasoning_parts = [ReasoningText(reasoning_content)]
        usage = _extract_anthropic_usage(getattr(response, "usage", None))
        trace.result(message=message_text, tool_calls=tool_calls, reasoning_content=reasoning_content,
                     reasoning_parts=reasoning_parts, usage=usage,
                     stop_reason=_get_attr(response, "stop_reason"))
        return message_text, tool_calls, None, reasoning_parts or None, usage

    async def _create_stream(
        self,
        *,
        client: Any,
        params: dict[str, object],
    ) -> tuple[None, None, AsyncIterator[StreamEvent], None, None]:
        """执行流式 Anthropic 请求并返回事件迭代器。

        流式响应中 usage 信息分两处出现：
        - ``message_start`` 事件携带 input_tokens 和 cache 相关字段；
        - ``message_delta`` 事件携带 output_tokens。

        两者合并后通过 StreamEvent(usage=...) 产出。
        """
        trace = start_provider("messages.stream", {**params, "stream": True}, stream=True)
        trace.opened()

        async def iter_events() -> AsyncIterator[StreamEvent]:
            """逐事件解析原生流，内部启动占位仅用于激活关闭逻辑。"""
            with trace.consume():
                # 返回前激活终态处理，尚未消费就关闭时也能记录取消。
                yield StreamEvent()
                tool_block_meta: dict[int, tuple[str | None, str | None]] = {}
                # Anthropic 流式 usage 分两处：message_start 给 input，message_delta 给 output
                input_usage: dict[str, Any] = {}

                # 真正消费时才创建管理器，避免遗留未等待的 SDK 请求协程。
                async with client.messages.stream(**params) as stream:
                    async for event in stream:
                        trace.raw(event, event=True)
                        event_type = _get_attr(event, "type")

                        # ── message_start：提取 input 侧 usage ──
                        if event_type == "message_start":
                            msg_obj = _get_attr(event, "message")
                            if msg_obj is not None:
                                msg_usage = _get_attr(msg_obj, "usage")
                                if msg_usage is not None:
                                    input_usage = _extract_anthropic_usage(msg_usage)
                            continue

                        # ── message_delta：合并 output 侧 usage 并产出 StreamEvent ──
                        if event_type == "message_delta":
                            delta = _get_attr(event, "delta")
                            stop_reason = _get_attr(delta, "stop_reason")

                            delta_usage = _get_attr(event, "usage")
                            if delta_usage is not None:
                                output_tokens = _get_attr(delta_usage, "output_tokens", 0) or 0
                                input_usage["completion_tokens"] = output_tokens
                                # Anthropic output_tokens 已包含 reasoning tokens
                                input_usage["completion_includes_reasoning"] = True
                                input_usage["total_tokens"] = input_usage.get("prompt_tokens", 0) + output_tokens
                            yield trace.event(StreamEvent(
                                usage=dict(input_usage) if input_usage else None,
                                stop_reason=str(stop_reason) if stop_reason else None,
                            ))
                            continue

                        if event_type in {"message_stop", "ping", "content_block_stop"}:
                            continue

                        if event_type == "error":
                            error = _get_attr(event, "error", {})
                            message = _get_attr(error, "message", "Anthropic stream error")
                            raise RuntimeError(str(message))

                        if event_type == "content_block_start":
                            index = _get_attr(event, "index", -1)
                            content_block = _get_attr(event, "content_block")
                            block_type = _get_attr(content_block, "type")
                            if block_type in {"thinking", "redacted_thinking"}:
                                if block_type == "redacted_thinking":
                                    redacted_data = _get_attr(content_block, "data")
                                    yield trace.event(StreamEvent(
                                        reasoning_block_type=str(block_type),
                                        reasoning_redacted_data=str(redacted_data) if redacted_data else None,
                                    ))
                                else:
                                    yield trace.event(StreamEvent(reasoning_block_type=str(block_type)))
                                continue
                            if block_type in {"tool_use", "server_tool_use"}:
                                tool_call_id = _get_attr(content_block, "id")
                                tool_name = _get_attr(content_block, "name")
                                tool_block_meta[int(index)] = (tool_call_id, tool_name)
                                yield trace.event(StreamEvent(tool_call_id=tool_call_id, tool_name=tool_name))
                            continue

                        if event_type != "content_block_delta":
                            continue

                        index = int(_get_attr(event, "index", -1))
                        delta = _get_attr(event, "delta")
                        delta_type = _get_attr(delta, "type")

                        if delta_type == "text_delta":
                            yield trace.event(StreamEvent(text_delta=str(_get_attr(delta, "text", ""))))
                            continue

                        if delta_type == "thinking_delta":
                            yield trace.event(StreamEvent(reasoning_delta=str(_get_attr(delta, "thinking", ""))))
                            continue

                        if delta_type == "signature_delta":
                            yield trace.event(StreamEvent(reasoning_signature_delta=str(_get_attr(delta, "signature", ""))))
                            continue

                        if delta_type == "input_json_delta":
                            tool_call_id, tool_name = tool_block_meta.get(index, (None, None))
                            yield trace.event(StreamEvent(
                                tool_call_id=tool_call_id,
                                tool_name=tool_name,
                                tool_args_delta=str(_get_attr(delta, "partial_json", "")),
                            ))

        stream_iter = iter_events()
        await anext(stream_iter)  # 仅消费内部启动占位，不进入 SDK 流上下文。
        return None, None, stream_iter, None, None


__all__ = [
    "AnthropicChatClient",
    "_payloads_to_anthropic_messages",
    "_parse_anthropic_message",
]
