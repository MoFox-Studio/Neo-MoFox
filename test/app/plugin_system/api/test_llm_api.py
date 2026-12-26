"""llm_api 的单元测试。

测试覆盖：
- create_llm_request
- create_embedding_request
- create_rerank_request
- get_model_set_by_task
- get_model_set_by_name
- create_tool_registry
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest

from src.app.plugin_system import types as plugin_types
from src.app.plugin_system.api import llm_api
from src.core.config.model_config import APIProviderSection, ModelConfig
from src.kernel.llm import ModelSet
from src.kernel.llm.exceptions import LLMAPIError, LLMProviderUnavailableError
from src.kernel.llm.model_client import anthropic_client


@pytest.fixture
def catalog_config(monkeypatch: pytest.MonkeyPatch) -> ModelConfig:
    """装配只含内存配置的插件入口，使用占位凭据和离线域名。"""
    config = ModelConfig(api_providers=[APIProviderSection(
        name="local-catalog", client_type="anthropic", api_key=["offline-a", "offline-b"],
        base_url="https://catalog.invalid/v1", timeout=3,
    ), APIProviderSection(name="known-unsupported", client_type="bedrock", api_key=[])], models=[])
    monkeypatch.setattr(llm_api, "get_model_config", lambda: config)
    monkeypatch.setattr(llm_api, "get_core_config", lambda: SimpleNamespace(
        advanced=SimpleNamespace(trust_env=False),
    ))
    return config


async def test_list_provider_models_uses_provider_section_without_models(
    catalog_config: ModelConfig, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """从公开插件入口按供应商配置节查询，复用默认端点与凭据轮询。"""
    keys: list[str] = []
    budgets: list[float] = []

    def respond(request: httpx.Request) -> httpx.Response:
        """验证查询走供应商配置节的端点，并交付有数据与空清单两种响应。"""
        assert str(request.url) == "https://catalog.invalid/v1/models"
        keys.append(request.headers["Authorization"])
        budgets.append(request.extensions["timeout"]["read"])
        data = [{"id": "remote", "display_name": "Remote"}] if len(keys) == 1 else []
        return httpx.Response(200, json={"data": data})

    monkeypatch.setattr(anthropic_client, "build_httpx_transport", lambda *, force_ipv4: httpx.MockTransport(respond))
    provider = catalog_config.get_provider("local-catalog")
    assert "list_provider_models" in llm_api.__all__
    assert catalog_config.models == []
    assert await llm_api.list_provider_models(provider, timeout=1.0) == [
        plugin_types.ProviderModelInfo("remote", display_name="Remote"),
    ]
    assert await llm_api.list_provider_models(provider) == []
    assert keys == ["Bearer offline-a", "Bearer offline-b"]
    assert budgets == pytest.approx([1.0, 3.0], abs=0.05)


async def test_list_provider_models_accepts_provider_section_directly(
    catalog_config: ModelConfig, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """直接传入供应商配置节时无需先保存到模型配置。"""
    keys: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        """验证直接传入的配置节使用自身端点与凭据。"""
        assert str(request.url) == "https://draft.invalid/v1/models"
        keys.append(request.headers["Authorization"])
        return httpx.Response(200, json={"data": [{"id": "draft-model"}]})

    monkeypatch.setattr(
        anthropic_client, "build_httpx_transport",
        lambda *, force_ipv4: httpx.MockTransport(respond),
    )
    provider = APIProviderSection(
        name="draft-provider", client_type="anthropic",
        api_key=["draft-a", "draft-b"], base_url="https://draft.invalid/v1", timeout=2,
    )
    with pytest.raises(KeyError):
        catalog_config.get_provider("draft-provider")
    assert await llm_api.list_provider_models(provider, timeout=1.0) == [
        plugin_types.ProviderModelInfo("draft-model"),
    ]
    assert keys == ["Bearer draft-a"]
    assert catalog_config.get_provider("local-catalog").api_key == ["offline-a", "offline-b"]


async def test_list_provider_models_rejects_unsupported_before_http(
    catalog_config: ModelConfig, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不支持的供应商不会读取缺失的凭据或创建 HTTP 资源。"""
    def forbidden(*, force_ipv4: bool) -> httpx.AsyncBaseTransport:
        """保证参数错误在创建 HTTP 资源前被拒绝。"""
        pytest.fail("不可创建传输")

    monkeypatch.setattr(anthropic_client, "build_httpx_transport", forbidden)
    provider = APIProviderSection(
        name="known-unsupported", client_type="bedrock", api_key=[],
    )
    with pytest.raises(LLMProviderUnavailableError):
        await llm_api.list_provider_models(provider)


@pytest.mark.parametrize("status", [401, 403, 404, 500, 501, 503, 200])
async def test_list_provider_models_propagates_http_failure(
    catalog_config: ModelConfig, monkeypatch: pytest.MonkeyPatch, status: int,
) -> None:
    """插件清单原样传播拒绝和缺少 data 容器的协议错误。"""
    def respond(request: httpx.Request) -> httpx.Response:
        """模拟供应商拒绝读取目录或返回缺少清单的成功响应。"""
        return httpx.Response(200, json={}) if status == 200 else httpx.Response(status, text="private-response-body")

    monkeypatch.setattr(anthropic_client, "build_httpx_transport", lambda *, force_ipv4: httpx.MockTransport(respond))
    provider = catalog_config.get_provider("local-catalog")
    with pytest.raises(LLMAPIError) as error:
        await llm_api.list_provider_models(provider)
    if status != 200:
        assert error.value.status_code == status
    assert "private-response-body" not in str(error.value)


class TestLLMAPI:
    """测试 LLM API。"""
    
    def test_create_llm_request(self) -> None:
        """测试创建 LLM 请求。"""
        with patch('src.app.plugin_system.api.llm_api.LLMRequest') as mock_request:
            mock_instance = MagicMock()
            mock_request.return_value = mock_instance
            mock_model_set = MagicMock(spec=ModelSet)
            
            result = llm_api.create_llm_request(mock_model_set, "test")
            
            assert result == mock_instance
            mock_request.assert_called_once()
    
    def test_create_embedding_request(self) -> None:
        """测试创建嵌入请求。"""
        with patch('src.app.plugin_system.api.llm_api.EmbeddingRequest') as mock_request:
            mock_instance = MagicMock()
            mock_request.return_value = mock_instance
            mock_model_set = MagicMock(spec=ModelSet)
            
            result = llm_api.create_embedding_request(
                mock_model_set,
                "test",
                inputs=["text1", "text2"]
            )
            
            assert result == mock_instance
    
    def test_create_rerank_request(self) -> None:
        """测试创建重排序请求。"""
        with patch('src.app.plugin_system.api.llm_api.RerankRequest') as mock_request:
            mock_instance = MagicMock()
            mock_request.return_value = mock_instance
            mock_model_set = MagicMock(spec=ModelSet)
            
            result = llm_api.create_rerank_request(
                mock_model_set,
                "test",
                query="query",
                documents=["doc1", "doc2"],
                top_n=5
            )
            
            assert result == mock_instance
    
    def test_get_model_set_by_task(self) -> None:
        """测试通过任务名获取 ModelSet。"""
        with patch('src.app.plugin_system.api.llm_api.get_model_config') as mock_config:
            mock_model_set = MagicMock(spec=ModelSet)
            mock_instance = MagicMock()
            mock_instance.get_task = MagicMock(return_value=mock_model_set)
            mock_config.return_value = mock_instance
            
            result = llm_api.get_model_set_by_task("chat")
            
            assert result == mock_model_set
            mock_instance.get_task.assert_called_once_with("chat")
    
    def test_get_model_set_by_name(self) -> None:
        """测试通过模型名获取 ModelSet。"""
        with patch('src.app.plugin_system.api.llm_api.get_model_config') as mock_config:
            mock_model_set = MagicMock(spec=ModelSet)
            mock_instance = MagicMock()
            mock_instance.get_model_set_by_name = MagicMock(return_value=mock_model_set)
            mock_config.return_value = mock_instance
            
            result = llm_api.get_model_set_by_name(
                "gpt-4",
                temperature=0.7,
                max_tokens=2000
            )
            
            assert result == mock_model_set
            mock_instance.get_model_set_by_name.assert_called_once_with(
                "gpt-4",
                temperature=0.7,
                max_tokens=2000
            )
    
    def test_create_tool_registry(self) -> None:
        """测试创建工具注册表。"""
        with patch('src.app.plugin_system.api.llm_api.ToolRegistry') as mock_registry:
            mock_instance = MagicMock()
            mock_registry.return_value = mock_instance
            
            result = llm_api.create_tool_registry()
            
            assert result == mock_instance
