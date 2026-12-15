"""测试 ModelConfig 配置模块。"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.config.model_config import (
    APIProviderSection,
    ModelConfig,
    ModelInfoSection,
    ModelTasksSection,
    TaskConfigSection,
    get_model_config,
    init_model_config,
)


class TestAPIProviderSection:
    """测试 APIProviderSection 配置节。"""

    def test_create_provider_section(self):
        """测试创建提供商配置节。"""
        provider = APIProviderSection(
            name="openai",
            base_url="https://api.openai.com/v1",
            api_key="sk-test123",
        )

        assert provider.name == "openai"
        assert provider.base_url == "https://api.openai.com/v1"
        assert provider.api_key == "sk-test123"
        assert provider.client_type == "openai"
        assert provider.max_retry == 2
        assert provider.timeout == 30
        assert provider.retry_interval == 10

    def test_provider_with_multiple_api_keys(self):
        """测试多个 API 密钥的提供商。"""
        provider = APIProviderSection(
            name="test",
            base_url="https://test.com",
            api_key=["key1", "key2", "key3"],
        )

        assert provider.api_key == ["key1", "key2", "key3"]

    def test_get_api_key_single(self):
        """测试获取单个 API 密钥。"""
        provider = APIProviderSection(
            name="openai",
            base_url="https://api.openai.com/v1",
            api_key="sk-test123",
        )

        key = provider.get_api_key()
        assert key == "sk-test123"

    def test_get_api_key_multiple_rotation(self):
        """测试多个 API 密钥的轮询。"""
        provider = APIProviderSection(
            name="test",
            base_url="https://test.com",
            api_key=["key1", "key2", "key3"],
        )

        # 测试轮询
        assert provider.get_api_key() == "key1"
        assert provider.get_api_key() == "key2"
        assert provider.get_api_key() == "key3"
        assert provider.get_api_key() == "key1"  # 循环回第一个

    def test_get_api_key_empty_list_raises(self):
        """测试空密钥列表抛出异常。"""
        provider = APIProviderSection(
            name="test",
            base_url="https://test.com",
            api_key=[],
        )

        with pytest.raises(ValueError, match="API密钥列表为空"):
            provider.get_api_key()

    def test_transport_entry_uses_supplied_key_without_rotating(self) -> None:
        """供应商传输条目只使用传入的密钥快照，不额外轮询或补充模型字段。"""
        provider = APIProviderSection(
            name="offline", client_type="openai", base_url="https://offline.invalid/v1",
            api_key=["first", "second"], timeout=7,
        )
        params = {"trust_env": False}
        entry = provider.build_transport_entry(key="", extra_params=params)
        assert entry == {
            "api_provider": "offline", "client_type": "openai", "base_url": "https://offline.invalid/v1",
            "api_key": "", "timeout": 7.0, "extra_params": {"trust_env": False},
        }
        assert isinstance(entry["timeout"], float)
        assert entry["extra_params"] is not params
        assert provider.get_api_key() == "first"

    def test_provider_supports_anthropic_client_type(self):
        """测试 provider 支持 anthropic 客户端类型。"""
        provider = APIProviderSection(
            name="anthropic",
            base_url="https://api.anthropic.com/v1",
            api_key="sk-ant-test",
            client_type="anthropic",
        )

        assert provider.client_type == "anthropic"


class TestModelInfoSection:
    """测试 ModelInfoSection 配置节。"""

    def test_create_model_info(self):
        """测试创建模型信息配置。"""
        model = ModelInfoSection(
            model_identifier="gpt-4",
            name="gpt4",
            api_provider="openai",
            price_in=0.03,
            price_out=0.06,
        )

        assert model.model_identifier == "gpt-4"
        assert model.name == "gpt4"
        assert model.api_provider == "openai"
        assert model.price_in == 0.03
        assert model.price_out == 0.06
        assert model.force_stream_mode is False
        assert model.anti_truncation is False

    def test_model_with_extra_params(self):
        """测试带额外参数的模型配置。"""
        model = ModelInfoSection(
            model_identifier="claude-3-opus",
            name="claude_opus",
            api_provider="anthropic",
            extra_params={"temperature": 1.0, "top_p": 0.9},
        )

        assert model.extra_params == {"temperature": 1.0, "top_p": 0.9}

    def test_model_force_stream_mode(self):
        """测试强制流式输出模式。"""
        model = ModelInfoSection(
            model_identifier="test",
            name="test_model",
            api_provider="test",
            force_stream_mode=True,
        )

        assert model.force_stream_mode is True

    def test_model_anti_truncation(self):
        """测试反截断功能。"""
        model = ModelInfoSection(
            model_identifier="test",
            name="test_model",
            api_provider="test",
            anti_truncation=True,
        )

        assert model.anti_truncation is True


class TestTaskConfigSection:
    """测试 TaskConfigSection 配置节。"""

    def test_create_task_config(self):
        """测试创建任务配置。"""
        task = TaskConfigSection(
            model_list=["gpt-4", "claude-3"],
            max_tokens=2000,
            temperature=0.8,
        )
        """测试使用默认值的任务配置。"""
        task = TaskConfigSection(model_list=["gpt-4"])

        assert task.max_tokens == 800
        assert task.temperature == 0.7
        assert task.concurrency_count == 1

    def test_task_for_embedding(self):
        """测试嵌入任务配置。"""
        task = TaskConfigSection(
            model_list=["text-embedding-3"],
            embedding_dimension=1536,
        )

        assert task.embedding_dimension == 1536


class TestModelTasksSection:
    """测试 ModelTasksSection 配置集合。"""

    def test_default_tasks(self):
        """测试默认任务配置。"""
        tasks = ModelTasksSection()

        assert hasattr(tasks, "utils")
        assert hasattr(tasks, "utils_small")
        assert hasattr(tasks, "actor")
        assert hasattr(tasks, "sub_actor")
        assert hasattr(tasks, "vlm")
        assert hasattr(tasks, "voice")
        assert hasattr(tasks, "tool_use")

    def test_get_existing_task(self):
        """测试获取存在的任务。"""
        tasks = ModelTasksSection()
        tasks.utils = TaskConfigSection(model_list=["gpt-4"])

        task = tasks.get_task("utils")
        assert task.model_list == ["gpt-4"]

    def test_get_nonexistent_task_raises(self):
        """测试获取不存在的任务抛出异常。"""
        tasks = ModelTasksSection()

        with pytest.raises(ValueError, match="任务 'nonexistent' 未找到对应的配置"):
            tasks.get_task("nonexistent")

    def test_get_none_task_raises(self):
        """测试获取 None 任务抛出异常。"""
        tasks = ModelTasksSection()
        object.__setattr__(tasks, "utils", None)

        with pytest.raises(ValueError, match="任务 'utils' 未配置"):
            tasks.get_task("utils")


class TestModelConfig:
    """测试 ModelConfig 主配置类。"""

    def test_create_empty_config(self):
        """测试创建空配置。"""
        config = ModelConfig()

        assert len(config.api_providers) == 1
        assert config.api_providers[0].name == "SiliconFlow"
        assert len(config.models) == 5
        assert config.models[0].api_provider == "SiliconFlow"
        assert isinstance(config.model_tasks, ModelTasksSection)

    def test_create_config_with_providers(self):
        """测试创建带提供商的配置。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
                APIProviderSection(
                    name="anthropic",
                    base_url="https://api.anthropic.com/v1",
                    api_key="sk-ant-test",
                ),
            ]
        )

        assert len(config.api_providers) == 2

    def test_create_config_with_models(self):
        """测试创建带模型的配置。"""
        config = ModelConfig(
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                ),
                ModelInfoSection(
                    model_identifier="claude-3-opus",
                    name="claude_opus",
                    api_provider="anthropic",
                ),
            ]
        )

        assert len(config.models) == 2

    def test_build_cache_dicts(self):
        """测试构建缓存字典。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
            ],
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                ),
            ],
        )

        config._build_cache_dicts()

        assert "openai" in config._api_providers_dict # type: ignore
        assert "gpt4" in config._models_dict # type: ignore

    def test_get_provider(self):
        """测试获取提供商。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
            ],
        )

        provider = config.get_provider("openai")
        assert provider.name == "openai"
        assert provider.base_url == "https://api.openai.com/v1"

    def test_get_nonexistent_provider_raises(self):
        """测试获取不存在的提供商抛出异常。"""
        config = ModelConfig()

        with pytest.raises(KeyError, match="API 提供商 'nonexistent' 未找到"):
            config.get_provider("nonexistent")

    def test_get_model(self):
        """测试获取模型。"""
        config = ModelConfig(
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                ),
            ],
        )

        model = config.get_model("gpt4")
        assert model.name == "gpt4"
        assert model.model_identifier == "gpt-4"

    def test_get_nonexistent_model_raises(self):
        """测试获取不存在的模型抛出异常。"""
        config = ModelConfig()

        with pytest.raises(KeyError, match="模型 'nonexistent' 未找到"):
            config.get_model("nonexistent")

    def test_model_tasks_allow_custom_task(self):
        """测试 model_tasks 允许用户自定义任务。"""
        config = ModelConfig.model_validate(
            {
                "model_tasks": {
                    "custom_task": {
                        "model_list": ["siliconflow-deepseek-ai/DeepSeek-V3.2"],
                        "max_tokens": 1234,
                        "temperature": 0.2,
                    }
                }
            }
        )

        task = config.model_tasks.get_task("custom_task")
        assert isinstance(task, TaskConfigSection)
        assert task.model_list == ["siliconflow-deepseek-ai/DeepSeek-V3.2"]
        assert task.max_tokens == 1234
        assert task.temperature == 0.2

    def test_api_providers_dict_property(self):
        """测试 api_providers_dict 属性。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
            ],
        )

        providers = config.api_providers_dict
        assert "openai" in providers
        assert providers["openai"].name == "openai"

    def test_models_dict_property(self):
        """测试 models_dict 属性。"""
        config = ModelConfig(
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                ),
            ],
        )

        models = config.models_dict
        assert "gpt4" in models
        assert models["gpt4"].name == "gpt4"

    def test_task_and_single_model_share_effective_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一模型在两个入口使用相同规则，批内只取一次全局配置，密钥逐条轮询。

        Args:
            monkeypatch: 提供带代理策略的内存核心配置。
        """
        from types import SimpleNamespace
        from unittest.mock import Mock

        defaults = Mock(return_value=SimpleNamespace(
            advanced=SimpleNamespace(force_sync_http=True, trust_env=True),
        ))
        monkeypatch.setattr("src.core.config.get_core_config", defaults)
        provider = APIProviderSection(name="local", api_key=["first", "second", "third"])
        first = ModelInfoSection(
            name="a", model_identifier="model-a", api_provider="local", price_in=3.0,
            cache_hit_price_in=0.0, extra_params={"trust_env": False},
        )
        second = ModelInfoSection(name="b", model_identifier="model-b", api_provider="local", price_in=1.5)
        config = ModelConfig(api_providers=[provider], models=[first, second])
        config.model_tasks.utils = TaskConfigSection(model_list=["a", "b"], temperature=0.2, max_tokens=32)

        a, b = config.get_task("utils")
        defaults.assert_called_once_with()
        assert (a["api_key"], b["api_key"]) == ("first", "second")
        assert (a["cache_hit_price_in"], b["cache_hit_price_in"]) == (0.0, 1.5)
        assert a["extra_params"] == {"force_sync_http": True, "trust_env": False}
        assert b["extra_params"] == {"force_sync_http": True, "trust_env": True}
        single, = config.get_model_set_by_name("a", temperature=0.2, max_tokens=32)
        assert (a["_config_name"], b["_config_name"]) == ("a", "b")
        assert "_config_name" not in single
        assert {**single, "_config_name": "a"} == {**a, "api_key": "third"}
        explicit, = config.get_model_set_by_name("a", temperature=0.0, max_tokens=0)
        assert (explicit["temperature"], explicit["max_tokens"]) == (0.0, 0)
        implicit, = config.get_model_set_by_name("a")
        assert (implicit["temperature"], implicit["max_tokens"]) == (0.7, 800)
        assert first.extra_params == {"trust_env": False}

    def test_empty_task_needs_no_global_policy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """空任务没有待调度条目，即使配置了策略参数也不依赖全局配置。

        Args:
            monkeypatch: 记录是否尝试读取全局配置。
        """
        from unittest.mock import Mock

        defaults = Mock(side_effect=RuntimeError("未初始化全局配置"))
        monkeypatch.setattr("src.core.config.get_core_config", defaults)
        config = ModelConfig()
        config.model_tasks.utils = TaskConfigSection(model_list=[], policy_params={"weights": {"a": 1}})
        assert config.get_task("utils") == []
        defaults.assert_not_called()

    def test_inherited_policy_uses_task_snapshot_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """任务策略和传输参数共用一次配置读取，不影响单模型查询。

        Args:
            monkeypatch: 注入内存中的全局加权轮询策略和传输配置。
        """
        from types import SimpleNamespace
        from unittest.mock import Mock

        defaults = Mock(return_value=SimpleNamespace(
            advanced=SimpleNamespace(force_sync_http=False, trust_env=True),
            llm=SimpleNamespace(default_policy="weighted_round_robin"),
        ))
        monkeypatch.setattr("src.core.config.get_core_config", defaults)
        config = ModelConfig(
            api_providers=[APIProviderSection(name="local", api_key=["first", "second", "third"])],
            models=[ModelInfoSection(name=name, model_identifier=f"model-{name}", api_provider="local")
                    for name in ("a", "b")],
        )
        params = {"weights": {"a": 2, "b": 1}}
        config.model_tasks.utils = TaskConfigSection(model_list=["a", "b"], policy_params=params)

        a, b = config.get_task("utils")
        defaults.assert_called_once_with()
        assert a["_policy_name"] == b["_policy_name"] == "weighted_round_robin"
        assert a["_policy_params"] == b["_policy_params"] == params
        assert a["_policy_params"] is not b["_policy_params"]
        assert (a["api_key"], b["api_key"]) == ("first", "second")
        single, = config.get_model_set_by_name("a")
        assert single["api_key"] == "third"
        assert not {"_config_name", "_policy_name", "_policy_params"}.intersection(single)

    @pytest.mark.parametrize("by_task", [True, False])
    def test_invalid_overrides_do_not_rotate_key(self, by_task: bool) -> None:
        """模型参数合并失败时不占用下一次请求的密钥。

        Args:
            by_task: 为真时通过任务构造模型条目，否则按模型名构造。
        """
        provider = APIProviderSection(name="local", api_key=["first", "second"])
        model = ModelInfoSection(name="a", model_identifier="model-a", api_provider="local")
        config = ModelConfig(api_providers=[provider], models=[model])
        config.model_tasks.utils = TaskConfigSection(model_list=["a"])
        # 模拟配置加载后被破坏的内存条目，绕过配置节的类型校验。
        object.__setattr__(config.get_model("a"), "extra_params", None)
        with pytest.raises(TypeError):
            if by_task:
                config.get_task("utils")
            else:
                config.get_model_set_by_name("a")
        assert config.get_provider("local").get_api_key() == "first"

    def test_get_task_model_set(self):
        """测试获取任务的 ModelSet。"""

        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                    client_type="openai",
                    max_retry=3,
                    timeout=15,
                    retry_interval=5,
                ),
            ],
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                    price_in=0.03,
                    price_out=0.06,
                    max_context=20000,
                ),
            ],
        )
        # 设置 model_tasks 的 utils 配置
        config.model_tasks.utils = TaskConfigSection(
            model_list=["gpt4"],
            max_tokens=1000,
            temperature=0.5,
        )

        model_set = config.get_task("utils")

        assert isinstance(model_set, list)
        assert len(model_set) == 1

        entry = model_set[0]
        assert entry["api_provider"] == "openai"
        assert entry["base_url"] == "https://api.openai.com/v1"
        assert entry["model_identifier"] == "gpt-4"
        assert entry["api_key"] == "sk-test"
        assert entry["client_type"] == "openai"
        assert entry["max_retry"] == 3
        assert entry["timeout"] == 15.0
        assert entry["retry_interval"] == 5.0
        assert entry["price_in"] == 0.03
        assert entry["price_out"] == 0.06
        assert entry["temperature"] == 0.5
        assert entry["max_tokens"] == 1000
        assert entry["max_context"] == 20000
        assert entry["tool_call_compat"] is False
        assert entry["force_stream_mode"] is False

    def test_get_task_model_set_with_force_stream_mode(self):
        """测试任务 ModelSet 传递模型级强制流式配置。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
            ],
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                    force_stream_mode=True,
                ),
            ],
        )
        config.model_tasks.utils = TaskConfigSection(model_list=["gpt4"])

        model_set = config.get_task("utils")

        assert model_set[0]["force_stream_mode"] is True

    def test_get_model_set_by_name_with_force_stream_mode(self):
        """测试按模型名获取 ModelSet 时传递强制流式配置。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
            ],
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                    force_stream_mode=True,
                ),
            ],
        )

        model_set = config.get_model_set_by_name("gpt4")

        assert model_set[0]["force_stream_mode"] is True

    def test_get_task_model_set_with_custom_context_and_compat_fields(self):
        """测试模型集支持模型级 max_context/tool_call_compat，预留参数存于 extra_params。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
            ],
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                    max_context=16384,
                    tool_call_compat=True,
                    extra_params={"context_reserve_ratio": 0.2, "context_reserve_tokens": 512},
                ),
            ],
        )
        config.model_tasks.utils = TaskConfigSection(
            model_list=["gpt4"],
            max_tokens=1000,
            temperature=0.5,
        )

        model_set = config.get_task("utils")
        entry = model_set[0]
        assert entry["max_context"] == 16384
        assert entry["tool_call_compat"] is True
        assert entry["extra_params"]["context_reserve_ratio"] == 0.2
        assert entry["extra_params"]["context_reserve_tokens"] == 512

    def test_get_task_with_multiple_models(self):
        """测试获取包含多个模型的任务。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key=["key1", "key2"],
                ),
                APIProviderSection(
                    name="anthropic",
                    base_url="https://api.anthropic.com/v1",
                    api_key="sk-ant-test",
                ),
            ],
            models=[
                ModelInfoSection(
                    model_identifier="gpt-4",
                    name="gpt4",
                    api_provider="openai",
                ),
                ModelInfoSection(
                    model_identifier="claude-3-opus",
                    name="claude_opus",
                    api_provider="anthropic",
                ),
            ],
        )
        config.model_tasks.actor = TaskConfigSection(
            model_list=["gpt4", "claude_opus"],
        )

        model_set = config.get_task("actor")

        assert len(model_set) == 2
        assert model_set[0]["model_identifier"] == "gpt-4"
        assert model_set[1]["model_identifier"] == "claude-3-opus"

    def test_get_task_nonexistent_raises(self):
        """测试获取不存在的任务抛出异常。"""
        config = ModelConfig()

        with pytest.raises(ValueError, match="任务 'nonexistent' 未找到对应的配置"):
            config.get_task("nonexistent")

    def test_model_post_init_builds_cache(self):
        """测试模型后初始化构建缓存。"""
        config = ModelConfig(
            api_providers=[
                APIProviderSection(
                    name="openai",
                    base_url="https://api.openai.com/v1",
                    api_key="sk-test",
                ),
            ],
        )

        # model_post_init 应该被自动调用
        assert config._api_providers_dict is not None
        assert "openai" in config._api_providers_dict


class TestGlobalModelConfig:
    """测试全局模型配置管理。"""

    def test_init_model_config_default(self, temp_dir: Path):
        """测试使用默认配置初始化。"""
        # 清除全局配置
        import src.core.config.model_config as model_config_module

        model_config_module._global_model_config = None

        config_path = temp_dir / "models.toml"
        config = init_model_config(str(config_path))
        assert config is not None
        assert isinstance(config, ModelConfig)

    def test_init_model_config_from_file(self, temp_dir: Path):
        """测试从文件加载配置。"""
        # 保存原状态
        import src.core.config.model_config as model_config_module
        original_config = model_config_module._global_model_config
        model_config_module._global_model_config = None

        try:
            config_file = temp_dir / "models.toml"
            config_file.write_text(
                """
[[api_providers]]
name = "openai"
base_url = "https://api.openai.com/v1"
api_key = "sk-test"

[[models]]
model_identifier = "gpt-4"
name = "gpt4"
api_provider = "openai"

[model_tasks.utils]
model_list = ["gpt4"]
max_tokens = 1000
"""
            )

            config = init_model_config(str(config_file))
            assert len(config.api_providers) == 1
            assert config.api_providers[0].name == "openai"
        finally:
            # 恢复原状态
            model_config_module._global_model_config = original_config

    def test_init_model_config_preserves_custom_task_and_backfills_builtin(
        self, temp_dir: Path
    ):
        """启动自动更新时保留自定义 task，并补齐缺失的内置 task。"""
        import src.core.config.model_config as model_config_module
        original_config = model_config_module._global_model_config
        model_config_module._global_model_config = None

        try:
            config_file = temp_dir / "models.toml"
            config_file.write_text(
                """
[[api_providers]]
name = "openai"
base_url = "https://api.openai.com/v1"
api_key = "sk-test"

[[models]]
model_identifier = "gpt-4"
name = "gpt4"
api_provider = "openai"

[model_tasks.utils]
model_list = ["gpt4"]
max_tokens = 1000

[model_tasks.custom_task]
model_list = ["gpt4"]
max_tokens = 321
temperature = 0.4
"""
            )

            config = init_model_config(str(config_file))
            custom_task = config.model_tasks.get_task("custom_task")
            assert custom_task.model_list == ["gpt4"]
            assert custom_task.max_tokens == 321
            assert custom_task.temperature == 0.4

            assert config.model_tasks.get_task("embedding") is not None

            rendered = config_file.read_text(encoding="utf-8")
            assert "[model_tasks.custom_task]" in rendered
            assert "[model_tasks.embedding]" in rendered
        finally:
            model_config_module._global_model_config = original_config

    def test_get_model_config_before_init_raises(self):
        """测试未初始化时获取配置抛出异常。"""
        import src.core.config.model_config as model_config_module
        original_config = model_config_module._global_model_config
        model_config_module._global_model_config = None

        try:
            with pytest.raises(RuntimeError, match="Model config not initialized"):
                get_model_config()
        finally:
            model_config_module._global_model_config = original_config

    def test_get_model_config_after_init(self, temp_dir: Path):
        """测试初始化后获取配置。"""
        import src.core.config.model_config as model_config_module
        original_config = model_config_module._global_model_config
        model_config_module._global_model_config = None

        try:
            config_path = temp_dir / "models.toml"
            init_model_config(str(config_path))
            config = get_model_config()

            assert isinstance(config, ModelConfig)
        finally:
            model_config_module._global_model_config = original_config

    def test_init_model_config_multiple_times(self, temp_dir: Path):
        """测试多次初始化更新配置。"""
        import src.core.config.model_config as model_config_module
        original_config = model_config_module._global_model_config
        model_config_module._global_model_config = None

        try:
            # 第一次初始化
            config_path = temp_dir / "models.toml"
            init_model_config(str(config_path))
            # 第二次初始化会更新全局配置
            config2 = init_model_config(str(config_path))

            # 第二次应该返回新创建的实例（因为重新初始化了）
            assert config2 is not None
            assert isinstance(config2, ModelConfig)
            # get_model_config 应该返回第二次初始化的实例
            config3 = get_model_config()
            assert config3 is config2
        finally:
            model_config_module._global_model_config = original_config
