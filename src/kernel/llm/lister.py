"""供应商默认传输配置的模型清单查询与非生成预检入口。

本模块只接收调用方提供的结构化配置对象，不导入 Core/App 的配置实现；
适配器选择与传输探测由 ``model_client`` 提供，失败隔离和密钥轮询语义由本入口保持。
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Protocol, cast

from .exceptions import LLMProviderUnavailableError
from .model_client.base import ProviderModelInfo
from .model_client.provider_probe import ProviderProbeResult, get_provider_probe
from .model_client.registry import get_model_lister
from .types import ModelSet


class ProviderTransportConfig(Protocol):
    """为模型清单提供默认传输配置的供应商协议。"""

    @property
    def client_type(self) -> object:
        """返回用于选择清单或预检适配器的客户端类型。"""
        ...

    def get_api_key(self) -> str:
        """取得本次查询使用的密钥快照。

        Returns:
            供应商配置提供的 API 密钥。
        """
        ...

    def build_transport_entry(
        self, *, key: str, extra_params: dict[str, Any],
    ) -> dict[str, Any]:
        """构造一次查询使用的默认传输条目。

        Args:
            key: 本次查询使用的密钥快照。
            extra_params: 调用方选定的传输参数。

        Returns:
            不含生成参数与模型标识的传输配置。
        """
        ...


class PreflightProviderConfig(ProviderTransportConfig, Protocol):
    """预检所需的供应商配置协议。"""

    name: str


class ProviderModelConfig(Protocol):
    """预检入口使用的模型配置协议。"""

    models: list[Any]

    def get_model_set_by_name(
        self, model_name: str, *, temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ModelSet | list[dict[str, Any]]:
        """按模型名称合并并返回有效模型条目。

        Args:
            model_name: 模型配置名称。
            temperature: 可选的生成温度覆盖。
            max_tokens: 可选的最大输出长度覆盖。

        Returns:
            可直接交给内核的模型条目列表。
        """
        ...


def _build_provider_entry(
    provider: ProviderTransportConfig, *, key: str, trust_env: bool,
) -> dict[str, Any]:
    """沿用调用方已经选定的密钥，构造一次默认传输条目。"""
    return provider.build_transport_entry(key=key, extra_params={"trust_env": trust_env})


async def list_provider_models(
    provider: ProviderTransportConfig,
    *,
    timeout: float = 10.0,
    trust_env: bool,
) -> list[ProviderModelInfo]:
    """使用供应商默认传输配置查询完整模型清单。

    在读取凭据前拒绝不支持清单的客户端；不依赖已有模型条目，
    也不沿用启动测活的匿名回退或 HTTP 可达性语义。

    Args:
        provider: 提供客户端类型、密钥与默认传输条目的供应商配置。
        timeout: 全部页面共用的秒级预算，且不超过供应商配置的超时。
        trust_env: 查询时是否使用环境中的代理等 HTTP 设置。

    Returns:
        适配器规范化后的模型条目列表。

    Raises:
        LLMProviderUnavailableError: 供应商协议不支持模型列表能力或类型无效。
        ValueError: 参数或凭据配置无效。
        TimeoutError: 整次查询的预算耗尽；不返回部分清单。
    """
    lister = get_model_lister(provider.client_type)
    if lister is None:
        raise LLMProviderUnavailableError("当前供应商不支持模型列表能力")
    entry = _build_provider_entry(
        provider, key=provider.get_api_key(), trust_env=trust_env,
    )
    return await lister.list_models(model_set=entry, timeout=timeout)


async def preflight_provider(
    model_config: ProviderModelConfig,
    provider: PreflightProviderConfig,
    *,
    timeout: float,
    trust_env: bool,
    models: list[Any] | None = None,
) -> list[ProviderProbeResult]:
    """准备一个提供商的技术输入，普通配置失败逐项隔离，取消继续传播。

    Args:
        model_config: 已加载的配置对象，复用其生成链路的有效配置合并入口。
        provider: 要检查的供应商；默认条目取一次密钥，模型条目沿用各自合并时的密钥。
        timeout: 每个技术探测分组的秒级预算，由能力负责技术校验。
        trust_env: 无模型时 provider 默认输入使用的全局代理策略。
        models: 可选配置条目；默认使用配置对象中的所有模型。

    Returns:
        不包含凭据或配置原文的检查结果。确无模型时标为 provider-only；
        模型全部合并失败时仍传空条目，不伪造默认配置可用。
    """
    results: list[ProviderProbeResult] = []
    try:
        probe = get_provider_probe(provider.client_type)
        entries: list[dict[str, Any]] = []
        selected: list[Any] = []
        if probe.requires_model_entries:
            for model in model_config.models if models is None else models:
                name = model.get("api_provider") if isinstance(model, dict) else model.api_provider
                if name == provider.name:
                    selected.append(model)
            for index, model in enumerate(selected, 1):
                try:
                    if isinstance(model, dict):
                        entries.append(model)
                    else:
                        # ModelEntry 是 TypedDict；此处只迭代原条目，不复制或改写配置。
                        entries.extend(cast(
                            "Iterable[dict[str, Any]]", model_config.get_model_set_by_name(model.name),
                        ))
                except Exception as error:
                    results.append(ProviderProbeResult(
                        "unverified",
                        f"配置项 {index} 合并失败 ({type(error).__name__})，该项未验证",
                    ))
        provider_only = not selected
        if not probe.requires_model_entries or provider_only:
            try:
                key = provider.get_api_key()
            except Exception:
                if not probe.allows_anonymous_probe:
                    raise
                # 仅能力明确允许公共 HTTP 匿名探测时，密钥读取失败后才继续请求。
                key = ""
            entries.append(_build_provider_entry(provider, key=key, trust_env=trust_env))
        results.extend(await probe.check(entries, timeout, provider_only=provider_only))
    except Exception as error:
        results.append(ProviderProbeResult(
            "unverified", f"提供商预检失败 ({type(error).__name__})，未验证",
        ))
    return results
