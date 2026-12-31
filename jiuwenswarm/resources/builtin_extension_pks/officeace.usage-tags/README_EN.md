# OfficeAce Usage Tags

Writes `x-officeace-client` and `x-officeace-message-meta` at model HTTP egress for OfficeAce usage attribution and reconciliation.

Events:

- `chat.request`: records turn scene, client, session, invocation id and message;
- `model.before_http`: adds attribution headers to each model HTTP request.

Failure, uninstall or missing material never blocks the model request.
