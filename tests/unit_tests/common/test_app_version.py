# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""common.app_version 版本判定单测。

AskUser 结构化选项卡按端侧 app_ver（systemVariables.app_ver，四段如
"11.7.10.900"）/ device_type（systemVariables.device_type）开关：手机端
>= 门限 ASK_USER_TABS_MIN_APP_VER（11.7.10.208，含等号）开启；手表端
（smartWatch，独立版本线）>= 门限 ASK_USER_TABS_MIN_WATCH_APP_VER
（13.26.11.302，含等号）开启。版本低于门限（含裸三段前缀）/ 未上报 /
非法格式均 fail-closed 关闭；device_type 缺失/空值回落手机端门限。
"""

from __future__ import annotations

import pytest

from jiuwenswarm.common.app_version import (
    ASK_USER_TABS_MIN_APP_VER,
    ASK_USER_TABS_MIN_WATCH_APP_VER,
    is_watch_device_type,
    parse_version_tuple,
    xiaoyi_ask_user_tabs_supported,
)


@pytest.mark.parametrize(
    "app_ver,expected",
    [
        ("11.7.10.208", True),  # 门限等号（含等号边界）
        ("11.7.10.208.beta1", True),  # 预发按数字前缀判定，解析为 (11,7,10,208)
        ("11.7.10.209", True),  # 边界上方构建号
        ("11.7.10.900", True),  # 端侧当前实测版本
        ("11.7.11.100", True),
        ("11.7.11", True),
        ("12.0.0.300", True),
        ("99.99.99", True),  # 合成高版本仍放行
        ("100.0.0.100", True),
        ("11.7.10.207", False),  # 门限等号下方（边界-1）
        ("11.7.10.200", False),  # 低于门限构建
        ("11.7.10", False),  # 裸三段是门限元组的前缀，比较小于四段门限
        ("11.7.9.301", False),  # 旧门限，现已低于新门限
        ("11.7.9.301.beta1", False),
        ("11.7.9.302", False),
        ("11.7.9.300", False),
        ("11.7.9.200", False),  # 11.7.9 线更早构建
        ("11.7.9", False),  # 裸三段是门限元组的前缀
        ("11.7.8.999", False),
        ("11.6.30.100", False),
        ("", False),  # 未上报：fail-closed
        ("unknown", False),  # 非法格式：fail-closed
        ("11", False),  # 段数不足
        ("abc.7.10", False),
    ],
)
def test_xiaoyi_ask_user_tabs_supported(app_ver, expected):
    assert xiaoyi_ask_user_tabs_supported(app_ver, "phone") is expected


@pytest.mark.parametrize(
    "app_ver,expected",
    [
        ("11.7.10.200", (11, 7, 10, 200)),
        ("11.7.10.900", (11, 7, 10, 900)),
        ("11.7.10.beta1", (11, 7, 10)),
        ("11.7.9.301", (11, 7, 9, 301)),
        ("2.0", (2, 0)),
        ("", None),
        (None, None),
        ("beta", None),
        ("11.7.x", (11, 7)),  # 非数字段截断，保留数字前缀
    ],
)
def test_parse_version_tuple(app_ver, expected):
    assert parse_version_tuple(app_ver) == expected


def test_min_app_ver_constant():
    """最低版本常量锁定 11.7.10.208（含等号，元组比较）。

    11.7.10 线第 208 构建起端侧支持选项卡契约：门限等号与
    11.7.10.209+/11.7.11+ 开启；11.7.10.207 及更早（含裸三段
    "11.7.10"/"11.7.9"）与未上报/非法格式 fail-closed。
    """
    assert ASK_USER_TABS_MIN_APP_VER == (11, 7, 10, 208)
    assert xiaoyi_ask_user_tabs_supported("11.7.10.208", "phone")
    assert xiaoyi_ask_user_tabs_supported("11.7.10.208.beta1", "phone")
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900", "phone")
    assert xiaoyi_ask_user_tabs_supported("12.0.0.300", "phone")
    assert not xiaoyi_ask_user_tabs_supported("11.7.10.207", "phone")
    assert not xiaoyi_ask_user_tabs_supported("11.7.10.200", "phone")
    assert not xiaoyi_ask_user_tabs_supported("11.7.9.301", "phone")
    assert not xiaoyi_ask_user_tabs_supported("11.7.10", "phone")
    assert not xiaoyi_ask_user_tabs_supported("", "phone")


@pytest.mark.parametrize(
    "device_type,expected",
    [
        ("smartWatch", True),
        ("SMART_WATCH", True),
        (" smartwatch ", True),
        ("smart-watch", True),
        ("phone", False),
        ("tablet", False),
        ("winpc", False),
        ("", False),
        (None, False),
    ],
)
def test_is_watch_device_type(device_type, expected):
    assert is_watch_device_type(device_type) is expected


@pytest.mark.parametrize(
    "app_ver,expected",
    [
        ("13.26.11.302", True),  # 门限等号（含等号边界）
        ("13.26.11.302.beta1", True),  # 预发按数字前缀判定
        ("13.26.11.303", True),
        ("13.26.12.1", True),
        ("13.27.0.1", True),
        ("14.0.0.0", True),
        ("13.26.11.301", False),  # 门限等号下方（边界-1）
        ("13.26.11.300", False),
        ("13.26.11", False),  # 裸三段是门限元组的前缀
        ("13.26.10.315", False),  # 上一版候选门限，低于新门限
        ("13.26.9.999", False),
        ("11.7.10.900", False),  # 手机端版本线达不到手表门限
        ("", False),  # 未上报：fail-closed
        ("unknown", False),  # 非法格式：fail-closed
    ],
)
def test_xiaoyi_ask_user_tabs_supported_watch(app_ver, expected):
    """手表端（smartWatch）按独立版本线门限判定。"""
    assert xiaoyi_ask_user_tabs_supported(app_ver, "smartWatch") is expected
    assert xiaoyi_ask_user_tabs_supported(app_ver, "smart_watch") is expected


def test_device_type_selects_threshold():
    """仅手表端走手表门限；手机/平板/缺失 device_type 按手机门限。"""
    # 手机/平板版本线：手机门限放行，手表门限不适用
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900", "phone") is True
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900", "pad") is True
    # 缺失 device_type：回落手机门限（保持旧行为，只上报 app_ver 的旧手机可用）
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900", "") is True
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900") is True
    # 平板与手机同门限：门限等号放行、门限下方关闭
    assert xiaoyi_ask_user_tabs_supported("11.7.10.208", "pad") is True
    assert xiaoyi_ask_user_tabs_supported("11.7.10.207", "pad") is False
    # 手表版本线：非手表设备类型按手机门限（13.26.x 远高于手机门限）
    assert xiaoyi_ask_user_tabs_supported("13.26.11.301", "phone") is True
    assert xiaoyi_ask_user_tabs_supported("13.26.11.301", "smartWatch") is False


def test_missing_device_type_falls_back_to_phone_threshold():
    """device_type 缺失/空值回落手机端门限（保持旧行为，向后兼容）。

    判定前提是手表端固件均上报 device_type=smartWatch。未上报 device_type
    的端侧（旧手机等）按手机端门限判定，避免失去结构化选项卡；代价是不
    上报该字段的旧手表固件无法被手表门限拦住（已知限制）。
    """
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900", "") is True
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900", "  ") is True
    assert xiaoyi_ask_user_tabs_supported("11.7.10.900") is True
    # 手机版本线低于门限：仍 fail-closed
    assert xiaoyi_ask_user_tabs_supported("11.7.10.207", "") is False
    # 手表版本线缺 device_type：按手机门限（13.26.x 恒高于 11.7.10.208）
    assert xiaoyi_ask_user_tabs_supported("13.26.11.301", "") is True


def test_min_watch_app_ver_constant():
    """手表端最低版本常量锁定 13.26.11.302（含等号，元组比较）。"""
    assert ASK_USER_TABS_MIN_WATCH_APP_VER == (13, 26, 11, 302)
    assert xiaoyi_ask_user_tabs_supported("13.26.11.302", "smartWatch")
    assert xiaoyi_ask_user_tabs_supported(
        "13.26.11.302.beta1", "smartWatch"
    )
    assert not xiaoyi_ask_user_tabs_supported(
        "13.26.11.301", "smartWatch"
    )
    assert not xiaoyi_ask_user_tabs_supported("13.26.11", "smartWatch")
    assert not xiaoyi_ask_user_tabs_supported("", "smartWatch")
