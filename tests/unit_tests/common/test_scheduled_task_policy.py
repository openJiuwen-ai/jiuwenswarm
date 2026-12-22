# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Test the standalone commands recognized by scheduled-task execution."""

import pytest

from jiuwenswarm.common.scheduled_task_policy import is_explicit_scheduled_task_creation


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("创建一个每五分钟提醒我喝水的定时任务", True),
        ("每五分钟创建喝水定时任务", True),
        ("每隔 5 分钟创建喝水定时任务", True),
        ("每天新建一个晨会定时提醒。", True),
        ("请帮我再新建一个定时任务。", True),
        ("Create a recurring reminder to remind me to drink water.", True),
        ("提醒我喝水。", False),
        ("每五分钟提醒我喝水", False),
        ("说明如何创建一个定时任务", False),
        ("不要创建定时任务。", False),
        ("创建一个定时任务说明文档", False),
        ("创建一个定时任务，然后发送本轮报告。", False),
        ("每五分钟创建喝水定时任务，然后计算 27 + 15。", False),
        ("每五分钟创建报告并发送定时任务", False),
        ("Create a cron job to remind me to drink water and then send the report now.", False),
        ("Create a cron job to remind me to drink water then send the report now.", False),
        ("Create a cron job to remind me to drink water as well as send the report now.", False),
        ("Tell me how to create a scheduled task.", False),
        ("", False),
    ],
)
def test_explicit_scheduled_task_creation(text, expected):
    assert is_explicit_scheduled_task_creation(text) is expected
