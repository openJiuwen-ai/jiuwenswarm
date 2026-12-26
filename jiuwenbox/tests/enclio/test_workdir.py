# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Report workdir failures without hiding sandbox or cleanup failures."""


import errno
from unittest.mock import Mock

import pytest

from jiuwenbox.enclio._supervisor import Supervisor, _Stop


@pytest.mark.parametrize('number,code', [
    (errno.ENOENT, 'workdir_not_found'),
    (errno.EACCES, 'workdir_permission_denied'),
    (errno.ENOTDIR, 'workdir_not_directory'),
    (errno.ELOOP, 'workdir_unavailable'),
])
def test_workdir_packet_preserves_errno_classification(number, code):
    supervisor = object.__new__(Supervisor)
    supervisor.command_started = False
    supervisor.roles = {}
    channel = Mock()
    channel.recv.side_effect = [b'E', f'Ecwd{number}'.encode()]
    with pytest.raises(_Stop) as error:
        supervisor._consume_status(channel)
    assert (error.value.status, error.value.stage, error.value.code) == ('setup_error', 'cwd', code)
    assert supervisor.command_started is False


@pytest.mark.parametrize('packet,started,roles', [
    (b'Einit', False, {}),
    (b'Ecwd0', False, {}),
    (b'Ecwd4096', False, {}),
    (b'Ecwdinvalid', False, {}),
    (b'Ecwd2', None, {'init': (None, 3)}),
    (b'Ecwd2', True, {'init': (None, 3)}),
])
def test_invalid_or_late_workdir_packet_does_not_claim_safe_retry(packet, started, roles):
    supervisor = object.__new__(Supervisor)
    supervisor.command_started = started
    supervisor.roles = roles
    channel = Mock()
    channel.recv.side_effect = [b'E', packet]
    with pytest.raises(_Stop) as error:
        supervisor._consume_status(channel)
    assert (error.value.stage, error.value.code) == ('init', 'sandbox_view_or_filter_failed')
    assert supervisor.command_started is started
