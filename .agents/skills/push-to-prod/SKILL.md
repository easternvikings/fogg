---
name: push-to-prod
description: >-
  On-demand workflow for promoting Fogg to production (`/usr/lib/fogg`) via `./bin/install`.
  Use ONLY when the user explicitly asks to push, deploy, promote, or install Fogg to prod.
  Never trigger automatically at the end of dev or worktree tasks.
---

# Push Fogg to Prod (On-Demand, `master`-First)

Only run this workflow when the user **explicitly asks** to push, promote, or install Fogg to production (`/usr/lib/fogg`). Never prompt for a sudo password or push to prod automatically after finishing a coding task.

## Step 1: Verify Branch (`master`-only by default)

Check the current checkout and branch:

```bash
git rev-parse --show-toplevel && git rev-parse --abbrev-ref HEAD
```

- **On `master`** (typically `/home/teo/Work/fogg`): proceed to Step 2.
- **On a non-`master` branch / feature worktree**: do **not** silently install it, because installing an unmerged worktree overwrites any other unmerged changes in `/usr/lib/fogg`.
  - Ask the user concisely whether to:
    1. Promote `master` from `/home/teo/Work/fogg` instead (recommended — merge this branch first if they want its changes included), or
    2. Install this feature branch to prod anyway for temporary testing.

## Step 2: Sudo Auth & Install

Check whether `sudo` already works without a password:

```bash
sudo -n true 2>/dev/null
```

- **If `sudo -n true` succeeds:** run `./bin/install` (from the chosen checkout).
- **If `sudo -n true` fails:** call `request_secret` with `delivery: "file"` (never ask for a password in chat):
  - `label`: `Push Fogg to prod (sudo password)`
  - `reason`: `Enter your sudo password to install Fogg to /usr/lib/fogg via ./bin/install.`
  - `placeholder`: `Sudo password`
  - Then run:
    ```bash
    ./bin/install --sudo-pass-file "$SECRET_FILE"
    ```
  - Pass `--skip-tests` only if `python3 -m unittest discover -s tests` already passed in this turn with zero edits since.
  - If the user cancels `request_secret`, leave prod untouched and finish cleanly.

## Step 3: Verify & Report

- Confirm `./bin/install` exited `0`.
- Report the installed version (`/usr/lib/fogg/VERSION`), which `fogg-*.service` units (or `omarchy-shell`) restarted, and any warning from `/usr/bin/fogg check`.
- If `./bin/install` fails, report the exact error output without bypassing checks or editing `/usr/lib/fogg` manually.
