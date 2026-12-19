"""元事件处理器"""
from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from src.app.plugin_system.api.log_api import get_logger
from src.kernel.concurrency import TaskInfo, get_task_manager

from ...event_models import MetaEventType

if TYPE_CHECKING:
    from ....plugin import OneBotAdapter

logger = get_logger("onebot_adapter")


class MetaEventHandler:
    """处理 OneBot 元事件（心跳、生命周期）"""

    def __init__(self, adapter: "OneBotAdapter"):
        self.adapter = adapter
        self.plugin_config: dict[str, Any] | None = None
        self.last_heart_beat = 0.0
        self.interval = 30.0
        self._interval_checking = False
        self._heartbeat_task: TaskInfo | None = None
        self._reconnecting = False

    def set_plugin_config(self, config: dict[str, Any]) -> None:
        """设置插件配置"""
        self.plugin_config = config

    def stop_heartbeat_monitor(self) -> None:
        """停止心跳监控并清理状态。"""
        heartbeat_task = self._heartbeat_task
        self._heartbeat_task = None
        self._interval_checking = False
        self.last_heart_beat = 0.0

        if heartbeat_task is None or heartbeat_task.task is asyncio.current_task():
            return

        try:
            get_task_manager().cancel_task(heartbeat_task.task_id)
        except Exception:
            logger.debug("取消 OneBot 心跳监控任务失败", exc_info=True)

    async def handle_meta_event(self, raw: dict[str, Any]):
        event_type = raw.get("meta_event_type")
        if event_type == MetaEventType.lifecycle:
            await self._handle_lifecycle(raw)
        elif event_type == MetaEventType.heartbeat:
            status = raw.get("status")
            status = status if isinstance(status, dict) else {}
            if status.get("online") and status.get("good"):
                self_id = raw.get("self_id")
                interval = raw.get("interval")
                if interval:
                    self.interval = interval / 1000
                if not self._interval_checking and self_id:
                    # 第一次收到心跳包时才启动心跳检查
                    tm = get_task_manager()
                    self._heartbeat_task = tm.create_task(
                        self.check_heartbeat(self_id),
                        name="onebot_adapter_heartbeat_check",
                        daemon=True,
                    )
                self.last_heart_beat = time.time()
            else:
                self_id = raw.get("self_id")
                logger.warning(f"Bot {self_id} OneBot 端异常！")
                await self._reconnect_after_heartbeat_failure(
                    self_id,
                    "心跳状态异常",
                )

    async def _handle_lifecycle(self, raw: dict[str, Any]) -> None:
        """处理 lifecycle 元事件。

        OneBot 11 的 lifecycle 有 ``connect`` / ``enable`` / ``disable`` 三种
        ``sub_type``：``enable`` 表示账号启用（每次登录/重连成功都会推送），
        与 ``connect`` 一样意味着连接就绪；``disable`` 表示账号被禁用或下线。
        这里统一按就绪/失联处理，避免这些事件落到未知事件透传路径。
        """
        sub_type = str(raw.get("sub_type") or "")
        self_id = raw.get("self_id")
        status = raw.get("status")
        status = status if isinstance(status, dict) else {}

        match sub_type:
            case MetaEventType.Lifecycle.connect | MetaEventType.Lifecycle.enable:
                if status.get("online") is False or status.get("good") is False:
                    logger.warning(f"Bot {self_id} 生命周期状态异常: sub_type={sub_type}")
                    await self._reconnect_after_heartbeat_failure(
                        self_id,
                        f"生命周期状态异常({sub_type})",
                    )
                    return
                self.stop_heartbeat_monitor()
                self.last_heart_beat = time.time()
                if sub_type == MetaEventType.Lifecycle.connect:
                    logger.info(f"Bot {self_id} 连接成功")
                else:
                    logger.info(f"Bot {self_id} 账号已启用，连接就绪")
                # 不在就绪时启动心跳检查，等第一个心跳包到达后再启动
            case MetaEventType.Lifecycle.disable:
                logger.warning(f"Bot {self_id} 账号已被禁用，开始重连")
                self.stop_heartbeat_monitor()
                await self._reconnect_after_heartbeat_failure(
                    self_id,
                    "账号被禁用",
                )
            case _:
                logger.debug(f"忽略未知 lifecycle sub_type: {sub_type}")

    async def _reconnect_after_heartbeat_failure(
        self,
        bot_id: int | None,
        reason: str,
    ) -> None:
        """在心跳异常后触发一次重连。"""
        if self._reconnecting:
            return

        self._reconnecting = True
        try:
            logger.error(f"Bot {bot_id} 检测到 OneBot 连接异常，开始重连：{reason}")
            await self.adapter.reconnect()
        except Exception as e:
            logger.error(f"Bot {bot_id} OneBot 自动重连失败: {e}")
        finally:
            self._reconnecting = False

    async def check_heartbeat(self, id: int) -> None:
        self._interval_checking = True
        try:
            while True:
                now_time = time.time()
                if now_time - self.last_heart_beat > self.interval * 2:
                    await self._reconnect_after_heartbeat_failure(
                        id,
                        "心跳超时",
                    )
                    break
                await asyncio.sleep(self.interval)
        finally:
            self._interval_checking = False
            self._heartbeat_task = None
