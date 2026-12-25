# Recovering legacy session paths

Session identifiers that require filesystem sanitization now receive a hash suffix. Old directories and skill retrieval profiles are retained. Stop the service and back up the data root before recovery, using the same tenant environment as the affected session.

```sh
python -m jiuwenswarm.common.session_path_recovery --session-id 'a/b'
```

The command copies an identity-stamped, checksum-verified skill profile into its current path. A workspace has no ownership stamp. After verifying its contents belong exclusively to this session, explicitly supply its owner:

```sh
python -m jiuwenswarm.common.session_path_recovery --session-id 'a/b' --workspace-owner 'a/b'
```

Known collisions with active or archived sessions are rejected. Shared directories require manual attribution of individual artifacts; do not assign the whole directory to either session. Existing targets are never overwritten. An incomplete copy is discarded; originals remain intact, so a failed operation can be retried. After a successful workspace copy, a repeated request refuses the existing target. Inspect that target instead of deleting it. To roll back, stop the service and move the recovered target aside; the original legacy data remains available. This command does not restore chat execution or migrate potentially shared runtime YAML.
