# Security

See also [SIGNOFF-NOTES.md](../SIGNOFF-NOTES.md), the owner checklist for the
items below.

## Authentication: a GitHub App

CI authenticates as a GitHub App, `simaptic-pack-ci`, owned by `Simaptic-Labs`.

- Each job mints its own short-lived installation token with
  `actions/create-github-app-token` (pinned to v2.2.2 by commit SHA), limited to
  the repositories and permissions that job needs (for example
  `contents: read` on `simaptic-pack-ci` and Simaptic for `validate`).
- The App's private key is the one long-lived secret. The secrets are `CI_APP_ID`
  and `CI_APP_PRIVATE_KEY`, set per repository: Simaptic-Labs is on the Free plan,
  where organization secrets do not reach private repositories.
- `GITHUB_TOKEN` is used across repositories only to check out public ones.
- The App is installed on every repository CI touches — Simaptic core
  (`simaptic-ce`), `simaptic-pack-ci`, the pack repositories,
  `simaptic-default`, `simaptic-module-bundle` and the registry —
  and each job mints a token scoped to only the repositories and permissions it
  needs.

## The SHA pin is a trust boundary

Callers pin `simaptic-pack-ci` by full commit SHA: a pack in its workflow `uses:`
line, the registry in `SIMAPTIC_PACK_CI_SHA`. Both are files a same-repo PR can
edit, and the pinned code runs with the App key. A PR that moves the pin to a
commit it controls could mint and misuse a token with whatever scope that commit
asks for. This is inherent to pinning by SHA. Mitigations, per protected repository:

- Branch protection on the default branch (`8.x` for the registry): required
  reviews and status checks, no force-push, no admin bypass.
- A `CODEOWNERS` file naming owners for `/.github/workflows/`, requiring their
  review of any pin change.
- Fork-PR secret withholding: GitHub does not pass secrets to workflows from
  forked pull requests.
- Scoping the App secrets to the protected branch or an environment with required
  reviewers. Environments with required reviewers on private repositories need the
  Team plan, so this is not available on Free.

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

Known limit: the four jobs that mint a read token next to pack code receive the
App's private key to do so. Code that extracts the key from the runner could mint a
token with any permission the App has, on any repository it is installed on. A
second, read-only App for those jobs would close this.

The bundle and registry workflows keep a read-only token as
`SIMAPTIC_PLUGIN_MARKETPLACE__GITHUB__TOKEN` so Simaptic can read private release
assets; the scrub action does not remove it.

## Reporting

Report vulnerabilities through the Empire project's security process (core Empire).
