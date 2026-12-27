"""Pin core to a newly published bundle with one rolling PR.

    core_pin.py --ref <ref> --sha256 <hex> --simaptic-ce <simaptic-ce clone>
        [--old-registry <registry.yaml of main's ref>] --new-registry <new registry.yaml>
        --links-registry <1.x registry.yaml> --run-url <url>

Omit ``--old-registry`` on the first bundle, when main pins a ref with no published
predecessor to diff against; every pinned pack then reads as new.

Keeps branch ``bot/bundle-pin`` (from ``origin/main``) and one PR against ``main``.
The PR is never merged by a bot. Token: ``GITHUB_TOKEN_CORE``. The pure helpers
come first; the ``_``-prefixed git and API glue and ``main`` follow.
"""

import argparse
import base64
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ci"))

import yaml  # noqa: E402
from ci_common import SHA256, VERSION, version_key  # noqa: E402
from gh_api import GhApi  # noqa: E402
from release_origin import repo_from_tar_url  # noqa: E402

CORE_REPO = "Simaptic-Labs/simaptic-ce"
BASE = "main"
BRANCH = "bot/bundle-pin"
CONFIG_PATH = "server/src/simaptic/server/core/config/config_manager.py"
CHANGELOG_PATH = "CHANGELOG.md"
TOKEN_ENV = "GITHUB_TOKEN_CORE"  # noqa: S105 - the env var's name
DEFAULT_PACK = "simaptic-default"
EXACT_PIN = re.compile(r"==(\d+\.\d+\.\d+)")

_CLASS = re.compile(
    r"^class ModuleBundleConfig\b.*?(?=^class |\Z)", re.MULTILINE | re.DOTALL
)
_REF = re.compile(r'^(    ref: str = ")([^"]*)(")', re.MULTILINE)
_SHA = re.compile(r'^(    sha256: str = ")([^"]*)(")', re.MULTILINE)
_MENTION = re.compile(r"`bundle-\d+\.\d+\.\d+`")


def _sub_once(pattern: re.Pattern, repl: str, block: str, what: str) -> str:
    if len(pattern.findall(block)) != 1:
        raise ValueError(f"{what} not found exactly once in class ModuleBundleConfig")
    return pattern.sub(repl, block)


def config_ref(text: str) -> str:
    """The ``ref`` default inside ``class ModuleBundleConfig``."""
    block = _CLASS.search(text)
    found = _REF.findall(block.group(0)) if block else []
    if len(found) != 1:
        raise ValueError("ref not found exactly once in class ModuleBundleConfig")
    return found[0][1]


def rewrite_config(text: str, ref: str, sha256: str) -> str:
    """Set ref, sha256 and the docstring's bundle mention in ``ModuleBundleConfig``."""
    matches = list(_CLASS.finditer(text))
    if len(matches) != 1:
        raise ValueError("class ModuleBundleConfig not found exactly once")
    block = matches[0].group(0)
    block = _sub_once(_REF, rf"\g<1>{ref}\g<3>", block, "ref")
    block = _sub_once(_SHA, rf"\g<1>{sha256}\g<3>", block, "sha256")
    block = _sub_once(_MENTION, f"`bundle-{ref}`", block, "docstring bundle mention")
    return text[: matches[0].start()] + block + text[matches[0].end() :]


def add_changelog_line(text: str, line: str) -> str:
    """Insert ``-   <line>`` first under ``### Changed`` in ``[Unreleased]``.

    A missing ``### Changed`` is created as the section's first subsection.
    """
    start = re.search(r"^## \[Unreleased\][^\n]*\n", text, re.MULTILINE)
    if not start:
        raise ValueError("CHANGELOG has no [Unreleased] section")
    nxt = re.search(r"^## ", text[start.end() :], re.MULTILINE)
    end = start.end() + nxt.start() if nxt else len(text)
    section = text[start.end() : end]
    bullet = f"-   {line}\n"
    heading = re.search(r"^### Changed[^\n]*\n\n?", section, re.MULTILINE)
    if heading:
        section = section[: heading.end()] + bullet + section[heading.end() :]
        if not heading.group(0).endswith("\n\n"):
            section = section.replace(
                heading.group(0) + bullet, heading.group(0) + "\n" + bullet
            )
    else:
        section = "\n### Changed\n\n" + bullet + section
    return text[: start.end()] + section + text[end:]


def pin_action(
    branch_ref: str | None, main_ref: str, new_ref: str, mergeable: bool | None
) -> str:
    new = version_key(new_ref)
    if new <= version_key(main_ref):
        return "refuse"
    if branch_ref is None:
        return "open"
    branch = version_key(branch_ref)
    if new < branch:
        return "refuse"
    if new > branch:
        return "update"
    return "rebuild" if mergeable is False else "noop"


def _changes(old: dict[str, str], new: dict[str, str]) -> list[tuple[str, str, str]]:
    names = sorted(set(old) | set(new))
    return [
        (n, old.get(n, "(none)"), new.get(n, "(removed)"))
        for n in names
        if old.get(n) != new.get(n)
    ]


def changelog_line(old_pins: dict, new_pins: dict, ref: str) -> str:
    moves = ", ".join(f"{n} {o} → {v}" for n, o, v in _changes(old_pins, new_pins))
    head = f"The default module bundle is now `bundle-{ref}`"
    return f"{head}: {moves}." if moves else f"{head}."


def pr_body(
    old_pins: dict[str, str],
    new_pins: dict[str, str],
    run_url: str,
    sha256: str,
    links: dict[str, str],
) -> str:
    lines = ["Pins core to a newly published module bundle.", ""]
    for pack, old, new in _changes(old_pins, new_pins):
        link = links.get(pack)
        suffix = f" ([release]({link}))" if link else ""
        lines.append(f"-   {pack} {old} → {new}{suffix}")
    lines += ["", f"Run: {run_url}", f"registry.yaml sha256: `{sha256}`"]
    return "\n".join(lines) + "\n"


def _versions(registry: dict, name: str) -> list[dict]:
    """The ``versions`` list of plugin ``name`` (the exported schema 2 shape)."""
    for plugin in registry.get("plugins") or []:
        if isinstance(plugin, dict) and plugin.get("name") == name:
            versions = plugin.get("versions") or []
            if not isinstance(versions, list):
                raise ValueError(f"{name}: versions is not a list")
            return [v for v in versions if isinstance(v, dict)]
    return []


def default_pins(registry: dict) -> dict[str, str]:
    """``{pack: version}`` from the newest ``simaptic-default`` entry's exact pins."""
    versions = _versions(registry, DEFAULT_PACK)
    if not versions:
        raise ValueError(f"registry has no {DEFAULT_PACK} entry")
    entry = max(versions, key=lambda v: version_key(str(v.get("name"))))
    pins = {}
    for dep in entry.get("dependencies") or []:
        spec = str(dep.get("version")) if isinstance(dep, dict) else ""
        match = EXACT_PIN.fullmatch(spec)
        if not match:
            raise ValueError(
                f"{DEFAULT_PACK} {entry.get('name')}: dependency {dep!r} is not an "
                "exact ==X.Y.Z pin"
            )
        pins[dep["name"]] = match.group(1)
    return pins


def release_links(registry: dict, pins: dict[str, str]) -> dict[str, str]:
    """pack -> release page of its pinned version, from the entry's ``tar_url``.

    ``registry`` must be the published registry (``1.x``): the bundle's own
    registry.yaml has relative tar_urls that name no repository.
    """
    links = {}
    for name, version in pins.items():
        entry = next(
            (v for v in _versions(registry, name) if str(v.get("name")) == version),
            None,
        )
        if entry is None:
            continue
        try:
            repo = repo_from_tar_url(str(entry.get("tar_url") or ""))
        except ValueError:
            continue
        links[name] = f"https://github.com/{repo}/releases/tag/v{version}"
    return links


def _checked(pattern: re.Pattern, what: str):
    def check(value: str) -> str:
        if not pattern.fullmatch(value):
            raise argparse.ArgumentTypeError(f"{value!r} is not {what}")
        return value

    return check


def _run(args: list[str], *, cwd=None, env=None, check: bool = True) -> str:
    done = subprocess.run(  # noqa: S603 - fixed git argv
        args, cwd=cwd, env=env, check=check, capture_output=True, text=True
    )
    return done.stdout


def _push_env(token: str) -> dict[str, str]:
    """Command-scoped auth: no token in argv or in the clone's config."""
    cred = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        **os.environ,
        "GIT_CONFIG_COUNT": "2",
        # An empty value resets any extraheader the clone's config persisted.
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {cred}",
    }


def _show(run, simaptic_ce: str, rev: str) -> str:
    return run(["git", "-C", simaptic_ce, "show", f"{rev}:{CONFIG_PATH}"])


def _fetch(run, simaptic_ce: str, branch: str, env: dict, *, may_be_missing: bool) -> bool:
    """Fetch ``origin/<branch>``; False only when the remote has no such branch."""
    refspec = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
    try:
        run(["git", "-C", simaptic_ce, "fetch", "origin", refspec], env=env)
    except subprocess.CalledProcessError as e:
        if may_be_missing and "couldn't find remote ref" in (e.stderr or ""):
            return False
        raise
    return True


def _find_pr(api) -> dict | None:
    prs = api.get(
        f"/repos/{CORE_REPO}/pulls",
        {"head": f"Simaptic-Labs:{BRANCH}", "state": "open"},
    )
    return api.get(f"/repos/{CORE_REPO}/pulls/{prs[0]['number']}") if prs else None


def _build_branch(run, simaptic_ce: str, ref: str, sha256: str, line: str, token: str):
    with tempfile.TemporaryDirectory() as tmp:
        tree = str(Path(tmp) / "tree")
        git = ["git", "-C", tree]
        run(
            [
                "git",
                "-C",
                simaptic_ce,
                "worktree",
                "add",
                "-B",
                BRANCH,
                tree,
                f"origin/{BASE}",
            ]
        )
        try:
            cfg = Path(tree) / CONFIG_PATH
            cfg.write_text(rewrite_config(cfg.read_text(), ref, sha256))
            log = Path(tree) / CHANGELOG_PATH
            log.write_text(add_changelog_line(log.read_text(), line))
            run([*git, "add", CONFIG_PATH, CHANGELOG_PATH])
            ident = [
                "-c",
                "user.name=simaptic-pack-ci",
                "-c",
                "user.email=noreply@simaptic.ai",
            ]
            run([*git, *ident, "commit", "-m", f"Pin bundle-{ref}"])
            run(
                [*git, "push", "--force", "origin", f"{BRANCH}:{BRANCH}"],
                env=_push_env(token),
            )
        finally:
            run(
                ["git", "-C", simaptic_ce, "worktree", "remove", "--force", tree],
                check=False,
            )


def main(argv: list[str] | None = None, *, api=None, run=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ref", required=True, type=_checked(VERSION, "X.Y.Z"))
    ap.add_argument("--sha256", required=True, type=_checked(SHA256, "64 hex digits"))
    for flag in ("simaptic-ce", "new-registry", "links-registry", "run-url"):
        ap.add_argument(f"--{flag}", required=True)
    ap.add_argument(
        "--old-registry",
        help="registry.yaml of main's pinned ref; omit on the first bundle "
        "(no published predecessor to diff against)",
    )
    args = ap.parse_args(argv)
    run = run or _run
    token = os.environ.get(TOKEN_ENV, "")
    if api is None:
        if not token:
            print(f"{TOKEN_ENV} is not set", file=sys.stderr)
            return 2
        api = GhApi(token)

    env = _push_env(token)
    _fetch(run, args.simaptic_ce, BASE, env, may_be_missing=False)
    main_ref = config_ref(_show(run, args.simaptic_ce, f"origin/{BASE}"))
    has_branch = _fetch(run, args.simaptic_ce, BRANCH, env, may_be_missing=True)
    branch_ref = (
        config_ref(_show(run, args.simaptic_ce, f"origin/{BRANCH}")) if has_branch else None
    )
    pr = _find_pr(api) if branch_ref else None
    action = pin_action(branch_ref, main_ref, args.ref, pr and pr.get("mergeable"))
    if action == "noop" and pr is None:
        action = "open"  # the branch is right but its PR is missing: repair it
    if action == "refuse":
        print(
            f"refusing bundle-{args.ref}: {BASE} pins {main_ref}, "
            f"{BRANCH} pins {branch_ref}",
            file=sys.stderr,
        )
        return 1
    if action == "noop":
        print(f"{BRANCH} already pins bundle-{args.ref} and is mergeable")
        return 0

    new_registry = yaml.safe_load(Path(args.new_registry).read_text())
    links_registry = yaml.safe_load(Path(args.links_registry).read_text())
    # No predecessor on the first bundle: an empty old reads every pack as new.
    old_pins = (
        default_pins(yaml.safe_load(Path(args.old_registry).read_text()))
        if args.old_registry
        else {}
    )
    new_pins = default_pins(new_registry)
    line = changelog_line(old_pins, new_pins, args.ref)
    body = pr_body(
        old_pins,
        new_pins,
        args.run_url,
        args.sha256,
        release_links(links_registry, new_pins),
    )
    title = f"Pin bundle-{args.ref}"
    _build_branch(run, args.simaptic_ce, args.ref, args.sha256, line, token)
    if pr:
        api.patch(
            f"/repos/{CORE_REPO}/pulls/{pr['number']}", {"title": title, "body": body}
        )
    else:
        api.post(
            f"/repos/{CORE_REPO}/pulls",
            {"title": title, "head": BRANCH, "base": BASE, "body": body},
        )
    print(f"{action}: {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
