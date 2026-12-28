"""The bundle workflow's reading of ``bundle/cut.py``'s exit code."""

import sys
from pathlib import Path

import pytest
import yaml
from conftest import run_step

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/bundle.yml"
sys.path.insert(0, str(ROOT / "bundle"))

import cut  # noqa: E402

STEPS = yaml.safe_load(WORKFLOW.read_text())["jobs"]["cut"]["steps"]


def run_cut_step(tmp_path, exit_code):
    script = next(s for s in STEPS if s.get("id") == "cut")["run"]
    return run_step(tmp_path, script, {"uv": f"exit {exit_code}\n"}, {"CURRENT_REF": ""})


@pytest.mark.parametrize("code", [0, cut.EXIT_RELEASE_NEEDED, cut.EXIT_EXISTS])
def test_the_cuts_own_stops_pass(tmp_path, code):
    proc, output = run_cut_step(tmp_path, code)
    assert proc.returncode == 0, proc.stderr
    assert output == f"rc={code}\n"


@pytest.mark.parametrize("code", [cut.EXIT_FAILED, 2])
def test_a_failed_cut_or_uv_fails_the_step(tmp_path, code):
    """uv exits 2 when it fails itself, before cut.py runs."""
    proc, _ = run_cut_step(tmp_path, code)
    assert proc.returncode == code


def test_only_release_needed_dispatches_the_bump():
    names = {
        "Mint a token to dispatch the simaptic-default bump",
        "Dispatch the simaptic-default bump",
    }
    conditions = [s["if"] for s in STEPS if s.get("name") in names]
    assert conditions == [f"steps.cut.outputs.rc == '{cut.EXIT_RELEASE_NEEDED}'"] * 2
