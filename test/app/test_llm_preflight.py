"""验证启动预检的并发顺序、失败隔离、定位信息和取消传播。"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from src.app.runtime import llm_preflight
from src.core.config.model_config import APIProviderSection, ModelConfig
from src.kernel.llm import lister as llm_provider
from src.kernel.llm.model_client.probe_contract import ProviderProbeResult


async def test_preflight_orders_concurrent_groups_by_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """第二个供应商先完成时仍按配置顺序展示组号且不泄露名称。

    Args:
        monkeypatch: 用事件同步的离线检查替代单供应商入口。
    """
    config = ModelConfig(api_providers=[
        APIProviderSection(name=name, api_key="offline-key")
        for name in ("first-secret-name", "second-secret-name")
    ], models=[])
    second_finished = asyncio.Event()

    async def check(
        model_config: ModelConfig, provider: APIProviderSection, *, timeout: float, trust_env: bool,
    ) -> list[ProviderProbeResult]:
        """按供应商返回不同结果，验证传参和按组定位。

        Args:
            model_config: 预检使用的内存配置。
            provider: 当前供应商配置。
            timeout: 每组预检预算秒数。
            trust_env: 是否沿用环境代理。
        """
        assert model_config is config and timeout == 2 and not trust_env
        if provider is config.api_providers[0]:
            await second_finished.wait()
            return [ProviderProbeResult("unverified", "组 1", group_index=1),
                    ProviderProbeResult("available", "组 2", 2, 1, group_index=2)]
        second_finished.set()
        return [ProviderProbeResult("unverified", "条目 3", entry_index=3)]

    monkeypatch.setattr(llm_provider, "preflight_provider", check)
    results = await asyncio.wait_for(
        llm_preflight.preflight_llm_providers(config, timeout=2, trust_env=False), timeout=2,
    )
    assert results == [
        ProviderProbeResult("unverified", "提供商 1: 组 1", group_index=1),
        ProviderProbeResult("available", "提供商 1: 组 2", 2, 1, group_index=2),
        ProviderProbeResult("unverified", "提供商 2: 条目 3", entry_index=3),
    ]
    assert "secret-name" not in repr(results)


async def test_provider_only_and_provider_failure_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    """首个供应商失败不影响后续无模型供应商使用默认输入。

    Args:
        monkeypatch: 替换探测器选择，保留真实的单供应商配置准备。
    """
    config = ModelConfig(api_providers=[
        APIProviderSection(name=name, client_type="gemini", api_key="offline-key")
        for name in ("bad", "good")
    ], models=[])
    probe = Mock(requires_model_entries=True, allows_anonymous_probe=False)
    probe.check = AsyncMock(return_value=[ProviderProbeResult("available", "仅检查默认配置")])
    monkeypatch.setattr(llm_provider, "get_provider_probe", Mock(side_effect=[ValueError("sentinel-secret"), probe]))

    results = await llm_preflight.preflight_llm_providers(config, timeout=2, trust_env=False)

    assert [result.status for result in results] == ["unverified", "available"]
    assert "sentinel-secret" not in repr(results)
    probe.check.assert_awaited_once()
    assert probe.check.await_args.kwargs["provider_only"] is True
    assert probe.check.await_args.args[0][0]["extra_params"]["trust_env"] is False


async def test_batch_propagates_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    """批量调度不将取消转换为普通的未验证结果。

    Args:
        monkeypatch: 在单供应商入口模拟取消。
    """
    config = ModelConfig(api_providers=[APIProviderSection(api_key="offline-key")], models=[])
    monkeypatch.setattr(llm_provider, "preflight_provider", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await llm_preflight.preflight_llm_providers(config, timeout=2, trust_env=False)
