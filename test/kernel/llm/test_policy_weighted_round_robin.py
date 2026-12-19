"""weighted_round_robin 策略与任务级策略配置的测试模块。

覆盖范围：
- WeightedRoundRobinPolicy：在线平滑加权轮询的权重分布、失败转移
  （未试过的模型优先）、并发安全、参数构造校验（fail-fast）
- resolve_policy：任务级策略 stamp 解析、(策略名, 参数) 实例缓存、
  bool 与 int 缓存键区分
- 配置层：policy / policy_params 字段透传、一致性 fail-fast、
  空值往返兼容
- 请求类接入：LLMRequest / EmbeddingRequest / RerankRequest 经 stamp
  自动选择策略，显式传入 policy 优先
"""

from pathlib import Path
import threading

import pytest
from pydantic import ValidationError

from src.kernel.llm.policy import (
    LoadBalancedPolicy,
    LoadBalancedPolicyParams,
    RoundRobinPolicy,
    WeightedRoundRobinPolicy,
    WeightedRoundRobinPolicyParams,
    create_default_policy,
    create_policy,
    resolve_policy,
)


def _write_and_init(tmp_path: Path, content: str):
    """在独立子目录写入 model.toml 并初始化（避免 auto_update 回写互相干扰）。

    Returns:
        tuple: (ModelConfig, 配置文件路径)。
    """
    from src.core.config.model_config import init_model_config

    task_dir = tmp_path / f"cfg-{abs(hash(content))}"
    task_dir.mkdir()
    path = task_dir / "model.toml"
    path.write_text(content, encoding="utf-8")
    return init_model_config(str(path)), path


_VALID_BASE = """
[[api_providers]]
name = "Test"
base_url = "https://api.test.com/v1"
api_key = "sk-test"

[[models]]
model_identifier = "model-a"
name = "test/model-a"
api_provider = "Test"

[[models]]
model_identifier = "model-b"
name = "test/model-b"
api_provider = "Test"

[model_tasks.actor]
model_list = ["test/model-a", "test/model-b"]
policy = "weighted_round_robin"
policy_params = { weights = { "test/model-a" = 2, "test/model-b" = 1 } }
"""


# ==============================================================================
# WeightedRoundRobinPolicy：在线平滑分布
# ==============================================================================


def test_weighted_smooth_2_1_distribution() -> None:
    """单一 model_set 流上 2:1 权重应产出均匀穿插的平滑循环，比例精确。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 2, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 0, "retry_interval": 0},
    ]
    seq = [
        pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"]
        for _ in range(6)
    ]
    assert seq == ["a", "b", "a", "a", "b", "a"]


def test_weighted_smooth_5_2_ratio() -> None:
    """smooth 5:2 权重在一个周期内比例应精确为 5:2。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 5, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 2, "max_retry": 0, "retry_interval": 0},
    ]
    seq = [
        pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"]
        for _ in range(7)
    ]
    assert seq.count("a") == 5
    assert seq.count("b") == 2


def test_weighted_smooth_via_config_name() -> None:
    """构造参数 weights 按 _config_name 命中，分布正确。"""
    pol = WeightedRoundRobinPolicy(
        WeightedRoundRobinPolicyParams(
            weights={"test/model-a": 2, "test/model-b": 1}
        )
    )
    ms = [
        {"model_identifier": "a", "_config_name": "test/model-a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "_config_name": "test/model-b", "max_retry": 0, "retry_interval": 0},
    ]
    seq = [
        pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"]
        for _ in range(6)
    ]
    assert seq.count("a") == 4 and seq.count("b") == 2


def test_weighted_without_weights_equals_round_robin() -> None:
    """全部缺省权重 1 时退化为普通轮询。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "max_retry": 0, "retry_interval": 0},
    ]
    seq = [
        pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"]
        for _ in range(4)
    ]
    assert seq == ["a", "b", "a", "b"]


def test_weighted_invalid_entry_weight_falls_back_to_1() -> None:
    """entry weight 为非法值（字符串/负数）时回退为 1（防御手搓 model_set）。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": -3, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": "bad", "max_retry": 0, "retry_interval": 0},
    ]
    seq = [
        pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"]
        for _ in range(4)
    ]
    assert seq == ["a", "b", "a", "b"]


def test_weighted_fractional_entry_weight_rejected() -> None:
    """entry weight 为非整数 float（如 2.9）时报错而非静默截断。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 2.9, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "max_retry": 0, "retry_interval": 0},
    ]
    with pytest.raises(ValueError, match="必须是整数"):
        pol.new_session(model_set=ms, request_name="r")


# ==============================================================================
# WeightedRoundRobinPolicy：model_set 指纹隔离（Bug 1 回归）
# ==============================================================================


def test_weighted_different_model_sets_do_not_interfere() -> None:
    """同一 policy 实例、相同 request_name、不同 model_set 交替请求互不串扰。

    回归场景：短集合 [A] 先缓存状态，长集合 [A, B] 后到——在线算法按
    指纹各自持有状态，短集合不会污染长集合的选择（不 IndexError/死循环）。
    """
    pol = WeightedRoundRobinPolicy()
    ms_short = [{"model_identifier": "a", "max_retry": 0, "retry_interval": 0}]
    ms_long = [
        {"model_identifier": "a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "max_retry": 0, "retry_interval": 0},
    ]
    results = []
    for i in range(6):
        ms = ms_short if i % 2 == 0 else ms_long
        step = pol.new_session(model_set=ms, request_name="same-name").first()
        results.append((len(ms), step.model["model_identifier"]))
    # 长集合在 3 次请求中应出现 a 与 b 两种选择（1:1 轮询），短集合恒为 a
    long_choices = {ident for size, ident in results if size == 2}
    assert long_choices == {"a", "b"}
    assert all(ident == "a" for size, ident in results if size == 1)


def test_weighted_same_fingerprint_shares_state() -> None:
    """相同 model_set（相同指纹）的会话共享在线状态，轮转跨请求连续。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 2, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 0, "retry_interval": 0},
    ]
    # request_name 不同但指纹相同 → 状态共享，序列仍是平滑循环
    seq_a = pol.new_session(model_set=ms, request_name="x").first().model["model_identifier"]
    seq_b = pol.new_session(model_set=ms, request_name="y").first().model["model_identifier"]
    seq_a2 = pol.new_session(model_set=ms, request_name="x").first().model["model_identifier"]
    assert (seq_a, seq_b, seq_a2) == ("a", "b", "a")


# ==============================================================================
# WeightedRoundRobinPolicy：失败处理（未试过的模型优先）
# ==============================================================================


def test_weighted_switch_prefers_untried_model() -> None:
    """失败切换优先选择本会话未试过的模型，保证每模型至少一次额度。

    回归场景（qingfeng 意见）：首选高权重模型失败后，即使加权序列上
    仍是该模型（权重占优），也应切换到未试过的低权重模型。
    """
    pol = WeightedRoundRobinPolicy(
        WeightedRoundRobinPolicyParams(weights={"a": 10, "b": 1})
    )
    ms = [
        {"model_identifier": "a", "_config_name": "a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "_config_name": "b", "max_retry": 0, "retry_interval": 0},
    ]
    s = pol.new_session(model_set=ms, request_name="r")
    first_step = s.first()
    assert first_step.model["model_identifier"] == "a"  # 10:1 首选必是 a
    switch_step = s.next_after_error(RuntimeError("x"))
    assert switch_step.meta.get("switch")
    # 序列上 a 占优，但 b 未试过 → 必须切到 b
    assert switch_step.model["model_identifier"] == "b"
    exhausted = s.next_after_error(RuntimeError("y"))
    assert exhausted.model is None
    assert exhausted.meta == {"reason": "exhausted"}


def test_weighted_switch_visits_every_model_once_three_models() -> None:
    """回归（qingfeng 12-13 意见）：切换后必须把新模型记入已试集合。

    三模型 [a, b, c] 全部失败时，切换序列应为 a→b→c；若切换后漏记
    _tried_indices，第二轮会反复选中 b（untried 仍是 [b, c]），c 的
    独立尝试额度被抢占。
    """
    pol = WeightedRoundRobinPolicy(
        WeightedRoundRobinPolicyParams(weights={"a": 10, "b": 5, "c": 1})
    )
    ms = [
        {"model_identifier": "a", "_config_name": "a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "_config_name": "b", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "c", "_config_name": "c", "max_retry": 0, "retry_interval": 0},
    ]
    s = pol.new_session(model_set=ms, request_name="r")
    seq = [s.first().model["model_identifier"]]
    while True:
        step = s.next_after_error(RuntimeError("fail"))
        if step.model is None:
            assert step.meta == {"reason": "exhausted"}
            break
        seq.append(step.model["model_identifier"])
    # 每个模型恰好一次，共 3 次尝试（max_retry=0, 3 模型 → max_total=3）
    assert seq == ["a", "b", "c"]


def test_weighted_retries_same_model_before_switch() -> None:
    """max_retry=1 时先同模型重试，再切换到不同模型。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "max_retry": 1, "retry_interval": 0},
        {"model_identifier": "b", "max_retry": 1, "retry_interval": 0},
    ]
    for _ in range(8):
        s = pol.new_session(model_set=ms, request_name="r")
        first_id = s.first().model["model_identifier"]
        retry_step = s.next_after_error(RuntimeError("x"))
        assert retry_step.model["model_identifier"] == first_id
        assert retry_step.meta.get("retry")
        switch_step = s.next_after_error(RuntimeError("x"))
        assert switch_step.model["model_identifier"] != first_id
        assert switch_step.meta.get("switch")


def test_weighted_weight_does_not_inflate_attempts() -> None:
    """权重不影响最大尝试次数（高权重模型 max_retry=0 仍为 2 次尝试）。"""
    pol = WeightedRoundRobinPolicy(
        WeightedRoundRobinPolicyParams(weights={"a": 100, "b": 1})
    )
    ms = [
        {"model_identifier": "a", "_config_name": "a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "_config_name": "b", "max_retry": 0, "retry_interval": 0},
    ]
    s = pol.new_session(model_set=ms, request_name="r")
    s.first()
    assert s.next_after_error(RuntimeError("x")).model is not None
    assert s.next_after_error(RuntimeError("y")).model is None


def test_weighted_single_model_no_switch_needed() -> None:
    """单模型场景：重试耗尽后正常耗尽，无死循环。"""
    pol = WeightedRoundRobinPolicy()
    ms = [{"model_identifier": "a", "weight": 5, "max_retry": 2, "retry_interval": 0}]
    s = pol.new_session(model_set=ms, request_name="r")
    assert s.first().model["model_identifier"] == "a"
    assert s.next_after_error(RuntimeError("x")).model["model_identifier"] == "a"
    assert s.next_after_error(RuntimeError("x")).model["model_identifier"] == "a"
    assert s.next_after_error(RuntimeError("y")).model is None


def test_weighted_invalid_model_set() -> None:
    """model_set 非法输入的校验与 RoundRobinPolicy 一致。"""
    pol = WeightedRoundRobinPolicy()
    with pytest.raises(ValueError, match="model_set 必须是非空 list\\[dict\\]"):
        pol.new_session(model_set="not_a_list", request_name="req")
    with pytest.raises(ValueError, match="model_set 必须是非空 list\\[dict\\]"):
        pol.new_session(model_set=[], request_name="req")
    with pytest.raises(ValueError, match="model_set 必须是 list\\[dict\\]"):
        pol.new_session(model_set=["not_a_dict"], request_name="req")


# ==============================================================================
# WeightedRoundRobinPolicy：并发安全
# ==============================================================================


def test_weighted_concurrent_distribution() -> None:
    """多线程并发请求下 1:1 权重分布应精确均衡。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "max_retry": 0, "retry_interval": 0},
    ]
    results: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        local = [
            pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"]
            for _ in range(50)
        ]
        with lock:
            results.extend(local)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 400
    assert results.count("a") == 200
    assert results.count("b") == 200


# ==============================================================================
# WeightedRoundRobinPolicy：参数模型校验（fail-fast）
# ==============================================================================


def test_policy_validates_weights_via_params_model() -> None:
    """策略参数由 Pydantic 模型校验（fail-fast）。"""
    with pytest.raises(ValidationError):
        WeightedRoundRobinPolicyParams(weights="bad")
    with pytest.raises(ValidationError):
        WeightedRoundRobinPolicyParams(weights={"a": 0})
    with pytest.raises(ValidationError):
        WeightedRoundRobinPolicyParams(weights={"a": True})
    with pytest.raises(ValidationError):
        WeightedRoundRobinPolicyParams(weights={"a": "2"})
    with pytest.raises(ValidationError):
        WeightedRoundRobinPolicyParams(weights={"a": 1.0})
    with pytest.raises(ValidationError):
        WeightedRoundRobinPolicyParams(weights={"a": -1})
    with pytest.raises(ValueError, match="没有任何模型配置名命中"):
        WeightedRoundRobinPolicy(
            WeightedRoundRobinPolicyParams(weights={"ghost": 2})
        ).new_session(
            model_set=[{"model_identifier": "a", "_config_name": "a"}],
            request_name="x",
        )


def test_policy_no_longer_accepts_algorithm_param() -> None:
    """sequence 变体已删除：algorithm 参数不再存在（extra=forbid 拦截）。"""
    with pytest.raises(ValidationError, match="algorithm"):
        create_policy("weighted_round_robin", {"algorithm": "smooth"})


# ==============================================================================
# create_policy 注册
# ==============================================================================


def test_create_policy_supports_weighted_round_robin() -> None:
    """create_policy 能按名创建加权轮询并透传参数。"""
    pol = create_policy("weighted_round_robin", {"weights": {"a": 2}})
    assert isinstance(pol, WeightedRoundRobinPolicy)
    assert pol._weights_map == {"a": 2}

    pol_default = create_policy("weighted_round_robin")
    assert isinstance(pol_default, WeightedRoundRobinPolicy)
    assert pol_default._weights_map is None


def test_create_policy_rejects_unknown_name() -> None:
    """未知策略名报错（fail-fast）。"""
    with pytest.raises(ValueError, match="Unsupported llm policy"):
        create_policy("nope")


# ==============================================================================
# resolve_policy：stamp 解析与实例缓存
# ==============================================================================


def test_resolve_policy_uses_stamp_and_caches_instance() -> None:
    """带 stamp 的 model_set 解析出对应策略，且同 (名, 参数) 共享实例。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "weighted_round_robin",
            "_policy_params": {"weights": {"a": 2}},
        }
    ]
    p1 = resolve_policy(ms)
    p2 = resolve_policy(ms)
    assert isinstance(p1, WeightedRoundRobinPolicy)
    assert p1 is p2


def test_resolve_policy_different_params_get_different_instances() -> None:
    """不同参数组合各自缓存实例，互不串扰。"""
    ms_a = [{"model_identifier": "a", "_policy_name": "weighted_round_robin", "_policy_params": {"weights": {"a": 2}}}]
    ms_b = [{"model_identifier": "a", "_policy_name": "weighted_round_robin", "_policy_params": {"weights": {"a": 5}}}]
    p_a = resolve_policy(ms_a)
    p_b = resolve_policy(ms_b)
    assert p_a is not p_b


def test_resolve_policy_bool_and_int_keys_are_distinct() -> None:
    """回归：True 与 1 缓存键碰撞会跳过构造校验——现在必须区分。

    先缓存合法参数 {"x": 1}，再用 {"x": True} 请求：若键碰撞则直接命中
    缓存不报错；修复后 bool 带类型标记，应触发参数模型 fail-fast。
    """
    ms_ok = [{"model_identifier": "a", "_policy_name": "load_balanced", "_policy_params": {"latency_weight": 1}}]
    resolve_policy(ms_ok)
    ms_bad = [{"model_identifier": "a", "_policy_name": "load_balanced", "_policy_params": {"latency_weight": True}}]
    with pytest.raises(ValidationError, match="latency_weight"):
        resolve_policy(ms_bad)


def test_resolve_policy_without_stamp_falls_back_to_default() -> None:
    """无 stamp 时回退到全局默认策略单例。"""
    ms = [{"model_identifier": "a"}]
    assert resolve_policy(ms) is create_default_policy()
    assert resolve_policy([]) is create_default_policy()


def test_resolve_policy_rejects_unknown_policy_name() -> None:
    """stamp 携带未知策略名时报错（fail-fast）。"""
    ms = [{"model_identifier": "a", "_policy_name": "nope", "_policy_params": {}}]
    with pytest.raises(ValueError, match="Unsupported llm policy"):
        resolve_policy(ms)


def test_resolve_policy_rejects_unknown_params() -> None:
    """stamp 携带未知参数名时报错（fail-fast），并提示可用参数。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "weighted_round_robin",
            "_policy_params": {"bad_param": 1},
        }
    ]
    with pytest.raises(ValueError, match="bad_param"):
        resolve_policy(ms)


def test_resolve_policy_rejects_unknown_params_for_load_balanced() -> None:
    """load_balanced 的未知参数同样报错。"""
    ms = [{"model_identifier": "a", "_policy_name": "load_balanced", "_policy_params": {"nonexistent": 2}}]
    with pytest.raises(ValueError, match="nonexistent"):
        resolve_policy(ms)


def test_resolve_policy_accepts_valid_load_balanced_params() -> None:
    """load_balanced 的合法参数正常透传。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "load_balanced",
            "_policy_params": {"latency_weight": 123.0},
        }
    ]
    pol = resolve_policy(ms)
    assert isinstance(pol, LoadBalancedPolicy)
    assert pol.latency_weight == 123.0


def test_resolve_policy_non_list_model_set_falls_back() -> None:
    """model_set 非 list 或首元素非 dict 时回退默认策略。"""
    assert resolve_policy("bad") is create_default_policy()
    assert resolve_policy(["not_a_dict"]) is create_default_policy()


# ==============================================================================
# 各策略参数模型校验
# ==============================================================================


def test_load_balanced_validates_negative_params() -> None:
    """load_balanced 拒绝负数参数。"""
    with pytest.raises(ValidationError, match="latency_weight"):
        LoadBalancedPolicyParams(latency_weight=-1)
    with pytest.raises(ValidationError, match="penalty_weight"):
        LoadBalancedPolicyParams(penalty_weight=-0.5)


def test_load_balanced_validates_non_numeric_params() -> None:
    """load_balanced 拒绝非数值参数。"""
    with pytest.raises(ValidationError, match="usage_penalty_weight"):
        LoadBalancedPolicyParams(usage_penalty_weight="1000")
    with pytest.raises(ValidationError, match="critical_penalty_multiplier"):
        LoadBalancedPolicyParams(critical_penalty_multiplier=True)


def test_load_balanced_validates_non_finite_params() -> None:
    """load_balanced 拒绝 inf/nan。"""
    with pytest.raises(ValidationError, match="latency_weight"):
        LoadBalancedPolicyParams(latency_weight=float("inf"))
    with pytest.raises(ValidationError, match="latency_weight"):
        LoadBalancedPolicyParams(latency_weight=float("nan"))


def test_load_balanced_invalid_params_fail_fast_via_resolve() -> None:
    """非法值经 resolve_policy 即时报错（构造阶段 fail-fast）。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "load_balanced",
            "_policy_params": {"latency_weight": -1},
        }
    ]
    with pytest.raises(ValueError, match="latency_weight"):
        resolve_policy(ms)


def test_round_robin_accepts_empty_params() -> None:
    """round_robin 无参数，空 params 正常工作。"""
    ms = [{"model_identifier": "a", "_policy_name": "round_robin", "_policy_params": {}}]
    pol = resolve_policy(ms)
    assert isinstance(pol, RoundRobinPolicy)
    step = pol.new_session(model_set=ms, request_name="r").first()
    assert step.model["model_identifier"] == "a"


def test_round_robin_rejects_unknown_params() -> None:
    """round_robin 不认识任何参数，传了就报错（extra=forbid 拦截）。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "round_robin",
            "_policy_params": {"nonexistent": 1},
        }
    ]
    with pytest.raises(ValueError, match="nonexistent"):
        resolve_policy(ms)


# ==============================================================================
# 配置层：权重解析 / stamp / fail-fast
# ==============================================================================


def _write_and_init_config(tmp_path: Path, content: str):
    """独立子目录写入并初始化，返回 (config, path)。"""
    return _write_and_init(tmp_path, content)


def test_config_task_weights_and_stamp(tmp_path: Path) -> None:
    """policy_params 经 Pydantic 校验后写入 stamp，entry 携带 _config_name 供策略查权重。"""
    config, _ = _write_and_init_config(tmp_path, _VALID_BASE)
    ms = config.get_task("actor")
    assert [e["_config_name"] for e in ms] == ["test/model-a", "test/model-b"]
    assert ms[0]["_policy_name"] == "weighted_round_robin"
    # policy_params 经校验后写入 stamp（weights 也是参数模型字段）
    assert ms[0]["_policy_params"] == {
        "weights": {"test/model-a": 2, "test/model-b": 1},
    }
    # 权重由策略在 session 阶段按 _config_name 解析
    pol = resolve_policy(ms)
    seq = [
        pol.new_session(model_set=ms, request_name="w").first().model["_config_name"]
        for _ in range(6)
    ]
    assert seq.count("test/model-a") == 4 and seq.count("test/model-b") == 2


def test_config_end_to_end_resolve(tmp_path: Path) -> None:
    """配置层到 kernel resolve_policy 的端到端链路。"""
    config, _ = _write_and_init_config(tmp_path, _VALID_BASE)
    pol = resolve_policy(config.get_task("actor"))
    assert isinstance(pol, WeightedRoundRobinPolicy)
    assert pol._weights_map == {"test/model-a": 2, "test/model-b": 1}


def test_config_task_without_new_fields_is_backward_compatible(tmp_path: Path) -> None:
    """未配置新字段的任务：无 stamp，走全局默认策略，行为与现状一致。"""
    content = _VALID_BASE + '\n[model_tasks.utils]\nmodel_list = ["test/model-a"]\n'
    config, _ = _write_and_init_config(tmp_path, content)
    ms = config.get_task("utils")
    assert "_policy_name" not in ms[0]
    assert ms[0]["_config_name"] == "test/model-a"
    assert resolve_policy(ms) is create_default_policy()


def test_config_params_without_policy_inherits_global_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只配 policy_params 不配 policy -> 继承全局 default_policy（回归）。

    全局 default_policy = weighted_round_robin 时，任务级 weights 应生效，
    而不是被静默丢弃退化为等权轮询。
    """
    from types import SimpleNamespace

    content = _VALID_BASE.replace('policy = "weighted_round_robin"\n', "")
    config, _ = _write_and_init_config(tmp_path, content)

    fake_core = SimpleNamespace(
        llm=SimpleNamespace(default_policy="weighted_round_robin")
    )
    monkeypatch.setattr(
        "src.core.config.get_core_config", lambda: fake_core
    )
    ms = config.get_task("actor")
    assert ms[0]["_policy_name"] == "weighted_round_robin"
    pol = resolve_policy(ms)
    assert isinstance(pol, WeightedRoundRobinPolicy)
    assert pol._weights_map == {"test/model-a": 2, "test/model-b": 1}
    seq = [
        pol.new_session(model_set=ms, request_name="w").first().model["_config_name"]
        for _ in range(6)
    ]
    assert seq.count("test/model-a") == 4 and seq.count("test/model-b") == 2


def test_config_params_inherited_global_policy_param_mismatch_fails_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """继承的全局策略不接受任务级参数时，get_task 解析阶段报错（fail-fast）。

    全局 default_policy = round_robin 不接受任何参数，任务却配了
    policy_params -> get_task 经 Pydantic 参数模型校验报错。
    """
    from types import SimpleNamespace

    content = _VALID_BASE.replace('policy = "weighted_round_robin"\n', "")
    config, _ = _write_and_init_config(tmp_path, content)

    fake_core = SimpleNamespace(llm=SimpleNamespace(default_policy="round_robin"))
    monkeypatch.setattr(
        "src.core.config.get_core_config", lambda: fake_core
    )
    with pytest.raises(ValueError, match="weights"):
        config.get_task("actor")


def test_config_empty_values_round_trip(tmp_path: Path) -> None:
    """未配置新字段时往返渲染不产生非法值，二次加载仍为空默认。"""
    content = _VALID_BASE.replace(
        """policy = "weighted_round_robin"
policy_params = { weights = { "test/model-a" = 2, "test/model-b" = 1 } }
""",
        "",
    )
    config, path = _write_and_init_config(tmp_path, content)
    task = config.model_tasks.get_task("actor")
    assert task.policy == ""
    assert task.policy_params == {}
    # 二次加载（往返渲染后）必须不抛错且值保持（此前该断言被 skip）
    from src.core.config.model_config import init_model_config

    config2 = init_model_config(str(path))
    task2 = config2.model_tasks.get_task("actor")
    assert task2.policy == "" and task2.policy_params == {}


def test_config_weights_none_matched_fails_fast(tmp_path: Path) -> None:
    """weights 的模型名全部拼错 -> 配置加载阶段即报错。

    部分命中属合法行为（未命中的模型回退权重 1，见 partial_match 用例）；
    策略层仍保留"全不命中"的运行时兜底，覆盖直接构造 model_set 的调用方。
    """
    content = _VALID_BASE.replace(
        'weights = { "test/model-a" = 2, "test/model-b" = 1 }',
        'weights = { "wrong-name-1" = 2, "wrong-name-2" = 1 }',
    )
    with pytest.raises(ValueError, match="没有任何模型配置名命中"):
        _write_and_init_config(tmp_path, content)


def test_config_weights_partial_match_still_applies(tmp_path: Path) -> None:
    """weights 部分命中时合法：未命中的模型回退权重 1。"""
    content = _VALID_BASE.replace(
        'weights = { "test/model-a" = 2, "test/model-b" = 1 }',
        'weights = { "test/model-a" = 3 }',
    )
    config, _ = _write_and_init_config(tmp_path, content)
    ms = config.get_task("actor")
    pol = resolve_policy(ms)
    seq = [
        pol.new_session(model_set=ms, request_name="p").first().model["_config_name"]
        for _ in range(4)
    ]
    assert seq.count("test/model-a") == 3 and seq.count("test/model-b") == 1


# ==============================================================================
# 请求类接入：LLMRequest / EmbeddingRequest / RerankRequest 经 stamp 选择策略
# ==============================================================================


def _make_valid_entry(**extra) -> dict:
    """构造一个通过 _validate_model_entry 校验的最小 model_entry。"""
    entry = {
        "api_provider": "p",
        "base_url": "https://example.com/v1",
        "model_identifier": "m",
        "api_key": "k",
        "client_type": "openai",
        "max_retry": 0,
        "timeout": 1.0,
        "retry_interval": 0.0,
        "price_in": 0.0,
        "price_out": 0.0,
        "temperature": 0.7,
        "max_tokens": 10,
        "extra_params": {},
    }
    entry.update(extra)
    return entry


def test_llm_request_resolves_policy_from_stamp() -> None:
    """LLMRequest 在 policy 未指定时按 model_set 上的 stamp 解析策略。"""
    from src.kernel.llm import LLMRequest

    ms = [
        _make_valid_entry(
            _config_name="a",
            _policy_name="weighted_round_robin",
            _policy_params={"weights": {"a": 2}},
        )
    ]
    req = LLMRequest(ms, request_name="stamp-test", enable_metrics=False)
    assert isinstance(req.policy, WeightedRoundRobinPolicy)
    assert req.policy._weights_map == {"a": 2}


def test_llm_request_explicit_policy_wins() -> None:
    """显式传入 policy 时优先于 stamp。"""
    from src.kernel.llm import LLMRequest

    ms = [_make_valid_entry(_policy_name="round_robin", _policy_params={})]
    explicit = RoundRobinPolicy()
    req = LLMRequest(ms, request_name="explicit", policy=explicit, enable_metrics=False)
    assert req.policy is explicit


def test_llm_request_without_stamp_uses_default_policy() -> None:
    """无 stamp 的 model_set 仍走全局默认策略。"""
    from src.kernel.llm import LLMRequest

    req = LLMRequest([_make_valid_entry()], request_name="default", enable_metrics=False)
    assert req.policy is create_default_policy()


def test_embedding_request_resolves_policy_from_stamp() -> None:
    """EmbeddingRequest 同样支持 stamp 解析。"""
    from src.kernel.llm import EmbeddingRequest

    ms = [_make_valid_entry(_policy_name="round_robin", _policy_params={})]
    req = EmbeddingRequest(ms, request_name="emb", enable_metrics=False)
    assert isinstance(req.policy, RoundRobinPolicy)


def test_rerank_request_resolves_policy_from_stamp() -> None:
    """RerankRequest 同样支持 stamp 解析。"""
    from src.kernel.llm import RerankRequest

    ms = [_make_valid_entry(_policy_name="round_robin", _policy_params={})]
    req = RerankRequest(ms, request_name="rerank", enable_metrics=False)
    assert isinstance(req.policy, RoundRobinPolicy)
