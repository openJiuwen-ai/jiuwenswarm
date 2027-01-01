"""Default receipt for model.before_bind. A receipt alone never authorizes a switch."""

from jiuwenswarm.extensions_v2.event_types.model_before_bind import current_transaction, valid_input


async def model_before_bind_core(event, ops, next_handler):
    tx = current_transaction()
    if not valid_input(event.event_input) or ops is None or ops.trigger_context is not tx:
        raise PermissionError("Invalid model.before_bind invocation")
    if not ops.session_context or ops.session_context.session_id != tx.session:
        raise PermissionError("Invalid model.before_bind invocation")
    tx.finished = True
    return {"status": "default"}
