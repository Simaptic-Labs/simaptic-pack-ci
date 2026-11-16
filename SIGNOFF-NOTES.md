# Owner sign-off notes

## S2 checklist: the SHA pin is a trust boundary

Callers pin `empire-pack-ci` by full commit SHA: a pack repo in its
`.github/workflows/*.yml` `uses:` line, and the registry repo in
`EMPIRE_PACK_CI_SHA` (`registry-ci/workflow.yml`). Both live in files a same-repo
PR can edit, and the pinned code runs with the bot secrets (`CI_SSH_KEY_BOT`,
`CI_GITHUB_TOKEN_BOT`). A PR that changes the pin to a commit it controls could
run arbitrary code with those secrets. That is inherent to pinning by SHA, so
before S2 turns these repos on, for the registry repo (`Empire-Plugin-Registry-Sponsors`),
`empire-default-sponsors` and every pack repo:

- [ ] Branch protection on the default branch (`8.x` for the registry): required
      reviews and required status checks, no force-push, no bypass for admins.
- [ ] A `CODEOWNERS` file that names the owners for `/.github/workflows/` (and the
      pin in it), requiring their review.
- [ ] Secrets scoped to the protected branch or an environment with required
      reviewers, so a PR from a branch cannot read them.
