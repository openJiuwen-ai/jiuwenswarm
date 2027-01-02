# -*- coding: utf-8 -*-
"""
规审蜂群 SpecSwarm —— 一键复现与自检脚本（评委现场复现用）

运行：python verify.py
作用：端到端重跑 main.py → 执行 44 项断言 → 校验 6 类产物非空、结论字段齐全、
      引用核验通过、确定性成立 → 输出 output/verify_report.json。
退出码 0 表示全部通过；任何一项失败返回 1 并打印原因。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone


import logging

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
logger = logging.getLogger(__name__)


def _log(*args):
    """通过 logging 输出与 CLI 等价的文本，保持脚本输出契约不变。"""
    logger.info(" ".join(str(arg) for arg in args))
LOCAL_TZ = timezone(timedelta(hours=8))

from specs.jtg_corpus import CORPUS

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "output")
sys.path.append(BASE)

PRODUCTS = [
    "审查报告.md", "transcript.txt", "findings.json",
    "hits_ticket.json", "memory.json", "test_report.json",
]


def run_py(script):
    p = subprocess.run(
        [sys.executable, script], cwd=BASE, capture_output=True,
        text=True, encoding="utf-8", errors="replace"
    )
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main():
    checks = []

    code, log = run_py("main.py")
    checks.append({"item": "端到端运行 main.py", "pass": code == 0, "detail": "退出码 %d" % code})

    code, testlog = run_py("test_specswarm.py")
    passed_line = next(
        (line.strip() for line in testlog.splitlines()
         if "通过" in line and "失败" in line and "/" in line),
        ""
    )
    checks.append({"item": "44 项严格断言", "pass": code == 0 and "失败 0" in testlog,
                   "detail": passed_line or "退出码 %d" % code})

    for name in PRODUCTS:
        path = os.path.join(OUT, name)
        ok = os.path.isfile(path) and os.path.getsize(path) > 0
        checks.append({"item": "产物落盘 %s" % name, "pass": ok,
                       "detail": ("%d 字节" % os.path.getsize(path)) if ok else "缺失或为空"})

    findings_path = os.path.join(OUT, "findings.json")
    if os.path.isfile(findings_path):
        with open(findings_path, encoding="utf-8") as f:
            data = json.load(f)
        fs = data.get("findings", [])
        checks.append({"item": "引用核验零幻觉", "pass": bool(data.get("cite_ok")),
                       "detail": "cite_ok=%s" % data.get("cite_ok")})
        checks.append({"item": "全部结论带条文回引", "pass": all(f.get("citation") for f in fs),
                       "detail": "%d/%d 条带 citation" % (sum(1 for f in fs if f.get("citation")), len(fs))})
        checks.append({"item": "结论统计 合规9/不合规1/建议1",
                       "pass": data.get("stats", {}).get("合规") == 9
                       and data.get("stats", {}).get("不合规") == 1
                       and data.get("stats", {}).get("建议") == 1,
                       "detail": json.dumps(data.get("stats", {}), ensure_ascii=False)})
        ticket_path = os.path.join(OUT, "hits_ticket.json")
        high = [x for x in fs if x.get("severity") == "HIGH"]
        corpus_codes = {c["code"] + " " + c["article"] for c in CORPUS}
        try:
            if os.path.isfile(ticket_path):
                with open(ticket_path, encoding="utf-8") as f:
                    tdata = json.load(f)
            else:
                tdata = {}
            titems = tdata.get("items") or []
            ticket_ok = (
                bool(titems)
                and len(titems) == len(high)
                and [t.get("item") for t in titems] == [x.get("item") for x in high]
                and all(t.get("citation") in corpus_codes for t in titems)
            )
            tdetail = "工单 %d 项与 findings 中 HIGH %d 项一致且引用均为真实条文" % (len(titems), len(high))
        except Exception as exc:
            ticket_ok, tdetail = False, "工单解析失败：%s" % exc
        checks.append({"item": "高严重度结论触发 HITS 工单",
                       "pass": ticket_ok, "detail": tdetail})

    ok_all = all(c["pass"] for c in checks)
    report = {
        "generated_at": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
        "python": sys.version.split()[0],
        "overall": "PASS" if ok_all else "FAIL",
        "passed": sum(1 for c in checks if c["pass"]),
        "total": len(checks),
        "checks": checks,
    }
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "verify_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    _log("=" * 60)
    _log("规审蜂群 SpecSwarm · 一键复现自检")
    _log("=" * 60)
    for c in checks:
        _log("  %s %-32s %s" % ("✅" if c["pass"] else "❌", c["item"], c["detail"]))
    _log("-" * 60)
    _log("汇总：%d/%d 通过 ｜ 结论：%s" % (report["passed"], report["total"], report["overall"]))
    _log("详细报告：output/verify_report.json")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
