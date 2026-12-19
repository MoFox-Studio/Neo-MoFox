"""Real SDK / fake HTTP tests for the Gemini adapter and public request chain."""
import json

import httpx
import pytest

from src.kernel.llm import LLMRequest, LLMPayload, ROLE, Text, ToolResult
from src.kernel.llm.model_client.gemini_client import GeminiChatClient
from src.kernel.llm.model_client.registry import ModelClientRegistry
from src.kernel.llm.policy.round_robin import RoundRobinPolicy


def model() -> dict:
    """Use only a dummy credential and non-routable service URL."""
    return dict(api_provider="test", base_url="https://offline.invalid", model_identifier="test-model", api_key="dummy",
                client_type="gemini", timeout=5.0, max_retry=1, retry_interval=0, price_in=0., price_out=0.,
                temperature=0., max_tokens=32, extra_params={})


def response(*, tool: bool = False) -> dict:
    """Return a complete native response with an opaque function signature."""
    parts = [{"functionCall": {"name": "weather", "args": {"city": "Paris"}}, "thoughtSignature": "c2ln"}] if tool else [{"text": "ok"}]
    return {"candidates": [{"index": 0, "content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 3, "totalTokenCount": 5}}


@pytest.mark.parametrize("stream", [False, True])
async def test_request_nonstream_stream_and_signed_tool_roundtrip(stream: bool) -> None:
    """The request result survives to_payload and a second SDK generation."""
    requests: list[dict] = []
    async def handler(req: httpx.Request) -> httpx.Response:
        """记录两轮原生请求，并按请求路径返回流式或非流式响应。"""
        requests.append(json.loads(req.content))
        result = response(tool=len(requests) == 1)
        if ":streamGenerateContent" in req.url.path:
            return httpx.Response(200, text="data: " + json.dumps(result) + "\n\n", headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=result)
    client = GeminiChatClient(transport=httpx.MockTransport(handler))
    req = LLMRequest(model_set=[model()], clients=ModelClientRegistry(gemini=client), policy=RoundRobinPolicy(), enable_metrics=False)
    req.context_manager = None
    req.add_payload(LLMPayload(ROLE.USER, Text("hello")))
    try:
        result = await req.send(stream=stream)
        await result
        assert result.provider_state is not None
        assert result.call_list[0].name == "weather"
        result.add_payload(LLMPayload(ROLE.TOOL_RESULT, ToolResult({"weather": "sunny"}, call_id=result.call_list[0].id)))
        second = await result.send(stream=False)
        assert second.message == "ok"
        signed = requests[1]["contents"][1]["parts"][0]
        assert signed["thoughtSignature"] == "c2ln"
        assert requests[1]["contents"][2]["parts"][0]["functionResponse"]["name"] == "weather"
    finally:
        await client.aclose()


async def test_default_registry_is_a_real_gemini_adapter() -> None:
    """No caller-side fake registry is required to route the native protocol."""
    assert isinstance(ModelClientRegistry().gemini, GeminiChatClient)


@pytest.mark.asyncio
async def test_gemini_chat_list_models_delegates_to_stateless_lister(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """聊天客户端只委托无状态 lister，并把借用 transport 传给它。"""
    from src.kernel.llm.model_client import gemini_client

    calls: list[tuple[object, float, gemini_client.GeminiModelLister]] = []

    async def fake_list(
        lister: gemini_client.GeminiModelLister,
        snapshot: object,
        *,
        timeout: float,
    ) -> list[object]:
        """记录快照调用，验证委托不创建生成池状态。"""
        calls.append((snapshot, timeout, lister))
        return ["listed"]

    monkeypatch.setattr(gemini_client.GeminiModelLister, "_list_models_from_snapshot", fake_list)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"models": []}))
    client = GeminiChatClient(transport=transport)
    result = await client.list_models(model_set=model(), timeout=1.5)
    assert result == ["listed"]
    assert len(calls) == 1 and calls[0][1] == 1.5
    assert calls[0][2]._transport is transport
    assert not client._pools


@pytest.mark.asyncio
async def test_gemini_lister_preserves_borrowed_transport_and_page_sizes() -> None:
    """完整清单翻页始终使用大页，且不关闭借用的传输。"""
    from src.kernel.llm.model_client.gemini_client import GeminiModelLister

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """按分页游标返回离线 Gemini 清单。"""
        requests.append(request)
        if request.url.params.get("pageToken") is None:
            return httpx.Response(
                200,
                json={"models": [{"name": "models/one"}], "nextPageToken": "next"},
            )
        return httpx.Response(200, json={"models": [{"name": "models/two"}], "nextPageToken": ""})

    class BorrowedTransport(httpx.MockTransport):
        """记录调用方传输是否被清单错误关闭。"""

        closed = False

        async def aclose(self) -> None:
            """标记关闭并回收底层资源。"""
            self.closed = True
            await super().aclose()

    transport = BorrowedTransport(handler)
    lister = GeminiModelLister(transport=transport)
    assert [item.model_id for item in await lister.list_models(
        model_set=model(), timeout=2.0,
    )] == ["one", "two"]
    assert [request.url.params["pageSize"] for request in requests] == ["100", "100"]
    assert [request.url.params.get("pageToken") for request in requests] == [None, "next"]
    assert not transport.closed
    await transport.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second_payload",
    [
        [],
        b"not-json",
        {"models": [], "nextPageToken": 1},
        {"models": [], "nextPageToken": "next"},
    ],
)
async def test_gemini_lister_rejects_invalid_later_pages_and_tokens(
    second_payload: object,
) -> None:
    """完整清单严格校验后页容器、JSON、游标类型和重复游标。"""
    from src.kernel.llm.exceptions import LLMAPIError
    from src.kernel.llm.model_client.gemini_client import GeminiModelLister

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """首页给出游标，后页返回待校验的非法内容。"""
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(200, json={"models": [], "nextPageToken": "next"})
        if isinstance(second_payload, bytes):
            return httpx.Response(200, content=second_payload)
        return httpx.Response(200, json=second_payload)

    transport = httpx.MockTransport(handler)
    lister = GeminiModelLister(transport=transport)
    with pytest.raises(LLMAPIError):
        await lister.list_models(model_set=model(), timeout=2.0)
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_gemini_probe_rejects_bool_timeout_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini 探活与其他协议一致拒绝布尔 timeout，不发起网络请求。"""
    from src.kernel.llm.model_client import gemini_client

    def forbidden(*, force_ipv4: bool) -> httpx.AsyncBaseTransport:
        """保证非法超时在创建传输前就被归为未验证。"""
        pytest.fail("布尔 timeout 不应创建传输")

    monkeypatch.setattr(gemini_client, "build_httpx_transport", forbidden)
    result, = await gemini_client.GeminiProviderProbe().check([model()], True)
    assert result.status == "unverified" and result.groups == 0
    assert "ValueError" in result.detail
