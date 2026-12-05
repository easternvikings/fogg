---
name: push-to-prod
description: >-
  REQUIRED at the end of any task that modifies code, config, UI, or packaging in the Fogg repository.
  Prompts the user in a single step for their sudo password via `request_secret` to promote the changes
  to production (`/usr/lib/fogg`) via `./bin/install` and automatically settle the thread on success;
  canceling or declining keeps changes in dev only.
---

# Push Fogg to Prod

Whenever you finish a task that changed files in the Fogg repository, offer to promote the changes to production (`/usr/lib/fogg`) in **one step** by asking directly for the sudo password (no separate Yes/No prompt first).

## When to Trigger

- **Trigger** right after finishing and verifying any task that edits runtime code (`fogg`, `providers.py`, `fogg_core/`, `ui/`, `voice/`, `overlay/`, `BarWidget.qml`, `Service.qml`), `config.toml`, `manifest.json`, `pipewire/`, `assets/`, or `pkgbuild/`.
- **Skip** when:
  - The task was purely read-only (questions, benchmarks, research, code review) or only edited non-packaged repo docs/agent config (such as `AGENTS.md` or `.agents/`).
  - The user already explicitly said not to push to prod for this task.
  - The user already asked you to run `./bin/install` directly (just run it without re-asking — still use `request_secret` if `sudo -n true` fails).
  - You are running as a delegated subagent or child agent (only the top-level agent prompts the user).

## Step 1: Single-Step Prompt

First check whether `sudo` requires a password without prompting in the shell:

```bash
sudo -n true 2>/dev/null
```

Do **not** run `./bin/install`, modify `~/.config/fogg/`, or touch live `fogg-*.service` units before the user confirms.

### Default path (`sudo -n true` fails and `request_secret` is available)

Do **not** call `ask_question` first. Call `request_secret` directly with `delivery: "file"` (never ask for a password in chat) so the password card serves as both confirmation and sudo auth:

- `delivery`: `"file"`
- `label`: `Push Fogg to prod (sudo password)`
- `reason`: `Enter your sudo password to install these changes to /usr/lib/fogg via ./bin/install and settle this thread. Cancel to keep changes in dev only.`
- `placeholder`: `Sudo password (cancel to keep in dev)`

### Fallback path (`sudo -n true` already succeeds, or `request_secret` is unavailable)

Never push to prod silently without user confirmation. Call `ask_question` / `AskUserQuestion` (or ask concisely in plain text if unavailable) with a single Yes/No question:

- **Question:** `Push these Fogg changes to prod (/usr/lib/fogg)?`
- **Options:**
  1. `Yes — push to prod (./bin/install) & settle thread`
  2. `No — keep in dev only`

## Step 2: Handle the Response

### If the user cancels/declines the password prompt (or chooses **No**)

- Leave production untouched, do **not** settle the thread, and finish cleanly, noting that changes remain in the dev checkout.

### If the user provides the password (or chooses **Yes** with passwordless sudo)

1. **Run `./bin/install`**:
   - With a password file from `request_secret`:
     ```bash
     ./bin/install --sudo-pass-file "$SECRET_FILE"
     ```
   - With passwordless/cached sudo (`sudo -n true` succeeded):
     ```bash
     ./bin/install
     ```
   - Pass `--skip-tests` only if the full `python3 -m unittest discover -s tests` suite already passed in this turn with zero edits since.
2. **Verify, settle, & report**:
   - Confirm `./bin/install` exited `0`.
   - When `./bin/install` succeeds and the `t3_thread_organize` tool is available, call `t3_thread_organize(action="settle")` (omitting `threadId` so it settles the current thread at turn end). Never settle the thread if `./bin/install` failed or if the user canceled/declined.
   - Report the installed version (`/usr/lib/fogg/VERSION`), whether user config synced (`/usr/bin/fogg config sync` runs inside `./bin/install`), which `fogg-*.service` units restarted, any warning from `/usr/bin/fogg check`, and that the thread is being settled.
   - If `./bin/install` fails, report the exact error output without bypassing checks or editing `/usr/lib/fogg` manually.
