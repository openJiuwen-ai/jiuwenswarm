# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""日志脱敏引擎单测（不依赖 packages/jiuwenclaw-ee）。"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.infrastructure.log_masking.engine import (
    LogMaskingEngine,
    _KV_SENSITIVE_PATTERN,
    validate_pattern,
)
from jiuwenswarm.infrastructure.log_masking.probes import LOG_MASKING_PROBE_SAMPLES


@pytest.fixture(autouse=True)
def _reset_engine():
    LogMaskingEngine.reset_for_tests()
    yield
    LogMaskingEngine.reset_for_tests()


def test_builtin_sanitize_masks_email_and_kv():
    engine = LogMaskingEngine.get_instance()
    assert "******" in engine.sanitize("contact user@example.com")
    assert "******" in engine.sanitize("password=mySecret&user=alice")
    assert not engine.uses_external_rules


def test_builtin_pii_has_no_fingerprint():
    engine = LogMaskingEngine.get_instance()
    out = engine.sanitize("mail user@example.com phone 13800138000")
    assert "user@example.com" not in out
    assert "13800138000" not in out
    assert "fp:" not in out


def test_builtin_rule_ids_include_pii_and_kv():
    ids = {r.rule_id for r in LogMaskingEngine.compiled_default_rules()}
    assert {
        "builtin_email",
        "builtin_cn_mobile",
        "builtin_cn_id_card",
        "builtin_kv_sensitive",
        "builtin_data_image",
    } <= ids
    by_id = {r.rule_id: r for r in LogMaskingEngine.compiled_default_rules()}
    for rid in (
        "builtin_email",
        "builtin_cn_mobile",
        "builtin_cn_id_card",
        "builtin_data_image",
    ):
        assert not by_id[rid].with_fingerprint
    assert by_id["builtin_kv_sensitive"].with_fingerprint


def test_compile_masking_rows_reads_with_fingerprint_default_false():
    rules = LogMaskingEngine.compile_masking_rows(
        [
            {
                "id": 1,
                "rule_id": "custom_a",
                "rule_name": "a",
                "pattern": r"AAA-\d+",
                "replacement": "[A]",
                "priority": 1,
                "enabled": True,
            },
            {
                "id": 2,
                "rule_id": "custom_b",
                "rule_name": "b",
                "pattern": r"BBB-\d+",
                "replacement": "[B]",
                "priority": 2,
                "enabled": True,
                "with_fingerprint": True,
            },
        ]
    )
    by_id = {r.rule_id: r for r in rules}
    assert by_id["custom_a"].with_fingerprint is False
    assert by_id["custom_b"].with_fingerprint is True


def test_with_fingerprint_false_masks_without_fp(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    LogMaskingEngine.reload_from_rows(
        [
            {
                "id": 1,
                "rule_id": "sk_plain",
                "rule_name": "sk",
                "pattern": r"\bsk-[A-Za-z0-9]{8,}\b",
                "replacement": "******",
                "priority": 50,
                "enabled": True,
                "with_fingerprint": False,
            }
        ],
        db_authoritative=True,
    )
    out = LogMaskingEngine.get_instance().sanitize("key sk-abcdefghijklmnop")
    assert "sk-abcdefghijklmnop" not in out
    assert "******" in out
    assert "fp:" not in out


def test_builtin_kv_with_fingerprint_even_in_enterprise(monkeypatch):
    """敏感 KV（with_fingerprint=True）企业版同样附指纹。"""
    from jiuwenswarm.infrastructure.utils import fingerprint

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    LogMaskingEngine.reset_for_tests()
    secret = "mySecretValue"
    out = LogMaskingEngine.get_instance().sanitize(f"api_key={secret}")
    assert secret not in out
    assert f"******(fp:{fingerprint(secret)})" in out


def test_reload_from_rows_sets_external_flag():
    LogMaskingEngine.reload_from_rows(
        [
            {
                "id": 1,
                "rule_id": "custom_ord",
                "rule_name": "order",
                "pattern": r"ORD-\d+",
                "replacement": "[ORD]",
                "priority": 50,
                "enabled": True,
            }
        ],
        db_authoritative=True,
    )
    engine = LogMaskingEngine.get_instance()
    assert engine.uses_external_rules
    assert engine.sanitize("order ORD-1234567890 shipped") == "order [ORD] shipped"


def test_reload_from_rows_empty_falls_back_to_builtin():
    LogMaskingEngine.reload_from_rows([])
    engine = LogMaskingEngine.get_instance()
    assert not engine.uses_external_rules
    assert "******" in engine.sanitize("user@example.com")


def test_kv_sensitive_pattern_handles_realistic_samples():
    samples = [
        "'CAT_CAFE_CALLBACK_TOKEN': 'secret-value'",
        '{"api_key": "sk-abc", "note": "ok"}',
        'refresh_token: "eyJhbGciOiJIUzI1NiJ9.payload.sig"',
    ]
    for text in samples:
        assert _KV_SENSITIVE_PATTERN.search(text), text


def test_probe_samples_are_non_empty():
    assert len(LOG_MASKING_PROBE_SAMPLES) >= 5


def test_validate_pattern_rejects_unsafe_structures():
    with pytest.raises(
        ValueError,
        match=r"unsafe nested wildcard|too slow",
    ):
        validate_pattern(r"(.*)*")


def test_validate_pattern_allows_simple_custom_pattern():
    assert validate_pattern(r"abc") == "abc"
    assert validate_pattern(r"\b\d{4,6}\b") == r"\b\d{4,6}\b"


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [
        (None, True),
        ("true", True),
        ("false", False),
    ],
)
def test_log_masking_enabled(monkeypatch, env_value, expected):
    from jiuwenswarm.infrastructure.config import Settings

    monkeypatch.delenv("GATEWAY_LOG_MASKING_ENABLED", raising=False)
    if env_value is None:
        monkeypatch.delenv("LOG_MASK_ENABLED", raising=False)
    else:
        monkeypatch.setenv("LOG_MASK_ENABLED", env_value)
    assert Settings().log_masking_enabled is expected


def test_log_masking_enabled_falls_back_to_gateway_env(monkeypatch):
    from jiuwenswarm.infrastructure.config import Settings

    monkeypatch.delenv("LOG_MASK_ENABLED", raising=False)
    monkeypatch.setenv("GATEWAY_LOG_MASKING_ENABLED", "false")
    assert Settings().log_masking_enabled is False


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [
        (None, True),
        ("true", True),
        ("false", False),
    ],
)
def test_log_to_file_enabled(monkeypatch, env_value, expected):
    from jiuwenswarm.infrastructure.config import Settings

    if env_value is None:
        monkeypatch.delenv("LOG_TO_FILE_ENABLED", raising=False)
    else:
        monkeypatch.setenv("LOG_TO_FILE_ENABLED", env_value)
    assert Settings().log_to_file_enabled is expected


@pytest.mark.asyncio
async def test_reload_log_masking_rule_skips_gdb_in_standalone(monkeypatch):
    """单机版不连 GDB，直接回退内置规则。"""
    import jiuwenswarm.infrastructure.log_masking.engine as engine_mod
    from jiuwenswarm.infrastructure.config import Settings

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setattr(engine_mod, "settings", Settings())

    with (
        patch.object(
            LogMaskingEngine,
            "list_enabled_log_masking_rule_rows",
            new_callable=AsyncMock,
        ) as list_rows,
        patch.object(LogMaskingEngine, "reload_from_rows") as reload_from_rows,
    ):
        await LogMaskingEngine.reload_log_masking_rule()

    list_rows.assert_not_called()
    reload_from_rows.assert_called_once_with([])


@pytest.mark.asyncio
async def test_reload_log_masking_rule_reads_gdb_in_enterprise(monkeypatch):
    """企业版 GDB 冷启动只 reload 引擎。"""
    import jiuwenswarm.infrastructure.log_masking.engine as engine_mod
    from jiuwenswarm.infrastructure.config import Settings

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENCLAW_ID", "sp-test")
    monkeypatch.setattr(engine_mod, "settings", Settings())

    with (
        patch.object(
            LogMaskingEngine,
            "list_enabled_log_masking_rule_rows",
            new_callable=AsyncMock,
            return_value=[],
        ) as list_rows,
        patch.object(LogMaskingEngine, "reload_from_rows") as reload_from_rows,
    ):
        await LogMaskingEngine.reload_log_masking_rule()

    list_rows.assert_awaited_once()
    reload_from_rows.assert_called_once_with([], db_authoritative=False)


@pytest.mark.asyncio
async def test_reload_log_masking_rule_db_authoritative_when_rows_present(monkeypatch):
    import jiuwenswarm.infrastructure.log_masking.engine as engine_mod
    from jiuwenswarm.infrastructure.config import Settings

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENCLAW_ID", "sp-test")
    monkeypatch.setattr(engine_mod, "settings", Settings())
    rows = [{"rule_id": "r1", "pattern": r"X", "replacement": "Y", "enabled": True}]

    with (
        patch.object(
            LogMaskingEngine,
            "list_enabled_log_masking_rule_rows",
            new_callable=AsyncMock,
            return_value=rows,
        ),
        patch.object(LogMaskingEngine, "reload_from_rows") as reload_from_rows,
    ):
        await LogMaskingEngine.reload_log_masking_rule()

    reload_from_rows.assert_called_once_with(rows, db_authoritative=True)


@pytest.mark.asyncio
async def test_reload_log_masking_rule_loads_gdb_without_jiuwenclaw_id(monkeypatch):
    """企业版不依赖 ``JIUWENCLAW_ID``，直接读本网关 DB。"""
    import jiuwenswarm.infrastructure.log_masking.engine as engine_mod
    from jiuwenswarm.infrastructure.config import Settings

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("JIUWENCLAW_ID", raising=False)
    monkeypatch.setattr(engine_mod, "settings", Settings())
    LogMaskingEngine.reset_for_tests()

    with (
        patch.object(
            LogMaskingEngine,
            "list_enabled_log_masking_rule_rows",
            new_callable=AsyncMock,
            return_value=[],
        ) as list_rows,
        patch.object(LogMaskingEngine, "reload_from_rows") as reload_from_rows,
    ):
        await LogMaskingEngine.reload_log_masking_rule()

    list_rows.assert_awaited_once()
    reload_from_rows.assert_called_once_with([], db_authoritative=False)


@pytest.mark.asyncio
async def test_reload_from_gateway_db_loads_rows(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENCLAW_ID", "sp-1")
    import jiuwenswarm.infrastructure.log_masking.engine as engine_mod
    from jiuwenswarm.infrastructure.config import Settings

    monkeypatch.setattr(engine_mod, "settings", Settings())
    rows = [
        {
            "id": 2,
            "jiuwenclaw_id": "sp-1",
            "rule_id": "custom_phone",
            "rule_name": "phone",
            "pattern": r"1[3-9]\d{9}",
            "replacement": "[PHONE]",
            "priority": 80,
            "enabled": True,
        }
    ]
    with patch.object(
        LogMaskingEngine,
        "list_enabled_log_masking_rule_rows",
        new_callable=AsyncMock,
        return_value=rows,
    ):
        await LogMaskingEngine.reload_log_masking_rule()
    engine = LogMaskingEngine.get_instance()
    assert engine.uses_external_rules
    assert "[PHONE]" in engine.sanitize("call 13800138000 now")


# ---------------------------------------------------------------------------
# BUG20261228452064：email 正则量词上界（平方律根治）
#
# 无界量词下，点分长跑（'a.' * N，base64/版本串/长路径列表形态）内每隔
# 一个字符就是一个 \b 起点，而 local-part 字符类含 '.'：无界 '+' 从每个
# 起点贪婪扫满剩余全文后回溯失败——n/2 个起点 × O(n) 扫描 = O(n²)。
# 32K 实测 ~3.7s、256K ~240s，超过 150s watchdog 判死线，单条消息即可
# 冻结事件循环（事故形态）。量词上界（local ≤64 / domain ≤255，RFC
# 5321/1035 合法上限）把每次匹配尝试的扫描与回溯深度钉死，整条 sub 降
# 为线性。以下用例兼作防回退探针：上界被误删即超时变红。
# 设计依据 common/docs/features/F_04（D-01 最小方案）；根因与证据链见
# common/docs/bugfix/B_19。
# ---------------------------------------------------------------------------


def test_builtin_email_pattern_quantifiers_are_bounded():
    """静态钉：量词上界是本修复的全部内容，防未来维护者误删上界回到
    平方律（改内置正则必须复核本探针，见 F_04 修改检查单）。"""
    by_id = {r.rule_id: r for r in LogMaskingEngine.compiled_default_rules()}
    pattern = by_id["builtin_email"].pattern.pattern
    assert "[a-zA-Z0-9._%+-]{1,64}" in pattern
    assert "[a-zA-Z0-9.-]{1,255}" in pattern


@pytest.mark.parametrize(
    ("form", "text"),
    [
        # A：点分长跑无 @（本案事故主形态）
        ("A", "a." * 16384),
        # B：点分长跑 + 尾部裸 @ + 非有效域名（@mention 类）
        ("B", "a." * 16384 + "@mention-tail"),
        # D：@ 后紧跟点分长跑（尾点 + 单字母间隔，domain 永不满足 \.[A-Za-z]{2,}）
        ("D", "user@" + "a." * 16384),
    ],
)
def test_builtin_email_bounded_quantizers_linear_on_pathological_forms(form, text):
    """F04-V-01：三病态形态 32K 单次 sanitize 必须线性且零掩码。

    修复前实测 ~3.7s（O(n²)，form 参数即红态证据）；修复后 ~20ms。
    阈值留 25 倍余量防 CI 波动，回到平方律即超时变红。
    """
    engine = LogMaskingEngine.get_instance()
    t0 = time.perf_counter()
    out = engine.sanitize(text)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    # 零掩码：三形态均非有效邮箱（A 无 @；B 的 @ 后无点分隔域名；D 的
    # domain 无两连字母段），输出必须与输入逐字节一致。
    assert out == text
    assert elapsed_ms < 500


def test_builtin_email_bounded_quantizers_256k_incident_size():
    """F04-V-01（事故尺寸）：256K（_MAX_SANITIZE_TEXT_LEN 上限内）单次
    sanitize 必须远低于 150s watchdog 判死线。修复前 ~240s（单条消息即
    可复现整起事故）；修复后 ~150ms 线性。"""
    engine = LogMaskingEngine.get_instance()
    text = "a." * 131072
    t0 = time.perf_counter()
    out = engine.sanitize(text)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert out == text
    assert elapsed_ms < 300


def test_builtin_kv_masking_semantics_unaffected_by_email_bounds():
    """F04-V-02：email 量词上界不得外溢影响 kv 规则——32K 无分隔长跑 +
    敏感键仍按现行语义掩码（值替换为指纹掩码、前缀保留），耗时保持线性
    （该路径修复前后均线性，本用例是外溢回归钉）。"""
    from jiuwenswarm.infrastructure.utils import fingerprint

    engine = LogMaskingEngine.get_instance()
    text = "a" * 32760 + "user_id=secret123"
    t0 = time.perf_counter()
    out = engine.sanitize(text)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert "secret123" not in out
    assert out.startswith("a" * 32760 + "user_id=")
    assert f"******(fp:{fingerprint('secret123')})" in out
    # kv O(128n) 线性（已知限制，未根治）：32K 实测 ~1.9s，阈值留 2 倍
    # 余量防 CI 波动；若 email 修复外溢把该形态拖回平方律（>>60s）即红。
    assert elapsed_ms < 4000


def test_builtin_masking_normal_text_baseline_unchanged():
    """F04-V-03（N3）：正常邮箱/手机/身份证/KV 的掩码输出与修复前逐字节
    一致——local ≤64、domain ≤255 的邮箱不受量词上界影响。"""
    from jiuwenswarm.infrastructure.utils import fingerprint

    engine = LogMaskingEngine.get_instance()
    text = (
        "mail alice.smith@ex-ample.co.uk phone 13800138000 "
        "api_key=abc123 id 11010119900307867X"
    )
    out = engine.sanitize(text)
    assert out == (
        "mail ****** phone ****** "
        f"api_key=******(fp:{fingerprint('abc123')}) id ******"
    )


def test_builtin_email_new_baseline_c_form_and_oversize_parts():
    """F04-V-03b（新基线，有意行为差异，见 B_19 已知遗留）：

    ① C 形态（点分长跑 + 有效邮箱）：现行「整条消息 → ******」的过度掩
       码消失，只掩邮箱及其 ≤64 邻域，点分前缀保留（内容保真提升）；
    ② local >64 / domain >255 的 email 形串不再**整体**掩码（超 RFC 上限，
       SMTP 本就不可投递，通常为 hash/ID 而非邮箱 PII）。按超长段内有无
       词边界分两支：a) 纯字母数字段（无内部 \\b）整串透传；b) 含 ./- 的
       段——分隔符在字符类内且为非词字符，段内产生新 \\b 起点，正则从
       「能构成 ≤64/≤255 的最近词边界」起做**后缀部分掩码**：前缀明文
       保留、@domain 后缀仍被掩码（① C 形态机制在超长段上的延展，方向
       保守：@ 后缀不外泄）；
    ③ local == 64 / domain 标签 == 255 边界仍掩码。
    """
    engine = LogMaskingEngine.get_instance()

    # ① C 形态：现行输出仅 6 字符（整条消息过度掩码），新基线保内容。
    prefix = "a." * 20000
    text = prefix + "alice@ex-ample.com"
    out = engine.sanitize(text)
    assert "alice@ex-ample.com" not in out
    assert "******" in out
    assert len(out) >= len(text) - 120
    assert out.startswith(prefix[: len(prefix) - 130])

    # ②a 超限 local / domain（纯字母数字，段内无词边界）：整串透传不掩。
    oversize_local = "a" * 65 + "@example.com"
    assert engine.sanitize(oversize_local) == oversize_local
    # domain 超 255 且唯一点距 @ 256（超出 {1,255} 可达范围）：同样透传。
    oversize_domain = "a" * 64 + "@" + "b" * 256 + ".com"
    assert engine.sanitize(oversize_domain) == oversize_domain

    # ②b 含 ./- 超长段：后缀部分掩码（前缀明文保留 + @ 后缀掩码）。
    # 机理：./- 属 local 字符类且为非词字符 → 段内产生新 \b 起点，从能
    # 构成 ≤64 local 的最近起点子匹配（C 形态机制的延展）；@domain 仍掩。
    assert engine.sanitize("a" * 100 + ".b@x.com") == "a" * 100 + "******"
    assert engine.sanitize("a" * 80 + "-b@x.com") == "a" * 80 + "******"
    # domain 超 255 且内部点在 {1,255} 可达范围内：匹配止于可达点，
    # 尾部 .com 残留——仍是部分掩码而非漏掩（@local 已被掩）。
    oversize_domain_dotted = "u@" + "b" * 200 + "." + "b" * 200 + ".com"
    assert engine.sanitize(oversize_domain_dotted) == "******.com"

    # ③ 边界值仍掩码
    assert engine.sanitize("a" * 64 + "@example.com") == "******"
    assert engine.sanitize("a" * 64 + "@" + "b" * 255 + ".com") == "******"


@pytest.mark.asyncio
async def test_sanitize_pathological_message_keeps_event_loop_heartbeat():
    """F04-V-06（单测级端到端）：在事件循环线程上对 256K 点分病态消息
    执行脱敏（事故现场的执行位置与负载形态），心跳任务最大间隙必须保持
    有界——与 LoopMonitor 停摆告警阈值（2s）同口径。修复前单次 sub
    ~240s、循环全程冻结（本用例红态即事故复现）；修复后 ~150ms 线性。"""
    engine = LogMaskingEngine.get_instance()
    text = "a." * 131072
    gaps: list[float] = []

    async def heartbeat(interval_s: float = 0.02) -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(interval_s)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    hb = asyncio.create_task(heartbeat())
    try:
        await asyncio.sleep(0)  # 让心跳先起跳，拿到基准时间
        out = engine.sanitize(text)  # 同步调用：阻塞事件循环线程（事故形态）
        await asyncio.sleep(0.05)  # 让阻塞期间积压的心跳到期回调落地记录间隙
    finally:
        hb.cancel()
    assert out == text
    assert gaps  # 心跳至少起跳一次，测量有效
    assert max(gaps) < 2.0
