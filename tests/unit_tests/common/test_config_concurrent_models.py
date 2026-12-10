# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""并发写 models.defaults 的回归测试：验证文件锁不丢失条目。

复现原 bug 场景：多线程/多进程同时写 model 配置，裸 load-modify-dump 会丢失更新，
update_config（threading.Lock + portalocker 文件锁）应保证全部条目最终都在配置里。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

import jiuwenswarm.common.config as cfg_mod


def _seed_config(path: Path) -> None:
    path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_client_config": {
                                "api_base": "https://base.example.com/v1",
                                "api_key": "seed-key",
                                "model_name": "seed-model",
                                "client_provider": "OpenAI",
                            },
                            "model_config_obj": {"temperature": 0.95},
                            "is_default": True,
                        }
                    ]
                }
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def _make_entry(name: str) -> dict[str, Any]:
    return {
        "model_client_config": {
            "api_base": f"https://m{name}.example.com/v1",
            "api_key": f"key-{name}",
            "model_name": name,
            "client_provider": "OpenAI",
        },
        "model_config_obj": {"temperature": 0.95},
        "is_default": False,
    }


@pytest.fixture
def patched_config(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    _seed_config(cfg)
    monkeypatch.setattr(cfg_mod, "CONFIG_YAML_PATH", cfg)
    return cfg


def test_concurrent_add_no_lost_update(patched_config):
    """N 线程并发 append model：最终所有 N+seed 条目都在 defaults 里。

    用单事务 update_config（读最新 + 追加 + 写回）模拟正确用法，验证文件锁
    在并发下不丢条目。对比：若用 ensure_defaults_list + update_default_models
    两步（中间无锁），会丢更新——这正是原 bug。
    """
    names = [f"glm-{i}" for i in range(20)]
    errors: list[BaseException] = []

    def _add(name: str) -> None:
        entry = _make_entry(name)
        try:
            def _mutate(data):
                models = data.get("models") or {}
                if not isinstance(models, dict):
                    models = {}
                defs = models.get("defaults")
                defs = list(defs) if isinstance(defs, list) else []
                if any(isinstance(d, dict) and d.get("model_client_config", {}).get("model_name") == name
                       for d in defs):
                    return None
                defs.append(entry)
                models["defaults"] = defs
                data["models"] = models
                if "default" in data["models"]:
                    del data["models"]["default"]
                return data
            cfg_mod.update_config(_mutate)
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=_add, args=(n,)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发写入出现异常: {errors}"

    data = cfg_mod.load_yaml_round_trip(patched_config)
    defaults = data["models"]["defaults"]
    got_names = {
        e["model_client_config"]["model_name"] for e in defaults if isinstance(e, dict)
    }
    expected = set(names) | {"seed-model"}
    assert got_names == expected, (
        f"丢失更新: 期望 {len(expected)} 个模型, 实际 {len(got_names)} 个; "
        f"缺失: {expected - got_names}"
    )


def test_ensure_defaults_creates_placeholder_when_missing(patched_config):
    """defaults 不存在时写入 ${API_BASE} 等模板占位符条目（保持原契约，供 _config_set 后续填充）。"""
    raw = cfg_mod.load_yaml_round_trip(patched_config)
    raw["models"].pop("defaults")
    raw["models"].pop("default", None)
    cfg_mod.dump_yaml_round_trip(patched_config, raw)

    defs = cfg_mod.ensure_defaults_list_in_config()
    assert isinstance(defs, list) and len(defs) == 1
    mcc = defs[0].get("model_client_config", {})
    assert mcc.get("api_base") == "${API_BASE}"
    assert mcc.get("model_name") == "${MODEL_NAME}"

    data = cfg_mod.load_yaml_round_trip(patched_config)
    written = data["models"].get("defaults")
    assert isinstance(written, list) and len(written) == 1
    assert written[0].get("model_client_config", {}).get("api_key") == "${API_KEY}"


def test_update_config_retries_on_concurrent_change(patched_config):
    """并发写同一字段时 update_config 不丢计数（文件锁串行化，无丢失更新）。"""
    barrier = threading.Barrier(2)
    results: dict[str, int] = {"ok": 0}

    def _writer() -> None:
        barrier.wait()
        for _ in range(10):

            def _m(data):
                data["counter"] = data.get("counter", 0) + 1
                return data

            cfg_mod.update_config(_m)
            results["ok"] += 1

    ts = [threading.Thread(target=_writer) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    data = cfg_mod.load_yaml_round_trip(patched_config)
    assert data.get("counter") == 20, f"丢失计数: {data.get('counter')}"


def test_ensure_defaults_returns_locked_snapshot_without_write(patched_config):
    """defaults 已存在时：mutator 返回 None→update_config 返回锁内读到的快照，
    不触发磁盘写，调用方拿到锁内可信值（无锁外重读的 TOCTOU）。"""
    before_mtime = patched_config.stat().st_mtime_ns
    defs = cfg_mod.ensure_defaults_list_in_config()
    after_mtime = patched_config.stat().st_mtime_ns

    assert isinstance(defs, list) and len(defs) == 1
    assert defs[0]["model_client_config"]["model_name"] == "seed-model"
    assert before_mtime == after_mtime, "未变更却触发了磁盘写"


def test_atomic_replace_retries_on_permission_error(patched_config, monkeypatch):
    """_atomic_replace 对 PermissionError 自动重试，最终成功（不静默无操作）。"""
    src = patched_config.parent / "tmp_src.yaml"
    src.write_text("x: 1", encoding="utf-8")
    call_count = {"n": 0}
    real_replace = os.replace

    def _flaky_replace(s, d):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise PermissionError("simulated concurrent hold")
        return real_replace(s, d)

    dst = patched_config.parent / "tmp_dst.yaml"
    monkeypatch.setattr(os, "replace", _flaky_replace)
    try:
        cfg_mod._atomic_replace(src, dst)
        assert call_count["n"] == 3, f"应重试到第3次成功，实际 {call_count['n']}"
        assert dst.read_text(encoding="utf-8") == "x: 1"
    finally:
        for p in (src, dst):
            try:
                p.unlink()
            except FileNotFoundError:
                pass


def test_atomic_replace_raises_when_exhausted(patched_config, monkeypatch):
    """_atomic_replace 总尝试次数耗尽后抛 PermissionError，不静默返回。"""
    src = patched_config.parent / "tmp_src2.yaml"
    src.write_text("x: 1", encoding="utf-8")
    dst = patched_config.parent / "tmp_dst2.yaml"

    def _always_fail(s, d):
        raise PermissionError("simulated persistent hold")

    monkeypatch.setattr(os, "replace", _always_fail)
    try:
        with pytest.raises(PermissionError):
            cfg_mod._atomic_replace(src, dst, max_attempts=2)
    finally:
        for p in (src, dst):
            try:
                p.unlink()
            except FileNotFoundError:
                pass


def test_config_set_models_embed_in_one_transaction(patched_config):
    """/config set 改主模型+多模态+embed 三段同改，单事务原子写、字段不丢。"""
    def _mutate(data):
        # 主模型 defaults[0]
        models = data.get("models") or {}
        if not isinstance(models, dict):
            models = {}
            data["models"] = models
        defs = models.get("defaults")
        if not (isinstance(defs, list) and defs):
            defs = [{
                "model_client_config": {"api_base": "${API_BASE}", "api_key": "${API_KEY}",
                                        "model_name": "${MODEL_NAME}", "client_provider": "${MODEL_PROVIDER}"},
                "model_config_obj": {"temperature": 0.95}, "is_default": True}]
            models["defaults"] = defs
        mcc = defs[0].setdefault("model_client_config", {})
        mcc["api_base"] = "https://main-changed.example.com/v1"
        mcc["model_name"] = "main-changed"
        # 多模态 vision
        vision = models.setdefault("vision", {})
        vision.setdefault("model_client_config", {})["model_name"] = "vision-changed"
        # embed
        embed = data.setdefault("embed", {})
        embed["embed_model"] = "embed-changed"
        return data

    cfg_mod.update_config(_mutate)
    data = cfg_mod.load_yaml_round_trip(patched_config)
    assert data["models"]["defaults"][0]["model_client_config"]["model_name"] == "main-changed"
    assert data["models"]["defaults"][0]["model_client_config"]["api_base"] == "https://main-changed.example.com/v1"
    assert data["models"]["vision"]["model_client_config"]["model_name"] == "vision-changed"
    assert data["embed"]["embed_model"] == "embed-changed"
    # 原主模型的其他字段未丢(只改了 name+api_base，api_key 仍在)
    assert data["models"]["defaults"][0]["model_client_config"]["api_key"] == "seed-key"


def test_config_set_and_model_add_concurrent(patched_config):
    """/config set 改主模型 与 /model add 追加 并发交叉，互不丢失。"""
    errors: list[BaseException] = []

    def _config_set_main():
        def _m(data):
            models = data.get("models") or {}
            defs = models.get("defaults")
            if isinstance(defs, list) and defs and isinstance(defs[0], dict):
                defs[0].setdefault("model_client_config", {})["api_base"] = "https://cfg-set.example.com/v1"
            return data
        try:
            for _ in range(15):
                cfg_mod.update_config(_m)
        except BaseException as e:
            errors.append(e)

    def _model_add():
        try:
            for i in range(15):
                entry = _make_entry(f"add-{i}")
                def _m(data, e=entry):
                    models = data.get("models") or {}
                    defs = list(models.get("defaults") or [])
                    defs.append(e)
                    models["defaults"] = defs
                    data["models"] = models
                    return data
                cfg_mod.update_config(_m)
        except BaseException as e:
            errors.append(e)

    t1 = threading.Thread(target=_config_set_main)
    t2 = threading.Thread(target=_model_add)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors, f"并发异常: {errors}"
    data = cfg_mod.load_yaml_round_trip(patched_config)
    defs = data["models"]["defaults"]
    names = {e["model_client_config"]["model_name"] for e in defs if isinstance(e, dict)}
    # /config set 改的 api_base 不能被 /model add 覆盖回 seed
    first_mcc = defs[0]["model_client_config"]
    assert first_mcc["api_base"] == "https://cfg-set.example.com/v1", "主模型 api_base 被并发覆盖丢失"
    # 15 个 add 全在
    missing = {f"add-{i}" for i in range(15)} - names
    assert not missing, f"/model add 的条目在并发 /config set 下丢失: {missing}"


def test_mutation_validation_error_does_not_write(patched_config):
    """mutator 抛校验异常时不写盘（_command_model add/switch TOCTOU 修复的关键保证）。

    模拟 _command_model 的事务模式：mutator 在锁内做校验，校验失败抛异常，
    update_config 不应执行 dump，文件内容不变。
    """
    class _ValidationError(Exception):
        pass

    before_mtime = patched_config.stat().st_mtime_ns
    with pytest.raises(_ValidationError):
        def _m(data):
            models = data.get("models") or {}
            defs = models.get("defaults") or []
            if any(isinstance(d, dict) and d.get("model_client_config", {}).get("model_name") == "seed-model"
                   for d in defs):
                raise _ValidationError("duplicate")
            return data
        cfg_mod.update_config(_m)
    after_mtime = patched_config.stat().st_mtime_ns
    assert before_mtime == after_mtime, "校验失败时不应写盘"


def test_concurrent_model_add_no_lost_update(patched_config):
    """模拟 _command_model add 单事务：N 线程并发追加模型，全部条目最终都在。"""
    names = [f"cmd-add-{i}" for i in range(20)]
    errors: list[BaseException] = []

    def _add(name: str) -> None:
        entry = _make_entry(name)
        try:
            def _m(data):
                models = data.get("models") or {}
                if not isinstance(models, dict):
                    models = {}
                    data["models"] = models
                defs = models.get("defaults")
                defs = list(defs) if isinstance(defs, list) else []
                if any(isinstance(d, dict) and d.get("model_client_config", {}).get("model_name") == name
                       for d in defs):
                    return None
                defs.append(entry)
                models["defaults"] = defs
                if "default" in models:
                    models.pop("default", None)
                return data
            cfg_mod.update_config(_m)
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=_add, args=(n,)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发 add 异常: {errors}"
    data = cfg_mod.load_yaml_round_trip(patched_config)
    got = {e["model_client_config"]["model_name"] for e in data["models"]["defaults"] if isinstance(e, dict)}
    expected = set(names) | {"seed-model"}
    assert got == expected, f"_command_model add 并发丢条目: 缺 {expected - got}"


def test_direct_section_writers_serialize_through_write_boundary(patched_config, monkeypatch):
    """绕过 update_config 的直写函数也必须串行通过全局写边界。

    基线缺陷：一批 ``update_xxx_in_config`` 函数直接 ``load → mutate → dump``，
    不经过 ``update_config``/``config_write_lock``。两个线程并发写不同配置节时
    交错读改写，后落盘者整文件覆盖先落盘者，先写者的更新被静默丢弃
    （丢的不是同一个字段，而是先完成 dump 的那个线程的全部改动）。
    """
    real_dump = cfg_mod.dump_yaml_round_trip
    state = {"active": 0, "overlaps": 0}
    state_lock = threading.Lock()

    def tracking_dump(config_path, data):
        with state_lock:
            state["active"] += 1
            if state["active"] > 1:
                state["overlaps"] += 1
        try:
            # 扩大落盘窗口，让无锁并发下的重叠可观测
            time.sleep(0.1)
            real_dump(config_path, data)
        finally:
            with state_lock:
                state["active"] -= 1

    monkeypatch.setattr(cfg_mod, "dump_yaml_round_trip", tracking_dump)

    errors: list[BaseException] = []

    def _browser_writer() -> None:
        try:
            cfg_mod.update_browser_in_config({"chrome_path": "tracked"})
        except BaseException as e:
            errors.append(e)

    def _decision_writer() -> None:
        try:
            cfg_mod.update_browser_decision_in_config({"threshold": 1})
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=_browser_writer), threading.Thread(target=_decision_writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发写入出现异常: {errors}"
    assert state["overlaps"] == 0, (
        "两个直写函数的落盘发生了并发重叠（全局写边界未生效），"
        "先落盘线程的更新会被后落盘线程整文件覆盖"
    )
    # 可观察契约：并发结束后两节更新都必须仍在文件中（无丢更新）——
    # 仅断言 dump 互斥守护不住"load→mutate 在临界区外"的实现回归
    data = cfg_mod.load_yaml_round_trip(patched_config)
    assert data["browser"]["chrome_path"] == "tracked", "browser.chrome_path 被并发写覆盖丢失"
    assert data["browser"]["decision"]["threshold"] == 1, "browser.decision.threshold 被并发写覆盖丢失"


def test_nested_config_write_lock_fails_fast(patched_config):
    """同线程嵌套获取写边界立即抛 RuntimeError（而非静默等满 lock_timeout）。

    装饰器与 update_config 共用同一不可重入锁。若未来有人在被装饰函数体内
    或 mutator 里嵌套调用写边界，必须当场报错并指向嵌套调用，而不是阻塞
    10 秒后以 TimeoutError 表现为一次莫名其妙的配置写超时。
    """
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="not reentrant"):
        with cfg_mod.config_write_lock():
            cfg_mod.update_browser_in_config({"chrome_path": "nested"})
    assert time.monotonic() - started < 5.0, "嵌套调用应快速失败而非等满 lock_timeout"

    # 锁状态完好：嵌套失败后正常路径仍可用
    cfg_mod.update_browser_in_config({"chrome_path": "after"})
    assert cfg_mod.load_yaml_round_trip(patched_config)["browser"]["chrome_path"] == "after"


def test_direct_section_writer_persists_and_lock_releases(patched_config):
    """直写函数在写边界内行为不变：逐个顺序调用后全部字段落盘、锁正常释放。"""
    cfg_mod.update_browser_in_config({"chrome_path": "tracked"})
    cfg_mod.update_browser_decision_in_config({"threshold": 1})
    cfg_mod.set_auto_memory_enabled(True)

    data = cfg_mod.load_yaml_round_trip(patched_config)
    assert data["browser"]["chrome_path"] == "tracked"
    assert data["browser"]["decision"]["threshold"] == 1
    assert data["auto_memory_enabled"] is True

    # 锁已释放：同一事务原语可立即再次进入（不可重入锁的回归守护）
    cfg_mod.update_browser_in_config({"headless": True})
    assert cfg_mod.load_yaml_round_trip(patched_config)["browser"]["headless"] is True


def test_memory_panel_and_rpc_writers_serialize_through_write_boundary(
    patched_config, monkeypatch
):
    """config.yaml 的两处无锁整文件读改写也必须纳入全局写边界。

    基线缺陷（检视补充）：``save_memory_updates``（config.set 流程）与
    ``_update_mode_memory_config``（memory RPC toggle）直接 load → mutate →
    dump，不经 update_config/config_write_lock。它们与边界内的写者并发时
    交错读改写，后落盘者整文件覆盖先落盘者——先写者的更新被静默丢弃，
    "消除并发丢更新"在这些路径上没有达成。
    """
    from jiuwenswarm.agents.harness.common.memory_rpc import _update_mode_memory_config
    from jiuwenswarm.common.config_panel.memory_config import save_memory_updates

    real_dump = cfg_mod.dump_yaml_round_trip
    state = {"active": 0, "overlaps": 0}
    state_lock = threading.Lock()

    def tracking_dump(config_path, data):
        with state_lock:
            state["active"] += 1
            if state["active"] > 1:
                state["overlaps"] += 1
        try:
            # 扩大落盘窗口，让无锁并发下的重叠可观测
            time.sleep(0.1)
            real_dump(config_path, data)
        finally:
            with state_lock:
                state["active"] -= 1

    monkeypatch.setattr(cfg_mod, "dump_yaml_round_trip", tracking_dump)

    errors: list[BaseException] = []

    def _panel_writer() -> None:
        try:
            save_memory_updates({"memory_portal_enabled": True})
        except BaseException as e:
            errors.append(e)

    def _rpc_writer() -> None:
        try:
            _update_mode_memory_config("code", "enabled", True)
        except BaseException as e:
            errors.append(e)

    def _boundary_writer() -> None:
        try:
            cfg_mod.set_auto_memory_enabled(True)
        except BaseException as e:
            errors.append(e)

    threads = [
        threading.Thread(target=_panel_writer),
        threading.Thread(target=_rpc_writer),
        threading.Thread(target=_boundary_writer),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发写入出现异常: {errors}"
    assert state["overlaps"] == 0, (
        "三个写者的落盘发生了并发重叠（全局写边界未覆盖全部写者），"
        "先落盘线程的更新会被后落盘线程整文件覆盖"
    )
    # 可观察契约：并发结束后三处更新都必须仍在文件中（无丢更新）
    data = cfg_mod.load_yaml_round_trip(patched_config)
    assert data["memory"]["builtin"]["jiuwen"]["portal"]["enabled"] is True, (
        "memory.portal.enabled 被并发写覆盖丢失"
    )
    assert data["modes"]["code"]["memory"]["enabled"] is True, (
        "modes.code.memory.enabled 被并发写覆盖丢失"
    )
    assert data["auto_memory_enabled"] is True, "auto_memory_enabled 被并发写覆盖丢失"
