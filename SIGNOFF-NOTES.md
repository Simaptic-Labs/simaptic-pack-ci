# Owner sign-off notes

## S2 checklist: the SHA pin is a trust boundary

> Written when every caller had to pin a commit. They can now use the `v1` tag; see
> [docs/SECURITY.md](docs/SECURITY.md) for the current trust boundary.

Callers pin `simaptic-pack-ci` by full commit SHA: a pack repo in its
`.github/workflows/*.yml` `uses:` line, and the registry repo in
`SIMAPTIC_PACK_CI_SHA` (`registry-ci/workflow.yml`). Both live in files a same-repo
PR can edit, and the pinned code mints credentials from the CI GitHub App
(`CI_APP_ID` + `CI_APP_PRIVATE_KEY`, the App's id and PEM private key). Each job
mints a short-lived, least-privilege installation token (owner `Simaptic-Labs`),
and jobs that run pack-supplied code (`validate`, `generate`) hold it only as a
step output, use it command-scoped for the Simaptic clone, and scrub it before the
pack code runs. A PR that changes the pin to a commit it controls could still
mint and misuse a token with whatever scope that commit asks for. That is
inherent to pinning by SHA, so before S2 turns these repos on, install the App on
the registry repo (`simaptic-plugin-registry`), `simaptic-default`
and every pack repo, and for each of them:

- [ ] Branch protection on the default branch (`8.x` for the registry): required
      reviews and required status checks, no force-push, no bypass for admins.
- [ ] A `CODEOWNERS` file that names the owners for `/.github/workflows/` (and the
      pin in it), requiring their review.
- [ ] The App secrets (`CI_APP_ID` and `CI_APP_PRIVATE_KEY`) scoped to the
      protected branch or an environment with required reviewers, so a PR from a
      branch cannot read them.
- [ ] The CI App installed with only the permissions its jobs mint, on exactly
      the repos listed above plus `simaptic-pack-ci`, `simaptic-module-bundle` and
      `simaptic-ce`: contents and pull-requests (pack publish, gate
      merge, simaptic-default bump, core pin), actions read (release-origin run
      lookup) and write (reconcile and bundle dispatches), and contents write on
      `simaptic-module-bundle` (bundle publish). The gate also posts the
      `registry-gate` status with the registry's own `GITHUB_TOKEN`
      (`statuses: write`).
