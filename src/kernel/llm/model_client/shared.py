"""LLM Provider 客户端共享辅助逻辑。

这个模块承载 OpenAI 与 Anthropic 适配层都会复用的无关 provider 的逻辑，
用于统一传输参数归一化、schema 清洗以及请求观测能力，避免各个客户端随时间
逐渐出现行为漂移。
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

import httpx
from src.kernel.llm.payload.tooling import LLMUsable
from src.kernel.network import build_httpx_transport

from ..observation import capture_provider_request


def build_httpx_timeout(timeout: float | None) -> Any:
    """兼容旧导入路径，转发到 kernel.network 的统一实现。"""
    from src.kernel.network import build_httpx_timeout as _build_httpx_timeout

    return _build_httpx_timeout(timeout)


async def fetch_models_via_http(
    base_url: str,
    api_key: str,
    timeout: float,
    trust_env: bool,
    force_ipv4: bool,
    headers: Mapping[str, str] | None = None,
    *,
    query: Mapping[str, object] | None = None,
) -> tuple[int, Any]:
    """用独占 HTTP 客户端请求 ``/models`` 并返回状态码与 JSON 数据。

    Args:
        base_url: 供应商服务根地址，不包含 ``/models`` 后缀。
        api_key: 可选 Bearer 凭据；空值时不添加认证头。
        timeout: 本次请求的秒级超时。
        trust_env: 是否信任环境代理变量。
        force_ipv4: 是否使用共享的 IPv4 传输策略。
        headers: 额外请求头，调用方可用于兼容网关标记。
        query: 可选查询参数，例如 Anthropic 的 ``after_id`` 游标。

    Returns:
        ``(HTTP 状态码, JSON 解析结果)``；非 JSON 响应的 body 返回 ``None``。

    Raises:
        ValueError: base_url 为空、timeout 非正数或非有限数。
        httpx.HTTPError: HTTP 客户端无法完成请求。
    """
    import math

    if not base_url:
        raise ValueError("model.base_url cannot be empty")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("model timeout must be a positive finite number")

    request_headers: dict[str, str] = {}
    if api_key:
        request_headers["Authorization"] = f"Bearer {api_key}"
    if headers:
        request_headers.update({str(key): str(value) for key, value in headers.items()})

    url = base_url.rstrip("/") + "/models"
    client_kwargs: dict[str, Any] = {
        "timeout": build_httpx_timeout(timeout),
        "trust_env": trust_env,
        "follow_redirects": False,
    }
    transport = build_httpx_transport(force_ipv4=force_ipv4)
    if transport is not None:
        client_kwargs["transport"] = transport
    async with httpx.AsyncClient(**client_kwargs) as client:
        response = await client.get(url, headers=request_headers, params=dict(query or {}))
        status = response.status_code
        try:
            payload = response.json()
        except ValueError:
            payload = None
        return status, payload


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


def extract_model_transport_params(
    model_set: Mapping[str, object],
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
    if not api_key:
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

    timeout_float = float(timeout) if isinstance(timeout, (int, float)) else None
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
