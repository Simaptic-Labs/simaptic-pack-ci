"""Self-test of ``ci/compile_csharp.py`` against a stub engine that records
its argv: which modules compile, with which --source-root, and that the
engine's bundled copy of each pack library is hidden first.

    poetry -C <empire> run pytest tests/test_compile_csharp_cli.py -v
"""

import json
import stat
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))

import compile_csharp  # noqa: E402

STUB = """#!/usr/bin/env python3
import json, sys, pathlib
args = sys.argv[1:]
log = pathlib.Path(__file__).parent / "calls.jsonl"
with log.open("a") as f:
    f.write(json.dumps(args) + "\\n")
name = __import__("base64").b64decode(args[args.index("--yaml") + 1]).decode()
if "FailMe" in name:
    print("Error occurred: error CS0246: missing type", file=sys.stderr)
    print("   at EmpireCompiler.Program.Main() in Program.cs:line 147", file=sys.stderr)
    sys.exit(1)
pathlib.Path(args[args.index("--output") + 1]).write_bytes(b"MZ")
"""


def _engine(tmp_path, libs=("Lib", "Other", "Sharpire")):
    engine = tmp_path / "engine"
    for lib in libs:
        (engine / "Data/ReferenceSourceLibraries" / lib).mkdir(parents=True)
        (engine / "Data/ReferenceSourceLibraries" / lib / "X.cs").write_text("//")
    (engine / "Data/abi").write_text("1\n")
    exe = engine / "EmpireCompiler"
    exe.write_text(STUB)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return engine


def _module(name, *, code="class P {}", libs=("Lib\\",), custom=False):
    doc = {
        "name": name,
        "language": "csharp",
        "csharp": {
            "Code": code,
            "CompatibleDotNetVersions": ["Net40", "Net35"],
            "ReferenceSourceLibraries": [{"Name": "L", "Location": loc} for loc in libs],
        },
    }
    if custom:
        doc["advanced"] = {"custom_generate": True}
    return doc


def _pack(tmp_path, modules: dict[str, dict]):
    repo = tmp_path / "pack-repo"
    for rel, doc in modules.items():
        path = repo / "pack/modules/csharp" / f"{rel}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(doc))
    for lib in ("Lib", "Other"):
        (repo / "pack/module_source/csharp" / lib).mkdir(parents=True)
        (repo / "pack/module_source/csharp" / lib / "Y.cs").write_text("//")
    return repo


def _calls(engine):
    log = engine / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_each_library_module_compiled_with_source_root(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(tmp_path, {"a/Alpha": _module("Alpha"), "a/Inline": _module("Inline", libs=())})
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 0
    calls = _calls(engine)
    assert len(calls) == 2
    root = str((repo / "pack/module_source/csharp").resolve())
    for argv in calls:
        assert argv[argv.index("--source-root") + 1] == root
        assert argv[argv.index("--dotnet-version") + 1] == "net40"


def test_engine_per_task_skipped(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(
        tmp_path,
        {
            "m/Spawn": _module("Spawn", code="", libs=()),
            "m/Inject": _module("Inject", custom=True),
            "a/Alpha": _module("Alpha"),
        },
    )
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 0
    assert len(_calls(engine)) == 1


def test_release_only_skipped_without_flag(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(
        tmp_path,
        {"situational_awareness/SharpHound": _module("SharpHound"), "a/Alpha": _module("Alpha")},
    )
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 0
    assert len(_calls(engine)) == 1
    assert compile_csharp.main([str(repo), "--engine", str(engine), "--release"]) == 0
    assert len(_calls(engine)) == 3  # noqa: PLR2004


def test_hide_bundled_removes_only_pack_libs(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(tmp_path, {"a/Alpha": _module("Alpha")})
    compile_csharp.hide_bundled(engine, compile_csharp.pack_libraries(repo))
    left = sorted(p.name for p in (engine / "Data/ReferenceSourceLibraries").iterdir())
    assert left == ["Sharpire"]


def test_main_hides_bundled_before_compiling(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(tmp_path, {"a/Alpha": _module("Alpha")})
    compile_csharp.main([str(repo), "--engine", str(engine)])
    assert not (engine / "Data/ReferenceSourceLibraries/Lib").exists()


def test_failure_names_module(tmp_path, capsys):
    engine = _engine(tmp_path)
    repo = _pack(tmp_path, {"a/FailMe": _module("FailMe"), "a/Alpha": _module("Alpha")})
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 1
    err = capsys.readouterr().err
    summary = [line for line in err.splitlines() if line.startswith("error: a/FailMe")]
    assert len(summary) == 1
    assert "CS0246" in summary[0]
    assert "a/Alpha" not in err


def test_manifest_records_engine(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(tmp_path, {"a/Alpha": _module("Alpha")})
    out = tmp_path / "engine.manifest"
    compile_csharp.main([str(repo), "--engine", str(engine), "--manifest", str(out)])
    text = out.read_text()
    assert "abi: 1" in text
    assert "modules compiled: 1" in text


def test_compile_mode_matches_empire():
    """compile_mode is a copy of Empire's derive_compile_mode over raw YAML."""
    from empire.server.core.compile_mode import derive_compile_mode  # noqa: PLC0415
    from empire.server.core.module_models import EmpireModule  # noqa: PLC0415

    cases = [
        _module("Lib"),
        _module("Inline", libs=()),
        _module("Custom", custom=True),
        {**_module("Override"), "csharp": {**_module("Override")["csharp"], "CompileMode": "engine_per_task"}},
    ]
    for raw in cases:
        model = EmpireModule(id="x", authors=[], description="", options=[], **raw)
        assert compile_csharp.compile_mode(raw) == derive_compile_mode(model), raw["name"]
