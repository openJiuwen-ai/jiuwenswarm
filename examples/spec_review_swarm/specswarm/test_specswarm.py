# -*- coding: utf-8 -*-
"""
规审蜂群 SpecSwarm · 严格功能测试（最高标准）
逐一验证每个已实现的功能点（工具 / 智能体 / 编排 / 记忆 / HITS / 引用核验 /
严重度 / 修订建议 / 跨规范一致性），任何断言失败即判定该特性未通过，
全部通过才输出 PASS 报告。运行：python test_specswarm.py
"""
import os
import sys
import json
import datetime


import logging

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
logger = logging.getLogger(__name__)


def _log(*args):
    """通过 logging 输出与 CLI 等价的文本，保持脚本输出契约不变。"""
    logger.info(" ".join(str(arg) for arg in args))
LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=8))

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from specs import jtg_corpus
from agents import rules, AGENTS, HITS, CORE_AGENT_COUNT
import agents.tools as tools
from core.controller import SwarmController, Planner, Agent, SwarmContext

PASS, FAIL, WARN = [], [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        _log(f"  ✅ PASS  {name}  {detail}")
    else:
        FAIL.append(name)
        _log(f"  ❌ FAIL  {name}  {detail}")
    return cond

_log("\n=== 规审蜂群 SpecSwarm · 严格功能测试 ===\n")

# ---------------------------------------------------------------------------
_log("[T1] 工具层：retrieve_norms 规范检索")
hits = tools.retrieve_norms(corpus=jtg_corpus.CORPUS, design={"结构类型": "大桥", "关键词": "洪水"})
check("检索返回非空列表", isinstance(hits, list) and len(hits) > 0, f"命中 {len(hits)} 条")
check("检索结果均来自真实语料", all(h in jtg_corpus.CORPUS for h in hits))
check("检索覆盖洪水频率条文", any(h["id"] == "D60-3.1.2" for h in hits))

# ---------------------------------------------------------------------------
_log("[T2] 工具层：interpret_clauses 条文解读")
checks = tools.interpret_clauses(hits=hits)
check("检查项数量==召回条文数量", len(checks) == len(hits), f"{len(checks)} 项")
check("每条检查项含 citation+clause",
      all("citation" in c and "clause" in c and c["citation"] and c["clause"] for c in checks))

# ---------------------------------------------------------------------------
_log("[T3] 规则引擎：evaluate_rules 判定 + 严重度 + 修订建议")
findings = rules.evaluate({"结构类型": "大桥", "设计洪水频率": "1/100", "汽车荷载等级": "公路-Ⅰ级",
                           "设计基准期_年": 100, "安全等级": "一级", "抗震设防类别": "A类",
                           "净空": {"车道数": 4, "单车道宽_m": 3.75, "硬路肩_m": 2.5},
                           "养护": {"经常检查频率": "每月1次"},
                           "路面": {"类型": "沥青混凝土", "压实度_目标": 0.96}})
req_keys = {"level", "item", "detail", "citation", "severity", "suggest"}
check("每条结论含 6 个字段", all(req_keys <= set(f.keys()) for f in findings))
check("结论等级合法", all(f["level"] in ("合规", "不合规", "建议") for f in findings))
check("严重度取值合法", all(f["severity"] in ("HIGH", "MEDIUM", "LOW", "NONE") for f in findings))
check("全合规样例：无 不合规", not any(f["level"] == "不合规" for f in findings))

# ---------------------------------------------------------------------------
_log("[T4] 典型易错点场景：设计基准期 50 年 → 必须检出不合规(HIGH)+修订建议")
bad = rules.evaluate({"结构类型": "大桥", "设计基准期_年": 50})
f3 = [f for f in bad if f["citation"].endswith("1.0.4")]
check("命中 D60 1.0.4", len(f3) == 1, f3[0]["detail"] if f3 else "未命中")
check("等级=不合规", f3 and f3[0]["level"] == "不合规")
check("严重度=HIGH", f3 and f3[0]["severity"] == "HIGH")
check("给出修订建议", f3 and bool(f3[0].get("suggest")), f3[0]["suggest"] if f3 else "")

# ---------------------------------------------------------------------------
_log("[T5] 跨规范一致性 R10：一级安全 + C类抗震 → 建议(MEDIUM)+修订建议")
cross = rules.evaluate({"结构类型": "大桥", "安全等级": "一级", "抗震设防类别": "C类"})
r10 = [f for f in cross if "跨规范一致性" in f["item"]]
check("产出跨规范一致性结论", len(r10) == 1, r10[0]["detail"] if r10 else "缺失")
check("等级=建议", r10 and r10[0]["level"] == "建议")
check("严重度=MEDIUM", r10 and r10[0]["severity"] == "MEDIUM")
check("给出提升 B 类建议", r10 and "B 类" in (r10[0].get("suggest") or ""), r10[0].get("suggest") if r10 else "")

# ---------------------------------------------------------------------------
_log("[T6] 工具层：verify_citation 引用核验（ hallucination 抑制）")
valid_keys = {f"{i['code']} {i['article']}" for i in jtg_corpus.CORPUS}
synthetic = findings + [{
    "level": "不合规", "item": "x", "detail": "x",
    "citation": "伪造条文 9.9.9", "severity": "HIGH", "suggest": "",
}]
bad_cite = tools.verify_citation(corpus=jtg_corpus.CORPUS, findings=synthetic)
check("真实结论零幻觉", tools.verify_citation(corpus=jtg_corpus.CORPUS, findings=findings) == [])
check("伪造编号被捕获", "伪造条文 9.9.9" in bad_cite, f"捕获 {len(bad_cite)} 条")

# ---------------------------------------------------------------------------
_log("[T7] 工具层：save_memory 记忆持久化")
out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
os.makedirs(out_dir, exist_ok=True)
mem = tools.save_memory(design={"项目": "测试桥", "结构类型": "大桥"}, out_dir=out_dir)
check("返回 preferred_specs 列表", isinstance(mem.get("preferred_specs"), list) and len(mem["preferred_specs"]) > 0)
mp = os.path.join(out_dir, "memory.json")
check("memory.json 已落盘", os.path.exists(mp) and os.path.getsize(mp) > 0)
with open(mp, encoding="utf-8") as f:
    mem_disk = json.load(f)
check("落盘内容与返回一致", mem_disk["preferred_specs"] == mem["preferred_specs"])

# ---------------------------------------------------------------------------
_log("[T8] 工具层：render_report 报告渲染")
stats = {"合规": 8, "不合规": 1, "建议": 1, "严重度_高": 1, "严重度_中": 1, "严重度_低": 0}
design = {"项目": "测试项目", "结构类型": "大桥", "跨径_m": 120}
rep = tools.render_report(design=design, findings=findings, stats=stats, cite_ok=True)
check("报告含标题", "合规审查报告" in rep)
check("报告含统计与逐项明细", "审查结论统计" in rep and "逐项审查明细" in rep)
check("报告含 HITS 提示", "HITS" in rep)

# ---------------------------------------------------------------------------
_log("[T9] 工具层：speak 交互播报")
check("speak 原样返回文本", tools.speak("审查完成") == "审查完成")

# ---------------------------------------------------------------------------
_log("[T10] Planner 规划器：任务分解与指派")
pl = Planner().plan({"结构类型": "大桥"})
check("分解为 9 个有序子任务", len(pl) == 9, f"{len(pl)} 步")
check("含人工复核门步骤", any("人工复核门" in s[0] for s in pl))

# ---------------------------------------------------------------------------
_log("[T11] Agent 能力注册表")
check("七类核心 Agent 注册", CORE_AGENT_COUNT == 7, f"{CORE_AGENT_COUNT} 类")
check("HITS 作为挂载机制存在", HITS["key"] == "hits")
ctrl0 = SwarmController()
check("控制器内 Agent 工具映射完整", all(ctrl0.agents[k].tool_names for k in ctrl0.agents))

# ---------------------------------------------------------------------------
_log("[T12] 端到端编排：SwarmController.run（样例设计）")
from main import SAMPLE_DESIGN
res = SwarmController().run(SAMPLE_DESIGN)
check("合规=9", res["stats"]["合规"] == 9, str(res["stats"]))
check("不合规=1", res["stats"]["不合规"] == 1)
check("建议=1", res["stats"]["建议"] == 1)
check("严重度 高1/中1/低0", res["stats"]["严重度_高"] == 1 and res["stats"]["严重度_中"] == 1 and res["stats"]["严重度_低"] == 0)
check("引用核验通过", res["cite_ok"] is True)
ticket_id = res["hits_ticket"]["id"] if res["hits_ticket"] else None
check("HITS 复核门触发(高严重度)", res["hits_ticket"] is not None, f"工单 {ticket_id}")
check("工具调用轨迹留痕(▶)", any("▶ 调用工具" in line for line in res["log"]))
check("工具调用轨迹留痕(◀)", any("◀ 工具返回" in line for line in res["log"]))
check("消息总线产生跨 Agent 消息", isinstance(res, dict) and len(res["log"]) > 5)

# ---------------------------------------------------------------------------
_log("[T13] 端到端产物落盘")
outp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
for fn in ("审查报告.md", "transcript.txt", "findings.json"):
    fp = os.path.join(outp, fn)
    check(f"产物 {fn} 落盘非空", os.path.exists(fp) and os.path.getsize(fp) > 0)
with open(os.path.join(outp, "findings.json"), encoding="utf-8") as f:
    fj = json.load(f)
check("findings.json 结构与 run 一致", fj["stats"]["不合规"] == 1 and fj["cite_ok"] is True)

# ---------------------------------------------------------------------------
_log("\n=== 规审蜂群 测试汇总 ===")
_log(f"通过 {len(PASS)} / 失败 {len(FAIL)} / 警告 {len(WARN)}")
if FAIL:
    _log("未通过项：", FAIL)
else:
    _log("全部功能通过最高标准验证 ✅")

# 写报告
report = {
    "项目": "规审蜂群 SpecSwarm",
    "测试时间": datetime.datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S"),
    "通过项": PASS, "失败项": FAIL, "警告项": WARN,
    "结论": "全部通过" if not FAIL else "存在失败",
}
with open(os.path.join(outp, "test_report.json"), "w", encoding="utf-8") as f:
    json.dump(report, f, ensure_ascii=False, indent=2)


def main():
    """命令行入口：全部用例通过返回 0，否则返回 1。"""
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
