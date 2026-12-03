#!/usr/bin/env bash
set -Eeuo pipefail

IMAGE="${IMAGE:-localhost/agent-dev}"
PROJECT_ROOT="${PROJECT_ROOT:-/agents/shared/agent-projects}"
AGENT_GROUP="${AGENT_GROUP:-agentprojects}"
MEMORY_LIMIT="${MEMORY_LIMIT:-3g}"
CPU_LIMIT="${CPU_LIMIT:-4}"

die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

[[ "$(id -un)" == "agentbox" ]] || die "Run this launcher as agentbox (for example: sudo -iu agentbox)."
command -v podman >/dev/null 2>&1 || die "podman is not installed."
command -v realpath >/dev/null 2>&1 || die "realpath is required."

if [[ $# -gt 0 ]]; then
    PROJECT_INPUT="$1"
    shift
else
    PROJECT_INPUT="$PWD"
fi

PROJECT="$(realpath -e -- "$PROJECT_INPUT")"
[[ -d "$PROJECT" ]] || die "Not a directory: $PROJECT"

case "$PROJECT/" in
    "$PROJECT_ROOT/"*) ;;
    *) die "Project must be inside $PROJECT_ROOT (resolved path: $PROJECT)" ;;
esac
[[ "$PROJECT" != "$PROJECT_ROOT" ]] || die "The project root itself cannot be launched."

id -nG | tr ' ' '\n' | grep -Fxq "$AGENT_GROUP" \
    || die "$USER is not a member of $AGENT_GROUP. Log out of agentbox and back in."

[[ -r "$PROJECT" && -w "$PROJECT" && -x "$PROJECT" ]] \
    || die "Project is not readable, writable and traversable by agentbox. Run prepare-project.sh as the host user."

CONTEXT="$(ls -Zd -- "$PROJECT" 2>/dev/null || true)"
[[ "$CONTEXT" == *":container_file_t:"* ]] \
    || die "Project does not have SELinux type container_file_t. Run prepare-project.sh as the host user."

ROOTLESS="$(podman info --format '{{.Host.Security.Rootless}}')"
[[ "$ROOTLESS" == "true" ]] || die "Podman is not running rootless. Refusing to start."

RUNTIME="$(podman info --format '{{.Host.OCIRuntime.Name}}')"
[[ "$RUNTIME" == "crun" ]] || die "This launcher requires crun for --group-add=keep-groups (found: $RUNTIME)."

podman image exists "$IMAGE" || die "Image $IMAGE is missing. Rerun the host installer to build it."

PROJECT_ID="$(printf '%s' "$PROJECT" | sha256sum | cut -c1-12)"
HOME_VOLUME="agent-home-$PROJECT_ID"
CONTAINER_NAME="agent-$PROJECT_ID"

printf 'Starting isolated agent environment:\n'
printf 'Project: %s\n' "$PROJECT"
printf 'Home:    %s\n' "$HOME_VOLUME"
printf 'Image:   %s\n\n' "$IMAGE"

# :U applies only to the dedicated named home volume. The host project bind mount
# deliberately has no :U, :z or :Z option.
exec podman run --rm -it \
    --name "$CONTAINER_NAME" \
    --memory="$MEMORY_LIMIT" \
    --cpus="$CPU_LIMIT" \
    --userns=keep-id:uid=10001,gid=10001 \
    --group-add=keep-groups \
    -v "$PROJECT:/workspace:rw" \
    -v "$HOME_VOLUME:/home/agent:rw,U" \
    -w /workspace \
    "$IMAGE" "$@"
