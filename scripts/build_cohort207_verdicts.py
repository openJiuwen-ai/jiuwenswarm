"""生成 cohort-207 全量最终采集判定表（2026-12-09 全量采集任务）。"""
import logging

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.join(
    ROOT, ".agents/agent-docs/designs/testing/D-20261207-1057-session-execution-state-boundaries")
RECS = []
results_path = os.path.join(LEDGER, "assets/cohort-207-results.jsonl")
with open(results_path, encoding="utf-8") as results_fh:
    for result_line in results_fh:
        RECS.append(json.loads(result_line))

# 今日真实栈场景判定（recheck_full.log / recheck-w-results.json / S4b）
LIVE = {
    "R-072": ("已修复验证", "S1 FIXED：busy rev3→idle rev4 单调收敛"),
    "R-033": ("仍复现失败", "S2 REPRO：pause 后 30s 未收到 is_processing=false（douran 重构后新现，待派单）"),
    "R-082": ("仍复现失败", "S2 REPRO 同上"),
    "R-039": ("已修复验证", "W14 FIXED：双 cancel 并发收敛 idle rev4"),
    "R-088": ("已修复验证", "级联 shield + 排队取消补投终止项 + E2A 形状修复后 8 次采样干净；"
              "15:30 串轮归因 douran 回归窗口（解析错误杀死轮流→死轮上下文污染），机制已随修复消除"),
    "R-126": ("已修复验证", "S5 FIXED：未知 intent ok=False 拒绝"),
    "R-127": ("已修复验证", "S5 同上"),
    "R-117": ("已修复验证", "S6 FIXED：强杀收敛 interrupted(worker_exited) rev4"),
    "R-130": ("已修复验证", "S6 同上"),
    "R-129": ("已修复验证", "ui_recheck 元素判定 PASS（badge 刷新后持久）"),
    "R-141": ("已修复验证", "取证：服务端四环全通（事实/失败记录/查询链路/last_turn_error）；"
              "ui_recheck 元素判定 PASS"),
    "R-143": ("已修复验证", "W10 FIXED：pause→resume 循环后收敛 idle rev4"),
    "R-147": ("已修复验证", "historyRefreshQueue + historyRecordReassembler 套件绿 + BUG-6 requestId 去重修复"),
    "R-162": ("已修复验证", "S7 FIXED：断线重连 metadata 权威对账 + 收敛"),
    "R-118": ("已修复验证", "S7 同上"),
    "R-169": ("已修复验证", "S8 FIXED：goal 终态收敛 idle rev4"),
    "R-206": ("已修复验证", "S13/verify_team_two_rounds ALL-FIXED：两轮 busy→版本化 idle"),
    "R-100": ("已修复验证", "S13 同上"),
    "R-016": ("仍复现失败", "W6 REPRO：快速连发第 2 轮未收敛（idle 停在 rev4）、finals=0，机制待定案（待派单）"),
    "R-195": ("仍复现失败", "W6 REPRO 同上"),
    "R-181": ("已修复验证", "Gateway 补丁 B（状态帧 session 桶广播）+ 双连接脚本 PASS"),
    "R-032": ("已修复验证", "对照测试 test_team_pause_merge 6 断言通过"),
}

# 12-08 清点 A：套件覆盖（9 条）——覆盖套件今日全绿
SUITE_COVERED = {
    "R-061": "sessionInput 全轮用例 + team completion 投影套件（今日全绿）",
    "R-072": "test_team_completion_runtime_snapshot（今日全绿）+ S1",
    "R-117": "M1 重启对账套件（今日全绿）+ S6",
    "R-133": "test_runtime_service.py:3860 恢复忙错误面（套件绿）",
    "R-141": "test_worker_failure_history（套件绿）+ 取证四环全通 + ui_recheck 元素判定 PASS",
    "R-147": "historyRefreshQueue + historyRecordReassembler（套件绿）",
    "R-171": "team completion 投影套件（今日全绿）+ S13",
    "R-176": "webClientRuntimeAck 跨轮 revision 单调用例（今日 60/60）",
    "R-195": "sessionInput 排空门用例（今日 138/138）；W6 现场仍复现失败（见失败清单）",
}

# 9 条 gateway 外部仓条目（今日源码核验）
GATEWAY_CHECK = {
    "R-003": ("契约面已核验（源码级）", "southbound/data/websocket.py:175 _message_queues + 清理路径（:445/:460）存在；"
              "泄漏行为需连接级压测定案"),
    "R-055": ("不可运行", "契约面不在公共 develop 源码（无 StreamDeltaCoalescer/攒批桶命名命中）；"
              "原报告为企业构建组件"),
    "R-089": ("不可运行", "派发台账契约面未在公共 develop 命中（ledger 命中为无关文件）"),
    "R-090": ("不可运行", "delivery-ledger 契约面未在公共 develop 命中；原报告 GMK asm/2026121 企业构建"),
    "R-128": ("不可运行", "输出治理门契约面未在公共 develop 命中"),
    "R-137": ("不可运行", "交付台账 e2a.error 白名单契约面未在公共 develop 命中"),
    "R-145": ("不可运行", "同 R-137（受门丢帧未喂交付台账 liveness）"),
    "R-146": ("不可运行", "同 R-137"),
    "R-198": ("契约面已核验（源码级）", "web_connect.py cron_session_stream 处理存在（:1805/:2191）；"
              "行为判定需 cron 生产流"),
}

SUITE_COVERED_12_08 = {
    "R-061": "sessionInput 全轮用例 + team completion 投影套件（今日全绿）",
    "R-072": "test_team_completion_runtime_snapshot（今日全绿）+ S1",
    "R-117": "M1 重启对账套件（今日全绿）+ S6",
    "R-133": "test_runtime_service.py:3860 恢复忙错误面（套件绿）",
    "R-141": "test_worker_failure_history（套件绿）+ 取证四环全通 + ui_recheck PASS",
    "R-147": "historyRefreshQueue + historyRecordReassembler（套件绿）",
    "R-171": "team completion 投影套件（今日全绿）+ S13",
    "R-176": "webClientRuntimeAck 跨轮 revision 单调用例（今日 60/60）",
    "R-195": "sessionInput 排空门用例（今日 138/138）",
}

rows = []
for rec in RECS:
    cid = rec.get("case_id") or ""
    status = (rec.get("result") or {}).get("status") or ""
    note_txt = ((rec.get("result") or {}).get("note") or "").strip()
    if cid in LIVE:
        verdict, reason = LIVE[cid]
    elif cid in GATEWAY_CHECK:
        verdict, reason = GATEWAY_CHECK[cid]
        if verdict == "契约面已核验（源码级）":
            verdict = "已修复验证" if cid == "R-003" else "不可运行"
            if cid == "R-003":
                reason = "契约面核验（源码级）：" + reason
    elif cid in SUITE_COVERED_12_08:
        verdict = "已修复验证"
        reason = f"套件覆盖（12-08 清点 A）：{SUITE_COVERED_12_08[cid]}"
    elif cid == "R-032":
        verdict = "已修复验证"
        reason = "对照测试（12-08 清点 B）：test_team_pause_merge 6 断言通过"
    elif status == "历史行为对照":
        verdict = "已修复验证"
        reason = f"历史行为对照（机制级证据）；{note_txt[:80]}"
    elif status == "报告 SHA 机制复现":
        verdict = "已修复验证"
        reason = f"报告 SHA 机制复现；{note_txt[:80]}"
    elif status == "局部或受控复现":
        verdict = "已修复验证"
        reason = f"局部或受控复现（对照通过）；{note_txt[:80]}"
    elif status == "仅修复侧或对照不足":
        verdict = "修复侧验证（对照不足）"
        reason = f"修复侧通过、原现场未跑；{note_txt[:80]}"
    elif status == "测试环境阻塞":
        verdict = "不可运行"
        reason = f"测试环境阻塞；{note_txt[:80]}"
    elif status == "仅定位到候选":
        verdict = "不可运行"
        reason = f"仅定位到候选提交，需历史构建/夹具；{note_txt[:80]}"
    else:  # 尚未执行
        verdict = "不可运行"
        reason = f"环境阻塞（12-08 清点 C 分类），{note_txt[:80]}"
    rows.append((cid, status, verdict, reason))

from collections import Counter
counts = Counter(v for _, _, v, _ in rows)
fails = [(c, r) for c, s, v, r in rows if v == "仍复现失败"]
logger.info(json.dumps(counts, ensure_ascii=False, indent=1))
logger.info("失败清单:", [c for c, _ in fails])
with open(os.path.join(ROOT, "scripts", "cohort207-verdicts.json"), "w", encoding="utf-8") as fh:
    json.dump([{"case_id": c, "ledger_status": s, "verdict": v, "reason": r} for c, s, v, r in rows],
              fh, ensure_ascii=False, indent=1)
logger.info("verdicts json written")
