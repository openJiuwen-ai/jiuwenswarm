"""Apply the Gateway outbound-queue fix when the Gateway loads extensions.

The patch itself lives in ``jiuwenswarm.gateway.outbound_queue_patch``; this
built-in extension exists only so the Gateway process runs that code at startup
(see issue #8499).
"""

from jiuwenswarm.gateway.outbound_queue_patch import install_gateway_outbound_queue_patch


async def register_extensions(registry):
    """Install the queue patch before the Web channel starts serving traffic."""
    del registry  # The guard has no application-plugin surface of its own.
    install_gateway_outbound_queue_patch()
    return []
