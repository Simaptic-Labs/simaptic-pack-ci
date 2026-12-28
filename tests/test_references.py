"""Pinned reference assembly rules (ci/references.py)."""

import copy
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

import references  # noqa: E402


SHA = "a" * 64
NUGET = {
    "Name": "Foo",
    "Location": "nuget/Foo/1.0.0/lib/Foo.dll",
    "Source": {"NuGet": "Foo@1.0.0", "Path": "lib/net48/Foo.dll"},
    "Sha256": SHA,
    "Deploy": "Merge",
}
COMMITTED = {
    "Name": "Interop",
    "Location": "com/Interop.dll",
    "Source": {"Committed": {"Tlbimp": "tlbimp x.tlb"}},
    "Sha256": SHA,
    "Deploy": "EmbedInterop",
}


def module(*entries, versions=("Net48",), merge=True):
    return {
        "csharp": {
            "CompatibleDotNetVersions": list(versions),
            "MergeReferences": merge,
            "ReferenceAssemblies": copy.deepcopy(list(entries)),
        }
    }


def problems(raw):
    return references.reference_problems("m", raw)


def test_unpinned_entries_ignored():
    raw = module({"Name": "X", "Location": "whatever", "DotNetVersion": "Net48"})
    assert references.pinned_references(raw) == []
    assert problems(raw) == []
    assert problems(module({"Name": "X"}, versions=("Net35", "Net40"))) == []


def test_pinned_references_include_source_library_entries():
    raw = module(NUGET)
    raw["csharp"]["ReferenceSourceLibraries"] = [{"ReferenceAssemblies": [COMMITTED]}]
    assert references.pinned_references(raw) == [NUGET, COMMITTED]


def test_full_nuget_entry_ok():
    assert problems(module(NUGET)) == []


def test_partial_pin_rejected():
    entry = {k: v for k, v in NUGET.items() if k != "Sha256"}
    entry["sha256"] = SHA  # misspelled
    assert any("partially pinned" in p for p in problems(module(entry)))


def test_committed_merge_entry_is_allowed():
    assert problems(module({**COMMITTED, "Deploy": "Merge"})) == []


def test_committed_embedinterop_entry_is_allowed():
    assert problems(module(COMMITTED, merge=False)) == []


def test_committed_partial_pin_rejected():
    entry = {k: v for k, v in COMMITTED.items() if k != "Sha256"}
    assert any("partially pinned" in p for p in problems(module(entry)))


@pytest.mark.parametrize(
    "location",
    ["nuget/Bar/1.0.0/Foo.dll", "Foo.dll", "nuget/Foo/1.0.0/Foo.exe", "/nuget/Foo/1.0.0/a.dll"],
)
def test_location_prefix_enforced(location):
    assert problems(module({**NUGET, "Location": location}))


def test_committed_location_prefix_enforced():
    assert problems(module({**COMMITTED, "Location": "nuget/x/1/a.dll"}))


def test_location_dotdot_rejected():
    entry = {**NUGET, "Location": "nuget/Foo/1.0.0/../../x.dll"}
    assert any("'..'" in p for p in problems(module(entry)))


def test_multiple_dotnet_versions_rejected_when_pinned():
    assert any(
        "exactly one" in p for p in problems(module(NUGET, versions=("Net35", "Net40")))
    )


def test_merge_requires_mergereferences():
    assert any("MergeReferences" in p for p in problems(module(NUGET, merge=False)))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e.update(Sha256="A" * 64),
        lambda e: e.update(Sha256=SHA + "\n"),
        lambda e: e.update(Deploy="Bogus"),
        lambda e: e["Source"].update(NuGet="Foo@"),
        lambda e: e["Source"].pop("Path"),
        lambda e: e["Source"].update(Committed={"Tlbimp": "x"}),
    ],
)
def test_malformed_nuget_entries_rejected(mutate):
    entry = copy.deepcopy(NUGET)
    mutate(entry)
    assert problems(module(entry))


def test_committed_source_shape():
    both = copy.deepcopy(COMMITTED)
    both["Source"]["Committed"]["Upstream"] = "r@c:p"
    assert problems(module(both))
    with_path = copy.deepcopy(COMMITTED)
    with_path["Source"]["Path"] = "x"
    assert problems(module(with_path))


def test_location_conflict_across_modules():
    other = {**NUGET, "Sha256": "b" * 64}
    assert references.location_conflicts([("a", module(NUGET)), ("b", module(NUGET))]) == []
    assert references.location_conflicts([("a", module(NUGET)), ("b", module(other))])


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True,
    )


def _repo(tmp_path, files):
    repo = tmp_path / "repo"
    (repo / "pack").mkdir(parents=True)
    (repo / "pack/plugin.yaml").write_text("name: t\n")
    for rel, data in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(data)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "x")
    return repo


def test_tracked_dll_must_match_committed_entry(tmp_path):
    data = b"dll"
    entry = {**COMMITTED, "Sha256": hashlib.sha256(data).hexdigest()}
    path = "pack/module_source/references/com/Interop.dll"
    modules = [("m", module(entry, merge=False))]
    assert references.tracked_dll_problems(_repo(tmp_path, {path: data}), modules) == []

    bad = [("m", module({**entry, "Sha256": "b" * 64}, merge=False))]
    assert any("sha256" in p for p in references.tracked_dll_problems(tmp_path / "repo", bad))
    assert any("not the Location" in p for p in references.tracked_dll_problems(tmp_path / "repo", []))


def test_tracked_dll_in_csharp_tree_rejected(tmp_path):
    repo = _repo(tmp_path, {"pack/module_source/csharp/Lib/x.dll": b"x"})
    assert any("must live under" in p for p in references.tracked_dll_problems(repo, []))


def test_tracked_dll_in_references_outside_com_rejected(tmp_path):
    repo = _repo(tmp_path, {"pack/module_source/references/x.dll": b"x"})
    assert any("must live under" in p for p in references.tracked_dll_problems(repo, []))


def test_payload_dll_outside_csharp_areas_allowed(tmp_path):
    # A module payload (invoke_ntsd uploads ntsdexts_x64.dll), not a reference assembly.
    repo = _repo(tmp_path, {"pack/module_source/code_execution/ntsdexts_x64.dll": b"MZ"})
    assert references.tracked_dll_problems(repo, []) == []


def test_tracked_nuget_dll_rejected(tmp_path):
    path = "pack/module_source/references/nuget/Foo/1.0.0/lib/Foo.dll"
    repo = _repo(tmp_path, {path: b"x"})
    assert references.tracked_dll_problems(repo, [("m", module(NUGET))])


def test_location_backslash_rejected():
    entry = {**NUGET, "Location": "nuget\\Foo\\1.0.0\\Foo.dll"}
    assert any("\\" in p for p in problems(module(entry)))
    assert problems(module({**NUGET, "Location": "nuget/Foo/1.0.0/a\\..\\b.dll"}))


def test_location_uppercase_dll_extension_ok_or_rejected():
    # chosen: the suffix rule accepts .DLL as a dll
    entry = {**NUGET, "Location": "nuget/Foo/1.0.0/Foo.DLL"}
    assert problems(module(entry)) == []


def test_tracked_uppercase_dll_checked(tmp_path):
    repo = _repo(tmp_path, {"pack/module_source/csharp/Lib/X.DLL": b"x"})
    assert any("must live under" in p for p in references.tracked_dll_problems(repo, []))


def test_check_references_non_default_module_source_dir(tmp_path):
    import validate

    repo = _repo(
        tmp_path,
        {
            "pack/plugin.yaml": b"name: t\nmodule_source_dir: src_custom\n",
            "pack/src_custom/references/com/Stray.dll": b"x",
            "pack/modules/m.yaml": b"csharp:\n  CompatibleDotNetVersions: [Net48]\n",
        },
    )
    found = validate.check_references(repo, repo / "pack/modules")
    assert any("src_custom/references/com/Stray.dll" in p and "not the Location" in p for p in found)
