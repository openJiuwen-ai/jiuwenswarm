"""Recovery error contracts shared with desktop permission resumption.

The toc-stable runtime owns sandbox lifecycle elsewhere. These exception types
only distinguish a policy apply that is still pending from other execution
failures; they do not retry an operation whose side effects are unknown.
"""


class SandboxRecoveryBlockedError(RuntimeError):
    """Policy, maintenance or cleanup prevents safe execution in either mode."""


class SandboxPolicyApplyPendingError(SandboxRecoveryBlockedError):
    """This operation cannot run until the pending policy has been applied."""
