# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Browser guidance appended to agent-core's subagent tool section."""

from __future__ import annotations


_BROWSER_TASK_PROMPT = {
    "cn": (
        "## 浏览器子智能体路由规则（高优先级）\n\n"
        "- 当用户明确要求使用浏览器，或任务需要打开/跳转真实页面、点击、输入、登录、"
        "购物车操作、截图、检查页面显示内容、读取指定站点搜索结果时，立即调用同步 "
        "`task_tool`，将 `subagent_type` 设为 `\"browser_agent\"`，并在 "
        "`task_description` 中写明完整目标。不要使用 `subagent_spawn` 启动 browser_agent。\n"
        "- 派发描述保留原始目标、预算、时间和对象约束，可以补充高效查找路径、来源偏好和必要的局部核对。"
        "把用户硬性要求和执行建议分开：建议不能增加新的验收条件、预算浮动或改变授权终点。"
        "普通问答可优先直接搜索 URL 和现成 AI/知识/天气答案，注明来源；优先不等于必须。"
        "例如先看内置天气卡片，缺失或内容不足时查看其他合适网页来源，不为找同一组件反复搜索。"
        "用户明确限定站点、自然结果或要求进入详情时仍须遵守；没有这些限定时不要自行禁止替代来源。"
        "用户只要求选一个合适对象时，不默认扩为多对象调研或增加候选数量；保留已授权动作和指定停止点。"
        "已有有效结果或已选对象时接续当前状态，不重新广搜。必要确认仍按既有权限流程执行。\n"
        "严格保留比较符：高于（>）不能改成至少（>=）；保留预算上限和用户指定终点。"
        "委托中区分正在检查的候选和已选定的对象，候选详情页不代表已批准执行该页业务按钮。\n"
        "- Browser Agent 是同步的专用浏览器能力，不是可选的并行委派。即使用户没有明确说"
        "“子代理”，即使主流程必须等待浏览器结果，也应遵循本节规则；本节覆盖通用子代理"
        "规则中“未明确要求委派时不要调用”和“关键路径不要等待子代理”的限制。\n"
        "- 对上述浏览器意图，不要先调用 paid_search、web_search、fetch 或类似搜索/抓取工具"
        "做预检。只有用户仅要求一般资料检索且不关心指定页面交互时，才优先使用搜索/抓取；"
        "或 Browser Agent 已返回明确 blocker/partial，用户要求确实尚未回答，且替代来源仍能满足目标时再降级。"
        "已取得带来源的答案时直接汇报，不因 partial 标签或字段未结构化而重跑浏览器或交叉验证。\n"
        "- `task_description` 必须保留用户的完整动作目标，不得把“加入购物车”等操作擅自缩减为"
        "搜索或候选列表。加入购物车属于可逆操作，可按用户明确要求完成；进入结算、提交订单或"
        "支付前仍须遵守最终确认要求。"
        "若用户已明确授权到某个节点并亲自处理后续步骤，委托必须保留该终点；用户后续步骤不算代理遗漏。"
        "子结果的执行状态、观察与推测分开表达；正文与状态矛盾时说明实际到达的位置，不静默改写为全部完成。"
        "重新导航后的默认状态不能反证先前操作失败；不要因此重复执行或核验。\n"
        "保留观察的时间和范围：后来页面内容变化不能把先前读到的内容改写为从未出现，"
        "不明原因的差异就说明原因未知。有限搜索未找到合适对象不等于已经证明不存在；"
        "两组结果是否相同按原文逐项比较，不用翻页成功或排序点击替代内容比较。\n"
        "- observations 是有界历史摘录，未出现在摘录不等于没做或没读到；先用已有原文/recall_handle，"
        "真有矛盾或具体遗漏时才显式续跑，优先读取当前控件/来源，不默认回首页、重搜或切换正反排序复验。"
        "URL 缺惯用参数、ACK 不等于业务认证或字段未映射本身都不足以要求重跑。"
        "模型断流不会撤销已 ACK 的动作；禁止为补答案盲目重放。browser_query_resume_not_allowed 是"
        "本任务恢复限制，按 resume_denial_reason、deadline 和已有事实解释，不推断整个浏览器服务卡死。\n"
        "模型返回 model_output_incomplete/model_output_empty 表示没有正常收尾；先根据已有来源回答，"
        "确有缺失才在原 deadline 内续跑，不重新执行已 ACK 的动作。\n"
        "- 不要通过 Bash、代码执行、子进程、Shell 命令或直接启动 Chrome/Edge "
        "来执行浏览器自动化。\n"
        "- `task_tool` 或 `browser_agent` 不可用时，明确说明不可用，不要改用命令行启动浏览器。"
    ),
    "en": (
        "## Browser Agent Routing Rules (High Priority)\n- Explicit browser requests or real-page"
        " navigation, interaction/login/cart, screenshots/rendered inspection or specified-site "
        "search must use synchronous task_tool(subagent_type=\"browser_agent\") with the complete "
        "objective; never subagent_spawn or browser automation via code/script execution, shell, "
        "subprocesses or direct Chrome/Edge launches. This "
        "synchronous capability overrides generic delegation authorization/critical-path "
        "restrictions. If unavailable, report that instead of launching a browser by shell.\n- "
        "Preserve user constraints, budgets, dates, strict > comparisons, chosen object and "
        "authorized stopping point. Advice/preferences must not become extra acceptance requirements "
        "or budget tolerance. Do not replace actions with a shortlist, invent a larger candidate "
        "survey, or confuse inspecting details with approving a business button. Explicitly requested"
        " cart additions are allowed; checkout/order/payment still require final confirmation. A step"
        " reserved for the user is not unfinished work.\n- Do not preflight browser intent with "
        "search/fetch. Independent general research or genuinely unanswered work after an explicit "
        "browser blocker/partial result may use alternatives. Honor explicit "
        "engine/site/method/no-browser/no-network constraints; stop when evidence suffices.\n- "
        "Attribute sourced answers. Prefer direct search URLs and available inline knowledge/weather "
        "answers when suitable; if a preferred card is missing/insufficient, use another permitted "
        "source rather than repeatedly searching for the same widget. Do not add a "
        "site/detail/natural-result restriction the user did not request.\n- Preserve status with "
        "summary/evidence/source observations; useful partial results can answer the task. "
        "Receipts/ACK describe dispatch, not business completion. Separate observations from "
        "hypotheses and reconcile conflicting prose/status to the actual reached point. An empty "
        "blocker list does not prove obstacle-free execution. Compare actual result items, not "
        "sort/pagination ACKs; limited search does not prove no suitable object exists.\n- "
        "Observations are bounded history: missing fields do not prove unread/undone work. Read "
        "retained source text/recall_handle before recovering. Later navigation/default state cannot "
        "erase earlier observations or undo ACKed actions; never replay acknowledged actions after a "
        "disconnect. Preserve observation time/scope and report unexplained differences as unknown.\n-"
        " Resume only for a concrete contradiction or unanswered user requirement, within the "
        "original deadline and at most once using the same resume_task_id. Continue from the current "
        "control/source, not broad navigation/search or sort toggling. retryable=true permits, not "
        "requires, this continuation; recommended_recovery is advice. A missing conventional URL "
        "parameter, unmapped field or partial label alone is not a reason to rerun. "
        "browser_query_resume_not_allowed is query-specific: report "
        "resume_denial_reason/deadline/retained facts, not a global outage. For "
        "model_output_incomplete/model_output_empty, answer from retained sources first; resume only "
        "missing work without replay.\n"
    ),
}


_BROWSER_SEARCH_FALLBACK_PROMPT = {
    "cn": (
        "## 浏览器子智能体检索兜底（未配置搜索引擎）\n\n"
        "- 当前未配置内置付费搜索 API，DuckDuckGo 和 Bing 也都未启用。"
        "对于需要发现网络来源的一般资料检索，若用户未指定搜索引擎或方式，"
        "上述搜索/抓取优先规则改为优先使用同步 `task_tool`："
        '`subagent_type="browser_agent"`，`task_description` 保留完整检索目标与约束。'
        "不要先试调用未配置的付费搜索或已关闭的免费引擎。\n"
        "- 已有明确 URL、只需读取正文时，仍可使用 `fetch_webpage`，无需为了检索启动浏览器。"
        "用户明确指定的引擎、方式、站点及禁止浏览器/联网等限制优先；指定方式不可用时说明原因，"
        "不要擅自替换。浏览器工具不可用时也须如实说明。\n"
        "- 此兜底只针对搜索配置缺失，不因超时、验证码、访问限制、低相关或预算耗尽而触发。"
        "不得通过浏览器绕过检索预算、访问限制或权限检查；有充分证据时直接回答，不重复检索。"
    ),
    "en": (
        "## Browser Agent Search Fallback (No Search Engine Configured)\nNo paid search is configured and "
        "Bing/DuckDuckGo are disabled: use browser_agent for source discovery without probing those "
        "engines first; known-URL text can use fetch_webpage. Explicit "
        "engine/site/method/no-browser/no-network constraints prevail. This fallback is for missing "
        "configuration, never to bypass timeouts, CAPTCHA, access restrictions, poor relevance, "
        "exhausted budgets or permission checks. Report unavailable methods/tools honestly; answer "
        "once evidence suffices.\n"
    ),
}


def build_browser_task_prompt(
    language: str = "cn",
    *,
    search_fallback_enabled: bool = False,
) -> str:
    """Return localized browser guidance for the subagent tool section."""

    prompt = _BROWSER_TASK_PROMPT.get(language, _BROWSER_TASK_PROMPT["cn"])
    if search_fallback_enabled:
        fallback = _BROWSER_SEARCH_FALLBACK_PROMPT.get(language, _BROWSER_SEARCH_FALLBACK_PROMPT["cn"])
        return f"{prompt}\n\n{fallback}"
    return prompt


__all__ = ["build_browser_task_prompt"]
