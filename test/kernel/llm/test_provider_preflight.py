"""验证内核预检只准备配置，不承担供应商 SDK 与传输机制。"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.core.config.model_config import APIProviderSection, ModelConfig, ModelInfoSection
from src.kernel.llm import lister as llm_provider


class RecordingProbe:
    """记录技术输入，用可替换能力验证领域编排而非某个 SDK。"""

    requires_model_entries = True
    allows_anonymous_probe = False

    def __init__(self) -> None:
        """初始化每次探测收到的配置快照。"""
        self.calls: list[tuple[list[dict[str, Any]], float, bool]] = []

    async def check(
        self, entries: list[dict[str, Any]], timeout: float, *, provider_only: bool = False,
    ) -> list[Any]:
        """记录 entries、预算与覆盖范围，返回供应商无关结果。"""
        from src.kernel.llm.model_client.provider_probe import ProviderProbeResult

        self.calls.append((entries, timeout, provider_only))
        return [ProviderProbeResult("available", "本地探测可用", len(entries), 1)]


async def test_domain_preflight_uses_effective_entries_and_replaceable_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """领域层复用配置合并，并可换成不暴露 SDK/池的探测器。"""

    provider = APIProviderSection(name="local", client_type="gemini", api_key="offline-key")
    model = ModelInfoSection(name="sample", model_identifier="sample", api_provider="local",
                             extra_params={"headers": {"x-tenant": "offline-tenant"}})
    config = ModelConfig(api_providers=[provider], models=[model])
    probe = RecordingProbe()

    def select_probe(client_type: object) -> RecordingProbe:
        """对任意协议选择替身，不暴露实际传输结构。"""
        assert client_type == "gemini"
        return probe

    monkeypatch.setattr(llm_provider, "get_provider_probe", select_probe)
    results = await llm_provider.preflight_provider(config, config.api_providers[0], timeout=2, trust_env=False)
    assert results[0].status == "available"
    assert len(probe.calls) == 1
    entries, timeout, provider_only = probe.calls[0]
    assert timeout == 2 and not provider_only
    assert entries == config.get_model_set_by_name("sample")
    assert entries[0]["extra_params"]["headers"] == {"x-tenant": "offline-tenant"}


async def test_domain_merge_failure_isolated_without_provider_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全部模型合并失败也不伪造 provider 默认成功，不泄露配置原文。"""

    provider = APIProviderSection(name="local", client_type="gemini", api_key="offline-key")
    model = ModelInfoSection(name="sample", model_identifier="sample", api_provider="local")
    config = ModelConfig(api_providers=[provider], models=[model])
    probe = RecordingProbe()

    def select_probe(client_type: object) -> RecordingProbe:
        """返回需要有效模型配置的技术能力。"""
        return probe

    def broken_merge(self: ModelConfig, model_name: str, **kwargs: Any) -> Any:
        """模拟领域配置损坏，异常原文不得进入结果。"""
        raise ValueError("sentinel-secret")

    monkeypatch.setattr(llm_provider, "get_provider_probe", select_probe)
    monkeypatch.setattr(ModelConfig, "get_model_set_by_name", broken_merge)
    results = await llm_provider.preflight_provider(config, config.api_providers[0], timeout=2, trust_env=False)
    assert results[0].status == "unverified"
    assert "sentinel-secret" not in repr(results)
    assert probe.calls[0][0] == []
    assert probe.calls[0][2] is False


async def test_model_preflight_rotates_once_per_effective_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个模型只在合并配置时取一次密钥，不在供应商层额外轮询。

    Args:
        monkeypatch: 将探测能力替换为只记录输入的内存实现。
    """
    provider = APIProviderSection(name="local", client_type="gemini", api_key=["first", "second", "third"])
    config = ModelConfig(api_providers=[provider], models=[
        ModelInfoSection(name=name, model_identifier=name, api_provider="local")
        for name in ("one", "two")
    ])
    probe = RecordingProbe()
    monkeypatch.setattr(llm_provider, "get_provider_probe", lambda _: probe)

    await llm_provider.preflight_provider(config, provider, timeout=2, trust_env=False)

    assert [entry["api_key"] for entry in probe.calls[0][0]] == ["first", "second"]
    assert provider.get_api_key() == "third"


async def test_domain_cancellation_is_not_a_failed_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """外部取消原样传播，不能被启动的普通失败隔离吞掉。"""

    def cancel_selection(client_type: object) -> RecordingProbe:
        """以控制异常验证编排的异常边界。"""
        raise asyncio.CancelledError

    monkeypatch.setattr(llm_provider, "get_provider_probe", cancel_selection)
    config = ModelConfig(api_providers=[APIProviderSection(api_key="offline-key")])
    with pytest.raises(asyncio.CancelledError):
        await llm_provider.preflight_provider(config, config.api_providers[0], timeout=2, trust_env=False)


@pytest.mark.parametrize("client_type", [
    "jev", "type_safe", " TYPESAFE_SYSTEM_ONE ", "gemni", "unknown_provider", " ", 123, None,
])
async def test_invalid_probe_never_rotates_provider_key(
    monkeypatch: pytest.MonkeyPatch, client_type: object,
) -> None:
    """内存中的无效类型预检失败，不读取或轮询凭据、不联网。"""
    import httpx
    from unittest.mock import MagicMock

    provider = APIProviderSection(name="invalid", api_key=["offline-first", "offline-second"],
                                  client_type="openai")
    # 绕过配置校验，直接检查运行时探测边界。
    object.__setattr__(provider, "client_type", client_type)
    config = ModelConfig(api_providers=[provider])
    factory = MagicMock(side_effect=AssertionError("无效类型不得创建客户端"))
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    result = await llm_provider.preflight_provider(config, config.api_providers[0], timeout=2, trust_env=False)
    assert result[0].status == "unverified"
    assert "LLMProviderUnavailableError" in result[0].detail
    assert provider.get_api_key() == "offline-first"
    factory.assert_not_called()


async def test_legacy_anonymous_probe_when_key_rotation_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """允许匿名的公共 HTTP 探测在取密钥失败后仍发起匿名 GET，不扩展到其他能力。"""
    import httpx

    requests: list[httpx.Request] = []
    original = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        """记录匿名请求并返回 HTTP 403 状态响应。"""
        requests.append(request)
        return httpx.Response(403, json={})

    def make_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        """注入受控传输，禁止真实网络。"""
        kwargs["transport"] = httpx.MockTransport(handle)
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    config = ModelConfig(api_providers=[APIProviderSection(
        name="local", client_type="openai", api_key=[], base_url="https://offline.invalid/v1",
    )])
    results = await llm_provider.preflight_provider(config, config.api_providers[0], timeout=2, trust_env=False)
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/v1/models"
    assert "authorization" not in requests[0].headers
    assert results[0].status == "unverified" and results[0].groups == 0
    assert "HTTP 403" in results[0].detail


async def test_nonanonymous_probe_rejects_key_failure_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """需要认证的能力取 key 失败只能未验证，不能沿匿名兼容路径发送。"""
    import httpx
    from unittest.mock import MagicMock

    factory = MagicMock(side_effect=AssertionError("不应创建客户端"))
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    config = ModelConfig(api_providers=[APIProviderSection(client_type="gemini", api_key=[])], models=[])
    results = await llm_provider.preflight_provider(config, config.api_providers[0], timeout=2, trust_env=False)
    assert results[0].status == "unverified"
    assert "ValueError" in results[0].detail
    factory.assert_not_called()
