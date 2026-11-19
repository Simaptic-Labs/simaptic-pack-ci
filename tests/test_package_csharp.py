"""Self-test of ``ci/package.py``'s C# checks: every library ``Location`` a
module YAML names resolves to source in the tarball, and no binary is tracked
under ``pack/``.

    poetry -C <empire> run pytest tests/test_package_csharp.py -v
"""

import io
import subprocess
import sys
import tarfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import package  # noqa: E402

PLUGIN = {"name": "cs", "modules_dir": "modules", "module_source_dir": "module_source"}


def _module(locations=("Lib\\Lib\\",)):
    return {
        "name": "Mod",
        "language": "csharp",
        "csharp": {
            "Code": "class P {}",
            "ReferenceSourceLibraries": [{"Name": "Lib", "Location": loc} for loc in locations],
        },
    }


def _archive(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in {"plugin.yaml": yaml.safe_dump(PLUGIN).encode(), **files}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _yaml(module) -> bytes:
    return yaml.safe_dump(module).encode()


def test_csharp_libraries_resolve():
    archive = _archive(
        {
            "modules/csharp/Mod.yaml": _yaml(_module()),
            "module_source/csharp/Lib/Lib/Code.cs": b"class C {}",
        }
    )
    assert package.check_csharp_libraries(archive) == []


def test_missing_library_location_fails():
    archive = _archive({"modules/csharp/Mod.yaml": _yaml(_module())})
    problems = package.check_csharp_libraries(archive)
    assert len(problems) == 1
    assert "modules/csharp/Mod.yaml" in problems[0]
    assert "'Lib\\\\Lib\\\\'" in problems[0]
    assert "module_source/csharp/Lib/Lib" in problems[0]


def test_empty_library_dir_fails():
    archive = _archive(
        {
            "modules/csharp/Mod.yaml": _yaml(_module()),
            "module_source/csharp/Lib/Lib/README.md": b"no source here",
        }
    )
    assert len(package.check_csharp_libraries(archive)) == 1


def test_backslash_location_normalised():
    archive = _archive(
        {
            "modules/csharp/Mod.yaml": _yaml(_module(("Lib/Lib", "Lib\\Lib\\"))),
            "module_source/csharp/Lib/Lib/sub/Code.cs": b"class C {}",
        }
    )
    assert package.check_csharp_libraries(archive) == []


def test_prefix_dir_name_is_not_a_match():
    archive = _archive(
        {
            "modules/csharp/Mod.yaml": _yaml(_module(("Lib\\",))),
            "module_source/csharp/LibOther/Code.cs": b"class C {}",
        }
    )
    assert len(package.check_csharp_libraries(archive)) == 1


def test_ci_prebuilt_module_no_op():
    archive = _archive({"modules/csharp/Mod.yaml": _yaml(_module(()))})
    assert package.check_csharp_libraries(archive) == []


def test_non_csharp_pack_unchanged():
    archive = _archive({"modules/ps/Mod.yaml": _yaml({"name": "x", "language": "powershell"})})
    assert package.check_csharp_libraries(archive) == []


def _git_repo(tmp_path, files: dict[str, bytes]) -> Path:
    repo = tmp_path / "repo"
    for rel, data in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(data)
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


def test_tracked_dll_rejected(tmp_path):
    repo = _git_repo(
        tmp_path,
        {
            "pack/module_source/csharp/Lib/ref.dll": b"MZ",
            "pack/module_source/csharp/Lib/tool.EXE": b"MZ",
            "pack/module_source/csharp/Lib/x.compiled": b"MZ",
            "pack/module_source/csharp/Lib/Code.cs": b"class C {}",
            "src/outside.dll": b"MZ",
        },
    )
    problems = package.check_no_binaries(repo)
    assert len(problems) == 3
    assert all("pack/module_source/csharp/Lib/" in p for p in problems)


def test_no_binaries_clean(tmp_path):
    repo = _git_repo(tmp_path, {"pack/module_source/csharp/Lib/Code.cs": b"class C {}"})
    assert package.check_no_binaries(repo) == []


def _prebuilt_module(path="csharp/prebuilt/RunCoff.exe"):
    return {"name": "Run", "language": "csharp", "csharp": {"Prebuilt": path}}


def test_prebuilt_present():
    archive = _archive(
        {
            "modules/csharp/Run.yaml": _yaml(_prebuilt_module()),
            "module_source/csharp/prebuilt/RunCoff.exe": b"MZ",
        }
    )
    assert package.check_csharp_prebuilt(archive) == []


def test_prebuilt_absent_names_path():
    archive = _archive({"modules/csharp/Run.yaml": _yaml(_prebuilt_module())})
    problems = package.check_csharp_prebuilt(archive)
    assert len(problems) == 1
    assert "module_source/csharp/prebuilt/RunCoff.exe" in problems[0]
    assert "modules/csharp/Run.yaml" in problems[0]


def test_module_without_prebuilt_is_fine():
    archive = _archive({"modules/csharp/Mod.yaml": _yaml(_module())})
    assert package.check_csharp_prebuilt(archive) == []
