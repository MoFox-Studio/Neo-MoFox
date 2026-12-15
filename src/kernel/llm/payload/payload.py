"""
定义了 LLMPayload 数据类，用于表示发送给 LLM 的消息负载。

每个 LLMPayload 包含一个角色（role）和一个内容列表（content），
内容可以是文本、工具调用、工具结果等多种类型。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..provider_state import ProviderReplayState
from ..roles import ROLE
from .content import Content
from .tooling import LLMUsable

def _normalize_content(content: Content | LLMUsable | list[Content | LLMUsable]) -> list[Content | LLMUsable]:
    """规范化内容输入，确保 content 字段始终是一个列表。"""
    if isinstance(content, list):
        return content
    return [content]


@dataclass(slots=True)
class LLMPayload:
    """表示一条由角色和内容组成的 LLM 消息负载。"""

    role: ROLE
    content: list[Content | LLMUsable]
    provider_state: ProviderReplayState | None = field(default=None, repr=False)

    def __init__(
        self, role: ROLE, content: Content | LLMUsable | list[Content | LLMUsable],
        *, provider_state: ProviderReplayState | None = None,
    ) -> None:
        """构造消息负载，将内容统一为列表，并按需保留供应商续接快照。

        Args:
            role: 消息角色。
            content: 单个内容项或工具，或由它们组成的列表。
            provider_state: 可选的供应商续接快照，负载不解析其内容。
        """
        self.role = role
        self.content = _normalize_content(content)
        self.provider_state = provider_state
