---
name: push-to-prod
description: >-
  On-demand workflow for promoting Fogg to production (`/usr/lib/fogg`) via `./bin/install`.
  Use ONLY when the user explicitly asks to "push", push to prod, deploy, promote, or install Fogg to prod.
  Never trigger automatically at the end of dev or worktree tasks.
---

# Push Fogg to Prod (On-Demand, `master`-First)

Only run this workflow when the user **explicitly asks** to "push", push to prod, promote, or install Fogg to production (`/usr/lib/fogg`). Never prompt for a sudo password or push to prod automatically after finishing a coding task.

> **Local only — never touch GitHub:** Bare **"push"** and **"push to prod"** BOTH mean **commit local changes first** (so prod gets a clean version without `.dirty`), then install to local `/usr/lib/fogg` via `./bin/install` ONLY. They **NEVER** authorize `git push` (branches or tags), `gh release create`, or `gh issue create`. Always stop and ask the user explicitly before running any GitHub write action.

## Step 1: Verify Branch & Commit Local Changes (`master`/`dev`-first)

Check the current checkout, branch, and working tree:

```bash
git rev-parse --show-toplevel && git rev-parse --abbrev-ref HEAD && git status -s
```

- **On `master` or `dev` with uncommitted changes**: stage and commit the local changes first with a concise message (never `git push`), then proceed cleanly to Step 2 without `--allow-dirty`.
- **On clean `master` or `dev`**: proceed to Step 2.
- **On a feature branch / worktree**: `./bin/install` refuses by default unless `--allow-branch` is passed, because installing an unmerged worktree overwrites other changes in `/usr/lib/fogg`.
  - Ask the user concisely whether to:
    1. Merge into clean `dev` / `master` from `/home/teo/Work/fogg` and install (recommended), or
    2. Commit and install this feature branch anyway (`--allow-branch`) for temporary dogfooding (recoverable anytime via `./bin/install --rollback`).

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
  - Pass `--skip-tests` only if `./bin/check` already passed in this turn with zero edits since.
  - To revert prod to the previous cached package (`~/.cache/fogg/pkg`), run `./bin/install --rollback` (with `--sudo-pass-file "$SECRET_FILE"` if needed).
  - If the user cancels `request_secret`, leave prod untouched and finish cleanly.

## Step 3: Verify & Report

- Confirm `./bin/install` exited `0`.
- Report the installed version (`/usr/lib/fogg/VERSION`), which `fogg-*.service` units (or `omarchy-shell`) restarted, and any warning from `/usr/bin/fogg check`.
- If `./bin/install` fails, report the exact error output without bypassing checks or editing `/usr/lib/fogg` manually.
