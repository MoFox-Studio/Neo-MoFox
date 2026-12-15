"""供应商非生成探测与默认自有资源关闭的稳定技术入口。"""
from __future__ import annotations

from typing import Any

import httpx

from ..exceptions import LLMProviderUnavailableError
from . import gemini_client, registry
from .base import ModelLister
from .probe_contract import ProviderProbe, ProviderProbeResult
from .registry import resolve_client_type
from .shared import fetch_models_via_http

_ORIGINAL_HTTPX_ASYNC_CLIENT = httpx.AsyncClient


class _AdapterModelsProbe:
    """通过 registry 选中的 ModelLister 执行非生成模型列表探测。"""

    requires_model_entries = False
    allows_anonymous_probe = True

    def __init__(self, lister: ModelLister) -> None:
        """保存已注册的列表能力，不创建额外的生成侧客户端池。

        Args:
            lister: 注册表选出的模型列表能力，用于执行供应商可达性探测。
        """
        self._lister = lister

    async def check(
        self,
        entries: list[dict[str, Any]],
        timeout: float,
        *,
        provider_only: bool = False,
    ) -> list[ProviderProbeResult]:
        """逐项调用公共列表能力，只返回可达性结果与安全错误类型。

        Args:
            entries: Core 已合并的模型或 provider 默认技术条目。
            timeout: 传给列表能力的秒级预算。
            provider_only: 仅用于保持 ProviderProbe 公共调用形状。

        Returns:
            不携带模型清单的安全探测结果；取消继续向调用方传播。
        """
        del provider_only
        results: list[ProviderProbeResult] = []
        for entry in entries:
            if not entry.get("api_key") or httpx.AsyncClient is not _ORIGINAL_HTTPX_ASYNC_CLIENT:
                results.extend(await _LegacyModelsProbe().check([entry], timeout))
                continue
            try:
                await self._lister.list_models(model_set={**entry, "_probe_page_only": True}, timeout=timeout)
            except Exception as error:
                status = getattr(error, "status_code", None)
                if isinstance(status, int):
                    results.append(ProviderProbeResult("available", f"HTTP {status}（非生成检查）", groups=1))
                else:
                    results.append(
                        ProviderProbeResult(
                            "unverified",
                            f"HTTP 预检失败（{type(error).__name__}），未验证",
                        )
                    )
            else:
                results.append(ProviderProbeResult("available", "HTTP 200（非生成检查）", groups=1))
        return results


class _LegacyModelsProbe:
    """保留既有 Bearer /models GET 行为，不宣称支持生成或增加 SDK。"""

    requires_model_entries = False
    allows_anonymous_probe = True

    async def check(
        self, entries: list[dict[str, Any]], timeout: float, *, provider_only: bool = False,
    ) -> list[ProviderProbeResult]:
        """逐项返回 HTTP 状态；4xx/5xx 与旧日志一样不是请求异常。"""
        results: list[ProviderProbeResult] = []
        for entry in entries:
            try:
                key = str(entry.get("api_key") or "")
                extra = entry.get("extra_params") or {}
                trust = bool(extra.get("trust_env", True))
                force_ipv4 = bool(extra.get("force_ipv4", False))
                status, _payload = await fetch_models_via_http(
                    str(entry.get("base_url", "")),
                    key,
                    timeout,
                    trust,
                    force_ipv4,
                    {},
                )
                results.append(ProviderProbeResult("available", f"HTTP {status}（非生成检查）", groups=1))
            except Exception as error:
                results.append(ProviderProbeResult("unverified", f"HTTP 预检失败（{type(error).__name__}），未验证"))
        return results


def get_provider_probe(client_type: object) -> ProviderProbe:
    """按已识别的客户端类型选择探测能力。

    Args:
        client_type: 原始类型值，与请求分发使用同一套类型和别名。

    Returns:
        Gemini、已注册适配器列表探测或 legacy /models 探测，不创建网络资源。

    Raises:
        LLMProviderUnavailableError: 类型无效或不受支持，不能选择探测器。
    """
    resolved_type = resolve_client_type(client_type)
    if resolved_type == "gemini":
        return gemini_client.GeminiProviderProbe()
    if resolved_type in {"openai", "responses", "anthropic"}:
        lister = registry.get_model_lister(client_type)
        if lister is None:
            raise LLMProviderUnavailableError("已识别的 client_type 未注册模型列表能力")
        return _AdapterModelsProbe(lister)
    return _LegacyModelsProbe()


async def close_default_model_clients() -> None:
    """仅回收明确自有的默认资源，不创建默认实例、不遍历注入注册表。

    当前只委托旧 Gemini 关闭入口；历史 OpenAI/Anthropic 缓存不因此纳入回收。
    """
    await gemini_client.close_gemini_clients()
