"""chat.command.mcp 历史折叠必须保留 mcp_payload，刷新后才能重建 /mcp 卡片。

对应检视意见：_HISTORY_COLLAPSE_KEEP_KEYS 同组新增 command_name/command_input/
mcp_error_code 时漏掉 mcp_payload，超预算折叠会静默丢卡片数据。
"""

from jiuwenswarm.server.wire_truncate import (
    _collapse_oversized_history_record,
    _minimal_history_record_for_wire,
)


def _mcp_record() -> dict:
    return {
        "event_type": "chat.command.mcp",
        "request_id": "req-mcp",
        "content": "/mcp list\n" + "x" * 100000,
        "timestamp": 1700000000,
        "command_name": "mcp",
        "command_input": "/mcp list",
        "mcp_payload": {"type": "list", "items": [{"name": "jira", "enabled": True}]},
    }


def test_collapse_keeps_mcp_payload():
    collapsed = _collapse_oversized_history_record(_mcp_record())
    assert collapsed["command_input"] == "/mcp list"
    assert collapsed["mcp_payload"]["type"] == "list"
    assert collapsed["mcp_payload"]["items"][0]["name"] == "jira"


def test_minimal_keeps_mcp_payload_key():
    minimal = _minimal_history_record_for_wire(_mcp_record())
    assert "mcp_payload" in minimal
