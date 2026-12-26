"""The registry's data branch is spelled out in four workflow files, which cannot
import ``gate.BASE_REF``. One that names another branch fails silently: its trigger
never fires, or a release lands where nothing reads it.
"""

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "registry-ci"))

import gate  # noqa: E402

REGISTRY = "Simaptic-Labs/simaptic-plugin-registry"


def load(path):
    wf = yaml.safe_load((ROOT / path).read_text())
    return wf[True], [s for job in wf["jobs"].values() for s in job.get("steps", [])]


def script(steps):
    return "\n".join(s.get("run", "") for s in steps)


def test_registry_ci_checks_the_data_branch():
    on, steps = load("registry-ci/workflow.yml")
    assert on["pull_request"]["branches"] == on["push"]["branches"] == [gate.BASE_REF]
    (base,) = [s for s in steps if s.get("with", {}).get("path") == "base"]
    assert base["with"]["ref"] == gate.BASE_REF


def test_reconcile_runs_after_the_data_branch_changes():
    on, _ = load("registry-ci/reconcile.workflow.yml")
    assert on["workflow_run"]["branches"] == [gate.BASE_REF]


def test_the_gate_picks_only_prs_into_the_data_branch():
    _, steps = load("registry-ci/gate.workflow.yml")
    assert f'.base.ref == "{gate.BASE_REF}"' in script(steps)
    assert f'"$base" != "{gate.BASE_REF}"' in script(steps)


def test_a_release_is_checked_against_and_sent_to_the_data_branch():
    _, steps = load(".github/workflows/pack.yml")
    refs = [s["with"].get("ref") for s in steps if s.get("with", {}).get("repository") == REGISTRY]
    assert refs == [gate.BASE_REF, gate.BASE_REF]  # metadata, publish
    assert f"--repo {REGISTRY} --base {gate.BASE_REF} " in script(steps)
