# Architecture

## The flow

1. **Core.** Modules are authored in Simaptic core (`server/src/simaptic/server/modules/` and
   `server/src/simaptic/server/data/module_source/`). `packs.yaml` assigns module roots to packs.
2. **Split and port.** The split produces one repository per pack. Afterwards,
   `tools/port-from-core` maps core commits that touch moved paths onto local
   `port/<sha>` branches in the affected packs (nothing is pushed by the tool).
3. **Pack repositories.** Each pack's plugin root is `pack/`. Modules are at
   `pack/modules/<language>/<category>/...` and their sources at
   `pack/module_source/...`, the same paths as in core. Files used by several packs
   are listed in `shared-sources.yaml` and recorded per pack in `shared-sources.lock`;
   `tools/sync_shared.py` and `shared-sync.yml` update them through sync PRs.
4. **Release.** A `vX.Y.Z` tag packages `pack/` as a tarball, uploads it to a
   GitHub release of the pack repository and opens a PR against the registry.
5. **Registry.** `Simaptic-Labs/simaptic-plugin-registry` (branch `8.x`) lists
   every released pack version with its asset URL and sha256.
6. **Bundle.** `bundle/cut.py` snapshots the default packs and a trimmed registry
   into an offline bundle, published to `simaptic-module-bundle`.
7. **Install.** Simaptic installs packs through its module marketplace from the
   registry, and the `simaptic-default` metapackage (from the bundle, at setup or
   first boot) installs the default set offline.

## The reusable workflow

`.github/workflows/pack.yml` is called by each pack's `ci.yml` (pull requests and
pushes to `main`) and `release.yml` (`v*` tags, with `release: true`). Input
`simaptic-ref` selects the Simaptic branch or tag to test against (default `main`).

| Job | What it does |
| --- | --- |
| `pin` | Reads the `simaptic-pack-ci` commit the workflow runs from (`job.workflow_sha`); every other job checks its scripts out at that commit. |
| `validate` | Checks the pack out and runs `ci/validate.py` against a Simaptic checkout. |
| `drift` | Runs `ci/drift.py`: each shared file must match the lock's sha256, and the lock must equal `shared-sources.yaml` at the commit the lock records. |
| `generate` | Runs `ci/generate.py --prune` against Simaptic with core's `module_source` removed, for `simaptic-ref` and for `latest-tag`. |
| `metadata` | Runs `ci/metadata.py`: version and changelog checks against the registry; on a release the version must also be newer than the registry and match the tag. |
| `csharp-build` | When `build-csharp: true`. Downloads the Simaptic Compiler release that `simaptic-ref`'s `config.yaml` pins, deletes the engine's bundled copy of each library the pack ships (`hide_bundled`), then compiles every library-backed C# module against `pack/module_source/csharp` with `ci/compile_csharp.py` (`--release` on tags). |
| `package` | Release only. Builds the deterministic tarball with `ci/package.py`, checks it against `git archive`, and proves that it installs. |
| `upload` | Release only. Creates the GitHub release with the tarball and its `.sha256`. Runs no pack code. |
| `publish` | Release only. Adds the registry entry with `ci/publish_entry.py`, pushes a `pack/<name>-<version>` branch and opens a PR on `8.x`. The registry gate merges it once its checks pass and a maintainer approves it (see `registry-ci/gate.py`). |

Helper scripts and actions are checked out at the commit `pack.yml` runs from, so a
run uses exactly one commit of this repository. A pack on `v1` follows the tag; for a
pack pinned to a commit, the sync PRs bump the pin.
`package` runs after `validate`, `drift`, `generate` and `metadata` pass, and after
`csharp-build` passes or is skipped.

### Plugin packs

A plugin pack sets `main` in `pack/plugin.yaml` and has no `modules_dir`. The
caller passes `plugin-pack: true` to `pack.yml`, which then:

- skips `drift` and `generate`;
- runs `validate` with `--plugin`;
- lets `package` proceed with those two jobs skipped (and requires `pin` to have
  succeeded), then proves the extracted tarball with `ci/prove_plugin.py`
  (`plugin validate` plus an import of `main`) instead of `generate.py`.

With `plugin-pack: false` the job graph and steps are those of a module pack.
`pack.yml` runs none of the pack's own tests, so the pack's `ci.yml` must call it
(with `release` off) and run them itself. A new pack's first registry PR is left
for a human to merge.

### C# library source and the engine's bundled copy

The Empire-Compiler release core pins still ships its own
`Data/ReferenceSourceLibraries/`. The engine resolves each
`ReferenceSourceLibraries` `Location` against `--source-root` first, then falls
back to that bundled copy without saying so. A C# pack that forgot a library
would therefore still compile on a server. Two checks stop that fallback
from hiding a gap:

- `ci/package.py` fails when a `Location` has no `.cs` file under
  `<module_source_dir>/csharp/` in the tarball, and rejects tracked `.dll`,
  `.exe` and `.compiled` files.
- `csharp-build` deletes the engine's copy of every library the pack ships
  before compiling, so the build can only read the pack's source.

Stripping the bundled tree from the engine release is tracked in
simaptic-ce #1797. Once a pinned engine ships without it, `hide_bundled`
has nothing to delete.

## Other workflows

- `shared-sync.yml`: when `shared-sources.yaml` changes on `main`, opens a sync PR in each pack the manifest lists.
- `nightly-drift.yml`: reports packs whose lock lags the manifest head.
- `bundle.yml`: bundle cut, dispatched by reconcile or by hand; cuts and verifies the bundle and, with `publish`, publishes `bundle-<ref>` and opens the core pin PR.
- `registry-ci/workflow.yml`: copied into the registry repository; checks registry PRs.
- `registry-ci/gate.workflow.yml` and `registry-ci/reconcile.workflow.yml`: copied to the registry's `main` (copy a change there before `v1` moves to it, because they run the scripts at `v1`); the gate merges App-authored registry PRs that a maintainer approved, and reconcile drives the bump, release, bundle and core pin from current state.

## Pack template

`template/` is rendered into each pack. Files ending `.j2` are rendered with
Jinja2 (`StrictUndefined`) and lose the suffix; other files are copied as is.
Render variables: `pack_name`, `repo_name`, `description`, `build_bofs`.
It supplies the root `README.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `LICENSE`,
`docs/`, the pack's workflows and Dependabot configuration. The generated paths
(`pack/`, `shared-sources.lock`) are not template files.
