---
name: push-to-prod
description: >-
  REQUIRED at the end of any task that modifies code, config, UI, or packaging in the Fogg repository.
  Asks the user with a simple Yes/No choice whether to promote the changes to production (`/usr/lib/fogg`)
  via `./bin/install`, and when confirmed runs the promotion and automatically settles the thread on success.
---

# Push Fogg to Prod

Whenever you finish a task that changed files in the Fogg repository, offer to promote the changes to production (`/usr/lib/fogg`) with a direct Yes/No choice.

## When to Trigger

- **Trigger** right after finishing and verifying any task that edits runtime code (`fogg`, `providers.py`, `fogg_core/`, `ui/`, `voice/`, `overlay/`, `BarWidget.qml`, `Service.qml`), `config.toml`, `manifest.json`, `pipewire/`, `assets/`, or `pkgbuild/`.
- **Skip** when:
  - The task was purely read-only (questions, benchmarks, research, code review) with no repo changes to ship.
  - The user already explicitly said not to push to prod for this task.
  - The user already asked you to run `./bin/install` directly (just run it without re-asking).
  - You are running as a delegated subagent or child agent (only the top-level agent asks the user).

## Step 1: Ask Yes or No

Before concluding your final reply, call the interactive question tool (`ask_question` / `AskUserQuestion`) with a single Yes/No question (if no interactive question tool is available in your harness, ask concisely in plain text):

- **Question:** `Push these Fogg changes to prod (/usr/lib/fogg)?`
- **Options:**
  1. `Yes — push to prod (./bin/install) & settle thread`
  2. `No — keep in dev only`

Do **not** run `./bin/install`, modify `~/.config/fogg/`, or touch live `fogg-*.service` units before the user chooses **Yes**.

## Step 2: Handle the Answer

### If the user chooses **No**

- Leave production untouched and finish cleanly, noting that changes remain in the dev checkout.

### If the user chooses **Yes**

1. **Check sudo access** without prompting in the shell:
   ```bash
   sudo -n true 2>/dev/null
   ```
2. **If `sudo -n true` fails**, call `request_secret` with `delivery: "file"` (never ask for a password in chat):
   - `label`: `Sudo password`
   - `reason`: `Install the built Fogg Arch package to /usr/lib/fogg via ./bin/install`
   - Then run:
     ```bash
     ./bin/install --sudo-pass-file "$SECRET_FILE"
     ```
     (Pass `--skip-tests` only if the full `python3 -m unittest discover -s tests` suite already passed in this turn with zero edits since.)
3. **If `sudo -n true` succeeds**, run `./bin/install` directly (optionally with `--skip-tests` under the same condition above).
4. **Verify, settle, & report**:
   - Confirm `./bin/install` exited `0`.
   - When `./bin/install` succeeds and the `t3_thread_organize` tool is available, call `t3_thread_organize(action="settle")` (omitting `threadId` so it settles the current thread at turn end). Never settle the thread if `./bin/install` failed or if the user chose **No**.
   - Report the installed version (`/usr/lib/fogg/VERSION`), whether user config synced (`/usr/bin/fogg config sync` runs inside `./bin/install`), which `fogg-*.service` units restarted, any warning from `/usr/bin/fogg check`, and that the thread is being settled.
   - If `./bin/install` fails, report the exact error output without bypassing checks or editing `/usr/lib/fogg` manually.
