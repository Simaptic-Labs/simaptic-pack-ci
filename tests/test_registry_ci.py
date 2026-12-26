"""Self-test of the registry CI (``registry-ci/check.py``) and of
``simaptic-default/ci/pins.py``. Every deliberately bad registry or pack
is rejected by the check that owns the rule.

    SIMAPTIC_CHECKOUT=<v8 checkout> uv run --project <simaptic-ce>/server --no-sync pytest tests/test_registry_ci.py -v

The registries are built on tmp: pack tarballs are local ``file://`` copies, so
check.py runs with ``--local-rehearsal`` (the only place ``file://`` is
accepted) and the export dry run needs no network. ``SIMAPTIC_DEFAULT_REPO``
points at ``simaptic-default`` (default: the sibling directory).
"""

import copy
import hashlib
import importlib.util
import os
import shutil
import sys
import tarfile
from pathlib import Path

import pytest
import yaml
from conftest import SIMAPTIC_CE, require_core

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = Path(
    os.environ.get("SIMAPTIC_DEFAULT_REPO", ROOT.parent / "simaptic-default")
).resolve()


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load("registry_check", ROOT / "registry-ci/check.py")
pins = _load("empire_default_pins", DEFAULT_REPO / "ci/pins.py")

ASSET = "https://api.github.com/repos/Simaptic-Labs/simaptic-pack-x/releases/assets/7"


def make_pack(tmp_path: Path, name: str, version="1.0.0", deps=(), module_ids=()):
    """A pack tarball: plugin.yaml (+ an empty modules dir unless a metapackage)."""
    src = tmp_path / "src" / f"{name}-{version}"
    src.mkdir(parents=True)
    config = {"name": name, "version": version, "plugin_api": 1}
    if deps:
        config["dependencies"] = [{"name": d, "version": f"=={v}"} for d, v in deps]
    else:
        config["modules_dir"] = "modules"
        (src / "modules").mkdir()
        (src / "modules/.keep").write_text("")
        for module_id in module_ids:
            (src / "modules" / f"{module_id}.yaml").write_text("name: x\n")
    (src / "plugin.yaml").write_text(yaml.safe_dump(config))
    archive = tmp_path / f"{name}-{version}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for child in sorted(src.iterdir()):
            tar.add(child, arcname=child.name)
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()


def entry(tmp_path, name, version="1.0.0", deps=(), module_ids=(), **override):
    archive, sha = make_pack(tmp_path, name, version, deps, module_ids)
    version_entry = {
        "name": version,
        "tar_url": archive.as_uri(),
        "sha256": sha,
        "plugin_api": 1,
        "contents": [] if deps else ["modules"],
    }
    if deps:
        version_entry["dependencies"] = [
            {"name": d, "version": f"=={v}"} for d, v in deps
        ]
    version_entry.update(override)
    return version_entry


def document(*plugins):
    return {
        "schema_version": 2,
        "plugins": [
            {"name": n, "description": f"{n} pack", "versions": versions}
            for n, versions in plugins
        ],
    }


def write(path: Path, doc) -> Path:
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


@pytest.fixture
def reg(tmp_path):
    base_doc = document(("pack-a", [entry(tmp_path, "pack-a")]))
    return tmp_path, base_doc, write(tmp_path / "base.yaml", base_doc)


def run(tmp_path, base_path, head_doc, *args):
    require_core()
    head = write(tmp_path / "head.yaml", head_doc)
    return check.main(
        [
            "--base",
            str(base_path),
            "--head",
            str(head),
            "--simaptic-ce",
            str(SIMAPTIC_CE),
            *args,
        ]
    )


def test_good_addition_passes(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"].append(
        document(("pack-b", [entry(tmp_path, "pack-b")]))["plugins"][0]
    )
    # A new version of an existing pack is an addition too.
    head["plugins"][0]["versions"].append(entry(tmp_path, "pack-a", "1.1.0"))
    assert run(tmp_path, base, head, "--local-rehearsal") == 0
    assert "passed" in capsys.readouterr().out


def test_good_metapackage_passes(reg):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"].append(
        document(
            (
                "simaptic-default",
                [entry(tmp_path, "simaptic-default", deps=[("pack-a", "1.0.0")])],
            )
        )["plugins"][0]
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 0


def test_no_change_passes(reg):
    tmp_path, base_doc, base = reg
    assert run(tmp_path, base, base_doc, "--local-rehearsal") == 0


def test_real_asset_url_form_accepted_by_form_check():
    doc = document(("pack-a", [{**_form_entry(), "tar_url": ASSET}]))
    assert check.check_form(doc, local=False) == []


def _form_entry():
    return {
        "name": "1.0.0",
        "tar_url": ASSET,
        "sha256": "a" * 64,
        "plugin_api": 1,
        "contents": ["modules"],
    }


def test_edited_entry_fails(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"][0]["versions"][0]["sha256"] = "b" * 64
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert "pack-a 1.0.0 was changed" in capsys.readouterr().err


def _doc_with(version_entry):
    return {"plugins": [{"name": "pack-a", "versions": [version_entry]}]}


@pytest.mark.parametrize(
    "base_v,head_v,changed",
    [
        # a backfill: modules added, every other key equal
        ({"sha256": "a" * 64}, {"sha256": "a" * 64, "modules": ["x"]}, False),
        ({"modules": ["x"]}, {"modules": ["y"]}, True),
        ({"sha256": "a" * 64}, {"sha256": "b" * 64, "modules": ["x"]}, True),
        ({"modules": ["x"]}, {}, True),
        # null modules is not a backfill
        ({"sha256": "a" * 64}, {"sha256": "a" * 64, "modules": None}, True),
    ],
)
def test_modules_immutability(base_v, head_v, changed):
    base = _doc_with({"name": "1.0.0", **base_v})
    head = _doc_with({"name": "1.0.0", **head_v})
    problems = check.check_immutable(base, head)
    assert any("pack-a 1.0.0 was changed" in p for p in problems) == changed
    assert changed or problems == []


def _labelled(**labels):
    return {"plugins": [{"name": "pack-a", **labels, "versions": [_form_entry()]}]}


@pytest.mark.parametrize(
    "field,value",
    [
        ("kind", "widget"),
        ("kind", 5),
        ("language", 5),
        ("language", ""),
        ("language", "   "),
        ("language", " c "),
    ],
)
def test_form_refuses_bad_kind_or_language(field, value):
    problems = check.check_form(_labelled(**{field: value}), local=False)
    assert any("pack-a" in p and field in p for p in problems)


@pytest.mark.parametrize("kind", check.KINDS)
def test_form_accepts_good_kind_and_language(kind):
    assert check.check_form(_labelled(kind=kind, language="c"), local=False) == []


def test_form_lists_bad_kind_and_language_on_same_plugin():
    doc = _labelled(kind="widget", language="")
    problems = check.check_form(doc, local=False)
    assert len(problems) == 2
    assert any("kind" in p for p in problems)
    assert any("language" in p for p in problems)


def test_form_isolates_bad_labels_to_their_plugin():
    doc = {
        "plugins": [
            {
                "name": "pack-a",
                "kind": "pack",
                "language": "c",
                "versions": [_form_entry()],
            },
            {"name": "pack-b", "kind": "widget", "versions": [_form_entry()]},
        ]
    }
    problems = check.check_form(doc, local=False)
    assert len(problems) == 1
    assert "pack-b" in problems[0]
    assert "pack-a" not in problems[0]


def test_plugin_level_kind_language_backfill_passes_immutability():
    version = {"name": "1.0.0", "sha256": "a" * 64}
    base = _doc_with(version)
    head = {
        "plugins": [
            {"name": "pack-a", "kind": "pack", "language": "bof", "versions": [version]}
        ]
    }
    assert check.check_immutable(base, head) == []


def test_check_modules_mismatch():
    assert check.check_modules(
        {"pack-a": {"1.0.0": {"name": "1.0.0", "modules": ["x"]}}},
        {"pack-a": {"1.0.0": {"name": "1.0.0", "modules": ["x", "y"]}}},
    ) == ["modules: pack-a 1.0.0 lists ['x'], the archive ships ['x', 'y']"]


def test_check_modules_absent_is_ok():
    assert (
        check.check_modules(
            {"pack-a": {"1.0.0": {"name": "1.0.0"}}},
            {"pack-a": {"1.0.0": {"name": "1.0.0", "modules": ["x"]}}},
        )
        == []
    )


def test_check_modules_order_insensitive_and_empty_export_ok():
    head = {"pack-a": {"1.0.0": {"name": "1.0.0", "modules": ["y", "x"]}}}
    exported = {"pack-a": {"1.0.0": {"name": "1.0.0", "modules": ["x", "y"]}}}
    assert check.check_modules(head, exported) == []
    empty = {"pack-a": {"1.0.0": {"name": "1.0.0", "modules": []}}}
    assert check.check_modules(empty, {"pack-a": {"1.0.0": {"name": "1.0.0"}}}) == []


def test_check_modules_skips_a_version_the_export_missed():
    # export_dry_run already says "was not exported"; a second "ships []"
    # error would point at the archive's contents instead.
    head = {"pack-a": {"1.0.0": {"name": "1.0.0", "modules": ["x"]}}}
    assert check.check_modules(head, {}) == []
    assert check.check_modules(head, {"pack-a": {}}) == []


def test_form_and_schema_accept_a_modules_list():
    doc = document(("pack-a", [{**_form_entry(), "modules": ["x", "y"]}]))
    assert check.check_form(doc, local=False) == []
    require_core()
    schema = check.import_core(SIMAPTIC_CE)
    assert check.check_schema(doc, schema, local=False) == []


@pytest.mark.parametrize("modules", [None, "x", {"a": 1}, [""], [1], ["x", None]])
def test_form_refuses_malformed_modules(modules):
    doc = document(("pack-a", [{**_form_entry(), "modules": modules}]))
    assert any(
        "modules must be a list of non-empty strings" in p
        for p in check.check_form(doc, local=False)
    )


def test_form_refuses_modules_on_a_metapackage():
    meta = {
        **_form_entry(),
        "contents": [],
        "dependencies": [{"name": "pack-b", "version": "1.0.0"}],
        "modules": ["x"],
    }
    doc = document(("pack-a", [meta]))
    assert any(
        "metapackage: modules must be absent" in p
        for p in check.check_form(doc, local=False)
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"contents": ["main"]},
        {"contents": ["main", "modules"], "modules": ["x"]},
        {"contents": ["parsers"]},
        {
            "contents": ["main"],
            "dependencies": [{"name": "csharp-core", "version": ">=1.0.0"}],
        },
    ],
)
def test_form_accepts_plugin_contents(extra):
    doc = document(("pack-a", [{**_form_entry(), **extra}]))
    assert check.check_form(doc, local=False) == []


def test_form_refuses_modules_without_modules_contents():
    entry = {**_form_entry(), "contents": ["main"], "modules": ["x"]}
    doc = document(("pack-a", [entry]))
    assert any("modules" in p for p in check.check_form(doc, local=False))


@pytest.mark.parametrize("contents", [["bogus"], ["main", "main"]])
def test_form_refuses_bad_contents(contents):
    doc = document(("pack-a", [{**_form_entry(), "contents": contents}]))
    assert any("contents" in p for p in check.check_form(doc, local=False))


def test_form_reports_only_the_contents_problem_for_invalid_contents():
    entry = {
        **_form_entry(),
        "contents": ["bogus"],
        "dependencies": [{"name": "pack-b", "version": ">=1.0.0"}],
    }
    problems = check.check_form(document(("pack-a", [entry])), local=False)
    assert len(problems) == 1
    assert "contents must be a subset of main, modules, parsers" in problems[0]


def test_form_unhashable_contents_item_is_a_problem_not_a_crash():
    entry = {**_form_entry(), "contents": [["main"]]}
    problems = check.check_form(document(("pack-a", [entry])), local=False)
    assert len(problems) == 1
    assert "contents must be a subset of main, modules, parsers" in problems[0]


def test_form_refuses_empty_contents_without_dependencies():
    doc = document(("pack-a", [{**_form_entry(), "contents": []}]))
    assert any("needs contents" in p for p in check.check_form(doc, local=False))


def test_modules_backfill_passes_the_gate(tmp_path, capsys):
    plain = entry(tmp_path, "pack-a", module_ids=["x", "y"])
    base_doc = document(("pack-a", [plain]))
    base = write(tmp_path / "base.yaml", base_doc)
    head = copy.deepcopy(base_doc)
    head["plugins"][0]["versions"][0]["modules"] = ["x", "y"]
    assert run(tmp_path, base, head, "--local-rehearsal") == 0
    assert "passed" in capsys.readouterr().out


def test_modules_backfill_with_a_wrong_list_fails(tmp_path, capsys):
    plain = entry(tmp_path, "pack-a", module_ids=["x", "y"])
    base_doc = document(("pack-a", [plain]))
    base = write(tmp_path / "base.yaml", base_doc)
    head = copy.deepcopy(base_doc)
    head["plugins"][0]["versions"][0]["modules"] = ["x"]
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert (
        "modules: pack-a 1.0.0 lists ['x'], the archive ships ['x', 'y']"
        in capsys.readouterr().err
    )


def test_bad_published_modules_list_does_not_block_a_new_version(tmp_path, capsys):
    # 1.0.1 was merged with a wrong list (under a gate that didn't check it);
    # immutability forbids fixing it, so a correct 1.0.2 must still pass.
    bad = entry(tmp_path, "pack-a", "1.0.1", module_ids=["x", "y"], modules=["x"])
    base_doc = document(("pack-a", [bad]))
    base = write(tmp_path / "base.yaml", base_doc)
    head = copy.deepcopy(base_doc)
    head["plugins"][0]["versions"].append(
        entry(tmp_path, "pack-a", "1.0.2", module_ids=["x", "y"], modules=["x", "y"])
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 0
    assert "passed" in capsys.readouterr().out


def test_new_version_with_a_wrong_list_fails(tmp_path, capsys):
    plain = entry(tmp_path, "pack-a", "1.0.1", module_ids=["x", "y"])
    base_doc = document(("pack-a", [plain]))
    base = write(tmp_path / "base.yaml", base_doc)
    head = copy.deepcopy(base_doc)
    head["plugins"][0]["versions"].append(
        entry(tmp_path, "pack-a", "1.0.2", module_ids=["x", "y"], modules=["y"])
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    err = capsys.readouterr().err
    assert "modules: pack-a 1.0.2 lists ['y'], the archive ships ['x', 'y']" in err
    assert "pack-a 1.0.1" not in err


def test_every_version_of_a_new_plugin_is_checked(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"].append(
        document(
            (
                "pack-b",
                [entry(tmp_path, "pack-b", "1.0.0", module_ids=["x"], modules=[])],
            )
        )["plugins"][0]
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert (
        "modules: pack-b 1.0.0 lists [], the archive ships ['x']"
        in capsys.readouterr().err
    )


def test_changed_versions_only_new_or_differing_entries():
    base = {"p": {"1.0.0": {"name": "1.0.0"}, "1.0.1": {"name": "1.0.1"}}}
    head = {
        "p": {
            "1.0.0": {"name": "1.0.0"},
            "1.0.1": {"name": "1.0.1", "modules": ["x"]},
            "1.0.2": {"name": "1.0.2"},
        },
        "q": {"1.0.0": {"name": "1.0.0"}},
    }
    assert check.changed_versions(base, head, ["p", "q"]) == {
        "p": {"1.0.1": head["p"]["1.0.1"], "1.0.2": head["p"]["1.0.2"]},
        "q": head["q"],
    }


def test_removed_version_and_plugin_fail(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"][0]["versions"] = []
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert "pack-a 1.0.0 was removed" in capsys.readouterr().err
    assert run(tmp_path, base, document(), "--local-rehearsal") == 1
    assert "plugin pack-a was removed" in capsys.readouterr().err


def test_repeated_version_fails(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"][0]["versions"].append(
        copy.deepcopy(head["plugins"][0]["versions"][0])
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    err = capsys.readouterr().err
    assert "appears twice" in err
    assert "duplicate version" in err  # core's own filter said so too


def test_git_url_entry_fails(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"].append(
        {
            "name": "pack-g",
            "description": "g",
            "versions": [
                {
                    "name": "1.0.0",
                    "git_url": "https://github.com/Simaptic-Labs/pack-g.git",
                    "ref": "c" * 40,
                    "plugin_api": 1,
                    "contents": ["modules"],
                }
            ],
        }
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert "uses git_url" in capsys.readouterr().err


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/Simaptic-Labs/x/releases/download/v1/x.tar.gz",
        "https://api.github.com/repos/evil/x/releases/assets/1",
        "https://api.github.com.evil/repos/Simaptic-Labs/x/releases/assets/1",
        "https://api.github.com/repos/Simaptic-Labs/x/releases/assets/abc",
    ],
)
def test_wrong_url_form_fails(reg, capsys, url):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"].append(
        document(("pack-b", [{**_form_entry(), "tar_url": url}]))["plugins"][0]
    )
    assert run(tmp_path, base, head) == 1
    assert "tar_url must be https://api.github.com/repos/Simaptic-Labs/" in (
        capsys.readouterr().err
    )


def test_file_url_refused_without_local_rehearsal(reg, capsys):
    tmp_path, base_doc, base = reg
    assert run(tmp_path, base, base_doc) == 1
    assert "tar_url must be" in capsys.readouterr().err


def test_subdirectory_and_missing_contents_fail(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    bad = {**entry(tmp_path, "pack-b"), "subdirectory": "pack", "contents": []}
    head["plugins"].append(document(("pack-b", [bad]))["plugins"][0])
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    err = capsys.readouterr().err
    assert "subdirectory" in err
    assert "needs contents" in err


def test_metapackage_pin_with_registry_key_fails(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    meta = entry(tmp_path, "simaptic-default", deps=[("pack-a", "1.0.0")])
    meta["dependencies"][0]["registry"] = "simaptic"
    head["plugins"].append(document(("simaptic-default", [meta]))["plugins"][0])
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert "sets registry" in capsys.readouterr().err


def test_malformed_entry_fails_schema(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"].append(
        document(("pack-b", [entry(tmp_path, "pack-b", "1.0")]))["plugins"][0]
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert "schema:" in capsys.readouterr().err


def test_wrong_sha256_fails(reg, capsys):
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    head["plugins"].append(
        document(("pack-b", [entry(tmp_path, "pack-b", sha256="d" * 64)]))["plugins"][0]
    )
    assert run(tmp_path, base, head, "--local-rehearsal") == 1
    assert "export:" in capsys.readouterr().err


# --- simaptic-default pins -----------------------------------------------------


@pytest.fixture
def default_repo(tmp_path):
    repo = tmp_path / "default"
    shutil.copytree(
        DEFAULT_REPO, repo, ignore=shutil.ignore_patterns(".git", "__pycache__")
    )
    return repo


def pins_registry(tmp_path, repo):
    """A registry that has every pack the repo pins, at the pinned version."""
    config = yaml.safe_load((repo / "pack/plugin.yaml").read_text())
    plugins = [
        {
            "name": d["name"],
            "description": d["name"],
            "versions": [{**_form_entry(), "name": d["version"].removeprefix("==")}],
        }
        for d in config["dependencies"]
    ]
    return write(
        tmp_path / "pins-registry.yaml", {"schema_version": 2, "plugins": plugins}
    )


def edit_plugin_yaml(repo, mutate):
    path = repo / "pack/plugin.yaml"
    config = yaml.safe_load(path.read_text())
    mutate(config)
    path.write_text(yaml.safe_dump(config, sort_keys=False))


def run_pins(repo, registry, capsys):
    code = pins.main(["--repo", str(repo), "--registry", str(registry)])
    return code, capsys.readouterr().err


def first_pin(repo):
    config = yaml.safe_load((repo / "pack/plugin.yaml").read_text())
    return config["dependencies"][0]["name"]


def test_good_pins_pass(tmp_path, default_repo, capsys):
    code, err = run_pins(default_repo, pins_registry(tmp_path, default_repo), capsys)
    assert (code, err) == (0, "")


def test_missing_pin_fails(tmp_path, default_repo, capsys):
    registry = pins_registry(tmp_path, default_repo)
    edit_plugin_yaml(
        default_repo, lambda c: c["dependencies"][0].update(version="==99.0.0")
    )
    code, err = run_pins(default_repo, registry, capsys)
    assert code == 1
    assert f"{first_pin(default_repo)} 99.0.0: not in the registry" in err


def test_pack_absent_from_registry_fails(tmp_path, default_repo, capsys):
    registry = pins_registry(tmp_path, default_repo)
    doc = yaml.safe_load(registry.read_text())
    doc["plugins"] = doc["plugins"][1:]
    write(registry, doc)
    code, err = run_pins(default_repo, registry, capsys)
    assert code == 1
    assert f"{first_pin(default_repo)}: not in the registry" in err


def test_bof_pack_pinned_ok(tmp_path, default_repo, capsys):
    """Plan 3 Task 8 drops the old "BOF stays core-owned until PR 5b" guard.
    A BOF pack with a registry entry is now a valid simaptic-default dep,
    provided default-set.yaml lists it (the pins/default-set check
    enforces that)."""

    def add_bof(config):
        config["dependencies"].append({"name": "bof-credentials", "version": "==1.0.0"})

    edit_plugin_yaml(default_repo, add_bof)
    # default-set must match the pins
    default_set_path = default_repo / "default-set.yaml"
    default_set = yaml.safe_load(default_set_path.read_text())
    default_set["packs"].append("bof-credentials")
    default_set_path.write_text(yaml.safe_dump(default_set, sort_keys=False))
    registry = pins_registry(tmp_path, default_repo)
    doc = yaml.safe_load(registry.read_text())
    doc["plugins"].append(
        {"name": "bof-credentials", "description": "b", "versions": [_form_entry()]}
    )
    write(registry, doc)
    code, err = run_pins(default_repo, registry, capsys)
    assert code == 0, err


def test_registry_key_fails(tmp_path, default_repo, capsys):
    edit_plugin_yaml(
        default_repo, lambda c: c["dependencies"][0].update(registry="simaptic")
    )
    code, err = run_pins(default_repo, pins_registry(tmp_path, default_repo), capsys)
    assert code == 1
    assert "sets registry" in err


@pytest.mark.parametrize("spec", [">=1.0.0", "", "~=1.0"])
def test_inexact_pin_fails(tmp_path, default_repo, capsys, spec):
    edit_plugin_yaml(default_repo, lambda c: c["dependencies"][0].update(version=spec))
    code, err = run_pins(default_repo, pins_registry(tmp_path, default_repo), capsys)
    assert code == 1
    assert "is not {name, version: ==X.Y.Z}" in err


@pytest.mark.parametrize(
    "key,value", [("main", "plugin.py"), ("modules_dir", "modules")]
)
def test_main_or_modules_dir_fails(tmp_path, default_repo, capsys, key, value):
    edit_plugin_yaml(default_repo, lambda c: c.update({key: value}))
    code, err = run_pins(default_repo, pins_registry(tmp_path, default_repo), capsys)
    assert code == 1
    assert f"must not set {key}" in err


def test_pins_must_equal_default_set(tmp_path, default_repo, capsys):
    registry = pins_registry(tmp_path, default_repo)
    dropped = []
    edit_plugin_yaml(
        default_repo, lambda c: dropped.append(c["dependencies"].pop()["name"])
    )
    code, err = run_pins(default_repo, registry, capsys)
    assert code == 1
    assert f"pins differ from default-set.yaml; not pinned: {dropped[0]}" in err


def test_registry_entry_disagreeing_with_plugin_yaml_fails(
    tmp_path, default_repo, capsys
):
    registry = pins_registry(tmp_path, default_repo)
    doc = yaml.safe_load(registry.read_text())
    config = yaml.safe_load((default_repo / "pack/plugin.yaml").read_text())
    meta = {
        **_form_entry(),
        "name": config["version"],
        "contents": [],
        "dependencies": config["dependencies"][:1],
    }
    doc["plugins"].append(
        {"name": "simaptic-default", "description": "d", "versions": [meta]}
    )
    write(registry, doc)
    code, err = run_pins(default_repo, registry, capsys)
    assert code == 1
    assert "lists different dependencies" in err


# --- publish_entry (metapackage mode) ----------------------------------------


def _publish(tmp_path, repo, registry, capsys):
    publish = _load("publish_entry_mod", ROOT / "ci/publish_entry.py")
    code = publish.main(
        [
            "--asset-url",
            ASSET,
            "--sha256",
            "a" * 64,
            "--pack-yaml",
            str(repo / "pack/plugin.yaml"),
            "--registry",
            str(registry),
        ]
    )
    capsys.readouterr()
    return code


def test_published_empire_default_entry_passes_check_form_and_pins(
    tmp_path, default_repo, capsys
):
    registry = pins_registry(tmp_path, default_repo)
    assert _publish(tmp_path, default_repo, registry, capsys) == 0
    doc = yaml.safe_load(registry.read_text())
    entry = next(p for p in doc["plugins"] if p["name"] == "simaptic-default")[
        "versions"
    ][0]
    config = yaml.safe_load((default_repo / "pack/plugin.yaml").read_text())
    assert entry["dependencies"] == config["dependencies"]
    assert "contents" not in entry
    assert check.check_form(doc, local=False) == []
    code, err = run_pins(default_repo, registry, capsys)
    assert (code, err) == (0, "")


def test_published_pack_entry_is_unchanged(tmp_path, capsys):
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "plugin.yaml").write_text(
        yaml.safe_dump({"name": "pack-a", "version": "1.0.0", "modules_dir": "modules"})
    )
    registry = tmp_path / "registry.yaml"
    repo = tmp_path
    assert _publish(tmp_path, repo, registry, capsys) == 0
    entry = yaml.safe_load(registry.read_text())["plugins"][0]["versions"][0]
    assert entry == {
        "name": "1.0.0",
        "tar_url": ASSET,
        "sha256": "a" * 64,
        "plugin_api": 1,
        "contents": ["modules"],
    }


def _publish_single(tmp_path, config, capsys):
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "plugin.yaml").write_text(yaml.safe_dump(config))
    registry = tmp_path / "registry.yaml"
    assert _publish(tmp_path, tmp_path, registry, capsys) == 0
    doc = yaml.safe_load(registry.read_text())
    return doc, doc["plugins"][0]["versions"][0]


def test_published_content_pack_entry_carries_dependencies(tmp_path, capsys):
    deps = [{"name": "csharp-core", "version": ">=1.1.0"}]
    doc, entry = _publish_single(
        tmp_path,
        {
            "name": "bof-a",
            "version": "1.0.0",
            "modules_dir": "modules",
            "dependencies": deps,
        },
        capsys,
    )
    assert entry["contents"] == ["modules"]
    assert entry["dependencies"] == deps
    assert check.check_form(doc, local=False) == []
    entry["dependencies"][0]["registry"] = "other"
    assert any("sets registry" in p for p in check.check_form(doc, local=False))


def test_published_content_pack_without_dependencies_has_no_key(tmp_path, capsys):
    _, entry = _publish_single(
        tmp_path,
        {"name": "bof-a", "version": "1.0.0", "modules_dir": "modules"},
        capsys,
    )
    assert "dependencies" not in entry


def test_published_plugin_pack_entry_has_main_contents(tmp_path, capsys):
    _, entry = _publish_single(
        tmp_path,
        {"name": "agent-c", "version": "1.0.0", "main": "plugin.py", "plugin_api": 1},
        capsys,
    )
    assert entry["contents"] == ["main"]
    assert "modules" not in entry


def test_published_plugin_pack_entry_passes_check_form(tmp_path, capsys):
    doc, _ = _publish_single(
        tmp_path,
        {"name": "agent-c", "version": "1.0.0", "main": "plugin.py", "plugin_api": 1},
        capsys,
    )
    assert check.check_form(doc, local=False) == []


def test_published_plugin_pack_with_dependencies_is_not_a_metapackage(tmp_path, capsys):
    deps = [{"name": "csharp-core", "version": ">=1.0.0"}]
    _, entry = _publish_single(
        tmp_path,
        {
            "name": "agent-c",
            "version": "1.0.0",
            "main": "plugin.py",
            "plugin_api": 1,
            "dependencies": deps,
        },
        capsys,
    )
    assert entry["contents"] == ["main"]
    assert entry["dependencies"] == deps


def test_published_main_and_modules_pack(tmp_path):
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "mixed",
                "version": "1.0.0",
                "main": "plugin.py",
                "modules_dir": "modules",
            }
        )
    )
    registry = tmp_path / "registry.yaml"
    publish = _load("publish_entry_mod", ROOT / "ci/publish_entry.py")
    code = publish.main(
        [
            "--asset-url",
            ASSET,
            "--sha256",
            "a" * 64,
            "--pack-yaml",
            str(pack / "plugin.yaml"),
            "--registry",
            str(registry),
            "--modules",
            '["x"]',
        ]
    )
    assert code == 0
    entry = yaml.safe_load(registry.read_text())["plugins"][0]["versions"][0]
    assert entry["contents"] == ["main", "modules"]
    assert entry["modules"] == ["x"]


def test_bof_pack_in_registry_empire_default_entry_ok(reg, capsys):
    """Plan 3 Task 8: BOF packs may be dependencies of the registry's
    simaptic-default metapackage. The form check used to reject bof-*; it
    no longer does."""
    tmp_path, base_doc, base = reg
    head = copy.deepcopy(base_doc)
    meta = entry(tmp_path, "simaptic-default", deps=[("pack-a", "1.0.0")])
    meta["dependencies"][0]["name"] = "bof-credentials"
    head["plugins"].append(document(("simaptic-default", [meta]))["plugins"][0])
    # The pack-a dep was renamed; also add a bof-credentials plugin entry so the
    # dep resolves.
    head["plugins"].append(
        {
            "name": "bof-credentials",
            "description": "b",
            "versions": [
                {
                    "name": "1.0.0",
                    **{
                        k: v
                        for k, v in head["plugins"][-2]["versions"][0].items()
                        if k != "name"
                    },
                }
            ],
        }
    )
    # Without any BOF-specific guard, a bof-* pinned dep with a matching
    # registry entry is accepted at the form stage.
    run(tmp_path, base, head, "--local-rehearsal")
    err = capsys.readouterr().err
    assert "pins BOF pack" not in err, err
    # Other checks may still reject (e.g. export dry-run), so we only assert
    # the BOF guard is gone.


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
