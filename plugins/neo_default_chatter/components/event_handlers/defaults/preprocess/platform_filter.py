"""按平台控制 NDFC 预处理处理器是否生效。"""

from __future__ import annotations

from typing import Any


def preprocess_enabled_for_platform(
    platforms: Any,
    chat_stream: Any,
) -> bool:
    """判断预处理器在聊天流所属平台是否启用。

    配置格式为 ``{平台名: 是否启用}``；未配置、平台名为空或平台未列入字典时默认启用。

    Args:
        platforms: 预处理配置节中的 ``platforms`` 字典。
        chat_stream: 当前聊天流对象。

    Returns:
        当前平台启用该预处理器时返回 ``True``。
    """
    if not isinstance(platforms, dict) or not platforms or chat_stream is None:
        return True
    platform = str(getattr(chat_stream, "platform", "") or "").strip()
    if not platform:
        return True
    return bool(platforms.get(platform, True))
