#!/usr/bin/env bash
set -Eeuo pipefail

# Host-side installer. Run as your normal sudo-capable Fedora user, never as root.
AGENT_USER="${AGENT_USER:-agentbox}"
AGENT_GROUP="${AGENT_GROUP:-agentprojects}"
BASE_DIR="${BASE_DIR:-/agents/shared}"
SANDBOX_DIR="${SANDBOX_DIR:-$BASE_DIR/agent-sandbox}"
PROJECT_ROOT="${PROJECT_ROOT:-$BASE_DIR/agent-projects}"
IMAGE="${IMAGE:-localhost/agent-dev}"
FEDORA_VERSION="${FEDORA_VERSION:-44}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ADMIN_USER="${SUDO_USER:-${USER:-}}"

die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

note() {
    printf '\n==> %s\n' "$*"
}

[[ "$EUID" -ne 0 ]] || die "Run this as your normal sudo-capable user, not as root."
[[ -n "$ADMIN_USER" ]] || die "Could not determine the invoking host user."
id "$ADMIN_USER" >/dev/null 2>&1 || die "Host user does not exist: $ADMIN_USER"
[[ -f /etc/fedora-release ]] || die "This installer currently targets Fedora Linux hosts."
command -v sudo >/dev/null 2>&1 || die "sudo is required."
command -v dnf >/dev/null 2>&1 || die "dnf is required."
command -v loginctl >/dev/null 2>&1 || die "loginctl is required."
[[ -f "$SCRIPT_DIR/Containerfile" && -f "$SCRIPT_DIR/scripts/agent-run.sh" && -f "$SCRIPT_DIR/scripts/prepare-project.sh" ]] \
    || die "Run install.sh from the repository root; required files are missing."

sudo -v

note "Checking host security prerequisites"
command -v getenforce >/dev/null 2>&1 || die "getenforce is missing; install Fedora SELinux tools."
command -v chcon >/dev/null 2>&1 || die "chcon is missing."
SELINUX_MODE="$(getenforce)"
[[ "$SELINUX_MODE" == "Enforcing" ]] || die "SELinux must already be Enforcing. This installer will not change SELinux mode (current: $SELINUX_MODE)."

note "Installing Fedora packages"
sudo dnf install -y podman crun git shadow-utils acl

note "Creating the dedicated group and account"
if ! getent group "$AGENT_GROUP" >/dev/null; then
    sudo groupadd "$AGENT_GROUP"
fi

if ! id "$AGENT_USER" >/dev/null 2>&1; then
    sudo useradd --create-home --shell /bin/bash "$AGENT_USER"
fi

# The agent account is intentionally password-locked and must not have sudo-group membership.
sudo passwd -l "$AGENT_USER" >/dev/null
if id -nG "$AGENT_USER" | tr ' ' '\n' | grep -Eq '^(wheel|sudo)$'; then
    die "$AGENT_USER is in a privileged wheel/sudo group. Remove that membership manually, then rerun."
fi

sudo usermod -aG "$AGENT_GROUP" "$AGENT_USER"
sudo usermod -aG "$AGENT_GROUP" "$ADMIN_USER"

note "Enabling a persistent systemd user manager for $AGENT_USER"
sudo loginctl enable-linger "$AGENT_USER"
LINGER="$(sudo loginctl show-user "$AGENT_USER" -p Linger --value)"
[[ "$LINGER" == "yes" ]] || die "Could not enable systemd lingering for $AGENT_USER."

# Rootless Podman needs subordinate UID/GID ranges. Preserve any existing ranges.
ensure_subid_range() {
    local file="$1"
    local option="$2"
    local user="$3"

    if awk -F: -v u="$user" '$1 == u && $3 >= 65536 { found=1 } END { exit !found }' "$file"; then
        return
    fi

    # Use the range documented by Podman, but refuse to overlap another account.
    if awk -F: -v start=10000 -v end=75535 -v u="$user" '
        $1 != u {
            lo=$2
            hi=$2+$3-1
            if (!(end < lo || start > hi)) collision=1
        }
        END { exit collision ? 0 : 1 }
    ' "$file"; then
        die "The proposed subordinate-ID range 10000-75535 overlaps an entry in $file. Allocate a free 65536-ID range for $user, then rerun."
    fi

    sudo usermod "$option" 10000-75535 "$user"
}

ensure_subid_range /etc/subuid --add-subuids "$AGENT_USER"
ensure_subid_range /etc/subgid --add-subgids "$AGENT_USER"

note "Creating the shared host directories"
sudo install -d -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 2775 "$SANDBOX_DIR"
sudo install -d -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 2775 "$SANDBOX_DIR/scripts"
sudo install -d -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 2770 "$PROJECT_ROOT"

# Group inheritance and default ACLs let new projects inherit agentprojects access.
sudo chown "$ADMIN_USER:$AGENT_GROUP" "$PROJECT_ROOT"
sudo chmod 2770 "$PROJECT_ROOT"
sudo setfacl -m "g:$AGENT_GROUP:rwx,m:rwx" "$PROJECT_ROOT"
sudo setfacl -d -m "g:$AGENT_GROUP:rwx,m:rwx" "$PROJECT_ROOT"

note "Installing the sandbox files"
sudo install -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 0644 "$SCRIPT_DIR/Containerfile" "$SANDBOX_DIR/Containerfile"
sudo install -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 0644 "$SCRIPT_DIR/README.md" "$SANDBOX_DIR/README.md"
sudo install -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 0755 "$SCRIPT_DIR/install.sh" "$SANDBOX_DIR/install.sh"
sudo install -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 0755 "$SCRIPT_DIR/scripts/agent-run.sh" "$SANDBOX_DIR/scripts/agent-run.sh"
sudo install -o "$ADMIN_USER" -g "$AGENT_GROUP" -m 0755 "$SCRIPT_DIR/scripts/prepare-project.sh" "$SANDBOX_DIR/scripts/prepare-project.sh"
sudo chmod 2775 "$SANDBOX_DIR" "$SANDBOX_DIR/scripts"

note "Verifying rootless Podman as $AGENT_USER"
ROOTLESS="$(sudo -iu "$AGENT_USER" podman info --format '{{.Host.Security.Rootless}}')"
[[ "$ROOTLESS" == "true" ]] || die "Podman did not report rootless=true for $AGENT_USER."

RUNTIME="$(sudo -iu "$AGENT_USER" podman info --format '{{.Host.OCIRuntime.Name}}')"
[[ "$RUNTIME" == "crun" ]] || die "Expected crun for --group-add=keep-groups; Podman reports: $RUNTIME"

note "Building the agent image as $AGENT_USER (rootless)"
sudo -iu "$AGENT_USER" podman build --pull \
    --build-arg "FEDORA_VERSION=$FEDORA_VERSION" \
    -t "$IMAGE" \
    "$SANDBOX_DIR"

cat <<EOF

Installation complete.

Host account:       $ADMIN_USER
Agent account:      $AGENT_USER (password locked; no sudo)
Shared group:       $AGENT_GROUP
Sandbox files:      $SANDBOX_DIR
Project directory:  $PROJECT_ROOT
Rootless image:     $IMAGE
SELinux:            Enforcing (left unchanged)
Systemd lingering:  $LINGER
OCI runtime:        $RUNTIME

IMPORTANT:
1. Log out and back in so your host account receives the new $AGENT_GROUP membership.
2. Clone or move a project beneath:
     $PROJECT_ROOT
3. Prepare each project from your normal host account:
     $SANDBOX_DIR/scripts/prepare-project.sh $PROJECT_ROOT/PROJECT
4. Start the agent account:
     sudo -iu $AGENT_USER
5. Launch the project:
     $SANDBOX_DIR/scripts/agent-run.sh $PROJECT_ROOT/PROJECT
6. Inside the container, run:
     agy

The installer enables lingering for $AGENT_USER so its systemd user manager is
available to rootless Podman without requiring an interactive login for that account.

The installer does not configure Antigravity's agent mode, authenticate your account,
or mount your host home directory.
EOF
