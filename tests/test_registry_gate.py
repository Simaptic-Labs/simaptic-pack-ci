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
    assert origin.calls == [] and asset.calls == []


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
            "head": {"ref": "pack/pk-1.1.0", "sha": "a" * 40},
            "base": {"ref": "8.x"},
        },
        ("GET_ALL", f"{pr}/files"): [{"filename": "registry.yaml"}],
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
        gate, "_make_origin", lambda api, ex: origin or Probe(), raising=True
    )
    monkeypatch.setattr(
        gate, "_make_asset", lambda api, run: asset or Probe(), raising=True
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


def test_asset_callback_clones_with_scoped_auth(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN_ORIGIN", "tok")
    seen = []

    def run(args, **kw):
        seen.append((args, kw.get("env")))
        return ""

    monkeypatch.setattr(gate, "check_asset", lambda *a: ["x"])
    cb = gate._make_asset(FakeGhApi(), run)
    assert cb("pk", "1.1.0", _entry("1.1.0")) == ["x"]
    args, env = seen[0]
    assert "clone" in args and "v1.1.0" in args
    assert "https://github.com/BC-SECURITY/pk" in " ".join(args)
    assert env["GIT_CONFIG_VALUE_1"].startswith("AUTHORIZATION: basic")
    assert not any("tok" in a for a in args)
