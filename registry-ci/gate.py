"""Registry bot-merge gate: decides whether the bot squash-merges a registry PR.

    gate.py --pr <n> --bot-login <login> --exempt <release-origin-exempt.yaml>
        [--ci-conclusion <c> --ci-head-sha <sha>]

Runs from the registry's default branch and reads ``8.x`` and the PR head as
data (the contents API), never as code. It fails closed: any exception or
unexpected shape is a problem, and a problem means no merge. Tokens:
``GITHUB_TOKEN_ORIGIN`` (read, origin and clones) and ``GITHUB_TOKEN_MERGE``
(write, read only when merging).
"""

import argparse
import base64
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ci"))
sys.path.insert(0, str(HERE))

import yaml  # noqa: E402
from asset_check import check_asset  # noqa: E402
from check import _index  # noqa: E402
from gh_api import GhApi  # noqa: E402
from release_origin import (  # noqa: E402
    TOKEN_ENV,
    check_origin,
    load_exemptions,
    repo_from_tar_url,
    tag_commit,
)

REGISTRY = "BC-SECURITY/Empire-Plugin-Registry-Sponsors"
BASE_REF = "8.x"
DEFAULT_PACK = "empire-default"
DEFAULT_REPO = "BC-SECURITY/empire-default"
SHA40 = re.compile(r"[0-9a-f]{40}")
CI_WORKFLOW_PATH = ".github/workflows/registry-ci.yml"
MERGE_TOKEN_ENV = "GITHUB_TOKEN_MERGE"  # noqa: S105 - the env var's name
EXACT = "=="

Check = Callable[[str, str, dict], list[str]]


@dataclass
class PrFacts:
    number: int
    author: str
    head_ref: str
    base_ref: str
    head_sha: str
    files: list[str]
    ci_conclusion: str
    ci_head_sha: str
    head_repo: str
    statuses: list[str]


def added_versions(base: dict, head: dict) -> list[tuple[str, str, dict]]:
    """Versions in ``head`` that ``base`` lacks, as (pack, version, entry)."""
    old = _index(base)
    return [
        (pack, version, entry)
        for pack, versions in _index(head).items()
        for version, entry in versions.items()
        if version not in old.get(pack, {})
    ]


def _immutability(base: dict, head: dict) -> list[str]:
    new = _index(head)
    problems = []
    for pack, versions in _index(base).items():
        for version, entry in versions.items():
            now = new.get(pack, {}).get(version)
            if now is None:
                problems.append(f"PR removes {pack} {version}")
            elif now != entry:
                problems.append(f"PR changes existing version {pack} {version}")
    return problems


def _default_problems(version: str, entry: dict, base_index: dict) -> list[str]:
    """A bare metapackage whose pins all name versions present in ``base``."""
    label = f"{DEFAULT_PACK} {version}"
    deps = entry.get("dependencies")
    if not isinstance(deps, list) or not deps:
        return [f"{label}: no dependencies"]
    problems = []
    if entry.get("contents"):
        problems.append(f"{label}: a metapackage has no contents")
    for dep in deps:
        spec = str(dep.get("version") or "") if isinstance(dep, dict) else ""
        if not spec.startswith(EXACT) or spec[len(EXACT) :] == "" or "," in spec:
            problems.append(f"{label}: dependency {dep!r} is not an exact pin")
            continue
        if dep.get("registry"):
            problems.append(f"{label}: dependency {dep.get('name')} sets registry")
        name, pinned = dep.get("name"), spec[len(EXACT) :]
        if pinned not in base_index.get(name, {}):
            problems.append(f"{label}: pin {name} {pinned} is not in {BASE_REF}")
    return problems


def _call(check: Check, pack: str, version: str, entry: dict, what: str) -> list[str]:
    try:
        return list(check(pack, version, entry))
    except Exception as e:  # noqa: BLE001 - an exception must never read as a pass
        return [f"{what} check for {pack} {version} raised {type(e).__name__}: {e}"]


def _version_problems(
    pack: str,
    version: str,
    entry: dict,
    base_index: dict,
    origin: Check,
    asset: Check,
) -> list[str]:
    try:
        repo = repo_from_tar_url(str(entry.get("tar_url")))
    except ValueError as e:
        return [str(e)]
    if pack == DEFAULT_PACK:
        if repo != DEFAULT_REPO:
            return [f"tar_url is in {repo}, not {DEFAULT_REPO}"]
        found = _default_problems(version, entry, base_index)
        return found or _call(asset, pack, version, entry, "asset")
    if pack not in base_index:
        return ["new pack: left for a human"]
    known = set()
    for old in base_index[pack].values():
        try:
            known.add(repo_from_tar_url(str(old.get("tar_url"))))
        except ValueError as e:
            return [f"existing entry has a bad tar_url: {e}"]
    if len(known) != 1:
        return [f"existing versions disagree on the repo: {sorted(known)}"]
    if repo not in known:
        return [f"tar_url is in {repo}, existing versions are in {sorted(known)[0]}"]
    return _call(origin, pack, version, entry, "origin") or _call(
        asset, pack, version, entry, "asset"
    )


def gate_problems(
    facts: PrFacts,
    base: dict,
    head: dict,
    bot_login: str,
    origin: Check,
    asset: Check,
) -> list[str]:
    """Every reason not to merge; empty means merge."""
    problems = []
    if facts.author != bot_login or not facts.head_ref.startswith("pack/"):
        problems.append(
            f"author {facts.author!r} on {facts.head_ref!r}: need {bot_login} on pack/*"
        )
    if facts.base_ref != BASE_REF:
        problems.append(f"base is {facts.base_ref!r}, not {BASE_REF}")
    if facts.head_repo != REGISTRY:
        problems.append(f"head repository is {facts.head_repo!r}, not {REGISTRY}")
    if facts.statuses != ["modified"]:
        problems.append(f"registry.yaml status is {facts.statuses}, not modified")
    if facts.files != ["registry.yaml"]:
        problems.append(f"files changed are {facts.files}, not only registry.yaml")
    if facts.ci_conclusion != "success" or facts.ci_head_sha != facts.head_sha:
        problems.append(
            f"CI is {facts.ci_conclusion!r} for {facts.ci_head_sha}, "
            f"need success for head {facts.head_sha}"
        )
    try:
        problems += _immutability(base, head)
        added = added_versions(base, head)
        base_index = _index(base)
    except Exception as e:  # noqa: BLE001 - unexpected shape fails closed
        return [*problems, f"registry has an unexpected shape: {e!r}"]
    if not added:
        problems.append("PR adds no version")
    for pack, version, entry in added:
        found = _version_problems(pack, version, entry, base_index, origin, asset)
        problems += [f"{pack} {version}: {p}" for p in found]
    return problems


# --- CLI: thin glue over the API and git; tests mock both. ------------------


def _clone_env(token: str) -> dict[str, str]:
    """Command-scoped auth: no token in argv or in the clone's config."""
    cred = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    clean = {
        k: v for k, v in os.environ.items() if k not in (TOKEN_ENV, MERGE_TOKEN_ENV)
    }
    return {
        **clean,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {cred}",
    }


def _run(args: list[str], *, env=None) -> str:
    done = subprocess.run(  # noqa: S603 - fixed git argv
        args, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


def _origin_api() -> GhApi:
    token = os.environ.get(TOKEN_ENV, "")
    if not token:
        raise RuntimeError(f"{TOKEN_ENV} is not set")
    return GhApi(token)


def _merge_api() -> GhApi:
    token = os.environ.get(MERGE_TOKEN_ENV, "")
    if not token:
        raise RuntimeError(f"{MERGE_TOKEN_ENV} is not set")
    return GhApi(token)


def _require_sha(sha: str) -> None:
    if not SHA40.fullmatch(str(sha)):
        raise ValueError(f"{sha!r} is not a 40-hex commit")


def _make_checks(api: GhApi, exemptions, run=_run) -> tuple[Check, Check]:
    """Origin and asset callbacks that share one tag-to-commit resolution.

    The origin check resolves ``v<version>`` to a commit, and re-resolves it
    after the (long) check; the asset check then fetches exactly that commit,
    so a moved tag or a same-named branch cannot swap what was verified.
    """
    env = _clone_env(os.environ.get(TOKEN_ENV, ""))
    pinned: dict[tuple[str, str], str] = {}

    def origin(pack: str, version: str, entry: dict) -> list[str]:
        repo = repo_from_tar_url(str(entry["tar_url"]))
        sha = tag_commit(api, repo, f"v{version}")
        _require_sha(sha)
        problems = check_origin(api, repo, pack, version, exemptions, commit=sha)
        pinned[(pack, version)] = sha
        if tag_commit(api, repo, f"v{version}") != sha:
            problems.append(f"tag v{version} moved during check")
        return problems

    def asset(pack: str, version: str, entry: dict) -> list[str]:
        repo = repo_from_tar_url(str(entry["tar_url"]))
        sha = pinned.get((pack, version)) or tag_commit(api, repo, f"v{version}")
        _require_sha(sha)
        with tempfile.TemporaryDirectory(prefix="gate-") as tmp:
            dest = Path(tmp) / "pack"
            run(["git", "init", "--quiet", str(dest)], env=env)
            run(
                ["git", "-C", str(dest), "fetch", "--quiet", "--depth", "1"]
                + [f"https://github.com/{repo}", sha],
                env=env,
            )
            run(["git", "-C", str(dest), "tag", f"v{version}", sha], env=env)
            return check_asset(entry, pack, version, dest, api.download)

    return origin, asset


def _registry_at(api, ref: str) -> dict:
    doc = api.get(f"/repos/{REGISTRY}/contents/registry.yaml", {"ref": ref})
    if not isinstance(doc, dict) or doc.get("encoding") != "base64":
        raise ValueError(f"unexpected contents response for {ref}")
    data = yaml.safe_load(base64.b64decode(doc["content"]))
    if not isinstance(data, dict):
        raise ValueError(f"registry at {ref} is not a mapping")
    return data


def _ci_run(api, head_sha: str) -> tuple[str, str]:
    """(conclusion, head_sha) of the newest Registry CI run for this head."""
    runs = api.get_all(
        f"/repos/{REGISTRY}/actions/runs",
        {"head_sha": head_sha, "event": "pull_request"},
        key="workflow_runs",
    )
    runs = [
        r
        for r in runs
        if r.get("path") == CI_WORKFLOW_PATH
        and (r.get("head_repository") or {}).get("full_name") == REGISTRY
        and r.get("head_sha") == head_sha
    ]
    if not runs:
        return "none", head_sha
    latest = max(runs, key=lambda r: r.get("created_at") or "")
    return str(latest.get("conclusion")), head_sha


def gather_facts(api, number: int, ci: tuple[str, str] | None) -> PrFacts:
    pr = api.get(f"/repos/{REGISTRY}/pulls/{number}")
    files = api.get_all(f"/repos/{REGISTRY}/pulls/{number}/files")
    head_sha = pr["head"]["sha"]
    conclusion, ci_sha = ci or _ci_run(api, head_sha)
    return PrFacts(
        number=number,
        author=pr["user"]["login"],
        head_ref=pr["head"]["ref"],
        base_ref=pr["base"]["ref"],
        head_sha=head_sha,
        files=[f["filename"] for f in files],
        head_repo=((pr["head"].get("repo") or {}).get("full_name")) or "",
        statuses=[f["status"] for f in files],
        ci_conclusion=conclusion,
        ci_head_sha=ci_sha,
    )


def decide(args) -> tuple[list[str], PrFacts | None]:
    """All problems, fail-closed: any exception becomes one."""
    facts = None
    try:
        api = _origin_api()
        ci = (
            (args.ci_conclusion, args.ci_head_sha)
            if args.ci_conclusion and args.ci_head_sha
            else None
        )
        facts = gather_facts(api, args.pr, ci)
        base = _registry_at(api, BASE_REF)
        head = _registry_at(api, facts.head_sha)
        origin, asset = _make_checks(api, load_exemptions(Path(args.exempt)))
        return gate_problems(facts, base, head, args.bot_login, origin, asset), facts
    except Exception as e:  # noqa: BLE001 - fail closed
        return [f"gate failed: {type(e).__name__}: {e}"], facts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--bot-login", required=True)
    ap.add_argument("--exempt", required=True)
    ap.add_argument("--ci-conclusion")
    ap.add_argument("--ci-head-sha")
    args = ap.parse_args(argv)
    problems, facts = decide(args)
    if problems or facts is None:
        for p in problems:
            print(f"refuse: {p}", file=sys.stderr)
        return 1
    try:
        _merge_api().put(
            f"/repos/{REGISTRY}/pulls/{facts.number}/merge",
            {"merge_method": "squash", "sha": facts.head_sha},
        )
    except Exception as e:  # noqa: BLE001
        print(f"refuse: merge failed: {e}", file=sys.stderr)
        return 1
    print(f"merged PR #{facts.number} at {facts.head_sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
