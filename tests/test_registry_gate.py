"""Self-test of the registry bot-merge gate (``registry-ci/gate.py``).

uv run --project <simaptic-ce>/server --no-sync pytest tests/test_registry_gate.py -v
"""

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "registry-ci"))

from conftest import FakeGhApi, run_step  # noqa: E402

spec = importlib.util.spec_from_file_location("gate", ROOT / "registry-ci/gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

BOT = "empire-ci[bot]"
REG = "Simaptic-Labs/simaptic-plugin-registry"


def _entry(version, repo="pk", **extra):
    return {
        "name": version,
        "tar_url": f"https://api.github.com/repos/Simaptic-Labs/{repo}/releases/assets/"
        + version.replace(".", ""),
        "sha256": "ab" * 32,
        "plugin_api": 1,
        "contents": ["modules"],
        **extra,
    }


def _reg(**packs):
    return {
        "schema_version": 2,
        "plugins": [
            {"name": n, "versions": [v for v in vs]} for n, vs in packs.items()
        ],
    }


def _default(version, **pins):
    return {
        "name": version,
        "tar_url": "https://api.github.com/repos/Simaptic-Labs/simaptic-default/"
        "releases/assets/" + version.replace(".", ""),
        "plugin_api": 1,
        "dependencies": [{"name": n, "version": f"=={v}"} for n, v in pins.items()],
    }


def _direct_entry(version, repo="pk", **extra):
    return {
        "name": version,
        "tar_url": f"https://github.com/Simaptic-Labs/{repo}/releases/download/v{version}/{repo}-{version}.tar.gz",
        "sha256": "ab" * 32,
        "plugin_api": 1,
        "contents": ["modules"],
        **extra,
    }


BASE = _reg(
    pk=[_entry("1.0.0")], **{"simaptic-default": [_default("1.0.0", pk="1.0.0")]}
)
HEAD = _reg(
    pk=[_entry("1.0.0"), _entry("1.1.0")],
    **{"simaptic-default": [_default("1.0.0", pk="1.0.0")]},
)


def facts(**kw):
    base = dict(
        number=7,
        author=BOT,
        head_ref="pack/pk-1.1.0",
        base_ref="1.x",
        head_sha="a" * 40,
        files=["registry.yaml"],
        ci_conclusion="success",
        ci_head_sha="a" * 40,
        head_repo=REG,
        statuses=["modified"],
        mergeable=True,
        approved=True,
    )
    base.update(kw)
    return gate.PrFacts(**base)


class Probe:
    def __init__(self, result=None, exc=None):
        self.calls = []
        self.result = result or []
        self.exc = exc

    def __call__(self, pack, version, entry):
        self.calls.append((pack, version))
        if self.exc:
            raise self.exc
        return list(self.result)


def run(f=None, base=BASE, head=HEAD, origin=None, asset=None, current=None):
    origin = origin or Probe()
    asset = asset or Probe()
    problems = gate.gate_problems(
        f or facts(), base, head, BOT, origin, asset, current=current
    )
    return problems, (origin, asset)


# --- behind-1.x PRs (Ruling 15): diff against the merge-base ------------------

DEF_V1 = {"simaptic-default": [_default("1.0.0", pk="1.0.0")]}
# S: the 1.x commit both bot PRs branched from.
S = _reg(pk=[_entry("1.0.0")], qk=[_entry("1.0.0", repo="qk")], **DEF_V1)
# PR A (merged since): S + pk 1.1.0.  PR B (behind): S + qk 1.1.0.
AFTER_A = _reg(
    pk=[_entry("1.0.0"), _entry("1.1.0")], qk=[_entry("1.0.0", repo="qk")], **DEF_V1
)
B_HEAD = _reg(
    pk=[_entry("1.0.0")],
    qk=[_entry("1.0.0", repo="qk"), _entry("1.1.0", repo="qk")],
    **DEF_V1,
)


def test_behind_branch_pr_with_disjoint_addition_merges():
    f = facts(head_ref="pack/qk-1.1.0")
    problems, (origin, asset) = run(f, base=S, head=B_HEAD, current=AFTER_A)
    assert problems == []
    assert origin.calls == asset.calls == [("qk", "1.1.0")]
    # Against current 1.x instead of the merge-base, B would "remove" A's version.
    stale, _ = run(f, base=AFTER_A, head=B_HEAD)
    assert any("removes pk 1.1.0" in p for p in stale)


def test_added_version_already_in_the_registry_refused():
    # PR B adds pk 1.1.0 too, from S; A already merged pk 1.1.0 into 1.x.
    problems, (origin, _) = run(base=S, head=AFTER_A, current=AFTER_A)
    assert any("pk 1.1.0: already on 1.x" in p for p in problems)
    assert origin.calls == []


def test_unmergeable_refused():
    problems, _ = run(facts(mergeable=False))
    assert any("not mergeable" in p for p in problems)


def test_mergeable_unknown_refused():
    problems, _ = run(facts(mergeable=None))
    assert any("mergeability unknown" in p for p in problems)


def test_simaptic_default_pins_checked_against_the_current_registry():
    head = copy.deepcopy(S)
    head["plugins"][2]["versions"].append(_default("1.1.0", pk="1.1.0"))
    f = facts(head_ref="pack/simaptic-default-1.1.0")
    # pk 1.1.0 merged after the branch point: the pin resolves on current 1.x.
    problems, _ = run(f, base=S, head=head, current=AFTER_A)
    assert problems == []
    problems, _ = run(f, base=S, head=head, current=S)
    assert any("pin pk 1.1.0 is not in 1.x" in p for p in problems)


def test_bot_pr_with_good_version_merges():
    problems, (origin, asset) = run()
    assert problems == []
    assert origin.calls == asset.calls == [("pk", "1.1.0")]


def test_bot_pr_with_direct_download_url_merges():
    base = _reg(pk=[_entry("1.0.0")], **{"simaptic-default": [_default("1.0.0", pk="1.0.0")]})
    head = _reg(
        pk=[_entry("1.0.0"), _direct_entry("1.1.0")],
        **{"simaptic-default": [_default("1.0.0", pk="1.0.0")]},
    )
    problems, (origin, asset) = run(base=base, head=head)
    assert problems == []
    assert origin.calls == asset.calls == [("pk", "1.1.0")]


def test_added_versions():
    assert [(p, v) for p, v, _ in gate.added_versions(BASE, HEAD)] == [("pk", "1.1.0")]


def test_human_pr_refused():
    problems, _ = run(facts(author="someone"))
    assert any("author" in p for p in problems)


def test_branch_prefix_required():
    problems, _ = run(facts(head_ref="feature/x"))
    assert any("pack/" in p for p in problems)


@pytest.mark.parametrize("base", ["main", "8.x"])
def test_other_base_refused(base):
    problems, _ = run(facts(base_ref=base))
    assert f"base is {base!r}, not 1.x" in problems


def test_other_file_touched_refused():
    problems, _ = run(facts(files=["registry.yaml", ".github/workflows/x.yml"]))
    assert any("files" in p for p in problems)


def test_head_moved_since_ci_refused():
    problems, _ = run(facts(ci_head_sha="b" * 40))
    assert any("CI" in p for p in problems)


def test_red_ci_refused():
    problems, _ = run(facts(ci_conclusion="failure"))
    assert any("CI" in p for p in problems)


def test_empire_default_pin_missing_from_base_refused():
    head = _reg(
        pk=[_entry("1.0.0")],
        **{
            "simaptic-default": [
                _default("1.0.0", pk="1.0.0"),
                _default("1.1.0", pk="1.1.0"),
            ]
        },
    )
    problems, _ = run(facts(head_ref="pack/simaptic-default-1.1.0"), head=head)
    assert any("pk" in p and "1.1.0" in p for p in problems)


def test_empire_default_pin_to_pack_missing_refused():
    head = copy.deepcopy(BASE)
    head["plugins"][1]["versions"].append(_default("1.1.0", ghost="1.0.0"))
    problems, _ = run(head=head)
    assert any("ghost" in p for p in problems)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e["dependencies"][0].update(version=">=1.0.0"),
        lambda e: e["dependencies"][0].update(registry="Other"),
        lambda e: e.update(dependencies=[]),
        lambda e: e.update(contents=["modules"]),
    ],
)
def test_empire_default_must_be_bare_exact_metapackage(mutate):
    head = copy.deepcopy(BASE)
    entry = _default("1.1.0", pk="1.0.0")
    mutate(entry)
    head["plugins"][1]["versions"].append(entry)
    problems, _ = run(head=head)
    assert problems


def test_empire_default_good_and_skips_origin():
    head = copy.deepcopy(BASE)
    head["plugins"][1]["versions"].append(_default("1.1.0", pk="1.0.0"))
    problems, (origin, asset) = run(head=head)
    assert problems == []
    assert origin.calls == []
    assert asset.calls == [("simaptic-default", "1.1.0")]


def test_empire_default_foreign_tar_url_refused():
    head = copy.deepcopy(BASE)
    entry = _default("1.1.0", pk="1.0.0")
    entry["tar_url"] = entry["tar_url"].replace("simaptic-default", "other")
    head["plugins"][1]["versions"].append(entry)
    problems, (_, asset) = run(head=head)
    assert any("simaptic-default" in p for p in problems)
    assert asset.calls == []


def test_empire_default_asset_checked():
    head = copy.deepcopy(BASE)
    head["plugins"][1]["versions"].append(_default("1.1.0", pk="1.0.0"))
    problems, _ = run(head=head, asset=Probe(["tree differs"]))
    assert any("tree differs" in p for p in problems)


def test_pack_repo_must_match_base():
    head = copy.deepcopy(HEAD)
    head["plugins"][0]["versions"][1]["tar_url"] = head["plugins"][0]["versions"][1][
        "tar_url"
    ].replace("/pk/", "/other/")
    problems, (origin, _) = run(head=head)
    assert any("other" in p for p in problems)
    assert origin.calls == []


def test_base_repos_disagreeing_refused():
    base = copy.deepcopy(BASE)
    base["plugins"][0]["versions"].append(_entry("0.9.0"))
    base["plugins"][0]["versions"][1]["tar_url"] = base["plugins"][0]["versions"][1][
        "tar_url"
    ].replace("/pk/", "/zz/")
    head = copy.deepcopy(base)
    head["plugins"][0]["versions"].append(_entry("1.1.0"))
    problems, _ = run(base=base, head=head)
    assert any("disagree" in p for p in problems)


def test_new_pack_left_for_human():
    head = copy.deepcopy(HEAD)
    head["plugins"].append({"name": "fresh", "versions": [_entry("1.0.0")]})
    problems, (origin, _) = run(head=head)
    assert any("new pack: left for a human" in p for p in problems)
    assert ("fresh", "1.0.0") not in origin.calls


def test_foreign_head_repo_refused():
    problems, _ = run(facts(head_repo="evil/fork"))
    assert any("head repository" in p for p in problems)


def test_added_file_status_refused():
    problems, _ = run(facts(statuses=["added"]))
    assert any("status" in p for p in problems)


def test_multiple_added_versions_each_checked():
    head = _reg(
        pk=[_entry("1.0.0"), _entry("1.1.0"), _entry("1.2.0")],
        **{"simaptic-default": BASE["plugins"][1]["versions"]},
    )
    problems, (origin, asset) = run(head=head)
    assert problems == []
    assert origin.calls == [("pk", "1.1.0"), ("pk", "1.2.0")]
    assert asset.calls == origin.calls


def test_origin_problem_stops_before_asset():
    problems, (origin, asset) = run(origin=Probe(["no PR"]))
    assert any("no PR" in p for p in problems)
    assert asset.calls == []


def test_asset_problem_reported():
    problems, _ = run(asset=Probe(["sha256 differs"]))
    assert any("sha256 differs" in p for p in problems)


def test_origin_exception_is_a_problem():
    problems, (_, asset) = run(origin=Probe(exc=RuntimeError("boom")))
    assert any("pk" in p and "1.1.0" in p and "boom" in p for p in problems)
    assert asset.calls == []


def test_asset_exception_is_a_problem():
    problems, _ = run(asset=Probe(exc=KeyError("sha256")))
    assert any("pk" in p and "1.1.0" in p and "sha256" in p for p in problems)


def test_changed_existing_version_refused():
    head = copy.deepcopy(HEAD)
    head["plugins"][0]["versions"][0]["sha256"] = "cd" * 32
    problems, _ = run(head=head)
    assert any("changes existing version" in p for p in problems)


def test_removed_version_refused():
    head = _reg(
        pk=[_entry("1.1.0")], **{"simaptic-default": BASE["plugins"][1]["versions"]}
    )
    problems, _ = run(head=head)
    assert any("removes" in p and "1.0.0" in p for p in problems)


def test_no_added_version_refused():
    problems, _ = run(head=BASE)
    assert any("adds no version" in p for p in problems)


def test_malformed_registry_is_a_problem():
    problems, _ = run(head={"plugins": "nope"})
    assert problems


# --- CLI ---------------------------------------------------------------


class CliApi(FakeGhApi):
    pass


MB = "m" * 40
MB_SHA = "e" * 40


PERMISSIONS = {"owner": "admin", "second": "write", "reader": "read", BOT: "write"}


def _review(state="APPROVED", sha="a" * 40, login="owner"):
    kind = "Bot" if login == BOT else "User"
    return {"state": state, "commit_id": sha, "user": {"login": login, "type": kind}}


def _cli_api(  # noqa: PLR0913
    head=HEAD,
    base=BASE,
    author=BOT,
    over=None,
    current=None,
    mergeable=True,
    reviews=None,
):
    pr = f"/repos/{REG}/pulls/7"
    r = {
        ("GET_ALL", f"{pr}/reviews"): [_review()] if reviews is None else reviews,
        **{
            ("GET", f"/repos/{REG}/collaborators/{login}/permission"): {
                "permission": permission
            }
            for login, permission in PERMISSIONS.items()
        },
        ("GET", pr): {
            "user": {"login": author},
            "head": {
                "ref": "pack/pk-1.1.0",
                "sha": "a" * 40,
                "repo": {"full_name": REG},
            },
            "base": {"ref": "1.x"},
            "mergeable": mergeable,
        },
        ("GET_ALL", f"{pr}/files"): [
            {"filename": "registry.yaml", "status": "modified"}
        ],
        ("GET", f"/repos/{REG}/contents/registry.yaml"): None,
        ("PUT", f"{pr}/merge"): {"merged": True},
        ("GET", f"/repos/{REG}/compare/1.x...{'a' * 40}"): {
            "merge_base_commit": {"sha": MB_SHA}
        },
    }
    r.update(over or {})
    api = FakeGhApi(r)
    docs = {"1.x": base if current is None else current, MB_SHA: base, "a" * 40: head}
    orig = api.get

    def get(path, params=None):
        if path == f"/repos/{REG}/contents/registry.yaml":
            api.calls.append(("GET", path, params))
            return {
                "encoding": "base64",
                "content": __import__("base64")
                .b64encode(yaml.safe_dump(docs[params["ref"]]).encode())
                .decode(),
            }
        return orig(path, params)

    api.get = get
    return api


def _cli(monkeypatch, tmp_path, api, origin=None, asset=None, extra=()):
    monkeypatch.setenv("GITHUB_TOKEN_ORIGIN", "tok")
    merged = []
    monkeypatch.setattr(gate, "_origin_api", lambda: api)
    monkeypatch.setattr(
        gate, "_merge_api", lambda: merged.append(1) or api, raising=True
    )
    monkeypatch.setattr(gate, "load_exemptions", lambda p: [])
    monkeypatch.setattr(
        gate,
        "_make_checks",
        lambda api, ex: (origin or Probe(), asset or Probe()),
        raising=True,
    )
    rc = gate.main(
        [
            "--pr", "7", "--bot-login", BOT, "--exempt", str(tmp_path / "x"),
            "--ci-conclusion", "success", "--ci-head-sha", "a" * 40, *extra,
        ]
    )  # fmt: skip
    return rc, merged


def test_cli_merges_squash_with_head_sha(monkeypatch, tmp_path):
    api = _cli_api()
    rc, merged = _cli(monkeypatch, tmp_path, api)
    assert rc == 0 and merged == [1]
    put = [c for c in api.calls if c[0] == "PUT"]
    assert put == [
        (
            "PUT",
            f"/repos/{REG}/pulls/7/merge",
            {"merge_method": "squash", "sha": "a" * 40},
        )
    ]


@pytest.mark.parametrize(
    "reviews",
    [
        [],
        [_review(sha="b" * 40)],
        [_review(login="reader")],
        [_review(login=BOT)],
        [_review(), _review("CHANGES_REQUESTED")],
        [_review(), _review("DISMISSED")],
        [_review(), _review("CHANGES_REQUESTED", login="second")],
        [_review(), _review("CHANGES_REQUESTED", sha="b" * 40, login="second")],
        [{**_review(), "user": None}],
    ],
    ids=[
        "none",
        "older-commit",
        "no-write-access",
        "a-bot",
        "later-rejected",
        "later-dismissed",
        "another-rejects",
        "another-rejected-an-older-commit",
        "deleted-account",
    ],
)
def test_cli_waits_without_a_valid_approval(monkeypatch, tmp_path, reviews):
    out = tmp_path / "r.json"
    api = _cli_api(reviews=reviews)
    rc, merged = _cli(monkeypatch, tmp_path, api, extra=("--result-file", str(out)))
    assert rc == 0 and merged == []
    assert not [c for c in api.calls if c[0] == "PUT"]
    result = json.loads(out.read_text())
    assert result["state"] == "pending" and result["sha"] == "a" * 40
    assert "waiting for" in result["description"]


@pytest.mark.parametrize(
    "reviews",
    [
        [_review(), _review("COMMENTED")],
        [_review("CHANGES_REQUESTED"), _review()],
        [_review(login="second")],
        [_review(), _review("CHANGES_REQUESTED", login="reader")],
    ],
    ids=["later-comment", "later-approved", "write-access", "a-reader-objects"],
)
def test_cli_merges_with_a_valid_approval(monkeypatch, tmp_path, reviews):
    rc, merged = _cli(monkeypatch, tmp_path, _cli_api(reviews=reviews))
    assert rc == 0 and merged == [1]


def test_cli_reports_problems_before_asking_for_approval(monkeypatch, tmp_path):
    out = tmp_path / "r.json"
    rc, _ = _cli(
        monkeypatch,
        tmp_path,
        _cli_api(reviews=[]),
        origin=Probe(["bad origin"]),
        extra=("--result-file", str(out)),
    )
    result = json.loads(out.read_text())
    assert rc == 1 and result["state"] == "failure"
    assert "bad origin" in result["description"]


def test_cli_unreadable_permission_fails_closed(monkeypatch, tmp_path):
    path = f"/repos/{REG}/collaborators/owner/permission"
    api = _cli_api(over={("GET", path): RuntimeError("down")})
    rc, merged = _cli(monkeypatch, tmp_path, api)
    assert rc == 1 and merged == []


def test_cli_problem_exits_1_without_merge(monkeypatch, tmp_path, capsys):
    api = _cli_api()
    rc, merged = _cli(monkeypatch, tmp_path, api, origin=Probe(["no PR"]))
    assert rc == 1 and merged == []
    assert not [c for c in api.calls if c[0] == "PUT"]
    assert "no PR" in capsys.readouterr().err


def test_cli_api_failure_fails_closed(monkeypatch, tmp_path):
    api = _cli_api(over={("GET", f"/repos/{REG}/pulls/7"): RuntimeError("down")})
    rc, merged = _cli(monkeypatch, tmp_path, api)
    assert rc == 1 and merged == []


def test_clone_env_is_command_scoped(monkeypatch):
    env = gate._clone_env("sekret")
    assert "sekret" not in " ".join(env.values())
    assert env["GIT_CONFIG_COUNT"] == "2"


def _checks(monkeypatch, tags, calls, seen=None):
    seen = [] if seen is None else seen
    monkeypatch.setenv("GITHUB_TOKEN_ORIGIN", "tok")
    seq = iter(tags)
    monkeypatch.setattr(gate, "tag_commit", lambda api, repo, tag: next(seq))
    monkeypatch.setattr(gate, "check_origin", lambda *a, **kw: seen.append(kw) or [])

    def fake_asset(entry, pack, version, repo, fetch):
        calls.append(("asset", pack, version))
        return []

    monkeypatch.setattr(gate, "check_asset", fake_asset)
    git = []
    origin, asset = gate._make_checks(
        FakeGhApi(), [], run=lambda args, **kw: git.append((args, kw.get("env")))
    )
    return origin, asset, git


def test_asset_uses_origin_commit(monkeypatch):
    sha = "c" * 40
    calls = []
    origin, asset, git = _checks(monkeypatch, [sha, sha], calls)
    e = _entry("1.1.0")
    assert origin("pk", "1.1.0", e) == []
    assert asset("pk", "1.1.0", e) == []  # no further tag resolution (iterator spent)
    argvs = [a for a, _ in git]
    assert any(a[0:2] == ["git", "init"] for a in argvs)
    fetch = next(a for a in argvs if "fetch" in a)
    assert fetch[-2:] == ["https://github.com/Simaptic-Labs/pk", sha]
    assert "--depth" in fetch
    assert next(a for a in argvs if "tag" in a)[-2:] == ["v1.1.0", sha]
    assert not any("clone" in a for a in argvs)
    env = git[0][1]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_VALUE_1"].startswith("AUTHORIZATION: basic")
    assert not any("tok" in x for a in argvs for x in a)
    assert calls == [("asset", "pk", "1.1.0")]


def test_tag_moved_during_check_refused(monkeypatch):
    origin, _, _ = _checks(monkeypatch, ["c" * 40, "d" * 40], [])
    problems = origin("pk", "1.1.0", _entry("1.1.0"))
    assert any("tag v1.1.0 moved during check" in p for p in problems)


def test_clone_env_drops_merge_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN_MERGE", "mergetok")
    env = gate._clone_env("sekret")
    assert "GITHUB_TOKEN_MERGE" not in env and "mergetok" not in env.values()


def _run_rec(**kw):
    base = {
        "path": ".github/workflows/registry-ci.yml",
        "event": "pull_request",
        "head_repository": {"full_name": REG},
        "head_sha": "a" * 40,
        "conclusion": "success",
        "created_at": "2026-01-01T00:00:00Z",
    }
    return {**base, **kw}


def _ci(runs):
    api = FakeGhApi({("GET_ALL", f"/repos/{REG}/actions/runs"): runs})
    return gate._ci_run(api, "a" * 40)


def test_ci_run_empty_is_none():
    assert _ci([]) == "none"


def test_ci_run_newest_failed_wins():
    runs = [
        _run_rec(),
        _run_rec(conclusion="failure", created_at="2026-01-02T00:00:00Z"),
    ]
    assert _ci(runs) == "failure"


def test_ci_run_from_other_repo_or_path_ignored():
    runs = [
        _run_rec(head_repository={"full_name": "evil/fork"}, created_at="2027"),
        _run_rec(path=".github/workflows/other.yml", created_at="2027"),
        _run_rec(head_sha="b" * 40, created_at="2027"),
        _run_rec(event="push", created_at="2027"),
    ]
    assert _ci(runs) == "none"


def test_ci_run_asks_for_pull_request_runs_of_the_head():
    api = FakeGhApi({("GET_ALL", f"/repos/{REG}/actions/runs"): []})
    gate._ci_run(api, "a" * 40)
    assert api.calls[0][2] == {"head_sha": "a" * 40, "event": "pull_request"}


def test_tag_aba_move_refused(monkeypatch):
    """A -> B -> A: the tag sits on B only while ``check_origin`` would have
    resolved it. The gate resolves only before and after, and hands ``check_origin``
    the pinned commit, so B is never verified in place of A and nothing mixes."""
    a, b = "a" * 40, "b" * 40
    seen = []
    # gate resolves A before, B is never seen by the gate, A again after.
    origin, asset, git = _checks(monkeypatch, [a, a], [], seen)
    assert origin("pk", "1.1.0", _entry("1.1.0")) == []
    assert seen == [{"commit": a}]
    asset("pk", "1.1.0", _entry("1.1.0"))
    fetch = next(x for x, _ in git if "fetch" in x)
    assert fetch[-1] == a
    # A tag observed on B after the check (A -> B at the end) is refused.
    origin2, _, _ = _checks(monkeypatch, [a, b], [])
    assert any("moved" in p for p in origin2("pk", "1.1.0", _entry("1.1.0")))


def test_non_hex_sha_refused(monkeypatch):
    monkeypatch.setattr(gate, "tag_commit", lambda *x: "--upload-pack=evil")
    origin, asset = gate._make_checks(FakeGhApi(), [], run=lambda *x, **k: "")
    with pytest.raises(ValueError):
        origin("pk", "1.1.0", _entry("1.1.0"))


def test_cli_diffs_against_the_merge_base(monkeypatch, tmp_path):
    api = _cli_api(head=B_HEAD, base=S, current=AFTER_A)
    rc, merged = _cli(monkeypatch, tmp_path, api)
    assert rc == 0 and merged == [1]
    refs = [c[2]["ref"] for c in api.calls if c[1].endswith("/contents/registry.yaml")]
    assert refs == ["1.x", MB_SHA, "a" * 40]


def test_cli_bad_merge_base_fails_closed(monkeypatch, tmp_path):
    compare = ("GET", f"/repos/{REG}/compare/1.x...{'a' * 40}")
    api = _cli_api(over={compare: {"merge_base_commit": {"sha": "--x"}}})
    rc, merged = _cli(monkeypatch, tmp_path, api)
    assert rc == 1 and merged == []


# --- --result-file: the registry-gate commit status (Ruling 16) ---------------


def _result(tmp_path):
    return json.loads((tmp_path / "result.json").read_text())


def test_result_file_success(monkeypatch, tmp_path):
    out = ["--result-file", str(tmp_path / "result.json")]
    rc, _ = _cli(monkeypatch, tmp_path, _cli_api(), extra=out)
    assert rc == 0
    assert _result(tmp_path) == {
        "state": "success",
        "description": f"merged at {'a' * 40}",
        "sha": "a" * 40,
    }


def test_result_file_failure_names_first_problem(monkeypatch, tmp_path):
    out = ["--result-file", str(tmp_path / "result.json")]
    rc, merged = _cli(
        monkeypatch, tmp_path, _cli_api(mergeable=None), origin=Probe(["no PR"]),
        extra=out,
    )  # fmt: skip
    assert rc == 1 and merged == []
    got = _result(tmp_path)
    assert got["state"] == "failure" and got["sha"] == "a" * 40
    assert got["description"].startswith("mergeability unknown")


def test_result_file_description_truncated_to_140(monkeypatch, tmp_path):
    out = ["--result-file", str(tmp_path / "result.json")]
    long = "x" * 300 + "\nsecond line"
    _cli(monkeypatch, tmp_path, _cli_api(), origin=Probe([long]), extra=out)
    desc = _result(tmp_path)["description"]
    assert len(desc) == 140 and "\n" not in desc and desc.startswith("pk 1.1.0: xxx")


def test_result_file_error_on_crash(monkeypatch, tmp_path):
    out = ["--result-file", str(tmp_path / "result.json")]
    api = _cli_api(over={("GET", f"/repos/{REG}/pulls/7"): RuntimeError("down")})
    rc, _ = _cli(monkeypatch, tmp_path, api, extra=out)
    assert rc == 1
    got = _result(tmp_path)
    assert got["state"] == "error" and got["sha"] == ""
    assert "down" in got["description"]
    # A crash after the facts are known still names the head it was about.
    compare = ("GET", f"/repos/{REG}/compare/1.x...{'a' * 40}")
    api = _cli_api(over={compare: RuntimeError("compare down")})
    rc, _ = _cli(monkeypatch, tmp_path, api, extra=out)
    got = _result(tmp_path)
    assert rc == 1 and got["state"] == "error" and got["sha"] == "a" * 40


def test_result_file_merge_failure_is_error(monkeypatch, tmp_path):
    out = ["--result-file", str(tmp_path / "result.json")]
    api = _cli_api(over={("PUT", f"/repos/{REG}/pulls/7/merge"): RuntimeError("409")})
    rc, _ = _cli(monkeypatch, tmp_path, api, extra=out)
    assert rc == 1
    assert _result(tmp_path)["state"] == "error"
    assert "merge failed" in _result(tmp_path)["description"]


@pytest.mark.parametrize(
    "written,posted",
    [
        ("success", "success"),
        ("failure", "failure"),
        ("error", "error"),
        ("pending", "pending"),
        ("merged", "error"),
    ],
)
def test_workflow_posts_the_state_the_gate_wrote(tmp_path, written, posted):
    wf = yaml.safe_load((ROOT / "registry-ci/gate.workflow.yml").read_text())
    (post,) = [s for s in wf["jobs"]["gate"]["steps"] if "status on" in s["name"]]
    gate.write_result(str(tmp_path / "gate-result.json"), written, "why", "a" * 40)
    proc, _ = run_step(
        tmp_path,
        post["run"],
        {"gh": 'echo "$@" >&2\n'},
        {
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": REG,
            "GITHUB_RUN_ID": "1",
            "PR_HEAD_SHA": "",
            "CI_HEAD_SHA": "",
        },
    )
    assert proc.returncode == 0, proc.stderr
    assert f"/statuses/{'a' * 40} -f state={posted} " in proc.stderr
