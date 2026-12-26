# simaptic-pack-ci

The shared CI and packaging tooling for Simaptic's module and plugin pack repositories.

It holds:

- the reusable `pack.yml` workflow that every pack repository calls,
- the pack template that new and regenerated packs are rendered from,
- the tools that split core's modules into packs, port core fixes into them and
  keep their shared source files in step,
- the registry check and the offline bundle cut.

Pack repositories pin this repository by full commit SHA in the `uses:` line of
their own workflows. The registry repository pins it in `SIMAPTIC_PACK_CI_SHA`.

## Layout

| Path | Contents |
| --- | --- |
| `.github/workflows/` | `pack.yml` (reusable), `shared-sync.yml`, `nightly-drift.yml`, `bundle.yml`, `tests.yml` |
| `.github/actions/` | composite actions: `uv`, `simaptic-ce`, `scrub-credentials` |
| `ci/` | scripts the pack jobs run: `validate`, `drift`, `generate`, `metadata`, `package`, `publish_entry`, `run_all` |
| `bundle/` | `cut.py` and helpers that build and verify the offline module bundle |
| `registry-ci/` | `check.py` and the `workflow.yml` copied into the registry repository; the bot-merge `gate.py`, `reconcile.py` and their workflow templates for the registry's `main` |
| `template/` | files rendered or copied into every pack repository |
| `tools/` | `port-from-core`, `sync_shared.py`, `lag_report.py` |
| `tests/` | the test suite (`python -m pytest tests/ -q`). It needs `simaptic-default` checked out beside this repository, or `SIMAPTIC_DEFAULT_REPO`. `tests.yml` runs it on every PR without the tests that need core; to run those, set `SIMAPTIC_CHECKOUT` and use core's environment |
| `packs.yaml` | the pack inventory (snapshot of core's `tools/module_packs/packs.yaml`) |
| `shared-sources.yaml` | manifest of source files shared by more than one pack |
| `SIGNOFF-NOTES.md` | owner checklist for the SHA-pin trust boundary |

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how the pack ecosystem fits together and what each CI job does.
- [docs/SECURITY.md](docs/SECURITY.md): the GitHub App authentication model and the SHA-pin trust boundary.
- [docs/RELEASING.md](docs/RELEASING.md): how a pack release and a bundle cut flow.
