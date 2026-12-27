"""Self-test of the pack CI job scripts: ``pack-ok`` passes every job and each
deliberately bad copy is rejected by the job that owns the rule.

    SIMAPTIC_CHECKOUT=<v8 checkout> uv run --project <simaptic-ce>/server --no-sync pytest tests/test_ci.py -v

``validate`` and ``generate`` need a Simaptic checkout (``SIMAPTIC_CHECKOUT``,
default ``../../simaptic-ce/blenny`` beside this repo's parent).
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import ci_common  # noqa: E402
import drift  # noqa: E402
import generate  # noqa: E402
import metadata  # noqa: E402
import package  # noqa: E402
import prove_plugin  # noqa: E402
import publish_entry  # noqa: E402
import run_all  # noqa: E402
import validate  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/pack-ok"
PLUGIN_FIXTURE = ROOT / "tests/fixtures/plugin-ok"
SIMAPTIC_CE = Path(
    os.environ.get("SIMAPTIC_CHECKOUT", ROOT.parent.parent / "simaptic-ce/blenny")
).resolve()
CORE_SOURCE = (
    "server/src/simaptic/server/data/module_source/situational_awareness/network/powerview.ps1"
)
MODULES = "pack/modules/powershell/cifix"
SHA = "a" * 64
ASSET = "https://api.github.com/repos/Simaptic-Labs/simaptic-pack-ci-fixture/releases/assets/1"

needs_simaptic_ce = pytest.mark.skipif(
    not (SIMAPTIC_CE / "simaptic").is_file(),
    reason="set SIMAPTIC_CHECKOUT to a simaptic-ce checkout",
)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture(scope="session")
def ci_repo(tmp_path_factory):
    """A stand-in simaptic-pack-ci whose commit holds the shared-sources manifest."""
    repo = tmp_path_factory.mktemp("ci-repo")
    git(repo, "init", "-q")
    digest = (FIXTURE / "shared-sources.lock").read_text()
    digest = yaml.safe_load(digest)["files"]["cifix/clean.ps1"]
    (repo / "shared-sources.yaml").write_text(
        yaml.safe_dump({"cifix/clean.ps1": {"packs": ["ci-fixture"], "sha256": digest}})
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "manifest")
    return repo, git(repo, "rev-parse", "HEAD")


@pytest.fixture
def pack(tmp_path, ci_repo):
    """A fresh copy of pack-ok as a git repo tagged v1.0.0."""
    repo = tmp_path / "pack-repo"
    shutil.copytree(FIXTURE, repo)
    lock = yaml.safe_load((repo / "shared-sources.lock").read_text())
    lock["simaptic_pack_ci"] = ci_repo[1]
    (repo / "shared-sources.lock").write_text(yaml.safe_dump(lock))
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    git(repo, "tag", "v1.0.0")
    return repo


@pytest.fixture
def plugin_pack(tmp_path):
    """A fresh copy of plugin-ok as a git repo tagged v1.0.0."""
    repo = tmp_path / "plugin-pack-repo"
    shutil.copytree(PLUGIN_FIXTURE, repo)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    git(repo, "tag", "v1.0.0")
    return repo


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "registry.yaml"
    path.write_text("{}\n")
    return path


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def run_validate(pack):
    return validate.main([str(pack), "--simaptic-ce", str(SIMAPTIC_CE)])


def run_drift(pack, ci_repo):
    return drift.main([str(pack), "--ci-repo", str(ci_repo[0])])


def run_validate_plugin(pack):
    return validate.main([str(pack), "--simaptic-ce", str(SIMAPTIC_CE), "--plugin"])


# --- plugin packs ---------------------------------------------------------


def test_pack_kind_plugin(plugin_pack):
    assert ci_common.pack_kind(plugin_pack) == "plugin"


def test_pack_kind_modules(pack):
    assert ci_common.pack_kind(pack) == "modules"


def test_pack_kind_main_and_modules_is_modules(pack):
    edit(pack / "pack/plugin.yaml", "modules_dir:", "main: plugin.py\nmodules_dir:")
    assert ci_common.pack_kind(pack) == "modules"


@pytest.mark.slow
@needs_simaptic_ce
def test_plugin_pack_validates_with_flag(plugin_pack, capsys):
    assert run_validate_plugin(plugin_pack) == 0, capsys.readouterr().err


@needs_simaptic_ce
def test_plugin_pack_without_flag_fails(plugin_pack, capsys):
    assert run_validate(plugin_pack) == 1
    assert "shared-sources.lock" in capsys.readouterr().err


@needs_simaptic_ce
def test_module_pack_with_plugin_flag_fails(pack, capsys):
    assert run_validate_plugin(pack) == 1
    err = capsys.readouterr().err
    assert "not a plugin pack" in err


@pytest.mark.slow
@needs_simaptic_ce
def test_plugin_flag_missing_main_file_fails(plugin_pack, capsys):
    (plugin_pack / "pack/plugin.py").unlink()
    assert run_validate_plugin(plugin_pack) == 1
    assert "does not have a valid main file" in capsys.readouterr().err


# --- pack-ok passes -------------------------------------------------------


@needs_simaptic_ce
def test_pack_ok_validates(pack, capsys):
    assert run_validate(pack) == 0, capsys.readouterr().err


def test_pack_ok_drift_and_metadata(pack, ci_repo, registry, capsys):
    assert run_drift(pack, ci_repo) == 0, capsys.readouterr().err
    assert (
        metadata.main([str(pack), "--registry", str(registry), "--tag", "v1.0.0"]) == 0
    )


def test_pack_ok_package(pack, tmp_path, capsys):
    out = tmp_path / "out"
    assert package.main([str(pack), "--tag", "v1.0.0", "--out", str(out)]) == 0
    tarball = out / "ci_fixture-1.0.0.tar.gz"
    assert tarball.is_file() and (out / "ci_fixture-1.0.0.tar.gz.sha256").is_file()
    again = tmp_path / "again"
    package.main([str(pack), "--tag", "v1.0.0", "--out", str(again)])
    assert (again / tarball.name).read_bytes() == tarball.read_bytes()
    import tarfile

    with tarfile.open(tarball) as tar:
        names = tar.getnames()
    assert names == sorted(names) and "plugin.yaml" in names
    assert not any(n.startswith(("pack/", ".git")) for n in names)


@pytest.mark.slow
@needs_simaptic_ce
def test_pack_ok_generates_and_run_all(pack, ci_repo, registry, capsys):
    assert (
        run_all.main(
            [
                str(pack),
                "--simaptic-ce",
                str(SIMAPTIC_CE),
                "--registry",
                str(registry),
                "--ci-repo",
                str(ci_repo[0]),
            ]
        )
        == 0
    )


# --- metadata -------------------------------------------------------------


def test_tag_version_mismatch_fails_metadata(pack, registry, capsys):
    assert (
        metadata.main([str(pack), "--registry", str(registry), "--tag", "v1.0.1"]) == 1
    )
    assert "does not equal v1.0.0" in capsys.readouterr().err


def test_version_not_newer_than_registry_fails_metadata(pack, registry, capsys):
    registry.write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "plugins": [
                    {
                        "name": "ci-fixture",
                        "versions": [{"name": "1.0.0"}, {"name": "0.9.0"}],
                    }
                ],
            }
        )
    )
    assert metadata.main([str(pack), "--registry", str(registry), "--release"]) == 1
    assert "not newer" in capsys.readouterr().err


def test_missing_changelog_section_fails_metadata(pack, registry, capsys):
    edit(pack / "pack/plugin.yaml", "version: 1.0.0", "version: 1.1.0")
    assert metadata.main([str(pack), "--registry", str(registry), "--release"]) == 1
    assert "CHANGELOG.md has no '## [1.1.0]'" in capsys.readouterr().err


def test_unbumped_version_passes_metadata_outside_a_release(pack, registry):
    registry.write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "plugins": [{"name": "ci-fixture", "versions": [{"name": "1.0.0"}]}],
            }
        )
    )
    edit(
        pack / "pack/plugin.yaml", "version: 1.0.0", "version: 1.1.0"
    )  # no changelog section
    assert metadata.main([str(pack), "--registry", str(registry)]) == 0
    edit(pack / "pack/plugin.yaml", "version: 1.1.0", "version: 1.0.0")
    assert metadata.main([str(pack), "--registry", str(registry)]) == 0
    assert metadata.main([str(pack), "--registry", str(registry), "--release"]) == 1


def test_unparseable_changelog_fails_metadata_everywhere(pack, registry):
    (pack / "CHANGELOG.md").write_text("no sections\n")
    assert metadata.main([str(pack), "--registry", str(registry)]) == 1


def test_bad_version_format_fails_metadata(pack, registry, capsys):
    edit(pack / "pack/plugin.yaml", "version: 1.0.0", "version: 1.0")
    assert metadata.main([str(pack), "--registry", str(registry)]) == 1


# --- validate -------------------------------------------------------------


@needs_simaptic_ce
def test_yaml_outside_roots_fails_validate(pack, capsys):
    other = pack / "pack/modules/powershell/elsewhere"
    other.mkdir(parents=True)
    shutil.copy(pack / MODULES / "plain.yaml", other / "plain.yaml")
    assert run_validate(pack) == 1
    assert "outside the pack's roots" in capsys.readouterr().err


@needs_simaptic_ce
def test_unresolvable_script_path_fails_validate(pack, capsys):
    edit(
        pack / MODULES / "plain.yaml",
        "script_path: cifix/clean.ps1",
        "script_path: cifix/missing.ps1",
    )
    assert run_validate(pack) == 1
    assert "script_path 'cifix/missing.ps1'" in capsys.readouterr().err


@needs_simaptic_ce
def test_unresolvable_literal_fails_validate(pack, capsys):
    edit(pack / MODULES / "gen.py", '"cifix/clean.ps1"', '"cifix/missing.ps1"')
    assert run_validate(pack) == 1
    assert "source path 'cifix/missing.ps1'" in capsys.readouterr().err


@needs_simaptic_ce
def test_unpaired_python_fails_validate(pack, capsys):
    (pack / MODULES / "helper.py").write_text("X = 1\n")
    (pack / "pack/stray.py").write_text("X = 1\n")
    assert run_validate(pack) == 1
    err = capsys.readouterr().err
    assert "helper.py" in err and "stray.py" in err


@needs_simaptic_ce
def test_bof_path_that_does_not_resolve_fails_validate(pack, capsys):
    edit(
        pack / MODULES / "plain.yaml",
        "script_path: cifix/clean.ps1",
        "script_path: ''\nbof:\n  x86: cifix/a.x86.o\n  x64: cifix/a.x64.o",
    )
    assert run_validate(pack) == 1
    assert "bof.x86" in capsys.readouterr().err


def _add_bof_module(pack):
    (pack / MODULES / "abof.yaml").write_text(
        "name: abof\nlanguage: bof\nbof:\n  x86: ''\n  x64: cifix/a.x64.o\n"
    )


def _set_plugin_yaml(pack, **fields):
    path = pack / "pack/plugin.yaml"
    config = yaml.safe_load(path.read_text())
    config.update(fields)
    path.write_text(yaml.safe_dump(config))


def _bof_dependency_problems(pack):
    root = pack / "pack"
    return validate.check_bof_dependency(pack, root, root / "modules")


def test_bof_pack_without_csharp_core_dependency_fails(pack):
    _add_bof_module(pack)
    problems = _bof_dependency_problems(pack)
    assert len(problems) == 1
    assert "csharp-core" in problems[0]
    assert "abof.yaml" in problems[0]


def test_bof_pack_with_csharp_core_dependency_passes(pack):
    _add_bof_module(pack)
    _set_plugin_yaml(pack, dependencies=[{"name": "csharp-core", "version": ">=1.1.0"}])
    assert _bof_dependency_problems(pack) == []


def test_bof_pack_with_other_dependencies_only_fails(pack):
    _add_bof_module(pack)
    _set_plugin_yaml(pack, dependencies=[{"name": "csharp-ghostpack"}])
    assert len(_bof_dependency_problems(pack)) == 1


def test_pack_without_bof_modules_needs_no_csharp_core(pack):
    assert _bof_dependency_problems(pack) == []


def test_csharp_core_itself_needs_no_csharp_core_dependency(pack):
    _add_bof_module(pack)
    _set_plugin_yaml(pack, name="csharp-core")
    assert _bof_dependency_problems(pack) == []


# --- drift ----------------------------------------------------------------


def test_drifted_shared_file_fails_drift(pack, ci_repo, capsys):
    (pack / "pack/module_source/cifix/clean.ps1").write_text("tampered\n")
    assert run_drift(pack, ci_repo) == 1
    assert "differs from the lock" in capsys.readouterr().err


def test_lock_not_matching_manifest_fails_drift(pack, ci_repo, capsys):
    lock = yaml.safe_load((pack / "shared-sources.lock").read_text())
    lock["files"]["cifix/clean.ps1"] = SHA
    (pack / "shared-sources.lock").write_text(yaml.safe_dump(lock))
    assert run_drift(pack, ci_repo) == 1
    assert "manifest" in capsys.readouterr().err


def test_lock_at_unknown_commit_fails_drift(pack, ci_repo, capsys):
    edit(pack / "shared-sources.lock", ci_repo[1], "b" * 40)
    assert run_drift(pack, ci_repo) == 1


# --- generate (read audit) ------------------------------------------------


def _generate_with(pack, body):
    (pack / MODULES / "gen.py").write_text(
        "from pathlib import Path\n\n"
        "from simaptic.server.core.module_context import ModuleContext\n\n\n"
        "class Module:\n    @staticmethod\n    def generate(context: ModuleContext):\n"
        f"{body}\n        return context.finish(' # ' + str(note))\n"
    )
    return generate.main([str(pack), "--simaptic-ce", str(SIMAPTIC_CE)])


def _assert_checkout_rootdir(out):
    """The run must use the checkout's pytest.ini; a mis-parsed ``--pack PATH``
    moves the rootdir elsewhere and the failure would be for another reason."""
    assert f"rootdir: {SIMAPTIC_CE / 'server'}\n" in out
    assert "configfile: pytest.ini" in out


@pytest.mark.slow
@needs_simaptic_ce
def test_failing_module_fails_generate(pack, capsys):
    assert (
        _generate_with(pack, "        raise RuntimeError('boom')\n        note = 1")
        == 1
    )
    captured = capsys.readouterr()
    err = captured.err
    _assert_checkout_rootdir(captured.out)
    assert "pack generation failed (pytest exit 1)" in err
    assert (
        "error: E " in err and "cifix_gen" in err and "Error generating script" in err
    )
    assert "read outside" not in err


@pytest.mark.slow
@needs_simaptic_ce
@pytest.mark.skipif(
    not (SIMAPTIC_CE / CORE_SOURCE).is_file(),
    reason="checkout has no core module_source tree (module sources moved into packs)",
)
def test_core_source_read_fails_generate(pack, capsys):
    core = SIMAPTIC_CE / CORE_SOURCE
    body = f"        note = len(Path({str(core)!r}).read_bytes())"
    assert _generate_with(pack, body) == 1
    captured = capsys.readouterr()
    err = captured.err
    _assert_checkout_rootdir(captured.out)
    assert "read outside the installed pack's module_source" in err
    assert str(core) in err
    assert "Error generating script" not in err


def test_generate_passes_pack_as_one_argument(pack, tmp_path, monkeypatch):
    """``--pack PATH`` as two arguments is read by pytest as a path argument and
    moves the rootdir off the checkout; it must be one ``--pack=PATH`` argument."""
    simaptic_ce = tmp_path / "simaptic-ce"
    (simaptic_ce / "server/src/simaptic/test").mkdir(parents=True)
    (simaptic_ce / generate.SERVER / generate.TEST).write_text("")
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        return subprocess.CompletedProcess(command, 0, stdout="ok\n")

    monkeypatch.setattr(generate.subprocess, "run", fake_run)
    assert generate.main([str(pack), "--simaptic-ce", str(simaptic_ce)]) == 0
    root = (pack / "pack").resolve()
    assert f"--pack={root}" in seen["command"]
    assert "--pack" not in seen["command"]
    assert str(root) not in seen["command"]


def test_generate_prune_on_artifact_layout(tmp_path, monkeypatch):
    """``--artifact --prune``: prune() must operate on the extracted-tarball
    layout (plugin.yaml at <artifact>/plugin.yaml, modules at
    <artifact>/modules/) — not call pack_root() which expects <repo>/pack/
    and would fail on an artifact.
    """
    simaptic_ce = tmp_path / "simaptic-ce"
    (simaptic_ce / "server/src/simaptic/test").mkdir(parents=True)
    (simaptic_ce / generate.SERVER / generate.TEST).write_text("")
    (simaptic_ce / "server/src/simaptic/server/modules/bof/credentials").mkdir(parents=True)
    (simaptic_ce / "server/src/simaptic/server/modules/bof/credentials/nanodump.yaml").write_text(
        "name: nanodump"
    )
    (simaptic_ce / "server/src/simaptic/server/data/module_source/bof").mkdir(parents=True)
    extracted = tmp_path / "artifact"
    (extracted / "modules/bof/credentials").mkdir(parents=True)
    (extracted / "plugin.yaml").write_text(
        yaml.safe_dump({"name": "Pack Fixture", "version": "1.2.3"})
    )
    (extracted / "modules/bof/credentials/nanodump.yaml").write_text("name: nanodump")
    monkeypatch.setattr(
        generate.subprocess,
        "run",
        lambda c, **k: subprocess.CompletedProcess(c, 0, stdout="ok\n"),
    )
    assert (
        generate.main(
            [str(extracted), "--simaptic-ce", str(simaptic_ce), "--artifact", "--prune"]
        )
        == 0
    )
    # Prune removed the matching core module YAML and the whole module_source tree.
    assert not (
        simaptic_ce / "server/src/simaptic/server/modules/bof/credentials/nanodump.yaml"
    ).exists()
    assert not (simaptic_ce / "server/src/simaptic/server/data/module_source").exists()


def test_generate_accepts_extracted_artifact(tmp_path, monkeypatch):
    """``--artifact``: the positional argument is an extracted release tarball
    (the plugin root with plugin.yaml, modules/, module_source/ at its top),
    not a pack repository. ``--pack`` is still the resolved directory."""
    simaptic_ce = tmp_path / "simaptic-ce"
    (simaptic_ce / "server/src/simaptic/test").mkdir(parents=True)
    (simaptic_ce / generate.SERVER / generate.TEST).write_text("")
    extracted = tmp_path / "artifact"
    (extracted / "modules").mkdir(parents=True)
    (extracted / "plugin.yaml").write_text(
        yaml.safe_dump({"name": "Pack Fixture", "version": "1.2.3"})
    )
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        return subprocess.CompletedProcess(command, 0, stdout="ok\n")

    monkeypatch.setattr(generate.subprocess, "run", fake_run)
    assert generate.main([str(extracted), "--simaptic-ce", str(simaptic_ce), "--artifact"]) == 0
    assert f"--pack={extracted.resolve()}" in seen["command"]


def test_generate_failure_names_the_cause(pack, tmp_path, monkeypatch, capsys):
    simaptic_ce = tmp_path / "simaptic-ce"
    (simaptic_ce / "server/src/simaptic/test").mkdir(parents=True)
    (simaptic_ce / generate.SERVER / generate.TEST).write_text("")
    out = (
        "E   AssertionError: m [powershell]: read outside the installed pack's "
        "module_source (/x): /core/powerview.ps1\n"
        "ERROR    simaptic.server.core.module_service:x.py:1 noise\n"
        "FAILED src/simaptic/test/test_pack_generation.py::test_pack_generation[m]\n"
    )
    monkeypatch.setattr(
        generate.subprocess,
        "run",
        lambda c, **k: subprocess.CompletedProcess(c, 1, stdout=out),
    )
    assert generate.main([str(pack), "--simaptic-ce", str(simaptic_ce)]) == 1
    err = capsys.readouterr().err
    assert (
        "read outside" in err
        and "FAILED src/simaptic/test" in err
        and "noise" not in err
    )


# --- package and publish_entry -------------------------------------------


def test_package_refuses_missing_tag_and_dirty_tree(pack, tmp_path, capsys):
    out = tmp_path / "out"
    edit(pack / "pack/plugin.yaml", "version: 1.0.0", "version: 1.0.1")
    assert package.main([str(pack), "--tag", "v1.0.1", "--out", str(out)]) == 1
    assert "does not exist" in capsys.readouterr().err
    git(pack, "tag", "v1.0.1")
    assert package.main([str(pack), "--tag", "v1.0.1", "--out", str(out)]) == 1
    assert "uncommitted" in capsys.readouterr().err
    assert package.main([str(pack), "--tag", "v1.0.0", "--out", str(out)]) == 1


def test_publish_entry_appends_and_refuses_duplicates(pack, registry, capsys):
    args = [
        "--asset-url",
        ASSET,
        "--sha256",
        SHA,
        "--pack-yaml",
        str(pack / "pack/plugin.yaml"),
        "--registry",
        str(registry),
    ]
    assert publish_entry.main(args) == 0
    assert "+++ registry.yaml (after)" in capsys.readouterr().out
    entry = yaml.safe_load(registry.read_text())["plugins"][0]["versions"][0]
    assert entry == {
        "name": "1.0.0",
        "tar_url": ASSET,
        "sha256": SHA,
        "plugin_api": 1,
        "contents": ["modules"],
    }
    assert publish_entry.main(args) == 1
    assert "already in the registry" in capsys.readouterr().err


DIRECT_ASSET = "https://github.com/Simaptic-Labs/simaptic-pack-ci-fixture/releases/download/v2.0.0/ci_fixture-2.0.0.tar.gz"


def test_publish_entry_accepts_direct_download_url(pack, registry, capsys):
    args = [
        "--asset-url",
        DIRECT_ASSET,
        "--sha256",
        SHA,
        "--pack-yaml",
        str(pack / "pack/plugin.yaml"),
        "--registry",
        str(registry),
    ]
    assert publish_entry.main(args) == 0
    entry = yaml.safe_load(registry.read_text())["plugins"][0]["versions"][0]
    assert entry["tar_url"] == DIRECT_ASSET


def _config(**extra):
    return {"name": "pack-x", "version": "1.0.0", "plugin_api": 1, **extra}


def _version(registry):
    return registry["plugins"][0]["versions"][0]


def test_add_entry_writes_modules_for_content_pack():
    config = _config(
        modules_dir="modules", dependencies=[{"name": "d", "version": "==1.0.0"}]
    )
    entry = _version(publish_entry.add_entry({}, config, ASSET, SHA, modules=["a_b"]))
    assert entry["modules"] == ["a_b"]
    assert list(entry) == [
        "name",
        "tar_url",
        "sha256",
        "plugin_api",
        "contents",
        "dependencies",
        "modules",
    ]


def test_add_entry_omits_modules_for_metapackage():
    config = _config(dependencies=[{"name": "d", "version": "==1.0.0"}])
    entry = _version(publish_entry.add_entry({}, config, ASSET, SHA, modules=["a_b"]))
    assert "modules" not in entry


@pytest.mark.parametrize("modules", [None, []])
def test_add_entry_omits_empty_modules(modules):
    config = _config(modules_dir="modules")
    entry = _version(publish_entry.add_entry({}, config, ASSET, SHA, modules=modules))
    assert "modules" not in entry


def test_add_entry_copies_kind_and_language_on_create():
    config = _config(kind="agent", language="c", main="plugin.py")
    plugin = publish_entry.add_entry({}, config, ASSET, SHA)["plugins"][0]
    assert (plugin["kind"], plugin["language"]) == ("agent", "c")


def test_add_entry_omits_absent_kind_language():
    plugin = publish_entry.add_entry({}, _config(modules_dir="m"), ASSET, SHA)[
        "plugins"
    ][0]
    assert "kind" not in plugin and "language" not in plugin


def test_add_entry_existing_plugin_keeps_its_labels():
    registry = {"plugins": [{"name": "pack-x", "kind": "pack", "versions": []}]}
    config = _config(modules_dir="m", kind="agent", language="c")
    plugin = publish_entry.add_entry(registry, config, ASSET, SHA)["plugins"][0]
    assert plugin["kind"] == "pack"
    assert "language" not in plugin


def _publish_args(pack, registry, *extra):
    return [
        "--asset-url",
        ASSET,
        "--sha256",
        SHA,
        *extra,
        "--pack-yaml",
        str(pack / "pack/plugin.yaml"),
        "--registry",
        str(registry),
    ]


@pytest.mark.parametrize("text", ['{"a": 1}', '["a", ""]', '["a", 1]', "not json", ""])
def test_publish_entry_refuses_bad_modules_json(pack, registry, capsys, text):
    assert publish_entry.main(_publish_args(pack, registry, "--modules", text)) == 1
    assert yaml.safe_load(registry.read_text()) == {}


def test_publish_entry_reads_modules_json(pack, registry):
    args = _publish_args(pack, registry, "--modules", '["a_b", "c_d"]')
    assert publish_entry.main(args) == 0
    entry = yaml.safe_load(registry.read_text())["plugins"][0]["versions"][0]
    assert entry["modules"] == ["a_b", "c_d"]


@pytest.mark.parametrize(
    "url,sha",
    [
        ("https://github.com/Simaptic-Labs/x/releases/download/v1/x.tar.gz", SHA),
        ("https://api.github.com/repos/evil/x/releases/assets/1", SHA),
        (ASSET, "xyz"),
    ],
)
def test_publish_entry_refuses_bad_urls_and_digests(pack, registry, url, sha):
    args = [
        "--asset-url",
        url,
        "--sha256",
        sha,
        "--pack-yaml",
        str(pack / "pack/plugin.yaml"),
        "--registry",
        str(registry),
    ]
    assert publish_entry.main(args) == 1
    assert yaml.safe_load(registry.read_text()) == {}


# --- run_all --------------------------------------------------------------


@needs_simaptic_ce
def test_run_all_reports_every_failing_job(pack, ci_repo, registry, capsys):
    (pack / "pack/module_source/cifix/clean.ps1").write_text("tampered\n")
    edit(
        pack / MODULES / "plain.yaml",
        "script_path: cifix/clean.ps1",
        "script_path: cifix/missing.ps1",
    )
    code = run_all.main(
        [
            str(pack),
            "--simaptic-ce",
            str(SIMAPTIC_CE),
            "--registry",
            str(registry),
            "--ci-repo",
            str(ci_repo[0]),
            "--skip",
            "generate",
        ]
    )
    assert code == 1
    assert "FAILED validate, drift" in capsys.readouterr().out


@needs_simaptic_ce
def test_core_data_literal_is_noted_but_core_module_source_is_not(pack, capsys):
    generator = pack / MODULES / "gen.py"
    generator.write_text(
        generator.read_text() + '\nDATA = "data/misc/python_modules/mss.zip"\n'
    )
    assert run_validate(pack) == 0, capsys.readouterr().err
    assert (
        "note: pack/modules/powershell/cifix/gen.py reads core file data/misc/python_modules/mss.zip"
        in capsys.readouterr().out
    )
    generator.write_text(
        generator.read_text()
        + '\nLEAK = "situational_awareness/network/powerview.ps1"\n'
    )
    assert run_validate(pack) == 1
    assert "situational_awareness/network/powerview.ps1" in capsys.readouterr().err


# --- workflow wiring (pack.yml) ---------------------------------------------

WORKFLOW = ROOT / ".github/workflows/pack.yml"


def _jobs():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _step(job, name):
    return next(s for s in _jobs()[job]["steps"] if s.get("name") == name)


def _names(job):
    return [s.get("name") for s in _jobs()[job]["steps"]]


def test_csharp_build_fetches_references_before_compile():
    names = _names("csharp-build")
    fetch = "Fetch pinned reference assemblies"
    assert names.index(
        "Scrub credentials before pack content is compiled"
    ) < names.index(fetch)
    assert names.index(fetch) < names.index(
        "Compile with the engine's bundled copies of the pack's libraries hidden"
    )
    run = _step("csharp-build", fetch)["run"]
    assert (
        "python ci/ci/fetch_references.py pack-repo "
        "--manifest csharp-build-meta/references.manifest" in run
    )
    up = _step("csharp-build", "Upload fetched reference assemblies")
    assert up["with"]["name"] == "csharp-references"
    assert up["with"]["path"] == "pack-repo/pack/module_source/references/nuget/"
    assert up["with"]["if-no-files-found"] == "ignore"


@pytest.mark.parametrize("job", ["validate", "generate", "package"])
def test_reference_artifact_restored_in_validate_generate_package(job):
    check = _step(job, "Check for fetched references")
    assert "csharp-build-meta/references.manifest" in check["run"]
    assert "present=true" in check["run"]
    restore = _step(job, "Restore fetched reference assemblies")
    assert restore["with"]["name"] == "csharp-references"
    assert restore["with"]["path"] == "pack-repo/pack/module_source/references/nuget"
    assert f"steps.{check['id']}.outputs.present == 'true'" in restore["if"]


def test_package_concatenates_references_manifest():
    run = _step("package", "Build the source + BOF archive")["run"]
    assert "csharp-build-meta/references.manifest" in run
    assert (
        ">> built.manifest" in run.split("references.manifest", 1)[1].split("\n", 1)[0]
    )


# --- prove_plugin ---------------------------------------------------------


def _extract_plugin(repo, tmp_path):
    import tarfile

    out = tmp_path / "out"
    assert package.main([str(repo), "--tag", "v1.0.0", "--out", str(out)]) == 0
    root = tmp_path / "extracted"
    with tarfile.open(next(out.glob("*.tar.gz"))) as tar:
        tar.extractall(root, filter="data")
    return root


def _prove(root):
    return prove_plugin.main([str(root), "--simaptic-ce", str(SIMAPTIC_CE)])


@pytest.mark.slow
@needs_simaptic_ce
def test_prove_plugin_ok(plugin_pack, tmp_path, capsys):
    assert _prove(_extract_plugin(plugin_pack, tmp_path)) == 0, capsys.readouterr().err


@pytest.mark.slow
@needs_simaptic_ce
def test_prove_plugin_import_error_fails(plugin_pack, tmp_path, capsys):
    (plugin_pack / "pack/plugin.py").write_text("import does_not_exist_xyz\n")
    git(plugin_pack, "commit", "-qam", "bad")
    git(plugin_pack, "tag", "-f", "v1.0.0")
    assert _prove(_extract_plugin(plugin_pack, tmp_path)) == 1
    assert "does_not_exist_xyz" in capsys.readouterr().err


@pytest.mark.slow
@needs_simaptic_ce
def test_prove_plugin_imports_main_under_sqlite(
    plugin_pack, tmp_path, monkeypatch, capsys
):
    # A runner has no MySQL: importing Simaptic core must not reach for it.
    monkeypatch.setenv("DATABASE_USE", "mysql")
    plugin = plugin_pack / "pack/plugin.py"
    plugin.write_text(
        'import os\nassert os.environ["DATABASE_USE"] == "sqlite"\n'
        + plugin.read_text()
    )
    git(plugin_pack, "commit", "-qam", "assert sqlite")
    git(plugin_pack, "tag", "-f", "v1.0.0")
    assert _prove(_extract_plugin(plugin_pack, tmp_path)) == 0, capsys.readouterr().err


@pytest.mark.slow
@needs_simaptic_ce
def test_prove_plugin_no_main_class_fails(plugin_pack, tmp_path, capsys):
    (plugin_pack / "pack/plugin.py").write_text("X = 1\n")
    git(plugin_pack, "commit", "-qam", "bad")
    git(plugin_pack, "tag", "-f", "v1.0.0")
    assert _prove(_extract_plugin(plugin_pack, tmp_path)) == 1
    assert "defines no Plugin class" in capsys.readouterr().err


@pytest.mark.slow
@needs_simaptic_ce
def test_prove_plugin_sibling_syntax_error_fails(plugin_pack, tmp_path, capsys):
    (plugin_pack / "pack/helper.py").write_text("def broken(:\n")
    git(plugin_pack, "add", "pack/helper.py")
    git(plugin_pack, "commit", "-qm", "bad sibling")
    git(plugin_pack, "tag", "-f", "v1.0.0")
    assert _prove(_extract_plugin(plugin_pack, tmp_path)) == 1
    assert "helper.py" in capsys.readouterr().err


@pytest.mark.slow
@needs_simaptic_ce
def test_prove_plugin_unreadable_py_is_reported_not_a_traceback(
    plugin_pack, tmp_path, capsys
):
    root = _extract_plugin(plugin_pack, tmp_path)
    (root / "broken.py").symlink_to(root / "does_not_exist.py")
    assert _prove(root) == 1
    err = capsys.readouterr().err
    assert "broken.py" in err
    assert "Traceback" not in err


@pytest.mark.slow
@needs_simaptic_ce
def test_prove_plugin_unexpected_config_error_is_reported(
    plugin_pack, tmp_path, capsys, monkeypatch
):
    root = _extract_plugin(plugin_pack, tmp_path)

    def boom(path):
        raise KeyError("name")

    monkeypatch.setattr(prove_plugin, "load_yaml", boom)
    assert _prove(root) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "KeyError" in err


def test_plugin_validate_invokes_the_simaptic_checkout_wrapper(tmp_path, monkeypatch):
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(validate.subprocess, "run", fake_run)
    simaptic_ce = tmp_path / "simaptic"
    validate.plugin_validate(tmp_path / "repo", simaptic_ce)
    assert seen["command"] == [
        str(simaptic_ce / "simaptic"),
        "plugin",
        "validate",
        str(tmp_path / "repo" / "pack"),
    ]
