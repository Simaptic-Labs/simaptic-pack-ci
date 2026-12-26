# Owner sign-off notes

Before a repository runs this CI, install the App on it and check the list below.
It covers the registry (`simaptic-plugin-registry`), `simaptic-default` and every
pack repository. [docs/SECURITY.md](docs/SECURITY.md) explains the trust boundary:
each runs this repository's code with the App key, at the commit it pins or the one
the `v1` tag names.

- [ ] This repository: rulesets let only admins create, move or delete `v*` tags,
      and require a reviewed PR on `main`.
- [ ] Branch protection on the default branch (`main` and `8.x` for the registry):
      required reviews and required status checks, no force-push. Not available for a
      private repository on the Free plan.
- [ ] A `CODEOWNERS` file that names the owners for `/.github/workflows/`,
      requiring their review.
- [ ] The CI App installed with only the permissions its jobs mint, on exactly
      the repos listed above plus `simaptic-pack-ci`, `simaptic-module-bundle` and
      `simaptic-ce`: contents and pull-requests (pack publish, gate
      merge, simaptic-default bump, core pin), actions read (release-origin run
      lookup) and write (reconcile and bundle dispatches), and contents write on
      `simaptic-module-bundle` (bundle publish). The gate also posts the
      `registry-gate` status with the registry's own `GITHUB_TOKEN`
      (`statuses: write`).
