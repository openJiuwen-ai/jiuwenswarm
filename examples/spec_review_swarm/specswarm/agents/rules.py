# -*- coding: utf-8 -*-
"""
规审蜂群 SpecSwarm —— 合规审查规则引擎（规则确定性版）

每条规则对应语料库(jtg_corpus.py)中的真实条文，对"设计输入"做结构化判定，
产出 合规 / 不合规 / 建议 三级结论，并回引条文编号（供引用核验 Agent 校验）。

本次升级新增（v2 审查深度）：
  · severity 严重度分级（HIGH / MEDIUM / LOW）—— 让审查结论可分轻重缓急；
  · suggest 自动修订建议 —— 不仅指出问题，还给出可落地的修改值与依据；
  · R10 跨规范一致性审查 —— 交叉校验「结构安全等级 ↔ 抗震设防类别」的匹配性。
LLM / 向量检索增强版为后续升级路径，不改变本引擎的确定性判定逻辑。
"""

# 结构类型 -> 要求的设计洪水频率
FLOOD_FREQ_REQUIRED = {
    "特大桥": "1/300",
    "大桥": "1/100",
    "中桥": "1/50",
    "小桥": "1/25",
    "涵洞": "1/25",
}

LOAD_LEVELS = ["公路-Ⅰ级", "公路-Ⅱ级"]
SEISMIC_CLASSES = ["A类", "B类", "C类", "D类"]


def _finding(level, item, detail, citation, severity="NONE", suggest=""):
    return {
        "level": level, "item": item, "detail": detail,
        "citation": citation, "severity": severity, "suggest": suggest,
    }


def _missing(value):
    """判定设计输入字段是否缺失（None / 空串），避免以 0 冒充真实取值。"""
    return value is None or value == ""


def _pending(item, field, citation):
    """输入字段缺失时的结论：不臆造默认值、不判 HIGH 不合规，交由人工补齐。"""
    return _finding(
        "建议", item,
        f"设计输入缺失「{field}」，未参与阈值判定；按 bind.md 质量门控请补充该字段后重审。",
        citation, severity="NONE",
        suggest=f"请补充设计输入字段「{field}」后重新执行审查。",
    )


def _is_express_or_class1(design):
    """依据 B01-3.0.2 与设计速度/公路等级识别高速公路、一级公路。"""
    grade = str(design.get("公路等级", ""))
    project = str(design.get("项目", ""))
    speed = design.get("设计速度_kmh")
    if "高速" in grade or "一级" in grade or "高速" in project or "一级" in project:
        return True
    if not _missing(speed):
        try:
            return float(speed) >= 60  # 高速 80/100/120，一级 60/80/100
        except (TypeError, ValueError):
            return False
    return False


def evaluate(design):
    """对设计输入执行全部规则，返回 findings 列表。"""
    f = []

    # R1 设计洪水频率（D60-3.1.2）
    stype = design.get("结构类型", "")
    req = FLOOD_FREQ_REQUIRED.get(stype)
    if req:
        got = design.get("设计洪水频率", "")
        if _missing(got):
            f.append(_pending("设计洪水频率", "设计洪水频率", "JTG D60-2015 3.1.2"))
        elif got == req:
            f.append(_finding("合规", "设计洪水频率",
                              f"{stype}设计洪水频率取 {got}，满足 {req} 要求。", "JTG D60-2015 3.1.2"))
        else:
            f.append(_finding("不合规", "设计洪水频率",
                              f"{stype}设计洪水频率应为 {req}，当前填写为 {got}，存在行洪安全风险。",
                              "JTG D60-2015 3.1.2", severity="HIGH",
                              suggest=f"建议将设计洪水频率调整为 {req}（{stype} 对应要求，见 JTG D60-2015 3.1.2）。"))

    # R2 汽车荷载等级（D60-4.1.3）
    load = design.get("汽车荷载等级", "")
    if _missing(load):
        f.append(_pending("汽车荷载等级", "汽车荷载等级", "JTG D60-2015 4.1.3"))
    elif load in LOAD_LEVELS:
        f.append(_finding("合规", "汽车荷载等级",
                          f"汽车荷载等级取 {load}，属规范允许等级。", "JTG D60-2015 4.1.3"))
    else:
        f.append(_finding("不合规", "汽车荷载等级",
                          f"汽车荷载等级 {load} 不在允许值 {LOAD_LEVELS} 内。", "JTG D60-2015 4.1.3",
                          severity="HIGH",
                          suggest=f"建议采用规范允许的汽车荷载等级：{LOAD_LEVELS}。"))

    # R3 设计基准期（D60-1.0.4）
    base = design.get("设计基准期_年", None)
    if _missing(base):
        f.append(_pending("设计基准期", "设计基准期_年", "JTG D60-2015 1.0.4"))
    elif base == 100:
        f.append(_finding("合规", "设计基准期",
                          f"设计基准期 {base} 年，满足 100 年要求。", "JTG D60-2015 1.0.4"))
    else:
        f.append(_finding("不合规", "设计基准期",
                          f"设计基准期应为 100 年，当前为 {base} 年，与规范冲突。", "JTG D60-2015 1.0.4",
                          severity="HIGH",
                          suggest="建议将设计基准期修改为 100 年（JTG D60-2015 1.0.4 规定公路桥涵设计基准期为 100 年）。"))

    # R4 安全等级（D60-4.1.6，强制表述「不应低于一级」）
    if stype in ("大桥", "中桥"):
        sec = design.get("安全等级", "")
        if _missing(sec):
            f.append(_pending("结构安全等级", "安全等级", "JTG D60-2015 4.1.6"))
        elif sec == "一级":
            f.append(_finding("合规", "结构安全等级",
                              f"{stype}安全等级取一级，满足不应低于一级要求。", "JTG D60-2015 4.1.6"))
        else:
            f.append(_finding("不合规", "结构安全等级",
                              f"{stype}安全等级当前为 {sec}，低于 JTG D60-2015 4.1.6「不应低于一级」的强制要求。",
                              "JTG D60-2015 4.1.6", severity="HIGH",
                              suggest="建议结构安全等级提高至一级（JTG D60-2015 4.1.6 强制条款）。"))

    # R5 车道宽度 / R6 硬路肩（B01-4.0.5）
    clear = design.get("净空", {}) or {}
    lane = clear.get("单车道宽_m", None)
    if _missing(lane):
        f.append(_pending("车道宽度", "净空.单车道宽_m", "JTG B01-2014 4.0.5"))
    else:
        express = _is_express_or_class1(design)
        req_lane = 3.75 if express else 3.5
        scope = ("高速公路/一级公路整体式路基按 B01-4.0.5 应不小于 3.75 m" if express
                 else "非高速/一级公路参照通用下限 3.5 m（B01-4.0.5 强制条款仅覆盖高速/一级）")
        if lane >= req_lane:
            f.append(_finding("合规", "车道宽度",
                              f"单车道宽 {lane} m，满足 {scope} 要求。", "JTG B01-2014 4.0.5"))
        else:
            f.append(_finding("不合规", "车道宽度",
                              f"单车道宽 {lane} m 低于 {req_lane} m（{scope}）。", "JTG B01-2014 4.0.5",
                              severity="HIGH" if express else "MEDIUM",
                              suggest=f"建议单车道宽不小于 {req_lane} m（{scope}）。"))

    shoulder = clear.get("硬路肩_m", None)
    lanes = clear.get("车道数", None)
    if _missing(shoulder) or _missing(lanes):
        f.append(_pending("硬路肩宽度", "净空.硬路肩_m / 净空.车道数", "JTG B01-2014 4.0.5"))
    else:
        req_sh = 3.0 if lanes >= 8 else 2.5
        if shoulder >= req_sh:
            f.append(_finding("合规", "硬路肩宽度",
                              f"硬路肩 {shoulder} m，满足 {req_sh} m 要求。", "JTG B01-2014 4.0.5"))
        else:
            f.append(_finding("建议", "硬路肩宽度",
                              f"硬路肩 {shoulder} m 低于 {req_sh} m 要求。", "JTG B01-2014 4.0.5",
                              severity="LOW",
                              suggest=f"建议硬路肩宽度不小于 {req_sh} m（JTG B01-2014 4.0.5）。"))

    # R7 抗震设防（JTG/T 2231-01 3.1.2）
    seismic = design.get("抗震设防类别", "")
    if _missing(seismic):
        f.append(_pending("抗震设防类别", "抗震设防类别", "JTG/T 2231-01-2020 3.1.2"))
    elif seismic in SEISMIC_CLASSES:
        note = "需按 E1/E2 两水准设防。" if seismic in ("A类", "B类") else "按对应水准设防。"
        f.append(_finding("合规", "抗震设防类别",
                          f"抗震设防类别 {seismic}，{note}", "JTG/T 2231-01-2020 3.1.2"))
    else:
        f.append(_finding("不合规", "抗震设防类别",
                          f"抗震设防类别 {seismic} 未明确或非法。", "JTG/T 2231-01-2020 3.1.2",
                          severity="HIGH",
                          suggest="请明确抗震设防类别（A/B/C/D 类，见 JTG/T 2231-01-2020 3.1.2）。"))

    # R8 养护经常检查频率（H10-3.2.4）
    freq = (design.get("养护", {}) or {}).get("经常检查频率", "")
    if _missing(freq):
        f.append(_pending("桥梁经常检查频率", "养护.经常检查频率", "JTG H10-2009 3.2.4"))
    elif "每月" in freq:
        f.append(_finding("合规", "桥梁经常检查频率",
                          f"经常检查频率'{freq}'，满足每月不少于一次要求。", "JTG H10-2009 3.2.4"))
    else:
        f.append(_finding("建议", "桥梁经常检查频率",
                          f"未明确每月不少于一次的经常检查频率。", "JTG H10-2009 3.2.4",
                          severity="LOW",
                          suggest="建议明确桥梁经常检查频率不少于每月一次（JTG H10-2009 3.2.4）。"))

    # R9 沥青路面压实度（F40-5.2.1）
    pave = design.get("路面", {}) or {}
    if pave.get("类型") == "沥青混凝土":
        target = pave.get("压实度_目标", None)
        if _missing(target):
            f.append(_pending("沥青路面压实度", "路面.压实度_目标", "JTG F40-2004 5.2.1"))
        elif target >= 0.96:
            f.append(_finding("合规", "沥青路面压实度",
                              f"压实度目标 {int(target*100)}%，满足高速/一级不小于 96% 要求。", "JTG F40-2004 5.2.1"))
        else:
            f.append(_finding("不合规", "沥青路面压实度",
                              f"压实度目标 {int(target*100)}% 低于 96%。", "JTG F40-2004 5.2.1",
                              severity="HIGH",
                              suggest="建议沥青路面压实度目标不小于 96%（JTG F40-2004 5.2.1）。"))

    # R10 跨规范一致性审查：结构安全等级 ↔ 抗震设防类别 匹配性
    if stype in ("大桥", "中桥") and design.get("安全等级", "") == "一级":
        if seismic in ("A类", "B类"):
            f.append(_finding("合规", "跨规范一致性(安全↔抗震)",
                              f"{stype}为一级安全等级的重要桥梁，抗震设防类别 {seismic} 匹配，需按两水准设防。",
                              "JTG/T 2231-01-2020 3.1.2"))
        elif seismic in ("C类", "D类"):
            f.append(_finding("建议", "跨规范一致性(安全↔抗震)",
                              f"一级安全等级的重要桥梁，抗震设防类别 {seismic} 偏低，重要桥梁宜不低于 B 类。",
                              "JTG/T 2231-01-2020 3.1.2", severity="MEDIUM",
                              suggest="建议将抗震设防类别提升至 B 类（一级安全等级重要桥梁，见 JTG/T 2231-01-2020 3.1.2）。"))
        # 未填写抗震类别的情况已在 R7 覆盖

    # R11 桥涵结构类型合法性（D60-3.1.1）
    valid_types = ["特大桥", "大桥", "中桥", "小桥", "涵洞"]
    if _missing(stype):
        f.append(_pending("桥涵结构类型", "结构类型", "JTG D60-2015 3.1.1"))
    elif stype in valid_types:
        f.append(_finding("合规", "桥涵结构类型",
                          f"结构类型'{stype}'属于规范分类（特大桥/大桥/中桥/小桥/涵洞）。",
                          "JTG D60-2015 3.1.1"))
    else:
        f.append(_finding("不合规", "桥涵结构类型",
                          f"结构类型'{stype}'不在规范分类内。", "JTG D60-2015 3.1.1",
                          severity="HIGH",
                          suggest="请按 JTG D60-2015 3.1.1 规范桥涵分类填写结构类型。"))

    return f
