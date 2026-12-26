

def test_a_refusal_carries_its_reason_in_the_field_the_envelope_reports():
    """A guardrail that cannot say why it refused is a guardrail nobody can obey.

    A refusal whose reason is only in ``detail`` reaches the model as
    ``success=False error=''``: with no reason to work with, a model reports the document
    written and stops, and nothing on screen says the write did not happen. The envelope
    reports ``error``, so the reason must be there too.
    """
    from jiuwenswarm.clouddoc.tools.common import _fail

    out = _fail("这段内容含 markdown 记号")
    assert out["ok"] is False
    assert out["detail"] == "这段内容含 markdown 记号"
    assert out["error"] == out["detail"], "拒绝理由必须同时出现在信封读取的字段里"

    # An explicit error still wins: a few callers distinguish the two.
    out = _fail("给人看的话", error="machine_readable")
    assert out["detail"] == "给人看的话" and out["error"] == "machine_readable"
