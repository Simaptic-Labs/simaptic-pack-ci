"""simaptic-default routine and major bump logic."""

import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

import default_bump  # noqa: E402

SHA = "a" * 64
CHANGELOG = """# Changelog

Header paragraph.

## [1.4.0]

### Changed

- Older entry.
"""


def ver(name):
    return {"name": name, "tar_url": "u", "sha256": SHA, "plugin_api": 1}


def reg(**packs):
    return {
        "plugins": [
            {"name": n.replace("_", "-"), "versions": [ver(v) for v in vs]}
            for n, vs in packs.items()
        ]
    }


def plugin(**pins):
    return {
        "name": "simaptic-default",
        "version": "1.4.0",
        "plugin_api": 1,
        "dependencies": [
            {"name": n.replace("_", "-"), "version": f"=={v}"} for n, v in pins.items()
        ],
    }


DSET = {"packs": ["alpha", "beta"]}


def pins_of(p):
    return {d["name"]: d["version"] for d in p["dependencies"]}


def test_routine_unchanged_returns_none():
    registry = reg(alpha=["1.0.0"], beta=["1.0.0"])
    assert (
        default_bump.routine_bump(
            plugin(alpha="1.0.0", beta="1.0.0"), CHANGELOG, registry, DSET, {}
        )
        is None
    )


def test_routine_patch_bump_writes_pins_and_changelog():
    registry = reg(alpha=["1.0.0", "1.0.1"], beta=["1.0.0"])
    new, log, version = default_bump.routine_bump(
        plugin(alpha="1.0.0", beta="1.0.0"),
        CHANGELOG,
        registry,
        DSET,
        {"alpha": "https://example/alpha/1.0.1"},
    )
    assert version == "1.4.1"
    assert new["version"] == "1.4.1"
    assert pins_of(new) == {"alpha": "==1.0.1", "beta": "==1.0.0"}
    section = "## [1.4.1]\n\n### Changed\n\n- `alpha` `==1.0.0` to `==1.0.1` (https://example/alpha/1.0.1).\n\n"
    assert log.index(section) < log.index("## [1.4.0]")
    assert log.startswith("# Changelog\n\nHeader paragraph.\n\n" + section)


def test_routine_no_link_omits_parenthetical():
    registry = reg(alpha=["1.0.0", "1.0.1"], beta=["1.0.0"])
    _, log, _ = default_bump.routine_bump(
        plugin(alpha="1.0.0", beta="1.0.0"), CHANGELOG, registry, DSET, {}
    )
    assert "- `alpha` `==1.0.0` to `==1.0.1`.\n" in log


def test_routine_ignores_newer_major():
    registry = reg(alpha=["1.0.0", "2.0.0"], beta=["1.0.0"])
    assert (
        default_bump.routine_bump(
            plugin(alpha="1.0.0", beta="1.0.0"), CHANGELOG, registry, DSET, {}
        )
        is None
    )
    sel = default_bump.select(registry, DSET, {"alpha": "1.0.0", "beta": "1.0.0"})
    prs = default_bump.major_prs(sel, {})
    assert [(p.pack, p.major, p.version) for p in prs] == [("alpha", 2, "2.0.0")]
    assert prs[0].branch == "bot/major-alpha-2"


def test_declined_major_not_reopened():
    registry = reg(alpha=["1.0.0", "2.0.0"], beta=["1.0.0", "3.0.0"])
    sel = default_bump.select(registry, DSET, {"alpha": "1.0.0", "beta": "1.0.0"})
    prs = default_bump.major_prs(
        sel, {"bot/major-alpha-2": "closed", "bot/major-beta-3": "merged"}
    )
    assert prs == []


def test_open_major_updated_to_newest_n_x():
    registry = reg(alpha=["1.0.0", "2.0.0", "2.1.0"], beta=["1.0.0"])
    sel = default_bump.select(registry, DSET, {"alpha": "1.0.0", "beta": "1.0.0"})
    prs = default_bump.major_prs(sel, {"bot/major-alpha-2": "open"})
    assert [(p.pack, p.version) for p in prs] == [("alpha", "2.1.0")]


def test_major_bump_changes_only_that_pin():
    p = plugin(alpha="1.0.0", beta="1.0.0")
    pr = default_bump.MajorPr("alpha", 2, "2.0.0", "bot/major-alpha-2")
    new, log, version = default_bump.major_bump(p, CHANGELOG, pr)
    assert version == "2.0.0"
    assert new["version"] == "2.0.0"
    assert pins_of(new) == {"alpha": "==2.0.0", "beta": "==1.0.0"}
    assert "- `alpha` `==1.0.0` to `==2.0.0`.\n" in log
    assert log.index("## [2.0.0]") < log.index("## [1.4.0]")
    assert p["version"] == "1.4.0"  # input untouched


PLUGIN_TEXT = """name: simaptic-default
version: 1.4.0
description: 'keep ''this'' as is'
dependencies:
  - name: alpha
    version: ==1.0.0
  - name: beta
    version: ==1.0.0
"""


def test_render_plugin_only_touches_version_lines():
    new = yaml.safe_load(PLUGIN_TEXT)
    new["version"] = "1.4.1"
    new["dependencies"][0]["version"] = "==1.0.1"
    out = default_bump.render_plugin(PLUGIN_TEXT, new)
    assert out == (
        PLUGIN_TEXT.replace("version: 1.4.0", "version: 1.4.1").replace(
            "==1.0.0", "==1.0.1", 1
        )
    )
    assert yaml.safe_load(out) == new


def _repo(tmp_path, registry):
    repo = tmp_path / "repo"
    (repo / "pack").mkdir(parents=True)
    (repo / "pack" / "plugin.yaml").write_text(PLUGIN_TEXT)
    (repo / "CHANGELOG.md").write_text(CHANGELOG)
    (repo / "default-set.yaml").write_text(yaml.safe_dump(DSET))
    regfile = tmp_path / "reg.yaml"
    regfile.write_text(yaml.safe_dump(registry))
    return repo, regfile


def test_cli_routine_and_unchanged(tmp_path, capsys):
    repo, regfile = _repo(tmp_path, reg(alpha=["1.0.0", "1.0.1"], beta=["1.0.0"]))
    args = ["routine", "--repo", str(repo), "--registry", str(regfile)]
    assert default_bump.main(args) == 0
    assert capsys.readouterr().out.strip() == "version=1.4.1"
    assert "==1.0.1" in (repo / "pack" / "plugin.yaml").read_text()
    assert "## [1.4.1]" in (repo / "CHANGELOG.md").read_text()
    assert default_bump.main(args) == 0
    assert capsys.readouterr().out.strip() == "unchanged"


def test_cli_majors_and_apply_major(tmp_path, capsys):
    repo, regfile = _repo(tmp_path, reg(alpha=["1.0.0", "2.0.0"], beta=["1.0.0"]))
    base = ["--repo", str(repo), "--registry", str(regfile)]
    prs = json.dumps({"bot/major-zzz-1": "open"})
    assert default_bump.main(["majors", *base, "--prs", prs]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == [
        {"pack": "alpha", "major": 2, "version": "2.0.0", "branch": "bot/major-alpha-2"}
    ]
    assert (
        default_bump.main(["apply-major", *base, "--pack", "alpha", "--major", "2"])
        == 0
    )
    assert capsys.readouterr().out.strip() == "version=2.0.0"
    assert "==2.0.0" in (repo / "pack" / "plugin.yaml").read_text()


def test_changelog_added_bullet_for_new_pack():
    registry = reg(alpha=["1.0.0"], beta=["1.0.0"], gamma=["1.2.0"])
    p = plugin(alpha="1.0.0", beta="1.0.0")
    dset = {"packs": ["alpha", "beta", "gamma"]}
    new, log, version = default_bump.routine_bump(p, CHANGELOG, registry, dset, {})
    assert version == "1.5.0"
    assert pins_of(new)["gamma"] == "==1.2.0"
    assert "- `gamma` added at `==1.2.0`.\n" in log


def test_routine_new_pack_appended_cli(tmp_path, capsys):
    repo, regfile = _repo(
        tmp_path, reg(alpha=["1.0.0"], beta=["1.0.0"], gamma=["1.2.0"])
    )
    (repo / "default-set.yaml").write_text(
        yaml.safe_dump({"packs": ["alpha", "beta", "gamma"]})
    )
    args = ["routine", "--repo", str(repo), "--registry", str(regfile)]
    assert default_bump.main(args) == 0
    assert capsys.readouterr().out.strip() == "version=1.5.0"
    text = (repo / "pack" / "plugin.yaml").read_text()
    assert text.endswith(
        "  - name: beta\n    version: ==1.0.0\n  - name: gamma\n    version: ==1.2.0\n"
    )
    assert "version: 1.5.0" in text
    assert "added at `==1.2.0`" in (repo / "CHANGELOG.md").read_text()


def test_routine_prints_held_warning(tmp_path, capsys):
    registry = reg(alpha=["1.0.0", "1.0.1"], beta=["1.0.0", "1.0.1"])
    registry["plugins"][0]["versions"][1]["dependencies"] = [
        {"name": "beta", "version": "==1.0.0"}
    ]
    registry["plugins"][1]["versions"][1]["dependencies"] = [
        {"name": "alpha", "version": "==9.9.9"}
    ]
    repo, regfile = _repo(tmp_path, registry)
    args = ["routine", "--repo", str(repo), "--registry", str(regfile)]
    default_bump.main(args)
    # A workflow command, so GitHub shows it as an annotation on the run.
    assert "::warning::" in capsys.readouterr().err


def test_apply_major_refuses_other_major(tmp_path, capsys):
    repo, regfile = _repo(tmp_path, reg(alpha=["1.0.0", "3.0.0"], beta=["1.0.0"]))
    args = ["apply-major", "--repo", str(repo), "--registry", str(regfile)]
    assert default_bump.main([*args, "--pack", "alpha", "--major", "2"]) == 1
    assert "not 2" in capsys.readouterr().err
    assert "==1.0.0" in (repo / "pack" / "plugin.yaml").read_text()


def test_routine_removed_pack_dropped(tmp_path, capsys):
    registry = reg(alpha=["1.0.0"], beta=["1.0.0"])
    p = plugin(alpha="1.0.0", beta="1.0.0")
    new, log, version = default_bump.routine_bump(
        p, CHANGELOG, registry, {"packs": ["alpha"]}, {}
    )
    assert version == "1.5.0"  # a removal is a minor change
    assert pins_of(new) == {"alpha": "==1.0.0"}
    assert "- `beta` removed.\n" in log
    # CLI: the textual rewrite drops only beta's block and passes the self-check.
    repo, regfile = _repo(tmp_path, registry)
    (repo / "default-set.yaml").write_text(yaml.safe_dump({"packs": ["alpha"]}))
    args = ["routine", "--repo", str(repo), "--registry", str(regfile)]
    assert default_bump.main(args) == 0
    assert capsys.readouterr().out.strip() == "version=1.5.0"
    text = (repo / "pack" / "plugin.yaml").read_text()
    assert text == (
        PLUGIN_TEXT.replace("version: 1.4.0", "version: 1.5.0").replace(
            "  - name: beta\n    version: ==1.0.0\n", ""
        )
    )
    assert "- `beta` removed.\n" in (repo / "CHANGELOG.md").read_text()
    # Settled: the next run is unchanged (no daily loop).
    assert default_bump.main(args) == 0
    assert capsys.readouterr().out.strip() == "unchanged"


def test_render_plugin_drops_middle_dependency_block():
    text = PLUGIN_TEXT + "  - name: gamma\n    version: ==2.0.0\nextra: kept\n"
    new = yaml.safe_load(text)
    new["dependencies"] = [d for d in new["dependencies"] if d["name"] != "beta"]
    out = default_bump.render_plugin(text, new)
    assert out == text.replace("  - name: beta\n    version: ==1.0.0\n", "")
