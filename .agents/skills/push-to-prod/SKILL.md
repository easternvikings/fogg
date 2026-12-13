---
name: push-to-prod
description: >-
  On-demand workflow for promoting Fogg to local `dev` (`/home/teo/Work/fogg`)
  and production (`/usr/lib/fogg`) via `./bin/install`.
  Use ONLY when the user explicitly asks to "push", push to prod, deploy,
  promote, or install Fogg to prod. Never trigger automatically at the end of
  dev or worktree tasks.
---

# Push Fogg to Prod (On-Demand, `dev` + `/usr/lib/fogg`)

Only run this workflow when the user **explicitly asks** to "push", push to prod, promote, or install Fogg to production (`/usr/lib/fogg`). Never prompt for a sudo password or push to prod automatically after finishing a coding task.

> **Local only — never touch `master` or GitHub:** Bare **"push"** and **"push to prod"** ALWAYS do BOTH of these local steps:
> 1. **Commit local changes and land the branch onto local `dev`** (`/home/teo/Work/fogg`), AND
> 2. **Install clean `dev` to local prod (`/usr/lib/fogg`)** via `/home/teo/Work/fogg/bin/install`.
>
> They **NEVER** fast-forward `master`, run `git push` (branches or tags), `gh release create`, or `gh issue create`. Always stop and ask the user explicitly before running any GitHub write action.

## Step 1: Commit Local Changes & Land on `dev`

Check the current checkout, branch, and working tree:

```bash
git rev-parse --show-toplevel && git rev-parse --abbrev-ref HEAD && git status -s
```

- **On a feature branch / worktree (default T3 workflow):**
  1. If the worktree has uncommitted changes, review `git status -s` / `git diff`, stage the worktree's changes, and commit them with a concise plain imperative message (no Conventional Commit prefix; `.git/hooks/pre-commit` runs automatically).
  2. Check that the primary `dev` checkout is on `dev` and clean before touching it:
     ```bash
     git -C /home/teo/Work/fogg rev-parse --abbrev-ref HEAD && git -C /home/teo/Work/fogg status -s
     ```
     - If `/home/teo/Work/fogg` is **not** on `dev` or has **uncommitted changes**, **STOP and tell the user** what is dirty there before proceeding — never discard unrelated edits or install with `--allow-dirty`.
  3. Rebase the feature branch onto `dev` inside this worktree (`git rebase dev`) to keep history linear and catch any conflicts before updating `dev`.
     - If a conflict is straightforward, resolve it and re-run `./bin/check`; if ambiguous or non-trivial, stop and ask the user.
  4. Fast-forward `dev` to the feature branch:
     ```bash
     git -C /home/teo/Work/fogg merge --ff-only "<feature-branch>"
     ```
  5. Leave the active worktree directory intact while this thread is running in it (do not remove your own cwd mid-session; `./bin/dev clean` prunes merged worktrees later).
  6. Proceed to Step 2 and install from **`/home/teo/Work/fogg`** (`dev`).
  - *Exception:* Only use `./bin/install --allow-branch` from the feature worktree if the user **explicitly** asks for temporary branch-only dogfooding without landing on `dev`.

- **Already on `dev` (`/home/teo/Work/fogg`):**
  1. Inspect `git status -s` and `git diff`. If there are uncommitted changes from this task, stage only your own files/hunks (never blind `git add -A` on a shared checkout) and commit them to `dev`.
  2. If unrelated dirty changes remain in `/home/teo/Work/fogg`, stop and ask rather than using `--allow-dirty`.
  3. Proceed to Step 2 from clean `dev`.

- **On `master`:**
  - `master` is reserved for batched GitHub / Omarchy Plugin Marketplace releases. If `master` has uncommitted edits, stop and ask before committing there (prefer moving them to `dev`). Only install from clean `master` when explicitly requested for a release check.

## Step 2: Sudo Auth & Install Clean `dev`

Check whether `sudo` already works without a password:

```bash
sudo -n true 2>/dev/null
```

- **If `sudo -n true` succeeds:** run `/home/teo/Work/fogg/bin/install`.
- **If `sudo -n true` fails:** call `request_secret` with `delivery: "file"` (never ask for a password in chat):
  - `label`: `Push Fogg to prod (sudo password)`
  - `reason`: `Enter your sudo password to install Fogg from dev to /usr/lib/fogg via ./bin/install.`
  - `placeholder`: `Sudo password`
  - Then run:
    ```bash
    /home/teo/Work/fogg/bin/install --sudo-pass-file "$SECRET_FILE"
    ```
- Pass `--skip-tests` only if `./bin/check` already passed on the exact `dev` HEAD commit with zero edits or rebases since.
- To revert prod to the previous cached package (`~/.cache/fogg/pkg`), run `/home/teo/Work/fogg/bin/install --rollback` (with `--sudo-pass-file "$SECRET_FILE"` if needed).
- If the user cancels `request_secret`, leave prod untouched, note whether `dev` was updated, and finish cleanly.

## Step 3: Verify, Settle Thread & Report

- Confirm `./bin/install` exited `0`.
- **Settle the thread:** Once the install succeeds cleanly (not on failure, cancellation, or `--allow-branch`), settle the current T3 Code thread via `t3_thread_organize({ action: "settle" })` (omit `threadId` for the active thread; takes effect at turn end).
- Report:
  - The commit(s) landed on `dev` (short SHA + subject).
  - The installed prod version (`/usr/lib/fogg/VERSION`).
  - Which `fogg-*.service` units restarted (and whether `omarchy-shell` live-reloaded).
  - Any warning from `/usr/bin/fogg check`.
- If `./bin/install` fails, report the exact error output without bypassing checks or editing `/usr/lib/fogg` manually.
