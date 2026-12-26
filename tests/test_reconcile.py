"""Self-test of the state-based reconcile decision (``registry-ci/reconcile.py``).

uv run --project <simaptic-ce>/server --no-sync pytest tests/test_reconcile.py -v
"""

import base64
import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "bundle"))
sys.path.insert(0, str(ROOT / "registry-ci"))

from gh_api import GhApiError  # noqa: E402

from conftest import FakeGhApi  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "reconcile", ROOT / "registry-ci/reconcile.py"
)
reconcile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reconcile)
State, Action, decide = reconcile.State, reconcile.Action, reconcile.decide

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
DSET = {"packs": ["alpha", "beta"]}


def _entry(version, **pins):
    deps = [{"name": n, "version": f"=={v}"} for n, v in pins.items()]
    return {"name": version, "dependencies": deps}


def make_registry(alpha=("1.0.0",), beta=("1.0.0",), defaults=None):
    plugins = [
        {"name": "alpha", "versions": [_entry(v) for v in alpha]},
        {"name": "beta", "versions": [_entry(v) for v in beta]},
    ]
    if defaults is not None:
        plugins.append(
            {
                "name": "simaptic-default",
                "versions": [_entry(v, alpha="1.0.0", beta="1.0.0") for v in defaults],
            }
        )
    return {"plugins": plugins}


def files(ref):
    return {
        f"simaptic-module-bundle-{ref}.tar.gz",
        "registry.yaml.sha256",
        "SHA256SUMS",
    }


def state(**kw):
    base = {
        "registry": make_registry(defaults=["1.0.0"]),
        "default_set": DSET,
        "default_main_pins": {"alpha": "1.0.0", "beta": "1.0.0"},
        "default_main_version": "1.0.0",
        "bump_prs": {},
        "open_registry_prs": [],
        "bundles": {"1.0.0": files("1.0.0")},
        "main_ref": "1.0.0",
        "bundle_pin_ref": None,
    }
    return State(**{**base, **kw})


def kinds(s):
    return [(a.kind, a.arg) for a in decide(s, NOW)]


def test_quiet_state_does_nothing():
    assert kinds(state()) == []


def test_selection_differs_dispatches_bump():
    s = state(registry=make_registry(alpha=("1.0.0", "1.0.1"), defaults=["1.0.0"]))
    assert kinds(s) == [("bump", "")]


def test_pack_removed_from_default_set_dispatches_bump():
    assert kinds(state(default_set={"packs": ["alpha"]})) == [("bump", "")]


def test_unopened_major_dispatches_bump():
    s = state(registry=make_registry(alpha=("1.0.0", "2.0.0"), defaults=["1.0.0"]))
    assert kinds(s) == [("bump", "")]


@pytest.mark.parametrize("pr_state", ["open", "closed", "merged"])
def test_declined_major_does_not_dispatch(pr_state):
    s = state(
        registry=make_registry(alpha=("1.0.0", "2.0.0"), defaults=["1.0.0"]),
        bump_prs={"bot/major-alpha-2": pr_state},
    )
    assert kinds(s) == []


@pytest.mark.parametrize(
    "pr_state,actions",
    [("open", [("bump", "")]), ("closed", []), ("merged", [])],
)
def test_open_routine_pr_with_nothing_to_bump_dispatches_bump(pr_state, actions):
    # bump.yml closes it; merging it would pin what the selection no longer wants.
    assert kinds(state(bump_prs={"bot/routine-bump": pr_state})) == actions


def test_main_version_not_in_registry_dispatches_release():
    s = state(default_main_version="1.1.0")
    assert kinds(s) == [("release-default", "")]


def test_open_release_pr_suppresses_release():
    prs = [(7, "pack/simaptic-default-1.1.0", NOW - timedelta(minutes=5))]
    s = state(default_main_version="1.1.0", open_registry_prs=prs)
    assert kinds(s) == []


def test_open_default_release_of_an_older_version_holds_the_next_one():
    prs = [(7, "pack/simaptic-default-1.1.0", NOW - timedelta(minutes=5))]
    s = state(default_main_version="2.0.0", open_registry_prs=prs)
    assert kinds(s) == []


@pytest.mark.parametrize("mergeable,rc", [(False, 1), (True, 0), (None, 0)])
def test_cli_conflicted_default_release_is_an_error(capsys, mergeable, rc):
    # It can never merge, so waiting for it in silence would stop every release.
    waiting = {
        "number": 3,
        "created_at": "2026-11-19T08:00:00Z",
        "head": {"ref": "pack/simaptic-default-1.1.0"},
        "user": {"login": BOT},
    }
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]), prs=[waiting])
    api.responses[("GET", f"{REG}/pulls/3")] = {"mergeable": mergeable}
    assert run(api) == rc
    out, err = capsys.readouterr()
    assert json.loads(out) == [{"kind": "regate", "arg": "3"}]
    assert ("close it" in err) == (rc == 1)


def test_open_default_release_holds_the_next_bump(capsys):
    # A second simaptic-default PR would conflict with the first once that merges.
    s = state(
        registry=make_registry(alpha=("1.0.0", "1.0.1"), defaults=["1.0.0"]),
        default_main_version="1.1.0",
        open_registry_prs=[
            (7, "pack/simaptic-default-1.1.0", NOW - timedelta(minutes=5))
        ],
    )
    assert kinds(s) == []
    assert "simaptic-default release is open" in capsys.readouterr().err


def test_incomplete_bundle_dispatches_bundle():
    s = state(bundles={"1.0.0": files("1.0.0") - {"SHA256SUMS"}})
    assert kinds(s) == [("bundle", "1.0.0")]


def test_missing_bundle_dispatches_bundle_for_newest_default():
    s = state(
        registry=make_registry(defaults=["1.0.0", "1.1.0"]),
        bundles={"1.0.0": files("1.0.0")},
    )
    assert kinds(s) == [("bundle", "1.1.0")]


def test_complete_bundle_above_pin_dispatches_core_pin():
    s = state(
        registry=make_registry(defaults=["1.0.0", "1.1.0"]),
        bundles={"1.0.0": files("1.0.0"), "1.1.0": files("1.1.0")},
    )
    assert kinds(s) == [("core-pin", "1.1.0")]


def test_core_pin_already_on_branch_is_noop():
    s = state(
        registry=make_registry(defaults=["1.0.0", "1.1.0"]),
        bundles={"1.0.0": files("1.0.0"), "1.1.0": files("1.1.0")},
        bundle_pin_ref="1.1.0",
    )
    assert kinds(s) == []


def test_stale_bot_pr_regated_fresh_one_not():
    prs = [
        (3, "pack/alpha-1.0.1", NOW - timedelta(minutes=31)),
        (4, "pack/beta-1.0.1", NOW - timedelta(minutes=29)),
    ]
    assert kinds(state(open_registry_prs=prs)) == [("regate", "3")]


def test_two_quick_pack_versions_end_in_one_bump():
    s = state(registry=make_registry(alpha=("1.0.0", "1.0.1", "1.0.2")))
    assert kinds(s) == [("bump", "")]


def test_no_empire_default_in_registry_no_crash():
    s = state(registry=make_registry(), bundles={})
    assert kinds(s) == [("release-default", "")]


def test_v8_ahead_of_every_bundle_no_core_pin():
    s = state(main_ref="9.9.9", bundles={"1.0.0": files("1.0.0")})
    assert kinds(s) == []


def test_only_first_applicable_step_is_emitted_plus_regates():
    prs = [(3, "pack/alpha-1.0.1", NOW - timedelta(hours=3))]
    s = state(
        registry=make_registry(alpha=("1.0.0", "1.0.1"), defaults=["1.0.0"]),
        default_main_version="1.1.0",
        bundles={},
        open_registry_prs=prs,
    )
    assert kinds(s) == [("bump", ""), ("regate", "3")]


# ---- CLI --------------------------------------------------------------------

REG = "/repos/Simaptic-Labs/simaptic-plugin-registry"
DEF = "/repos/Simaptic-Labs/simaptic-default"
CORE = "/repos/Simaptic-Labs/simaptic-ce"
CFG = f"{CORE}/contents/server/src/simaptic/server/core/config/config_manager.py"
SHA = "c0ffee" * 6 + "abcd"
BOT = "empire-ci[bot]"

PLUGIN = {
    "version": "1.0.0",
    "dependencies": [
        {"name": "alpha", "version": "==1.0.0"},
        {"name": "beta", "version": "==1.0.0"},
    ],
}


def b64(text):
    return {"content": base64.b64encode(text.encode()).decode(), "encoding": "base64"}


def config(ref):
    return (
        "class ModuleBundleConfig(BaseModel):\n"
        f'    ref: str = "{ref}"\n'
        '    sha256: str = ""\n'
    )


def release(ref, names):
    return {
        "tag_name": f"bundle-{ref}",
        "draft": False,
        "assets": [{"name": n} for n in names],
    }


def cli_api(registry, *, v8="1.0.0", branch="1.0.0", releases=None, prs=None):
    releases = [release("1.0.0", files("1.0.0"))] if releases is None else releases
    r = {
        ("GET", f"{REG}/commits/1.x"): {"sha": SHA},
        ("GET", f"{REG}/contents/registry.yaml?ref={SHA}"): b64(
            yaml.safe_dump(registry)
        ),
        ("GET", f"{DEF}/contents/pack/plugin.yaml?ref=main"): b64(
            yaml.safe_dump(PLUGIN)
        ),
        ("GET", f"{DEF}/contents/default-set.yaml?ref=main"): b64(yaml.safe_dump(DSET)),
        ("GET_ALL", f"{DEF}/pulls"): [],
        ("GET_ALL", f"{REG}/pulls"): prs or [],
        ("GET_ALL", "/repos/Simaptic-Labs/simaptic-module-bundle/releases"): releases,
        ("GET", f"{CFG}?ref=bot/bundle-pin"): b64(config(branch)),
        ("GET", f"{CFG}?ref=main"): b64(config(v8)),
        ("GET_ALL", f"{CORE}/pulls"): [],
    }
    return FakeGhApi(r), r, branch


def run(api, extra=()):
    return reconcile.main(
        ["--bot-login", BOT, *extra], read_api=api, dispatch_api=api, now=NOW
    )


def test_cli_prints_actions_and_dispatches_nothing_without_flag(capsys):
    registry = make_registry(alpha=("1.0.0", "1.0.1"), defaults=["1.0.0"])
    api, _, _ = cli_api(registry)
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    assert run(api) == 0
    assert json.loads(capsys.readouterr().out) == [{"kind": "bump", "arg": ""}]
    assert not [c for c in api.calls if c[0] == "POST"]


def test_cli_dispatches_bump_with_canonical_repo(capsys):
    registry = make_registry(alpha=("1.0.0", "1.0.1"), defaults=["1.0.0"])
    api, _, _ = cli_api(registry)
    api.responses[("POST", f"{DEF}/actions/workflows/bump.yml/dispatches")] = None
    assert run(api, ["--dispatch"]) == 0
    posts = [c for c in api.calls if c[0] == "POST"]
    assert posts == [
        ("POST", f"{DEF}/actions/workflows/bump.yml/dispatches", {"ref": "main"})
    ]


def test_cli_dispatch_bodies(capsys):
    registry = make_registry(defaults=["1.0.0", "1.1.0"])
    prs = [
        {
            "number": 9,
            "created_at": "2026-11-19T08:00:00Z",
            "head": {"ref": "pack/alpha-1.0.1"},
            "user": {"login": BOT},
        },
        {
            "number": 10,
            "created_at": "2026-11-19T08:00:00Z",
            "head": {"ref": "pack/alpha-1.0.2"},
            "user": {"login": "someone"},
        },
        {
            "number": 11,
            "created_at": "2026-11-19T08:00:00Z",
            "head": {"ref": "feature/x"},
            "user": {"login": BOT},
        },
    ]
    api, _, _ = cli_api(registry, prs=prs, releases=[release("1.0.0", files("1.0.0"))])
    wf = "/repos/Simaptic-Labs/simaptic-pack-ci/actions/workflows/bundle.yml/dispatches"
    gate = f"{REG}/actions/workflows/gate.yml/dispatches"
    api.responses[("POST", wf)] = None
    api.responses[("POST", gate)] = None
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    assert run(api, ["--dispatch"]) == 0
    posts = [(c[1], c[2]) for c in api.calls if c[0] == "POST"]
    assert posts == [
        (
            wf,
            {
                "ref": "main",
                "inputs": {
                    "registry-ref": SHA,
                    "simaptic-ref": "main",
                    "publish": "true",
                },
            },
        ),
        (gate, {"ref": "main", "inputs": {"pr": "9"}}),
    ]


def test_cli_fails_closed_on_read_error(capsys):
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]))
    api.responses[("GET", f"{DEF}/contents/default-set.yaml?ref=main")] = GhApiError(
        403, "x"
    )
    assert run(api, ["--dispatch"]) == 1
    assert not [c for c in api.calls if c[0] == "POST"]


def test_cli_read_error_elsewhere_still_regates(capsys):
    waiting = {
        "number": 3,
        "created_at": "2026-11-19T08:00:00Z",
        "head": {"ref": "pack/alpha-1.0.1"},
        "user": {"login": BOT},
    }
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]), prs=[waiting])
    api.responses[("GET", f"{CFG}?ref=main")] = GhApiError(404, "moved")
    gate = f"{REG}/actions/workflows/gate.yml/dispatches"
    api.responses[("POST", gate)] = None
    assert run(api, ["--dispatch"]) == 1
    assert post_map(api) == {gate: {"ref": "main", "inputs": {"pr": "3"}}}
    out, err = capsys.readouterr()
    assert json.loads(out) == [{"kind": "regate", "arg": "3"}]
    assert "moved" in err


def test_cli_unreadable_pr_list_dispatches_nothing(capsys):
    registry = make_registry(alpha=("1.0.0", "1.0.1"), defaults=["1.0.0"])
    api, _, _ = cli_api(registry)
    api.responses[("GET_ALL", f"{REG}/pulls")] = GhApiError(403, "x")
    assert run(api, ["--dispatch"]) == 1
    assert not [c for c in api.calls if c[0] == "POST"]


def test_cli_branch_404_means_no_pin_other_error_fails(capsys):
    registry = make_registry(defaults=["1.0.0", "1.1.0"])
    rel = [release("1.0.0", files("1.0.0")), release("1.1.0", files("1.1.0"))]
    api, _, _ = cli_api(registry, releases=rel)
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    assert run(api) == 0
    assert json.loads(capsys.readouterr().out) == [{"kind": "core-pin", "arg": "1.1.0"}]
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(500, "x")
    assert run(api) == 1


@pytest.mark.parametrize(
    "repo,actions",
    [
        ({"full_name": "Simaptic-Labs/simaptic-default"}, []),
        # Not the bot's PR: a fork can use the same branch name.
        ({"full_name": "someone/simaptic-default"}, [{"kind": "bump", "arg": ""}]),
        (None, [{"kind": "bump", "arg": ""}]),  # the fork was deleted
    ],
)
def test_cli_declined_major_is_not_bumped_again(capsys, repo, actions):
    registry = make_registry(alpha=("1.0.0", "2.0.0"), defaults=["1.0.0"])
    api, _, _ = cli_api(registry)
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    api.responses[("GET_ALL", f"{DEF}/pulls")] = [
        {
            "head": {"ref": "bot/major-alpha-2", "repo": repo},
            "merged_at": None,
            "state": "closed",
        }
    ]
    assert run(api) == 0
    assert json.loads(capsys.readouterr().out) == actions


def test_cli_open_routine_pr_counts_over_its_older_closed_ones(capsys):
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]))
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    head = {
        "ref": "bot/routine-bump",
        "repo": {"full_name": "Simaptic-Labs/simaptic-default"},
    }
    api.responses[("GET_ALL", f"{DEF}/pulls")] = [
        {"head": head, "merged_at": None, "state": "open"},
        {"head": head, "merged_at": "2026-11-01T00:00:00Z", "state": "closed"},
    ]
    assert run(api) == 0
    assert json.loads(capsys.readouterr().out) == [{"kind": "bump", "arg": ""}]


def post_map(api):
    return {c[1]: c[2] for c in api.calls if c[0] == "POST"}


def test_cli_exact_post_bodies_release_and_core_pin(capsys):
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]))
    api.responses[("GET", f"{DEF}/contents/pack/plugin.yaml?ref=main")] = b64(
        yaml.safe_dump({**PLUGIN, "version": "1.1.0"})
    )
    rel = f"{DEF}/actions/workflows/release.yml/dispatches"
    api.responses[("POST", rel)] = None
    assert run(api, ["--dispatch"]) == 0
    assert post_map(api) == {rel: {"ref": "main"}}

    registry = make_registry(defaults=["1.0.0", "1.1.0"])
    rels = [release("1.0.0", files("1.0.0")), release("1.1.0", files("1.1.0"))]
    api, _, _ = cli_api(registry, releases=rels)
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    wf = "/repos/Simaptic-Labs/simaptic-pack-ci/actions/workflows/bundle.yml/dispatches"
    api.responses[("POST", wf)] = None
    assert run(api, ["--dispatch"]) == 0
    assert post_map(api) == {
        wf: {"ref": "main", "inputs": {"registry-ref": SHA, "core-pin-only": "1.1.0"}}
    }


def test_cli_query_params(capsys):
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]))
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    assert run(api) == 0
    params = {c[1]: c[2] for c in api.calls if c[0] == "GET_ALL"}
    assert params[f"{DEF}/pulls"]["state"] == "all"
    assert params[f"{REG}/pulls"] == {"state": "open", "base": "1.x"}


def test_bad_main_version_still_regates():
    # version_key raises CIError (not a ValueError) on a non-X.Y.Z version.
    prs = [(3, "pack/alpha-1.0.1", NOW - timedelta(hours=3))]
    s = state(default_main_version="1.0", open_registry_prs=prs)
    errors = []
    assert [(a.kind, a.arg) for a in decide(s, NOW, errors)] == [("regate", "3")]
    assert errors


def test_selection_error_still_regates(capsys):
    prs = [(3, "pack/gamma-1.0.0", NOW - timedelta(hours=3))]
    s = state(default_set={"packs": ["alpha", "beta", "gamma"]}, open_registry_prs=prs)
    errors = []
    assert [(a.kind, a.arg) for a in decide(s, NOW, errors)] == [("regate", "3")]
    assert errors and "gamma" in errors[0]
    # The CLI dispatches the regate, then exits 1 (the chain did not run).
    stale = {
        "number": 3,
        "created_at": "2026-11-19T08:00:00Z",
        "head": {"ref": "pack/gamma-1.0.0"},
        "user": {"login": BOT},
    }
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]), prs=[stale])
    api.responses[("GET", f"{DEF}/contents/default-set.yaml?ref=main")] = b64(
        yaml.safe_dump({"packs": ["alpha", "beta", "gamma"]})
    )
    gate = f"{REG}/actions/workflows/gate.yml/dispatches"
    api.responses[("POST", gate)] = None
    assert run(api, ["--dispatch"]) == 1
    assert post_map(api) == {gate: {"ref": "main", "inputs": {"pr": "3"}}}
    assert "chain stopped" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("mergeable", "expected"),
    [(False, [("core-pin", "1.1.0")]), (None, []), (True, [])],
)
def test_conflicted_bundle_pin_rebuilt(mergeable, expected):
    s = state(
        registry=make_registry(defaults=["1.0.0", "1.1.0"]),
        bundles={"1.0.0": files("1.0.0"), "1.1.0": files("1.1.0")},
        bundle_pin_ref="1.1.0",
        bundle_pin_mergeable=mergeable,
    )
    assert kinds(s) == expected


def test_cli_reads_bundle_pin_pr_mergeable(capsys):
    registry = make_registry(defaults=["1.0.0", "1.1.0"])
    rel = [release("1.0.0", files("1.0.0")), release("1.1.0", files("1.1.0"))]
    api, _, _ = cli_api(registry, branch="1.1.0", releases=rel)
    api.responses[("GET_ALL", f"{CORE}/pulls")] = [{"number": 12}]
    api.responses[("GET", f"{CORE}/pulls/12")] = {"number": 12, "mergeable": False}
    assert run(api) == 0
    assert json.loads(capsys.readouterr().out) == [{"kind": "core-pin", "arg": "1.1.0"}]
    query = next(c[2] for c in api.calls if c[1] == f"{CORE}/pulls")
    assert query == {"head": "Simaptic-Labs:bot/bundle-pin", "state": "open"}
    api.responses[("GET", f"{CORE}/pulls/12")] = {"number": 12, "mergeable": None}
    assert run(api) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_cli_no_pin_branch_skips_pr_lookup(capsys):
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]))
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    assert run(api) == 0
    assert not [c for c in api.calls if c[1] == f"{CORE}/pulls"]


def test_dispatch_failure_continues(capsys):
    prs = [
        {
            "number": n,
            "created_at": "2026-11-19T08:00:00Z",
            "head": {"ref": f"pack/alpha-1.0.{n}"},
            "user": {"login": BOT},
        }
        for n in (1, 2)
    ]
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]), prs=prs)
    api.responses[("GET", f"{CFG}?ref=bot/bundle-pin")] = GhApiError(404, "x")
    gate = f"{REG}/actions/workflows/gate.yml/dispatches"
    api.responses[("POST", gate)] = GhApiError(422, gate)
    assert run(api, ["--dispatch"]) == 1
    assert [c[2]["inputs"]["pr"] for c in api.calls if c[0] == "POST"] == ["1", "2"]


def test_main_behind_registry_skips_release(capsys):
    s = state(
        registry=make_registry(defaults=["1.0.0", "1.2.0"]),
        default_main_version="1.1.0",
        bundles={"1.2.0": files("1.2.0")},
    )
    assert kinds(s) == [("core-pin", "1.2.0")]
    assert "behind" in capsys.readouterr().err


def test_v8_at_or_above_bundles_notice(capsys):
    assert kinds(state(main_ref="9.9.9")) == []
    assert "at or above" in capsys.readouterr().err


def test_empty_registry_content_is_named_error(capsys):
    api, _, _ = cli_api(make_registry(defaults=["1.0.0"]))
    api.responses[("GET", f"{REG}/contents/registry.yaml?ref={SHA}")] = {
        "content": "",
        "encoding": "none",
    }
    assert run(api, ["--dispatch"]) == 1
    assert "registry.yaml" in capsys.readouterr().err


def test_cli_broken_upload_asset_is_not_published(capsys):
    registry = make_registry(defaults=["1.0.0", "1.1.0"])
    broken = release("1.1.0", files("1.1.0"))
    broken["assets"][0]["state"] = "starter"
    api, _, _ = cli_api(registry, releases=[release("1.0.0", files("1.0.0")), broken])
    assert run(api) == 0
    assert json.loads(capsys.readouterr().out) == [{"kind": "bundle", "arg": "1.1.0"}]
