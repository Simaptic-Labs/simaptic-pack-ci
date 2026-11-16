# Architecture

## The flow

1. **Core.** Modules are authored in Empire core (`empire/server/modules/` and
   `empire/server/data/module_source/`). `packs.yaml` assigns module roots to packs.
2. **Split and port.** The split produces one repository per pack. Afterwards,
   `tools/port-from-core` maps core commits that touch moved paths onto local
   `port/<sha>` branches in the affected packs (nothing is pushed by the tool).
3. **Pack repositories.** Each pack's plugin root is `pack/`. Modules are at
   `pack/modules/<language>/<category>/...` and their sources at
   `pack/module_source/...`, the same paths as in core. Files used by several packs
   are listed in `shared-sources.yaml` and recorded per pack in `shared-sources.lock`;
   `tools/sync_shared.py` and `shared-sync.yml` update them through sync PRs.
4. **Release.** A `vX.Y.Z` tag packages `pack/` as a tarball, uploads it to a
   private release of the pack repository and opens a PR against the registry.
5. **Registry.** `BC-SECURITY/Empire-Plugin-Registry-Sponsors` (branch `8.x`) lists
   every released pack version with its asset URL and sha256.
6. **Bundle.** `bundle/cut.py` snapshots the default packs and a trimmed registry
   into an offline bundle, published to `empire-module-bundle-sponsors`.
7. **Install.** Empire installs packs through its module marketplace from the
   registry, and the `empire-default` metapackage (from the bundle, at setup or
   first boot) installs the default set offline.

## The reusable workflow

`.github/workflows/pack.yml` is called by each pack's `ci.yml` (pull requests and
pushes to `main`) and `release.yml` (`v*` tags, with `release: true`). Input
`empire-ref` selects the Empire branch or tag to test against (default `v8`).

| Job | What it does |
| --- | --- |
| `pin` | Reads the full commit SHA of `empire-pack-ci` from the caller's own `uses:` line and fails if it is not a 40-character SHA. |
| `validate` | Checks the pack out and runs `ci/validate.py` against an Empire checkout. |
| `drift` | Runs `ci/drift.py`: each shared file must match the lock's sha256, and the lock must equal `shared-sources.yaml` at the commit the lock records. |
| `generate` | Runs `ci/generate.py --prune` against Empire with core's `module_source` removed, for `empire-ref` and for `latest-tag`. |
| `metadata` | Runs `ci/metadata.py`: version and changelog checks against the registry; on a release the version must also be newer than the registry and match the tag. |
| `package` | Release only. Builds the deterministic tarball with `ci/package.py`, checks it against `git archive`, and uploads it to a private release. |
| `publish` | Release only. Adds the registry entry with `ci/publish_entry.py`, pushes a `pack/<name>-<version>` branch and opens a PR on `8.x`. Nothing is merged automatically. |

Helper scripts and actions are checked out at the pinned SHA, so a pack's CI is
exactly the pinned commit. Dependabot and the sync PRs bump the pin in each pack.
`package` runs after `validate`, `drift`, `generate` and `metadata` pass.

## Other workflows

- `shared-sync.yml`: when `shared-sources.yaml` changes on `main`, opens a sync PR in each pack the manifest lists.
- `nightly-drift.yml`: reports packs whose lock lags the manifest head.
- `bundle.yml`: manual bundle cut; verifies the bundle and never publishes.
- `registry-ci/workflow.yml`: copied into the registry repository; checks registry PRs.

## Pack template

`template/` is rendered into each pack. Files ending `.j2` are rendered with
Jinja2 (`StrictUndefined`) and lose the suffix; other files are copied as is.
Render variables: `pack_name`, `repo_name`, `description`, `empire_pack_ci`.
It supplies the root `README.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `LICENSE`,
`docs/`, the pack's workflows and Dependabot configuration. The generated paths
(`pack/`, `shared-sources.lock`) are not template files.
