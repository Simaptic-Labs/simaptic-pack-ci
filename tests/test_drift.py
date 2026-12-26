"""Drift (R4) and sync patches: the lock is compared with the manifest at the
commit it records, and ``sync_shared`` moves lock, file and pin together.

Uses throwaway git repos only.
"""

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "tools"))

import drift  # noqa: E402
import sync_shared  # noqa: E402

FILE = "credentials/Invoke-Mimikatz.ps1"
PIN = "Simaptic-Labs/simaptic-pack-ci/.github/workflows/pack.yml@"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def commit_manifest(ci: Path, entries: dict) -> str:
    (ci / "shared-sources.yaml").write_text(yaml.safe_dump(entries))
    git(ci, "add", "-A")
    git(ci, "commit", "-q", "-m", "manifest")
    return git(ci, "rev-parse", "HEAD")


def make_pack(path: Path, name: str, sha: str, content: bytes, lock_digest=None):
    (path / "pack/module_source/credentials").mkdir(parents=True)
    (path / "pack/plugin.yaml").write_text(f"name: {name}\n")
    (path / "pack/module_source" / FILE).write_bytes(content)
    (path / "shared-sources.lock").write_text(
        yaml.safe_dump({"simaptic_pack_ci": sha, "roots": ["x"],
                        "files": {FILE: lock_digest or digest(content)}})
    )
    wf = path / ".github/workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(f"uses: {PIN}{sha}\n")
    (wf / "release.yml").write_text(f"uses: {PIN}{sha}\nwith:\n  release: true\n")
    git(path, "init", "-q")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "pack")


@pytest.fixture
def ci(tmp_path):
    repo = tmp_path / "ci"
    repo.mkdir()
    git(repo, "init", "-q")
    return repo


V1, V2 = b"v1\n", b"v2\n"


def entry(*packs, content=V1):
    return {FILE: {"packs": sorted(packs), "sha256": digest(content)}}


def test_drift_detects_file_change(tmp_path, ci, capsys):
    sha = commit_manifest(ci, entry("pa"))
    make_pack(tmp_path / "pa", "pa", sha, V1)
    assert drift.main([str(tmp_path / "pa"), "--ci-repo", str(ci)]) == 0
    (tmp_path / "pa/pack/module_source" / FILE).write_bytes(b"edited\n")
    assert drift.main([str(tmp_path / "pa"), "--ci-repo", str(ci)]) == 1
    assert "differs from the lock" in capsys.readouterr().err


def test_drift_reads_manifest_at_lock_commit(tmp_path, ci):
    old = commit_manifest(ci, entry("pa"))
    make_pack(tmp_path / "pa", "pa", old, V1)
    # The manifest head moves on (new hash, new carrier); the pack still matches
    # the commit its lock records.
    commit_manifest(ci, entry("pa", "pb", content=V2))
    assert drift.main([str(tmp_path / "pa"), "--ci-repo", str(ci)]) == 0


def test_drift_lock_mismatch_fails(tmp_path, ci, capsys):
    sha = commit_manifest(ci, entry("pa"))
    make_pack(tmp_path / "pa", "pa", sha, V1)
    lock = yaml.safe_load((tmp_path / "pa/shared-sources.lock").read_text())
    lock["files"][FILE] = "0" * 64
    (tmp_path / "pa/shared-sources.lock").write_text(yaml.safe_dump(lock))
    assert drift.main([str(tmp_path / "pa"), "--ci-repo", str(ci)]) == 1
    err = capsys.readouterr().err
    assert "differs from the lock" in err and "differs from the manifest" in err


def test_drift_requires_a_manifest_at_the_lock_commit(tmp_path, ci, capsys):
    (ci / "README").write_text("x")
    git(ci, "add", "-A")
    git(ci, "commit", "-q", "-m", "no manifest yet")
    bare = git(ci, "rev-parse", "HEAD")
    make_pack(tmp_path / "pa", "pa", bare, V1)
    assert drift.main([str(tmp_path / "pa"), "--ci-repo", str(ci)]) == 1
    assert "no shared-sources.yaml" in capsys.readouterr().err


def test_drift_refuses_the_old_lock_key(tmp_path, ci, capsys):
    sha = commit_manifest(ci, {FILE: entry("pa")})
    make_pack(tmp_path / "pa", "pa", sha, V1)
    lock = tmp_path / "pa/shared-sources.lock"
    lock.write_text(lock.read_text().replace("simaptic_pack_ci", "empire_pack_ci"))
    assert drift.main([str(tmp_path / "pa"), "--ci-repo", str(ci)]) == 1
    assert "lock simaptic_pack_ci None is not a full commit SHA" in capsys.readouterr().err


def test_sync_shared_updates_lock_and_pin(tmp_path, ci, capsys):
    old = commit_manifest(ci, entry("pa", "pb"))
    packs = tmp_path / "packs"
    for n in ("pa", "pb", "pc"):
        make_pack(packs / n, n, old, V1)
    # pc carries nothing shared once the manifest drops it; lock still lists it.
    new = commit_manifest(ci, entry("pa", "pb", content=V2))
    src = tmp_path / "src"
    (src / "credentials").mkdir(parents=True)
    (src / FILE).write_bytes(V2)
    argv = ["--manifest-commit", new, "--packs-dir", str(packs),
            "--ci-repo", str(ci), "--source-root", str(src)]
    assert sync_shared.main(argv) == 0, capsys.readouterr().err
    for n in ("pa", "pb"):
        repo = packs / n
        assert git(repo, "branch", "--list", f"sync/{new}")
        # The checked-out branch and tree are untouched; the branch has the change.
        assert (repo / "pack/module_source" / FILE).read_bytes() == V1
        files = git(repo, "diff", "--name-only", f"HEAD..sync/{new}").split()
        assert sorted(files) == [".github/workflows/ci.yml",
                                 ".github/workflows/release.yml",
                                 f"pack/module_source/{FILE}",
                                 "shared-sources.lock"]
        for wf in ("ci.yml", "release.yml"):
            assert f"{PIN}{new}" in git(repo, "show", f"sync/{new}:.github/workflows/{wf}")
        git(repo, "checkout", "-q", f"sync/{new}")
        assert drift.main([str(repo), "--ci-repo", str(ci)]) == 0
    lock = yaml.safe_load((packs / "pa/shared-sources.lock").read_text())
    assert lock["simaptic_pack_ci"] == new and lock["files"] == {FILE: digest(V2)}
    # pc is no longer listed: its lock drops the file entry, its file stays.
    pc_lock = yaml.safe_load(git(packs / "pc", "show", f"sync/{new}:shared-sources.lock"))
    assert pc_lock["files"] == {} and pc_lock["simaptic_pack_ci"] == new
    assert git(packs / "pc", "diff", "--name-only", f"HEAD..sync/{new}").split() == [
        ".github/workflows/ci.yml", ".github/workflows/release.yml", "shared-sources.lock"
    ]
    # A second run is refused per pack (branch exists), not duplicated.
    assert sync_shared.main(argv) == 0


def test_sync_shared_leaves_a_tag_pin_alone(tmp_path, ci, capsys):
    old = commit_manifest(ci, entry("pa"))
    pack = tmp_path / "packs/pa"
    make_pack(pack, "pa", old, V1)
    ci_yml = pack / ".github/workflows/ci.yml"
    ci_yml.write_text(ci_yml.read_text().replace(f"{PIN}{old}", f"{PIN}v1"))
    git(pack, "commit", "-qam", "call v1")
    new = commit_manifest(ci, entry("pa", "pb"))
    argv = ["--manifest-commit", new, "--packs-dir", str(tmp_path / "packs"),
            "--ci-repo", str(ci)]
    assert sync_shared.main(argv) == 0, capsys.readouterr().err
    workflow = git(pack, "show", f"sync/{new}:.github/workflows/ci.yml")
    assert workflow == f"uses: {PIN}v1"
    lock = yaml.safe_load(git(pack, "show", f"sync/{new}:shared-sources.lock"))
    assert lock["simaptic_pack_ci"] == new


def test_sync_shared_without_source_fails(tmp_path, ci, capsys):
    old = commit_manifest(ci, entry("pa"))
    make_pack(tmp_path / "packs/pa", "pa", old, V1)
    new = commit_manifest(ci, entry("pa", content=V2))
    argv = ["--manifest-commit", new, "--packs-dir", str(tmp_path / "packs"),
            "--ci-repo", str(ci)]
    assert sync_shared.main(argv) == 1
    assert "no copy was found" in capsys.readouterr().err
    assert not git(tmp_path / "packs/pa", "branch", "--list", f"sync/{new}")


def test_lag_report_lists_only_packs_that_differ(tmp_path, ci, capsys):
    import lag_report  # noqa: PLC0415

    old = commit_manifest(ci, entry("pa", "pb"))
    packs = tmp_path / "packs"
    make_pack(packs / "pa", "pa", old, V1)
    make_pack(packs / "pb", "pb", old, V1)
    commit_manifest(ci, entry("pa", content=V2))  # pb dropped, pa changed
    assert lag_report.lagging(packs, ci) == [
        f"pa: lock (simaptic-pack-ci {old}) lags manifest head {git(ci, 'rev-parse', 'HEAD')}",
        f"pb: lock (simaptic-pack-ci {old}) lags manifest head {git(ci, 'rev-parse', 'HEAD')}",
    ]
    assert lag_report.main(["--packs-dir", str(packs), "--ci-repo", str(ci)]) == 0
    assert "2 pack(s) lag" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["../escape.ps1", "/abs/x.ps1", "a/../../x", "a//b"])
def test_sync_shared_rejects_unsafe_manifest_keys(tmp_path, ci, capsys, bad):
    sha = commit_manifest(ci, {bad: {"packs": ["pa"], "sha256": digest(V1)}})
    make_pack(tmp_path / "packs/pa", "pa", sha, V1)
    argv = ["--manifest-commit", sha, "--packs-dir", str(tmp_path / "packs"),
            "--ci-repo", str(ci)]
    assert sync_shared.main(argv) == 1
    assert "unsafe path" in capsys.readouterr().err
    assert not git(tmp_path / "packs/pa", "branch", "--list", f"sync/{sha}")
