#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="${PROJECT_ROOT:-/agents/shared/agent-projects}"
AGENT_GROUP="${AGENT_GROUP:-agentprojects}"
AGENT_USER="${AGENT_USER:-agentbox}"

die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

[[ "$EUID" -ne 0 ]] || die "Run this as your normal host user, not as root."
[[ $# -eq 1 ]] || die "Usage: $0 /agents/shared/agent-projects/PROJECT"
command -v realpath >/dev/null 2>&1 || die "realpath is required."
command -v sudo >/dev/null 2>&1 || die "sudo is required."

PROJECT="$(realpath -e -- "$1")"
[[ -d "$PROJECT" ]] || die "Not a directory: $PROJECT"
case "$PROJECT/" in
    "$PROJECT_ROOT/"*) ;;
    *) die "Project must be inside $PROJECT_ROOT (resolved path: $PROJECT)" ;;
esac
[[ "$PROJECT" != "$PROJECT_ROOT" ]] || die "The project root itself is not a project."

id -nG | tr ' ' '\n' | grep -Fxq "$AGENT_GROUP" \
    || die "Your current login session is not a member of $AGENT_GROUP. Log out and back in first."

sudo -v

printf 'Preparing project: %s\n' "$PROJECT"
printf 'This recursively sets group ownership to %s, grants group rwX, sets setgid on directories,\n' "$AGENT_GROUP"
printf 'and applies the shared SELinux type container_file_t. It does not change file owners.\n'

sudo chgrp -R -- "$AGENT_GROUP" "$PROJECT"
sudo chmod -R g+rwX -- "$PROJECT"
sudo find "$PROJECT" -type d -exec chmod g+s {} +
sudo chcon -R -t container_file_t -- "$PROJECT"

sudo -u "$AGENT_USER" test -r "$PROJECT" \
    || die "$AGENT_USER cannot read the project root."
sudo -u "$AGENT_USER" test -w "$PROJECT" \
    || die "$AGENT_USER cannot write the project root."
sudo -u "$AGENT_USER" test -x "$PROJECT" \
    || die "$AGENT_USER cannot traverse the project root."

CONTEXT="$(ls -Zd -- "$PROJECT")"
printf '\nProject prepared.\nSELinux context: %s\n' "$CONTEXT"
printf '\nYou can now launch it as %s:\n  /agents/shared/agent-sandbox/scripts/agent-run.sh %q\n' "$AGENT_USER" "$PROJECT"

cat <<'EOF'

Note: chcon changes the current SELinux label but does not create a persistent
file-context rule. If the project is relabeled by restorecon or a full filesystem
relabel, run this preparation script again.
EOF
