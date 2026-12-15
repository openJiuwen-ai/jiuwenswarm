import pytest

from jiuwenswarm.common.mcp_config import build_mcp_server_config


@pytest.mark.parametrize("transport", ["sse", "streamable-http"])
def test_transport_tls_is_independent_from_token_tls(transport):
    entry = {"name": "gateway", "transport": transport, "url": "https://gateway.example/mcp"}

    def build(**options):
        return build_mcp_server_config({**entry, **options}, server_id_scope="test")

    default = build()
    for value in (True, "false", 0, None):
        assert build(server_tls_verify=value).server_id == default.server_id
    insecure = build(server_tls_verify=False)
    assert insecure.params == {"server_tls_verify": False}
    assert insecure.server_id != default.server_id
    token_only = build(dynamic_token_url="https://auth.example/token", ssl_verify=False)
    assert token_only.params == default.params
