# Security and trust boundaries

Use synthetic fixtures and test destinations. Never commit credentials, private
keys, real customer records, or production endpoints. Use configured credential
helpers and redact credential values from output. Requests to change external
contracts, approved snapshots, or destructive operations require owner review.

Standard workspace-write disables default network access. Keep managed policy
and the root read-only protections for .git, .codex and .agents in place.
Use on-request approval for network operations and protected metadata writes.
The guard screens for credentials, destructive Git and database actions,
foreign writes, and invalid branch or publication operations.

The former depth-16 profile denied filesystem access under .aws and to
.env, .env.local, .env.production, .env.staging, .env.development, .env.test,
secrets.json, *.secrets.json, *.pfx, *.p12, *.key, *.pem, id_rsa and id_ed25519.
The hook checks explicit reader paths and patch targets for these names.
This owner-approved change removes those repository-level filesystem denies.
Indirect reads, directory searches, wildcard expansion and subprocesses can
escape hook inspection. Keep credentials outside all checkouts and test mounts.
Use managed denies wherever process-level exclusion is required. Do not
approve commands that expose credentials or weaken managed restrictions.
The managed sandbox is the process boundary. Shell policy is defense in depth
and requires project-hook trust. Hook configuration paths and Git metadata must
retain managed protection.

Run hooks and publication entry points from the reviewed canonical copy after
bootstrap. A per-worktree receipt binds publication to a clean committed SHA.
The canonical publisher verifies GitHub's branch and PR metadata. CI uses
read-only repository permissions and avoids persisted checkout credentials.
During the [temporary suspension](development.md#build-and-verification),
fork contributions receive no automatic pull request runs.
