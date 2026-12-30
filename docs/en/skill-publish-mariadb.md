# Enterprise Skill publishing on MariaDB

Enterprise AgentServer supports only ordinary Skills and stores publishing state exclusively in the existing Gateway MariaDB database. Personal deployments continue to use SQLite. Archive previous publishing data before cutover. Enterprise publishing never creates, probes or reads the old SQLite files or `scope.key`. It does not import historical records.

- Set `AGENTIC_HUB_AUTH_MODE=keycloak` (the legacy name `TEAM_SKILLS_HUB_AUTH_MODE` is still accepted). A missing or unsupported mode returns `AUTH_MODE_UNSUPPORTED`.
- AgentServer rejects unsupported types, including agent templates and groups, with `INVALID_KIND`. Draft and operation IDs require the `skill-db-` prefix. Legacy IDs return `not_found`. Run the package check again to create a new draft.
- Connection, schema and query failures return `PUBLISH_UNAVAILABLE` without falling back to SQLite. Restore database access and check the existing operation before retrying.

## Upgrade

1. Pause submissions and resolve outstanding uploads. Confirm the Gateway database name, InnoDB, utf8mb4, and the SQL mode used by the deployment.
2. AgentServer creates missing tables from Python definitions before accepting traffic. Creation requires CREATE and INDEX. Existing tables are verified without DDL. An unavailable schema disables this publishing flow with `PUBLISH_UNAVAILABLE`.
3. For a restricted account, give the DBA the [SQL runbook](../zh/skill-publish-mariadb.md). Run section 2 in the existing Gateway database, create missing tables with section 3, then verify columns, constraints and indexes with section 4. Section 5 applies only to missing indexes after checking for duplicates. Resolve conflicting definitions manually. Restart with metadata access and SELECT, INSERT, UPDATE and DELETE on all three tables.
4. Verify prepare, commit and status on three replicas. Confirm that a repeated request returns the same operation and a different tenant cannot see it. An unknown upload holds its target and package until the Hub outcome is reconciled. Never resend it automatically. If rolling back, pause submissions, keep the new tables and packages, and reconcile outcomes before restoring the old image and configuration.

## Shared volume

Under each tenant's agent directory, session attachments belong to `sessions/<session>/uploads/`. Prepare builds a fresh package from `workspace/skills/<name>/`. Commit reads the confirmed `workspace/uploads/publishing/<draft_id>/artifact.zip` even after the session is removed. The directory uses the 32-character database ID without the RPC prefix. The database stores the relative path, size, SHA-256, ownership and task status.

Both same-UID and different-UID replicas with a trusted common GID are supported. The default private draft and ZIP modes are 0700 and 0600. All replicas need access to the same tenant workspace, traversable parents and readable installed Skills. Bulk deletion of the uploads root and deletion inside publishing are blocked. Other attachments remain individually deletable.

For shared mode, the GID must be a primary or supplementary group of each process. Use a group-owned publishing root with mode 2770 or 0770. If the root is missing, its closest existing parent (uploads or the workspace) must have that group and mode 0770, 2770 or 2775. Plain 0775 does not opt in. Review any existing 0700 root with its owner before switching to group access.

The owner can add SGID to a 0770 root. Other members leave it intact and explicitly set the group on their own new objects. Newly shared directories use 2770. Staging stays 0700 until the completed ZIP is ready. The ZIP uses 0640. Group members delete it using write and search permission on its directory. The server checks the resulting GID and mode. Do not grant world access or group write access to the ZIP.

Run the [volume probe](../../tests/integration/agentserver/skill_publish_gid_probe.py) with three different real users on an isolated shared directory. Pass the numeric group ID and use A's output for the draft, SHA-256 and producer UID.

```bash
python -m tests.integration.agentserver.skill_publish_gid_probe prepare "$BASE" "$GID"
python -m tests.integration.agentserver.skill_publish_gid_probe verify "$BASE" "$GID" "$DRAFT" "$SHA256" "$UID_A"
python -m tests.integration.agentserver.skill_publish_gid_probe clean "$BASE" "$GID" "$DRAFT" "$SHA256" "$UID_A"
```

Require the file owner to match A's UID, B to report `digest_ok=true` and `writable=false`, and C to report `removed=true`. A volume that maps all users to one owner cannot prove group-only read access. This probe covers the commit-time integrity check and file removal. Test the Hub upload, moderation and expiry selection separately.

## Verification

Use only a disposable MariaDB on loopback. Set `SKILL_TEST_MARIADB_PORT` and `SKILL_TEST_MARIADB_PASSWORD` for its root account. Tests create and drop temporary databases and a restricted account. From the repository root run `python -m pytest tests/integration/agentserver/test_skill_publish_mariadb.py`. The tests use a simulated Hub. Verify live authentication, volume permissions and moderation in the target environment.
