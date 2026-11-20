"""Selection and bump rule shared by the bundle cut and the release jobs."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

import selection  # noqa: E402

SHA = "a" * 64


def ver(name, deps=()):
    out = {"name": name, "tar_url": "u", "sha256": SHA, "plugin_api": 1}
    if deps:
        out["dependencies"] = [{"name": n, "version": s} for n, s in deps]
    return out


def reg(**packs):
    return {
        "plugins": [
            {"name": n.replace("_", "-"), "versions": vs} for n, vs in packs.items()
        ]
    }


def dset(*names):
    return {"packs": list(names)}


def test_newer_major_ignored_and_reported():
    registry = reg(
        csharp_core=[ver("1.1.1"), ver("1.2.0"), ver("2.0.0")],
    )
    sel = selection.select(registry, dset("csharp-core"), {"csharp-core": "1.1.1"})
    assert sel.pins["csharp-core"] == "1.2.0"
    assert sel.majors["csharp-core"] == "2.0.0"
    assert sel.held == {}


def test_merged_major_moves_selection():
    registry = reg(csharp_core=[ver("1.2.0"), ver("2.0.0"), ver("2.1.0")])
    sel = selection.select(registry, dset("csharp-core"), {"csharp-core": "2.0.0"})
    assert sel.pins["csharp-core"] == "2.1.0"
    assert sel.majors == {}


def test_new_pack_takes_newest_and_is_not_a_major():
    registry = reg(new_pack=[ver("1.0.0"), ver("2.0.0")])
    sel = selection.select(registry, dset("new-pack"), {})
    assert sel.pins == {"new-pack": "2.0.0"}
    assert "new-pack" not in sel.majors


def test_dependency_on_held_major_falls_back():
    registry = reg(
        csharp_core=[ver("1.1.0"), ver("2.0.0")],
        bof_trustedsec_sa=[
            ver("1.0.0"),
            ver("1.1.0", [("csharp-core", ">=1.1.0")]),
            ver("1.2.0", [("csharp-core", ">=2")]),
        ],
    )
    sel = selection.select(
        registry,
        dset("csharp-core", "bof-trustedsec-sa"),
        {"csharp-core": "1.1.0", "bof-trustedsec-sa": "1.0.0"},
    )
    assert sel.pins["csharp-core"] == "1.1.0"
    assert sel.pins["bof-trustedsec-sa"] == "1.1.0"
    assert list(sel.pins) == ["csharp-core", "bof-trustedsec-sa"]
    assert sel.held == {}


def test_fallback_never_below_current_pin_holds_with_warning():
    registry = reg(
        csharp_core=[ver("1.1.0")],
        bof_trustedsec_sa=[
            ver("1.1.0"),
            ver("1.2.0", [("csharp-core", ">=2")]),
        ],
    )
    sel = selection.select(
        registry,
        dset("csharp-core", "bof-trustedsec-sa"),
        {"csharp-core": "1.1.0", "bof-trustedsec-sa": "1.1.0"},
    )
    assert sel.pins["bof-trustedsec-sa"] == "1.1.0"
    assert "bof-trustedsec-sa" in sel.held
    assert sel.held["bof-trustedsec-sa"] == (
        "bof-trustedsec-sa held at 1.1.0: csharp-core >=2 unsatisfied"
    )


def test_satisfiable_version_below_the_pin_is_never_taken():
    # Only 1.0.0 is satisfiable, and it is below the pin: the pack holds at
    # its pin rather than downgrading.
    bad = [("csharp-core", ">=2")]
    registry = reg(
        csharp_core=[ver("1.1.0")],
        bof_trustedsec_sa=[ver("1.0.0"), ver("1.1.0", bad), ver("1.2.0", bad)],
    )
    sel = selection.select(
        registry,
        dset("csharp-core", "bof-trustedsec-sa"),
        {"csharp-core": "1.1.0", "bof-trustedsec-sa": "1.1.0"},
    )
    assert sel.pins["bof-trustedsec-sa"] == "1.1.0"
    assert "bof-trustedsec-sa" in sel.held


def test_deep_chain_steps_down_until_satisfied():
    bad = [("csharp-core", ">=2")]
    registry = reg(
        csharp_core=[ver("1.1.0")],
        bof_x=[ver("1.0.0")]
        + [ver(v, bad) for v in ("1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.5.0")],
    )
    sel = selection.select(
        registry,
        dset("csharp-core", "bof-x"),
        {"csharp-core": "1.1.0", "bof-x": "1.0.0"},
    )
    assert sel.pins["bof-x"] == "1.0.0"
    assert "bof-x" in sel.held


def test_dependency_without_a_version_is_satisfied():
    for dep in ({"name": "x"}, {"name": "x", "version": ""}):
        assert selection.deps_satisfied({"dependencies": [dep]}, {"x": "1.0.0"}) == []


def test_dependency_outside_the_set_counts_as_satisfied():
    entry = ver("1.0.0", [("elsewhere", ">=9")])
    assert selection.deps_satisfied(entry, {"a": "1.0.0"}) == []
    assert selection.deps_satisfied(entry, {"elsewhere": "1.0.0"}) == ["elsewhere >=9"]


def test_specifiers():
    ok = selection.deps_satisfied
    pins = {"x": "1.2.3"}

    def dep(spec):
        return ver("1.0.0", [("x", spec)])

    assert ok(dep(">1.2.2,<=1.2.3"), pins) == []
    assert ok(dep("==1.2.3"), pins) == []
    assert ok(dep("!=1.2.3"), pins) == ["x !=1.2.3"]
    assert ok(dep("<1.2.3"), pins) == ["x <1.2.3"]
    assert ok(dep(">=1.3"), pins) == ["x >=1.3"]


def test_unsupported_specifier_raises():
    with pytest.raises(ValueError, match="~=1.0"):
        selection.deps_satisfied(ver("1.0.0", [("x", "~=1.0")]), {"x": "1.0.0"})


def test_bump_version_patch_minor_major_and_added_pack():
    old = {"a": "1.0.0", "b": "1.0.0"}
    assert selection.bump_version("1.4.0", old, {**old, "a": "1.0.1"}) == "1.4.1"
    assert selection.bump_version("1.4.2", old, {**old, "a": "1.1.0"}) == "1.5.0"
    assert selection.bump_version("1.4.2", old, {**old, "a": "2.0.0"}) == "2.0.0"
    assert selection.bump_version("1.4.2", old, {**old, "c": "1.0.0"}) == "1.5.0"
    # A major beats a minor.
    assert selection.bump_version("1.4.2", old, {"a": "2.0.0", "b": "1.3.0"}) == "2.0.0"


def test_bump_version_removed_pack_is_minor():
    old = {"a": "1.0.0", "b": "1.0.0"}
    assert selection.bump_version("1.4.2", old, {"a": "1.0.0"}) == "1.5.0"
    # A removal alongside a patch move is still a minor; a major still wins.
    assert selection.bump_version("1.4.2", old, {"a": "1.0.1"}) == "1.5.0"
    assert selection.bump_version("1.4.2", old, {"a": "2.0.0"}) == "2.0.0"


def test_new_pack_with_no_satisfiable_version_is_held_with_warning():
    registry = reg(
        csharp_core=[ver("1.1.0")],
        fresh=[
            ver("1.0.0", [("csharp-core", ">=2")]),
            ver("1.1.0", [("csharp-core", ">=3")]),
        ],
    )
    sel = selection.select(
        registry, dset("csharp-core", "fresh"), {"csharp-core": "1.1.0"}
    )
    assert sel.pins["fresh"] == "1.0.0"
    assert sel.held["fresh"] == (
        "fresh (new) at its oldest version 1.0.0, no version has its "
        "dependencies met: csharp-core >=2 unsatisfied"
    )
    # A new pack that steps down to a satisfiable version is not held.
    registry["plugins"][1]["versions"][0] = ver("1.0.0")
    sel = selection.select(
        registry, dset("csharp-core", "fresh"), {"csharp-core": "1.1.0"}
    )
    assert sel.pins["fresh"] == "1.0.0" and "fresh" not in sel.held


def test_bump_version_unchanged_raises():
    pins = {"a": "1.0.0"}
    with pytest.raises(ValueError, match="unchanged"):
        selection.bump_version("1.4.0", pins, dict(pins))
