"""release_origin: a pack version's tag is a green PR merge into main."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

import release_origin as ro  # noqa: E402
from gh_api import GhApiError  # noqa: E402

from conftest import FakeGhApi  # noqa: E402

REPO = "Simaptic-Labs/simaptic-pack-x"
PACK, VERSION = "pack-x", "1.1.0"
C = "c" * 40
OTHER = "d" * 40
REF = ("GET", f"/repos/{REPO}/git/ref/tags/v{VERSION}")
PULLS = ("GET_ALL", f"/repos/{REPO}/commits/{C}/pulls")
RUNS = ("GET_ALL", f"/repos/{REPO}/actions/runs")


def pr(merged_at="2026-01-01T00:00:00Z", base="main", merge_sha=C):
    return {
        "merged_at": merged_at,
        "base": {"ref": base},
        "merge_commit_sha": merge_sha,
    }


def run(conclusion="success", status="completed", n=1, path=ro.CI_WORKFLOW_PATH, **kw):
    return {
        "path": path,
        "event": "push",
        "head_branch": "main",
        "head_sha": C,
        "head_repository": {"full_name": REPO},
        "status": status,
        "conclusion": conclusion,
        "run_number": n,
        "created_at": f"2026-01-01T00:00:{n:02d}Z",
        **kw,
    }


def api(pulls=None, runs=None, ref=None, extra=None):
    responses = {
        REF: ref or {"object": {"type": "commit", "sha": C}},
        PULLS: [pr()] if pulls is None else pulls,
        RUNS: [run()] if runs is None else runs,
    }
    responses.update(extra or {})
    return FakeGhApi(responses)


def check(fake, exemptions=(), **kw):
    kw.setdefault("sleep", lambda s: None)
    return ro.check_origin(fake, REPO, PACK, VERSION, list(exemptions), **kw)


def one(problems, phrase):
    assert len(problems) == 1, problems
    assert phrase in problems[0], problems


def test_pr_merge_with_green_ci_passes():
    assert check(api()) == []


def test_direct_push_refuses():
    one(check(api(pulls=[])), "not the merge of a PR")


def test_unmerged_pr_refuses():
    one(check(api(pulls=[pr(merged_at=None)])), "not the merge of a PR")


def test_merge_commit_mismatch_refuses():
    one(check(api(pulls=[pr(merge_sha=OTHER)])), "not the merge of a PR")


def test_pr_into_other_base_refuses():
    one(check(api(pulls=[pr(base="dev")])), "not the merge of a PR")


def test_red_ci_refuses():
    one(check(api(runs=[run("failure")])), "ci.yml on main: failure")


def test_tag_triggered_run_does_not_count():
    tag_run = run(head_branch="v1.1.0")
    one(check(api(runs=[tag_run])), "no ci.yml run on main")


def test_other_workflow_or_no_runs_do_not_count():
    one(
        check(api(runs=[run(path=".github/workflows/other.yml")])),
        "no ci.yml run on main",
    )
    one(check(api(runs=[])), "no ci.yml run on main")


def test_non_push_event_does_not_count():
    one(check(api(runs=[run(event="pull_request")])), "no ci.yml run on main")


def test_run_from_other_repo_does_not_count():
    fork = run(head_repository={"full_name": "someone/simaptic-pack-x"})
    one(check(api(runs=[fork])), "no ci.yml run on main")


def test_run_for_other_sha_does_not_count():
    one(check(api(runs=[run(head_sha=OTHER)])), "no ci.yml run on main")


def test_run_query_filters_on_main_push():
    fake = api()
    check(fake)
    params = [c[2] for c in fake.calls if c[1].endswith("/actions/runs")][0]
    assert params == {"head_sha": C, "event": "push", "branch": "main"}


def test_newest_run_wins():
    assert check(api(runs=[run("failure", n=1), run("success", n=2)])) == []
    one(check(api(runs=[run("success", n=1), run("failure", n=2)])), "failure")


def test_pending_ci_polls_then_passes():
    seq = [[run(None, "in_progress")], [run()]]
    fake = api()

    def get_all(path, params=None, key=None):
        if path.endswith("/actions/runs"):
            return seq.pop(0)
        return FakeGhApi.get_all(fake, path, params, key)

    fake.get_all = get_all
    sleeps = []
    assert check(fake, sleep=sleeps.append, poll_s=30) == []
    assert sleeps == [30]


def test_pending_ci_times_out():
    t = [0]

    def sleep(s):
        t[0] += s

    fake = api(runs=[run(None, "queued")])
    one(
        check(fake, sleep=sleep, clock=lambda: t[0], wait_s=1800, poll_s=30),
        "still running after 1800s",
    )


def test_annotated_tag_dereferenced():
    fake = api(
        ref={"object": {"type": "tag", "sha": "a" * 40}},
        extra={
            ("GET", f"/repos/{REPO}/git/tags/{'a' * 40}"): {
                "object": {"type": "commit", "sha": C}
            }
        },
    )
    assert check(fake) == []
    assert any(c[1].endswith(f"/git/tags/{'a' * 40}") for c in fake.calls)


def test_nested_annotated_tag_dereferenced():
    a, b = "a" * 40, "b" * 40
    fake = api(
        ref={"object": {"type": "tag", "sha": a}},
        extra={
            ("GET", f"/repos/{REPO}/git/tags/{a}"): {
                "object": {"type": "tag", "sha": b}
            },
            ("GET", f"/repos/{REPO}/git/tags/{b}"): {
                "object": {"type": "commit", "sha": C}
            },
        },
    )
    assert check(fake) == []


def test_api_error_fails_closed():
    fake = api(extra={PULLS: GhApiError(403, f"/repos/{REPO}/commits/{C}/pulls")})
    p = check(fake)
    one(p, "/commits/")
    assert PACK in p[0] and VERSION in p[0] and C in p[0]


def test_tag_lookup_error_fails_closed():
    fake = api(extra={REF: GhApiError(404, REF[1])})
    p = check(fake)
    one(p, "/git/ref/tags/")
    assert PACK in p[0] and VERSION in p[0]


def test_exempt_matching_commit_passes_without_pr_lookup():
    fake = api()
    assert check(fake, [ro.Exemption(PACK, VERSION, C)]) == []
    assert not [c for c in fake.calls if "/pulls" in c[1]]


def test_exempt_tag_moved_refuses():
    one(check(api(), [ro.Exemption(PACK, VERSION, OTHER)]), "tag moved")


def test_check_origin_uses_given_commit():
    # The tag now points at OTHER, but the pinned commit C is what is verified.
    fake = api(ref={"object": {"type": "commit", "sha": OTHER}})
    assert check(fake, commit=C) == []
    assert not [c for c in fake.calls if "/git/ref/tags" in c[1]]
    # An exemption for another commit does not apply to the pinned one.
    one(check(api(), [ro.Exemption(PACK, VERSION, OTHER)], commit=C), "tag moved")


def test_other_pack_exemption_ignored():
    one(check(api(pulls=[]), [ro.Exemption("other", VERSION, C)]), "not the merge")


def test_repo_from_tar_url():
    url = f"https://api.github.com/repos/{REPO}/releases/assets/123"
    assert ro.repo_from_tar_url(url) == REPO
    for bad in (
        "https://api.github.com/repos/evil/x/releases/assets/1",
        "https://example.com/repos/Simaptic-Labs/x/releases/assets/1",
        f"{url}/extra",
        "",
    ):
        with pytest.raises(ValueError):
            ro.repo_from_tar_url(bad)


def test_repo_from_direct_download_url():
    url = "https://github.com/Simaptic-Labs/simaptic-pack-foo/releases/download/v1.0.0/foo-1.0.0.tar.gz"
    assert ro.repo_from_tar_url(url) == "Simaptic-Labs/simaptic-pack-foo"


def test_repo_from_direct_download_url_with_dots_and_hyphens():
    url = "https://github.com/Simaptic-Labs/simaptic-pack-powershell-code-execution/releases/download/v1.0.2/powershell_code_execution-1.0.2.tar.gz"
    assert ro.repo_from_tar_url(url) == "Simaptic-Labs/simaptic-pack-powershell-code-execution"


def test_repo_from_api_url_still_works():
    url = "https://api.github.com/repos/Simaptic-Labs/simaptic-pack-foo/releases/assets/12345"
    assert ro.repo_from_tar_url(url) == "Simaptic-Labs/simaptic-pack-foo"


def test_repo_from_direct_url_rejects_non_simaptic():
    for bad in (
        "https://github.com/evil/x/releases/download/v1.0.0/x-1.0.0.tar.gz",
        "https://example.com/Simaptic-Labs/x/releases/download/v1.0.0/x-1.0.0.tar.gz",
    ):
        with pytest.raises(ValueError):
            ro.repo_from_tar_url(bad)


def test_load_exemptions(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text(f"exempt:\n  - {{pack: p, version: 1.0.0, commit: {C}}}\n")
    assert ro.load_exemptions(f) == [ro.Exemption("p", "1.0.0", C)]
    f.write_text("exempt: []\n")
    assert ro.load_exemptions(f) == []


def test_load_exemptions_rejects_bad_commit_and_duplicates(tmp_path):
    f = tmp_path / "e.yaml"
    f.write_text("exempt:\n  - {pack: p, version: 1.0.0, commit: abc123}\n")
    with pytest.raises(ValueError):
        ro.load_exemptions(f)
    entry = f"  - {{pack: p, version: 1.0.0, commit: {C}}}\n"
    f.write_text("exempt:\n" + entry + entry)
    with pytest.raises(ValueError):
        ro.load_exemptions(f)


def test_shipped_exemption_list_loads():
    root = Path(__file__).resolve().parent.parent
    exemptions = ro.load_exemptions(root / "release-origin-exempt.yaml")
    assert all(ro.COMMIT.fullmatch(e.commit) for e in exemptions)
    assert all(e.pack != "simaptic-default" for e in exemptions)
