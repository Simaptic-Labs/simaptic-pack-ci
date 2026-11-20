"""Pack selection and the ``empire-default`` version bump.

Shared by ``bundle/cut.py``, the bump job and reconcile. Selection stays in
the major ``empire-default`` currently pins, never goes below the current pin,
and steps a pack down when a dependency of its chosen version cannot be met by
the other chosen packs.
"""

import operator
import re
from dataclasses import dataclass, field

from ci_common import VERSION, version_key

_CLAUSE = re.compile(r"(>=|<=|==|!=|>|<)\s*(\d+(?:\.\d+){0,2})")
_OPS = {
    ">=": operator.ge,
    ">": operator.gt,
    "<=": operator.le,
    "<": operator.lt,
    "==": operator.eq,
    "!=": operator.ne,
}


@dataclass
class Selection:
    pins: dict[str, str] = field(default_factory=dict)
    held: dict[str, str] = field(default_factory=dict)
    majors: dict[str, str] = field(default_factory=dict)


def _key(version: str) -> tuple[int, int, int]:
    parts = version.split(".")
    return version_key(".".join(parts + ["0"] * (3 - len(parts))))


def satisfies(version: str, spec: str) -> bool:
    """``version`` meets ``spec`` (comma-joined ``>=``, ``>``, ``<=``, ``<``,
    ``==``, ``!=`` clauses); any other form raises ``ValueError``."""
    clauses = [c.strip() for c in str(spec).split(",")]
    key = _key(version)
    for clause in clauses:
        match = _CLAUSE.fullmatch(clause)
        if not match:
            raise ValueError(f"unsupported version specifier {spec!r}")
        if not _OPS[match.group(1)](key, _key(match.group(2))):
            return False
    return True


def deps_satisfied(entry: dict, pins: dict[str, str]) -> list[str]:
    """Unsatisfied dependencies of ``entry`` as ``"name spec"``. A dependency
    on a pack outside ``pins`` counts as satisfied (the resolver handles it)."""
    problems = []
    for dep in entry.get("dependencies") or []:
        name, spec = dep.get("name"), str(dep.get("version") or "")
        if name in pins and spec.strip() and not satisfies(pins[name], spec):
            problems.append(f"{name} {spec}")
    return problems


def _versions(plugin: dict) -> dict[str, dict]:
    return {
        str(v["name"]): v
        for v in plugin.get("versions") or []
        if isinstance(v, dict) and VERSION.fullmatch(str(v.get("name")))
    }


def select(
    registry: dict, default_set: dict, current_pins: dict[str, str]
) -> Selection:
    plugins = {
        p["name"]: p
        for p in registry.get("plugins") or []
        if isinstance(p, dict) and p.get("name")
    }
    names = list(default_set.get("packs") or [])
    entries: dict[str, dict[str, dict]] = {}
    candidates: dict[str, list[str]] = {}  # newest first
    majors: dict[str, str] = {}
    for name in names:
        if name not in plugins or not _versions(plugins[name]):
            raise ValueError(f"{name}: no X.Y.Z version in the registry")
        entries[name] = _versions(plugins[name])
        by_age = sorted(entries[name], key=version_key, reverse=True)
        pin = current_pins.get(name)
        if pin is None:
            candidates[name] = by_age
            continue
        major = version_key(pin)[0]
        higher = [v for v in by_age if version_key(v)[0] > major]
        if higher:
            majors[name] = higher[0]
        candidates[name] = [
            v
            for v in by_age
            if version_key(v)[0] == major and version_key(v) >= version_key(pin)
        ] or [pin]
    index = {name: 0 for name in names}
    rejected: dict[str, list[str]] = {}  # last unsatisfied deps per pack
    stuck: set[str] = set()

    def chosen() -> dict[str, str]:
        return {n: candidates[n][index[n]] for n in names}

    # Every pass that changes something advances an index, so the loop ends
    # within the total candidate count.
    changed = True
    while changed:
        changed = False
        for name in names:
            if name in stuck:
                continue
            entry = entries[name].get(candidates[name][index[name]], {})
            others = {n: v for n, v in chosen().items() if n != name}
            unsatisfied = deps_satisfied(entry, others)
            if not unsatisfied:
                continue
            rejected[name] = unsatisfied
            if index[name] + 1 < len(candidates[name]):
                index[name] += 1
                changed = True
            else:
                stuck.add(name)
    pins = chosen()
    held = {}
    for name in names:
        if name not in rejected:
            continue
        unmet = ", ".join(rejected[name]) + " unsatisfied"
        if name in current_pins and pins[name] == current_pins[name]:
            held[name] = f"{name} held at {pins[name]}: {unmet}"
        elif name not in current_pins and name in stuck:
            # A new pack none of whose versions has its dependencies met: it
            # ends at its oldest version, which must not pass unreported.
            held[name] = (
                f"{name} (new) at its oldest version {pins[name]}, no version "
                f"has its dependencies met: {unmet}"
            )
    return Selection(pins=pins, held=held, majors=majors)


def bump_version(
    current: str, old_pins: dict[str, str], new_pins: dict[str, str]
) -> str:
    """The next ``empire-default`` version: a changed major pin gives a major
    bump, a changed minor or an added or removed pack a minor bump, anything
    else a patch."""
    if old_pins == new_pins:
        raise ValueError("pins unchanged: nothing to release")
    major, minor, patch = version_key(current)
    changed = [n for n in new_pins if n in old_pins and old_pins[n] != new_pins[n]]
    if any(version_key(old_pins[n])[0] != version_key(new_pins[n])[0] for n in changed):
        return f"{major + 1}.0.0"
    added = any(n not in old_pins for n in new_pins)
    removed = any(n not in new_pins for n in old_pins)
    if (
        added
        or removed
        or any(
            version_key(old_pins[n])[:2] != version_key(new_pins[n])[:2]
            for n in changed
        )
    ):
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"
