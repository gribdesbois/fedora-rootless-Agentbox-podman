from pathlib import Path
import zipfile, textwrap, os, subprocess, json

root = Path("/mnt/data/agentbox-podman-kit")
(root / "scripts").mkdir(parents=True, exist_ok=True)

files = {
"Containerfile": r'''ARG FEDORA_VERSION=44
FROM docker.io/library/fedora:${FEDORA_VERSION}

ENV container=podman

RUN dnf -y install \
      ca-certificates \
      curl \
      findutils \
      gcc \
      gcc-c++ \
      git \
      jq \
      make \
      nodejs \
      npm \
      openssl \
      procps-ng \
      python3 \
      python3-pip \
      shadow-utils \
      wget \
    && dnf clean all \
    && rm -rf /var/cache/dnf

RUN groupadd --gid 10001 agent \
    && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash agent

ENV HOME=/home/agent \
    PATH=/home/agent/.local/bin:${PATH} \
    npm_config_cache=/home/agent/.npm

USER agent
WORKDIR /workspace

# Google's documented Linux CLI installation method.
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash

CMD ["/bin/bash"]
''',

"install.sh": r'''#!/usr/bin/env bash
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
[[ -f "$SCRIPT_DIR/Containerfile" && -f "$SCRIPT_DIR/scripts/agent-run.sh" && -f "$SCRIPT_DIR/scripts/prepare-project.sh" ]] \
    || die "Run install.sh from the repository root; required files are missing."

sudo -v

note "Checking host security prerequisites"
command -v getenforce >/dev/null 2>&1 || die "getenforce is missing; install Fedora SELinux tools."
command -v chcon >/dev/null 2>&1 || die "chcon is missing."
SELINUX_MODE="$(getenforce)"
[[ "$SELINUX_MODE" == "Enforcing" ]] || die "SELinux must already be Enforcing. This installer will not change SELinux mode (current: $SELINUX_MODE)."

note "Installing Fedora packages"
sudo dnf install -y podman crun acl git shadow-utils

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

The installer does not configure Antigravity's agent mode, authenticate your account,
or mount your host home directory.
EOF
''',

"scripts/prepare-project.sh": r'''#!/usr/bin/env bash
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
''',

"scripts/agent-run.sh": r'''#!/usr/bin/env bash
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
''',

"README.md": r'''# Rootless Antigravity Agentbox (Fedora + Podman)

A repeatable, rootless Podman environment for running Google's Antigravity CLI (`agy`) against explicitly shared project directories.

The design assumes the coding agent is **untrusted**. Podman and host SELinux provide the outer isolation boundary; the agent is not responsible for enforcing its own security.

This repository currently targets Fedora Linux hosts with SELinux enforcing. It was assembled around a Fedora Asahi Remix / Fedora 45 aarch64 host and a Fedora 44 container image. It is not a generic cross-distribution installer.

## What it creates

```text
/agents/shared/
├── agent-sandbox/
│   ├── Containerfile
│   ├── README.md
│   └── scripts/
│       ├── agent-run.sh
│       └── prepare-project.sh
└── agent-projects/
    └── YOUR-PROJECT/
```

Host identities:

- Your normal host account remains the administrator and project owner.
- `agentbox` is a dedicated password-locked, unprivileged account used to run rootless Podman.
- `agentprojects` is the shared group used for project access.
- `agentbox` is not meant to have `wheel`/sudo membership.

Container identities:

- The image runs as `agent` (UID/GID 10001), not container root.
- The container gets one project mounted read/write at `/workspace`.
- Each project gets its own persistent named volume mounted at `/home/agent`.
- The host user's home directory is not mounted.
- The container image and its root filesystem are separate from the host project directory.

## Prerequisites

### Host

- Fedora Linux (the installer checks for `/etc/fedora-release`).
- SELinux installed and already in **Enforcing** mode. The installer refuses to change SELinux mode or generate local allow policies.
- A normal host account with working `sudo` access.
- Internet access for DNF, the Fedora base image, and Google's Antigravity installer.
- A local filesystem that supports SELinux extended attributes and rootless Podman storage.
- aarch64 or x86_64 hardware supported by Fedora and the selected container image.

The installer installs these Fedora packages:

- `podman`
- `crun`
- `acl`
- `git`
- `shadow-utils`

`crun` is required because the launcher uses Podman's `--group-add=keep-groups`. Podman's documentation specifies that `keep-groups` currently requires the `crun` OCI runtime.

Rootless Podman also requires subordinate UID/GID ranges in `/etc/subuid` and `/etc/subgid`. The installer preserves existing ranges and adds the Podman-documented `10000-75535` range only if the account has no range of at least 65536 IDs and that range does not overlap another account.

### Accounts and privileges

The installer must be run by your normal sudo-capable account, **not by root**. It creates or reuses `agentbox`, locks its password, checks that it is not in `wheel`/`sudo`, and adds it to `agentprojects`.

The installer also adds your current host account to `agentprojects`. Log out and back in after installation so your normal login session receives the new supplementary group.

## Install

Clone this repository somewhere convenient, then:

```bash
cd agentbox-podman-kit
chmod +x install.sh
./install.sh
```

The installer:

1. Checks Fedora and SELinux enforcing mode.
2. Installs the host packages.
3. Creates `agentbox` and `agentprojects`.
4. Configures subordinate IDs for rootless Podman if needed.
5. Creates `/agents/shared/agent-sandbox` and `/agents/shared/agent-projects`.
6. Sets setgid and default ACLs on the project root so new projects inherit the shared group access.
7. Installs the launcher and project-preparation scripts.
8. Verifies rootless Podman and `crun` as `agentbox`.
9. Builds `localhost/agent-dev` **as agentbox**, not as root.

The container base defaults to Fedora 44. Override it at install time if you deliberately want another Fedora image tag:

```bash
FEDORA_VERSION=44 ./install.sh
```

The image build installs Antigravity using Google's documented Linux installer:

```bash
curl -fsSL https://antigravity.google/cli/install.sh | bash
```

This follows Google's documented installation method, but it downloads the current installer at build time. The CLI version is therefore not pinned, and rebuilding later may install a newer version. Review the upstream installer and release notes if you need a pinned/reproducible supply chain.

## Prepare a project

Clone or move a project underneath `/agents/shared/agent-projects`:

```bash
git clone YOUR-REPOSITORY-URL /agents/shared/agent-projects/my-project
```

Run the preparation helper as your normal host account:

```bash
/agents/shared/agent-sandbox/scripts/prepare-project.sh \
  /agents/shared/agent-projects/my-project
```

This helper recursively:

- Changes the project's group to `agentprojects` (does not change file owners).
- Grants group read/write permissions and preserves executable bits (`g+rwX`).
- Sets the setgid bit on project directories.
- Applies SELinux type `container_file_t`.

**Review this before running it on a project with intentionally restricted group permissions.** It deliberately makes the project group-writable, including its `.git` directory.

The helper uses `chcon`, matching the working host-side preparation approach. `chcon` is not a persistent file-context rule: a later `restorecon` or full filesystem relabel can reset the label. If that happens, run the preparation helper again.

The launcher refuses to start a project unless its root has SELinux type `container_file_t`.

## Launch

After logging out and back in on the host:

```bash
sudo -iu agentbox
```

Then, from the `agentbox` shell:

```bash
/agents/shared/agent-sandbox/scripts/agent-run.sh \
  /agents/shared/agent-projects/my-project
```

Inside the container:

```bash
agy
```

Authenticate Antigravity inside the container. Its CLI state and credentials are stored in the per-project named volume, not in the host user's home directory. The same project reuses the same volume; different projects get different volumes.

To leave the container, exit the shell or CLI. The container is removed (`--rm`); its named home volume remains.

## Antigravity settings

The intended interactive settings for this setup are:

| Setting | Value |
|---|---|
| Agent Mode | `accept-edits` |
| Sandbox Mode | `off` |
| Tool Permission | `request-review` |
| Non-Workspace Access | `off` |

`accept-edits` automatically approves workspace file edits and creations while continuing to follow `toolPermission` for terminal commands. `auto` is different: on supported Linux versions it uses the terminal sandbox by default. Do not select `auto` for this arrangement.

Set these inside the running CLI using `/config`. The installer deliberately does not write Antigravity settings or authenticate an account.

Official references:

- [Antigravity CLI installation](https://antigravity.google/docs/cli/tutorial/)
- [Antigravity execution modes](https://antigravity.google/docs/cli/modes)
- [Antigravity agent settings](https://antigravity.google/docs/agent-settings)
- [Podman installation](https://podman.io/docs/installation)
- [Podman rootless mode](https://docs.podman.io/en/latest/markdown/podman.1.html)
- [Podman volume options and SELinux labels](https://docs.podman.io/en/latest/markdown/podman-run.1.html)
- [Podman `keep-groups`](https://docs.podman.io/en/latest/markdown/podman-create.1.html)

## Security model and known limits

### What this setup does

- Runs Podman rootless under the dedicated `agentbox` host account.
- Uses a user namespace (`keep-id`) and the `crun` runtime.
- Runs the container process as UID/GID 10001, not as container root.
- Does not use `--privileged`, host PID, host networking, host devices, or the host user's home directory.
- Mounts only the selected project as a read/write host bind mount.
- Gives each project a separate persistent agent home volume.
- Leaves SELinux enforcing and uses `container_file_t` on the explicitly shared project tree.
- Applies memory and CPU limits (`3g` and `4 CPUs` by default).

### What it does not guarantee

This is a useful containment boundary, not a VM and not a proof against every container escape.

- Containers still share the host kernel. A kernel vulnerability or container-runtime escape remains a possible route to the host.
- The project bind mount is writable. The agent can delete or overwrite project files.
- The agent can read any secrets placed inside the project, including `.env` files. Do not put credentials in the workspace unless you intend to expose them to the agent.
- The container has network access using Podman's normal rootless networking. This repository does not implement outbound network filtering.
- The container uses Podman's default capability and seccomp configuration; this repository does not add a custom capability profile.
- The Antigravity CLI authentication state is available to processes running as `agent` inside that project's container home volume.
- `container_file_t` is a shared container file type, not a per-container private MCS label. The DAC permissions and the dedicated host account remain important.

### Git is not technically read-only

The workflow policy is that **you operate Git** and approve terminal commands. However, the current project mount is read/write in its entirety. In `accept-edits` mode, Antigravity can automatically edit workspace files, and `.git` is inside that workspace.

Therefore, this version does **not** technically prevent the agent from modifying `.git` metadata through file edits. `request-review` governs tool/command execution; it does not turn `.git` into a read-only directory.

If you want that enforced by the filesystem, the launcher needs an additional read-only `.git` mount (with separate handling for worktrees, submodules, and `.git` files). This kit intentionally preserves the current mount design rather than silently changing it.

## Resource settings

Defaults are set for the 8 GB M1 host:

- Memory: `3g`
- CPU quota: `4`

Override them when launching:

```bash
MEMORY_LIMIT=2g CPU_LIMIT=3 \
  /agents/shared/agent-sandbox/scripts/agent-run.sh \
  /agents/shared/agent-projects/my-project
```

## Rebuild the image

After changing the `Containerfile`, rebuild as `agentbox`:

```bash
sudo -iu agentbox podman build --pull -t localhost/agent-dev \
  /agents/shared/agent-sandbox
```

Do not use `sudo podman`; that would build into root's separate Podman storage.

## Useful checks

As `agentbox`:

```bash
podman info --format '{{.Host.Security.Rootless}}'
podman info --format '{{.Host.OCIRuntime.Name}}'
podman image list
podman volume list
```

On the host:

```bash
getenforce
ls -Zd /agents/shared/agent-projects/my-project
id agentbox
grep '^agentbox:' /etc/subuid /etc/subgid
```

## Uninstall / cleanup

There is no automatic destructive uninstaller. Review before deleting anything.

- Remove the image as `agentbox`: `sudo -iu agentbox podman image rm localhost/agent-dev`
- Remove a project's persistent Antigravity home volume as `agentbox`: list volumes first, then remove only the intended `agent-home-...` volume.
- Remove host project data yourself; the installer does not delete projects.
- Removing the account, subordinate ID ranges, group, ACLs, or SELinux labels is an explicit manual administration task.

The installer is intended to be safe to rerun, but it does not overwrite existing project contents or delete existing Podman volumes.
''',

".gitignore": r'''*.log
.DS_Store
'''
}

for rel, content in files.items():
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if rel.endswith(".sh"):
        path.chmod(0o755)

# Create a zip archive suitable for committing/unpacking as a repository.
zip_path = Path("/mnt/data/agentbox-podman-kit.zip")
with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
    for path in sorted(root.rglob("*")):
        if path.is_file():
            zf.write(path, Path(root.name) / path.relative_to(root))

# Validate shell syntax before presenting the files.
checks = []
for rel in ("install.sh", "scripts/prepare-project.sh", "scripts/agent-run.sh"):
    result = subprocess.run(["bash", "-n", str(root / rel)], capture_output=True, text=True)
    checks.append((rel, result.returncode, result.stderr.strip()))

print(f"Created repository: {root}")
print(f"Created archive: {zip_path}")
print("Shell syntax checks:")
for rel, code, err in checks:
    print(f"  {rel}: {'PASS' if code == 0 else 'FAIL'}")
    if err:
        print(err)
print(f"Files: {', '.join(files.keys())}")
