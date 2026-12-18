"""供应商非生成探测与默认自有资源关闭的稳定技术入口。"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from ..exceptions import LLMProviderUnavailableError
from . import gemini_client, registry, shared
from .base import ModelLister
from .probe_contract import ProviderProbe, ProviderProbeResult, probe_failure
from .registry import ModelClientRegistry, _CLIENT_SPECS, resolve_client_type


class _ModelsProbe:
    """按条目检查模型端点；有密钥时优先采用已选的列表能力。"""

    requires_model_entries = False

    def __init__(
        self, lister: ModelLister | None, *, anonymous: bool = True,
        probe_http: Callable[..., Awaitable[int]] | None = None,
    ) -> None:
        """保存可选能力及该协议是否允许匿名探测。"""
        self._lister = lister
        self._probe_http = probe_http
        self.allows_anonymous_probe = anonymous

    async def _check_entry(self, entry: dict[str, Any], timeout: float) -> ProviderProbeResult:
        """内置适配器报告真实状态；注入的列表协议只承诺成功或抛错。"""
        if self._lister is None or (self.allows_anonymous_probe and not entry.get("api_key")):
            status = await shared.probe_models_http(entry, timeout)
        elif self._probe_http is not None:
            status = await self._probe_http(model_set=entry, timeout=timeout)
        else:
            await self._lister.list_models(model_set=entry, timeout=timeout, first_page_only=True)
            return ProviderProbeResult("available", "模型列表首页检查成功（非生成检查）", groups=1)
        if not 200 <= status < 300:
            return ProviderProbeResult("unverified", f"HTTP {status}（非生成检查），未验证")
        return ProviderProbeResult("available", f"HTTP {status}（非生成检查）", groups=1)

    async def check(
        self, entries: list[dict[str, Any]], timeout: float, *, provider_only: bool = False,
    ) -> list[ProviderProbeResult]:
        """逐项隔离普通错误，控制异常由调用方处理。"""
        results: list[ProviderProbeResult] = []
        for entry in entries:
            try:
                results.append(await self._check_entry(entry, timeout))
            except Exception as error:
                results.append(probe_failure(error))
        return results


def _select_probe(client_type: object, clients: ModelClientRegistry | None) -> ProviderProbe:
    """按统一能力表分发，显式注入的清单优先于内置分组策略。"""
    spec = _CLIENT_SPECS[resolve_client_type(client_type)]
    if spec.probe == "http":
        return _ModelsProbe(None)
    source = registry if clients is None else clients
    lister = source.get_model_lister(client_type)
    if lister is None:
        raise LLMProviderUnavailableError("已识别的 client_type 未注册模型列表能力")
    if type(lister) is spec.lister_factory:
        if spec.probe == "grouped":
            return gemini_client.GeminiProviderProbe()
        return _ModelsProbe(lister, probe_http=lister.probe_models)
    return _ModelsProbe(lister, anonymous=spec.probe != "grouped")


def get_provider_probe(client_type: object, *, registry: ModelClientRegistry | None = None) -> ProviderProbe:
    """选择非生成探测能力，允许调用方传入现有注册表，不创建聊天客户端。"""
    return _select_probe(client_type, registry)


async def close_default_model_clients() -> None:
    """仅回收明确自有的默认资源，不创建默认实例、不遍历注入注册表。

    当前只委托旧 Gemini 关闭入口；历史 OpenAI/Anthropic 缓存不因此纳入回收。
    """
    await gemini_client.close_gemini_clients()
