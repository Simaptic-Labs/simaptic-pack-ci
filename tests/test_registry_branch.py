"""The registry's data branch is spelled out in four workflow files, which cannot
import ``gate.BASE_REF``. One that names another branch fails silently: its trigger
never fires, or a release lands where nothing reads it.
"""

import json
import sys
from pathlib import Path

import pytest
import yaml
from conftest import run_step

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "registry-ci"))

import gate  # noqa: E402

REGISTRY = "Simaptic-Labs/simaptic-plugin-registry"


def load(path):
    wf = yaml.safe_load((ROOT / path).read_text())
    return wf[True], [s for job in wf["jobs"].values() for s in job.get("steps", [])]


def test_registry_ci_checks_the_data_branch():
    on, steps = load("registry-ci/workflow.yml")
    assert on["pull_request"]["branches"] == on["push"]["branches"] == [gate.BASE_REF]
    (base,) = [s for s in steps if s.get("with", {}).get("path") == "base"]
    assert base["with"]["ref"] == gate.BASE_REF


def test_reconcile_runs_after_the_data_branch_changes():
    on, _ = load("registry-ci/reconcile.workflow.yml")
    assert on["workflow_run"]["branches"] == [gate.BASE_REF]


@pytest.mark.parametrize(
    ("run_pr", "picked"),
    [("7", "7"), ("6", None), ("", "7")],
    ids=["named-by-the-run", "named-but-into-main", "looked-up"],
)
def test_the_gate_picks_only_prs_into_the_data_branch(tmp_path, run_pr, picked):
    _, steps = load("registry-ci/gate.workflow.yml")
    (pick,) = [s for s in steps if s.get("id") == "pr"]
    # One commit, two PRs. The lookup takes the first match, so the one into main
    # comes first.
    pulls = [
        {"number": n, "base": {"ref": base}, "head": {"sha": "a" * 40}}
        for n, base in ((6, "main"), (7, gate.BASE_REF))
    ]
    proc, output = run_step(
        tmp_path,
        pick["run"],
        {
            "gh": 'case "$*" in */commits/*) d=$PULLS ;; */pulls/6\\ *) d=$PULL_6 ;; '
            '*/pulls/7\\ *) d=$PULL_7 ;; *) exit 1 ;; esac\n'
            'jq -r "${@: -1}" <<< "$d"\n'
        },
        {
            "PULLS": json.dumps(pulls),
            "PULL_6": json.dumps(pulls[0]),
            "PULL_7": json.dumps(pulls[1]),
            "GITHUB_EVENT_NAME": "workflow_run",
            "GITHUB_REPOSITORY": REGISTRY,
            "CI_HEAD_SHA": "a" * 40,
            "INPUT_PR": "",
            "RUN_PR": run_pr,
        },
    )
    assert proc.returncode == 0, proc.stderr
    assert output == (f"pr={picked}\nhead-sha={'a' * 40}\n" if picked else "")


def test_a_release_is_checked_against_the_data_branch():
    _, steps = load(".github/workflows/pack.yml")
    refs = [s["with"].get("ref") for s in steps if s.get("with", {}).get("repository") == REGISTRY]
    assert refs and set(refs) == {gate.BASE_REF}


def test_a_release_opens_its_pr_on_the_data_branch(tmp_path):
    _, steps = load(".github/workflows/pack.yml")
    (publish,) = [s for s in steps if "gh pr create" in s.get("run", "")]
    (tmp_path / "registry").mkdir()
    proc, _ = run_step(
        tmp_path,
        publish["run"],
        {"python": "", "git": "", "gh": 'printf "%s\\n" "$@" > "$GH_ARGS"\n'},
        {
            "GH_ARGS": str(tmp_path / "gh-args"),
            "GITHUB_REPOSITORY": "Simaptic-Labs/simaptic-pack-x",
            "GITHUB_REF_NAME": "v1.0.0",
            **dict.fromkeys(("TOKEN", "ASSET_URL", "SHA256", "MODULES"), "x"),
            "VERSION": "1.0.0",
        },
    )
    assert proc.returncode == 0, proc.stderr
    args = (tmp_path / "gh-args").read_text().splitlines()
    assert args[:2] == ["pr", "create"]
    assert args[args.index("--repo") + 1] == REGISTRY
    assert args[args.index("--base") + 1] == gate.BASE_REF
