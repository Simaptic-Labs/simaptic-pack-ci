# Releasing

## A pack release

1. In the pack repository, raise `version` in `pack/plugin.yaml` and add a
   `## [X.Y.Z]` section to `CHANGELOG.md`. Merge.
2. Tag the merge commit `vX.Y.Z`. The `Release` workflow calls `pack.yml` with
   `release: true`.
3. The `validate`, `drift`, `generate` and `metadata` jobs must pass. `metadata`
   requires the version to be newer than the registry's and to match the tag.
4. `package` builds `<id>-<version>.tar.gz` (the contents of `pack/`, deterministic
   bytes), checks it against `git archive <tag> pack/`, and uploads it with its
   `.sha256` to a private release of the pack repository.
5. `publish` adds the registry entry (asset URL, sha256, plugin metadata), pushes
   branch `pack/<name>-<version>` to `Empire-Plugin-Registry-Sponsors` and opens a
   PR against `8.x`.
6. The owner reviews and merges the registry PR. Nothing is merged automatically.

## empire-default

`empire-default` pins exact pack versions. After pack releases land in the
registry, release `empire-default-sponsors` with the new pins (see its
CONTRIBUTING.md and docs/BUNDLING.md).

## Re-cutting the bundle

The offline bundle is cut by hand with the `Bundle cut` workflow (or locally with
`bundle/cut.py`) for an Empire release candidate. Inputs: the Empire ref, an `8.x`
registry commit, and optionally the `empire-default` version core pins now.

1. `cut.py` selects the newest version of each pack in `default-set.yaml`.
2. The newest `empire-default` registry entry must pin exactly that selection.
   If not, it prints the `empire-default` release that is needed and exits 2:
   release it, merge its registry PR and run again. If the pins match the
   current version it prints "pins unchanged" and stops.
3. It runs the pack-generation tests over the selected packs, exports the bundle
   with a trimmed `registry.yaml`, and verifies that the bundle installs through
   core's bundle sync and that each tarball equals `git archive` of its pack.
4. It writes `empire-module-bundle-<ref>.tar.gz`, `registry.yaml.sha256`,
   `SHA256SUMS` and `handoff.yaml`, and prints `ref`, `sha256` and `release_repo`.

The workflow never publishes. The owner creates release `bundle-<ref>` on
`BC-SECURITY/empire-module-bundle-sponsors` from the uploaded workflow artifact.
A published ref is never rebuilt (exit 3 if the output directory already has one).
