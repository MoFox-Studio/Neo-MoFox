"""进程池显式重配、代际隔离与共享回收预算的受控回归。"""

from __future__ import annotations

from concurrent.futures import Future
from contextvars import Context
from threading import Event, Thread
from typing import Any
from unittest.mock import Mock

import pytest

from src.kernel.concurrency import task_manager as concurrency


class Clock:
    """不用真实等待的单调时钟。"""

    def __init__(self) -> None:
        """从零累计模拟等待时间。"""
        self.now = 0.0

    def __call__(self) -> float:
        """返回当前时间。"""
        return self.now


class Worker:
    """忽略 terminate、必须 kill 才停止的受控 worker。"""

    def __init__(
        self, clock: Clock, events: list[str], name: str, *, delayed_kill: bool = False,
    ) -> None:
        """共享时钟和事件记录，可选择延迟强杀后的退出确认。"""
        self.clock = clock
        self.events = events
        self.name = name
        self.alive = True
        self.killed = False
        self.delayed_kill = delayed_kill
        self.join_timeouts: list[float] = []

    def is_alive(self) -> bool:
        """报告受控进程状态。"""
        return self.alive

    def terminate(self) -> None:
        """模拟忽略温和终止。"""
        self.events.append(f"terminate:{self.name}")

    def kill(self) -> None:
        """模拟强制终止；可要求正等待时间确认退出。"""
        self.events.append(f"kill:{self.name}")
        self.killed = True
        if not self.delayed_kill:
            self.alive = False

    def join(self, timeout: float | None = None) -> None:
        """记录等待并在强杀后按需消耗预算完成退出。"""
        assert timeout is not None and timeout >= 0
        self.events.append(f"join:{self.name}")
        self.join_timeouts.append(timeout)
        if self.alive:
            self.clock.now += timeout
            if self.killed and self.delayed_kill and timeout > 0:
                self.alive = False


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """替换时钟及 executor，测试中不启动后台线程。"""
    value = Clock()
    monkeypatch.setattr(concurrency, "monotonic", value, raising=False)
    monkeypatch.setattr(concurrency, "_task_manager", None)
    monkeypatch.setattr(
        concurrency, "ProcessPoolExecutor",
        lambda **kwargs: Mock(_processes={}, _executor_manager_thread=None),
    )
    return value


@pytest.mark.parametrize("new_context", [False, True])
def test_getter_explicit_configuration_is_not_restricted_by_context(
    clock: Clock, new_context: bool,
) -> None:
    """无参 getter 不重配，显式配置在当前或新上下文均直接生效。"""
    manager = concurrency.get_task_manager(process_workers=2)
    original = manager._process_pool
    assert concurrency.get_task_manager() is manager
    assert manager._process_pool is original
    original.shutdown.assert_not_called()

    if new_context:
        configured = Context().run(concurrency.get_task_manager, process_workers=7)
    else:
        configured = concurrency.get_task_manager(process_workers=7)
    assert configured is manager
    current = manager._process_pool
    assert current is not original
    assert manager._process_workers == 7
    original.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
    current.shutdown.assert_not_called()


@pytest.mark.parametrize("count", [1, 4, 32])
def test_worker_shutdown_has_one_budget_and_signals_every_worker_first(clock: Clock, count: int) -> None:
    """worker 数量不能乘上退出等待；先通知全部再等待。"""
    events: list[str] = []
    workers = [Worker(clock, events, str(index)) for index in range(count)]
    manager = concurrency.TaskManager()
    manager._terminate_worker_processes(workers)
    assert clock.now <= 0.4 + 1e-9
    assert events[:count] == [f"terminate:{index}" for index in range(count)]
    assert all(worker.killed for worker in workers)


def test_worker_kill_keeps_reserved_budget_for_exit_confirmation(clock: Clock) -> None:
    """耗尽温和终止等待后，强杀 worker 仍能获得有限的退出确认时间。"""
    events: list[str] = []
    workers = [
        Worker(clock, events, "immediate"),
        Worker(clock, events, "delayed", delayed_kill=True),
    ]

    concurrency.TaskManager()._terminate_worker_processes(workers)

    delayed = workers[1]
    assert delayed.killed
    assert not delayed.alive
    assert delayed.join_timeouts[-1] > 0
    assert clock.now <= 0.4 + 1e-9


def test_shutdown_does_not_clear_a_replacement_pool(clock: Clock) -> None:
    """旧池 shutdown 期间出现的新代不能被末尾赋空。"""
    manager = concurrency.TaskManager()
    old = manager._process_pool
    replacement = Mock(_processes={}, _executor_manager_thread=None)

    def replace(**kwargs: Any) -> None:
        """模拟旧代已摘除后，新代在关闭过程中接管管理器。"""
        assert manager._process_pool is None
        manager._process_pool = replacement

    old.shutdown.side_effect = replace
    manager.shutdown_process_pool(wait=False)
    assert manager._process_pool is replacement
    replacement.shutdown.assert_not_called()


def test_expected_pool_cannot_close_replacement_generation(clock: Clock) -> None:
    """旧代快照只能关闭对应 executor，不能误关新代。"""
    manager = concurrency.TaskManager()
    old = manager._process_pool
    replacement = Mock(_processes={}, _executor_manager_thread=None)
    manager._process_pool = replacement
    manager.shutdown_process_pool(wait=False, expected_pool=old)
    assert manager._process_pool is replacement
    old.shutdown.assert_not_called()
    replacement.shutdown.assert_not_called()


def test_same_configuration_keeps_existing_pool(clock: Clock) -> None:
    """显式提交相同配置不创建新代，也不触发无谓回收。"""
    manager = concurrency.get_task_manager(process_workers=2)
    pool = manager._process_pool
    assert concurrency.get_task_manager(process_workers=2) is manager
    assert manager._process_pool is pool
    pool.shutdown.assert_not_called()


def test_explicit_reconfiguration_reclaims_each_generation(clock: Clock) -> None:
    """显式重配先回收旧代，最后的关闭只处理当前代。"""
    manager = concurrency.TaskManager()
    old = manager._process_pool
    manager.configure_process_pool(7)
    current = manager._process_pool
    assert current is not old
    assert manager._process_workers == 7
    old.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
    current.shutdown.assert_not_called()

    manager.shutdown_process_pool(wait=False)
    assert manager._process_pool is None
    old.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
    current.shutdown.assert_called_once_with(wait=False, cancel_futures=True)


def test_concurrent_same_configuration_waits_for_atomic_reconfiguration(
    clock: Clock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发同参重配必须等待首个完整切换，不能观察半更新状态。"""
    manager = concurrency.TaskManager()
    old = manager._process_pool
    shutdown_entered = Event()
    continue_shutdown = Event()
    original_shutdown = manager.shutdown_process_pool

    def block_old_shutdown(
        wait: bool = True,
        cancel_futures: bool = True,
        *,
        expected_pool: Any = None,
        timeout: float = 0.4,
        deadline: float | None = None,
    ) -> None:
        """在旧池回收入口暂停，暴露原子重配的等待窗口。"""
        if expected_pool is None and not shutdown_entered.is_set():
            shutdown_entered.set()
            assert continue_shutdown.wait(1.0)
        original_shutdown(
            wait=wait,
            cancel_futures=cancel_futures,
            expected_pool=expected_pool,
            timeout=timeout,
            deadline=deadline,
        )

    monkeypatch.setattr(manager, "shutdown_process_pool", block_old_shutdown)
    errors: list[BaseException] = []

    def reconfigure() -> None:
        """在后台触发首次池代切换。"""
        try:
            manager.configure_process_pool(7)
        except BaseException as error:
            errors.append(error)

    first = Thread(target=reconfigure)
    second = Thread(target=reconfigure)
    first.start()
    try:
        assert shutdown_entered.wait(1.0)
        assert manager._process_pool is old
        second.start()
        second.join(timeout=0.05)
        assert second.is_alive()
    finally:
        continue_shutdown.set()
        first.join(timeout=1.0)
        if second.ident is not None:
            second.join(timeout=1.0)

    assert not first.is_alive()
    assert not second.is_alive()
    assert errors == []
    assert old.shutdown.call_count == 1
    assert manager._process_workers == 7
    assert manager._process_pool is not old


def test_multiple_managers_share_an_explicit_deadline(clock: Clock) -> None:
    """调用方传入同一截止时间时，多个管理器不能分别重置预算。"""
    managers: list[concurrency.TaskManager] = []
    workers: list[Worker] = []
    for index in range(5):
        manager = concurrency.TaskManager()
        worker = Worker(clock, [], str(index), delayed_kill=index == 0)
        managers.append(manager)
        workers.append(worker)
        manager._process_pool._processes = {index: worker}

    deadline = clock() + 0.4
    for manager in managers:
        manager.shutdown_process_pool(wait=False, timeout=10, deadline=deadline)
    assert clock.now == pytest.approx(0.4)
    assert all(worker.killed for worker in workers)
    assert all(manager._process_pool is None for manager in managers)


def test_executor_manager_thread_uses_remaining_budget(clock: Clock) -> None:
    """executor 管理线程等待计入同一总预算。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    pool._processes = {1: Worker(clock, [], "one")}
    thread = Mock()
    thread.is_alive.return_value = False

    def join(timeout: float) -> None:
        """消耗剩余预算，禁止无界等待。"""
        assert timeout >= 0
        clock.now += timeout

    thread.join.side_effect = join
    pool._executor_manager_thread = thread
    manager.shutdown_process_pool(wait=False, timeout=0.4)
    assert clock.now <= 0.4 + 1e-9
    thread.join.assert_called_once()


def test_empty_shutdown_does_not_recreate_pool(clock: Clock) -> None:
    """重复回收不产生新的 executor。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    manager.shutdown_process_pool(wait=False)
    manager.shutdown_process_pool(wait=False)
    assert manager._process_pool is None
    pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)


def test_shutdown_overhead_consumes_the_shared_budget(clock: Clock) -> None:
    """executor.shutdown 自身耗时也从等待预算中扣除。"""
    manager = concurrency.TaskManager()
    worker = Worker(clock, [], "one")
    manager._process_pool._processes = {1: worker}

    def shutdown(**kwargs: Any) -> None:
        """模拟同步关闭用去大部分预算。"""
        clock.now += 0.35

    manager._process_pool.shutdown.side_effect = shutdown
    manager.shutdown_process_pool(wait=False, timeout=0.4)
    assert clock.now <= 0.4 + 1e-9
    assert worker.killed


def test_closing_original_manager_does_not_close_replacement_singleton(clock: Clock) -> None:
    """实例关闭只处理自身的池，不通过 getter 误关新的全局实例。"""
    original = concurrency.get_task_manager()
    pool = original._process_pool
    concurrency._task_manager = None
    replacement = concurrency.get_task_manager()

    original.shutdown_process_pool(wait=False)
    assert original._process_pool is None
    assert concurrency._task_manager is replacement
    replacement._process_pool.shutdown.assert_not_called()
    pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)


def test_explicit_graceful_shutdown_still_waits(clock: Clock) -> None:
    """保留调用方显式请求的 wait=True 行为。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    worker = Worker(clock, [], "one")
    pool._processes = {1: worker}
    manager.shutdown_process_pool()
    pool.shutdown.assert_called_once_with(wait=True, cancel_futures=True)
    assert worker.alive
    assert not worker.killed


def test_wait_false_escalates_a_pool_already_closing_with_wait_true(clock: Clock) -> None:
    """等待式关闭尚未完成时，wait=False 仍可强制回收同一代 worker。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    worker = Worker(clock, [], "one")
    pool._processes = {1: worker}
    shutdown_entered = Event()
    continue_shutdown = Event()

    def block_graceful_shutdown(**kwargs: Any) -> None:
        """暂停 wait=True，允许另一个线程请求强制关闭。"""
        if kwargs["wait"]:
            shutdown_entered.set()
            assert continue_shutdown.wait(1.0)

    pool.shutdown.side_effect = block_graceful_shutdown
    errors: list[BaseException] = []

    def graceful_shutdown() -> None:
        """在后台启动等待式关闭。"""
        try:
            manager.shutdown_process_pool(wait=True)
        except BaseException as error:
            errors.append(error)

    thread = Thread(target=graceful_shutdown)
    thread.start()
    try:
        assert shutdown_entered.wait(1.0)
        manager.shutdown_process_pool(wait=False)
        assert worker.killed
        assert pool in manager._closing_process_pools
    finally:
        continue_shutdown.set()
        thread.join(timeout=1.0)

    assert not thread.is_alive()
    assert errors == []
    assert pool.shutdown.call_count == 1
    assert pool.shutdown.call_args.kwargs == {"wait": True, "cancel_futures": True}
    assert manager._process_pool is None
    assert pool not in manager._closing_process_pools


def test_concurrent_force_wait_timeout_is_reported_and_retryable(clock: Clock) -> None:
    """非所有者等待强杀超过自身预算时报错，强杀完成后错误代可重试。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    force_entered = Event()
    continue_force = Event()
    original_force = manager._force_close_process_pool

    def block_force(state: Any, *, deadline: float) -> list[Exception]:
        """暂停唯一强杀所有者，让第二个调用在有限预算内等待。"""
        force_entered.set()
        assert continue_force.wait(1.0)
        return original_force(state, deadline=deadline)

    manager._force_close_process_pool = block_force
    force_errors: list[BaseException] = []

    def force_close() -> None:
        """在后台执行唯一强杀所有者。"""
        try:
            manager.shutdown_process_pool(wait=False)
        except BaseException as error:
            force_errors.append(error)

    thread = Thread(target=force_close)
    thread.start()
    try:
        assert force_entered.wait(1.0)
        with pytest.raises(ExceptionGroup, match="进程池关闭失败") as caught:
            manager.shutdown_process_pool(wait=False, timeout=0)
        assert isinstance(caught.value.exceptions[0], TimeoutError)
    finally:
        continue_force.set()
        thread.join(timeout=1.0)

    assert not thread.is_alive()
    assert len(force_errors) == 1
    assert isinstance(force_errors[0], ExceptionGroup)
    assert any(
        isinstance(error, TimeoutError)
        for error in force_errors[0].exceptions
    )
    assert pool in manager._closing_process_pools
    manager.shutdown_process_pool(wait=False)
    assert pool not in manager._closing_process_pools


def test_shutdown_error_is_not_lost_during_concurrent_force_upgrade(clock: Clock) -> None:
    """shutdown(wait=True) 后发出的错误不因并发强杀完成而丢失或摘除代际。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    failure = OSError("late graceful close failure")
    shutdown_entered = Event()
    continue_shutdown = Event()
    def blocked_shutdown(**kwargs: Any) -> None:
        """在另一个线程完成强杀后抛出延迟关闭错误。"""
        shutdown_entered.set()
        assert continue_shutdown.wait(1.0)
        raise failure

    pool.shutdown.side_effect = blocked_shutdown
    graceful_errors: list[BaseException] = []

    def graceful_close() -> None:
        """阻塞等待式关闭，随后抛出唯一的底层异常。"""
        try:
            manager.shutdown_process_pool(wait=True)
        except BaseException as error:
            graceful_errors.append(error)

    thread = Thread(target=graceful_close)
    thread.start()
    try:
        assert shutdown_entered.wait(1.0)
        manager.shutdown_process_pool(wait=False)
        assert pool in manager._closing_process_pools
    finally:
        continue_shutdown.set()
        thread.join(timeout=1.0)

    assert not thread.is_alive()
    assert len(graceful_errors) == 1
    assert isinstance(graceful_errors[0], ExceptionGroup)
    assert graceful_errors[0].exceptions == (failure,)
    assert pool in manager._closing_process_pools


def test_executor_shutdown_failure_still_reaps_workers_and_reports_error(clock: Clock) -> None:
    """executor 关闭失败仍清理已捕获的 worker 和线程，并保留原错误对象。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    failure = OSError("close failed")
    workers = [Worker(clock, [], str(index)) for index in range(2)]
    pool._processes = dict(enumerate(workers))
    pool.shutdown.side_effect = failure
    thread = Mock()
    thread.is_alive.return_value = False
    pool._executor_manager_thread = thread

    with pytest.raises(ExceptionGroup, match="进程池关闭失败") as caught:
        manager.shutdown_process_pool(wait=False)
    assert caught.value.exceptions == (failure,)
    assert manager._process_pool is None
    assert all(worker.killed for worker in workers)
    thread.join.assert_called_once()
    assert 0 < thread.join.call_args.kwargs["timeout"] <= 0.1
    assert clock.now <= 0.4 + 1e-9


def test_lingering_manager_thread_is_reported_without_unbounded_join(clock: Clock) -> None:
    """预算内无法退出时明确报错，不伪装已经终止。"""
    manager = concurrency.TaskManager()
    thread = Mock()
    thread.is_alive.return_value = True
    manager._process_pool._executor_manager_thread = thread
    with pytest.raises(ExceptionGroup, match="进程池关闭失败"):
        manager.shutdown_process_pool(wait=False, timeout=0)
    thread.join.assert_called_once_with(timeout=0)


def test_closed_process_handles_do_not_prevent_other_workers_cleanup(clock: Clock) -> None:
    """管理线程抢先关闭句柄属于已回收竞态，继续处理剩余进程。"""
    closed = Mock()
    closed.is_alive.side_effect = ValueError("process object is closed")
    worker = Worker(clock, [], "live")
    concurrency.TaskManager()._terminate_worker_processes([closed, worker])
    assert worker.killed


def test_signal_failure_still_attempts_other_workers_and_kill(clock: Clock) -> None:
    """一个 terminate 报错仍尝试其它 worker 和强制终止。"""
    failed = Worker(clock, [], "failed")
    failed.terminate = Mock(side_effect=OSError("terminate denied"))
    other = Worker(clock, [], "other")
    with pytest.raises(ExceptionGroup, match="worker 回收失败"):
        concurrency.TaskManager()._terminate_worker_processes([failed, other])
    assert failed.killed and other.killed
    assert clock.now <= 0.4 + 1e-9


def test_pool_shutdown_aggregates_executor_worker_and_thread_failures(clock: Clock) -> None:
    """多处关闭失败全部保留，不能漏掉其它 worker 或跳过线程回收。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    executor_error = OSError("executor failed")
    signal_error = OSError("terminate denied")
    failed = Worker(clock, [], "failed")
    failed.terminate = Mock(side_effect=signal_error)
    other = Worker(clock, [], "other")
    pool._processes = {1: failed, 2: other}
    pool.shutdown.side_effect = executor_error
    thread = Mock()
    thread.is_alive.return_value = True
    pool._executor_manager_thread = thread

    with pytest.raises(ExceptionGroup, match="进程池关闭失败") as caught:
        manager.shutdown_process_pool(wait=False)
    errors = caught.value.exceptions
    assert len(errors) == 3
    assert errors[0] is executor_error
    assert isinstance(errors[1], ExceptionGroup)
    assert errors[1].exceptions == (signal_error,)
    assert isinstance(errors[2], TimeoutError)
    assert failed.killed and other.killed
    assert manager._process_pool is None
    thread.join.assert_called_once()
    assert 0 <= thread.join.call_args.kwargs["timeout"] <= 0.1
    assert clock.now <= 0.4 + 1e-9


@pytest.mark.parametrize("active", [False, True])
def test_shutdown_reclaims_all_registered_generations(clock: Clock, active: bool) -> None:
    """无参关闭必须遍历全部旧代及可选活动代，一代报错不能漏掉其余代。"""
    manager = concurrency.TaskManager()
    pools = [manager._process_pool, Mock(_processes={}, _executor_manager_thread=None)]
    for pool in pools:
        with manager._lock:
            manager._register_closing_process_pool_locked(pool)
    current = Mock(_processes={}, _executor_manager_thread=None) if active else None
    manager._process_pool = current
    failure = OSError("first generation failed")
    pools[0].shutdown.side_effect = failure

    with pytest.raises(ExceptionGroup, match="进程池关闭失败"):
        manager.shutdown_process_pool(wait=False)

    for pool in pools + ([current] if active else []):
        pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
    assert manager._process_pool is None
    assert pools[0] in manager._closing_process_pools
    assert pools[1] not in manager._closing_process_pools


def test_failed_reconfiguration_does_not_publish_new_configuration(clock: Clock) -> None:
    """回收失败不发布新配置，失败代保留至重试成功而不是同参跳过。"""
    manager = concurrency.TaskManager(process_workers=2)
    old = manager._process_pool
    failure = OSError("retry shutdown")
    old.shutdown.side_effect = [failure, None]
    with pytest.raises(ExceptionGroup):
        manager.configure_process_pool(7)
    assert manager._process_workers == 2
    assert manager._process_pool is None
    assert old in manager._closing_process_pools

    manager.configure_process_pool(7)
    assert manager._process_workers == 7
    assert manager._process_pool is not old
    assert old.shutdown.call_count == 2
    assert manager._closing_process_pools == {}


def test_replacement_creation_failure_keeps_configuration_retryable(
    clock: Clock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新池构造失败时不改配置，不保留不可用旧池，并允许同一请求重试。"""
    manager = concurrency.TaskManager(process_workers=2)
    old = manager._process_pool
    replacement = Mock(_processes={}, _executor_manager_thread=None)
    factory = Mock(side_effect=[OSError("constructor failed"), replacement])
    monkeypatch.setattr(concurrency, "ProcessPoolExecutor", factory)
    with pytest.raises(OSError, match="constructor failed"):
        manager.configure_process_pool(7)
    assert manager._process_workers == 2
    assert manager._process_pool is None
    old.shutdown.assert_called_once()
    manager.configure_process_pool(7)
    assert manager._process_pool is replacement
    assert manager._process_workers == 7


async def test_submission_and_reconfiguration_have_no_closed_pool_window(clock: Clock) -> None:
    """提交持有生命周期锁直到 executor 接单，重配不能在取池后插入关闭。"""
    manager = concurrency.TaskManager()
    pool = manager._process_pool
    attempted = Event()
    finished = Event()
    errors: list[BaseException] = []

    def configure() -> None:
        """提交时并发请求切换，记录是否在提交完成前抢先关闭。"""
        attempted.set()
        try:
            manager.configure_process_pool(7)
        except BaseException as error:
            errors.append(error)
        finally:
            finished.set()

    thread = Thread(target=configure)

    def submit(call: Any) -> Future[int]:
        """模拟 loop 的同步 submit 部分，直接检查旧代尚未开始关闭。"""
        thread.start()
        assert attempted.wait(1.0)
        assert not finished.wait(0.05)
        pool.shutdown.assert_not_called()
        result: Future[int] = Future()
        result.set_result(call())
        return result

    pool.submit.side_effect = submit
    try:
        assert await manager.to_process(int, "42", timeout=None) == 42
    finally:
        thread.join(timeout=1.0)
    assert not thread.is_alive()
    assert errors == []
    assert manager._process_pool is not pool
    pool.shutdown.assert_called_once()


async def test_submission_recreates_pool_under_the_same_lifecycle_lock(clock: Clock) -> None:
    """关闭后的首次提交与取池同步创建，不因使用可重入生命周期锁而死锁。"""
    manager = concurrency.TaskManager()
    manager.shutdown_process_pool(wait=False)
    pool = Mock(_processes={}, _executor_manager_thread=None)
    result: Future[int] = Future()
    result.set_result(8)
    pool.submit.return_value = result
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(concurrency, "ProcessPoolExecutor", Mock(return_value=pool))
        assert await manager.to_process(int, "8") == 8
    pool.submit.assert_called_once()
