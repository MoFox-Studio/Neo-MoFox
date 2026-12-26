"""非生成供应商探测的轻量值与能力契约，不导入任何适配器或领域配置。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol


@dataclass(frozen=True, slots=True)
class ProviderProbeResult:
    """仅携带安全诊断、覆盖计数与从 1 开始的定位序号。

    前四个字段保持位置构造兼容。entry_index 定位无效输入条目，group_index
    定位去重后的传输组；不携带配置、凭据、SDK 原文或网络资源。
    """

    status: Literal["available", "unverified", "unsupported"]
    detail: str
    covered_models: int = 0
    groups: int = 0
    entry_index: int | None = None
    group_index: int | None = None


def probe_http_status(status: int) -> ProviderProbeResult:
    """将探活收到的原始 HTTP 状态统一映射为二元安全结果。"""
    if 200 <= status < 300:
        return ProviderProbeResult("available", f"HTTP {status}（非生成检查）", groups=1)
    return ProviderProbeResult("unverified", f"HTTP 预检失败（HTTP {status}），未验证")


def probe_failure(error: Exception) -> ProviderProbeResult:
    """仅保留供应商的 HTTP 状态或异常类型，不转述请求地址、密钥或响应体。"""
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(error, "code", None)
    reason = f"HTTP {status}" if isinstance(status, int) and 100 <= status <= 599 else type(error).__name__
    return ProviderProbeResult("unverified", f"HTTP 预检失败（{reason}），未验证")


class ProviderProbe(Protocol):
    """只接收合并后的技术条目，通过显式能力声明输入需求。"""

    requires_model_entries: bool
    allows_anonymous_probe: bool

    async def check(
        self, entries: list[dict[str, Any]], timeout: float, *, provider_only: bool = False,
    ) -> list[ProviderProbeResult]:
        """执行非生成探测，普通失败返回安全结果，外部取消原样传播。

        Args:
            entries: 调用方按能力要求准备的技术条目，不从此处读取领域配置。
            timeout: 单组探测时间上限，单位为秒。
            provider_only: 是否仅检查默认传输，不计入模型覆盖数。

        Returns:
            仅含安全状态、诊断和计数的结果；返回前等待自有临时资源关闭。
        """
        ...
