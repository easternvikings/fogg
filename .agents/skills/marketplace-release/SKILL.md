---
name: marketplace-release
description: >-
  Best practices and release workflow for updating Fogg (`easternvikings.fogg`) on the
  Omarchy Plugin Marketplace (`plugins.omarchy.org`). Use whenever updating `preview.png`,
  `manifest.json`, `README.md`, preparing a release to push to `origin/master`, or
  re-verifying Fogg after pushing commits to GitHub.
---

# Fogg Marketplace Release & Update Workflow

Fogg is listed on `plugins.omarchy.org` via [`omacom/omarchy-plugin-marketplace`](https://github.com/omacom/omarchy-plugin-marketplace) as plugin ID `easternvikings.fogg` (`https://github.com/easternvikings/fogg`, branch `master`).

## 1. What Maps to `plugins.omarchy.org`

| Asset / Field | Source | Reflected on Marketplace? |
|---|---|---|
| Preview screenshot | Root `preview.png` (priority: `preview.png`, `.webp`, `.jpg`, `.jpeg`, `.avif`; <= 50 MB, <= 40 MP; auto-converted to 720px card & 1600px detail WebP) | **Yes** — regenerated when `master` HEAD changes |
| Name, description, version, author, license, kinds | Root `manifest.json` (`description` <= 500 chars; keep `id` permanently `easternvikings.fogg`) | **Yes** — updated when `master` HEAD changes |
| README | Root `README.md` | **No** — marketplace only checks that a root README *exists* and links to GitHub via **View source**. README edits appear immediately on GitHub, not on the marketplace page. |
| Stars & latest release tag | GitHub repo metadata / Releases & tags | **Yes** — refreshed automatically |
| Category (`System`) & tags (`ai`, `launcher`, `system`) | Marketplace `registry.json` | Only changed via PR to `omacom/omarchy-plugin-marketplace` (free-form issues are ignored by automation) |

## 2. The Golden Rule: Batch Commits Before Pushing `master`

- The marketplace verifies an **exact 40-character commit SHA** on `master`.
- A daily cron (`refresh-catalog.yml`, **04:17 UTC**) checks `origin/master` HEAD. If HEAD moved — even for a `preview.png` or `README.md` tweak — the new preview/manifest will appear, **but Fogg flips from `Verified` to `Unverified` on browse cards (`Update unverified` on the detail page)** until the new commit is re-verified.
- **Best practice:**
  1. Work locally or on a feature branch while iterating on code, `preview.png`, `manifest.json`, and `README.md`.
  2. Batch everything you want in the release before pushing to `origin/master`.
  3. **One version per release (verify first, tag last):** The marketplace verifies an exact 40-char commit SHA — it does **not** require a version bump or git tag between review rounds. Keep the same target `version` in `manifest.json` / `pkgbuild/PKGBUILD` across any CI or maintainer-review fixes, wait for green GitHub Actions CI before submitting `[Verify]`, and create the `v<ver>` tag + GitHub Release **only after** the commit is labeled `approved-and-verified`.
  4. **Do not push unrelated commits to `origin/master` while a verification issue is open** — changing HEAD invalidates the pending verification SHA.
  5. **HARD RULE:** NEVER run `git push` (branches or tags, including `FOGG_ALLOW_MASTER_PUSH=1`), `gh release create`, or `gh issue create` without asking the user first and receiving explicit confirmation for those exact GitHub actions. Phrases like *"push"* or *"push to prod"* mean local `dev` + `/usr/lib/fogg` (`./bin/install`) ONLY — stop after `./bin/release` and ask before touching GitHub.

## 3. Pre-Push Checklist

Before pushing `master` for a marketplace update:

1. **Preview image (if changed):**
   - Save as root `preview.png` (keep clean aspect ratio, <= 50 MB / 40 MP; remove old duplicate `preview.*` files of higher priority if switching format).
2. **Manifest (`manifest.json`):**
   - `schemaVersion` is `1`, `id` is unchanged (`easternvikings.fogg`), `description` is <= 500 chars and accurately reflects what you want shown on the marketplace card/page.
   - Bump `version` **once** per user-facing release (matching `pkgbuild/PKGBUILD`). Do **not** bump again or tag/create a GitHub Release until GitHub Actions CI and marketplace verification (`approved-and-verified`) have both passed on the final commit.
   - Every `entryPoints` file exists as a safe relative path (no symlinks).
3. **Update hook (`releases.json`):**
   - For any user-facing release, add a punchy 1-sentence hook explaining *why* users should update (<= 140 chars recommended, 180 max) — e.g. `./bin/release --hook "Unlock your PC with your voice." --preview` (preview pops the exact Omarchy desktop notification locally).
   - For minor maintenance/internal releases that shouldn't interrupt users with a push notification, pass `./bin/release --quiet-release` (sets `"notify": false` in `releases.json`).
   - Commit `releases.json` with the release before tagging `v<version>` — installed users fetch `releases.json` from that exact tag when notified.
4. **Repo root docs:**
   - `README.md` and `LICENSE` exist in the repo root; `README.md` includes accurate install, uninstall, and dependency notes.
5. **Validate locally & run release preflight:**
   ```bash
   ./bin/release
   ```
   (`./bin/release` runs `./bin/check`, verifies `manifest.json`, `releases.json`, `preview.png`, `README.md`, and `LICENSE`, summarizes commits since `origin/master`, and prints exact push/tag/verification commands without modifying remotes.)

## 4. Push & Submit Verification Update

**STOP before this section:** present the exact target SHA and planned GitHub commands (`git push`, tag push, `gh release create`, `gh issue create`) and wait for explicit user confirmation — never infer GitHub push permission from a *"push to prod"* or multi-step prompt.

Only after the user explicitly confirms pushing to GitHub:

1. Push `master` (**without** tagging yet; use `FOGG_ALLOW_MASTER_PUSH=1` if `./bin/dev hooks` is installed), wait for GitHub Actions CI to pass on `HEAD`, and capture the exact 40-character HEAD SHA:
   ```bash
   FOGG_ALLOW_MASTER_PUSH=1 git push origin master
   SHA="$(git rev-parse origin/master)"
   echo "$SHA"
   ```
   *(If CI fails, push the fix to `master` keeping the **same** `manifest.json`/`PKGBUILD` version — never bump or tag for a CI flake.)*
2. Confirm with the user before opening the marketplace verification issue (either via the [web form](https://github.com/omacom/omarchy-plugin-marketplace/issues/new?template=verify-plugin.yml) or `gh issue create`).
3. If using `gh issue create`, preserve the **exact title prefix (`[Verify]:`) and all six headings in exact order** so marketplace automation routes it to `validate-plugin-update.yml`:

```bash
SHA="$(git rev-parse origin/master)"
gh issue create \
  --repo omacom/omarchy-plugin-marketplace \
  --title "[Verify]: easternvikings.fogg" \
  --body "$(cat <<EOF
### Verification action

Verify and publish a newer upstream commit

### Plugin ID

easternvikings.fogg

### Repository URL

https://github.com/easternvikings/fogg

### Target commit

${SHA}

### Verification acknowledgment

- [x] I understand that only the exact target commit can become a verified marketplace snapshot and that verification is not a security audit.

### Standard installation acknowledgment

- [x] I confirm that this listed root plugin supports the standard Omarchy installation path and does not require manual setup.
EOF
)"
```
4. **What happens next:**
   - The marketplace bot validates compatibility and runs the static security baseline against `${SHA}` (check the issue comments for any findings).
   - Because Fogg declares `package-manager`, `service-management`, `installer`, and `privilege` capabilities, updates always require a quick maintainer `approved-and-verified` sign-off rather than auto-verifying.
   - **If a maintainer flags findings:** fix them, push to `master` keeping the **same** `manifest.json`/`PKGBUILD` version, wait for green CI, close the superseded issue, and open a fresh `[Verify]` for the new SHA — still without tagging.
   - Once approved, `plugins.omarchy.org` rebuilds **immediately** (no wait for 04:17 UTC) with the new `preview.png` / `manifest.json` and restores the **Verified** badge.
5. **Tag & GitHub Release last (only after `approved-and-verified`):**
   ```bash
   VER="$(jq -r .version manifest.json)"
   SHA="$(git rev-parse origin/master)"
   git tag -a "v${VER}" "${SHA}" -m "Fogg v${VER}"
   git push origin "v${VER}"
   gh release create "v${VER}" --title "Fogg v${VER}" --notes "..."
   ```
   This guarantees `fogg updates` (`git ls-remote --tags`) and the GitHub Releases page only ever expose verified releases.
