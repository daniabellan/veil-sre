# Development setup

One-time setup of the development machine: Windows + WSL2 with an RTX 4090.
The home server is the deployment target from Phase 5 and is not covered here.

## 1. Dedicated WSL distro (PowerShell)
```powershell
wsl --update
wsl --install Ubuntu-24.04 --name veil
```
If your WSL version does not accept `--name`, import the official Ubuntu WSL image with `wsl --import veil <dir> <image>`.

Inside the distro, create `/etc/wsl.conf`:
```ini
[boot]
systemd=true

[interop]
enabled=false
appendWindowsPath=false

[user]
default=<your_user>
```
Then `wsl --terminate veil` and open it again. Windows programs can no longer be launched from the distro: that is intended.
In Docker Desktop → Settings → Resources → WSL integration, keep `veil` **disabled**.

## 2. Tools inside `veil`
- Docker Engine (official Ubuntu guide) + NVIDIA Container Toolkit. Check `nvidia-smi` and a CUDA container with `--gpus all`.
- kubectl, helm, kind.
- uv, then `uv python install 3.12`. Project tools (ruff, mypy, pytest, pre-commit) come from `uv.lock` via `make setup`.
- Infisical CLI (see section 4).
- gh (GitHub CLI).
- Claude Code (official installer).

## 3. GitHub
1. Create the repo from the web UI with your normal session: public, Apache-2.0, Python `.gitignore`.
2. Create a fine-grained token restricted to this repo only:
   - Contents, Pull requests, Issues: read and write.
   - Workflows: read and write while CI is being set up, then read-only.
   - Expiration: 90 days.
3. Authenticate inside the distro:
   ```bash
   gh auth login --with-token < token.txt && rm token.txt
   gh auth setup-git
   git config --global user.name "<name>"
   git config --global user.email "<id>+<user>@users.noreply.github.com"
   ```
4. Clone into `~/code/veil-sre`, copy this starter kit into the repo root, commit and push to `main`.
5. Protect `main` with a ruleset: pull request required, force pushes blocked. Add required status checks once CI exists.
6. Create the Phase 1 issues: `bash scripts/create_f1_issues.sh`.

## 4. Infisical (secrets)
Development secrets (model provider keys, etc.) live in Infisical (US cloud), environment `local`.
The repo is linked to the project through `.infisical.yaml`, which only holds the project ID and the
default environment. Login sessions stay in `~/.infisical` and the OS keyring, never in the repo.

1. Install the Infisical CLI inside `veil` (official Linux guide).
2. Log in to the US instance (opens the browser):
   ```bash
   infisical login --domain=https://app.infisical.com/api
   infisical profile current   # should show the project from .infisical.yaml and environment `local`
   ```
   If you also have a profile on another instance (e.g. EU), make the US one the default with
   `infisical profile use <name>`, or bind it to this directory with `infisical profile bind`.
3. Inject secrets as environment variables instead of writing them to disk:
   ```bash
   infisical run -- make eval
   ```
   Do not export secrets to `.env` files or print them.
4. `make setup` installs the pre-commit hooks. The `infisical-scan` hook scans staged changes and blocks the commit if it
   finds a secret (output is redacted). Scanning is local and needs no login.

## 5. Orca
1. Install Orca on Windows and try opening the repo inside the `veil` distro directly.
2. If it cannot, connect over SSH to the distro:
   - Install `openssh-server` inside `veil`.
   - In `sshd_config`: `ListenAddress 127.0.0.1`, `Port 2223`, `PasswordAuthentication no`.
   - Create a new ED25519 key only for this and add it to `~/.ssh/authorized_keys` in the distro.
   - Add the host in Orca: `<user>@localhost`, port 2223.
3. Agent: Claude Code. Max 2 worktrees in parallel.

## 6. Check before trusting
- `.claude/settings.json`: verify the syntax for absolute paths (`//mnt/c/**`) and command prefixes (`Bash(...:*)`) against the Claude Code permissions documentation.
- vLLM for the T1 model: always run with `--gpu-memory-utilization 0.4` and the same max context as the 10 GB production GPU, so results transfer.
