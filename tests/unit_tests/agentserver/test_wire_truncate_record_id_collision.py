"""BUG-7 回归：同请求多条超大 chat.final 的 record_id 必须互不相同。

wire_truncate.split_history_record_for_stream 的 record_id 曾取
``id or request_id``——同请求第二条 final 必然碰撞，前端按 record_id 重组
时分片交叉拼接。修复后无 id 的 record 以 ``request_id:<内容哈希前12位>`` 为键，
内容不同则键不同；内容完全相同的多条 final 键相同但分片可互换，重组无歧义。
"""

from jiuwenswarm.server.wire_truncate import split_history_record_for_stream

_LONG_A = "甲" * 40000  # 40k 字符（≈120KB）→ 必然切片
_LONG_B = "乙" * 30000  # 30k 字符（≈90KB）→ 同样超单帧预算


def _final_record(content: str, request_id: str = "req_bug7") -> dict:
    return {
        "event_type": "chat.final",
        "request_id": request_id,
        "content": content,
        "timestamp": 1700000000,
    }


def test_two_finals_same_request_get_distinct_record_ids():
    parts_a = split_history_record_for_stream(_final_record(_LONG_A))
    parts_b = split_history_record_for_stream(_final_record(_LONG_B))
    assert len(parts_a) > 1 and len(parts_b) > 1, "两条 final 都应触发切片"
    id_a = parts_a[0]["_part"]["record_id"]
    id_b = parts_b[0]["_part"]["record_id"]
    assert id_a != id_b, "同请求两条 final 的重组键必须互不相同"
    assert id_a.startswith("req_bug7:") and id_b.startswith("req_bug7:")


def test_part_index_unique_within_each_record_key():
    parts_a = split_history_record_for_stream(_final_record(_LONG_A))
    parts_b = split_history_record_for_stream(_final_record(_LONG_B))
    id_a = parts_a[0]["_part"]["record_id"]
    id_b = parts_b[0]["_part"]["record_id"]
    assert id_a != id_b
    zeros_a = [c["_part"]["part_idx"] for c in parts_a if c["_part"]["record_id"] == id_a]
    zeros_b = [c["_part"]["part_idx"] for c in parts_b if c["_part"]["record_id"] == id_b]
    assert zeros_a.count(0) == 1 and zeros_b.count(0) == 1


def test_identical_finals_share_key_but_reassemble_identically():
    content = "丙" * 35000
    parts_a = split_history_record_for_stream(_final_record(content))
    parts_b = split_history_record_for_stream(_final_record(content))
    id_a = parts_a[0]["_part"]["record_id"]
    id_b = parts_b[0]["_part"]["record_id"]
    assert id_a == id_b, "内容完全相同的两条 final 键相同（分片可互换，重组无歧义）"
    assert "".join(c["content"] for c in parts_a) == content
    assert "".join(c["content"] for c in parts_b) == content


def test_record_with_explicit_id_keeps_its_id():
    record = _final_record(_LONG_A)
    record["id"] = "rid:user:5"
    parts = split_history_record_for_stream(record)
    assert parts[0]["_part"]["record_id"] == "rid:user:5", "显式 id 保持原键（前端兼容）"
