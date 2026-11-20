"""Self-test of the registry bot-merge gate (``registry-ci/gate.py``).

poetry -C <empire> run pytest tests/test_registry_gate.py -v
"""

import copy
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "registry-ci"))

from conftest import FakeGhApi  # noqa: E402

spec = importlib.util.spec_from_file_location("gate", ROOT / "registry-ci/gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

BOT = "empire-ci[bot]"
REG = "BC-SECURITY/Empire-Plugin-Registry-Sponsors"


def _entry(version, **extra):
    return {
        "name": version,
        "tar_url": "https://api.github.com/repos/BC-SECURITY/pk/releases/assets/"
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
        "tar_url": "https://api.github.com/repos/BC-SECURITY/empire-default/"
        "releases/assets/" + version.replace(".", ""),
        "plugin_api": 1,
        "dependencies": [{"name": n, "version": f"=={v}"} for n, v in pins.items()],
    }


BASE = _reg(pk=[_entry("1.0.0")], **{"empire-default": [_default("1.0.0", pk="1.0.0")]})
HEAD = _reg(
    pk=[_entry("1.0.0"), _entry("1.1.0")],
    **{"empire-default": [_default("1.0.0", pk="1.0.0")]},
)


def facts(**kw):
    base = dict(
        number=7,
        author=BOT,
        head_ref="pack/pk-1.1.0",
        base_ref="8.x",
        head_sha="a" * 40,
        files=["registry.yaml"],
        ci_conclusion="success",
        ci_head_sha="a" * 40,
        head_repo=REG,
        statuses=["modified"],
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


def run(f=None, base=BASE, head=HEAD, origin=None, asset=None):
    origin = origin or Probe()
    asset = asset or Probe()
    return gate.gate_problems(f or facts(), base, head, BOT, origin, asset), (
        origin,
        asset,
    )


def test_bot_pr_with_good_version_merges():
    problems, (origin, asset) = run()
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


def test_non_8x_base_refused():
    problems, _ = run(facts(base_ref="main"))
    assert any("8.x" in p for p in problems)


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
            "empire-default": [
                _default("1.0.0", pk="1.0.0"),
                _default("1.1.0", pk="1.1.0"),
            ]
        },
    )
    problems, _ = run(facts(head_ref="pack/empire-default-1.1.0"), head=head)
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
    assert asset.calls == [("empire-default", "1.1.0")]


def test_empire_default_foreign_tar_url_refused():
    head = copy.deepcopy(BASE)
    entry = _default("1.1.0", pk="1.0.0")
    entry["tar_url"] = entry["tar_url"].replace("empire-default", "other")
    head["plugins"][1]["versions"].append(entry)
    problems, (_, asset) = run(head=head)
    assert any("empire-default" in p for p in problems)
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
        **{"empire-default": BASE["plugins"][1]["versions"]},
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
        pk=[_entry("1.1.0")], **{"empire-default": BASE["plugins"][1]["versions"]}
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


def _cli_api(head=HEAD, base=BASE, author=BOT, over=None):
    import yaml

    pr = f"/repos/{REG}/pulls/7"
    r = {
        ("GET", pr): {
            "user": {"login": author},
            "head": {
                "ref": "pack/pk-1.1.0",
                "sha": "a" * 40,
                "repo": {"full_name": REG},
            },
            "base": {"ref": "8.x"},
        },
        ("GET_ALL", f"{pr}/files"): [
            {"filename": "registry.yaml", "status": "modified"}
        ],
        ("GET", f"/repos/{REG}/contents/registry.yaml"): None,
        ("PUT", f"{pr}/merge"): {"merged": True},
    }
    r.update(over or {})
    api = FakeGhApi(r)
    docs = {"8.x": base, "a" * 40: head}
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
    assert fetch[-2:] == ["https://github.com/BC-SECURITY/pk", sha]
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
    assert _ci([])[0] == "none"


def test_ci_run_newest_failed_wins():
    runs = [
        _run_rec(),
        _run_rec(conclusion="failure", created_at="2026-01-02T00:00:00Z"),
    ]
    assert _ci(runs)[0] == "failure"


def test_ci_run_from_other_repo_or_path_ignored():
    runs = [
        _run_rec(head_repository={"full_name": "evil/fork"}, created_at="2027"),
        _run_rec(path=".github/workflows/other.yml", created_at="2027"),
        _run_rec(head_sha="b" * 40, created_at="2027"),
    ]
    assert _ci(runs)[0] == "none"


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
