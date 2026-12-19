"""LLM Provider 客户端共享辅助逻辑。

这个模块承载 OpenAI 与 Anthropic 适配层都会复用的无关 provider 的逻辑，
用于统一传输参数归一化、schema 清洗以及请求观测能力，避免各个客户端随时间
逐渐出现行为漂移。
"""

from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx

from src.kernel.llm.payload.tooling import LLMUsable
from src.kernel.network import build_httpx_transport

from ..exceptions import LLMAPIError
from ..observation import capture_provider_request
from .base import ProviderModelInfo


def build_httpx_timeout(timeout: float | None) -> Any:
    """兼容旧导入路径，转发到 kernel.network 的统一实现。"""
    from src.kernel.network import build_httpx_timeout as _build_httpx_timeout

    return _build_httpx_timeout(timeout)


def _positive_timeout(value: Any, *, label: str) -> float:
    """将秒级超时规范化为正有限数，拒绝布尔和非数值输入。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a positive finite number")
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be a positive finite number")
    return float(value)


def validate_probe_timeout(timeout: float) -> float:
    """校验探活秒级超时为非布尔正有限数。"""
    return _positive_timeout(timeout, label="model listing timeout")


def validate_list_models_request(
    model_set: Any, timeout: float, *, client_label: str,
) -> None:
    """在创建网络资源前校验单个模型字典和清单调用预算。"""
    if not isinstance(model_set, dict):
        raise TypeError(f"{client_label} 期望 model_set 为单个模型配置 dict")
    _positive_timeout(timeout, label="model listing timeout")


class ListingBudget:
    """让整次清单或探活调用共享同一绝对截止时间。"""

    def __init__(self, timeout: float, model_timeout: float | None = None) -> None:
        """校验调用预算，并按模型配置的超时取较小值。"""
        self.timeout = _positive_timeout(timeout, label="model listing timeout")
        if model_timeout is not None:
            self.timeout = min(self.timeout, _positive_timeout(model_timeout, label="model timeout"))
        self._loop = asyncio.get_running_loop()
        self.deadline = self._loop.time() + self.timeout

    def remaining(self) -> float:
        """返回当前剩余秒数，避免向 HTTP 层传入零或负超时。"""
        return max(0.001, self.deadline - self._loop.time())


def advance_pagination_cursor(cursor: Any, seen: set[str]) -> str:
    """记录合法的新游标；非法或重复游标均视为供应商协议错误。"""
    if not isinstance(cursor, str) or not cursor.strip() or cursor in seen:
        raise LLMAPIError("model listing returned an invalid pagination cursor")
    seen.add(cursor)
    return cursor


def build_provider_model_info(
    item: Any, *, created_field: str = "created",
) -> ProviderModelInfo | None:
    """从字典或 SDK 条目构造统一模型信息，并将 ISO 时间转换为 UTC 秒。"""
    def field(name: str) -> Any:
        """兼容供应商 JSON 字典和 SDK 对象字段。"""
        return item.get(name) if isinstance(item, dict) else getattr(item, name, None)

    model_id = field("id")
    if not model_id:
        return None
    created = field(created_field)
    created_at: int | None = None
    if isinstance(created, int) and not isinstance(created, bool):
        created_at = created
    elif isinstance(created, str):
        try:
            parsed = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            created_at = int(parsed.astimezone(UTC).timestamp())
        except (ValueError, OverflowError, OSError):
            pass
    display_name = field("display_name")
    owned_by = field("owned_by")
    return ProviderModelInfo(
        model_id=str(model_id),
        display_name=str(display_name) if display_name is not None else None,
        owned_by=str(owned_by) if owned_by is not None else None,
        created_at=created_at,
    )


@asynccontextmanager
async def ephemeral_httpx_client(
    *, timeout: float, trust_env: bool, force_ipv4: bool,
    client: httpx.AsyncClient | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    event_hooks: Mapping[str, list[Any]] | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    """借用外部客户端或创建并回收独占客户端，支持传输与事件钩子注入。"""
    if client is not None:
        _positive_timeout(timeout, label="model timeout")
        yield client
        return
    owned_client: httpx.AsyncClient | None = None
    owned_transport = transport
    try:
        validated_timeout = _positive_timeout(timeout, label="model timeout")
        if owned_transport is None:
            owned_transport = build_httpx_transport(force_ipv4=force_ipv4)
        kwargs: dict[str, Any] = {
            "timeout": build_httpx_timeout(validated_timeout), "trust_env": trust_env,
            "follow_redirects": False, "transport": owned_transport,
        }
        if event_hooks is not None:
            kwargs["event_hooks"] = dict(event_hooks)
        owned_client = httpx.AsyncClient(**kwargs)
        yield owned_client
    finally:
        if owned_client is not None:
            await owned_client.aclose()
        elif owned_transport is not None:
            await owned_transport.aclose()


async def request_models_http(
    base_url: str, api_key: str, timeout: float, trust_env: bool, force_ipv4: bool,
    headers: Mapping[str, str] | None = None,
    *, query: Mapping[str, object] | None = None,
    client: httpx.AsyncClient | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    event_hooks: Mapping[str, list[Any]] | None = None,
    allow_empty_api_key: bool = False, parse_json: bool = True,
    api_key_header: str = "Authorization",
) -> tuple[int, Any, ValueError | None]:
    """请求 ``GET /models``，返回状态、可选 JSON 及解析错误。

    外部客户端由调用方回收；未传入时使用独占临时客户端。空 key 默认拒绝，
    显式允许匿名时移除 Authorization；指定认证头使用原始 key，否则使用 Bearer。
    ``parse_json=False`` 完全跳过正文解析，适用于只需真实状态的探活。
    """
    try:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("model.base_url cannot be empty")
        url = httpx.URL(base_url)
        if url.scheme not in {"http", "https"} or not url.host:
            raise ValueError("model.base_url must be an absolute HTTP URL")
        validated_timeout = _positive_timeout(timeout, label="model timeout")
        if not api_key and not allow_empty_api_key:
            raise ValueError("model.api_key cannot be empty")
    except BaseException:
        if client is None and transport is not None:
            await transport.aclose()
        raise
    request_headers = httpx.Headers(headers or {})
    if api_key:
        request_headers[api_key_header] = (
            f"Bearer {api_key}" if api_key_header.casefold() == "authorization" else api_key
        )
    else:
        request_headers.pop("Authorization", None)

    async def perform(http_client: httpx.AsyncClient) -> tuple[int, Any, ValueError | None]:
        """借用客户端完成一次请求，并保留正文解析错误供完整清单判断。"""
        request = http_client.build_request(
            "GET", base_url.rstrip("/") + "/models", headers=request_headers,
            params=dict(query or {}), timeout=build_httpx_timeout(validated_timeout),
        )
        if not api_key:
            request.headers.pop("Authorization", None)
        response = await http_client.send(request, stream=True, auth=None, follow_redirects=False)
        try:
            if not parse_json:
                return response.status_code, None, None
            await response.aread()
            try:
                return response.status_code, response.json(), None
            except ValueError as error:
                return response.status_code, None, error
        finally:
            await response.aclose()

    async with ephemeral_httpx_client(
        timeout=validated_timeout, trust_env=trust_env, force_ipv4=force_ipv4,
        client=client, transport=transport, event_hooks=event_hooks,
    ) as owned_client:
        return await perform(owned_client)


async def fetch_models_via_http(
    base_url: str, api_key: str, timeout: float, trust_env: bool, force_ipv4: bool,
    headers: Mapping[str, str] | None = None,
    *, query: Mapping[str, object] | None = None,
) -> tuple[int, Any]:
    """兼容旧二元返回接口，允许匿名，非法 JSON（含 204）返回 None。"""
    status, payload, _json_error = await request_models_http(
        base_url, api_key, timeout, trust_env, force_ipv4, headers,
        query=query, allow_empty_api_key=True,
    )
    return status, payload


async def probe_models_http(model_set: Any, timeout: float) -> int:
    """使用公共配置解析和裁剪预算匿名或带凭据探活，返回真实 HTTP 状态。"""
    validate_list_models_request(model_set, timeout, client_label="HTTP model probe")
    (
        api_key, base_url, model_timeout, trust_env, force_ipv4, _params,
        headers, query, _body,
    ) = extract_model_transport_params(model_set, allow_empty_api_key=True)
    budget = ListingBudget(timeout, model_timeout)
    async with asyncio.timeout_at(budget.deadline):
        status, _payload, _json_error = await request_models_http(
            base_url or "", api_key, budget.remaining(), trust_env, force_ipv4, headers,
            query=query, allow_empty_api_key=True, parse_json=False,
        )
    return status


def callable_accepts_reason(callable_obj: Any) -> bool:
    """判断一个可调用对象是否已经接收注入的 ``reason`` 参数。"""
    if not callable(callable_obj):
        return False

    try:
        sig = inspect.signature(callable_obj)
    except (TypeError, ValueError):
        return False

    if "reason" in sig.parameters:
        return True

    return any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in sig.parameters.values()
    )


def normalize_schema_for_grammar(schema: Any) -> None:
    """原地规范化 JSON Schema 片段，适配 provider 的工具语法要求。"""
    if isinstance(schema, list):
        for item in schema:
            normalize_schema_for_grammar(item)
        return

    if not isinstance(schema, dict):
        return

    if schema.get("default") is None:
        schema.pop("default", None)

    if schema.get("type") == "array" and "items" not in schema:
        schema["items"] = {"type": "string"}

    if schema.get("type") == "object" and "properties" not in schema:
        schema.setdefault("additionalProperties", {"type": "string"})

    for key in (
        "properties",
        "items",
        "additionalProperties",
        "anyOf",
        "allOf",
        "oneOf",
    ):
        value = schema.get(key)
        if isinstance(value, dict):
            for child in value.values():
                normalize_schema_for_grammar(child)
        elif isinstance(value, list):
            for child in value:
                normalize_schema_for_grammar(child)


def inject_reason_parameter(
    tool: LLMUsable,
    input_schema: dict[str, object],
) -> dict[str, object]:
    """在需要时确保工具 schema 暴露必填的 ``reason`` 字段。"""
    properties_obj = input_schema.get("properties")
    properties: dict[str, object] = (
        properties_obj if isinstance(properties_obj, dict) else {}
    )
    schema_has_reason = "reason" in properties
    execute_has_reason = callable_accepts_reason(getattr(tool, "execute", None))

    if schema_has_reason or execute_has_reason:
        input_schema["properties"] = properties
        return input_schema

    properties["reason"] = {
        "type": "string",
        "description": "说明你选择此动作/工具的原因",
    }
    input_schema["properties"] = properties

    required_obj = input_schema.get("required")
    required = (
        [str(item) for item in required_obj]
        if isinstance(required_obj, list)
        else []
    )
    if "reason" not in required:
        required.append("reason")
    input_schema["required"] = required
    return input_schema


ModelTransportParams = tuple[
    str, str | None, float | None, bool, bool, dict[str, object],
    dict[str, str], dict[str, object], dict[str, object],
]


def extract_model_params(model_set: Mapping[str, object]) -> ModelTransportParams:
    """统一生成调用的传输解析，并保留原有中文配置错误提示。"""
    try:
        return extract_model_transport_params(model_set)
    except ValueError as exc:
        message = str(exc)
        if message == "model.api_key cannot be empty":
            raise ValueError("model.api_key 不能为空") from exc
        if message == "model.extra_params must be a dict":
            raise ValueError("model.extra_params 必须是 dict") from exc
        raise


def extract_model_transport_params(
    model_set: Mapping[str, object], *, allow_empty_api_key: bool = False,
) -> ModelTransportParams:
    """提取所有 provider 客户端都会使用的传输层配置。

    返回值依次为：
        ``api_key``、``base_url``、``timeout``、``trust_env``、``force_ipv4``、
        ``extra_params``、``extra_headers``、``extra_query``、``extra_body``。

    其中 ``extra_headers``/``extra_query``/``extra_body`` 取自 ``extra_params``
    中的同名特殊键（``headers``/``query``/``body``），用于直接控制 HTTP 层行为：
    请求头、URL 查询参数、请求体字段。其余键保持原有透传逻辑，由具体
    provider 客户端按其标准/非标准参数分流规则处理。

    若 ``extra_params`` 中不包含这三个特殊键，行为与历史完全一致，避免对存量
    配置造成回归。
    """
    api_key = str(model_set.get("api_key") or "")
    if not api_key and not allow_empty_api_key:
        raise ValueError("model.api_key cannot be empty")

    base_url = model_set.get("base_url")
    base_url = str(base_url) if base_url else None
    timeout = model_set.get("timeout")

    extra_params = model_set.get("extra_params")
    if extra_params is None:
        extra_params = {}
    if not isinstance(extra_params, dict):
        raise ValueError("model.extra_params must be a dict")

    normalized_extra_params = dict(extra_params)
    trust_env_raw = normalized_extra_params.pop("trust_env", None)
    trust_env = bool(trust_env_raw) if trust_env_raw is not None else True
    force_ipv4 = bool(normalized_extra_params.pop("force_ipv4", False))
    # 这些开关属于更高层的请求编排逻辑，不应继续透传给底层 SDK。
    normalized_extra_params.pop("context_reserve_ratio", None)
    normalized_extra_params.pop("context_reserve_tokens", None)
    normalized_extra_params.pop("force_sync_http", None)

    # 提取 HTTP 传输层特殊键：headers / query / body
    # 它们与一般请求参数不同，分别用于注入 HTTP 请求头、URL 查询参数和请求体字段，
    # 取出后不会继续留在 extra_params 中，避免被 provider 客户端重复处理。
    extra_headers = _coerce_headers(normalized_extra_params.pop("headers", None))
    extra_query = _coerce_dict(normalized_extra_params.pop("query", None))
    extra_body = _coerce_dict(normalized_extra_params.pop("body", None))

    timeout_float = _positive_timeout(timeout, label="model timeout") if timeout is not None else None
    return (
        api_key,
        base_url,
        timeout_float,
        trust_env,
        force_ipv4,
        normalized_extra_params,
        extra_headers,
        extra_query,
        extra_body,
    )


def _coerce_dict(value: Any) -> dict[str, object]:
    """将任意输入归一化为 ``dict[str, object]``，非 dict 一律视为空字典。"""
    if isinstance(value, Mapping):
        return {str(k): v for k, v in value.items()}
    return {}


def _coerce_headers(value: Any) -> dict[str, str]:
    """将 headers 配置归一化为 ``dict[str, str]``。

    HTTP 请求头值必须是字符串，因此对 bool/number 等做安全转换；
    非字典输入返回空字典，避免污染下游 SDK 调用。
    """
    if not isinstance(value, Mapping):
        return {}
    headers: dict[str, str] = {}
    for k, v in value.items():
        if isinstance(v, bool):
            headers[str(k)] = "true" if v else "false"
        elif v is None:
            continue
        else:
            headers[str(k)] = str(v)
    return headers


def log_provider_request_body(
    api_name: str,
    params: dict[str, Any],
    *,
    model_set: Mapping[str, Any] | None = None,
    payloads: list[Any] | None = None,
    request_name: str | None = None,
    token_counter: Any = None,
    summary_only: bool = False,
    request_only: bool = False,
) -> None:
    """把 provider 请求快照转发到统一观测链路，区分请求和结果观测权。"""
    capture_provider_request(
        api_name,
        params,
        model_set=model_set,
        payloads=payloads,
        request_name=request_name,
        token_counter=token_counter,
        summary_only=summary_only,
        request_only=request_only,
    )
