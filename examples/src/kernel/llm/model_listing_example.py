"""离线演示模型列表可选能力与 registry 入口，不读取配置或访问供应商。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, AsyncIterator

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from src.kernel.llm import LLMPayload, LLMUsable, ReasoningText  # noqa: E402
from src.kernel.llm.model_client import (  # noqa: E402
    ModelClientRegistry,
    ProviderModelInfo,
    StreamEvent,
)
from src.kernel.llm.model_client.provider_probe import get_provider_probe  # noqa: E402
from src.kernel.llm.types import ModelEntry  # noqa: E402


class OfflineModelClient:
    """提供内存中的聊天与模型列表替身，不创建 SDK 或 HTTP 资源。"""

    async def create(
        self,
        *,
        model_name: str,
        payloads: list[LLMPayload],
        tools: list[LLMUsable],
        request_name: str,
        model_set: Any,
        stream: bool,
    ) -> tuple[
        str | None,
        list[dict[str, Any]] | None,
        AsyncIterator[StreamEvent] | None,
        str | list[ReasoningText] | None,
        dict[str, Any] | None,
    ]:
        """满足聊天客户端协议，但不发起模型请求。"""
        return None, None, None, None, None

    async def list_models(
        self, *, model_set: Any, timeout: float, first_page_only: bool = False,
    ) -> list[ProviderModelInfo]:
        """返回固定离线条目，不访问 model_set、网关或外部服务。"""
        if first_page_only:
            return []
        return [
            ProviderModelInfo(
                model_id="offline-demo",
                display_name="离线替身模型",
                owned_by="example",
                created_at=0,
            )
        ]


async def main() -> None:
    """通过注入的替身客户端展示 registry 模型列表调用。"""
    model: ModelEntry = {
        "api_provider": "OfflineExample",
        "base_url": "https://offline.invalid/v1",
        "model_identifier": "offline-demo",
        "api_key": "not-used",
        "client_type": "openai",
        "max_retry": 0,
        "timeout": 1.0,
        "retry_interval": 0.0,
        "price_in": 0.0,
        "cache_hit_price_in": 0.0,
        "price_out": 0.0,
        "temperature": 0.0,
        "max_tokens": 1,
        "max_context": 1,
        "tool_call_compat": False,
        "force_stream_mode": False,
        "extra_params": {},
    }
    registry = ModelClientRegistry(openai=OfflineModelClient())
    probe = get_provider_probe("openai", registry=registry)
    result, = await probe.check([dict(model)], timeout=0.5)
    print(result.status, result.detail)
    models = await registry.list_models_for_model(model, timeout=0.5)
    for item in models:
        print(
            f"{item.model_id}: {item.display_name}; "
            f"owner={item.owned_by}; created_at={item.created_at}"
        )


if __name__ == "__main__":
    asyncio.run(main())
