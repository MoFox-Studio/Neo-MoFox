"""离线演示领域预检的可替换探测入口，不读取真实配置或访问供应商。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

# 与相邻内核示例一致，支持从仓库根目录直接运行此文件。
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.core.config.model_config import APIProviderSection, ModelConfig  # noqa: E402
from src.core.managers.llm_provider import preflight_provider  # noqa: E402
from src.kernel.llm import LLMProviderUnavailableError  # noqa: E402
from src.kernel.llm.model_client.provider_probe import (  # noqa: E402
    ProviderProbeResult,
    close_default_model_clients,
    get_provider_probe,
)


class OfflineProbe:
    """替换测活探测器，避免示例构造 SDK、连接池或网络资源。"""

    requires_model_entries = False
    allows_anonymous_probe = False

    async def check(
        self, entries: list[dict[str, Any]], timeout: float, *, provider_only: bool = False,
    ) -> list[ProviderProbeResult]:
        """接收技术输入与预算，返回固定非生成结果，无资源关闭责任。"""
        return [ProviderProbeResult("unverified", "离线示例：未执行真实服务探测")]


def offline_probe(client_type: object) -> OfflineProbe:
    """用同一稳定协议替换技术能力，不让领域调用方了解 SDK 或池。"""
    return OfflineProbe()


async def main() -> None:
    """以内存配置演示调用与默认资源关闭，不读取真实密钥。"""
    config = ModelConfig(api_providers=[APIProviderSection(
        name="offline", api_key="unused-offline-key", client_type="gemini",
    )], models=[])
    # 仅替换探测器选择，单供应商配置仍由 Core 准备。
    with patch("src.core.managers.llm_provider.get_provider_probe", offline_probe):
        results = await preflight_provider(config, config.get_provider("offline"), timeout=1, trust_env=False)
    for result in results:
        print(result.status, result.detail)
    # 未知类型在选择探测器时即被拒绝，不会访问供应商。
    try:
        get_provider_probe("unknown_provider")
    except LLMProviderUnavailableError as error:
        print(error)
    # 此入口不创建默认实例，也不会回收外部注入客户端；本例没有活动默认资源。
    await close_default_model_clients()


if __name__ == "__main__":
    asyncio.run(main())
