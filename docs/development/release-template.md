# Release template

Follow this template when cutting a release so titles and descriptions stay consistent with past releases (derived from the `v2.1.x` release notes). It covers three artifacts: the **version-bump commit/PR**, the **GitHub Release title**, and the **GitHub Release body**.

## Release flow (recap)

`make bump [PART=patch|minor|major|beta]` on `main` → move the CHANGELOG entries → commit → push → create the GitHub release with the tag. See [AGENT.md](../../AGENT.md#release-process). `make bump` updates `manifest.json` (source of truth) and `pyproject.toml`, then refreshes `uv.lock` (which records the project version; CI fails on a stale lockfile); moving the `[Unreleased]` CHANGELOG entries under a new dated `## [X.Y.Z] - YYYY-MM-DD` section is a **manual** step (leave `## [Unreleased]` in place, empty).

Create the release with:

```bash
gh release create vX.Y.Z --target main --title "vX.Y.Z" [--prerelease] --notes-file <body.md>
```

### Pre-releases (beta)

Pre-releases use a `-beta.N` tag and are published with `--prerelease`, so they stay off "Latest" and default HACS users are not offered them. `make bump PART=beta` appends `-beta.N` to the current `M.m.p`, so to start a new minor as a beta, chain `make bump PART=minor` then `make bump PART=beta` (e.g. `2.1.6` → `2.2.0` → `2.2.0-beta.1`). In the CHANGELOG, the dated section carries the full version incl. the suffix (`## [2.2.0-beta.1] - YYYY-MM-DD`). Testers enable it via HACS → the integration → ⋮ → Redownload → enable "Show beta versions".

## Bump commit / PR title

Use a `release:` prefix with the bare version:

```
release: X.Y.Z
```

## GitHub Release title

The release **name/tag** is `vX.Y.Z`. The release **body** opens with a themed H1 summarizing the release in a few words:

```
# Hitachi Yutaki vX.Y.Z: <short theme>
```

Examples: `: Gateway recovery logging`, `: Reliable commands and typed registers`.

## GitHub Release body

Short and non-redundant: each change is said once, at the level of detail the reader needs. Scale the sections to the release (a patch may only need Bug Fixes + Installation; a minor/major adds Highlights and New Features). Keep the emoji section headers used in past releases.

```markdown
# Hitachi Yutaki vX.Y.Z: <short theme>

[![Downloads for this release](https://img.shields.io/github/downloads/alepee/hass-hitachi_yutaki/vX.Y.Z/total.svg)](https://github.com/alepee/hass-hitachi_yutaki/releases/vX.Y.Z)

## 🎯 Highlights   <!-- minor/major only; replaces an intro paragraph -->

- **<Feature>**: one-line value statement
- **<Feature>**: one-line value statement

## ✨ New Features

### <Feature title> ([#NNN](https://github.com/alepee/hass-hitachi_yutaki/issues/NNN))

<One or two sentences: what the user can now see or do.>

## 🐛 Bug Fixes

- <What the user now observes, one line> ([#NNN](https://github.com/alepee/hass-hitachi_yutaki/issues/NNN))

Smaller fixes and internal changes are listed in the [CHANGELOG](https://github.com/alepee/hass-hitachi_yutaki/blob/main/CHANGELOG.md).

## ⚠️ Upgrade note   <!-- only when the release needs a manual user action -->

<Exact steps (menu path, entity names). State what to KEEP vs remove. End with "New installations are unaffected." when true.>

## 🔧 Under the Hood   <!-- optional: only an internal change users should know about -->

<One or two sentences, with links.>

## 📦 Installation

Update via HACS and restart Home Assistant. No migration needed.   <!-- or: "Follow the upgrade note above." -->

Found a bug? [Open an issue](https://github.com/alepee/hass-hitachi_yutaki/issues/new/choose).

---

**Full Changelog:** [vPREV...vX.Y.Z](https://github.com/alepee/hass-hitachi_yutaki/compare/vPREV...vX.Y.Z)
```

For a pre-release, Installation reads: "In HACS, open the integration, ⋮ → Redownload, enable "Show beta versions" and pick vX.Y.Z, then restart Home Assistant."

## Notes

- Write from the **user's** perspective: the effect they observe, not the mechanism. The `CHANGELOG.md` entries are the raw material; the release body selects and reframes them.
- Say each change once. Highlights summarize, sections give the detail; do not add an intro paragraph that repeats the Highlights.
- One line per bug fix, no sub-sections. Leave changes users will not notice (internal fixes, CI, refactors) to the CHANGELOG.
- The migration status appears once, in Installation. Add `## ⚠️ Upgrade note` **only** when the release requires a manual user action, right after Bug Fixes.
- Do not restate what to include in a bug report: the issue form already asks for it.
- For a pre-release, publish with `--prerelease` and leave the previous stable tagged as "Latest" (see [Pre-releases (beta)](#pre-releases-beta)).
- Always end with the `Full Changelog` compare link against the previous tag.
