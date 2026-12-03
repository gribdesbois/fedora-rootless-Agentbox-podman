# Rootless Antigravity Agentbox (Fedora + Podman)

A repeatable, rootless Podman environment for running Google's Antigravity CLI (`agy`) against explicitly shared project directories.

The design assumes the coding agent is untrusted. Podman and host SELinux provide the outer isolation boundary; the agent is not responsible for enforcing its own security.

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

### Host identities

- Your normal host account remains the administrator and project owner.
- `agentbox` is a dedicated password-locked, unprivileged account used to run rootless Podman.
- `agentprojects` is the shared group used for project access.
- `agentbox` is not meant to have `wheel`/`sudo` membership.

### Container identities

- The image runs as `agent` (UID/GID 10001), not container root.
- The container gets one project mounted read/write at `/workspace`.
- Each project gets its own persistent named volume mounted at `/home/agent`.
- The host user's home directory is not mounted.
- The container image and its root filesystem are separate from the host project directory.

## Prerequisites

### Host

- Fedora Linux (the installer checks for `/etc/fedora-release`).
- SELinux installed and already in Enforcing mode. The installer refuses to change SELinux mode or generate local allow policies.
- A normal host account with working sudo access.
- A working systemd/logind environment (`loginctl`), used to enable lingering for the agent account.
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

## Accounts and privileges

The installer must be run by your normal sudo-capable account, not by root. It creates or reuses `agentbox`, locks its password, checks that it is not in `wheel`/`sudo`, and adds it to `agentprojects`.

The installer also adds your current host account to `agentprojects`. Log out and back in after installation so your normal login session receives the new supplementary group.

The installer enables systemd lingering for `agentbox` with `loginctl enable-linger`. This keeps the account's systemd user manager available when the installer invokes rootless Podman through `sudo -iu agentbox`; you do not need to log in interactively as `agentbox` first.

## Install

Clone this repository somewhere convenient, then run:

```bash
cd agentbox-podman-kit
chmod +x install.sh
./install.sh
```

The installer:

1. Checks Fedora and SELinux enforcing mode.
2. Installs the host packages.
3. Creates `agentbox` and `agentprojects`.
4. Adds your host account to `agentprojects`.
5. Enables and verifies systemd lingering for `agentbox`.
6. Configures subordinate IDs for rootless Podman if needed.
7. Creates `/agents/shared/agent-sandbox` and `/agents/shared/agent-projects`.
8. Sets setgid and default ACLs on the project root so new projects inherit the shared group access.
9. Installs the launcher and project-preparation scripts.
10. Verifies rootless Podman and `crun` as `agentbox`.
11. Builds `localhost/agent-dev` as `agentbox`, not as root.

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

Review this before running it on a project with intentionally restricted group permissions. It deliberately makes the project group-writable, including its `.git` directory.

The helper uses `chcon`, matching the working host-side preparation approach. `chcon` is not a persistent file-context rule: a later `restorecon` or full filesystem relabel can reset the label. If that happens, run the preparation helper again.

The launcher refuses to start a project unless its root has SELinux type `container_file_t`.

## Launch

After logging out and back in on the host so the new supplementary group is active:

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

- Antigravity CLI installation
- Antigravity execution modes
- Antigravity agent settings
- Podman installation
- Podman rootless mode
- Podman volume options and SELinux labels
- Podman keep-groups

## Security model and known limits

### What this setup does

- Runs Podman rootless under the dedicated `agentbox` host account.
- Uses a user namespace (`keep-id`) and the `crun` runtime.
- Runs the container process as UID/GID 10001, not as container root.
- Does not use `--privileged`, host PID, host networking, host devices, or the host user's home directory.
- Mounts only the selected project as a read/write host bind mount.
- Gives each project a separate persistent agent home volume.
- Leaves SELinux enforcing and uses `container_file_t` on the explicitly shared project tree.
- Applies memory and CPU limits (3g and 4 CPUs by default).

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

The workflow policy is that you operate Git and approve terminal commands. However, the current project mount is read/write in its entirety. In `accept-edits` mode, Antigravity can automatically edit workspace files, and `.git` is inside that workspace.

Therefore, this version does not technically prevent the agent from modifying `.git` metadata through file edits. `request-review` governs tool/command execution; it does not turn `.git` into a read-only directory.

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
loginctl show-user agentbox -p Linger
```

## Uninstall / cleanup

There is no automatic destructive uninstaller. Review before deleting anything.

- Remove the image as `agentbox`: `sudo -iu agentbox podman image rm localhost/agent-dev`
- Remove a project's persistent Antigravity home volume as `agentbox`: list volumes first, then remove only the intended `agent-home-...` volume.
- Remove host project data yourself; the installer does not delete projects.
- Removing the account, subordinate ID ranges, group, ACLs, or SELinux labels is an explicit manual administration task.

The installer is intended to be safe to rerun, but it does not overwrite existing project contents or delete existing Podman volumes.
