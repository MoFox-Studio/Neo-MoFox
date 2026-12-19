"""模型列表公共能力的离线契约测试，不读取真实配置或访问供应商网关。"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from src.kernel.llm.exceptions import LLMAPIError, LLMConfigurationError, LLMProviderUnavailableError
from src.kernel.llm.model_client import (
    AnthropicChatClient,
    GeminiChatClient,
    ModelClientRegistry,
    ModelLister,
    OpenAIChatClient,
    ProviderModelInfo,
)
from src.kernel.llm.model_client import anthropic_client, gemini_client, openai_client, provider_probe, shared


def _entry(client_type: str, **changes: Any) -> dict[str, Any]:
    """构造只含占位凭据与不可路由端点的离线模型配置。"""
    value: dict[str, Any] = {
        "api_provider": "offline-provider",
        "base_url": "https://offline.invalid/v1",
        "model_identifier": "offline-model",
        "api_key": "offline-key",
        "client_type": client_type,
        "timeout": 3.0,
        "extra_params": {"trust_env": False},
    }
    value.update(changes)
    return value


class _TrackingTransport(httpx.MockTransport):
    """记录 MockTransport 是否由独占临时 HTTP 客户端关闭。"""

    def __init__(self, handler: Any) -> None:
        """保存离线请求处理器并初始化关闭状态。"""
        super().__init__(handler)
        self.closed = False
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """记录请求后交给 MockTransport 生成响应。"""
        self.requests.append(request)
        return await super().handle_async_request(request)

    async def aclose(self) -> None:
        """记录关闭并执行父类资源清理。"""
        self.closed = True
        await super().aclose()


@pytest.mark.asyncio
async def test_provider_model_info_is_frozen_and_protocol_is_runtime_shape() -> None:
    """统一模型条目保持不可变，并可由异步替身实现独立列表协议。"""
    info = ProviderModelInfo("model-a", "Model A", "owner", 123)
    assert info.model_id == "model-a"
    assert info.display_name == "Model A"
    assert info.owned_by == "owner"
    assert info.created_at == 123

    class FakeLister:
        """返回固定模型的离线 ModelLister 替身。"""

        async def list_models(
            self, *, model_set: Any, timeout: float, first_page_only: bool = False,
        ) -> list[ProviderModelInfo]:
            """返回与输入无关的固定条目，证明协议只约束公开方法。"""
            assert model_set["api_key"] == "offline-key"
            assert timeout == 1.0
            return [info]

    lister: ModelLister = FakeLister()
    assert isinstance(lister, ModelLister)
    assert await lister.list_models(model_set=_entry("openai"), timeout=1.0) == [info]


@pytest.mark.asyncio
async def test_shared_http_model_fetch_returns_status_and_json_and_closes_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """共享 HTTP GET 保留状态码、解析 JSON、传递 Bearer 与游标并关闭传输。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """返回固定的分页响应并检查请求边界。"""
        assert request.method == "GET"
        assert str(request.url) == "https://offline.invalid/models?after_id=one"
        assert request.headers["Authorization"] == "Bearer offline-key"
        assert request.headers["x-offline"] == "yes"
        return httpx.Response(200, json={"data": [{"id": "one"}]})

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(shared, "build_httpx_transport", lambda *, force_ipv4: transport)
    status, body = await shared.fetch_models_via_http(
        "https://offline.invalid",
        "offline-key",
        1.0,
        False,
        False,
        {"x-offline": "yes"},
        query={"after_id": "one"},
    )
    assert status == 200
    assert body == {"data": [{"id": "one"}]}
    assert transport.closed


@pytest.mark.parametrize("client_type", ["openai", "anthropic"])
@pytest.mark.parametrize("budget_from_config", [False, True])
async def test_listing_timeout_covers_all_pages(
    monkeypatch: pytest.MonkeyPatch, client_type: str, budget_from_config: bool,
) -> None:
    """两页各自未超时，累计超预算时不返回部分清单，并关闭已创建的传输。"""
    loop = asyncio.get_running_loop()
    real_time = loop.time
    elapsed = 0.0
    transports: list[_TrackingTransport] = []
    requests: list[httpx.Request] = []
    request_timeouts: list[float | None] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        """每页推进六秒虚拟时间并记录真实请求使用的剩余超时。"""
        nonlocal elapsed
        requests.append(request)
        request_timeout = request.extensions.get("timeout", {}).get("read")
        request_timeouts.append(request_timeout)
        elapsed += 6.0
        ready = asyncio.Event()
        loop.call_soon(ready.set)
        await ready.wait()
        first_page = len(requests) == 1
        return httpx.Response(200, json={
            "object": "list", "data": [{"id": "first" if first_page else "second"}],
            "has_more": first_page, "last_id": "first",
        })

    def make_transport(*, force_ipv4: bool) -> _TrackingTransport:
        """为本次操作分配可核验关闭的离线传输。"""
        transport = _TrackingTransport(handler)
        transports.append(transport)
        return transport

    monkeypatch.setattr(loop, "time", lambda: real_time() + elapsed)
    transport_owner = openai_client if client_type == "openai" else anthropic_client
    monkeypatch.setattr(transport_owner, "build_httpx_transport", make_transport)
    config_timeout, call_timeout = (10.0, 30.0) if budget_from_config else (30.0, 10.0)
    with pytest.raises(TimeoutError):
        await ModelClientRegistry().list_models_for_model(
            _entry(client_type, timeout=config_timeout), timeout=call_timeout,
        )
    assert len(requests) == 2
    assert request_timeouts[0] is not None
    assert request_timeouts[1] is not None
    assert request_timeouts[1] < request_timeouts[0]
    assert all(transport.closed for transport in transports)


@pytest.mark.parametrize("client_type", ["openai", "responses", "anthropic"])
@pytest.mark.parametrize("status", [200, 201, 204])
async def test_adapter_probe_counts_http_responses_and_only_checks_first_page(
    monkeypatch: pytest.MonkeyPatch, client_type: str, status: int,
) -> None:
    """各个内置测活以一个 HTTP 响应计一组，不跟踪列表游标。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """返回带后续游标的首批响应，任何第二页请求都违反契约。"""
        assert not request.url.params
        return httpx.Response(status, json={
            "object": "list", "data": [{"id": "not-in-probe-result"}],
            "has_more": True, "last_id": "not-in-probe-result",
        })

    transport = _TrackingTransport(handler)
    transport_owner = anthropic_client if client_type == "anthropic" else openai_client
    monkeypatch.setattr(transport_owner, "build_httpx_transport", lambda *, force_ipv4: transport)
    result, = await provider_probe.get_provider_probe(client_type).check([_entry(client_type)], 1.0)
    assert (result.status, result.groups, result.covered_models) == ("available", 1, 0)
    assert result.detail == f"HTTP {status}（非生成检查）"
    assert len(transport.requests) == 1 and transport.closed


@pytest.mark.asyncio
async def test_openai_list_models_iterates_all_pages_and_closes_owned_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI SDK GET /models 完整遍历分页并映射统一字段，临时传输最终关闭。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """根据 SDK 游标返回两页模型。"""
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer offline-key"
        assert request.headers["x-offline"] == "yes"
        if request.url.params.get("after") is None:
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"id": "gpt-one", "owned_by": "org-a", "created": 11}],
                    "has_more": True,
                    "last_id": "gpt-one",
                },
            )
        assert request.url.params["after"] == "gpt-one"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"id": "gpt-two", "owned_by": "org-b", "created": 22}],
                "has_more": False,
                "last_id": "gpt-two",
            },
        )

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    result = await OpenAIChatClient().list_models(
        model_set=_entry(
            "openai",
            extra_params={"trust_env": False, "headers": {"x-offline": "yes"}},
        ),
        timeout=2.0,
    )
    assert result == [
        ProviderModelInfo("gpt-one", owned_by="org-a", created_at=11),
        ProviderModelInfo("gpt-two", owned_by="org-b", created_at=22),
    ]
    assert len(transport.requests) == 2
    assert transport.closed


@pytest.mark.asyncio
async def test_openai_list_models_empty_and_failure_are_distinct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI 空列表返回空数组，HTTP 失败则抛出 SDK 异常而非伪造空结果。"""
    empty_transport = _TrackingTransport(
        lambda request: httpx.Response(200, json={"object": "list", "data": [], "has_more": False})
    )
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: empty_transport)
    assert await OpenAIChatClient().list_models(model_set=_entry("openai"), timeout=1.0) == []
    assert empty_transport.closed

    failing_transport = _TrackingTransport(
        lambda request: httpx.Response(503, json={"error": {"message": "offline failure"}})
    )
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: failing_transport)
    with pytest.raises(Exception):
        await OpenAIChatClient().list_models(model_set=_entry("openai"), timeout=1.0)
    assert failing_transport.closed


@pytest.mark.asyncio
async def test_anthropic_list_models_uses_bearer_pagination_and_epoch_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anthropic 自建 HTTP 使用 Bearer、after_id 分页并转换 ISO 时间戳。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """返回两页 Anthropic 风格列表并校验认证。"""
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer offline-key"
        assert "x-api-key" not in request.headers
        if request.url.params.get("after_id") is None:
            return httpx.Response(
                200,
                json={
                    "data": [{
                        "id": "claude-one",
                        "display_name": "Claude One",
                        "created_at": "2024-01-01T00:00:00Z",
                    }],
                    "has_more": True,
                    "last_id": "claude-one",
                },
            )
        assert request.url.params["after_id"] == "claude-one"
        return httpx.Response(
            200,
            json={
                "data": [{"id": "claude-two", "display_name": "Claude Two", "created_at": 20}],
                "has_more": False,
            },
        )

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(anthropic_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    result = await AnthropicChatClient().list_models(
        model_set=_entry("anthropic", base_url="https://offline.invalid"),
        timeout=2.0,
    )
    assert result == [
        ProviderModelInfo(
            "claude-one",
            display_name="Claude One",
            created_at=int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp()),
        ),
        ProviderModelInfo("claude-two", display_name="Claude Two", created_at=20),
    ]
    assert len(transport.requests) == 2
    assert transport.closed


@pytest.mark.asyncio
async def test_anthropic_official_endpoint_uses_sdk_authentication_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """官方 Anthropic API 使用 x-api-key 与版本头，兼容网关继续使用 Bearer。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """验证官方端点认证契约并返回合法空列表。"""
        assert request.url.path == "/v1/models"
        assert request.headers["x-api-key"] == "offline-key"
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert "Authorization" not in request.headers
        return httpx.Response(200, json={"data": [], "has_more": False})

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(anthropic_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    result = await AnthropicChatClient().list_models(
        model_set=_entry("anthropic", base_url="https://api.anthropic.com/v1"),
        timeout=1.0,
    )
    assert result == []
    assert len(transport.requests) == 1 and transport.closed


@pytest.mark.asyncio
async def test_anthropic_list_models_does_not_turn_http_failure_into_empty_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anthropic 非成功状态是清单失败，不与合法空列表混淆。"""
    transport = _TrackingTransport(lambda request: httpx.Response(403, json={"error": "denied"}))
    monkeypatch.setattr(anthropic_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    with pytest.raises(LLMAPIError) as error:
        await AnthropicChatClient().list_models(
            model_set=_entry("anthropic", base_url="https://offline.invalid"),
            timeout=1.0,
        )
    assert error.value.status_code == 403
    assert transport.closed


@pytest.mark.asyncio
async def test_gemini_list_models_uses_large_sdk_pages_and_normalizes_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini 完整查询每页获取多项，同时继续追踪分页并规范模型名。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """返回两页 Gemini 原生模型响应并检查 SDK 认证。"""
        assert request.method == "GET"
        assert request.url.path == "/v1beta/models"
        assert request.url.params["pageSize"] == "100"
        assert request.headers["x-goog-api-key"] == "offline-key"
        if request.url.params.get("pageToken") is None:
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "models/gemini-one", "displayName": "Gemini One"},
                        {"name": "models/gemini-two", "displayName": "Gemini Two"},
                    ],
                    "nextPageToken": "next-token",
                },
            )
        assert request.url.params["pageToken"] == "next-token"
        return httpx.Response(200, json={"models": [{"name": "models/gemini-three"}]})

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    result = await GeminiChatClient().list_models(
        model_set=_entry("gemini", base_url="https://offline.invalid/v1beta"),
        timeout=2.0,
    )
    assert result == [
        ProviderModelInfo("gemini-one", display_name="Gemini One"),
        ProviderModelInfo("gemini-two", display_name="Gemini Two"),
        ProviderModelInfo("gemini-three"),
    ]
    assert len(transport.requests) == 2
    assert transport.closed


@pytest.mark.asyncio
async def test_gemini_lister_returns_only_one_small_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清单首页模式仍通过 SDK 返回第一个 pageSize=1 的 Gemini 页面。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """返回含下一页令牌的第一页，确保测活不会继续分页。"""
        assert request.url.params["pageSize"] == "1"
        return httpx.Response(
            200,
            json={
                "models": [{"name": "models/gemini-one"}],
                "nextPageToken": "not-requested",
            },
        )

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    result = await GeminiChatClient().list_models(
        model_set=_entry("gemini"), timeout=2.0, first_page_only=True,
    )
    assert result == [ProviderModelInfo("gemini-one")]
    assert len(transport.requests) == 1
    assert transport.closed


@pytest.mark.asyncio
async def test_gemini_list_models_empty_result_is_not_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gemini 合法空页返回空数组且独占传输正常关闭。"""
    transport = _TrackingTransport(lambda request: httpx.Response(200, json={"models": []}))
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    assert await GeminiChatClient().list_models(model_set=_entry("gemini"), timeout=1.0) == []
    assert transport.closed


@pytest.mark.asyncio
async def test_registry_dispatches_injected_lister_and_rejects_unsupported_type() -> None:
    """registry 优先使用注入的可选能力，不支持类型明确报错而不回退。"""
    class FakeLister:
        """记录 registry 传入的模型配置与超时。"""

        async def list_models(
            self, *, model_set: Any, timeout: float, first_page_only: bool = False,
        ) -> list[ProviderModelInfo]:
            """返回一个固定的注册表结果。"""
            assert model_set["model_identifier"] == "offline-model"
            assert timeout == 4.0
            return [ProviderModelInfo("registered")]

    registry = ModelClientRegistry(openai=FakeLister())
    assert await registry.list_models_for_model(_entry("openai"), timeout=4.0) == [
        ProviderModelInfo("registered")
    ]
    with pytest.raises(LLMProviderUnavailableError):
        await ModelClientRegistry(bedrock=FakeLister()).list_models_for_model(
            _entry("bedrock"), timeout=1.0
        )


@pytest.mark.asyncio
async def test_runtime_probe_reuses_registry_lister_without_exposing_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测活通过 registry 选列表能力，只返回可达性状态而不返回模型清单。"""
    calls: list[tuple[Any, float, bool]] = []

    class FakeLister:
        """提供离线列表能力供测活验证复用。"""

        async def list_models(
            self, *, model_set: Any, timeout: float, first_page_only: bool = False,
        ) -> list[ProviderModelInfo]:
            """记录调用并返回一个模型。"""
            calls.append((model_set, timeout, first_page_only))
            return [ProviderModelInfo("hidden-model")]

    monkeypatch.setattr(provider_probe.registry, "get_model_lister", lambda client_type: FakeLister())
    result = await provider_probe.get_provider_probe("openai").check([_entry("openai")], 1.0)
    assert result[0].status == "available"
    assert "hidden-model" not in result[0].detail
    assert calls and calls[0][1:] == (1.0, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [OpenAIChatClient(), AnthropicChatClient(), GeminiChatClient()])
async def test_list_models_rejects_invalid_inputs_without_network(client: Any) -> None:
    """三家适配器在输入和超时非法时立即失败，不创建网络请求。"""
    with pytest.raises(TypeError):
        await client.list_models(model_set=[], timeout=1.0)
    with pytest.raises(ValueError):
        await client.list_models(model_set=_entry("openai"), timeout=True)
    with pytest.raises(ValueError):
        await client.list_models(model_set=_entry("openai"), timeout=0.0)
    with pytest.raises((ValueError, LLMConfigurationError)):
        await client.list_models(model_set=_entry("openai", timeout=0.0), timeout=1.0)


@pytest.mark.asyncio
async def test_shared_http_rejects_invalid_transport_inputs_and_handles_non_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """共享 helper 拒绝空地址/非法超时，并将非 JSON 状态响应与空数据区分。"""
    with pytest.raises(ValueError):
        await shared.fetch_models_via_http("", "key", 1.0, False, False, {})
    with pytest.raises(ValueError):
        await shared.fetch_models_via_http("https://offline.invalid", "key", 0.0, False, False, {})

    transport = _TrackingTransport(lambda request: httpx.Response(204, text="not-json"))
    monkeypatch.setattr(shared, "build_httpx_transport", lambda *, force_ipv4: transport)
    status, payload = await shared.fetch_models_via_http(
        "https://offline.invalid", "", 1.0, False, False, {}
    )
    assert status == 204 and payload is None and transport.closed


@pytest.mark.asyncio
async def test_openai_list_models_rejects_repeated_cursor_and_closes_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI 收到重复游标时明确报 API 错误，与 Anthropic 契约一致。"""
    def handler(request: httpx.Request) -> httpx.Response:
        """返回相同游标的连续页。"""
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"id": "same-cursor"}],
                "has_more": True,
            },
        )

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    with pytest.raises(LLMAPIError, match="invalid pagination cursor"):
        await OpenAIChatClient().list_models(model_set=_entry("openai"), timeout=1.0)
    assert len(transport.requests) == 2 and transport.closed


@pytest.mark.asyncio
async def test_openai_list_models_rejects_null_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI 返回 null 数据时报告非法响应，而不触发无关迭代 TypeError。"""
    transport = _TrackingTransport(
        lambda request: httpx.Response(200, json={"object": "list", "data": None, "has_more": False})
    )
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    with pytest.raises(LLMAPIError, match="invalid response"):
        await OpenAIChatClient().list_models(model_set=_entry("openai"), timeout=1.0)
    assert transport.closed


@pytest.mark.asyncio
async def test_openai_list_models_stops_when_page_has_no_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI SDK 宣称有后页但未提供游标时安全停止。"""
    transport = _TrackingTransport(
        lambda request: httpx.Response(
            200,
            json={"object": "list", "data": [], "has_more": True},
        )
    )
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    with pytest.raises(LLMAPIError, match="invalid pagination cursor"):
        await OpenAIChatClient().list_models(model_set=_entry("openai"), timeout=1.0)
    assert len(transport.requests) == 1 and transport.closed


@pytest.mark.asyncio
async def test_openai_list_models_skips_items_without_model_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI 清单略过缺少 ID 的不完整条目，不伪造模型标识。"""
    transport = _TrackingTransport(
        lambda request: httpx.Response(
            200,
            json={"object": "list", "data": [{"id": ""}], "has_more": False},
        )
    )
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    assert await OpenAIChatClient().list_models(model_set=_entry("openai"), timeout=1.0) == []
    assert transport.closed


@pytest.mark.asyncio
async def test_openai_constructor_failure_closes_temporary_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI SDK 构造失败时仍关闭尚未移交的临时 HTTP 客户端。"""
    class BrokenClient:
        """构造即失败的离线 SDK 替身。"""

        def __init__(self, **kwargs: Any) -> None:
            """抛出固定普通错误，不触碰网络。"""
            raise RuntimeError("offline SDK constructor")

    transport = _TrackingTransport(lambda request: httpx.Response(200, json={}))
    monkeypatch.setattr(openai_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    monkeypatch.setattr(openai_client, "AsyncOpenAI", BrokenClient)
    with pytest.raises(RuntimeError, match="offline SDK constructor"):
        await OpenAIChatClient().list_models(model_set=_entry("openai"), timeout=1.0)
    assert transport.closed


@pytest.mark.asyncio
async def test_anthropic_list_models_rejects_non_json_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anthropic 非 JSON 响应映射为列表 API 错误，并关闭单次客户端。"""
    transport = _TrackingTransport(lambda request: httpx.Response(200, text="not-json"))
    monkeypatch.setattr(anthropic_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    with pytest.raises(LLMAPIError, match="invalid JSON"):
        await AnthropicChatClient().list_models(
            model_set=_entry("anthropic", base_url="https://offline.invalid"),
            timeout=1.0,
        )
    assert transport.closed


@pytest.mark.asyncio
async def test_anthropic_list_models_rejects_malformed_pages_and_bad_cursors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anthropic 非法响应、非法游标和坏时间字段分别走安全边界。"""
    cases = [
        ({}, True, []),
        ({"data": [{"display_name": "missing-id"}]}, False, []),
        ({
            "data": [
                {"id": "naive-time", "created_at": "2024-01-01T00:00:00"},
                {"id": "bad-time", "created_at": "not-a-date"},
            ]
        }, False, [
            ProviderModelInfo("naive-time", created_at=1704067200),
            ProviderModelInfo("bad-time"),
        ]),
        ({"data": [{"id": "model"}], "has_more": True}, True, []),
    ]
    for payload, should_raise, expected in cases:
        transport = _TrackingTransport(lambda request, payload=payload: httpx.Response(200, json=payload))
        monkeypatch.setattr(anthropic_client, "build_httpx_transport", lambda *, force_ipv4, transport=transport: transport)
        if should_raise:
            with pytest.raises(LLMAPIError):
                await AnthropicChatClient().list_models(
                    model_set=_entry("anthropic", base_url="https://offline.invalid"), timeout=1.0
                )
        else:
            result = await AnthropicChatClient().list_models(
                model_set=_entry("anthropic", base_url="https://offline.invalid"), timeout=1.0
            )
            assert result == expected
        assert transport.closed


@pytest.mark.parametrize(("alias", "field"), [
    (" OPENAI ", "openai"), ("openai-response", "responses"), ("openai.responses", "responses"),
    ("Anthropic", "anthropic"), ("google", "gemini"), ("gemini-v2", "gemini"),
    ("amazon-bedrock", "bedrock"),
])
def test_lister_selection_agrees_for_default_and_injected_clients(alias: str, field: str) -> None:
    """别名共用清单能力规则，已注入的实现不得被默认客户端覆盖。

    Args:
        alias: 传给两个清单入口的原始客户端类型。
        field: 注册表中的规范字段名。
    """
    from unittest.mock import Mock

    from src.kernel.llm.model_client.registry import get_model_lister

    injected = Mock(spec=ModelLister)
    registry = ModelClientRegistry(**{field: injected})
    model = _entry(alias)
    selected = registry.get_model_lister_for_model(model)
    if field == "bedrock":
        assert get_model_lister(alias) is None and selected is None
    else:
        assert type(get_model_lister(alias)) is type(get_model_lister(field))
        assert selected is injected
        setattr(registry, field, object())
        assert registry.get_model_lister_for_model(model) is None


@pytest.mark.asyncio
async def test_injected_subclass_uses_public_listing_contract() -> None:
    """注入的派生类可以重写首页查询，不应被内置探活实现绕过。"""
    calls: list[bool] = []

    class CustomLister(openai_client.OpenAIModelLister):
        """仅依赖公开清单契约的自定义能力。"""

        async def list_models(
            self, *, model_set: Any, timeout: float, first_page_only: bool = False,
        ) -> list[ProviderModelInfo]:
            """记录调用并模拟取消，确保控制异常原样传播。"""
            calls.append(first_page_only)
            raise asyncio.CancelledError

    probe = provider_probe.get_provider_probe("openai", registry=ModelClientRegistry(openai=CustomLister()))
    with pytest.raises(asyncio.CancelledError):
        await probe.check([_entry("openai")], 1)
    assert calls == [True]


@pytest.mark.asyncio
async def test_registry_default_lister_dispatches_all_supported_types() -> None:
    """默认 registry 入口覆盖 OpenAI、Responses、Anthropic、Gemini 与 legacy。"""
    from src.kernel.llm.model_client.registry import get_model_lister

    registry = ModelClientRegistry()
    for name, expected in (
        ("openai", openai_client.OpenAIModelLister), ("responses", openai_client.OpenAIModelLister),
        ("anthropic", anthropic_client.AnthropicModelLister), ("gemini", gemini_client.GeminiModelLister),
    ):
        for selected in (get_model_lister(name), registry.get_model_lister_for_model(_entry(name))):
            assert isinstance(selected, expected) and isinstance(selected, ModelLister)
            assert not any(hasattr(selected, attr) for attr in ("_clients", "_pools", "_locks", "_platform_info"))
    assert get_model_lister("bedrock") is None


@pytest.mark.asyncio
async def test_runtime_probe_maps_lister_errors_to_safe_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测活把公共列表错误映射为未验证，不泄露异常文本或模型条目。"""
    class StatusError(Exception):
        """携带 HTTP 状态码的离线异常。"""

        status_code = 429

    class GoogleStatusError(Exception):
        """通过 code 提供状态码的供应商错误。"""

        code = 501

    errors: list[BaseException] = [
        GoogleStatusError("private"),
        LLMAPIError("private", status_code=403),
        LLMAPIError("private"),
        StatusError("private"),
        RuntimeError("private"),
    ]
    for error in errors:
        class FailingLister:
            """每次调用抛出当前离线错误的列表替身。"""

            async def list_models(
                self, *, model_set: Any, timeout: float, first_page_only: bool = False,
            ) -> list[ProviderModelInfo]:
                """抛出外层测试指定的错误。"""
                raise error

        monkeypatch.setattr(provider_probe.registry, "get_model_lister", lambda client_type: FailingLister())
        result = await provider_probe.get_provider_probe("openai").check([_entry("openai")], 1.0)
        assert result[0].status == "unverified" and result[0].groups == 0
        if getattr(error, "status_code", None) is not None:
            assert f"HTTP {error.status_code}" in result[0].detail
        if isinstance(error, GoogleStatusError):
            assert "HTTP 501" in result[0].detail
        assert "private" not in result[0].detail

    monkeypatch.setattr(provider_probe.registry, "get_model_lister", lambda client_type: None)
    with pytest.raises(LLMProviderUnavailableError):
        provider_probe.get_provider_probe("openai")


@pytest.mark.asyncio
async def test_gemini_list_models_normalizes_mapping_sdk_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini SDK 字典替身也能规范化 name/display_name 并跳过空名称。"""
    class FakePager:
        """提供固定的字典模型条目。"""

        def __aiter__(self) -> AsyncIterator[Any]:
            """异步交付一个有效条目和一个缺少模型名的条目。"""
            async def items() -> AsyncIterator[Any]:
                """交付固定 Gemini 字典响应。"""
                yield {"name": "models/dict-model", "display_name": "Dict Model"}
                yield {"name": ""}

            return items()

    class FakeModels:
        """提供与 GenAI SDK 兼容的异步 list 入口。"""

        async def list(self, *, config: Any) -> FakePager:
            """校验完整查询使用的大页参数并返回内存分页器。"""
            assert config == {"page_size": 100}
            return FakePager()

    class FakeAio:
        """保存 models 入口并接受 SDK 资源关闭。"""

        def __init__(self) -> None:
            """初始化模型列表替身。"""
            self.models = FakeModels()

        async def aclose(self) -> None:
            """完成异步 SDK 清理，无外部资源。"""

    class FakeSdk:
        """提供 Gemini SDK 的异步与同步关闭接口。"""

        def __init__(self, **kwargs: Any) -> None:
            """初始化离线 SDK 替身，不创建外部客户端。"""
            self.aio = FakeAio()

        def close(self) -> None:
            """完成同步 SDK 清理，无外部资源。"""

    transport = _TrackingTransport(lambda request: httpx.Response(200, json={}))
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    monkeypatch.setattr(gemini_client.genai, "Client", FakeSdk)
    result = await GeminiChatClient().list_models(
        model_set=_entry("gemini", base_url="https://offline.invalid/v1beta"), timeout=1.0
    )
    assert result == [ProviderModelInfo("dict-model", display_name="Dict Model")]
    assert transport.closed


@pytest.mark.asyncio
async def test_gemini_probe_checks_only_one_http_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini 启动测活仅请求一次 pageSize=1，不跟随游标。"""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """返回带下一游标的首批响应，测试确认测活不继续拉取。"""
        requests.append(request)
        assert request.url.params["pageSize"] == "1"
        assert request.url.params.get("pageToken") is None
        return httpx.Response(
            200,
            json={
                "models": [{"name": "models/first"}],
                "nextPageToken": "must-not-be-requested",
            },
        )

    transport = _TrackingTransport(handler)
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    result = await provider_probe.get_provider_probe("gemini").check(
        [_entry("gemini", base_url="https://offline.invalid/v1beta")], 1.0
    )
    assert result[0].status == "available"
    assert len(requests) == 1 and transport.closed


@pytest.mark.parametrize("kind", ["openai", "responses", "anthropic", "gemini", "bedrock"])
@pytest.mark.parametrize(("status", "body"), [
    (200, "plain"), (201, "{}"), (204, ""), (200, "[]"),
    *((code, "private-body") for code in (400, 401, 403, 404, 405, 429, 500, 501, 503)),
])
async def test_probe_only_accepts_success_status(
    monkeypatch: pytest.MonkeyPatch, kind: str, status: int, body: str,
) -> None:
    """探活只看状态；错误体不泄露，任何结果均关闭唯一的传输。"""
    owner = {"anthropic": anthropic_client, "gemini": gemini_client, "bedrock": shared}.get(kind, openai_client)
    transport = _TrackingTransport(lambda request: httpx.Response(status, text=body))
    monkeypatch.setattr(owner, "build_httpx_transport", lambda *, force_ipv4: transport)
    result, = await provider_probe.get_provider_probe(kind).check([_entry(kind)], 2.0)
    assert len(transport.requests) == 1 and transport.closed
    assert f"HTTP {status}" in result.detail and "private-body" not in result.detail
    if 200 <= status < 300:
        assert (result.status, result.groups) == ("available", 1)
        assert f"HTTP {status}（非生成检查）" in result.detail
    else:
        assert (result.status, result.groups) == ("unverified", 0)
        assert f"HTTP 预检失败（HTTP {status}），未验证" in result.detail


@pytest.mark.parametrize("kind", ["openai", "responses", "anthropic", "gemini"])
async def test_probe_prefers_explicit_and_replaced_capabilities(kind: str) -> None:
    """构造注入和事后替换都走公开首页接口，清空字段不恢复默认能力。"""
    from unittest.mock import Mock

    model = _entry(kind)
    first = Mock(spec=ModelLister)
    registry = ModelClientRegistry(**{kind: first})
    for client in (first, Mock(spec=ModelLister)):
        setattr(registry, kind, client)
        probe = provider_probe.get_provider_probe(kind, registry=registry)
        result, = await probe.check([model], 1.0)
        client.list_models.assert_awaited_once_with(model_set=model, timeout=1.0, first_page_only=True)
        assert result.status == "available"
    setattr(registry, kind, None)
    assert registry.get_model_lister_for_model(model) is None
    with pytest.raises(LLMProviderUnavailableError):
        provider_probe.get_provider_probe(kind, registry=registry)
    default = ModelClientRegistry()
    setattr(default, kind, first)
    assert default.get_model_lister_for_model(model) is first


@pytest.mark.parametrize("kind", ["openai", "anthropic", "bedrock"])
async def test_anonymous_probe_keeps_transport_options(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """匿名请求保留代理、IPv4、附加请求头与查询参数，并裁剪请求超时。"""
    transport = _TrackingTransport(lambda request: httpx.Response(204))
    original = httpx.AsyncClient

    def build(*, force_ipv4: bool) -> httpx.MockTransport:
        """确认地址族策略由原条目传入。"""
        assert force_ipv4
        return transport

    def client(**kwargs: Any) -> httpx.AsyncClient:
        """捕获环境代理策略并交给真实 HTTPX 客户端。"""
        assert kwargs["trust_env"] is False
        return original(**kwargs)

    monkeypatch.setattr(shared, "build_httpx_transport", build)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    model = _entry(kind, api_key="", timeout=1, extra_params={
        "trust_env": False, "force_ipv4": True, "query": {"region": "test"},
        "headers": {"aUtHoRiZaTiOn": "private", "x-test": "yes"},
    })
    result, = await provider_probe.get_provider_probe(kind).check([model], 5)
    assert result.status == "available" and transport.closed
    request, = transport.requests
    assert "authorization" not in request.headers and request.headers["x-test"] == "yes"
    assert request.url.params["region"] == "test" and request.extensions["timeout"]["read"] == 1


async def test_shared_request_resource_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    """借用客户端不接管其认证与关闭权，独占构造失败仍释放传输。"""
    url = "https://offline.invalid/v1"
    for address, key in (("relative/path", "key"), (url, "")):
        with pytest.raises(ValueError):
            await shared.request_models_http(address, key, 1, False, False)
    transport = _TrackingTransport(lambda request: httpx.Response(204))
    async with httpx.AsyncClient(transport=transport, headers={"Authorization": "private"}) as client:
        assert await shared.request_models_http(
            url, "", 1, False, False, client=client, allow_empty_api_key=True, parse_json=False,
        ) == (204, None, None)
        assert "authorization" not in transport.requests[0].headers
        assert client.headers["Authorization"] == "private" and not transport.closed
    assert transport.closed

    seen: list[int] = []

    async def record(response: httpx.Response) -> None:
        """记录独占客户端调用响应钩子的结果。"""
        seen.append(response.status_code)

    owned = _TrackingTransport(lambda request: httpx.Response(201, json={}))
    await shared.request_models_http(
        url, "key", 1, False, False, transport=owned, event_hooks={"response": [record]},
    )
    assert seen == [201] and owned.closed

    def fail(**kwargs: Any) -> None:
        """模拟客户端构造过程中出现配置错误。"""
        raise ValueError("invalid client options")

    unused = _TrackingTransport(lambda request: httpx.Response(200))
    monkeypatch.setattr(httpx, "AsyncClient", fail)
    with pytest.raises(ValueError, match="invalid client options"):
        await shared.request_models_http(url, "key", 1, False, False, transport=unused)
    assert unused.closed and not unused.requests

    bad_timeout_transport = _TrackingTransport(lambda request: httpx.Response(200))
    with pytest.raises(ValueError, match="timeout"):
        await shared.request_models_http(url, "key", True, False, False, transport=bad_timeout_transport)
    assert bad_timeout_transport.closed and not bad_timeout_transport.requests

    bad_ephemeral_transport = _TrackingTransport(lambda request: httpx.Response(200))
    with pytest.raises(ValueError, match="timeout"):
        async with shared.ephemeral_httpx_client(
            timeout=0.0, trust_env=False, force_ipv4=False, transport=bad_ephemeral_transport,
        ):
            pytest.fail("不应进入上下文")
    assert bad_ephemeral_transport.closed and not bad_ephemeral_transport.requests


@pytest.mark.parametrize("kind", ["openai", "responses", "anthropic"])
async def test_chat_first_page_rejects_http_error(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """聊天兼容入口的首页模式仍要抛出非成功状态，并关闭独占传输。"""
    owner = anthropic_client if kind == "anthropic" else openai_client
    transport = _TrackingTransport(lambda request: httpx.Response(403, text="private"))
    monkeypatch.setattr(owner, "build_httpx_transport", lambda *, force_ipv4: transport)
    client = getattr(ModelClientRegistry(), kind)
    with pytest.raises(LLMAPIError) as error:
        await client.list_models(model_set=_entry(kind), timeout=1, first_page_only=True)
    assert error.value.status_code == 403 and transport.closed and len(transport.requests) == 1


def test_generation_transport_rejects_invalid_model_timeout() -> None:
    """生成侧的参数解析不应将无效超时误报成密钥或请求头错误。"""
    with pytest.raises(ValueError, match="timeout"):
        shared.extract_model_params(_entry("openai", timeout=float("nan")))


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("cause", ["constructor", "close", "both"])
async def test_listing_sdk_cleanup_errors(
    monkeypatch: pytest.MonkeyPatch, first: bool, cause: str,
) -> None:
    """构造失败仍释放 HTTP；请求与关闭同时失败时保留原始异常。"""
    primary = RuntimeError("sdk construction failed")
    close_error = RuntimeError("transport close failed")

    class Transport(_TrackingTransport):
        """用可控的关闭异常验证临时传输的生命周期。"""

        async def aclose(self) -> None:
            """记录释放后模拟底层关闭失败。"""
            await super().aclose()
            if cause != "constructor":
                raise close_error

    def fail_constructor(**kwargs: Any) -> None:
        """模拟传输已经建立后 SDK 初始化异常。"""
        raise primary

    transport = Transport(lambda request: httpx.Response(200, json={"models": []}))
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    if cause != "close":
        monkeypatch.setattr(gemini_client.genai, "Client", fail_constructor)
    with pytest.raises(RuntimeError) as caught:
        await GeminiChatClient().list_models(model_set=_entry("gemini"), timeout=2, first_page_only=first)
    assert caught.value is (close_error if cause == "close" else primary)
    assert transport.closed


@pytest.mark.parametrize(("status", "body"), [(403, {}), (200, {}), (200, {"models": {}})])
async def test_gemini_listing_requires_models_array(
    monkeypatch: pytest.MonkeyPatch, status: int, body: dict[str, Any],
) -> None:
    """完整清单拒绝错误状态或非法容器，不得返回空清单。"""
    transport = _TrackingTransport(lambda request: httpx.Response(status, json=body))
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    with pytest.raises(LLMAPIError):
        await GeminiChatClient().list_models(model_set=_entry("gemini"), timeout=2)
    assert transport.closed and len(transport.requests) == 1


async def test_invalid_sdk_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """首页 SDK 的页面容器无效时拒绝返回清单，并关闭所有自有资源。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    transport = _TrackingTransport(lambda request: httpx.Response(200))
    monkeypatch.setattr(gemini_client, "build_httpx_transport", lambda *, force_ipv4: transport)
    fetch = AsyncMock(return_value=SimpleNamespace(page=None))
    sdk = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(list=fetch), aclose=AsyncMock()), close=Mock())
    monkeypatch.setattr(gemini_client.genai, "Client", Mock(return_value=sdk))
    with pytest.raises(LLMAPIError):
        await GeminiChatClient().list_models(model_set=_entry("gemini"), timeout=1, first_page_only=True)
    fetch.assert_awaited_once_with(config={"page_size": 1})
    sdk.aio.aclose.assert_awaited_once()
    sdk.close.assert_called_once()
    assert transport.closed
