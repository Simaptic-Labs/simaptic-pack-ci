# Releasing

## A pack release

1. In the pack repository, raise `version` in `pack/plugin.yaml` and add a
   `## [X.Y.Z]` section to `CHANGELOG.md`. Merge.
2. Tag the merge commit `vX.Y.Z`. The `Release` workflow calls `pack.yml` with
   `release: true`.
3. The `validate`, `drift`, `generate` and `metadata` jobs must pass. `metadata`
   requires the version to be newer than the registry's and to match the tag.
4. `package` builds `<id>-<version>.tar.gz` (the contents of `pack/`, deterministic
   bytes), checks it against `git archive <tag> pack/`, and proves that it installs.
   `upload` then puts it, with its `.sha256`, on a release of the pack repository.
5. `publish` adds the registry entry (asset URL, sha256, plugin metadata), pushes
   branch `pack/<name>-<version>` to `simaptic-plugin-registry` and opens a
   PR against `1.x`.
6. The registry gate (`registry-ci/gate.py`, run from the registry's `main`)
   checks that an App-authored `pack/*` PR touches only `registry.yaml`, that
   each added version passes the release-origin check (a green PR merge into
   the pack's `main`, or the exemption list) and the asset check, and that
   Registry CI is green on the PR head. It leaves any other PR, a human's
   included, for the owner, and marks a refusal with a failing `registry-gate`
   status. It also refuses the first version of a new pack: the owner merges that
   PR.
7. A PR that passes waits, with a pending `registry-gate` status, until someone
   with write access approves its head commit. A commit pushed later needs a new
   approval. Approving does not start the gate: the next reconcile run does (daily and
   after each merge into `1.x`, for a PR more than half an hour old), and then the PR
   merges. To merge sooner, run
   `gh workflow run gate.yml -R Simaptic-Labs/simaptic-plugin-registry -f pr=<n>`.
   If two PRs wait for the same pack, approve the newest and close the others:
   they edit the same lines, so once one merges the rest conflict. Close a
   `simaptic-default` PR too if it is in conflict or you will not merge it: no later
   bump, bundle or core pin starts while it is open. Reconcile then opens a new one.
8. Reconcile (`registry-ci/reconcile.py`) carries the release on: the
   `simaptic-default` bump and release, the bundle, then the core pin PR. Three of
   these wait for a person: the owner merges the `bot/routine-bump` PR, approves the
   registry PR that the `simaptic-default` release opens (step 7), and merges the
   core pin PR. Each step starts only when the one before it is done.

## Plugin packs

A plugin pack has `main` in `pack/plugin.yaml` and no `modules_dir`: it ships
code that Simaptic loads as a plugin, not modules. Its `ci.yml` and `release.yml`
call `pack.yml` with `plugin-pack: true`. Otherwise the release above applies,
with these differences:

- `drift` and `generate` are skipped (there are no shared module sources and
  no modules to generate), and `package` accepts the skip only in this mode.
  `validate` runs with `--plugin`.
- `package` proves the tarball before `upload` runs: the extracted tree must pass
  `plugin validate`, and its `main` must import and define `Plugin`
  (`ci/prove_plugin.py`). A failure ends the release before the GitHub
  release exists.
- `pack.yml` does not run the pack's own tests. The pack's `ci.yml` must call
  `pack.yml` (with `release` off) and also run its tests.
- The registry entry lists `main` in `contents`.

## simaptic-default

`simaptic-default` pins exact pack versions. Its `bump.yml` runs
`ci/default_bump.py`: a routine bump moves the pins to the selection below in a PR
from `bot/routine-bump`. When the owner merges it, the release workflow tags,
packages and opens the registry PR. Until then, reconcile starts no release retry,
bundle or core pin. A pack with a newer major gets a `bot/major-<pack>-<N>` PR,
which the owner merges to accept or closes to decline (see its CONTRIBUTING.md and
docs/BUNDLING.md).

## Re-cutting the bundle

The offline bundle is cut by the `Bundle cut` workflow, dispatched by reconcile
or by hand (or locally with `bundle/cut.py`), for a Simaptic release candidate. Inputs: the Simaptic ref, a `1.x`
registry commit, and optionally the `simaptic-default` version core pins now.

1. `cut.py` selects, for each pack in `default-set.yaml`, the newest version
   within the major `simaptic-default` pins, never below the pin and with its
   dependencies satisfied. A pack held at its pin gets a `::warning::`.
2. The newest `simaptic-default` registry entry must pin exactly that selection.
   If not, it prints the `simaptic-default` release that is needed and exits 10;
   the workflow then dispatches the `simaptic-default` bump and stops cleanly. If the pins match the
   current version it prints "pins unchanged" and stops.
3. It runs the pack-generation tests over the selected packs, exports the bundle
   with a trimmed `registry.yaml`, and verifies that the bundle installs through
   core's bundle sync and that each tarball equals `git archive` of its pack.
4. It writes `simaptic-module-bundle-<ref>.tar.gz`, `registry.yaml.sha256`,
   `SHA256SUMS` and `handoff.yaml`, and prints `ref`, `sha256` and `release_repo`.

Before the cut, each selected pack's tag is resolved to a commit and
release-origin checked, and the pack is fetched by that commit.

With `publish` (from `main` only), the workflow then creates release
`bundle-<ref>` on `Simaptic-Labs/simaptic-module-bundle` with the tarball,
`registry.yaml.sha256` and `SHA256SUMS` (`bundle/publish.py`: a missing file is
uploaded, an identical one kept, a differing one refused; `handoff.yaml` stays
local). It then opens or updates the core pin PR from branch `bot/bundle-pin`
against simaptic-ce `main` (`bundle/core_pin.py`), which a bot never merges.
Without `publish` it only cuts and verifies. A published ref is never rebuilt.
