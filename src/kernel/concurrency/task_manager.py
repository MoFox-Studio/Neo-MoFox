"""
任务管理器

提供全局统一的异步任务管理接口，替代直接使用 asyncio.create_task。
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from multiprocessing.process import BaseProcess
from threading import Condition, Lock, RLock
from time import monotonic
from typing import TYPE_CHECKING, Any, Coroutine, ParamSpec, TypeVar
from uuid import uuid4

from .task_info import TaskInfo
from .task_group import TaskGroup
from .exceptions import TaskNotFoundError

if TYPE_CHECKING:
    from .watchdog import WatchDog

P = ParamSpec("P")
R = TypeVar("R")


@dataclass
class _ProcessPoolShutdownAttempt:
    """保存一代池的关闭所有权、完成条件与错误快照。"""

    condition: Condition = field(default_factory=Condition)
    shutdown_started: bool = False
    shutdown_done: bool = False
    force_started: bool = False
    force_done: bool = False
    errors: list[Exception] = field(default_factory=list)


@dataclass
class _ProcessPoolShutdownState:
    """保存单代进程池及其关闭资源快照。

    Attributes:
        executor: 本代执行器，身份不会随重配变化。
        worker_processes: shutdown 清除执行器字段前捕获的 worker。
        manager_thread: 同一时刻捕获的执行器管理线程。
        attempt: 当前关闭尝试；完成失败后下一调用以新尝试重试。
    """

    executor: ProcessPoolExecutor
    worker_processes: list[BaseProcess]
    manager_thread: Any | None
    attempt: _ProcessPoolShutdownAttempt = field(default_factory=_ProcessPoolShutdownAttempt)


class TaskManager:
    """任务管理器（全局单例）

    提供统一的异步任务创建、追踪和管理接口。
    用于替代不规范的 asyncio.create_task，避免任务泄漏。

    Attributes:
        _tasks: 存储所有任务的字典 {task_id: TaskInfo}
        _groups: 存储所有任务组的字典 {group_name: TaskGroup}
        _lock: 线程安全锁
        _watchdog: WatchDog 实例引用
    """

    def __init__(self, process_workers: int = 4) -> None:
        """初始化任务管理器"""
        self._tasks: dict[str, TaskInfo] = {}
        self._groups: dict[str, TaskGroup] = {}
        self._lock = Lock()
        # 生命周期锁串行化取池、同步提交与配置发布；资源等待不占用任务字典锁。
        self._process_pool_lock = RLock()
        self._task_ids_by_task: weakref.WeakKeyDictionary[asyncio.Task[Any], str] = (
            weakref.WeakKeyDictionary()
        )
        self._watchdog: WatchDog | None = None  # WatchDog 实例，稍后注入
        self._process_workers = max(1, process_workers)
        self._process_pool: ProcessPoolExecutor | None = None
        self._closing_process_pools: dict[ProcessPoolExecutor, _ProcessPoolShutdownState] = {}
        self._ensure_process_pool()
        self._initialized = True

    def configure_process_pool(self, process_workers: int) -> None:
        """完整回收旧代后原子发布新配置，不留下已生效一半的重配。

        Args:
            process_workers: 进程池进程数量，最小为 1。

        Raises:
            ExceptionGroup: 旧代回收失败；保留原参数、空活动池与可重试关闭状态。
            Exception: 新池创建失败；保留原参数与空活动池，后续可再次配置或提交。

        Note:
            回收不可逆，因此失败不恢复已关闭的旧池，也不发布新参数。
            取池和提交在重配完成前阻塞；已接单作业仍遵循旧代强制关闭语义。
        """
        process_workers = max(1, process_workers)
        with self._process_pool_lock:
            with self._lock:
                if (
                    process_workers == self._process_workers
                    and self._process_pool is not None
                    and not self._closing_process_pools
                ):
                    return
            # 同参请求也必须先完成遗留代的回收，不能把失败当成配置成功。
            self.shutdown_process_pool(wait=False)
            replacement = ProcessPoolExecutor(max_workers=process_workers)
            with self._lock:
                self._process_workers = process_workers
                self._process_pool = replacement

    def _ensure_process_pool(self) -> ProcessPoolExecutor:
        """在生命周期锁内确保进程池存在，由持有管理器的 Bot 统一回收。"""
        with self._process_pool_lock, self._lock:
            if self._process_pool is None:
                self._process_pool = ProcessPoolExecutor(max_workers=self._process_workers)
            return self._process_pool

    def _register_closing_process_pool_locked(
        self, process_pool: ProcessPoolExecutor,
    ) -> _ProcessPoolShutdownState:
        """登记关闭中的池代并快照其 worker 与管理线程。

        Args:
            process_pool: 即将关闭的 executor 实例。

        Returns:
            与该 executor 唯一对应的关闭状态。

        Note:
            调用方必须持有 ``self._lock``。
        """
        state = self._closing_process_pools.get(process_pool)
        if state is None:
            worker_processes = list(
                (getattr(process_pool, "_processes", None) or {}).values()
            )
            state = _ProcessPoolShutdownState(
                executor=process_pool,
                worker_processes=worker_processes,
                manager_thread=vars(process_pool).get("_executor_manager_thread"),
            )
            self._closing_process_pools[process_pool] = state
        return state

    def set_watchdog(self, watchdog: WatchDog) -> None:
        """设置 WatchDog 实例

        Args:
            watchdog: WatchDog 实例
        """
        self._watchdog = watchdog

    async def to_process(
        self,
        func: Callable[P, R],
        *args: P.args,
        timeout: float | None = 15.0, # type: ignore
        **kwargs: P.kwargs,
    ) -> R:
        """在独立进程中执行同步函数，适合 CPU 密集任务。

        Args:
            func: 要提交到进程池执行的可 pickle 同步函数
            *args: 函数位置参数
            timeout: 超时时间（秒），默认 15 秒；None 表示不限制
            **kwargs: 函数关键字参数

        Returns:
            R: 函数返回值

        Raises:
            RuntimeError: 如果不在异步上下文中调用
            asyncio.TimeoutError: 如果执行超过 timeout
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError(
                "TaskManager.to_process must be called within an async context"
            )

        call = partial(func, *args, **kwargs)
        # 生命周期锁覆盖从取池到 submit，避免重配在两步之间关闭已取出的 executor。
        with self._process_pool_lock:
            process_pool = self._ensure_process_pool()
            future = loop.run_in_executor(process_pool, call)
        if timeout is None:
            return await future
        return await asyncio.wait_for(future, timeout=timeout)

    def create_task(
        self,
        coro: Coroutine[Any, Any, Any],
        name: str | None = None,
        daemon: bool = False,
        timeout: float | None = None,
        group_name: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TaskInfo:
        """创建一个新任务

        Args:
            coro: 要执行的协程
            name: 任务名称（可选，用于调试）
            daemon: 是否为守护任务（不会被 WatchDog 超时检查）
            timeout: 任务超时时间（秒），None 表示不超时
            group_name: 所属任务组名称（可选）
            metadata: 额外的元数据（可选）

        Returns:
            TaskInfo: 任务信息对象

        Raises:
            RuntimeError: 如果不在异步上下文中调用
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError(
                "TaskManager.create_task must be called within an async context"
            )

        task_id = str(uuid4())

        # 创建 TaskInfo
        task_info = TaskInfo(
            task_id=task_id,
            name=name or f"task_{task_id[:8]}",
            coro=coro,
            daemon=daemon,
            timeout=timeout,
            group_name=group_name,
            metadata=metadata or {},
        )

        # 创建 asyncio.Task（始终使用解析后的 task_name，便于调试）
        task = asyncio.create_task(coro, name=task_info.name)
        task_info.task = task

        # 添加回调，在任务完成时自动清理
        task.add_done_callback(self._on_task_done)

        # 存储任务
        with self._lock:
            self._tasks[task_id] = task_info
            self._task_ids_by_task[task] = task_id

        return task_info

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        """任务完成时的回调

        Args:
            task: 已完成的 asyncio.Task
        """
        with self._lock:
            task_id = self._task_ids_by_task.pop(task, None)
            task_info = self._tasks.get(task_id) if task_id else None
            group = self._groups.get(task_info.group_name) if task_info and task_info.group_name else None

        if group is not None and not task.cancelled():
            exc = task.exception()
            if exc is not None:
                group._record_exception(exc)

    def get_task(self, task_id: str) -> TaskInfo:
        """获取任务信息

        Args:
            task_id: 任务 ID

        Returns:
            TaskInfo: 任务信息对象

        Raises:
            TaskNotFoundError: 如果任务不存在
        """
        with self._lock:
            task_info = self._tasks.get(task_id)
            if task_info is None:
                raise TaskNotFoundError(task_id)
            return task_info

    def cancel_task(self, task_id: str) -> bool:
        """取消任务

        Args:
            task_id: 任务 ID

        Returns:
            bool: 是否成功取消
        """
        try:
            task_info = self.get_task(task_id)
            return task_info.cancel()
        except TaskNotFoundError:
            return False

    async def wait_all_tasks(self) -> None:
        """等待所有任务完成

        注意：此方法不会等待守护任务（daemon=True）。
        """
        with self._lock:
            # 过滤出非守护任务且未完成的任务
            pending_tasks = [
                info.task
                for info in self._tasks.values()
                if not info.daemon and not info.is_done() and info.task is not None
            ]

        if not pending_tasks:
            return

        # 等待所有任务完成
        await asyncio.wait(pending_tasks, return_when=asyncio.ALL_COMPLETED)

    def group(
        self,
        name: str,
        timeout: float | None = None,
        cancel_on_error: bool = True,
    ) -> TaskGroup:
        """获取或创建任务组

        同名的 TaskGroup 会被共享，这使得不同模块可以协作管理同一组任务。

        Args:
            name: 任务组名称
            timeout: 整组超时时间（秒），None 表示不超时
            cancel_on_error: 任一任务异常时是否取消组内其他任务

        Returns:
            TaskGroup: 任务组对象
        """
        with self._lock:
            # 如果组已存在，直接返回
            if name in self._groups:
                return self._groups[name]

            # 创建新组
            group = TaskGroup(
                name=name,
                timeout=timeout,
                cancel_on_error=cancel_on_error,
            )
            self._groups[name] = group
            return group

    def cleanup_tasks(self) -> int:
        """清理已完成的任务

        Returns:
            int: 清理的任务数量
        """
        cleaned = 0
        with self._lock:
            to_remove = []
            for task_id, task_info in self._tasks.items():
                if task_info.is_done():
                    to_remove.append(task_id)

            for task_id in to_remove:
                del self._tasks[task_id]
                cleaned += 1

        return cleaned

    def get_all_tasks(self) -> list[TaskInfo]:
        """获取所有任务

        Returns:
            list[TaskInfo]: 所有任务信息列表
        """
        with self._lock:
            return list(self._tasks.values())

    def get_active_tasks(self) -> list[TaskInfo]:
        """获取所有活跃任务（未完成）

        Returns:
            list[TaskInfo]: 活跃任务列表
        """
        with self._lock:
            return [info for info in self._tasks.values() if not info.is_done()]

    def get_task_count(self) -> int:
        """获取任务总数

        Returns:
            int: 任务数量
        """
        with self._lock:
            return len(self._tasks)

    def get_active_task_count(self) -> int:
        """获取活跃任务数量

        Returns:
            int: 活跃任务数量
        """
        with self._lock:
            return sum(1 for info in self._tasks.values() if not info.is_done())

    async def gather(
        self,
        *coros: Coroutine[Any, Any, Any],
        return_exceptions: bool = False,
        group_name: str | None = None,
    ) -> list[Any]:
        """并行执行多个协程并返回结果列表。

        类似 asyncio.gather，但使用 TaskManager 追踪所有任务。
        所有创建的任务会被追踪，完成后自动清理。

        Args:
            *coros: 要执行的协程
            return_exceptions: 是否将异常作为结果返回（False 则抛出第一个异常）
            group_name: 可选的任务组名称

        Returns:
            list[Any]: 结果列表，顺序与输入协程一致

        Raises:
            Exception: 第一个发生的异常（如果 return_exceptions=False）

        Examples:
            >>> tm = get_task_manager()
            >>> results = await tm.gather(
            ...     task1(),
            ...     task2(),
            ...     task3(),
            ...     return_exceptions=True
            ... )
        """
        if not coros:
            return []

        # 创建任务组（如果指定了 group_name）
        group_context: TaskGroup | None = None
        if group_name:
            group_context = self.group(name=group_name)

        # 创建所有任务
        tasks = []
        for coro in coros:
            task_info = self.create_task(
                coro=coro,
                name=f"gather_task_{len(tasks)}",
                group_name=group_name,
            )
            tasks.append(task_info.task)

        # 使用 TaskGroup 上下文（如果有）
        if group_context:
            async with group_context:
                # 等待所有任务完成
                results = await asyncio.gather(*tasks, return_exceptions=return_exceptions)
        else:
            # 直接等待所有任务完成
            results = await asyncio.gather(*tasks, return_exceptions=return_exceptions)

        return results

    def get_stats(self) -> dict[str, Any]:
        """获取任务统计信息

        Returns:
            dict: 统计信息字典
        """
        with self._lock:
            total = len(self._tasks)
            active = sum(1 for info in self._tasks.values() if not info.is_done())
            daemon = sum(1 for info in self._tasks.values() if info.daemon)
            grouped = sum(1 for info in self._tasks.values() if info.group_name)

            return {
                "total_tasks": total,
                "active_tasks": active,
                "daemon_tasks": daemon,
                "grouped_tasks": grouped,
                "groups": len(self._groups),
                "process_workers": self._process_workers,
                "process_pool_running": self._process_pool is not None,
            }

    def shutdown_process_pool(
        self,
        wait: bool = True,
        cancel_futures: bool = True,
        *,
        expected_pool: ProcessPoolExecutor | None = None,
        timeout: float = 0.4,
        deadline: float | None = None,
    ) -> None:
        """关闭一个指定代或全部已登记的池代，允许非等待关闭升级强杀。

        Args:
            wait: 是否保持 executor 原有的等待任务完成语义。
            cancel_futures: 是否取消尚未开始的作业。
            expected_pool: 预期关闭的池实例；不匹配时不操作。
            timeout: wait=False 时 worker 与管理线程共享的等待秒数。
            deadline: 调用方传入的共同绝对截止时间，优先于 timeout。

        Raises:
            ExceptionGroup: 一个或多个代际关闭失败。
        """
        if deadline is None:
            deadline = monotonic() + max(0.0, timeout)
        with self._process_pool_lock:
            claims = self._claim_process_pool_shutdowns(expected_pool, wait=wait)
        errors = self._finish_process_pool_shutdowns(
            claims, wait=wait, cancel_futures=cancel_futures, deadline=deadline,
        )
        if errors:
            raise ExceptionGroup("进程池关闭失败", errors)

    def _claim_process_pool_shutdowns(
        self,
        expected_pool: ProcessPoolExecutor | None,
        *,
        wait: bool,
    ) -> list[tuple[_ProcessPoolShutdownState, _ProcessPoolShutdownAttempt, bool, bool]]:
        """用管理器锁和单代条件锁领取关闭所有权。

        Args:
            expected_pool: 只领取的 executor；None 表示活动代和所有关闭中旧代。
            wait: 是否请求等待式关闭。

        Returns:
            状态、尝试对象及 shutdown/强杀两个动作的唯一所有权标记。
        """
        with self._lock:
            if expected_pool is None:
                pools = ([self._process_pool] if self._process_pool is not None else [])
                pools.extend(pool for pool in self._closing_process_pools if pool not in pools)
            else:
                pools = [expected_pool]

            claims: list[
                tuple[_ProcessPoolShutdownState, _ProcessPoolShutdownAttempt, bool, bool]
            ] = []
            for process_pool in pools:
                state = self._closing_process_pools.get(process_pool)
                if state is None:
                    if self._process_pool is not process_pool:
                        continue
                    state = self._register_closing_process_pool_locked(process_pool)
                attempt = state.attempt
                with attempt.condition:
                    if (
                        attempt.shutdown_done
                        and (not attempt.force_started or attempt.force_done)
                        and attempt.errors
                    ):
                        # 新尝试独立保存错误；旧调用方仍可读取其 attempt 快照。
                        attempt = _ProcessPoolShutdownAttempt()
                        state.attempt = attempt
                    if self._process_pool is process_pool:
                        self._process_pool = None
                    shutdown_owner = not attempt.shutdown_started
                    if shutdown_owner:
                        attempt.shutdown_started = True
                    force_owner = not wait and not attempt.force_started
                    if force_owner:
                        attempt.force_started = True
                    claims.append((state, attempt, shutdown_owner, force_owner))
            return claims

    def _finish_process_pool_shutdowns(
        self,
        claims: list[
            tuple[_ProcessPoolShutdownState, _ProcessPoolShutdownAttempt, bool, bool]
        ],
        *,
        wait: bool,
        cancel_futures: bool,
        deadline: float,
    ) -> list[Exception]:
        """执行已领取的关闭动作，并在同一代条件锁内结算错误快照。

        Args:
            claims: ``_claim_process_pool_shutdowns`` 返回的所有权快照。
            wait: 是否使用 executor 的等待式关闭。
            cancel_futures: 是否取消尚未开始的作业。
            deadline: 全部代际共享的绝对截止时间。

        Returns:
            当前调用已观察到的关闭错误。
        """
        all_errors: list[Exception] = []
        for state, attempt, shutdown_owner, force_owner in claims:
            if shutdown_owner:
                try:
                    state.executor.shutdown(wait=wait, cancel_futures=cancel_futures)
                except Exception as exc:
                    with attempt.condition:
                        attempt.errors.append(exc)
                finally:
                    with attempt.condition:
                        attempt.shutdown_done = True
                        attempt.condition.notify_all()

            if force_owner:
                try:
                    attempt_force_errors = self._force_close_process_pool(
                        state, deadline=deadline,
                    )
                    with attempt.condition:
                        attempt.errors.extend(attempt_force_errors)
                finally:
                    with attempt.condition:
                        attempt.force_done = True
                        attempt.condition.notify_all()
            elif not wait and attempt.force_started:
                remaining = max(0.0, deadline - monotonic())
                with attempt.condition:
                    if not attempt.force_done and not attempt.condition.wait_for(
                        lambda: attempt.force_done, timeout=remaining,
                    ):
                        attempt.errors.append(
                            TimeoutError("进程池 worker 强制回收仍在进行")
                        )

            with attempt.condition:
                if wait:
                    attempt.condition.wait_for(
                        lambda: attempt.shutdown_done
                        and (not attempt.force_started or attempt.force_done)
                    )
                elif shutdown_owner:
                    attempt.condition.wait_for(lambda: attempt.shutdown_done)
            # 统一锁顺序：先管理器锁再代际条件锁；等待时不占用管理器锁，
            # 让随后到来的 wait=False 仍能领取强杀升级。
            with self._lock, attempt.condition:
                attempt_complete = (
                    attempt.shutdown_done
                    and (not attempt.force_started or attempt.force_done)
                )
                attempt_errors = list(attempt.errors)
                if (
                    attempt_complete
                    and not attempt_errors
                    and state.attempt is attempt
                    and self._closing_process_pools.get(state.executor) is state
                ):
                    del self._closing_process_pools[state.executor]
            all_errors.extend(attempt_errors)
        return all_errors

    def _force_close_process_pool(
        self,
        state: _ProcessPoolShutdownState,
        *,
        deadline: float,
    ) -> list[Exception]:
        """按共同截止时间强杀并回收该代 worker 与管理线程。

        Args:
            state: 已登记关闭中的进程池代际。
            deadline: worker 和管理线程共用的绝对截止时间。

        Returns:
            按执行顺序记录的回收错误。
        """
        errors: list[Exception] = []
        try:
            self._terminate_worker_processes(state.worker_processes, deadline=deadline)
        except Exception as exc:
            errors.append(exc)
        if state.manager_thread is not None:
            try:
                state.manager_thread.join(timeout=max(0.0, deadline - monotonic()))
                if state.manager_thread.is_alive():
                    errors.append(TimeoutError("进程池管理线程未在回收预算内退出"))
            except Exception as exc:
                errors.append(exc)
        return errors

    def _terminate_worker_processes(
        self,
        worker_processes: list[BaseProcess],
        *,
        deadline: float | None = None,
    ) -> None:
        """先通知 worker；温和等待与强杀后确认共用一个截止时间。"""
        if deadline is None:
            deadline = monotonic() + 0.4
        force_reap_reserve = min(0.1, max(0.0, deadline - monotonic()) * 0.25)
        grace_deadline = deadline - force_reap_reserve
        alive: list[BaseProcess] = []
        survivors: list[BaseProcess] = []
        errors: list[Exception] = []
        for process in worker_processes:
            try:
                if process.is_alive():
                    alive.append(process)
                    process.terminate()
            except (ProcessLookupError, ValueError):
                # executor 管理线程可能已回收并关闭该进程句柄。
                continue
            except OSError as exc:
                errors.append(exc)

        for process in alive:
            try:
                process.join(timeout=min(0.2, max(0.0, grace_deadline - monotonic())))
                if process.is_alive():
                    survivors.append(process)
            except (ProcessLookupError, ValueError):
                continue
            except OSError as exc:
                errors.append(exc)
                survivors.append(process)

        for process in survivors:
            try:
                process.kill()
            except (ProcessLookupError, ValueError):
                continue
            except OSError as exc:
                errors.append(exc)

        for process in survivors:
            try:
                process.join(timeout=min(0.2, max(0.0, deadline - monotonic())))
                if process.is_alive():
                    errors.append(TimeoutError("进程池 worker 未在回收预算内退出"))
            except (ProcessLookupError, ValueError):
                continue
            except OSError as exc:
                errors.append(exc)

        if errors:
            raise ExceptionGroup("进程池 worker 回收失败", errors)

    def __repr__(self) -> str:
        """任务管理器字符串表示"""
        stats = self.get_stats()
        return (
            f"TaskManager(total={stats['total_tasks']}, "
            f"active={stats['active_tasks']}, "
            f"daemon={stats['daemon_tasks']}, "
            f"groups={stats['groups']})"
        )


# 全局 TaskManager 实例
_task_manager: TaskManager | None = None


def get_task_manager(process_workers: int | None = None) -> TaskManager:
    """获取全局 TaskManager 实例

    Args:
        process_workers: 可选进程池大小；首次创建时使用，已存在时显式重配。

    Returns:
        TaskManager: 全局任务管理器单例
    """
    global _task_manager
    if _task_manager is None:
        _task_manager = TaskManager(process_workers=process_workers or 4)
    elif process_workers is not None:
        _task_manager.configure_process_pool(process_workers)
    return _task_manager
