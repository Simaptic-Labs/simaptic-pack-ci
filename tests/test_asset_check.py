"""Self-test of the asset check (``ci/asset_check.py``)."""

import gzip
import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import asset_check  # noqa: E402
import package  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/pack-ok"
PACK = "ci-fixture"  # plugin.yaml name in the fixture
VERSION = "1.0.0"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip


@pytest.fixture
def pack_repo(tmp_path):
    repo = tmp_path / "simaptic-pack-ci-fixture"
    shutil.copytree(FIXTURE, repo)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    git(repo, "tag", f"v{VERSION}")
    return repo


@pytest.fixture
def archive(tmp_path, pack_repo):
    return package.build(pack_repo, tmp_path / "pack.tar.gz")


def entry_for(archive: bytes) -> dict:
    return {
        "name": VERSION,
        "tar_url": "https://api.github.com/repos/Simaptic-Labs/simaptic-pack-ci-fixture/releases/assets/1",
        "sha256": hashlib.sha256(archive).hexdigest(),
    }


def fetcher(archive: bytes, seen: list | None = None):
    def fetch(url: str) -> bytes:
        if seen is not None:
            seen.append(url)
        return archive

    return fetch


def check(archive, pack_repo, *, served=None, pack=PACK, version=VERSION, entry=None):
    entry = entry or entry_for(served if served is not None else archive)
    return asset_check.check_asset(
        entry,
        pack,
        version,
        pack_repo,
        fetcher(served if served is not None else archive),
    )


def add_member(archive: bytes, name: str, data: bytes) -> bytes:
    raw = gzip.decompress(archive)
    out = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(raw)) as src,
        tarfile.open(fileobj=out, mode="w") as dst,
    ):
        for member in src.getmembers():
            dst.addfile(member, src.extractfile(member) if member.isfile() else None)
        info = tarfile.TarInfo(name)
        info.size = len(data)
        dst.addfile(info, io.BytesIO(data))
    return gzip.compress(out.getvalue(), mtime=0)


def test_matching_asset_passes(pack_repo, archive):
    seen = []
    entry = entry_for(archive)
    assert (
        asset_check.check_asset(entry, PACK, VERSION, pack_repo, fetcher(archive, seen))
        == []
    )
    assert seen == [entry["tar_url"]]


def test_sha_mismatch_refuses(pack_repo, archive):
    entry = entry_for(archive) | {"sha256": "0" * 64}
    problems = check(archive, pack_repo, entry=entry)
    assert len(problems) == 1
    assert "sha256" in problems[0]


def test_extra_undeclared_file_refuses(pack_repo, archive):
    tampered = add_member(archive, "injected.py", b"print('x')\n")
    problems = check(tampered, pack_repo)
    assert any("injected.py: in the tarball, not in git archive" in p for p in problems)


def test_tree_drift_from_tag_refuses(pack_repo, archive):
    (pack_repo / "pack/modules/powershell/cifix/plain.yaml").write_text("drift: true\n")
    git(pack_repo, "commit", "-q", "-am", "drift")
    git(pack_repo, "tag", "-f", f"v{VERSION}")
    problems = check(archive, pack_repo)
    assert any("plain.yaml: differs from git archive" in p for p in problems)


def test_plugin_name_mismatch_refuses(pack_repo, archive):
    problems = check(archive, pack_repo, pack="other-pack")
    assert len(problems) == 1
    assert "name" in problems[0] and "other-pack" in problems[0]


def test_plugin_version_mismatch_refuses(pack_repo, archive):
    problems = check(archive, pack_repo, version="2.0.0")
    assert len(problems) == 1
    assert "version" in problems[0] and "2.0.0" in problems[0]


def test_asset_check_flags_reference_hash_mismatch(pack_repo):
    sha = hashlib.sha256(b"MZgood").hexdigest()
    module = pack_repo / "pack/modules/powershell/cifix/nuget.yaml"
    module.write_text(
        "name: nu\ncsharp:\n  CompatibleDotNetVersions: [net40]\n"
        "  ReferenceAssemblies:\n"
        "    - Name: Pkg\n      Location: nuget/Pkg/1.0.0/lib/Pkg.dll\n"
        f"      Deploy: Merge\n      Sha256: {sha}\n"
        "      Source: {NuGet: Pkg@1.0.0, Path: lib/Pkg.dll}\n"
    )
    git(pack_repo, "add", "-A")
    git(pack_repo, "commit", "-q", "-m", "declare")
    git(pack_repo, "tag", "-f", f"v{VERSION}")
    base = package.build(pack_repo, pack_repo.parent / "base.tar.gz")
    name = "module_source/references/nuget/Pkg/1.0.0/lib/Pkg.dll"
    assert check(add_member(base, name, b"MZgood"), pack_repo) == []
    problems = check(add_member(base, name, b"MZbad"), pack_repo)
    assert any("Pkg.dll: sha256 is" in p for p in problems)
