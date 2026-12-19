# Security and trust boundaries

Use synthetic fixtures and test destinations. Never commit credentials, private
keys, real customer records, or production endpoints. Use configured credential
helpers and redact credential values from output. Requests to change external
contracts, approved snapshots, or destructive operations require owner review.

The Codex permission profile denies credential paths and disables network access
by default. The inherited tool guard screens for secrets, destructive Git and
database actions, foreign writes, and invalid branch or publication operations.
The managed sandbox is the process boundary. Shell policy is defense in depth
and requires project-hook trust. Hook configuration paths and Git metadata must
retain managed protection.

Run hooks and publication entry points from the reviewed canonical copy after
bootstrap. A per-worktree receipt binds publication to a clean committed SHA.
The canonical publisher verifies GitHub's branch and PR metadata. CI uses
read-only repository permissions, avoids persisted checkout credentials, and
runs fork contributions under the pull request event.
