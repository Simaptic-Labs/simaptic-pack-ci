"""Bump ``empire-default``: the routine in-major bump and major PRs.

    default_bump.py routine --repo <empire-default dir> --registry <file>
        [--links <json>]
    default_bump.py majors --repo <dir> --registry <file> --prs <json>
    default_bump.py apply-major --repo <dir> --registry <file> --pack <p> --major <N>

``--links`` is a JSON object ``{pack: url}``; ``--prs`` is a JSON object
``{branch: "open" | "closed" | "merged"}``. The routine and ``apply-major``
write ``pack/plugin.yaml`` and ``CHANGELOG.md`` under ``--repo`` and print
``version=<v>``; the routine prints ``unchanged`` when nothing moves. A major
pin is only ever applied on a human-merged PR, never by the routine.

``plugin.yaml`` is edited textually (the ``version:`` line, the pin
``version:`` values, appended pins and the blocks of removed pins), so quoting,
key order and comments stay as written. The routine drops the pin of a pack
that is no longer in ``default-set.yaml``.
"""

import argparse
import copy
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml
from ci_common import CIError, version_key
from selection import Selection, bump_version, select

PLUGIN_PATH = "pack/plugin.yaml"
CHANGELOG_PATH = "CHANGELOG.md"
DEFAULT_SET_PATH = "default-set.yaml"
SKIP_STATES = {"closed", "merged"}
_PIN = re.compile(r"==(\d+\.\d+\.\d+)\s*")
_SECTION = re.compile(r"^## \[", re.MULTILINE)


@dataclass
class MajorPr:
    pack: str
    major: int
    version: str
    branch: str


def default_pins(plugin: dict) -> dict[str, str]:
    pins = {}
    for dep in plugin.get("dependencies") or []:
        match = _PIN.fullmatch(str(dep.get("version") or ""))
        if match:
            pins[dep["name"]] = match.group(1)
    return pins


def _with_pins(
    plugin: dict,
    new_pins: dict[str, str],
    version: str,
    removed: frozenset = frozenset(),
) -> dict:
    """Copy of ``plugin`` at ``version`` with ``new_pins`` applied in place.
    A pack with no dependency entry yet is appended; ``removed`` packs' entries
    are dropped."""
    out = copy.deepcopy(plugin)
    out["version"] = version
    out["dependencies"] = [
        d for d in out.get("dependencies") or [] if d.get("name") not in removed
    ]
    deps = out["dependencies"]
    known = {d["name"]: d for d in deps}
    for name, pin in new_pins.items():
        if name in known:
            known[name]["version"] = f"=={pin}"
        else:
            deps.append({"name": name, "version": f"=={pin}"})
    return out


def _changelog(
    changelog: str,
    version: str,
    old_pins: dict[str, str],
    new_pins: dict[str, str],
    links: dict[str, str],
) -> str:
    bullets = []
    for name, pin in new_pins.items():
        if old_pins.get(name) == pin:
            continue
        link = f" ({links[name]})" if links.get(name) else ""
        if name in old_pins:
            text = f"`{name}` `=={old_pins[name]}` to `=={pin}`"
        else:
            text = f"`{name}` added at `=={pin}`"
        bullets.append(f"- {text}{link}.\n")
    for name in old_pins:
        if name not in new_pins:
            bullets.append(f"- `{name}` removed.\n")
    section = f"## [{version}]\n\n### Changed\n\n{''.join(bullets)}\n"
    match = _SECTION.search(changelog)
    if not match:
        return changelog.rstrip("\n") + "\n\n" + section.rstrip("\n") + "\n"
    return changelog[: match.start()] + section + changelog[match.start() :]


def routine_bump(
    plugin: dict,
    changelog: str,
    registry: dict,
    default_set: dict,
    links: dict[str, str],
) -> tuple[dict, str, str] | None:
    """Move every default-set pin to the newest in-major version the
    dependencies allow. None when the pins do not change."""
    old_pins = default_pins(plugin)
    selection = select(registry, default_set, old_pins)
    new_pins = selection.pins
    removed = frozenset(n for n in old_pins if n not in new_pins)
    if not removed and all(old_pins.get(n) == v for n, v in new_pins.items()):
        return None
    version = bump_version(plugin["version"], old_pins, new_pins)
    return (
        _with_pins(plugin, new_pins, version, removed),
        _changelog(changelog, version, old_pins, new_pins, links),
        version,
    )


def major_prs(selection: Selection, prs: dict[str, str]) -> list[MajorPr]:
    """The major PRs to open or update. A closed (declined) or merged branch
    is left alone; an open one is refreshed to the newest version of N."""
    out = []
    for pack, version in selection.majors.items():
        major = version_key(version)[0]
        branch = f"bot/major-{pack}-{major}"
        if prs.get(branch) in SKIP_STATES:
            continue
        out.append(MajorPr(pack, major, version, branch))
    return out


def major_bump(plugin: dict, changelog: str, pr: MajorPr) -> tuple[dict, str, str]:
    old_pins = default_pins(plugin)
    if pr.pack not in old_pins:
        raise CIError(f"{pr.pack} is not pinned by {plugin.get('name')}")
    new_pins = {**old_pins, pr.pack: pr.version}
    version = bump_version(plugin["version"], old_pins, new_pins)
    return (
        _with_pins(plugin, {pr.pack: pr.version}, version),
        _changelog(changelog, version, old_pins, new_pins, {}),
        version,
    )


def _append_dependency(lines: list[str], dep: dict) -> None:
    """Add ``dep`` after the last entry of the ``dependencies:`` list, in the
    indentation of the existing entries."""
    start = next(
        (i for i, ln in enumerate(lines) if ln.startswith("dependencies:")), None
    )
    if start is None:
        raise CIError("plugin.yaml: no dependencies: list to add a pack to")
    end = start + 1
    while end < len(lines) and (lines[end][:1] in (" ", "-", "\t", "\n")):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    first = next(
        (m for ln in lines[start + 1 : end] if (m := re.match(r"(\s*)- name:", ln))),
        None,
    )
    indent = first.group(1) if first else "  "
    if not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    lines[end:end] = [
        f"{indent}- name: {dep['name']}\n",
        f"{indent}  version: {dep['version']}\n",
    ]


def _dependency_line(lines: list[str], name: str) -> int | None:
    return next(
        (
            i
            for i, ln in enumerate(lines)
            if re.fullmatch(rf"\s*- name: {re.escape(name)}\s*", ln)
        ),
        None,
    )


def _drop_dependency(lines: list[str], name: str) -> None:
    """Remove ``name``'s list item: its ``- name:`` line and the lines indented
    under it, up to the next item or the end of the list."""
    idx = _dependency_line(lines, name)
    if idx is None:
        raise CIError(f"plugin.yaml: no dependency {name} to remove")
    dash = len(lines[idx]) - len(lines[idx].lstrip())
    end = idx + 1
    while end < len(lines):
        ln = lines[end]
        indent = len(ln) - len(ln.lstrip())
        if ln.strip() and (indent <= dash or not ln[:1].isspace()):
            break
        end += 1
    while end > idx + 1 and not lines[end - 1].strip():
        end -= 1
    del lines[idx:end]


def render_plugin(text: str, new: dict) -> str:
    """``text`` with only the ``version:`` values of ``new`` swapped in: the
    top-level version and each dependency's pin. A dependency ``new`` no longer
    has is removed, a new one appended."""
    lines = text.splitlines(keepends=True)
    kept = {d.get("name") for d in new.get("dependencies") or []}
    old = yaml.safe_load(text) or {}
    for dep in old.get("dependencies") or []:
        if dep.get("name") not in kept:
            _drop_dependency(lines, dep["name"])
    top = [i for i, ln in enumerate(lines) if ln.startswith("version:")]
    if len(top) != 1:
        raise CIError("plugin.yaml: top-level version: not found exactly once")
    lines[top[0]] = f"version: {new['version']}\n"
    for dep in new.get("dependencies") or []:
        idx = _dependency_line(lines, dep["name"])
        if idx is None:
            _append_dependency(lines, dep)
            continue
        for j in range(idx + 1, len(lines)):
            if re.match(r"\s*- ", lines[j]):
                break
            match = re.match(r"(\s*version: )(.*?)(\s*)$", lines[j])
            if match:
                lines[j] = f"{match.group(1)}{dep['version']}\n"
                break
        else:
            raise CIError(f"plugin.yaml: no version for dependency {dep['name']}")
    out = "".join(lines)
    if yaml.safe_load(out) != new:
        raise CIError("plugin.yaml: rewrite does not match the new pins")
    return out


def _load(args) -> tuple[Path, str, dict, str, dict, dict]:
    repo = Path(args.repo)
    plugin_text = (repo / PLUGIN_PATH).read_text()
    return (
        repo,
        plugin_text,
        yaml.safe_load(plugin_text),
        (repo / CHANGELOG_PATH).read_text(),
        yaml.safe_load((repo / DEFAULT_SET_PATH).read_text()),
        yaml.safe_load(Path(args.registry).read_text()),
    )


def _write(repo: Path, plugin_text: str, new: dict, log: str) -> None:
    (repo / PLUGIN_PATH).write_text(render_plugin(plugin_text, new))
    (repo / CHANGELOG_PATH).write_text(log)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("routine", "majors", "apply-major"):
        p = sub.add_parser(name)
        p.add_argument("--repo", required=True)
        p.add_argument("--registry", required=True)
        if name == "routine":
            p.add_argument("--links", default="{}")
        if name == "majors":
            p.add_argument("--prs", default="{}")
        if name == "apply-major":
            p.add_argument("--pack", required=True)
            p.add_argument("--major", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        repo, text, plugin, log, dset, registry = _load(args)
        if args.cmd == "routine":
            held = select(registry, dset, default_pins(plugin)).held
            for text_ in held.values():
                print(f"::warning::{text_}", file=sys.stderr)
            result = routine_bump(plugin, log, registry, dset, json.loads(args.links))
            if result is None:
                print("unchanged")
                return 0
            _write(repo, text, result[0], result[1])
            print(f"version={result[2]}")
            return 0
        selection = select(registry, dset, default_pins(plugin))
        if args.cmd == "majors":
            prs = major_prs(selection, json.loads(args.prs))
            print(json.dumps([asdict(p) for p in prs]))
            return 0
        pr = next((p for p in major_prs(selection, {}) if p.pack == args.pack), None)
        if pr is None:
            raise CIError(f"{args.pack}: no newer major available")
        if pr.major != args.major:
            raise CIError(
                f"{args.pack}: newest higher major is {pr.major}, not {args.major}"
            )
        new, log, version = major_bump(plugin, log, pr)
        _write(repo, text, new, log)
        print(f"version={version}")
        return 0
    except (CIError, ValueError, OSError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
