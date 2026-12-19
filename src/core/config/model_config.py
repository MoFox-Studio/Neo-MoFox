"""Model 配置模块

定义 LLM 模型相关的配置项，包括 API 提供商、模型信息和任务配置。

使用示例：
    ```python
    from src.core.config.model_config import init_model_config, get_model_config

    # 初始化配置
    init_model_config("config/models.toml")

    # 获取配置
    config = get_model_config()

    # 获取特定任务的模型配置
    task_config = config.model_tasks.replyer
    print(task_config.model_list)
    print(task_config.max_tokens)

    # 获取 API 提供商信息
    provider = config.get_provider("openai")
    api_key = provider.get_api_key()

    # 获取模型信息
    model = config.get_model("gpt-4")
    print(model.price_in)
    ```
"""

from threading import Lock as ThreadLock
from typing import Any, ClassVar, Literal, Self, cast

from pydantic import ConfigDict, model_validator
from src.kernel.config import ConfigBase, SectionBase, config_section, Field
from src.kernel.llm.policy import (
    PolicyParams,
    validate_policy_params,
)
from src.kernel.llm.types import ModelSet

# ==============================================================================
# API Provider Configuration
# ==============================================================================


@config_section("api_providers")
class APIProviderSection(SectionBase):
    """API 提供商配置节

    定义单个 API 提供商的配置信息。
    """

    name: str = Field(
        default="SiliconFlow",
        description="API提供商名称（如 openai、azure、gemini 等）",
    )
    base_url: str = Field(
        default="https://api.siliconflow.cn/v1",
        description="API 基础 URL",
    )
    api_key: str | list[str] = Field(
        default="your-siliconflow-api-key-here",
        description="API 密钥，支持单个密钥或密钥列表轮询",
    )
    client_type: Literal[
        "openai", "openai_response", "anthropic", "gemini", "aiohttp_gemini", "bedrock"
    ] = Field(
        default="openai",
        description="客户端类型（openai/openai_response/anthropic/gemini/bedrock 等）",
    )
    max_retry: int = Field(
        default=2,
        description="最大重试次数",
    )
    timeout: int = Field(
        default=30,
        description="API 调用超时时长（秒）",
    )
    retry_interval: int = Field(
        default=10,
        description="重试间隔时间（秒）",
    )

    # 私有属性，用于密钥轮询
    _api_key_lock: "ThreadLock | None" = None
    _api_key_index: int = 0

    def model_post_init(self, __context: Any) -> None:
        """初始化后处理"""
        super().model_post_init(__context)
        self._api_key_lock = ThreadLock()
        self._api_key_index = 0

    def get_api_key(self) -> str:
        """获取 API 密钥（支持轮询）

        Returns:
            str: API 密钥

        Raises:
            ValueError: 如果密钥列表为空
        """
        if self._api_key_lock is None:
            self._api_key_lock = ThreadLock()

        with self._api_key_lock:
            if isinstance(self.api_key, str):
                return self.api_key
            if not self.api_key:
                raise ValueError("API密钥列表为空")
            key = self.api_key[self._api_key_index]
            self._api_key_index = (self._api_key_index + 1) % len(self.api_key)
            return key


# ==============================================================================
# Model Information Configuration
# ==============================================================================


@config_section("models")
class ModelInfoSection(SectionBase):
    """模型信息配置节

    定义单个模型的详细信息。
    """

    model_identifier: str = Field(
        ...,
        description="模型标识符（用于 API 调用）",
    )
    name: str = Field(
        ...,
        description="模型名称（用于内部调用）",
    )
    api_provider: str = Field(
        ...,
        description="所属 API 提供商名称",
    )
    price_in: float = Field(
        default=0.0,
        description="每百万 token 输入价格",
    )
    cache_hit_price_in: float | None = Field(
        default=None,
        description="每百万 token 缓存命中输入价格；未配置时回退到 price_in",
    )
    price_out: float = Field(
        default=0.0,
        description="每百万 token 输出价格",
    )
    force_stream_mode: bool = Field(
        default=False,
        description="是否强制使用流式输出模式",
    )
    max_context: int = Field(
        default=131072,
        description="模型最大输入上下文 token 数",
    )
    tool_call_compat: bool = Field(
        default=False,
        description="是否启用 Tool Call 兼容模式（模型不支持原生工具调用时使用）",
    )
    extra_params: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "额外参数（用于 API 调用时的额外配置）。"
            "支持三个特殊键：headers（注入 HTTP 请求头，dict[str,str]）、"
            "query（注入 URL 查询参数，dict）、body（合并到请求体字段，dict）；"
            "其余键按原透传逻辑处理"
        ),
    )
    anti_truncation: bool = Field(
        default=False,
        description="是否启用反截断功能",
    )


# ==============================================================================
# Task Configuration
# ==============================================================================


def _validate_task_policy(
    policy_name: str,
    raw_params: dict[str, Any],
    model_list: list[str],
) -> PolicyParams:
    """校验任务策略参数，并检查权重模型名是否命中 model_list。"""
    params = validate_policy_params(policy_name, raw_params)
    weights = getattr(params, "weights", None)
    if policy_name == "weighted_round_robin" and weights and model_list:
        config_names = set(model_list)
        if not any(name in config_names for name in weights):
            raise ValueError(
                "weighted_round_robin 的 weights 中没有任何模型配置名命中当前 "
                f"任务的 model_list（weights keys = {sorted(weights)}，"
                f"model_list = {sorted(config_names)}）；请检查模型名拼写"
            )
    return params


@config_section("tasks")
class TaskConfigSection(SectionBase):
    """任务配置节

    定义单个任务的模型配置参数。
    """

    model_list: list[str] = Field(
        default_factory=list,
        description="任务使用的模型列表（模型名称）",
    )
    policy: str = Field(
        default="",
        description="任务级调度策略名称（load_balanced/round_robin/weighted_round_robin），留空时使用 core.toml [llm].default_policy",
    )
    policy_params: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "策略参数字典，按所选策略的 Pydantic 参数模型校验。"
            "未配置 policy 时，参数跟随 core.toml [llm].default_policy 对应的策略。"
            "TOML 示例："
            "[model_tasks.replyer]\n"
            "model_list = [\"glm-4.6\", \"deepseek-v3\"]\n"
            "policy = \"weighted_round_robin\"\n"
            "policy_params = { weights = { \"glm-4.6\" = 2, \"deepseek-v3\" = 1 } }"
            "  # glm-4.6 与 deepseek-v3 按 2:1 轮询"
        ),
    )
    max_tokens: int = Field(
        default=800,
        description="任务最大输出 token 数",
    )
    temperature: float = Field(
        default=0.7,
        description="模型温度参数",
    )
    concurrency_count: int = Field(
        default=1,
        description="并发请求数量",
    )
    embedding_dimension: int | None = Field(
        default=None,
        description="嵌入模型输出向量维度",
    )

    @model_validator(mode="after")
    def _validate_policy_config(self) -> Self:
        """显式配置 policy 时，在配置加载阶段校验参数。"""
        if self.policy:
            _validate_task_policy(self.policy, self.policy_params, self.model_list)
        return self


# ==============================================================================
# Model Tasks Configuration
# ==============================================================================


class ModelTasksSection(SectionBase):
    """模型任务配置集合

    包含所有预定义任务的配置，同时允许用户添加自定义任务。
    """

    model_config = ConfigDict(extra="allow")
    __config_extra_section_model__: ClassVar[type[SectionBase]] = TaskConfigSection

    # ========== 核心对话任务 ==========
    utils: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["deepSeek-v4-flash"]),
        description="工具模型配置",
    )
    utils_small: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["qwen3.5-4b"]),
        description="轻量工具模型配置",
    )
    actor: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["deepSeek-v4-flash"]),
        description="动作器模型配置",
    )
    sub_actor: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["qwen3.5-4b"]),
        description="副动作器模型配置",
    )

    # ========== 多模态任务 ==========
    vlm: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["qwen3.6-35b-a3b"]),
        description="图像识别模型",
    )
    voice: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["sensevoice-small"]),
        description="语音识别模型",
    )
    video: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["qwen3.6-35b-a3b"]),
        description="视频分析模型配置",
    )
    tool_use: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(model_list=["deepSeek-v4-flash"]),
        description="工具调用模型，需要使用支持工具调用的模型",
    )
    embedding: TaskConfigSection = Field(
        default_factory=lambda: TaskConfigSection(
            model_list=["bge-m3"], embedding_dimension=1024
        ),
        description="嵌入模型配置",
    )

    def get_task(self, task_name: str) -> TaskConfigSection:
        """获取指定任务的配置

        Args:
            task_name: 任务名称

        Returns:
            TaskConfigSection: 任务配置

        Raises:
            ValueError: 如果任务未找到、未配置，或策略参数校验失败
        """
        if hasattr(self, task_name):
            config = getattr(self, task_name)
            if config is None:
                raise ValueError(f"任务 '{task_name}' 未配置")
            if isinstance(config, TaskConfigSection):
                return config
            if isinstance(config, dict):
                return TaskConfigSection.model_validate(config)
        raise ValueError(f"任务 '{task_name}' 未找到对应的配置")


# ==============================================================================
# Main Model Configuration
# ==============================================================================


class ModelConfig(ConfigBase):
    """模型配置类

    定义 LLM 模型相关的所有配置，包括 API 提供商、模型信息和任务配置。
    """

    # ========== API 提供商配置 ==========
    api_providers: list[APIProviderSection] = Field(
        default_factory=lambda: [
            APIProviderSection(
                name="SiliconFlow",
                base_url="https://api.siliconflow.cn/v1",
                api_key="your-siliconflow-api-key-here",
                client_type="openai",
                max_retry=2,
                timeout=30,
                retry_interval=10,
            ),
        ],
        description="API 提供商列表",
    )

    # ========== 模型信息配置 ==========
    models: list[ModelInfoSection] = Field(
        default_factory=lambda: [
            ModelInfoSection(
                name="deepSeek-v4-flash",
                model_identifier="deepseek-ai/DeepSeek-V4-Flash",
                api_provider="SiliconFlow",
                price_in=1.0,
                price_out=2.0,
                cache_hit_price_in=0.020,
            ),
            ModelInfoSection(
                name="qwen3.5-4b",
                model_identifier="Qwen/Qwen3.5-4B",
                api_provider="SiliconFlow",
                price_in=0.0,
                price_out=0.0,
                extra_params={"enable_thinking": False},
            ),
            ModelInfoSection(
                name="qwen3.6-35b-a3b",
                model_identifier="Qwen/Qwen3.6-35B-A3B",
                api_provider="SiliconFlow",
                price_in=0.4,
                price_out=1.6,
            ),
            ModelInfoSection(
                name="sensevoice-small",
                model_identifier="FunAudioLLM/SenseVoiceSmall",
                api_provider="SiliconFlow",
                price_in=0.0,
                price_out=0.0,
            ),
            ModelInfoSection(
                name="bge-m3",
                model_identifier="BAAI/bge-m3",
                api_provider="SiliconFlow",
                price_in=0.0,
                price_out=0.0,
            ),
        ],
        description="模型信息列表",
    )

    # ========== 任务配置 ==========
    @config_section("model_tasks")
    class ModelTasksConfig(ModelTasksSection):
        """模型任务配置（内嵌类，用于 TOML 节定义）"""

        pass

    model_tasks: ModelTasksConfig = Field(
        default_factory=ModelTasksConfig,
        description="模型任务配置集合",
    )

    # ========== 私有缓存字典 ==========
    _api_providers_dict: dict[str, APIProviderSection] | None = None
    _models_dict: dict[str, ModelInfoSection] | None = None

    def model_post_init(self, __context: Any) -> None:
        """初始化后处理，构建缓存字典"""
        super().model_post_init(__context)
        self._build_cache_dicts()

    def _build_cache_dicts(self) -> None:
        """构建 API 提供商和模型的缓存字典"""
        self._api_providers_dict = {
            provider.name: provider for provider in self.api_providers
        }
        self._models_dict = {model.name: model for model in self.models}

    def get_provider(self, provider_name: str) -> APIProviderSection:
        """获取指定的 API 提供商配置

        Args:
            provider_name: 提供商名称

        Returns:
            APIProviderSection: 提供商配置

        Raises:
            KeyError: 如果提供商未找到
        """
        if self._api_providers_dict is None:
            self._build_cache_dicts()

        if provider_name not in self._api_providers_dict:  # type: ignore
            raise KeyError(f"API 提供商 '{provider_name}' 未找到")
        return self._api_providers_dict[provider_name]  # type: ignore

    def get_model(self, model_name: str) -> ModelInfoSection:
        """获取指定的模型配置

        Args:
            model_name: 模型名称

        Returns:
            ModelInfoSection: 模型配置

        Raises:
            KeyError: 如果模型未找到
        """
        if self._models_dict is None:
            self._build_cache_dicts()

        if model_name not in self._models_dict:  # type: ignore
            raise KeyError(f"模型 '{model_name}' 未找到")
        return self._models_dict[model_name]  # type: ignore

    @property
    def api_providers_dict(self) -> dict[str, APIProviderSection]:
        """获取 API 提供商字典

        Returns:
            dict: 提供商名称到配置的映射
        """
        if self._api_providers_dict is None:
            self._build_cache_dicts()
        return self._api_providers_dict  # type: ignore

    @property
    def models_dict(self) -> dict[str, ModelInfoSection]:
        """获取模型字典

        Returns:
            dict: 模型名称到配置的映射
        """
        if self._models_dict is None:
            self._build_cache_dicts()
        return self._models_dict  # type: ignore

    def get_task(self, task_name: str) -> ModelSet:
        """获取任务的 ModelSet（符合 kernel.llm 要求的格式）

        返回格式符合 kernel.llm.types.ModelEntry 定义，包含完整的模型配置信息。

        Args:
            task_name: 任务名称（如 'replyer', 'utils', 'embedding' 等）

        Returns:
            ModelSet: ModelSet 列表，每个元素包含：
                - api_provider: str - API 提供商名称
                - base_url: str - API 基础 URL
                - model_identifier: str - 模型标识符
                - api_key: str - API 密钥
                - client_type: str - 客户端类型
                - max_retry: int - 最大重试次数
                - timeout: float - 超时时间（秒）
                - retry_interval: float - 重试间隔（秒）
                - price_in: float - 输入价格
                - cache_hit_price_in: float - 缓存命中输入价格
                - price_out: float - 输出价格
                - temperature: float - 温度参数
                - max_tokens: int - 最大 token 数
                - extra_params: dict - 额外参数

        Raises:
            ValueError: 如果任务未找到或未配置
            KeyError: 如果模型或提供商未找到

        Examples:
            ```python
            from src.core.config import get_model_config
            from src.kernel.llm import LLMRequest

            config = get_model_config()
            model_set = config.get_task("replyer")

            # 直接用于 LLMRequest
            request = LLMRequest(model_set=model_set, request_name="chat")
            ```
        """
        # 获取任务配置
        task_config = self.model_tasks.get_task(task_name)

        # 构建 ModelSet
        model_set: list[dict[str, Any]] = []

        global_extra_params: dict[str, Any] = {}
        try:
            from src.core.config import get_core_config

            core_config = get_core_config()
            global_extra_params = {
                "force_sync_http": core_config.advanced.force_sync_http,
                "trust_env": core_config.advanced.trust_env,
            }
        except Exception:
            global_extra_params = {}

        # 任务级策略：显式 policy 已在配置加载阶段校验；只配 policy_params
        # 时继承全局 default_policy，在这里解析后校验并生成规范化 stamp。
        policy_name: str = task_config.policy
        if not policy_name and task_config.policy_params:
            from src.core.config import get_core_config

            policy_name = get_core_config().llm.default_policy
        policy_params: dict[str, Any] = {}
        if policy_name:
            validated_params = _validate_task_policy(
                policy_name, task_config.policy_params, task_config.model_list
            )
            policy_params = validated_params.model_dump(exclude_unset=True)

        for model_name in task_config.model_list:
            # 获取模型信息
            model_info = self.get_model(model_name)

            # 获取提供商信息
            provider = self.get_provider(model_info.api_provider)

            # 构建 ModelEntry 字典
            extra_params = dict(global_extra_params)
            extra_params.update(model_info.extra_params)

            model_entry: dict[str, Any] = {
                "api_provider": provider.name,
                "base_url": provider.base_url,
                "model_identifier": model_info.model_identifier,
                "api_key": provider.get_api_key(),  # 支持密钥轮询
                "client_type": provider.client_type,
                "max_retry": provider.max_retry,
                "timeout": float(provider.timeout),
                "retry_interval": float(provider.retry_interval),
                "price_in": model_info.price_in,
                "cache_hit_price_in": model_info.cache_hit_price_in
                if model_info.cache_hit_price_in is not None
                else model_info.price_in,
                "price_out": model_info.price_out,
                "temperature": task_config.temperature,
                "max_tokens": task_config.max_tokens,
                "max_context": model_info.max_context,
                "tool_call_compat": model_info.tool_call_compat,
                "force_stream_mode": model_info.force_stream_mode,
                "extra_params": extra_params,
                # 模型配置名：策略按此查询 policy_params 中的权重等 per-model 参数
                "_config_name": model_name,
            }

            # 任务级策略 stamp：kernel 侧 resolve_policy 读取并按 Pydantic
            # 参数模型再次校验；这里写入经过校验的规范化参数。
            if policy_name:
                model_entry["_policy_name"] = policy_name
                model_entry["_policy_params"] = dict(policy_params)

            model_set.append(model_entry)

        return cast(ModelSet, model_set)

    def get_model_set_by_name(
        self,
        model_name: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ModelSet:
        """根据模型名称获取 ModelSet

        通过模型内部标识符直接获取可用于 LLMRequest 的 ModelSet，
        无需预先配置任务。所有参数都是可选的，None 时使用合理的默认值。

        Args:
            model_name: 模型名称（config/model.toml 中 models 列表里的 name）
            temperature: 温度参数，None 时使用默认值 0.7
            max_tokens: 最大输出 token 数，None 时使用默认值 800

        Returns:
            ModelSet: 包含单个模型配置的列表

        Raises:
            KeyError: 如果模型或其提供商未找到

        Examples:
            ```python
            from src.core.config import get_model_config
            from src.kernel.llm import LLMRequest

            config = get_model_config()
            model_set = config.get_model_set_by_name("gpt-4")

            request = LLMRequest(model_set=model_set, request_name="chat")
            ```
        """
        # 获取模型信息
        model_info = self.get_model(model_name)

        # 获取提供商信息
        provider = self.get_provider(model_info.api_provider)

        # 获取全局额外参数
        global_extra_params: dict[str, Any] = {}
        try:
            from src.core.config import get_core_config

            core_config = get_core_config()
            global_extra_params = {
                "force_sync_http": core_config.advanced.force_sync_http,
                "trust_env": core_config.advanced.trust_env,
            }
        except Exception:
            global_extra_params = {}

        # 合并额外参数
        extra_params = dict(global_extra_params)
        extra_params.update(model_info.extra_params)

        # 构建 ModelEntry（使用配置中的默认值）
        model_entry: dict[str, Any] = {
            "api_provider": provider.name,
            "base_url": provider.base_url,
            "model_identifier": model_info.model_identifier,
            "api_key": provider.get_api_key(),
            "client_type": provider.client_type,
            "max_retry": provider.max_retry,
            "timeout": float(provider.timeout),
            "retry_interval": float(provider.retry_interval),
            "price_in": model_info.price_in,
            "cache_hit_price_in": model_info.cache_hit_price_in
            if model_info.cache_hit_price_in is not None
            else model_info.price_in,
            "price_out": model_info.price_out,
            "temperature": temperature if temperature is not None else 0.7,
            "max_tokens": max_tokens if max_tokens is not None else 800,
            "max_context": model_info.max_context,
            "tool_call_compat": model_info.tool_call_compat,
            "force_stream_mode": model_info.force_stream_mode,
            "extra_params": extra_params,
        }

        return cast(ModelSet, [model_entry])


# ==============================================================================
# Global Configuration Management
# ==============================================================================


# 全局配置实例（延迟初始化）
_global_model_config: ModelConfig | None = None


def get_model_config() -> ModelConfig:
    """获取全局模型配置实例

    Returns:
        ModelConfig: 模型配置实例

    Raises:
        RuntimeError: 如果配置未初始化
    """
    global _global_model_config
    if _global_model_config is None:
        raise RuntimeError(
            "Model config not initialized. Call init_model_config() first."
        )
    return _global_model_config


def init_model_config(config_path: str) -> ModelConfig:
    """初始化模型配置

    Args:
        config_path: 配置文件路径

    Returns:
        ModelConfig: 模型配置实例

    Examples:
        使用默认配置：
        ```python
        config = init_model_config()
        ```

        从文件加载：
        ```python
        config = init_model_config("config/models.toml")
        ```
    """
    global _global_model_config

    from pathlib import Path

    path = Path(config_path)

    # 确保配置文件存在
    if not path.exists():
        # 确保父目录存在
        path.parent.mkdir(parents=True, exist_ok=True)

        # 创建默认配置文件
        default_config = ModelConfig.default()
        _global_model_config = ModelConfig.model_validate(default_config)

        # 保存默认配置到文件
        from src.kernel.config.core import _render_toml_with_signature

        toml_content = _render_toml_with_signature(ModelConfig, default_config)
        path.write_text(toml_content, encoding="utf-8")

    # 从文件加载配置
    _global_model_config = ModelConfig.load(config_path, auto_update=True)

    return _global_model_config


# ==============================================================================
# Exports
# ==============================================================================


__all__ = [
    # 配置类
    "ModelConfig",
    "APIProviderSection",
    "ModelInfoSection",
    "TaskConfigSection",
    "ModelTasksSection",
    # 全局管理函数
    "get_model_config",
    "init_model_config",
]
