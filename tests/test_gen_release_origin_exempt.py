"""gen_release_origin_exempt: list versions that fail only as non-PR-merges."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import gen_release_origin_exempt as gen  # noqa: E402
import release_origin as ro  # noqa: E402
from gh_api import GhApiError  # noqa: E402

from conftest import FakeGhApi  # noqa: E402

REPO = "Simaptic-Labs/simaptic-pack-x"
C = "c" * 40
REGISTRY = {
    "plugins": [
        {
            "name": "pack-x",
            "versions": [
                {
                    "name": "1.0.0",
                    "tar_url": f"https://api.github.com/repos/{REPO}/releases/assets/1",
                }
            ],
        },
        {
            "name": "simaptic-default",
            "versions": [
                {
                    "name": "1.0.0",
                    "tar_url": "https://api.github.com/repos/Simaptic-Labs/simaptic-module-bundle/releases/assets/2",
                }
            ],
        },
    ]
}
REF = ("GET", f"/repos/{REPO}/git/ref/tags/v1.0.0")
PULLS = ("GET_ALL", f"/repos/{REPO}/commits/{C}/pulls")
RUNS = ("GET_ALL", f"/repos/{REPO}/actions/runs")
TAG = {"object": {"type": "commit", "sha": C}}
GOOD_RUN = {
    "path": ro.CI_WORKFLOW_PATH,
    "event": "push",
    "head_branch": "main",
    "head_sha": C,
    "head_repository": {"full_name": REPO},
    "status": "completed",
    "conclusion": "success",
    "run_number": 1,
}


def run(responses):
    errors: list[str] = []
    ex = gen.failing_versions(FakeGhApi(responses), REGISTRY, errors=errors, wait_s=0)
    return ex, errors


def test_direct_push_version_listed_with_commit():
    ex, errors = run({REF: TAG, PULLS: []})
    assert ex == [ro.Exemption("pack-x", "1.0.0", C)]
    assert errors == []


def test_pr_merged_version_not_listed():
    pr = {"merged_at": "t", "base": {"ref": "main"}, "merge_commit_sha": C}
    ex, errors = run({REF: TAG, PULLS: [pr], RUNS: [GOOD_RUN]})
    assert (ex, errors) == ([], [])


def test_missing_tag_reported_not_exempted():
    ex, errors = run({REF: GhApiError(404, REF[1], "Not Found")})
    assert ex == []
    assert len(errors) == 1 and "pack-x 1.0.0" in errors[0]
