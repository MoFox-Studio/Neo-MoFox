"""供应商非生成探测与默认自有资源关闭的稳定技术入口。"""
from __future__ import annotations

from typing import Any, Protocol

from . import anthropic_client, gemini_client, openai_client, shared
from .probe_contract import (
    ProviderProbe,
    ProviderProbeResult,
    probe_failure,
    probe_http_status,
)
from .registry import resolve_client_type


class _ModelStatusProbe(Protocol):
    """按关键字参数执行单次非生成探测并返回真实 HTTP 状态码。"""

    async def __call__(self, *, model_set: Any, timeout: float) -> int:
        """发送一次不解析正文的探测请求并返回状态码。"""
        ...


class _ModelsProbe:
    """按条目检查模型端点，未提供专用探活或允许匿名时使用公共 HTTP 探测。"""

    requires_model_entries = False

    def __init__(
        self, probe_http: _ModelStatusProbe | None, *, anonymous: bool = True,
    ) -> None:
        """保存协议专用的状态检查回调及匿名访问策略。"""
        self._probe_http = probe_http
        self.allows_anonymous_probe = anonymous

    async def _check_entry(self, entry: dict[str, Any], timeout: float) -> ProviderProbeResult:
        """只获取 HTTP 状态，等待自有资源关闭后再判定成功。"""
        if self._probe_http is None or (self.allows_anonymous_probe and not entry.get("api_key")):
            status = await shared.probe_models_http(entry, timeout)
        else:
            status = await self._probe_http(model_set=entry, timeout=timeout)
        return probe_http_status(status)

    async def check(
        self, entries: list[dict[str, Any]], timeout: float, *, provider_only: bool = False,
    ) -> list[ProviderProbeResult]:
        """逐项隔离普通错误，控制异常由调用方处理。"""
        del provider_only
        results: list[ProviderProbeResult] = []
        for entry in entries:
            try:
                results.append(await self._check_entry(entry, timeout))
            except Exception as error:
                results.append(probe_failure(error))
        return results


def get_provider_probe(client_type: object) -> ProviderProbe:
    """仅共用客户端类型归一化，按协议独立选择非生成探测实现。"""
    kind = resolve_client_type(client_type)
    if kind in {"openai", "responses"}:
        return _ModelsProbe(openai_client.OpenAIModelLister().probe_models)
    if kind == "anthropic":
        return _ModelsProbe(anthropic_client.AnthropicModelLister().probe_models)
    if kind == "gemini":
        return gemini_client.GeminiProviderProbe()
    # 类型解析已排除未知协议，剩下的 Bedrock 使用公共 HTTP 探测。
    return _ModelsProbe(None)


async def close_default_model_clients() -> None:
    """仅回收明确自有的默认资源，不创建默认实例、不遍历注入注册表。

    当前只委托 ``close_gemini_clients()``；既有 OpenAI/Anthropic 客户端缓存不因此纳入回收。
    """
    await gemini_client.close_gemini_clients()
