# Security

See also [SIGNOFF-NOTES.md](../SIGNOFF-NOTES.md), the owner checklist for the
items below.

## Authentication: a GitHub App

CI authenticates as a GitHub App owned by `Simaptic-Labs`.

- Each job mints its own short-lived installation token with
  `actions/create-github-app-token` (pinned to v2.2.2 by commit SHA), limited to
  the repositories and permissions that job needs (for example
  `contents: read` on `simaptic-pack-ci` and Simaptic for `validate`).
- The App's private key is the one long-lived secret. The secrets are `CI_APP_ID`
  and `CI_APP_PRIVATE_KEY`, set per repository: on the Free plan, organization
  secrets reach public repositories only, and not every repository here is public.
- `GITHUB_TOKEN` is used across repositories only to check out public ones.
- The App is installed on every repository CI touches — Simaptic core
  (`simaptic-ce`), `simaptic-pack-ci`, the pack repositories,
  `simaptic-default`, `simaptic-module-bundle` and the registry —
  and each job mints a token scoped to only the repositories and permissions it
  needs.

## The `v1` tag is a trust boundary

Packs and the registry run this repository's code with the App key. They call it by
the `v1` tag, or by a full commit SHA. Moving `v1` changes that code for every caller
on the tag at once, with no PR in their repositories. So:

- A ruleset on this repository lets only admins create, move or delete `v*` tags.
  The App is not an admin and cannot.
- `main` takes changes only through a PR with one approval, which an admin can
  bypass. Move `v1` only to a commit on `main`.
- Rulesets are not available for private repositories on the Free plan, so making
  this repository private would remove both.

The `uses:` line itself is a file that a same-repo PR in the calling repository can
edit, to point at code it controls. Recommended there, per repository. Not all of it
is in place yet: the registry requires reviews and refuses force-pushes, but has no
required status checks or `CODEOWNERS`, and the packs and `simaptic-default` have
neither of the first two.

- Branch protection on the default branch (`main` and `1.x` for the registry): required
  reviews and status checks, no force-push.
- A `CODEOWNERS` file naming owners for `/.github/workflows/`, requiring their
  review of any change to the workflows.
- Fork-PR secret withholding: GitHub does not pass secrets to workflows from
  forked pull requests.

## Pack code and credentials

The `bof-build`, `csharp-build`, `validate`, `generate` and `package` jobs handle
pack-supplied code. `bof-build` has no token. In the others the minted token can
only read. It is a step output, used command-scoped for the `simaptic-pack-ci` and
Simaptic clones. It is never written to `$GITHUB_ENV` or a persisted git remote,
and the `scrub-credentials` action removes any git auth configuration from the
checkouts and global git config before pack code runs. Checkouts use
`persist-credentials: false`.

Two release jobs hold a write token, each for one repository, and run no pack code:

- `upload`: `contents: write` on the pack repository. It takes the archive from
  `package` and releases it only if its hash is the one recorded when it was built.
- `publish`: `contents: write` and `pull-requests: write` on the registry.

Known limit: every job that mints a token receives the App's private key to do so,
including the four that also handle pack-supplied code. Read-only tokens do not
change that, so review what goes into a pack as you would review CI code.

The bundle and registry workflows keep a read-only token as
`SIMAPTIC_PLUGIN_MARKETPLACE__GITHUB__TOKEN` so Simaptic can read the release
assets of private packs; the scrub action does not remove it.

## Registry merges

A bot opens the registry PRs, but the gate merges none until a person with write
access to the registry has approved its head commit. `registry-ci/gate.py` checks
that, and a ruleset on the registry requires an approval too, so a fault in the gate
alone cannot merge an unreviewed release. An admin can still merge a PR by hand.

## Reporting

Report vulnerabilities privately through [GitHub's form](https://github.com/Simaptic-Labs/simaptic-pack-ci/security/advisories/new),
not as an issue or PR. The form covers this repository, the registry, Simaptic core
and every pack.
