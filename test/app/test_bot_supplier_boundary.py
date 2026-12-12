"""验证 Bot 只安排通用 LLM 预检，不依赖 SDK 或供应商配置结构。"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.app.runtime.bot import Bot


@pytest.mark.parametrize(("configured", "expected"), [(3.0, 3.0), (-1.0, -1.0)])
async def test_bot_preflight_consumes_batch_results_only(
    monkeypatch: pytest.MonkeyPatch, configured: float, expected: float,
) -> None:
    """验证启动预检只消费批量结果，非零超时原样交给探测能力校验。

    Args:
        monkeypatch: 将配置读取和批量入口替换为内存实现。
        configured: Bot 中配置的预检超时秒数。
        expected: 传给批量入口的秒级预算。
    """
    from src.app.runtime import llm_preflight
    from src.kernel.llm.model_client.provider_probe import ProviderProbeResult

    config = object()
    monkeypatch.setattr("src.core.config.get_model_config", lambda: config)
    preflight = AsyncMock(return_value=[
        ProviderProbeResult("available", "本地能力可用", 1, 1),
        ProviderProbeResult("unverified", "本地能力未验证", 0, 1),
        ProviderProbeResult("unsupported", "此能力不提供启动探测"),
    ])
    monkeypatch.setattr(llm_preflight, "preflight_llm_providers", preflight)
    bot = Bot()
    bot.config = SimpleNamespace(bot=SimpleNamespace(llm_preflight_check=True,
        llm_preflight_timeout=configured), advanced=SimpleNamespace(trust_env=False))
    bot.logger = MagicMock()
    bot.ui = MagicMock()
    await bot._preflight_llm_providers()
    preflight.assert_awaited_once_with(config, timeout=expected, trust_env=False)
    assert "本地能力可用" in str(bot.logger.info.mock_calls)
    assert "本地能力未验证" in str(bot.logger.warning.mock_calls)
    bot.ui.update_phase_status.assert_called_with("LLM 预检", "已完成")


async def test_zero_timeout_uses_config_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """零值沿用配置层的默认预算，启动编排不另设默认秒数。

    Args:
        monkeypatch: 替换模型配置和批量预检，不执行联网检查。
    """
    from src.app.runtime import llm_preflight
    from src.core.config.core_config import CoreConfig, DEFAULT_LLM_PREFLIGHT_TIMEOUT

    model_config = object()
    monkeypatch.setattr("src.core.config.get_model_config", lambda: model_config)
    preflight = AsyncMock(return_value=[])
    monkeypatch.setattr(llm_preflight, "preflight_llm_providers", preflight)
    config = CoreConfig()
    assert config.bot.llm_preflight_timeout == DEFAULT_LLM_PREFLIGHT_TIMEOUT == 5.0
    config.bot.llm_preflight_timeout = 0.0
    await llm_preflight.run_llm_preflight(config, ui=MagicMock(), logger=MagicMock())
    preflight.assert_awaited_once_with(
        model_config, timeout=DEFAULT_LLM_PREFLIGHT_TIMEOUT, trust_env=config.advanced.trust_env,
    )


async def test_bot_disabled_preflight_never_reads_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭启动预检时不读取配置或实例化任何技术能力。"""
    lookup = MagicMock(side_effect=AssertionError("预检已关闭"))
    monkeypatch.setattr("src.core.config.get_model_config", lookup)
    bot = Bot()
    bot.config = SimpleNamespace(bot=SimpleNamespace(llm_preflight_check=False))
    bot.ui = MagicMock()
    await bot._preflight_llm_providers()
    lookup.assert_not_called()
    bot.ui.update_phase_status.assert_called_once_with("LLM 预检", "已跳过")


async def test_bot_empty_preflight_reports_no_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有提供商时保留无配置提示，不显示已覆盖或成功。"""
    from src.app.runtime import llm_preflight

    monkeypatch.setattr("src.core.config.get_model_config", lambda: object())
    monkeypatch.setattr(llm_preflight, "preflight_llm_providers", AsyncMock(return_value=[]))
    bot = Bot()
    bot.config = SimpleNamespace(bot=SimpleNamespace(llm_preflight_check=True,
        llm_preflight_timeout=3), advanced=SimpleNamespace(trust_env=False))
    bot.ui = MagicMock()
    bot.logger = MagicMock()
    await bot._preflight_llm_providers()
    bot.ui.update_phase_status.assert_called_with("LLM 预检", "无配置")
    assert "未配置" in str(bot.logger.warning.mock_calls)
    bot.logger.info.assert_not_called()
