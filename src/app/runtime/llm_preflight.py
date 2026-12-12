"""编排 LLM 启动预检，按配置顺序展示非生成探测结果。"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.core.config import CoreConfig, ModelConfig
    from src.kernel.llm.model_client.probe_contract import ProviderProbeResult
    from src.kernel.logger import Logger

    from .console_ui import ConsoleUIManager


async def preflight_llm_providers(
    model_config: ModelConfig, *, timeout: float, trust_env: bool,
) -> list[ProviderProbeResult]:
    """并发检查已配置的供应商，单项普通失败由 Core 隔离。

    Args:
        model_config: 已加载的模型配置，供应商顺序用于定位结果。
        timeout: 每个探测分组的秒级上限，不是整批截止时间。
        trust_env: 仅使用供应商默认配置时是否沿用环境代理。

    Returns:
        按配置顺序展开的安全结果；没有供应商时返回空列表。取消继续传播。
    """
    from src.core.managers.llm_provider import preflight_provider

    groups = await asyncio.gather(*(
        preflight_provider(model_config, provider, timeout=timeout, trust_env=trust_env)
        for provider in model_config.api_providers
    ))
    return [
        replace(result, detail=f"提供商 {provider_index}: {result.detail}")
        for provider_index, group in enumerate(groups, 1)
        for result in group
    ]


async def run_llm_preflight(
    config: CoreConfig, *, ui: ConsoleUIManager, logger: Logger | None,
) -> None:
    """按启动开关运行预检，只记录安全诊断和覆盖计数。

    Args:
        config: 提供预检开关、每组超时和代理策略的核心配置。
        ui: 显示预检阶段状态的控制台界面。
        logger: 启用预检时已就绪的日志记录器，跳过预检时不使用。
    """
    if not config.bot.llm_preflight_check:
        ui.update_phase_status("LLM 预检", "已跳过")
        return

    assert logger is not None
    from src.core.config import get_model_config
    from src.core.config.core_config import DEFAULT_LLM_PREFLIGHT_TIMEOUT

    ui.update_phase_status("LLM 预检", "进行中...")
    results = await preflight_llm_providers(
        get_model_config(),
        timeout=float(config.bot.llm_preflight_timeout or DEFAULT_LLM_PREFLIGHT_TIMEOUT),
        trust_env=config.advanced.trust_env,
    )
    if not results:
        logger.warning("LLM 预检: 未配置任何 API 提供商")
        ui.update_phase_status("LLM 预检", "无配置")
        return
    for result in results:
        if result.status == "unverified":
            logger.warning(f"LLM 预检: {result.detail}")
        else:
            logger.info(f"LLM 预检: {result.detail}")
    logger.info(
        f"LLM 预检: 有效配置覆盖 {sum(result.covered_models for result in results)} 项、"
        f"{sum(result.groups for result in results)} 组；不验证生成能力"
    )
    ui.update_phase_status("LLM 预检", "已完成")
