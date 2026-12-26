"""Self-test of ``ci/package.py``'s built-files mode: one tarball containing
git-tracked pack files plus CI-built ``.o`` files whose paths are supplied
by a manifest. Covers determinism, membership checks, the no-tracked-``.o``
rule, YAML path resolution, shared-``.o`` handling and the non-BOF pass-through.

    uv run --project <simaptic-ce>/server --no-sync pytest tests/test_package_built.py -v
"""

import hashlib
import io
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import package  # noqa: E402


def _members(archive: bytes) -> dict[str, tuple[str, int, int]]:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        found = {}
        for member in tar.getmembers():
            if not member.isfile():
                continue
            data = tar.extractfile(member).read()
            found[member.name] = (
                hashlib.sha256(data).hexdigest(),
                member.mode,
                member.mtime,
            )
        return found


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, text=True, capture_output=True
    ).stdout


def _bof_pack(tmp_path, *, with_shared=False, with_bad_yaml=None, name="Pack Fixture"):
    """A minimal BOF pack git repo, tagged v1.2.3.

    Three modules: alpha (x64+x86), beta (x64 only), gamma (shared .o with alpha when
    with_shared=True). The ``.o`` files are NOT committed — they are "built by CI"
    and dropped in place for the test.
    """
    root = tmp_path / "pack-repo"
    pack = root / "pack"
    (pack / "module_source/bof/alpha").mkdir(parents=True)
    (pack / "module_source/bof/beta").mkdir(parents=True)
    (pack / "modules/bof/credentials").mkdir(parents=True)
    (pack / "plugin.yaml").write_text(
        yaml.safe_dump({"name": name, "version": "1.2.3"})
    )
    alpha_yaml = {"name": "alpha", "bof": {
        "x86": "bof/alpha/mod.x86.o",
        "x64": "bof/alpha/mod.x64.o",
    }}
    beta_yaml = {"name": "beta", "bof": {"x86": "", "x64": "bof/beta/mod.x64.o"}}
    (pack / "modules/bof/credentials/alpha.yaml").write_text(yaml.safe_dump(alpha_yaml))
    (pack / "modules/bof/credentials/beta.yaml").write_text(yaml.safe_dump(beta_yaml))
    if with_shared:
        gamma_yaml = {"name": "gamma", "bof": {
            "x86": "bof/alpha/mod.x86.o",
            "x64": "bof/alpha/mod.x64.o",
        }}
        (pack / "modules/bof/credentials/gamma.yaml").write_text(yaml.safe_dump(gamma_yaml))
    if with_bad_yaml is not None:
        (pack / "modules/bof/credentials/bad.yaml").write_text(yaml.safe_dump(with_bad_yaml))
    # git init + commit + tag
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ci@example.com")
    _git(root, "config", "user.name", "CI")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "tag", "v1.2.3")
    # Drop the "built" .o files (NOT tracked).
    (pack / "module_source/bof/alpha/mod.x64.o").write_bytes(b"\x00alpha-x64")
    (pack / "module_source/bof/alpha/mod.x86.o").write_bytes(b"\x00alpha-x86")
    (pack / "module_source/bof/beta/mod.x64.o").write_bytes(b"\x00beta-x64")
    return root


def _manifest(tmp_path, built_paths):
    f = tmp_path / "bofs.manifest"
    f.write_text("\n".join(built_paths) + "\n")
    return f


def test_tarball_includes_built_objects(tmp_path, capsys):
    repo = _bof_pack(tmp_path)
    out = tmp_path / "dist"
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x86.o",
        "pack/module_source/bof/beta/mod.x64.o",
    ])
    rc = package.main([
        str(repo), "--tag", "v1.2.3", "--out", str(out),
        "--built-manifest", str(manifest),
    ])
    assert rc == 0, capsys.readouterr().err
    archive = out / "pack_fixture-1.2.3.tar.gz"
    sidecar = out / "pack_fixture-1.2.3.tar.gz.sha256"
    assert archive.is_file()
    assert sidecar.is_file()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert sidecar.read_text() == f"{digest}  {archive.name}\n"
    members = _members(archive.read_bytes())
    # Git-tracked YAMLs are present.
    assert "modules/bof/credentials/alpha.yaml" in members
    assert "plugin.yaml" in members
    # CI-built .o files are present at pack-relative paths.
    assert "module_source/bof/alpha/mod.x64.o" in members
    assert "module_source/bof/alpha/mod.x86.o" in members
    assert "module_source/bof/beta/mod.x64.o" in members


def test_deterministic_with_built(tmp_path):
    repo = _bof_pack(tmp_path)
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x86.o",
        "pack/module_source/bof/beta/mod.x64.o",
    ])
    out_a = tmp_path / "a"
    out_b = tmp_path / "b"
    package.main([str(repo), "--tag", "v1.2.3", "--out", str(out_a), "--built-manifest", str(manifest)])
    package.main([str(repo), "--tag", "v1.2.3", "--out", str(out_b), "--built-manifest", str(manifest)])
    name = "pack_fixture-1.2.3.tar.gz"
    assert (out_a / name).read_bytes() == (out_b / name).read_bytes()


def test_tracked_object_rejected(tmp_path, capsys):
    repo = _bof_pack(tmp_path)
    pack = repo / "pack"
    # Add a committed .o anywhere under pack/.
    (pack / "module_source/bof/alpha/leftover.x64.o").write_bytes(b"\x00leftover")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "leftover")
    _git(repo, "tag", "-d", "v1.2.3")
    _git(repo, "tag", "v1.2.3")
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x86.o",
        "pack/module_source/bof/beta/mod.x64.o",
    ])
    rc = package.main([
        str(repo), "--tag", "v1.2.3", "--out", str(tmp_path / "dist"),
        "--built-manifest", str(manifest),
    ])
    assert rc == 1
    err = capsys.readouterr().err
    assert "leftover.x64.o" in err


def test_extra_non_bof_file_rejected(tmp_path, capsys):
    repo = _bof_pack(tmp_path)
    pack = repo / "pack"
    (pack / "module_source/bof/alpha/mod.x64.d").write_bytes(b"depfile")
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x86.o",
        "pack/module_source/bof/beta/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x64.d",
    ])
    rc = package.main([
        str(repo), "--tag", "v1.2.3", "--out", str(tmp_path / "dist"),
        "--built-manifest", str(manifest),
    ])
    assert rc == 1
    err = capsys.readouterr().err
    assert "mod.x64.d" in err


def test_missing_bof_object_fails(tmp_path, capsys):
    repo = _bof_pack(tmp_path)
    # Omit the alpha x86 .o from the manifest AND from disk so the YAML's
    # bof.x86 path cannot resolve inside the tarball.
    (repo / "pack/module_source/bof/alpha/mod.x86.o").unlink()
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/beta/mod.x64.o",
    ])
    rc = package.main([
        str(repo), "--tag", "v1.2.3", "--out", str(tmp_path / "dist"),
        "--built-manifest", str(manifest),
    ])
    assert rc == 1
    err = capsys.readouterr().err
    assert "alpha" in err and "mod.x86.o" in err


def test_shared_object_counted_once(tmp_path, capsys):
    repo = _bof_pack(tmp_path, with_shared=True)
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x86.o",
        "pack/module_source/bof/beta/mod.x64.o",
    ])
    out = tmp_path / "dist"
    rc = package.main([
        str(repo), "--tag", "v1.2.3", "--out", str(out),
        "--built-manifest", str(manifest),
    ])
    assert rc == 0, capsys.readouterr().err
    members = _members((out / "pack_fixture-1.2.3.tar.gz").read_bytes())
    # Only one copy of mod.x64.o / mod.x86.o even though two YAMLs point at them.
    assert sum(1 for n in members if n == "module_source/bof/alpha/mod.x64.o") == 1
    assert sum(1 for n in members if n == "module_source/bof/alpha/mod.x86.o") == 1


def test_traversal_in_manifest_rejected(tmp_path, capsys):
    # A path that uses .. to escape pack/module_source/bof/ must be rejected
    # even though it startswith("pack/module_source/bof/") and endswith(".o").
    repo = _bof_pack(tmp_path)
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x86.o",
        "pack/module_source/bof/beta/mod.x64.o",
        "pack/module_source/bof/../../leak.o",
    ])
    rc = package.main([
        str(repo), "--tag", "v1.2.3", "--out", str(tmp_path / "dist"),
        "--built-manifest", str(manifest),
    ])
    assert rc == 1
    err = capsys.readouterr().err
    assert ".." in err


def test_declared_built_paths(tmp_path):
    """declared_built_paths derives allowed-extras from the archive's module YAMLs.
    Bundle verify uses this in place of the build manifest (which exists only
    at the pack's build step)."""
    repo = _bof_pack(tmp_path, with_shared=True)
    manifest = _manifest(tmp_path, [
        "pack/module_source/bof/alpha/mod.x64.o",
        "pack/module_source/bof/alpha/mod.x86.o",
        "pack/module_source/bof/beta/mod.x64.o",
    ])
    out = tmp_path / "dist"
    rc = package.main([
        str(repo), "--tag", "v1.2.3", "--out", str(out),
        "--built-manifest", str(manifest),
    ])
    assert rc == 0
    archive = (out / "pack_fixture-1.2.3.tar.gz").read_bytes()
    paths = package.declared_built_paths(archive)
    # alpha yaml declares x64+x86, beta declares x64 only; gamma shares alpha's
    # paths. 3 distinct paths total (shared counted once).
    assert paths == {
        "module_source/bof/alpha/mod.x64.o",
        "module_source/bof/alpha/mod.x86.o",
        "module_source/bof/beta/mod.x64.o",
    }


def test_declared_built_paths_empty_for_non_bof_pack(tmp_path):
    """A pack with no module YAMLs that declare bof: returns an empty set."""
    root = tmp_path / "pack-repo"
    pack = root / "pack"
    (pack / "modules/stuff").mkdir(parents=True)
    (pack / "plugin.yaml").write_text(
        yaml.safe_dump({"name": "Script Pack", "version": "1.0.0"})
    )
    (pack / "modules/stuff/thing.yaml").write_text(yaml.safe_dump({"name": "thing"}))
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ci@example.com")
    _git(root, "config", "user.name", "CI")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "tag", "v1.0.0")
    out = tmp_path / "dist"
    rc = package.main([str(root), "--tag", "v1.0.0", "--out", str(out)])
    assert rc == 0
    archive = (out / "script_pack-1.0.0.tar.gz").read_bytes()
    assert package.declared_built_paths(archive) == set()


def test_tag_version_mismatch(tmp_path, capsys):
    # Moved from the deleted tests/test_ci_bof.py: a tag that does not match
    # the plugin.yaml version is rejected. Same check as before; verify it
    # still runs on the merged package.py.
    repo = _bof_pack(tmp_path)
    rc = package.main([str(repo), "--tag", "v9.9.9", "--out", str(tmp_path / "dist")])
    assert rc == 1
    assert "does not equal v1.2.3" in capsys.readouterr().err


def test_non_bof_pack_unchanged(tmp_path, capsys):
    # A non-BOF pack: no module_source/bof, no manifest flag.
    root = tmp_path / "pack-repo"
    pack = root / "pack"
    (pack / "modules/stuff").mkdir(parents=True)
    (pack / "plugin.yaml").write_text(
        yaml.safe_dump({"name": "Script Pack", "version": "1.0.0"})
    )
    (pack / "modules/stuff/thing.yaml").write_text(yaml.safe_dump({"name": "thing"}))
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ci@example.com")
    _git(root, "config", "user.name", "CI")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "tag", "v1.0.0")
    out = tmp_path / "dist"
    rc = package.main([str(root), "--tag", "v1.0.0", "--out", str(out)])
    assert rc == 0, capsys.readouterr().err
    archive = (out / "script_pack-1.0.0.tar.gz").read_bytes()
    members = _members(archive)
    # Members match a bare git archive of pack/ — every tracked file, no extras.
    assert set(members) == {"plugin.yaml", "modules/stuff/thing.yaml"}


def _prebuilt_pack(tmp_path):
    root = tmp_path / "prebuilt-repo"
    pack = root / "pack"
    (pack / "modules/stuff").mkdir(parents=True)
    (pack / "plugin.yaml").write_text(
        yaml.safe_dump({"name": "Cs Pack", "version": "1.0.0"})
    )
    (pack / "modules/stuff/thing.yaml").write_text(
        yaml.safe_dump({"name": "thing", "csharp": {"Prebuilt": "csharp/prebuilt/RunCoff.exe"}})
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "ci@example.com")
    _git(root, "config", "user.name", "CI")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _make_untracked(root, rel):
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"MZ")
    return Path(rel)


def test_declared_built_paths_includes_prebuilt(tmp_path):
    root = _prebuilt_pack(tmp_path)
    _git(root, "tag", "v1.0.0")
    built = _make_untracked(root, "pack/module_source/csharp/prebuilt/RunCoff.exe")
    manifest = _manifest(tmp_path, [built.as_posix()])
    out = tmp_path / "dist"
    assert (
        package.main(
            [str(root), "--tag", "v1.0.0", "--out", str(out),
             "--built-manifest", str(manifest)]
        )
        == 0
    )
    archive = (out / "cs_pack-1.0.0.tar.gz").read_bytes()
    assert package.declared_built_paths(archive) == {
        "module_source/csharp/prebuilt/RunCoff.exe"
    }


def test_check_built_accepts_untracked_prebuilt_exe(tmp_path):
    root = _prebuilt_pack(tmp_path)
    built = _make_untracked(root, "pack/module_source/csharp/prebuilt/RunCoff.exe")
    assert package.check_built(root, [built]) == []


def test_check_built_rejects_committed_exe(tmp_path):
    root = _prebuilt_pack(tmp_path)
    built = _make_untracked(root, "pack/module_source/csharp/prebuilt/RunCoff.exe")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "oops")
    problems = package.check_built(root, [built])
    assert any("committed .exe under pack/" in p for p in problems)


def test_check_built_allows_committed_payload_exe(tmp_path):
    # A module payload (invoke_ntsd uploads ntsd_x64.exe), not a C# build output.
    root = _prebuilt_pack(tmp_path)
    _make_untracked(root, "pack/module_source/code_execution/ntsd_x64.exe")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "payload")
    assert package.check_built(root, []) == []


def test_check_built_rejects_exe_outside_prefix(tmp_path):
    root = _prebuilt_pack(tmp_path)
    built = _make_untracked(root, "pack/module_source/csharp/RunCoff.exe")
    problems = package.check_built(root, [built])
    assert any("must be under" in p for p in problems)


def test_check_built_rejects_dotdot_exe(tmp_path):
    root = _prebuilt_pack(tmp_path)
    built = Path("pack/module_source/csharp/prebuilt/../x.exe")
    problems = package.check_built(root, [built])
    assert any("parent-dir traversal" in p for p in problems)



def test_tarball_includes_built_prebuilt_exe(tmp_path, capsys):
    root = _prebuilt_pack(tmp_path)
    _git(root, "tag", "v1.0.0")
    built = _make_untracked(root, "pack/module_source/csharp/prebuilt/RunCoff.exe")
    manifest = _manifest(tmp_path, [built.as_posix()])
    out = tmp_path / "dist"
    rc = package.main(
        [str(root), "--tag", "v1.0.0", "--out", str(out),
         "--built-manifest", str(manifest)]
    )
    assert rc == 0, capsys.readouterr().err
    members = _members((out / "cs_pack-1.0.0.tar.gz").read_bytes())
    assert "module_source/csharp/prebuilt/RunCoff.exe" in members


def test_packaging_fails_when_prebuilt_not_built(tmp_path, capsys):
    root = _prebuilt_pack(tmp_path)
    _git(root, "tag", "v1.0.0")
    rc = package.main([str(root), "--tag", "v1.0.0", "--out", str(tmp_path / "dist")])
    assert rc != 0
    assert "csharp/prebuilt/RunCoff.exe" in capsys.readouterr().err
