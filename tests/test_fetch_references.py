"""NuGet reference fetcher (ci/fetch_references.py); no network."""

import hashlib
import io
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

import fetch_references  # noqa: E402

DLL = b"MZ-fake-dll"
SHA = hashlib.sha256(DLL).hexdigest()
MEMBER = "lib/net48/Foo.dll"


def nupkg(members=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in (members or {MEMBER: DLL}).items():
            z.writestr(name, data)
    return buf.getvalue()


def entry(**over):
    e = {
        "Name": "Foo",
        "Location": "nuget/Foo/1.0.0/lib/Foo.dll",
        "Source": {"NuGet": "Foo@1.0.0", "Path": MEMBER},
        "Sha256": SHA,
        "Deploy": "Merge",
    }
    e.update(over)
    return e


def make_repo(tmp_path, *entries):
    pack = tmp_path / "pack"
    (pack / "modules").mkdir(parents=True)
    (pack / "plugin.yaml").write_text("name: P\n")
    for i, e in enumerate(entries):
        raw = {
            "csharp": {
                "CompatibleDotNetVersions": ["Net48"],
                "MergeReferences": True,
                "ReferenceAssemblies": [e],
            }
        }
        (pack / "modules" / f"m{i}.yaml").write_text(yaml.safe_dump(raw))
    return tmp_path


class Getter:
    def __init__(self, body):
        self.body, self.urls = body, []

    def __call__(self, url):
        self.urls.append(url)
        return self.body


def test_fetch_writes_verified_dll(tmp_path):
    repo = make_repo(tmp_path, entry())
    written, problems = fetch_references.fetch(repo, Getter(nupkg()))
    rel = "pack/module_source/references/nuget/Foo/1.0.0/lib/Foo.dll"
    assert (problems, written) == ([], [rel])
    assert (repo / rel).read_bytes() == DLL


def test_fetch_hash_mismatch_writes_nothing(tmp_path):
    repo = make_repo(tmp_path, entry(Sha256="0" * 64))
    written, problems = fetch_references.fetch(repo, Getter(nupkg()))
    assert written == [] and any("sha256" in p for p in problems)
    assert not (repo / "pack/module_source/references").exists()


def test_fetch_missing_member_reports(tmp_path):
    repo = make_repo(tmp_path, entry())
    body = nupkg({"lib/net48/Other.dll": DLL, "x/lib/net48/Foo.dll": DLL})
    written, problems = fetch_references.fetch(repo, Getter(body))
    assert written == [] and any(MEMBER in p for p in problems)


def test_fetch_rejects_escaping_location(tmp_path):
    repo = make_repo(tmp_path, entry(Location="../../evil.dll"))
    get = Getter(nupkg())
    written, problems = fetch_references.fetch(repo, get)
    assert written == [] and problems and get.urls == []


def test_fetch_lowercases_url(tmp_path):
    repo = make_repo(
        tmp_path,
        entry(
            Location="nuget/Foo.Bar/1.0.0-Beta/lib/Foo.dll",
            Source={"NuGet": "Foo.Bar@1.0.0-Beta", "Path": MEMBER},
        ),
    )
    get = Getter(nupkg())
    fetch_references.fetch(repo, get)
    assert get.urls == [
        "https://api.nuget.org/v3-flatcontainer/foo.bar/1.0.0-beta/"
        "foo.bar.1.0.0-beta.nupkg"
    ]


def test_fetch_dedupes_identical_locations(tmp_path):
    repo = make_repo(tmp_path, entry(), entry())
    get = Getter(nupkg())
    written, problems = fetch_references.fetch(repo, get)
    assert problems == [] and len(written) == 1 and len(get.urls) == 1


def test_fetch_no_pinned_writes_empty_manifest(tmp_path):
    repo = make_repo(tmp_path, {"Name": "Old"})
    manifest = tmp_path / "refs.manifest"
    assert fetch_references.main([str(repo), "--manifest", str(manifest)]) == 0
    assert manifest.read_text() == ""


def test_main_writes_manifest(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, entry())
    monkeypatch.setattr(fetch_references, "http_get", Getter(nupkg()))
    manifest = tmp_path / "refs.manifest"
    assert fetch_references.main([str(repo), "--manifest", str(manifest)]) == 0
    assert manifest.read_text() == (
        "pack/module_source/references/nuget/Foo/1.0.0/lib/Foo.dll\n"
    )


def test_main_reports_problems_exit_1(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path, entry(Sha256="0" * 64))
    monkeypatch.setattr(fetch_references, "http_get", Getter(nupkg()))
    assert fetch_references.main([str(repo), "--manifest", str(tmp_path / "m")]) == 1
    assert "error:" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["../../..", "/tmp/x", "a/../../b"])
def test_fetch_rejects_escaping_module_source_dir(tmp_path, bad):
    repo = make_repo(tmp_path / "repo", entry())
    (repo / "pack/plugin.yaml").write_text(f"name: P\nmodule_source_dir: {bad}\n")
    get = Getter(nupkg())
    written, problems = fetch_references.fetch(repo, get)
    assert written == [] and any("module_source_dir" in p for p in problems)
    assert get.urls == []


def test_fetch_rejects_symlinked_references_dir(tmp_path):
    repo = make_repo(tmp_path / "repo", entry())
    outside = tmp_path / "outside"
    outside.mkdir()
    src = repo / "pack/module_source"
    src.mkdir()
    (src / "references").symlink_to(outside)
    written, problems = fetch_references.fetch(repo, Getter(nupkg()))
    assert written == [] and any("symlink" in p for p in problems)
    assert list(outside.iterdir()) == []


def test_fetch_rejects_symlinked_module_source_dir(tmp_path):
    repo = make_repo(tmp_path / "repo", entry())
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "pack/module_source").symlink_to(outside)
    written, problems = fetch_references.fetch(repo, Getter(nupkg()))
    assert written == [] and problems
    assert list(outside.iterdir()) == []
