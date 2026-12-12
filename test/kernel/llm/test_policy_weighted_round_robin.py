import threading
from pathlib import Path

import pytest

from src.kernel.llm.policy import (
    LoadBalancedPolicy,
    RoundRobinPolicy,
    WeightedRoundRobinPolicy,
    create_default_policy,
    create_policy,
    resolve_policy,
)


def _make_ms(*identifiers: str, weight_key: bool = True, max_retry: int = 0) -> list[dict]:
    """构造带权重的 model_set，权重按传入顺序为 1, 2, 3, ... 循环。"""
    ms = []
    for i, ident in enumerate(identifiers):
        entry = {"model_identifier": ident, "max_retry": max_retry, "retry_interval": 0}
        if weight_key:
            entry["weight"] = (i % 3) + 1
        ms.append(entry)
    return ms


# ==============================================================================
# WeightedRoundRobinPolicy：分布
# ==============================================================================


def test_weighted_smooth_2_1_distribution():
    """smooth 算法 2:1 权重下应产出均匀穿插的 a b a 循环。"""
    pol = WeightedRoundRobinPolicy(algorithm="smooth")
    ms = [
        {"model_identifier": "a", "weight": 2, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 0, "retry_interval": 0},
    ]
    seq = [pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"] for _ in range(6)]
    assert seq == ["a", "b", "a", "a", "b", "a"]


def test_weighted_sequence_2_1_distribution():
    """sequence 算法 2:1 权重下按展开序列循环。"""
    pol = WeightedRoundRobinPolicy(algorithm="sequence")
    ms = [
        {"model_identifier": "a", "weight": 2, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 0, "retry_interval": 0},
    ]
    seq = [pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"] for _ in range(6)]
    assert seq == ["a", "a", "b", "a", "a", "b"]


def test_weighted_smooth_5_2_ratio():
    """smooth 5:2 权重在一个周期内比例应精确为 5:2。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 5, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 2, "max_retry": 0, "retry_interval": 0},
    ]
    seq = [pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"] for _ in range(7)]
    assert seq.count("a") == 5
    assert seq.count("b") == 2


def test_weighted_without_weights_equals_round_robin():
    """全部缺省权重 1 时退化为普通轮询。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "max_retry": 0, "retry_interval": 0},
    ]
    seq = [pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"] for _ in range(4)]
    assert seq == ["a", "b", "a", "b"]


def test_weighted_invalid_weight_falls_back_to_1():
    """非法 weight 值回退为 1（防御直接构造 model_set 的调用方）。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": -3, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": "bad", "max_retry": 0, "retry_interval": 0},
    ]
    seq = [pol.new_session(model_set=ms, request_name="r").first().model["model_identifier"] for _ in range(4)]
    assert seq == ["a", "b", "a", "b"]


def test_weighted_invalid_algorithm_rejected():
    """非法 algorithm 值在构造时即报错（fail-fast）。"""
    with pytest.raises(ValueError, match="algorithm"):
        WeightedRoundRobinPolicy(algorithm="bad")


# ==============================================================================
# WeightedRoundRobinPolicy：失败处理
# ==============================================================================


def test_weighted_switches_to_different_model_after_error():
    """max_retry=0 时第一次错误应切换到不同模型，多次错误后耗尽。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 3, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 0, "retry_interval": 0},
    ]
    for _ in range(8):  # 覆盖多个轮转起点
        s = pol.new_session(model_set=ms, request_name="r")
        first_id = s.first().model["model_identifier"]
        second = s.next_after_error(RuntimeError("x"))
        assert second.meta.get("switch")
        assert second.model["model_identifier"] != first_id
        third = s.next_after_error(RuntimeError("y"))
        assert third.model is None
        assert third.meta == {"reason": "exhausted"}


def test_weighted_retries_same_model_before_switch():
    """max_retry=1 时先同模型重试，再切换到不同模型。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 3, "max_retry": 1, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 1, "retry_interval": 0},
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


def test_weighted_weight_does_not_inflate_attempts():
    """权重不影响最大尝试次数（3:1 权重的两模型 max_retry=0 仍为 2 次尝试）。"""
    pol = WeightedRoundRobinPolicy()
    ms = [
        {"model_identifier": "a", "weight": 100, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 0, "retry_interval": 0},
    ]
    s = pol.new_session(model_set=ms, request_name="r")
    s.first()
    assert s.next_after_error(RuntimeError("x")).model is not None
    assert s.next_after_error(RuntimeError("y")).model is None


def test_weighted_single_model_no_infinite_loop():
    """单模型场景下切换不会死循环，重试耗尽后正常停止。"""
    pol = WeightedRoundRobinPolicy()
    ms = [{"model_identifier": "a", "weight": 5, "max_retry": 2, "retry_interval": 0}]
    s = pol.new_session(model_set=ms, request_name="r")
    assert s.first().model["model_identifier"] == "a"
    assert s.next_after_error(RuntimeError("x")).model["model_identifier"] == "a"
    assert s.next_after_error(RuntimeError("x")).model["model_identifier"] == "a"
    assert s.next_after_error(RuntimeError("y")).model is None


def test_weighted_invalid_model_set():
    """model_set 非法输入的校验与 RoundRobinPolicy 一致。"""
    pol = WeightedRoundRobinPolicy()
    with pytest.raises(ValueError, match="model_set 必须是非空 list\\[dict\\]"):
        pol.new_session(model_set="not_a_list", request_name="req")
    with pytest.raises(ValueError, match="model_set 必须是非空 list\\[dict\\]"):
        pol.new_session(model_set=[], request_name="req")
    with pytest.raises(ValueError, match="model_set 必须是 list\\[dict\\]"):
        pol.new_session(model_set=["not_a_dict"], request_name="req")


# ==============================================================================
# WeightedRoundRobinPolicy：并发与 request_name 隔离
# ==============================================================================


def test_weighted_concurrent_distribution():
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


def test_weighted_request_names_are_isolated():
    """不同 request_name 的轮转计数互不影响。"""
    pol = WeightedRoundRobinPolicy(algorithm="sequence")
    ms = [
        {"model_identifier": "a", "weight": 2, "max_retry": 0, "retry_interval": 0},
        {"model_identifier": "b", "weight": 1, "max_retry": 0, "retry_interval": 0},
    ]
    seq_a = [pol.new_session(model_set=ms, request_name="a").first().model["model_identifier"] for _ in range(3)]
    seq_b = [pol.new_session(model_set=ms, request_name="b").first().model["model_identifier"] for _ in range(3)]
    assert seq_a == ["a", "a", "b"]
    assert seq_b == ["a", "a", "b"]


# ==============================================================================
# create_policy 注册
# ==============================================================================


def test_create_policy_supports_weighted_round_robin():
    """create_policy 能按名创建加权轮询并透传参数。"""
    pol = create_policy("weighted_round_robin", algorithm="sequence")
    assert isinstance(pol, WeightedRoundRobinPolicy)
    assert pol._algorithm == "sequence"

    pol_default = create_policy("weighted_round_robin")
    assert isinstance(pol_default, WeightedRoundRobinPolicy)
    assert pol_default._algorithm == "smooth"


def test_create_policy_rejects_unknown_name():
    """未知策略名报错（fail-fast）。"""
    with pytest.raises(ValueError, match="Unsupported llm policy"):
        create_policy("nope")


# ==============================================================================
# resolve_policy：stamp 解析与实例缓存
# ==============================================================================


def test_resolve_policy_uses_stamp_and_caches_instance():
    """带 stamp 的 model_set 解析出对应策略，且同 (名, 参数) 共享实例。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "weighted_round_robin",
            "_policy_params": {"algorithm": "smooth"},
        }
    ]
    p1 = resolve_policy(ms)
    p2 = resolve_policy(ms)
    assert isinstance(p1, WeightedRoundRobinPolicy)
    assert p1 is p2


def test_resolve_policy_different_params_get_different_instances():
    """不同参数组合各自缓存实例，互不串扰。"""
    ms_smooth = [{"model_identifier": "a", "_policy_name": "weighted_round_robin", "_policy_params": {"algorithm": "smooth"}}]
    ms_seq = [{"model_identifier": "a", "_policy_name": "weighted_round_robin", "_policy_params": {"algorithm": "sequence"}}]
    p_smooth = resolve_policy(ms_smooth)
    p_seq = resolve_policy(ms_seq)
    assert p_smooth is not p_seq
    assert p_smooth._algorithm == "smooth"
    assert p_seq._algorithm == "sequence"


def test_resolve_policy_without_stamp_falls_back_to_default():
    """无 stamp 时回退到全局默认策略单例。"""
    ms = [{"model_identifier": "a"}]
    assert resolve_policy(ms) is create_default_policy()
    assert resolve_policy([]) is create_default_policy()


def test_resolve_policy_rejects_unknown_policy_name():
    """stamp 携带未知策略名时报错（fail-fast）。"""
    ms = [{"model_identifier": "a", "_policy_name": "nope", "_policy_params": {}}]
    with pytest.raises(ValueError, match="Unsupported llm policy"):
        resolve_policy(ms)


def test_resolve_policy_rejects_unknown_params():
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


def test_resolve_policy_rejects_unknown_params_for_load_balanced():
    """load_balanced 的未知参数同样报错。"""
    ms = [{"model_identifier": "a", "_policy_name": "load_balanced", "_policy_params": {"nonexistent": 2}}]
    with pytest.raises(ValueError, match="nonexistent"):
        resolve_policy(ms)


def test_resolve_policy_accepts_valid_load_balanced_params():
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


def test_resolve_policy_non_list_model_set_falls_back():
    """model_set 非 list 或首元素非 dict 时回退默认策略。"""
    assert resolve_policy("bad") is create_default_policy()
    assert resolve_policy(["not_a_dict"]) is create_default_policy()


# ==============================================================================
# 各策略参数自治校验（配置归策略所有）
# ==============================================================================


def test_load_balanced_validates_negative_params():
    """load_balanced 拒绝负数参数。"""
    with pytest.raises(ValueError, match="latency_weight"):
        LoadBalancedPolicy(latency_weight=-1)
    with pytest.raises(ValueError, match="penalty_weight"):
        LoadBalancedPolicy(penalty_weight=-0.5)


def test_load_balanced_validates_non_numeric_params():
    """load_balanced 拒绝非数值参数。"""
    with pytest.raises(ValueError, match="必须是数值"):
        LoadBalancedPolicy(usage_penalty_weight="1000")
    with pytest.raises(ValueError, match="必须是数值"):
        LoadBalancedPolicy(critical_penalty_multiplier=True)


def test_load_balanced_validates_non_finite_params():
    """load_balanced 拒绝 inf/nan。"""
    with pytest.raises(ValueError, match="有限数值"):
        LoadBalancedPolicy(latency_weight=float("inf"))
    with pytest.raises(ValueError, match="有限数值"):
        LoadBalancedPolicy(latency_weight=float("nan"))


def test_load_balanced_accepts_valid_params_via_resolve():
    """合法参数经 resolve_policy 正常透传并生效。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "load_balanced",
            "_policy_params": {
                "latency_weight": 123.0,
                "critical_penalty_multiplier": 8,
            },
        }
    ]
    pol = resolve_policy(ms)
    assert isinstance(pol, LoadBalancedPolicy)
    assert pol.latency_weight == 123.0
    assert pol.critical_penalty_multiplier == 8.0


def test_load_balanced_invalid_params_fail_fast_via_resolve():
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


def test_round_robin_accepts_empty_params():
    """round_robin 无参数，空 params 正常工作。"""
    ms = [{"model_identifier": "a", "_policy_name": "round_robin", "_policy_params": {}}]
    pol = resolve_policy(ms)
    assert isinstance(pol, RoundRobinPolicy)
    step = pol.new_session(model_set=ms, request_name="r").first()
    assert step.model["model_identifier"] == "a"


def test_round_robin_rejects_unknown_params():
    """round_robin 不认识任何参数，传了就报错（inspect 拼写检查）。"""
    ms = [
        {
            "model_identifier": "a",
            "_policy_name": "round_robin",
            "_policy_params": {"nonexistent": 1},
        }
    ]
    with pytest.raises(ValueError, match="nonexistent"):
        resolve_policy(ms)


def test_weighted_policy_validates_algorithm_in_constructor():
    """weighted 策略自校验 algorithm 合法性。"""
    with pytest.raises(ValueError, match="algorithm"):
        WeightedRoundRobinPolicy(algorithm="invalid")


# ==============================================================================
# 配置层：权重解析 / stamp / fail-fast
# ==============================================================================


def _write_and_init(tmp_path: Path, content: str):
    """在独立子目录写入 model.toml 并初始化（避免 auto_update 回写互相干扰）。"""
    from src.core.config.model_config import init_model_config

    task_dir = tmp_path / f"cfg-{abs(hash(content))}"
    task_dir.mkdir()
    path = task_dir / "model.toml"
    path.write_text(content, encoding="utf-8")
    return init_model_config(str(path))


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
policy_params = { algorithm = "sequence", weights = { "test/model-a" = 2, "test/model-b" = 1 } }
"""


def test_config_task_weights_and_stamp(tmp_path):
    """policy_params 原样透传进 stamp，entry 携带 _config_name 供策略查权重。"""
    config = _write_and_init(tmp_path, _VALID_BASE)
    ms = config.get_task("actor")
    assert [e["_config_name"] for e in ms] == ["test/model-a", "test/model-b"]
    assert ms[0]["_policy_name"] == "weighted_round_robin"
    # policy_params 原样透传（weights 也是构造函数参数）
    assert ms[0]["_policy_params"] == {
        "algorithm": "sequence",
        "weights": {"test/model-a": 2, "test/model-b": 1},
    }
    # 权重由策略在 session 阶段按 _config_name 解析
    pol = resolve_policy(ms)
    seq = [
        pol.new_session(model_set=ms, request_name="w").first().model["_config_name"]
        for _ in range(6)
    ]
    assert seq.count("test/model-a") == 4 and seq.count("test/model-b") == 2


def test_config_end_to_end_resolve(tmp_path):
    """配置层到 kernel resolve_policy 的端到端链路。"""
    config = _write_and_init(tmp_path, _VALID_BASE)
    pol = resolve_policy(config.get_task("actor"))
    assert isinstance(pol, WeightedRoundRobinPolicy)
    assert pol._algorithm == "sequence"


def test_config_task_without_new_fields_is_backward_compatible(tmp_path):
    """未配置新字段的任务：无 stamp，策略回退权重 1，行为与现状一致。"""
    content = _VALID_BASE + '\n[model_tasks.utils]\nmodel_list = ["test/model-a"]\n'
    config = _write_and_init(tmp_path, content)
    ms = config.get_task("utils")
    assert "_policy_name" not in ms[0]
    assert ms[0]["_config_name"] == "test/model-a"
    # 无 stamp 走默认策略，权重缺省 1（普通轮询）
    assert resolve_policy(ms) is create_default_policy()


def test_config_weights_none_matched_fails_fast(tmp_path):
    """weights 的模型名全部拼错 -> 首次建 session 时策略报错（校验在策略层）。

    部分命中属合法行为（未命中的模型回退权重 1，见 partial_match 用例）；
    策略无法感知完整 model_list，故只对"全不命中"（拼写全错/未携带
    _config_name）fail-fast。
    """
    content = _VALID_BASE.replace(
        'weights = { "test/model-a" = 2, "test/model-b" = 1 }',
        'weights = { "wrong-name-1" = 2, "wrong-name-2" = 1 }',
    )
    config = _write_and_init(tmp_path, content)
    ms = config.get_task("actor")
    pol = resolve_policy(ms)
    with pytest.raises(ValueError, match="没有任何模型配置名命中"):
        pol.new_session(model_set=ms, request_name="bad")


def test_config_weights_partial_match_still_applies(tmp_path):
    """weights 部分命中时合法：未命中的模型回退权重 1。"""
    content = _VALID_BASE.replace(
        'weights = { "test/model-a" = 2, "test/model-b" = 1 }',
        'weights = { "test/model-a" = 3 }',
    )
    config = _write_and_init(tmp_path, content)
    ms = config.get_task("actor")
    pol = resolve_policy(ms)
    seq = [
        pol.new_session(model_set=ms, request_name="p").first().model["_config_name"]
        for _ in range(4)
    ]
    assert seq.count("test/model-a") == 3 and seq.count("test/model-b") == 1


def test_config_zero_weight_fails_fast(tmp_path):
    """零权重 -> resolve_policy（构造函数校验）报错。"""
    content = _VALID_BASE.replace('"test/model-a" = 2', '"test/model-a" = 0')
    config = _write_and_init(tmp_path, content)
    with pytest.raises(ValueError, match="必须是正整数"):
        resolve_policy(config.get_task("actor"))


def test_config_negative_weight_fails_fast(tmp_path):
    """负权重 -> resolve_policy（构造函数校验）报错。"""
    content = _VALID_BASE.replace('"test/model-a" = 2', '"test/model-a" = -1')
    config = _write_and_init(tmp_path, content)
    with pytest.raises(ValueError, match="必须是正整数"):
        resolve_policy(config.get_task("actor"))


def test_config_non_dict_weights_fails_fast(tmp_path):
    """weights 不是字典 -> resolve_policy（构造函数校验）报错。"""
    content = _VALID_BASE.replace(
        'weights = { "test/model-a" = 2, "test/model-b" = 1 }', "weights = 3"
    )
    config = _write_and_init(tmp_path, content)
    with pytest.raises(ValueError, match="必须是字典"):
        resolve_policy(config.get_task("actor"))


def test_policy_validates_weights_in_constructor():
    """策略构造函数自校验 weights（校验归策略所有）。"""
    with pytest.raises(ValueError, match="必须是字典"):
        WeightedRoundRobinPolicy(weights="bad")
    with pytest.raises(ValueError, match="必须是正整数"):
        WeightedRoundRobinPolicy(weights={"a": 0})
    with pytest.raises(ValueError, match="必须是正整数"):
        WeightedRoundRobinPolicy(weights={"a": True})
    with pytest.raises(ValueError, match="没有任何模型配置名命中"):
        WeightedRoundRobinPolicy(weights={"ghost": 2}).new_session(
            model_set=[{"model_identifier": "a", "_config_name": "a"}],
            request_name="x",
        )


def test_config_unknown_policy_name_fails_fast(tmp_path):
    """未知策略名 -> resolve_policy 报错。"""
    content = _VALID_BASE.replace(
        'policy = "weighted_round_robin"', 'policy = "nope"'
    )
    config = _write_and_init(tmp_path, content)
    with pytest.raises(ValueError, match="Unsupported llm policy"):
        resolve_policy(config.get_task("actor"))


def test_config_unknown_policy_param_fails_fast(tmp_path):
    """未知参数名 -> resolve_policy 报错并提示可用参数。"""
    content = _VALID_BASE.replace('algorithm = "sequence"', "wrong_name = 1")
    config = _write_and_init(tmp_path, content)
    with pytest.raises(ValueError, match="wrong_name"):
        resolve_policy(config.get_task("actor"))


def test_config_empty_values_round_trip(tmp_path):
    """未配置新字段时往返渲染不产生非法值，二次加载仍为空默认。"""
    content = _VALID_BASE.replace(
        """policy = "weighted_round_robin"
policy_params = { algorithm = "sequence", weights = { "test/model-a" = 2, "test/model-b" = 1 } }
""",
        "",
    )
    config = _write_and_init(tmp_path, content)
    path = Path(config.__config_path__) if hasattr(config, "__config_path__") else None
    task = config.model_tasks.get_task("actor")
    assert task.policy == ""
    assert task.policy_params == {}
    # 二次加载（往返后）不抛错
    if path is not None and path.exists():
        from src.core.config.model_config import init_model_config

        config2 = init_model_config(str(path))
        task2 = config2.model_tasks.get_task("actor")
        assert task2.policy == "" and task2.policy_params == {}


# ==============================================================================
# 请求类接入：LLMRequest / EmbeddingRequest / RerankRequest 经 stamp 选择策略
# ==============================================================================


def _make_valid_entry(**extra) -> dict:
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


def test_llm_request_resolves_policy_from_stamp():
    """LLMRequest 在 policy 未指定时按 model_set 上的 stamp 解析策略。"""
    from src.kernel.llm import LLMRequest

    ms = [
        _make_valid_entry(
            weight=2,
            _policy_name="weighted_round_robin",
            _policy_params={"algorithm": "sequence"},
        )
    ]
    req = LLMRequest(ms, request_name="stamp-test", enable_metrics=False)
    assert isinstance(req.policy, WeightedRoundRobinPolicy)
    assert req.policy._algorithm == "sequence"


def test_llm_request_explicit_policy_wins():
    """显式传入 policy 时优先于 stamp。"""
    from src.kernel.llm import LLMRequest

    ms = [_make_valid_entry(_policy_name="round_robin", _policy_params={})]
    explicit = RoundRobinPolicy()
    req = LLMRequest(ms, request_name="explicit", policy=explicit, enable_metrics=False)
    assert req.policy is explicit


def test_llm_request_without_stamp_uses_default_policy():
    """无 stamp 的 model_set 仍走全局默认策略。"""
    from src.kernel.llm import LLMRequest

    req = LLMRequest([_make_valid_entry()], request_name="default", enable_metrics=False)
    assert req.policy is create_default_policy()


def test_embedding_request_resolves_policy_from_stamp():
    """EmbeddingRequest 同样支持 stamp 解析。"""
    from src.kernel.llm import EmbeddingRequest

    ms = [_make_valid_entry(_policy_name="round_robin", _policy_params={})]
    req = EmbeddingRequest(ms, request_name="emb", enable_metrics=False)
    assert isinstance(req.policy, RoundRobinPolicy)


def test_rerank_request_resolves_policy_from_stamp():
    """RerankRequest 同样支持 stamp 解析。"""
    from src.kernel.llm import RerankRequest

    ms = [_make_valid_entry(_policy_name="round_robin", _policy_params={})]
    req = RerankRequest(ms, request_name="rerank", enable_metrics=False)
    assert isinstance(req.policy, RoundRobinPolicy)
