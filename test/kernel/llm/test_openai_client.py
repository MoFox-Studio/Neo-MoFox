"""OpenAI客户端测试。

使用mock来模拟OpenAI SDK，避免依赖真实的API调用。
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from typing import cast, Any

import httpx
import pytest

from src.kernel.llm import (
    Image,
    LLMPayload,
    ReasoningText,
    ROLE,
    Text,
    ToolCall,
    ToolResult,
)


class TestIsDataUrl:
    """测试_is_data_url函数。"""

    def test_data_url_with_png(self):
        """测试PNG data URL。"""
        from src.kernel.llm.model_client.openai_client import _is_data_url

        assert _is_data_url("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA")

    def test_data_url_with_jpeg(self):
        """测试JPEG data URL。"""
        from src.kernel.llm.model_client.openai_client import _is_data_url

        assert _is_data_url("data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD")

    def test_not_data_url(self):
        """测试非data URL。"""
        from src.kernel.llm.model_client.openai_client import _is_data_url

        assert not _is_data_url("https://example.com/image.png")
        assert not _is_data_url("/path/to/image.png")
        assert not _is_data_url("image.png")


class TestImageToDataUrl:
    """测试_image_to_data_url函数。"""

    def test_base64_format(self):
        """测试base64|格式转换。"""
        from src.kernel.llm.model_client.openai_client import _image_to_data_url

        b64_data = "iVBORw0KGgoAAAANSUhEUgAAAAUA"
        result = _image_to_data_url(f"base64|{b64_data}")

        assert result.startswith("data:image/png;base64,")
        assert b64_data in result

    def test_already_data_url(self):
        """测试已经是data URL格式。"""
        from src.kernel.llm.model_client.openai_client import _image_to_data_url

        url = "data:image/png;base64,iVBORw0KGgo"
        result = _image_to_data_url(url)

        assert result == url

    def test_file_not_found(self):
        """测试文件不存在。"""
        from src.kernel.llm.model_client.openai_client import _image_to_data_url

        with pytest.raises(FileNotFoundError, match="Image file not found"):
            _image_to_data_url("/nonexistent/file.png")

    @patch("src.kernel.llm.model_client.openai_client.Path")
    def test_valid_file_path(self, mock_path):
        """测试有效的文件路径。"""
        from src.kernel.llm.model_client.openai_client import _image_to_data_url

        # 创建mock文件
        mock_file = Mock()
        mock_file.exists.return_value = True
        mock_file.is_file.return_value = True
        mock_file.read_bytes.return_value = b"fake_image_data"
        mock_path.return_value = mock_file

        result = _image_to_data_url("/fake/path/image.png")

        assert result.startswith("data:image/png;base64,")
        # 验证base64编码
        assert "fake_image_data" not in result  # 应该被编码


class TestPayloadsToOpenAIMessages:
    """测试_payloads_to_openai_messages函数。"""

    def test_user_text_message(self):
        """测试用户文本消息。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        payloads = [LLMPayload(ROLE.USER, Text("Hello"))]
        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        assert messages[0]["role"] == "user"
        assert messages[0]["content"] == "Hello"
        assert len(tools) == 0

    def test_assistant_message(self):
        """测试助手消息。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        payloads = [LLMPayload(ROLE.ASSISTANT, Text("Hi there"))]
        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        assert messages[0]["role"] == "assistant"
        assert messages[0]["content"] == "Hi there"

    def test_assistant_message_with_reasoning_content(self):
        """测试助手消息会保留 reasoning_content。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        payloads = [
            LLMPayload(ROLE.ASSISTANT, [ReasoningText("先想一下"), Text("再回答")])
        ]
        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        assert len(tools) == 0
        assert messages[0]["role"] == "assistant"
        assert messages[0]["content"] == "再回答"
        assert messages[0]["reasoning_content"] == "先想一下"

    def test_multimodal_content(self):
        """测试多模态内容（文本+图片）。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        payloads = [
            LLMPayload(
                ROLE.USER,
                [Text("What's in this image?"), Image("base64|aGVsbG8=")],
            )
        ]
        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        assert messages[0]["role"] == "user"
        content = messages[0]["content"]
        assert isinstance(content, list)
        assert len(content) == 2
        assert content[0]["type"] == "text"
        assert content[1]["type"] == "image_url"

    def test_tool_payload(self):
        """测试工具定义payload。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        class MockTool:
            """用于验证工具 payload 转换的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "A test tool",
                    "parameters": {"type": "object"},
                }

        payloads = [LLMPayload(ROLE.TOOL, MockTool)]
        messages, tools = _payloads_to_openai_messages(payloads)

        # TOOL payload不应该进入messages
        assert len(messages) == 0
        assert len(tools) == 1
        assert tools[0]["type"] == "function"
        assert tools[0]["function"]["name"] == "test_tool"

    def test_tool_result_payload(self):
        """测试工具结果payload。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        result = ToolResult(value="42", call_id="call_123", name="calculator")
        payloads = [LLMPayload(ROLE.TOOL_RESULT, [result])]

        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        assert messages[0]["role"] == "tool"
        assert messages[0]["content"] == "42"
        assert messages[0]["tool_call_id"] == "call_123"

    def test_tool_result_with_text(self):
        """测试工具结果包含Text。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        payloads = [
            LLMPayload(
                ROLE.TOOL_RESULT,
                [ToolResult(value="result", call_id="call_123"), Text("extra")],
            )
        ]

        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        # 应该使用ToolResult的内容
        assert messages[0]["content"] == "result"

    def test_multiple_tool_results_in_one_payload(self):
        """同一个 TOOL_RESULT payload 内包含多个 ToolResult 时应拆分为多条 tool message。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        payloads = [
            LLMPayload(
                ROLE.TOOL_RESULT,
                [
                    ToolResult(value="a", call_id="call_a"),
                    ToolResult(value="b", call_id="call_b"),
                ],
            )
        ]

        messages, tools = _payloads_to_openai_messages(payloads)

        assert tools == []
        assert len(messages) == 2
        assert messages[0]["role"] == "tool"
        assert messages[0]["tool_call_id"] == "call_a"
        assert messages[0]["content"] == "a"
        assert messages[1]["role"] == "tool"
        assert messages[1]["tool_call_id"] == "call_b"
        assert messages[1]["content"] == "b"

    def test_custom_object_with_to_text(self):
        """测试自定义对象带to_text方法。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages
        from src.kernel.llm.payload.content import Content

        class CustomResult(Content):
            """提供自定义 to_text 方法的测试结果对象。"""

            call_id = "custom_call"

            def to_text(self):
                """返回固定自定义文本。"""
                return "custom result"

        payloads = [LLMPayload(ROLE.TOOL_RESULT, [CustomResult()])]

        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        assert messages[0]["content"] == "custom result"
        assert messages[0]["tool_call_id"] == "custom_call"

    def test_empty_tool_result_content(self):
        """测试空的工具结果内容。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages
        from src.kernel.llm.payload.content import Content

        class BrokenObject(Content):
            """转换文本时抛出异常的测试对象。"""

            def to_text(self):
                """模拟文本转换失败并抛出异常。"""
                raise Exception("Cannot convert")

        payloads = [LLMPayload(ROLE.TOOL_RESULT, [BrokenObject()])]

        messages, tools = _payloads_to_openai_messages(payloads)

        assert len(messages) == 1
        assert messages[0]["content"] == ""

    def test_history_tool_call_ids_are_canonicalized_for_cache_stability(self):
        """验证历史工具调用 ID 规范化以保持缓存前缀稳定。"""
        from src.kernel.llm.model_client.openai_client import _payloads_to_openai_messages

        payloads = [
            LLMPayload(
                ROLE.ASSISTANT,
                [
                    Text("I'll call a tool"),
                    ToolCall(
                        id="provider-random-call-id",
                        name="calculator",
                        args={"a": 1},
                    ),
                ],
            ),
            LLMPayload(
                ROLE.TOOL_RESULT,
                ToolResult(
                    value="42",
                    call_id="provider-random-call-id",
                    name="calculator",
                ),
            ),
        ]

        messages, tools = _payloads_to_openai_messages(payloads)

        assert tools == []
        assert messages[0]["tool_calls"][0]["id"] == "call_0_0"
        assert messages[1]["tool_call_id"] == "call_0_0"
        assert messages[1]["tool_call_id"] != "provider-random-call-id"


class TestSchemaNormalization:
    """测试 schema 归一化逻辑。"""

    def test_normalize_array_and_remove_none_default(self):
        """测试补齐 array.items 并移除 default=None。"""
        from src.kernel.llm.model_client.shared import normalize_schema_for_grammar

        schema = {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "default": None,
                }
            },
        }

        normalize_schema_for_grammar(schema)
        tags = schema["properties"]["tags"]
        assert "default" not in tags
        assert tags["items"]["type"] == "string"

    def test_to_openai_tool_normalizes_function_schema(self):
        """测试 _to_openai_tool 会归一化函数参数 schema。"""
        from src.kernel.llm.model_client.openai_client import _to_openai_tool

        class MockTool:
            """用于验证函数 schema 规范化的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回待规范化的测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "desc",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "tags": {
                                "type": "array",
                                "default": None,
                            }
                        },
                    },
                }

        tool = _to_openai_tool(MockTool)
        tags = tool["function"]["parameters"]["properties"]["tags"]
        assert tags["type"] == "array"
        assert tags["items"]["type"] == "string"
        assert "default" not in tags

    def test_to_openai_tool_keeps_existing_reason_schema(self):
        """测试已有 reason 参数时不重复注入。"""
        from src.kernel.llm.model_client.openai_client import _to_openai_tool

        class MockTool:
            """已声明 reason 字段的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回自带 reason 字段的测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "desc",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "reason": {
                                "type": "string",
                                "description": "original reason",
                            },
                            "query": {
                                "type": "string",
                                "description": "query",
                            },
                        },
                        "required": ["query"],
                    },
                }

        tool = _to_openai_tool(MockTool)
        properties = tool["function"]["parameters"]["properties"]
        required = tool["function"]["parameters"]["required"]

        assert properties["reason"]["description"] == "original reason"
        assert required == ["query"]

    def test_to_openai_tool_does_not_inject_reason_when_execute_accepts_it(self):
        """测试 execute 已声明 reason 时不额外注入 schema 参数。"""
        from src.kernel.llm.model_client.openai_client import _to_openai_tool

        class MockTool:
            """execute 已接受 reason 参数的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回不含 reason 字段的测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "desc",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "query",
                            }
                        },
                        "required": ["query"],
                    },
                }

            async def execute(self, query: str, reason: str) -> tuple[bool, str]:
                """接收 query 与 reason 并返回拼接结果。"""
                return True, f"{query}:{reason}"

        tool = _to_openai_tool(MockTool)
        properties = tool["function"]["parameters"]["properties"]
        required = tool["function"]["parameters"]["required"]

        assert "reason" not in properties
        assert "reason" not in required


class TestExtractUsage:
    """测试 usage 统计字段提取。"""

    def test_extract_usage_supports_raw_response_dict(self):
        """测试兼容顶层返回为原始 JSON dict 的响应。"""
        from src.kernel.llm.model_client.openai_client import _extract_usage

        response = {
            "id": "019bdaa55225ef854b320e9b838f77ce",
            "object": "chat.completion",
            "model": "Pro/zai-org/GLM-4.7",
            "usage": {
                "prompt_tokens": 15,
                "completion_tokens": 1540,
                "total_tokens": 1555,
                "completion_tokens_details": {"reasoning_tokens": 1190},
                "prompt_tokens_details": {"cached_tokens": 0},
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": 15,
            },
        }

        result = _extract_usage(response)

        assert result["prompt_tokens"] == 15
        assert result["completion_tokens"] == 1540
        assert result["total_tokens"] == 1555
        assert result["cache_hit_tokens"] == 0
        assert result["cache_miss_tokens"] == 15

    def test_extract_usage_supports_dict_details(self):
        """测试兼容供应商返回 dict 形式的 prompt_tokens_details。"""
        from src.kernel.llm.model_client.openai_client import _extract_usage_from_obj

        usage = {
            "prompt_tokens": 300,
            "completion_tokens": 20,
            "total_tokens": 320,
            "prompt_tokens_details": {"cached_tokens": 120},
        }

        result = _extract_usage_from_obj(usage)

        assert result["prompt_tokens"] == 300
        assert result["completion_tokens"] == 20
        assert result["total_tokens"] == 320
        assert result["cache_hit_tokens"] == 120
        assert result["cache_miss_tokens"] == 180

    def test_extract_usage_supports_input_tokens_details_alias(self):
        """测试兼容 input_tokens_details.cached_tokens 别名。"""
        from src.kernel.llm.model_client.openai_client import _extract_usage_from_obj

        class Usage:
            """模拟包含输入 token 明细别名的 usage 对象。"""

            prompt_tokens = 90
            completion_tokens = 10
            total_tokens = 100
            input_tokens_details = {"cached_tokens": 30}

        result = _extract_usage_from_obj(Usage())

        assert result["cache_hit_tokens"] == 30
        assert result["cache_miss_tokens"] == 60


class TestOpenAIChatClient:
    """测试OpenAIChatClient类。"""

    def test_init(self):
        """测试初始化。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        client = OpenAIChatClient()

        assert client._clients == {}
        assert hasattr(client, "_lock")

    def test_get_loop_key_with_running_loop(self):
        """测试获取事件循环key（有运行中的循环）。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        client = OpenAIChatClient()

        async def test():
            """在运行中的事件循环内读取并校验循环键。"""
            loop_key = client._get_loop_key()
            assert loop_key > 0
            return loop_key

        loop_key = asyncio.run(test())
        assert isinstance(loop_key, int)

    def test_get_loop_key_without_loop(self):
        """测试获取事件循环key（无运行中的循环）。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        client = OpenAIChatClient()

        # 在没有运行循环的情况下调用
        loop_key = client._get_loop_key()
        assert loop_key == 0

    @pytest.mark.asyncio
    async def test_create_non_streaming_response(self):
        """测试非流式响应。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        # 创建mock客户端
        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "Hello, world!"
        mock_completion.choices[0].message.tool_calls = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}  # 清空缓存
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [LLMPayload(ROLE.USER, Text("Hi"))]
        model_set = {
            "api_key": "test-key",
            "base_url": "https://api.test.com",
            "timeout": 30.0,
            "max_tokens": 100,
            "temperature": 0.7,
            "extra_params": {},
        }

        message, tool_calls, stream_iter, reasoning_content, usage = await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        assert message == "Hello, world!"
        assert tool_calls == []
        assert stream_iter is None
        assert reasoning_content is None
        assert usage is not None

    @pytest.mark.asyncio
    async def test_create_with_tool_calls(self):
        """测试包含工具调用的响应。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        # 创建mock工具调用
        mock_tc1 = MagicMock()
        mock_tc1.id = "call_123"
        mock_tc1.function.name = "calculator"
        mock_tc1.function.arguments = '{"a": 1, "b": 2}'

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = None
        mock_completion.choices[0].message.tool_calls = [mock_tc1]

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [LLMPayload(ROLE.USER, Text("Calculate 1+2"))]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {},
        }

        message, tool_calls, stream_iter, reasoning_content, usage = await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        assert message == ""
        assert tool_calls is not None
        assert len(tool_calls) == 1
        assert tool_calls[0]["id"] == "call_123"
        assert tool_calls[0]["name"] == "calculator"
        assert tool_calls[0]["args"] == {"a": 1, "b": 2}
        assert reasoning_content is None
        assert usage is not None
        assert reasoning_content is None

    @pytest.mark.asyncio
    async def test_create_omits_tool_choice_without_tool_payloads(self):
        """测试未传工具 payload 时不会透传 tool_choice。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "Hello, world!"
        mock_completion.choices[0].message.tool_calls = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [LLMPayload(ROLE.USER, Text("Hi"))]
        model_set = {
            "api_key": "test-key",
            "base_url": "https://api.test.com",
            "timeout": 30.0,
            "extra_params": {"tool_choice": "auto"},
        }

        await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        await_args = mock_chat.completions.create.await_args
        assert await_args is not None
        create_kwargs = await_args.kwargs
        assert "tools" not in create_kwargs
        assert "tool_choice" not in create_kwargs

    @pytest.mark.asyncio
    async def test_create_keeps_configured_tool_choice_with_tool_payloads(self):
        """测试传入工具 payload 时保留配置的 tool_choice。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        class MockTool:
            """用于验证保留 tool_choice 配置的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "A test tool",
                    "parameters": {"type": "object"},
                }

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "Hello, world!"
        mock_completion.choices[0].message.tool_calls = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.TOOL, MockTool),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": "https://api.test.com",
            "timeout": 30.0,
            "extra_params": {"tool_choice": "auto"},
        }

        await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        await_args = mock_chat.completions.create.await_args
        assert await_args is not None
        create_kwargs = await_args.kwargs
        assert create_kwargs["tool_choice"] == "auto"
        assert create_kwargs["tools"][0]["function"]["name"] == "test_tool"

    @pytest.mark.asyncio
    async def test_create_invalid_model_set_type(self):
        """测试无效的model_set类型。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        client = OpenAIChatClient()

        with pytest.raises(TypeError, match="OpenAIChatClient 期望 model_set 为单个模型配置 dict"):
            await client.create(
                model_name="gpt-4",
                payloads=[],
                tools=[],
                request_name="test",
                model_set="not_a_dict",  # type: ignore
                stream=False,
            )

    @pytest.mark.asyncio
    async def test_create_missing_api_key(self):
        """测试缺少api_key。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        client = OpenAIChatClient()
        model_set = {"api_key": ""}  # 空api_key

        with pytest.raises(ValueError, match="model.api_key 不能为空"):
            await client.create(
                model_name="gpt-4",
                payloads=[],
                tools=[],
                request_name="test",
                model_set=model_set,
                stream=False,
            )

    @pytest.mark.asyncio
    async def test_create_invalid_extra_params(self):
        """测试无效的extra_params。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": "invalid",  # 不是dict
        }

        with pytest.raises(ValueError, match="model.extra_params 必须是 dict"):
            await client.create(
                model_name="gpt-4",
                payloads=[],
                tools=[],
                request_name="test",
                model_set=model_set,
                stream=False,
            )

    @pytest.mark.asyncio
    async def test_create_with_extra_params(self):
        """测试包含额外参数。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "Response"
        mock_completion.choices[0].message.tool_calls = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [LLMPayload(ROLE.USER, Text("Hi"))]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {"top_p": 0.9, "presence_penalty": 0.1},
        }

        await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        # 验证额外参数被传递
        call_kwargs = mock_chat.completions.create.call_args.kwargs
        assert call_kwargs["top_p"] == 0.9
        assert call_kwargs["presence_penalty"] == 0.1

    @pytest.mark.asyncio
    async def test_create_inject_reasoning_content_for_thinking_tool_calls(self):
        """测试开启 thinking 时为 tool_calls 消息补齐 reasoning_content。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(
                ROLE.ASSISTANT,
                [
                    Text("I'll call a tool"),
                    ToolCall(id="call_1", name="calculator", args={"a": 1}),
                ],
            ),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {
                "enable_thinking": True,
                "reasoning_history_mode": "all",
            },
        }

        await client.create(
            model_name="moonshotai/kimi-k2.5",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        messages = call_kwargs["messages"]
        tool_call_message = messages[1]
        assert tool_call_message["role"] == "assistant"
        assert "tool_calls" in tool_call_message
        assert "reasoning_content" in tool_call_message
        assert tool_call_message["reasoning_content"] == tool_call_message["content"]

    @pytest.mark.asyncio
    async def test_create_backfills_reasoning_content_when_history_already_contains_it(self):
        """测试当上下文中已有 reasoning_content 并开启 all 模式时，会为其他 assistant 历史回填。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.ASSISTANT, [ReasoningText("先思考"), Text("已有思考回复")]),
            LLMPayload(
                ROLE.ASSISTANT,
                [
                    Text("I'll call a tool"),
                    ToolCall(id="call_1", name="calculator", args={"a": 1}),
                ],
            ),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {"reasoning_history_mode": "all"},
        }

        await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        messages = call_kwargs["messages"]
        first_assistant_message = messages[1]
        tool_call_message = messages[2]
        assert first_assistant_message["reasoning_content"] == "先思考"
        assert tool_call_message["role"] == "assistant"
        assert tool_call_message["reasoning_content"] == tool_call_message["content"]

    @pytest.mark.asyncio
    async def test_create_does_not_backfill_reasoning_content_without_reasoning_history(self):
        """测试当历史中没有 reasoning_content 时，不会额外回填。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(
                ROLE.ASSISTANT,
                [
                    Text("I'll call a tool"),
                    ToolCall(id="call_1", name="calculator", args={"a": 1}),
                ],
            ),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {},
        }

        await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        messages = call_kwargs["messages"]
        tool_call_message = messages[1]
        assert tool_call_message["role"] == "assistant"
        assert "reasoning_content" not in tool_call_message

    @pytest.mark.asyncio
    async def test_create_preserves_reasoning_content_from_completion_message(self):
        """测试非流式响应中的 reasoning_content 会被返回。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "最终回答"
        mock_completion.choices[0].message.reasoning_content = "中间思考"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        result = await client.create(
            model_name="moonshotai/kimi-k2.5",
            payloads=[LLMPayload(ROLE.USER, Text("Hi"))],
            tools=[],
            request_name="test",
            model_set={
                "api_key": "test-key",
                "base_url": None,
                "timeout": None,
                "max_tokens": None,
                "temperature": None,
                "extra_params": {"enable_thinking": True},
            },
            stream=False,
        )

        assert result[0] == "最终回答"
        assert result[3] == "中间思考"

    @pytest.mark.asyncio
    async def test_deepseek_tools_do_not_inject_tool_choice(self) -> None:
        """DeepSeek 请求保留工具声明，不额外注入 tool_choice 默认值。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        class MockTool:
            """用于验证 DeepSeek 请求不注入 tool_choice 的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "A test tool",
                    "parameters": {
                        "type": "object",
                        "properties": {"x": {"type": "string"}},
                        "required": ["x"],
                    },
                }

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "Response"
        mock_completion.choices[0].message.tool_calls = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.TOOL, MockTool),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": "https://api.deepseek.com",
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {},
        }

        await client.create(
            model_name="deepseek-ai/deepseek-v3.1",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        assert "tool_choice" not in call_kwargs
        assert call_kwargs["tools"][0]["function"]["name"] == "test_tool"

    @pytest.mark.asyncio
    async def test_other_tools_do_not_inject_tool_choice(self) -> None:
        """其他提供商也保留 SDK/provider 的默认工具选择策略。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        class MockTool:
            """用于验证其他供应商不注入 tool_choice 的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "A test tool",
                    "parameters": {"type": "object"},
                }

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "Response"
        mock_completion.choices[0].message.tool_calls = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.TOOL, MockTool),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {},
        }

        await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        assert "tool_choice" not in call_kwargs
        assert call_kwargs["tools"][0]["function"]["name"] == "test_tool"

    @pytest.mark.asyncio
    async def test_create_with_tool_call_compat_prompt_and_parsing(self):
        """测试 tool_call_compat 模式注入提示词并解析 JSON 返回。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        class MockTool:
            """用于验证 tool_call_compat 提示词注入的计算器测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回计算器测试工具 schema。"""
                return {
                    "name": "calculator",
                    "description": "calc",
                    "parameters": {"type": "object", "properties": {"a": {"type": "number"}}},
                }

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "{'tool_calls':[{'name':'calculator','args':{'a':1}}]}"
        mock_completion.choices[0].message.tool_calls = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("请计算")),
            LLMPayload(ROLE.TOOL, MockTool),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "tool_call_compat": True,
            "extra_params": {},
        }

        message, tool_calls, _, reasoning_content, usage = await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        assert "tools" not in call_kwargs
        assert isinstance(call_kwargs["messages"][-1]["content"], str)
        assert "请只返回一个 JSON 对象" in call_kwargs["messages"][-1]["content"]
        assert "可用工具 schema" in call_kwargs["messages"][-1]["content"]

        assert message == ""
        assert tool_calls is not None
        assert len(tool_calls) == 1
        assert tool_calls[0]["name"] == "calculator"
        assert tool_calls[0]["args"] == {"a": 1}
        assert usage is not None
        assert reasoning_content is None

    @pytest.mark.asyncio
    async def test_stream_iterator_closes_underlying_stream_on_early_stop(self):
        """测试流式响应提前停止消费时会关闭底层流对象。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        class FakeStream:
            """记录关闭状态的最小异步模拟流。"""

            def __init__(self):
                """初始化产出索引与关闭标记。"""
                self._index = 0
                self.closed = False

            def __aiter__(self):
                """返回模拟流自身作为异步迭代器。"""
                return self

            async def __anext__(self):
                """仅产出单个数据块后结束迭代。"""
                if self._index > 0:
                    raise StopAsyncIteration
                self._index += 1

                delta = MagicMock()
                delta.content = "hello"
                delta.tool_calls = None
                delta.function_call = None

                choice = MagicMock()
                choice.delta = delta

                chunk = MagicMock()
                chunk.choices = [choice]
                return chunk

            async def aclose(self):
                """标记底层模拟流已关闭。"""
                self.closed = True

        fake_stream = FakeStream()

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=fake_stream)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [LLMPayload(ROLE.USER, Text("Hi"))]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": 30.0,
            "max_tokens": 100,
            "temperature": 0.7,
            "extra_params": {},
        }

        message, tool_calls, stream_iter, reasoning_content, usage = await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=True,
        )

        assert message is None
        assert tool_calls is None
        assert stream_iter is not None
        assert reasoning_content is None
        assert usage is None

        event = await anext(stream_iter)
        assert event.text_delta == "hello"

        await cast(Any, stream_iter).aclose()
        assert fake_stream.closed is True


class TestThinkingEnabled:
    """测试 _thinking_enabled 对 reasoning 相关参数的识别。"""

    def test_enable_thinking(self):
        """测试 enable_thinking=True 被识别。"""
        from src.kernel.llm.model_client.openai_client import _thinking_enabled

        assert _thinking_enabled({"extra_params": {"enable_thinking": True}}) is True

    def test_reasoning_effort_high(self):
        """测试 reasoning_effort=high 被识别。"""
        from src.kernel.llm.model_client.openai_client import _thinking_enabled

        assert _thinking_enabled({"extra_params": {"reasoning_effort": "high"}}) is True

    def test_reasoning_effort_medium(self):
        """测试 reasoning_effort=medium 被识别。"""
        from src.kernel.llm.model_client.openai_client import _thinking_enabled

        assert _thinking_enabled({"extra_params": {"reasoning_effort": "medium"}}) is True

    def test_reasoning_effort_none(self):
        """测试 reasoning_effort=none 不开启 thinking。"""
        from src.kernel.llm.model_client.openai_client import _thinking_enabled

        assert _thinking_enabled({"extra_params": {"reasoning_effort": "none"}}) is False

    def test_reasoning_dict_effort(self):
        """测试 reasoning.effort 被识别。"""
        from src.kernel.llm.model_client.openai_client import _thinking_enabled

        assert _thinking_enabled({"extra_params": {"reasoning": {"effort": "high"}}}) is True

    def test_no_extra_params(self):
        """测试无额外参数时默认不开启。"""
        from src.kernel.llm.model_client.openai_client import _thinking_enabled

        assert _thinking_enabled({}) is False


class TestReasoningHistoryMode:
    """测试 reasoning_history_mode 对 reasoning_content 历史字段的控制。"""

    @pytest.mark.asyncio
    async def test_default_mode_strips_reasoning_content(self):
        """默认 none 模式下应移除 assistant 历史中的 reasoning_content。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.ASSISTANT, [ReasoningText("think"), Text("answer")]),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "timeout": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {},
        }

        await client.create(
            model_name="gpt-4",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        messages = call_kwargs["messages"]
        assert messages[1]["role"] == "assistant"
        assert "reasoning_content" not in messages[1]

    @pytest.mark.asyncio
    async def test_all_mode_keeps_and_backfills_reasoning_content(self):
        """all 模式下应保留并回填 assistant 历史的 reasoning_content。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.ASSISTANT, [ReasoningText("think"), Text("answer")]),
            LLMPayload(ROLE.ASSISTANT, [Text("plain")]),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {"reasoning_history_mode": "all"},
        }

        await client.create(
            model_name="kimi-k2",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        messages = call_kwargs["messages"]
        assert messages[1]["role"] == "assistant"
        assert messages[1]["reasoning_content"] == "think"
        assert messages[2]["role"] == "assistant"
        assert messages[2]["reasoning_content"] == "plain"

    @pytest.mark.asyncio
    async def test_default_mode_sends_reasoning_when_tools_present(self):
        """未配置时默认 on_tool，在请求携带 tools 时保留并回填 reasoning_content。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        class MockTool:
            """用于验证默认思考历史回传模式的测试工具。"""

            @classmethod
            def to_schema(cls):
                """返回测试工具 schema。"""
                return {
                    "name": "test_tool",
                    "description": "A test tool",
                    "parameters": {"type": "object"},
                }

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.TOOL, MockTool),
            LLMPayload(ROLE.ASSISTANT, [ReasoningText("think"), Text("answer")]),
            LLMPayload(ROLE.ASSISTANT, [Text("plain")]),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {},
        }

        await client.create(
            model_name="deepseek-chat",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        assert "tools" in call_kwargs
        messages = call_kwargs["messages"]
        assert messages[1]["reasoning_content"] == "think"
        # 缺失字段的 assistant 历史在带 tools 时统一回填
        assert messages[2]["reasoning_content"] == "plain"

    @pytest.mark.asyncio
    async def test_on_tool_mode_strips_reasoning_without_tools(self):
        """on_tool 模式在请求不带 tools 时移除 reasoning_content。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        mock_completion = MagicMock()
        mock_completion.choices = [MagicMock()]
        mock_completion.choices[0].message.content = "OK"
        mock_completion.choices[0].message.tool_calls = None
        mock_completion.usage = None

        mock_chat = AsyncMock()
        mock_chat.completions.create = AsyncMock(return_value=mock_completion)

        mock_openai_client = MagicMock()
        mock_openai_client.chat.completions.create = mock_chat.completions.create

        client = OpenAIChatClient()
        client._clients = {}
        client._get_client = MagicMock(return_value=mock_openai_client)

        payloads = [
            LLMPayload(ROLE.USER, Text("Hi")),
            LLMPayload(ROLE.ASSISTANT, [ReasoningText("think"), Text("answer")]),
        ]
        model_set = {
            "api_key": "test-key",
            "base_url": None,
            "max_tokens": None,
            "temperature": None,
            "extra_params": {"reasoning_history_mode": "on_tool"},
        }

        await client.create(
            model_name="deepseek-chat",
            payloads=payloads,
            tools=[],
            request_name="test",
            model_set=model_set,
            stream=False,
        )

        call_kwargs = mock_chat.completions.create.call_args.kwargs
        assert "tools" not in call_kwargs
        assert "reasoning_content" not in call_kwargs["messages"][1]


@pytest.mark.asyncio
async def test_create_keeps_stream_options_as_top_level_param():
    """测试 stream_options 作为顶层参数传递，不会被塞进 extra_body。"""
    from src.kernel.llm.model_client.openai_client import OpenAIChatClient

    mock_completion = MagicMock()
    mock_completion.choices = [MagicMock()]
    mock_completion.choices[0].message.content = "OK"
    mock_completion.choices[0].message.tool_calls = None
    mock_completion.usage = None

    mock_chat = AsyncMock()
    mock_chat.completions.create = AsyncMock(return_value=mock_completion)

    mock_openai_client = MagicMock()
    mock_openai_client.chat.completions.create = mock_chat.completions.create

    client = OpenAIChatClient()
    client._clients = {}
    client._get_client = MagicMock(return_value=mock_openai_client)

    payloads = [LLMPayload(ROLE.USER, Text("Hi"))]
    model_set = {
        "api_key": "test-key",
        "base_url": None,
        "timeout": None,
        "max_tokens": None,
        "temperature": None,
        "extra_params": {"stream_options": {"include_usage": False}},
    }

    await client.create(
        model_name="gpt-4",
        payloads=payloads,
        tools=[],
        request_name="test",
        model_set=model_set,
        stream=False,
    )

    call_kwargs = mock_chat.completions.create.call_args.kwargs
    assert call_kwargs["stream_options"] == {"include_usage": False}
    assert "stream_options" not in call_kwargs.get("extra_body", {})


class TestCreateRerank:
    """测试基于 HTTP endpoint 的 rerank 请求。

    OpenAI SDK 没有通用的 rerank namespace，因此 create_rerank 直接走 httpx；
    这里用 MockTransport 拦截请求，验证 URL、鉴权、请求体与响应解析。
    """

    @staticmethod
    def _patch_transport(handler) -> Any:
        """把 httpx.AsyncClient 换成携带 MockTransport 的真实客户端。"""
        # 必须先取出真实类：patch 之后 httpx.AsyncClient 已指向 factory。
        client_cls = httpx.AsyncClient

        def factory(**kwargs: Any) -> httpx.AsyncClient:
            """构造注入离线 MockTransport 的异步 HTTP 客户端。"""
            kwargs["transport"] = httpx.MockTransport(handler)
            return client_cls(**kwargs)

        return patch("httpx.AsyncClient", factory)

    @staticmethod
    def _model_set(**overrides: Any) -> dict[str, Any]:
        """构造带默认凭据与地址的 rerank 模型配置并应用覆盖项。"""
        model_set: dict[str, Any] = {
            "api_key": "test-key",
            "base_url": "https://rerank.example/v1",
            "extra_params": {},
        }
        model_set.update(overrides)
        return model_set

    @staticmethod
    def _ok(results: Any) -> Any:
        """生成固定返回指定 results 的成功响应处理器。"""
        def handler(request: httpx.Request) -> httpx.Response:
            """返回 HTTP 200 及预设 results JSON。"""
            del request
            return httpx.Response(200, json={"results": results})

        return handler

    async def test_posts_to_derived_endpoint_and_sorts_results(self):
        """默认 endpoint 由 base_url 拼接，并按 score 降序截断 top_n。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            """记录派生端点请求、鉴权头与请求体并返回未排序结果。"""
            seen["url"] = str(request.url)
            seen["authorization"] = request.headers["Authorization"]
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 1, "relevance_score": 0.9},
                        {"index": 0, "score": 0.2},
                        {"index": 2, "score": 0.5},
                    ]
                },
            )

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            results = await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["java", "python", "go"],
                top_n=2,
                request_name="test",
                model_set=self._model_set(),
            )

        assert results == [
            {"index": 1, "score": 0.9, "document": "python"},
            {"index": 2, "score": 0.5, "document": "go"},
        ]
        assert seen["url"] == "https://rerank.example/v1/rerank"
        assert seen["authorization"] == "Bearer test-key"
        assert seen["body"] == {
            "model": "rerank-v1",
            "query": "python",
            "documents": ["java", "python", "go"],
            "top_n": 2,
        }

    async def test_uses_explicit_rerank_endpoint_and_http_overrides(self):
        """rerank_url、headers/query/body 覆盖均生效。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            """记录显式端点请求、透传请求头与请求体。"""
            seen["url"] = str(request.url)
            seen["trace"] = request.headers["X-Trace"]
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"results": []})

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["python"],
                top_n=None,
                request_name="test",
                model_set=self._model_set(
                    rerank_url="https://rerank.example/custom/sort",
                    extra_params={
                        "headers": {"X-Trace": "trace-1"},
                        "query": {"tenant": "t1"},
                        "body": {"return_documents": False},
                    },
                ),
            )

        assert seen["url"] == "https://rerank.example/custom/sort?tenant=t1"
        assert seen["trace"] == "trace-1"
        assert seen["body"] == {
            "model": "rerank-v1",
            "query": "python",
            "documents": ["python"],
            "return_documents": False,
        }

    async def test_body_cannot_override_core_rerank_fields(self) -> None:
        """extra_params.body 不能覆盖 model/query/documents。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            """记录实际排序请求体，并返回空结果供核心字段断言。"""
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"results": []})

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["python"],
                top_n=None,
                request_name="test",
                model_set=self._model_set(
                    extra_params={
                        "body": {
                            "model": "hijacked",
                            "query": "hijacked",
                            "documents": ["hijacked"],
                            "return_documents": False,
                        }
                    }
                ),
            )

        assert seen["body"] == {
            "model": "rerank-v1",
            "query": "python",
            "documents": ["python"],
            "return_documents": False,
        }

    async def test_reads_endpoint_from_extra_params(self):
        """endpoint 也可以写在 extra_params 中。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            """记录从 extra_params 读取的端点地址并返回 data 格式结果。"""
            seen["url"] = str(request.url)
            return httpx.Response(200, json={"data": [{"index": 0, "score": 1}]})

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            results = await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["python"],
                top_n=None,
                request_name="test",
                model_set=self._model_set(
                    extra_params={"rerank_endpoint": "https://rerank.example/v2/rerank"}
                ),
            )

        assert seen["url"] == "https://rerank.example/v2/rerank"
        assert results == [{"index": 0, "score": 1.0, "document": "python"}]

    async def test_defaults_endpoint_without_base_url(self):
        """没有 base_url 时回落到 OpenAI 兼容地址。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            """记录缺失 base_url 时的默认端点请求并返回空结果。"""
            seen["url"] = str(request.url)
            return httpx.Response(200, json={"results": []})

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["python"],
                top_n=None,
                request_name="test",
                model_set={"api_key": "test-key"},
            )

        assert seen["url"] == "https://api.openai.com/v1/rerank"

    @pytest.mark.parametrize("top_n", [True, 0, -1, None])
    async def test_omits_invalid_top_n(self, top_n):
        """bool、非正数与 None 都不应作为 top_n 发给 provider。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            """记录请求体以校验非法 top_n 已被省略。"""
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"results": []})

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["python"],
                top_n=top_n,
                request_name="test",
                model_set=self._model_set(),
            )

        assert "top_n" not in seen["body"]

    @pytest.mark.parametrize(
        ("status_code", "error_name"),
        [
            (401, "LLMAuthenticationError"),
            (403, "LLMAuthenticationError"),
            (429, "LLMRateLimitError"),
            (500, "LLMAPIError"),
            (404, "LLMAPIError"),
        ],
    )
    async def test_maps_http_errors_to_llm_exceptions(self, status_code, error_name):
        """HTTP 状态码映射为标准 LLM 异常，便于上层 failover。"""
        import src.kernel.llm as llm_module
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        def handler(request: httpx.Request) -> httpx.Response:
            """返回指定 HTTP 错误状态码与拒绝响应体。"""
            del request
            return httpx.Response(status_code, json={"error": "rejected"})

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            with pytest.raises(getattr(llm_module, error_name)):
                await client.create_rerank(
                    model_name="rerank-v1",
                    query="python",
                    documents=["python"],
                    top_n=None,
                    request_name="test",
                    model_set=self._model_set(),
                )

    async def test_api_error_carries_status_code(self):
        """非 2xx 的 LLMAPIError 保留状态码，便于监控归类。"""
        from src.kernel.llm import LLMAPIError
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        def handler(request: httpx.Request) -> httpx.Response:
            """返回 HTTP 503 响应以验证异常携带状态码。"""
            del request
            return httpx.Response(503, text="unavailable")

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            with pytest.raises(LLMAPIError) as exc_info:
                await client.create_rerank(
                    model_name="rerank-v1",
                    query="python",
                    documents=["python"],
                    top_n=None,
                    request_name="test",
                    model_set=self._model_set(),
                )

        assert exc_info.value.status_code == 503

    async def test_maps_timeout_and_transport_errors(self):
        """超时与传输层失败分别映射为 LLMTimeoutError 与 ConnectionError。"""
        from src.kernel.llm import LLMTimeoutError
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        def timeout_handler(request: httpx.Request) -> httpx.Response:
            """模拟读取超时异常。"""
            del request
            raise httpx.ReadTimeout("read timeout")

        def transport_handler(request: httpx.Request) -> httpx.Response:
            """模拟底层连接拒绝异常。"""
            del request
            raise httpx.ConnectError("connection refused")

        client = OpenAIChatClient()
        arguments = {
            "model_name": "rerank-v1",
            "query": "python",
            "documents": ["python"],
            "top_n": None,
            "request_name": "test",
            "model_set": self._model_set(),
        }
        with self._patch_transport(timeout_handler):
            with pytest.raises(LLMTimeoutError):
                await client.create_rerank(**arguments)
        with self._patch_transport(transport_handler):
            with pytest.raises(ConnectionError):
                await client.create_rerank(**arguments)

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ("not-json", "valid JSON"),
            ({"model": "rerank-v1"}, "results/data"),
            ({"results": "oops"}, "must be a list"),
            ({"results": [1]}, "must be an object"),
            ({"results": [{"index": "0", "score": 1.0}]}, "index must be an integer"),
            ({"results": [{"index": 0}]}, "score must be numeric"),
        ],
    )
    async def test_maps_protocol_errors_to_api_error(self, body, message):
        """成功状态但协议不符时抛出 LLMAPIError，由 policy 决定 failover。"""
        from src.kernel.llm import LLMAPIError
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        def handler(request: httpx.Request) -> httpx.Response:
            """按用例返回文本或 JSON 以触发协议解析错误。"""
            del request
            if isinstance(body, str):
                return httpx.Response(200, text=body)
            return httpx.Response(200, json=body)

        client = OpenAIChatClient()
        with self._patch_transport(handler):
            with pytest.raises(LLMAPIError, match=message):
                await client.create_rerank(
                    model_name="rerank-v1",
                    query="python",
                    documents=["python"],
                    top_n=None,
                    request_name="test",
                    model_set=self._model_set(),
                )

    async def test_out_of_range_index_yields_none_document(self):
        """provider 返回越界 index 时不崩溃，document 置空。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        client = OpenAIChatClient()
        with self._patch_transport(self._ok([{"index": 7, "score": 0.1}])):
            results = await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["python"],
                top_n=None,
                request_name="test",
                model_set=self._model_set(),
            )

        assert results == [{"index": 7, "score": 0.1, "document": None}]

    async def test_validates_request_arguments(self):
        """query/documents 为空时仍在本地失败，不产生网络请求。"""
        from src.kernel.llm.model_client.openai_client import OpenAIChatClient

        client = OpenAIChatClient()
        with pytest.raises(ValueError, match="query"):
            await client.create_rerank(
                model_name="rerank-v1",
                query="",
                documents=["python"],
                top_n=None,
                request_name="test",
                model_set=self._model_set(),
            )
        with pytest.raises(ValueError, match="documents"):
            await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=[],
                top_n=None,
                request_name="test",
                model_set=self._model_set(),
            )
        with pytest.raises(TypeError):
            await client.create_rerank(
                model_name="rerank-v1",
                query="python",
                documents=["python"],
                top_n=None,
                request_name="test",
                model_set="not-a-dict",
            )


@pytest.mark.parametrize("status", [201, 204, 401, 429, 503])
async def test_openai_lister_probe_preserves_http_status(
    monkeypatch: pytest.MonkeyPatch, status: int,
) -> None:
    """无状态 Lister 的探活返回真实 HTTP 状态且不解析正文。"""
    from src.kernel.llm.model_client import openai_client

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """记录离线请求并返回无需解析的文本。"""
        requests.append(request)
        return httpx.Response(status, text="ready")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(openai_client, "build_httpx_transport", Mock(return_value=transport))
    assert await openai_client.OpenAIModelLister().probe_models(
        model_set={"api_key": "offline-key", "base_url": "https://offline.invalid/v1"},
        timeout=1.0,
    ) == status
    assert len(requests) == 1
    assert requests[0].url.path == "/v1/models"


@pytest.mark.parametrize("data", [None, {}, "invalid", 42])
async def test_openai_listing_rejects_non_list_data(
    monkeypatch: pytest.MonkeyPatch, data: Any,
) -> None:
    """完整清单拒绝所有非列表 data，避免误当作空结果。"""
    from src.kernel.llm.exceptions import LLMAPIError
    from src.kernel.llm.model_client import openai_client

    transport = httpx.MockTransport(Mock(return_value=httpx.Response(200, json={"data": data})))
    monkeypatch.setattr(openai_client, "build_httpx_transport", Mock(return_value=transport))
    with pytest.raises(LLMAPIError, match="invalid response"):
        await openai_client.OpenAIChatClient().list_models(
            model_set={"api_key": "offline-key", "base_url": "https://offline.invalid/v1"},
            timeout=1.0,
        )


async def test_shared_http_probe_allows_anonymous_and_clips_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """匿名探活剥离认证头，保留查询配置并采用模型超时。"""
    from src.kernel.llm.model_client import shared

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """检查匿名请求没有带入历史凭据。"""
        requests.append(request)
        assert "authorization" not in request.headers
        assert request.headers["x-route"] == "offline"
        assert request.url.params["scope"] == "test"
        assert 0 < request.extensions["timeout"]["read"] <= 0.25
        return httpx.Response(401, text="not-json")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(shared, "build_httpx_transport", Mock(return_value=transport))
    assert await shared.probe_models_http({
        "api_key": "", "base_url": "https://offline.invalid/v1", "timeout": 0.25,
        "extra_params": {"trust_env": False, "headers": {
            "aUtHoRiZaTiOn": "Bearer stale", "x-route": "offline",
        }, "query": {"scope": "test"}},
    }, 2.0) == 401
    assert len(requests) == 1


async def test_shared_models_http_external_client_stays_open() -> None:
    """借用外部客户端时只关闭响应，并移除其默认认证头。"""
    from src.kernel.llm.model_client import shared

    def handler(request: httpx.Request) -> httpx.Response:
        """返回匿名端点的空响应。"""
        assert "authorization" not in request.headers
        return httpx.Response(204)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer stale"},
    ) as client:
        status, payload, error = await shared.request_models_http(
            "https://offline.invalid", "", 1.0, False, False,
            client=client, allow_empty_api_key=True, parse_json=False,
        )
        assert (status, payload, error) == (204, None, None)
        assert not client.is_closed


@pytest.mark.parametrize("timeout", [True, False, 0, -1, float("nan"), float("inf"), "1"])
async def test_shared_http_probe_rejects_invalid_model_timeout(timeout: Any) -> None:
    """模型配置中的超时同样拒绝布尔、非数值和非有限值。"""
    from src.kernel.llm.model_client import shared

    with pytest.raises(ValueError, match="timeout"):
        await shared.probe_models_http({
            "base_url": "https://offline.invalid", "timeout": timeout,
        }, 1.0)


@pytest.mark.parametrize("created,expected", [
    (True, None), (False, None), (1704067200, 1704067200),
    (1704067200.5, None), ("2024-01-01T08:00:00+08:00", 1704067200),
    ("2024-01-01T00:00:00Z", 1704067200), ("2024-01-01T00:00:00", 1704067200),
    ("invalid", None),
])
def test_shared_model_info_normalizes_timestamp(created: Any, expected: int | None) -> None:
    """条目构造统一过滤布尔时间并按 UTC 解释带时区和无时区时间。"""
    from src.kernel.llm.model_client.shared import build_provider_model_info

    info = build_provider_model_info({"id": "model", "created_at": created}, created_field="created_at")
    assert info is not None and info.created_at == expected
    assert build_provider_model_info({"created_at": created}) is None


async def test_shared_listing_budget_uses_absolute_clipped_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """分页预算只创建一个截止时间，剩余时间随时钟推进递减并设下限。"""
    from src.kernel.llm.model_client import shared

    clock = Mock()
    clock.time.side_effect = [100.0, 100.5, 103.0]
    monkeypatch.setattr(shared.asyncio, "get_running_loop", Mock(return_value=clock))
    budget = shared.ListingBudget(5.0, 2.0)
    assert budget.deadline == 102.0 and budget.timeout == 2.0
    assert budget.remaining() == 1.5
    assert budget.remaining() == 0.001


@pytest.mark.parametrize("cursor", [None, "", " ", 7, True, "seen"])
def test_shared_cursor_rejects_invalid_and_repeated_values(cursor: Any) -> None:
    """两端共享游标校验，非法或重复值不会污染已见集合。"""
    from src.kernel.llm.exceptions import LLMAPIError
    from src.kernel.llm.model_client.shared import advance_pagination_cursor

    seen = {"seen"}
    with pytest.raises(LLMAPIError, match="invalid pagination cursor"):
        advance_pagination_cursor(cursor, seen)
    assert seen == {"seen"}
    assert advance_pagination_cursor("next", seen) == "next"
    assert seen == {"seen", "next"}


async def test_openai_owned_http_client_closes_when_sdk_close_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SDK 清理抛错时仍由外层生命周期回收独占 HTTP 资源。"""
    from src.kernel.llm.model_client import openai_client

    clients: list[httpx.AsyncClient] = []

    class BrokenCloseSDK:
        """请求成功但关闭失败的离线 SDK 替身。"""

        def __init__(self, *, http_client: httpx.AsyncClient, **kwargs: Any) -> None:
            """保存独占客户端供测试确认关闭状态。"""
            clients.append(http_client)

        async def get(self, path: str, *, cast_to: Any, options: dict[str, Any]) -> httpx.Response:
            """验证首页使用原始 HTTP 响应。"""
            assert path == "/models" and cast_to is httpx.Response
            return httpx.Response(204)

        async def close(self) -> None:
            """模拟 SDK 清理失败。"""
            raise RuntimeError("offline SDK close failure")

    transport = httpx.MockTransport(Mock(return_value=httpx.Response(204)))
    monkeypatch.setattr(openai_client, "build_httpx_transport", Mock(return_value=transport))
    monkeypatch.setattr(openai_client, "AsyncOpenAI", BrokenCloseSDK)
    with pytest.raises(RuntimeError, match="offline SDK close failure"):
        await openai_client.OpenAIModelLister().probe_models(
            model_set={"api_key": "offline-key", "base_url": "https://offline.invalid"},
            timeout=1.0,
        )
    assert len(clients) == 1 and clients[0].is_closed
