"""离线演示插件按供应商名称列举模型，不读真实配置或访问远端。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[5]))

from src.app.plugin_system.api import llm_api  # noqa: E402
from src.app.plugin_system.types import ProviderModelInfo  # noqa: E402
from src.core.config.model_config import APIProviderSection, ModelConfig  # noqa: E402


class OfflineLister:
    """为示例返回固定模型元数据，不创建网络资源。"""

    async def list_models(self, *, model_set: Any, timeout: float, first_page_only: bool = False) -> list[ProviderModelInfo]:
        """用固定条目代替实际供应商的模型清单。"""
        return [ProviderModelInfo("demo-model", display_name="离线演示模型")]


async def main() -> None:
    """在没有本地模型配置时，通过公开插件入口读取远端清单的替身。"""
    config = ModelConfig(api_providers=[APIProviderSection(
        name="offline-catalog", client_type="openai",
        base_url="https://catalog.invalid/v1", api_key="unused-offline-key",
    )], models=[])
    core_config = SimpleNamespace(advanced=SimpleNamespace(trust_env=False))
    with (
        patch.object(llm_api, "get_model_config", return_value=config),
        patch.object(llm_api, "get_core_config", return_value=core_config),
        patch("src.core.utils.llm_provider.get_model_lister", return_value=OfflineLister()),
    ):
        models = await llm_api.list_provider_models("offline-catalog", timeout=1.0)
    for model in models:
        print(f"{model.model_id}: {model.display_name}")


if __name__ == "__main__":
    asyncio.run(main())
