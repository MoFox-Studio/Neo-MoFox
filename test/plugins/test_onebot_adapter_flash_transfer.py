"""测试 onebot_adapter 闪传消息作为普通消息处理。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from plugins.onebot_adapter.config import OneBotAdapterConfig
from plugins.onebot_adapter.plugin import OneBotAdapter, OneBotAdapterPlugin
from plugins.onebot_adapter.src.handlers.to_core import message_handler as mh_module
from plugins.onebot_adapter.src.handlers.to_core.message_handler import MessageHandler


class _FakeCoreSink:
    """满足 BaseAdapter 初始化所需的最小 CoreSink 替身。"""

    def set_outgoing_handler(self, _handler) -> None:
        pass

    def remove_outgoing_handler(self, _handler) -> None:
        pass

    async def push_outgoing(self, _message) -> None:
        pass

    async def close(self) -> None:
        pass

    async def send(self, _message) -> None:
        pass

    async def send_many(self, _messages) -> None:
        pass


def _build_handler() -> MessageHandler:
    config = OneBotAdapterConfig.from_dict(
        {
            "plugin": {"enabled": True, "config_version": "2.0.0"},
            "bot": {"qq_id": "123456789", "qq_nickname": "MoFoxBot"},
            "onebot_server": {
                "mode": "reverse",
                "host": "localhost",
                "port": 8095,
                "access_token": "",
            },
            "features": {
                "group_list_type": "blacklist",
                "group_list": [],
                "private_list_type": "blacklist",
                "private_list": [],
                "ban_user_id": [],
                "enable_poke": True,
                "ignore_non_self_poke": False,
                "poke_debounce_seconds": 2.0,
                "enable_emoji_like": True,
                "enable_reply_at": True,
                "reply_at_rate": 0.5,
                "enable_video_processing": True,
                "video_max_size_mb": 100,
                "video_download_timeout": 60,
            },
        }
    )
    plugin = OneBotAdapterPlugin(config=config)
    adapter = OneBotAdapter(core_sink=cast(Any, _FakeCoreSink()), plugin=plugin)
    return adapter.message_handler


def _raw_message(message: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "post_type": "message",
        "message_type": "group",
        "sub_type": "normal",
        "message_id": 123,
        "group_id": 456,
        "user_id": 789,
        "time": 1700000000,
        "self_id": 123456789,
        "sender": {
            "user_id": 789,
            "nickname": "Alice",
            "card": "AliceCard",
            "role": "member",
        },
        "message": message,
        "raw_message": "[CQ:flashtransfer,fileSetId=abc-123]",
    }


@pytest.mark.asyncio
async def test_flash_transfer_message_is_normal_message_with_source_data(monkeypatch) -> None:
    async def _fake_get_group_info(_group_id: Any) -> dict[str, Any]:
        return {"group_name": "测试群"}

    monkeypatch.setattr(mh_module, "get_group_info", _fake_get_group_info)
    handler = _build_handler()
    raw = _raw_message(
        [
            {
                "type": "flashtransfer",
                "data": {"fileSetId": "aacadce4-aeb8-4bf1-8f43-e119a227817f"},
            }
        ]
    )

    envelope = await handler.handle_raw_message(raw)

    assert envelope is not None
    msg_info = envelope["message_info"]
    assert "message_type" not in msg_info
    assert msg_info["group_info"]["group_id"] == "456"
    assert envelope["raw_message"] == raw

    extra = msg_info["extra"]
    assert extra["file_set_ids"] == ["aacadce4-aeb8-4bf1-8f43-e119a227817f"]
    assert extra["flash_transfers"][0]["raw"] == raw["message"][0]

    segment = envelope["message_segment"]
    assert isinstance(segment, dict)
    assert segment["type"] == "text"
    assert "aacadce4-aeb8-4bf1-8f43-e119a227817f" in str(segment["data"])
    assert "消息内容为空" not in str(segment["data"])


@pytest.mark.asyncio
async def test_flash_transfer_keeps_caption_text_and_multiple_files(monkeypatch) -> None:
    async def _fake_get_group_info(_group_id: Any) -> dict[str, Any]:
        return {"group_name": "测试群"}

    monkeypatch.setattr(mh_module, "get_group_info", _fake_get_group_info)
    handler = _build_handler()
    raw = _raw_message(
        [
            {"type": "text", "data": {"text": "请看这两个文件"}},
            {"type": "flashtransfer", "data": {"fileSetId": "set-1"}},
            {"type": "flashtransfer", "data": {"fileSetId": "set-2"}},
        ]
    )

    envelope = await handler.handle_raw_message(raw)

    assert envelope is not None
    extra = envelope["message_info"]["extra"]
    assert extra["file_set_ids"] == ["set-1", "set-2"]
    assert envelope["raw_message"] == raw

    segments = envelope["message_segment"]
    assert isinstance(segments, list)
    texts = [str(seg["data"]) for seg in segments]
    assert "请看这两个文件" in texts
    assert any("set-1" in text for text in texts)
    assert any("set-2" in text for text in texts)


@pytest.mark.asyncio
async def test_handle_single_segment_handles_flash_transfer() -> None:
    handler = _build_handler()
    seg = await handler.handle_single_segment(
        {"type": "flashtransfer", "data": {"fileSetId": "single-set"}},
        {},
    )

    assert seg is not None
    assert seg["type"] == "text"
    assert "single-set" in str(seg["data"])
