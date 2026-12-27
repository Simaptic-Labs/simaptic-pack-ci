"""State-based reconcile: what is out of step between registry, packs and core.

    reconcile.py --bot-login <login> [--dispatch]

Runs from the registry's default branch. Gathers the state with read-only
calls, prints the actions as JSON and, with ``--dispatch``, performs them as
``workflow_dispatch`` calls. The first applicable step of bump, release,
bundle and core pin is emitted (each depends on the one before it), plus one
``regate`` per bot PR open for more than 30 minutes, which is how an approved PR
gets merged: the gate decides again, so a regate is always safe. The chain fails
closed: on a read error, when ``default-set.yaml`` names a pack the registry cannot
satisfy, or when the open ``simaptic-default`` release PR is in conflict, none of
its steps is dispatched and the exit code is 1. The regates still are, unless the
list of PRs itself could not be read. An
open ``bot/bundle-pin`` PR that GitHub reports unmergeable gets core-pin
dispatched again (core_pin.py rebuilds it). Tokens: ``GITHUB_TOKEN_READ`` and,
for ``--dispatch``, ``GITHUB_TOKEN_DISPATCH``.
"""

import argparse
import base64
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
for sub in ("ci", "bundle"):
    sys.path.insert(0, str(HERE.parent / sub))

import cut  # noqa: E402
import yaml  # noqa: E402
from ci_common import CIError, version_key  # noqa: E402
from core_pin import BASE as CORE_BASE  # noqa: E402
from core_pin import BRANCH as PIN_BRANCH  # noqa: E402
from core_pin import CONFIG_PATH, config_ref  # noqa: E402
from core_pin import CORE_REPO as CORE  # noqa: E402
from default_bump import default_pins  # noqa: E402
from gh_api import GhApi, GhApiError  # noqa: E402
from publish import PUBLISHED_FILES  # noqa: E402
from selection import select  # noqa: E402

REGISTRY = "Simaptic-Labs/simaptic-plugin-registry"
DEFAULT_REPO = "Simaptic-Labs/simaptic-default"
PACK_CI = "Simaptic-Labs/simaptic-pack-ci"
BUNDLES = "Simaptic-Labs/simaptic-module-bundle"
NOT_FOUND = 404
# Registry CI starts the gate itself when it finishes; leave a new PR to it.
STALE = timedelta(minutes=30)
READ_ENV = "GITHUB_TOKEN_READ"
DISPATCH_ENV = "GITHUB_TOKEN_DISPATCH"
_BUNDLE_TAG = re.compile(r"bundle-(\d+\.\d+\.\d+)")


@dataclass
class State:
    registry: dict
    default_set: dict
    default_main_pins: dict[str, str]
    default_main_version: str
    bump_prs: dict[str, str]
    open_registry_prs: list[tuple[int, str, datetime]]
    bundles: dict[str, set[str]]
    main_ref: str
    bundle_pin_ref: str | None
    # The open bot/bundle-pin PR's ``mergeable``: None when there is no PR or
    # GitHub has not computed it yet (neither is a reason to rebuild).
    bundle_pin_mergeable: bool | None = None
    default_release_conflicts: bool = False


@dataclass(frozen=True)
class Action:
    kind: str
    arg: str = ""


def _bump_needed(state: State) -> bool:
    selection = select(state.registry, state.default_set, state.default_main_pins)
    if any(state.default_main_pins.get(n) != v for n, v in selection.pins.items()):
        return True
    if any(n not in selection.pins for n in state.default_main_pins):
        return True  # a pack left default-set.yaml: the bump drops its pin
    if state.bump_prs.get("bot/routine-bump") == "open":
        return True  # nothing is left for that PR to move: the bump closes it
    return any(
        f"bot/major-{pack}-{version_key(version)[0]}" not in state.bump_prs
        for pack, version in selection.majors.items()
    )


def _complete(state: State) -> list[str]:
    return [
        ref
        for ref, names in state.bundles.items()
        if set(PUBLISHED_FILES(ref)) <= names
    ]


def _notice(message: str) -> None:
    print(f"notice: {message}", file=sys.stderr)


def _default_releases(prs: list[tuple[int, str, datetime]]) -> list[int]:
    return [n for n, head, _ in prs if head.startswith(f"pack/{cut.DEFAULT_PACK}-")]


def _chain(state: State) -> list[Action]:
    """The one step of bump, release-default, bundle, core-pin that applies."""
    latest = cut.latest_default(state.registry)
    if latest is None:
        _notice(f"no {cut.DEFAULT_PACK} in the registry's 1.x")
    main_version = state.default_main_version
    if state.default_release_conflicts:
        raise ValueError(
            f"the open {cut.DEFAULT_PACK} registry PR is in conflict and cannot "
            "merge; close it, and the next run opens a new one"
        )
    if _default_releases(state.open_registry_prs):
        # A second one would conflict with it as soon as it merges.
        _notice(
            f"a {cut.DEFAULT_PACK} release is open; no further step runs until "
            "its registry PR is merged or closed"
        )
        return []
    if _bump_needed(state):
        return [Action("bump")]
    if latest is None or version_key(main_version) > version_key(latest[0]):
        return [Action("release-default")]
    if version_key(main_version) < version_key(latest[0]):
        _notice(
            f"{cut.DEFAULT_PACK} main is {main_version}, behind the registry's "
            f"{latest[0]}; not releasing"
        )
    if not set(PUBLISHED_FILES(latest[0])) <= state.bundles.get(latest[0], set()):
        return [Action("bundle", latest[0])]
    complete = _complete(state)
    newest = max(complete, key=version_key) if complete else None
    if newest is None or version_key(newest) <= version_key(state.main_ref):
        _notice(f"core pins {state.main_ref}, at or above every complete bundle")
        return []
    if newest == state.bundle_pin_ref and state.bundle_pin_mergeable is not False:
        return []
    return [Action("core-pin", newest)]


def _regates(prs: list[tuple[int, str, datetime]], now: datetime) -> list[Action]:
    return [
        Action("regate", str(number))
        for number, _, created in prs
        if now - created > STALE
    ]


def decide(
    state: State, now: datetime, errors: list[str] | None = None
) -> list[Action]:
    """The actions; a chain error is appended to ``errors`` (the regates still
    go out, and ``main`` exits 1)."""
    try:
        actions = _chain(state)
    except (ValueError, CIError, KeyError, TypeError) as e:
        _notice(f"{e}; skipping bump/release/bundle/core-pin")
        if errors is not None:
            errors.append(str(e))
        actions = []
    return actions + _regates(state.open_registry_prs, now)


def _contents(api, repo: str, path: str, ref: str) -> str:
    body = api.get(f"/repos/{repo}/contents/{path}?ref={ref}")
    if not isinstance(body, dict) or not body.get("content"):
        raise ValueError(f"{repo}/{path}@{ref}: contents response has no content")
    return base64.b64decode(body["content"]).decode()


def _core_ref(api, ref: str) -> str | None:
    try:
        return config_ref(_contents(api, CORE, CONFIG_PATH, ref))
    except GhApiError as e:
        if e.status == NOT_FOUND and ref == PIN_BRANCH:
            return None
        raise


def _pin_pr_mergeable(api) -> bool | None:
    """``mergeable`` of the open ``bot/bundle-pin`` PR on core (None: no PR)."""
    prs = api.get_all(
        f"/repos/{CORE}/pulls",
        {"head": f"Simaptic-Labs:{PIN_BRANCH}", "state": "open"},
    )
    if not prs:
        return None
    return api.get(f"/repos/{CORE}/pulls/{prs[0]['number']}").get("mergeable")


def _bump_prs(api) -> dict[str, str]:
    """The state of each ``bot/`` branch's PR: open if any is, else the newest's."""
    out = {}
    for pr in api.get_all(f"/repos/{DEFAULT_REPO}/pulls", {"state": "all"}):
        head = pr["head"]["ref"]
        # A fork (null once deleted) can use the same branch name.
        repo = (pr["head"].get("repo") or {}).get("full_name")
        if repo != DEFAULT_REPO or not head.startswith("bot/"):
            continue
        if pr.get("state") != "closed":
            out[head] = "open"
        else:  # listed newest first
            out.setdefault(head, "merged" if pr.get("merged_at") else "closed")
    return out


def _bot_prs(api, bot_login: str) -> list[tuple[int, str, datetime]]:
    prs = api.get_all(f"/repos/{REGISTRY}/pulls", {"state": "open", "base": "1.x"})
    return [
        (pr["number"], pr["head"]["ref"], datetime.fromisoformat(pr["created_at"]))
        for pr in prs
        if pr["user"]["login"] == bot_login and pr["head"]["ref"].startswith("pack/")
    ]


def _bundles(api) -> dict[str, set[str]]:
    out = {}
    for rel in api.get_all(f"/repos/{BUNDLES}/releases"):
        match = _BUNDLE_TAG.fullmatch(rel.get("tag_name") or "")
        if match and not rel.get("draft"):
            # An upload that broke leaves the asset listed in state "starter":
            # it is not published, so the bundle stays incomplete.
            out[match.group(1)] = {
                a["name"]
                for a in rel.get("assets") or []
                if a.get("state", "uploaded") == "uploaded"
            }
    return out


def gather(api, open_prs: list[tuple[int, str, datetime]]) -> tuple[State, str]:
    """The state and the registry's ``1.x`` HEAD sha."""
    sha = api.get(f"/repos/{REGISTRY}/commits/1.x")["sha"]
    plugin = yaml.safe_load(_contents(api, DEFAULT_REPO, "pack/plugin.yaml", "main"))
    pin_ref = _core_ref(api, PIN_BRANCH)
    state = State(
        registry=yaml.safe_load(_contents(api, REGISTRY, "registry.yaml", sha)),
        default_set=yaml.safe_load(
            _contents(api, DEFAULT_REPO, "default-set.yaml", "main")
        ),
        default_main_pins=default_pins(plugin),
        default_main_version=str(plugin["version"]),
        bump_prs=_bump_prs(api),
        open_registry_prs=open_prs,
        bundles=_bundles(api),
        main_ref=_core_ref(api, CORE_BASE),
        bundle_pin_ref=pin_ref,
        bundle_pin_mergeable=None if pin_ref is None else _pin_pr_mergeable(api),
        default_release_conflicts=any(
            api.get(f"/repos/{REGISTRY}/pulls/{n}").get("mergeable") is False
            for n in _default_releases(open_prs)
        ),
    )
    return state, sha


def _dispatch(api, action: Action, sha: str) -> None:
    def post(repo: str, workflow: str, body: dict) -> None:
        api.post(f"/repos/{repo}/actions/workflows/{workflow}/dispatches", body)

    ref = {"ref": "main"}
    if action.kind == "bump":
        post(DEFAULT_REPO, "bump.yml", ref)
    elif action.kind == "release-default":
        post(DEFAULT_REPO, "release.yml", ref)
    elif action.kind == "bundle":
        inputs = {"registry-ref": sha, "simaptic-ref": CORE_BASE, "publish": "true"}
        post(PACK_CI, "bundle.yml", {**ref, "inputs": inputs})
    elif action.kind == "core-pin":
        inputs = {"registry-ref": sha, "core-pin-only": action.arg}
        post(PACK_CI, "bundle.yml", {**ref, "inputs": inputs})
    elif action.kind == "regate":
        post(REGISTRY, "gate.yml", {**ref, "inputs": {"pr": action.arg}})
    else:
        raise ValueError(f"unknown action {action.kind!r}")


def main(
    argv: list[str] | None = None, *, read_api=None, dispatch_api=None, now=None
) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bot-login", required=True)
    ap.add_argument("--dispatch", action="store_true")
    args = ap.parse_args(argv)
    if read_api is None:
        token = os.environ.get(READ_ENV, "")
        if not token:
            print(f"{READ_ENV} is not set", file=sys.stderr)
            return 2
        read_api = GhApi(token)
    if args.dispatch and dispatch_api is None:
        token = os.environ.get(DISPATCH_ENV, "")
        if not token:
            print(f"{DISPATCH_ENV} is not set", file=sys.stderr)
            return 2
        dispatch_api = GhApi(token)
    errors: list[str] = []
    now = now or datetime.now(UTC)
    try:
        open_prs = _bot_prs(read_api, args.bot_login)
    except Exception as e:
        print(f"reconcile failed: {e}", file=sys.stderr)
        return 1
    try:
        state, sha = gather(read_api, open_prs)
        actions = decide(state, now, errors)
    except Exception as e:  # the chain fails closed; the regates do not need it
        errors.append(str(e))
        actions, sha = _regates(open_prs, now), ""
    print(json.dumps([asdict(a) for a in actions]))
    failed = bool(errors)
    if args.dispatch:
        for action in actions:
            try:
                _dispatch(dispatch_api, action, sha)
            except GhApiError as e:
                print(f"dispatch {action.kind} failed: {e}", file=sys.stderr)
                failed = True
    for e in errors:
        print(f"reconcile: chain stopped: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
