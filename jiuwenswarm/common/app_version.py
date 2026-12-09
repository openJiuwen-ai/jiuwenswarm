"""端侧 app_ver / device_type 版本判定（xiaoyi 手机/手表端）。

AskUser 结构化选项卡（status-update input-required 出站 + ToolExecute/
InvokeRsp 应答回传 + ask_user_id 契约字段）仅对 app_ver 达到门限的端侧
开启：手机端用 ASK_USER_TABS_MIN_APP_VER；手表端
（variables.systemVariables.device_type=smartWatch，独立版本线）用
ASK_USER_TABS_MIN_WATCH_APP_VER（均为完整元组逐段比较 >=）。
app_ver 与 device_type 由端侧随消息 data part 的
variables.systemVariables 携带（与 push_id 同层，既有字段，四段如
"11.7.10.900"），两者同帧同源；缺失/非法版本一律按不支持处理
（fail-closed）——旧端侧对契约外字段做严格 schema 校验，宁可不发卡也
不能破坏旧版本。

判定前提：手表端固件上报 device_type=smartWatch，手机/平板端上报
device_type=phone/pad。device_type 缺失（未上报/空值）按手机端门限判定
（保持旧行为，避免只上报 app_ver 的旧手机失去结构化选项卡）；因此不上报
device_type 的旧手表固件无法被手表门限拦住，端侧契约需保证手表端上报。

gateway（xiaoyi_connect）与 server（agent_adapter）共用同一实现，
避免两份拷贝语义漂移。
"""

# 手机端选项卡契约最低端侧版本门限（元组逐段比较，>=）。11.7.10 线第 208 构建
# 起端侧支持选项卡契约：11.7.10.208（含等号）与 11.7.10.209+ / 11.7.11+ 开启；
# 11.7.10.207 及更早（含裸三段 "11.7.10"/"11.7.9"，元组前缀比较小于四段
# 门限）与未上报/非法版本 fail-closed 走文本回退。
ASK_USER_TABS_MIN_APP_VER = (11, 7, 10, 208)

# 手表端选项卡契约最低端侧版本门限（元组逐段比较，>=）。手表走独立版本线
# 13.26.x：13.26.11.302（含等号）及更新构建开启，更早（含裸三段
# "13.26.11"/"13.26.10"）/ 未上报/非法版本 fail-closed 走文本回退。
ASK_USER_TABS_MIN_WATCH_APP_VER = (13, 26, 11, 302)

# systemVariables.device_type 表示手表端的取值（归一后比较，见
# is_watch_device_type；注意是归一值而非端侧原始值 "smartWatch"）。
WATCH_DEVICE_TYPE_NORMALIZED = "smartwatch"


def parse_version_tuple(app_ver: str) -> tuple[int, ...] | None:
    """点分版本号 → 整数元组（段数不定，端侧实为四段如 "11.7.10.200"）。

    每段取前导数字，遇到非数字段即截断（"11.7.10.200.beta1" →
    (11, 7, 10, 200)，预发版本按其数字前缀判定）。整串无数字返回 None。

    Args:
        app_ver: 端侧上报的版本字符串，如 "11.7.10.200"。

    Returns:
        版本各段整数元组；不可解析时为 None。
    """
    text = str(app_ver or "").strip()
    if not text:
        return None
    segments: list[int] = []
    for part in text.split("."):
        digits = ""
        for ch in part:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        segments.append(int(digits))
    if not segments:
        return None
    return tuple(segments)


def is_watch_device_type(device_type: str) -> bool:
    """端侧 device_type 是否表示手表端（systemVariables.device_type）。

    手表端上报值为 ``smartWatch``；这里按大小写不敏感、忽略
    ``_``/``-``/空格等分隔符归一后比较，兼容 ``smart_watch`` 等上报变体。

    Args:
        device_type: 端侧上报的设备类型字符串，如 "smartWatch"。

    Returns:
        归一后为手表类型时 True，否则 False。
    """
    normalized = "".join(
        ch for ch in str(device_type or "").strip().lower() if ch.isalnum()
    )
    return normalized == WATCH_DEVICE_TYPE_NORMALIZED


def xiaoyi_ask_user_tabs_supported(
    app_ver: str, device_type: str = ""
) -> bool:
    """端侧是否支持 AskUser 结构化选项卡（按设备类型选版本门限）。

    手表端（device_type 归一后为 smartWatch）用独立版本线门限
    ASK_USER_TABS_MIN_WATCH_APP_VER；其余设备（phone/pad/缺失）用
    ASK_USER_TABS_MIN_APP_VER。均为完整元组逐段比较（>= 含等号），版本
    缺失/非法解析为 None，按不支持处理（fail-closed）。

    device_type 缺失（未上报/空值）无法判断端侧属于哪条版本线，按手机端
    门限判定以保持旧行为（只上报 app_ver 的旧手机仍可用）；代价是不上报
    device_type 的旧手表固件无法被手表门限拦住，端侧契约需保证手表端上报。

    Args:
        app_ver: 端侧上报的版本字符串；缺失按不支持处理。
        device_type: 端侧上报的设备类型（systemVariables.device_type）；
            缺失/空值按手机端门限判断；smartWatch 走手表门限。

    Returns:
        版本达到对应门限时为 True，否则 False。
    """
    parsed = parse_version_tuple(app_ver)
    if parsed is None:
        return False
    if is_watch_device_type(device_type):
        return parsed >= ASK_USER_TABS_MIN_WATCH_APP_VER
    return parsed >= ASK_USER_TABS_MIN_APP_VER
