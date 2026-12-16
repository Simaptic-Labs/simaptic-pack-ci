"""Publish a cut bundle as ``bundle-<ref>`` on the release repo, idempotently.

    publish.py --out <dir> --ref <ref> [--repo Simaptic-Labs/simaptic-module-bundle]

Reads the files ``cut.py`` wrote to ``<dir>/<ref>/``. Token: ``GITHUB_TOKEN_PUBLISH``.
A published ref is never rebuilt: an asset with a differing digest is a conflict
and nothing is uploaded. ``handoff.yaml`` stays local.
"""

import argparse
import hashlib
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ci"))

from gh_api import GhApi, GhApiError  # noqa: E402

RELEASE_REPO = "Simaptic-Labs/simaptic-module-bundle"
ASSET = "simaptic-module-bundle-{ref}.tar.gz"
TOKEN_ENV = "GITHUB_TOKEN_PUBLISH"  # noqa: S105 - the env var's name
BRANCH = "main"


def PUBLISHED_FILES(ref: str) -> list[str]:  # noqa: N802 - the plan's name
    """The assets of a hand-made release; ``handoff.yaml`` is never uploaded."""
    return [ASSET.format(ref=ref), "registry.yaml.sha256", "SHA256SUMS"]


@dataclass
class PublishPlan:
    create_release: bool
    upload: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)


def plan_publish(
    existing: dict[str, str] | None, cut_files: dict[str, str]
) -> PublishPlan:
    if existing is None:
        return PublishPlan(True, list(cut_files), [])
    upload = [n for n in cut_files if n not in existing]
    conflicts = [n for n in cut_files if n in existing and existing[n] != cut_files[n]]
    return PublishPlan(False, upload, conflicts)


def get_release(api, repo: str, ref: str) -> dict | None:
    """The release for ``bundle-<ref>``; ``None`` only on a 404."""
    try:
        return api.get(f"/repos/{repo}/releases/tags/bundle-{ref}")
    except GhApiError as e:
        if e.status == 404:
            return None
        raise


def asset_digests(api, release: dict) -> dict[str, str]:
    """name -> sha256. A repeated name maps to a marker that equals no digest.

    An asset whose upload broke (state other than ``uploaded``) can be neither
    re-uploaded under its name nor trusted, so it is refused for a human to
    delete."""
    out: dict[str, str] = {}
    for asset in release.get("assets", []):
        name, digest = asset["name"], asset.get("digest")
        state = asset.get("state", "uploaded")
        if state != "uploaded":
            raise GhApiError(
                0,
                asset.get("url", name),
                f"{name} is in state {state!r}; delete the asset and re-run publish",
            )
        if digest and digest.startswith("sha256:"):
            value = digest.removeprefix("sha256:")
        else:
            value = hashlib.sha256(api.download(asset["url"])).hexdigest()
        out[name] = f"duplicate:{out[name]},{value}" if name in out else value
    return out


def existing_assets(api, repo: str, ref: str) -> dict[str, str] | None:
    release = get_release(api, repo, ref)
    return None if release is None else asset_digests(api, release)


def publish(api, repo: str, ref: str, out_dir: Path) -> int:
    src = out_dir / ref
    names = PUBLISHED_FILES(ref)
    missing = [n for n in names if not (src / n).is_file()]
    if missing:
        print(f"error: missing from {src}: {', '.join(missing)}", file=sys.stderr)
        return 1
    data = {n: (src / n).read_bytes() for n in names}
    local = {n: hashlib.sha256(b).hexdigest() for n, b in data.items()}

    existing = existing_assets(api, repo, ref)
    if existing is None:
        tag = f"bundle-{ref}"
        clash = [
            r
            for r in api.get_all(f"/repos/{repo}/releases")
            if r.get("tag_name") == tag
        ]
        if clash:
            kind = "draft release" if clash[0].get("draft") else "release"
            print(
                f"refusing: a {kind} for {tag} already exists but is not visible by tag"
            )
            return 1
    plan = plan_publish(existing, local)
    if plan.conflicts:
        for name in plan.conflicts:
            print(f"conflict: {name} differs from the published bundle-{ref}")
        print("refusing: a published bundle ref is never rebuilt")
        return 1
    release = None
    if plan.create_release:
        release = api.post(
            f"/repos/{repo}/releases",
            {
                "tag_name": f"bundle-{ref}",
                "name": f"simaptic-module-bundle {ref}",
                "target_commitish": BRANCH,
                "draft": False,
                "prerelease": False,
            },
        )
        print(f"created release bundle-{ref}")
    if plan.upload and release is None:
        release = get_release(api, repo, ref)
    for name in plan.upload:
        ctype = "application/gzip" if name.endswith(".tar.gz") else "text/plain"
        api.upload(release["upload_url"], name, data[name], ctype)
        print(f"uploaded {name}")
    if not plan.create_release and not plan.upload:
        print(f"bundle-{ref} already published and identical")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--repo", default=RELEASE_REPO)
    args = parser.parse_args(argv)
    token = os.environ.get(TOKEN_ENV)
    if not token:
        print(f"error: {TOKEN_ENV} is not set", file=sys.stderr)
        return 1
    try:
        return publish(GhApi(token), args.repo, args.ref, args.out.resolve())
    except GhApiError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
