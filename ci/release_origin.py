"""release-origin check: a pack version's tag is a green PR merge into ``main``.

``release_origin.py --registry <registry.yaml> --pack <name> --version <v>
--exempt <release-origin-exempt.yaml>`` resolves the pack's release tag
``v<version>`` to a commit ``C`` and requires that ``C`` is the merge commit of a
merged PR into ``main`` and that ``ci.yml`` passed on ``main`` at ``C``. Versions
released before this rule are listed in the exemption file, pinned to the commit
they were released from (a moved tag is refused). Any API error fails closed.

Reads ``GITHUB_TOKEN_ORIGIN`` from the environment; exits 0 (pass) or 1.
"""

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import COMMIT, CIError, load_yaml, report  # noqa: E402
from gh_api import GhApi, GhApiError  # noqa: E402

CI_WORKFLOW_PATH = ".github/workflows/ci.yml"
TOKEN_ENV = "GITHUB_TOKEN_ORIGIN"  # noqa: S105 - the env var's name
_API_ASSET = re.compile(
    r"https://api\.github\.com/repos/(Simaptic-Labs/[A-Za-z0-9._-]+)/releases/assets/\d+"
)
_DIRECT_ASSET = re.compile(
    r"https://github\.com/(Simaptic-Labs/[A-Za-z0-9._-]+)/releases/download/v[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.tar\.gz"
)
BC_ASSET = _API_ASSET
NOT_PR_MERGE = "is not the merge of a PR into main"


@dataclass(frozen=True)
class Exemption:
    pack: str
    version: str
    commit: str


def load_exemptions(path: Path) -> list[Exemption]:
    """Read the exemption list; ValueError on a bad commit or a duplicate."""
    try:
        data = load_yaml(path)
    except CIError as e:
        raise ValueError(str(e)) from e
    entries = (data or {}).get("exempt") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"{path}: expected a top-level 'exempt' list")
    out, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: exemption {entry!r} is not a mapping")
        pack, version = str(entry.get("pack") or ""), str(entry.get("version") or "")
        commit = str(entry.get("commit") or "")
        if not pack or not version:
            raise ValueError(f"{path}: exemption {entry!r} needs pack and version")
        if not COMMIT.fullmatch(commit):
            raise ValueError(
                f"{path}: {pack} {version}: commit {commit!r} is not 40 hex chars"
            )
        if (pack, version) in seen:
            raise ValueError(f"{path}: duplicate exemption for {pack} {version}")
        seen.add((pack, version))
        out.append(Exemption(pack, version, commit))
    return out


def repo_from_tar_url(url: str) -> str:
    """``Simaptic-Labs/<repo>`` from an API asset URL or a direct download URL."""
    m = _API_ASSET.fullmatch(url or "") or _DIRECT_ASSET.fullmatch(url or "")
    if not m:
        raise ValueError(
            f"{url!r} is not a Simaptic-Labs release-asset URL"
            " (expected api.github.com/.../assets/<id>"
            " or github.com/.../releases/download/<tag>/<file>)"
        )
    return m.group(1)


def tag_commit(api: GhApi, repo: str, tag: str) -> str:
    """Commit the tag points at, dereferencing annotated tags."""
    obj = api.get(f"/repos/{repo}/git/ref/tags/{tag}")["object"]
    while obj["type"] == "tag":
        obj = api.get(f"/repos/{repo}/git/tags/{obj['sha']}")["object"]
    return obj["sha"]


def _is_merge_into_main(pulls: list[dict], commit: str) -> bool:
    return any(
        p.get("merged_at")
        and (p.get("base") or {}).get("ref") == "main"
        and p.get("merge_commit_sha") == commit
        for p in pulls
    )


def check_origin(
    api: GhApi,
    repo: str,
    pack: str,
    version: str,
    exemptions: list[Exemption],
    *,
    commit: str | None = None,
    wait_s: int = 1800,
    poll_s: int = 30,
    sleep=time.sleep,
    clock=time.monotonic,
) -> list[str]:
    """Problems with ``pack`` ``version``'s release origin; ``[]`` = pass.

    ``commit`` pins the commit to verify (the tag is not resolved); without it
    the tag ``v<version>`` is resolved once here.
    """
    who = f"{pack} {version}"
    endpoint = f"/repos/{repo}/git/ref/tags/v{version}"
    try:
        if commit is None:
            commit = tag_commit(api, repo, f"v{version}")
        for ex in exemptions:
            if (ex.pack, ex.version) == (pack, version):
                if ex.commit == commit:
                    return []
                return [
                    f"{who}: tag moved: v{version} is now {commit} but the "
                    f"exemption is for {ex.commit}"
                ]
        endpoint = f"/repos/{repo}/commits/{commit}/pulls"
        pulls = api.get_all(endpoint)
        if not _is_merge_into_main(pulls, commit):
            return [
                f"{who}: {commit} {NOT_PR_MERGE} in {repo} "
                "(released from a direct push, an unmerged PR or another branch)"
            ]
        endpoint = f"/repos/{repo}/actions/runs"
        deadline = clock() + wait_s
        while True:
            runs = api.get_all(
                endpoint,
                {"head_sha": commit, "event": "push", "branch": "main"},
                key="workflow_runs",
            )
            ci = [
                r
                for r in runs
                if r.get("path") == CI_WORKFLOW_PATH
                and r.get("event") == "push"
                and r.get("head_branch") == "main"
                and r.get("head_sha") == commit
                and (r.get("head_repository") or {}).get("full_name") == repo
            ]
            if not ci:
                return [f"{who}: no ci.yml run on main for {commit} in {repo}"]
            newest = max(
                ci, key=lambda r: (r.get("run_number") or 0, r.get("created_at") or "")
            )
            if newest.get("status") == "completed":
                break
            if clock() >= deadline:
                return [
                    f"{who}: ci.yml on main for {commit} is still running after "
                    f"{wait_s}s"
                ]
            sleep(poll_s)
        if newest.get("conclusion") != "success":
            return [
                f"{who}: {commit}: ci.yml on main: {newest.get('conclusion')} "
                f"(must be success)"
            ]
    except GhApiError as e:
        at = f" at {commit}" if commit else ""
        return [f"{who}{at}: GitHub API failed for {endpoint}: {e}"]
    return []


def _repo_for(registry_path: Path, pack: str, version: str) -> str:
    registry = load_yaml(registry_path)
    for plugin in (registry or {}).get("plugins") or []:
        if isinstance(plugin, dict) and plugin.get("name") == pack:
            for v in plugin.get("versions") or []:
                if isinstance(v, dict) and str(v.get("name")) == version:
                    return repo_from_tar_url(str(v.get("tar_url") or ""))
    raise ValueError(f"{pack} {version} is not in {registry_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument("--pack", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--exempt", required=True, type=Path)
    args = parser.parse_args(argv)
    token = os.environ.get(TOKEN_ENV)
    if not token:
        return report([f"{TOKEN_ENV} is not set"])
    try:
        repo = _repo_for(args.registry, args.pack, args.version)
        exemptions = load_exemptions(args.exempt)
    except (CIError, ValueError) as e:
        return report([str(e)])
    return report(check_origin(GhApi(token), repo, args.pack, args.version, exemptions))


if __name__ == "__main__":
    sys.exit(main())
