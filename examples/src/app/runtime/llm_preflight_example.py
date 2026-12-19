"""离线演示启动预检按供应商配置顺序汇总结果，不读取真实配置或访问网络。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from src.app.runtime.llm_preflight import preflight_llm_providers  # noqa: E402
from src.core.config.model_config import APIProviderSection, ModelConfig  # noqa: E402
from src.kernel.llm.model_client.probe_contract import ProviderProbeResult  # noqa: E402


async def main() -> None:
    """用内存中的单供应商结果演示失败隔离和安全序号。"""
    config = ModelConfig(api_providers=[
        APIProviderSection(name=name, client_type="openai", api_key="unused-offline-key")
        for name in ("first", "second")
    ], models=[])
    with patch("src.core.utils.llm_provider.preflight_provider", side_effect=[
        [ProviderProbeResult("unverified", "HTTP 预检失败（HTTP 403），未验证")],
        [ProviderProbeResult("available", "HTTP 204（非生成检查）", groups=1)],
    ]):
        results = await preflight_llm_providers(config, timeout=1.0, trust_env=False)
    for result in results:
        print(result.status, result.detail)


if __name__ == "__main__":
    asyncio.run(main())
