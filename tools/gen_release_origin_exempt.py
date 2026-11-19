"""Generate ``release-origin-exempt.yaml``: versions released before the rule.

``gen_release_origin_exempt.py --registry <registry.yaml> --out <file>`` runs the
release-origin check over every content-pack version in the registry (every
plugin except ``empire-default``). Versions that fail *only* because their tag
is not the merge of a PR into ``main`` are listed with their tag commit. Any
other failure (missing tag, red CI, API error) is printed and not exempted.

Read-only: GET calls only. Reads ``GITHUB_TOKEN_ORIGIN``. Exit 1 if any
version failed for another reason (the file is still written).
"""

import argparse
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

from ci_common import CIError, load_yaml  # noqa: E402
from gh_api import GhApi, GhApiError  # noqa: E402
from release_origin import (  # noqa: E402
    NOT_PR_MERGE,
    TOKEN_ENV,
    Exemption,
    check_origin,
    repo_from_tar_url,
    tag_commit,
)

BUNDLE_PLUGIN = "empire-default"


def failing_versions(
    api,
    registry: dict,
    exemptions: list[Exemption] | None = None,
    *,
    errors: list[str] | None = None,
    wait_s: int = 1800,
) -> list[Exemption]:
    """Content-pack versions that fail only as non-PR-merges, with tag commits.

    Other failures are appended to ``errors`` (when given) and not exempted.
    """
    out: list[Exemption] = []
    errs = errors if errors is not None else []
    for plugin in (registry or {}).get("plugins") or []:
        pack = plugin.get("name")
        if pack == BUNDLE_PLUGIN:
            continue
        for v in plugin.get("versions") or []:
            version = str(v.get("name"))
            try:
                repo = repo_from_tar_url(str(v.get("tar_url") or ""))
            except ValueError as e:
                errs.append(f"{pack} {version}: {e}")
                continue
            problems = check_origin(
                api, repo, pack, version, exemptions or [], wait_s=wait_s
            )
            if not problems:
                continue
            if len(problems) == 1 and NOT_PR_MERGE in problems[0]:
                try:
                    commit = tag_commit(api, repo, f"v{version}")
                except GhApiError as e:
                    errs.append(f"{pack} {version}: {e}")
                    continue
                out.append(Exemption(pack, version, commit))
            else:
                errs.extend(problems)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--wait", type=int, default=0, help="seconds to wait for CI")
    args = parser.parse_args(argv)
    token = os.environ.get(TOKEN_ENV)
    if not token:
        print(f"{TOKEN_ENV} is not set", file=sys.stderr)
        return 1
    try:
        registry = load_yaml(args.registry)
    except CIError as e:
        print(str(e), file=sys.stderr)
        return 1
    errors: list[str] = []
    exempt = failing_versions(GhApi(token), registry, errors=errors, wait_s=args.wait)
    data = {
        "exempt": [
            {"pack": e.pack, "version": e.version, "commit": e.commit} for e in exempt
        ]
    }
    args.out.write_text(yaml.safe_dump(data, sort_keys=False))
    for e in exempt:
        print(f"exempt: {e.pack} {e.version} {e.commit}")
    for msg in errors:
        print(f"ERROR: {msg}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
