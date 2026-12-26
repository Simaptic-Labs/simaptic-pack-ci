"""Self-test of ``ci/compile_csharp.py`` against a stub engine that records
its argv: which modules compile, with which --source-root, and that the
engine's bundled copy of each pack library is hidden first.

    uv run --project <simaptic-ce>/server --no-sync pytest tests/test_compile_csharp_cli.py -v
"""

import base64
import hashlib
import json
import stat
import struct
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import require_core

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
if "PartialMe" in name:
    pathlib.Path(args[args.index("--output") + 1]).write_bytes(b"MZ-partial")
    sys.exit(1)
if "FailMe" in name:
    print("Error occurred: error CS0246: missing type", file=sys.stderr)
    print("   at SimapticCompiler.Program.Main() in Program.cs:line 147", file=sys.stderr)
    sys.exit(1)
pathlib.Path(args[args.index("--output") + 1]).write_bytes(b"MZ")
"""


def _engine(tmp_path, libs=("Lib", "Other", "Sharpire")):
    engine = tmp_path / "engine"
    for lib in libs:
        (engine / "Data/ReferenceSourceLibraries" / lib).mkdir(parents=True)
        (engine / "Data/ReferenceSourceLibraries" / lib / "X.cs").write_text("//")
    (engine / "Data/abi").write_text("1\n")
    exe = engine / "SimapticCompiler"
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
            "ReferenceSourceLibraries": [
                {"Name": "L", "Location": loc} for loc in libs
            ],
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
    return (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )


def test_each_library_module_compiled_with_source_root(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(
        tmp_path, {"a/Alpha": _module("Alpha"), "a/Inline": _module("Inline", libs=())}
    )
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
        {
            "situational_awareness/SharpHound": _module("SharpHound"),
            "a/Alpha": _module("Alpha"),
        },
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


def test_compile_mode_matches_simaptic_ce():
    """compile_mode is a copy of Simaptic's derive_compile_mode over raw YAML."""
    require_core(checkout=False)
    from simaptic.server.core.compile_mode import derive_compile_mode  # noqa: PLC0415
    from simaptic.server.core.module_models import SimapticModule  # noqa: PLC0415

    cases = [
        _module("Lib"),
        _module("Inline", libs=()),
        _module("Custom", custom=True),
        {
            **_module("Override"),
            "csharp": {
                **_module("Override")["csharp"],
                "CompileMode": "engine_per_task",
            },
        },
    ]
    for raw in cases:
        model = SimapticModule(id="x", authors=[], description="", options=[], **raw)
        assert compile_csharp.compile_mode(raw) == derive_compile_mode(model), raw[
            "name"
        ]


# --- csharp.Prebuilt and the beacon object ---------------------------------

BEACON = ROOT / "tests/fixtures/beacon"
COMMITTED = (BEACON / "committed.o").read_bytes()
LITERAL = '                byte[] beacon_data = Decode("{}");\n'


def _coff(machine=0x8664, symbols=()):
    """A minimal COFF: header + symbol table (+ string table) for (name, section, storage class)."""
    table, strings = b"", b""
    for name, section, storage in symbols:
        raw = name.encode()
        if len(raw) <= 8:  # noqa: PLR2004
            field = raw.ljust(8, b"\0")
        else:
            field = struct.pack("<II", 0, 4 + len(strings))
            strings += raw + b"\0"
        table += field + struct.pack("<IhHBB", 0, section, 0, storage, 0)
    return (
        struct.pack("<HHIIIHH", machine, 0, 0, 20, len(symbols), 0, 0)
        + table
        + struct.pack("<I", 4 + len(strings))
        + strings
    )


def test_coff_info_reads_machine_and_externals():
    machine, externals = compile_csharp.coff_info(COMMITTED)
    assert machine == 0x8664  # noqa: PLR2004
    assert "BeaconDataParse" in externals
    assert all(isinstance(n, str) for n in externals)


def test_coff_info_long_names_and_filters():
    data = _coff(
        symbols=[
            ("short", 1, 2),
            ("a_much_longer_symbol_name", 1, 2),
            ("undefined_ext", 0, 2),
            ("static_one", 1, 3),
        ]
    )
    assert compile_csharp.coff_info(data) == (
        0x8664,
        {"short", "a_much_longer_symbol_name"},
    )


def test_check_beacon_object_flags_wrong_machine():
    problems = compile_csharp.check_beacon_object(
        _coff(machine=0x14C, symbols=[("f", 1, 2)]), _coff(symbols=[("f", 1, 2)])
    )
    assert any("0x14c" in p.lower() for p in problems)


def test_check_beacon_object_flags_symbol_diff():
    rebuilt = _coff(symbols=[("keep", 1, 2), ("extra_sym", 1, 2)])
    committed = _coff(symbols=[("keep", 1, 2), ("gone_sym", 1, 2)])
    problems = compile_csharp.check_beacon_object(rebuilt, committed)
    text = " ".join(problems)
    assert "extra_sym" in text
    assert "gone_sym" in text


def test_check_beacon_object_accepts_byte_diff():
    a = _coff(symbols=[("f", 1, 2)])
    b = a + b"\0\0"  # same header and symbols, different bytes
    assert a != b
    assert compile_csharp.check_beacon_object(a, b) == []
    assert (
        compile_csharp.check_beacon_object(
            (BEACON / "rebuilt.o").read_bytes(), COMMITTED
        )
        == []
    )


def test_embed_beacon_replaces_literal():
    src = "class A {\n" + LITERAL.format("OLD") + "}\n"
    out = compile_csharp.embed_beacon(src, b"\x01\x02\x03")
    assert LITERAL.format(base64.b64encode(b"\x01\x02\x03").decode()) in out
    assert "OLD" not in out
    assert out.startswith("class A {\n")


def test_embed_beacon_no_match_raises():
    with pytest.raises(ValueError, match="beacon_data"):
        compile_csharp.embed_beacon("class A {}", b"x")


def _prebuilt_pack(
    tmp_path, *, coff=True, name="Run", prebuilt="csharp/prebuilt/RunCoff.exe"
):
    """A pack whose RunCoff-like module declares csharp.Prebuilt."""
    module = _module(name, libs=("CS_COFFLoader\\CoffLoader\\",) if coff else ())
    module["csharp"]["Prebuilt"] = prebuilt
    repo = _pack(tmp_path, {"code_execution/RunCoff": module})
    loader = repo / "pack/module_source/csharp/CS_COFFLoader"
    (loader / "CoffLoader").mkdir(parents=True)
    (loader / "beacon_object/src").mkdir(parents=True)
    (loader / "beacon_object/include").mkdir(parents=True)
    (loader / "beacon_object/src/beacon_compatibility.c").write_text("//")
    program = loader / "CoffLoader/Program.cs"
    program.write_text(
        "class P {\n" + LITERAL.format(base64.b64encode(COMMITTED).decode()) + "}\n"
    )
    return repo, program


def _mismatch_blob(program):
    """Commit a beacon blob whose external symbols the rebuilt object lacks."""
    other = _coff(symbols=[("not_in_blob", 1, 2)])
    program.write_text(
        "class P {\n" + LITERAL.format(base64.b64encode(other).decode()) + "}\n"
    )


def _fake_run(monkeypatch):
    """Route gcc to a fake that writes the rebuilt object; engine calls to the stub."""
    real = subprocess.run
    seen = {"gcc": [], "embedded": []}

    def run(args, **kw):
        if args[0] == "x86_64-w64-mingw32-gcc":
            out = Path(args[args.index("-o") + 1])
            seen["gcc"].append((args, kw.get("cwd")))
            out.write_bytes((BEACON / "rebuilt.o").read_bytes())
            return subprocess.CompletedProcess(args, 0, "", "")
        root = Path(args[args.index("--source-root") + 1])
        prog = root / "CS_COFFLoader/CoffLoader/Program.cs"
        if prog.is_file():
            seen["embedded"].append(prog.read_bytes())
        return real(args, **kw)

    monkeypatch.setattr(compile_csharp.subprocess, "run", run)
    return seen


def test_build_prebuilt_writes_empty_manifest_without_prebuilt(tmp_path):
    engine = _engine(tmp_path)
    repo = _pack(tmp_path, {"a/Alpha": _module("Alpha")})
    manifest = tmp_path / "prebuilt.manifest"
    assert compile_csharp.build_prebuilt(repo, engine, manifest) == []
    assert manifest.read_text() == ""
    assert not (repo / "pack/module_source/csharp/prebuilt").exists()


def test_build_prebuilt_builds_exe_and_lists_it(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path)
    manifest = tmp_path / "prebuilt.manifest"
    seen = _fake_run(monkeypatch)
    assert compile_csharp.build_prebuilt(repo, engine, manifest) == []
    exe = repo / "pack/module_source/csharp/prebuilt/RunCoff.exe"
    assert exe.read_bytes() == b"MZ"
    assert manifest.read_text().splitlines() == [
        "pack/module_source/csharp/prebuilt/RunCoff.exe"
    ]
    assert len(seen["gcc"]) == 1
    assert "beacon_object/src/beacon_compatibility.c" in seen["gcc"][0][0]
    # The engine saw the rebuilt object embedded in the temp copy.
    assert base64.b64encode((BEACON / "rebuilt.o").read_bytes()) in seen["embedded"][0]


def test_build_prebuilt_never_edits_tracked_program_cs(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, program = _prebuilt_pack(tmp_path)
    before = program.read_bytes()
    seen = _fake_run(monkeypatch)
    # Make the rebuilt object differ so a stray in-place edit would show.
    monkeypatch.setattr(
        compile_csharp,
        "embed_beacon",
        lambda src, obj: src.replace("class P", "class EDITED"),
    )
    compile_csharp.build_prebuilt(repo, engine, tmp_path / "m")
    assert program.read_bytes() == before
    assert any(b"EDITED" in text for text in seen["embedded"])


def test_build_prebuilt_reports_symbol_mismatch(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, program = _prebuilt_pack(tmp_path)
    _mismatch_blob(program)
    _fake_run(monkeypatch)
    problems = compile_csharp.build_prebuilt(repo, engine, tmp_path / "m")
    assert any("not_in_blob" in p for p in problems)


def test_compiler_yaml_strips_prebuilt():
    raw = _module("X")
    raw["csharp"]["Prebuilt"] = "csharp/prebuilt/X.exe"
    assert "Prebuilt" not in compile_csharp.compiler_yaml(raw)


def test_main_prebuilt_manifest_flag(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path)
    _fake_run(monkeypatch)
    pre, eng = tmp_path / "pre.manifest", tmp_path / "engine.manifest"
    assert (
        compile_csharp.main(
            [
                str(repo),
                "--engine",
                str(engine),
                "--prebuilt-manifest",
                str(pre),
                "--manifest",
                str(eng),
            ]
        )
        == 0
    )
    assert pre.read_text().strip() == "pack/module_source/csharp/prebuilt/RunCoff.exe"
    text = eng.read_text()
    sha = hashlib.sha256(b"MZ").hexdigest()
    assert (
        f"prebuilt: pack/module_source/csharp/prebuilt/RunCoff.exe sha256={sha}" in text
    )
    beacon_sha = hashlib.sha256((BEACON / "rebuilt.o").read_bytes()).hexdigest()
    assert f"beacon_compatibility.o sha256={beacon_sha}" in text


def test_main_manifest_lists_libraries_before_prebuilt_dir(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path)
    _fake_run(monkeypatch)
    eng = tmp_path / "engine.manifest"
    args = [str(repo), "--engine", str(engine), "--manifest", str(eng)]
    assert (
        compile_csharp.main(args + ["--prebuilt-manifest", str(tmp_path / "pre")]) == 0
    )
    hidden = [
        line for line in eng.read_text().splitlines() if line.startswith("bundled")
    ]
    assert len(hidden) == 1
    assert "CS_COFFLoader" in hidden[0]
    assert "prebuilt" not in hidden[0]


def test_main_modules_compiled_ignores_prebuilt_problems(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, program = _prebuilt_pack(tmp_path)
    _mismatch_blob(program)
    _fake_run(monkeypatch)
    eng = tmp_path / "engine.manifest"
    rc = compile_csharp.main(
        [
            str(repo),
            "--engine",
            str(engine),
            "--prebuilt-manifest",
            str(tmp_path / "pre"),
            "--manifest",
            str(eng),
        ]
    )
    assert rc != 0
    expected = len(compile_csharp.modules_to_compile(repo, release=False))
    assert f"modules compiled: {expected}\n" in eng.read_text()


def test_build_prebuilt_rejects_non_string_prebuilt(tmp_path):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path, prebuilt=True)
    problems = compile_csharp.build_prebuilt(repo, engine, tmp_path / "m")
    assert problems == [
        "code_execution/RunCoff: Prebuilt True must be a .exe under csharp/prebuilt/"
    ]


def test_build_prebuilt_removes_partial_output_on_failure(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path, name="PartialMe")
    _fake_run(monkeypatch)
    manifest = tmp_path / "m"
    problems = compile_csharp.build_prebuilt(repo, engine, manifest)
    assert len(problems) == 1
    assert "prebuilt compile failed" in problems[0]
    assert not (repo / "pack/module_source/csharp/prebuilt/RunCoff.exe").exists()
    assert manifest.read_text() == ""


def test_build_prebuilt_keeps_program_cs_bom(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, program = _prebuilt_pack(tmp_path)
    program.write_bytes(b"\xef\xbb\xbf" + program.read_bytes())
    seen = _fake_run(monkeypatch)
    assert compile_csharp.build_prebuilt(repo, engine, tmp_path / "m") == []
    assert seen["embedded"][0].startswith(b"\xef\xbb\xbf")


@pytest.mark.parametrize(
    "prebuilt", ["csharp/prebuilt/RunCoff.dll", "csharp/prebuilt/", "csharp/prebuilt"]
)
def test_build_prebuilt_rejects_non_exe_prebuilt(tmp_path, prebuilt):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path, prebuilt=prebuilt)
    problems = compile_csharp.build_prebuilt(repo, engine, tmp_path / "m")
    assert problems == [
        f"code_execution/RunCoff: Prebuilt {prebuilt!r} must be a .exe under csharp/prebuilt/"
    ]


def test_build_prebuilt_rejects_duplicate_prebuilt(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path)
    modules = repo / "pack/modules/csharp/code_execution"
    doc = yaml.safe_load((modules / "RunCoff.yaml").read_text())
    doc["name"] = "PartialMe"
    (modules / "Second.yaml").write_text(yaml.safe_dump(doc))
    _fake_run(monkeypatch)
    manifest = tmp_path / "m"
    problems = compile_csharp.build_prebuilt(repo, engine, manifest)
    assert problems == [
        "code_execution/Second: Prebuilt 'csharp/prebuilt/RunCoff.exe' "
        + "is already declared by another module"
    ]
    exe = repo / "pack/module_source/csharp/prebuilt/RunCoff.exe"
    assert exe.read_bytes() == b"MZ"
    assert manifest.read_text() == "pack/module_source/csharp/prebuilt/RunCoff.exe\n"


def test_build_prebuilt_rejects_symlinked_prebuilt_dir(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, _ = _prebuilt_pack(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "RunCoff.exe").write_bytes(b"keep")
    (repo / "pack/module_source/csharp/prebuilt").symlink_to(outside)
    _fake_run(monkeypatch)
    problems = compile_csharp.build_prebuilt(repo, engine, tmp_path / "m")
    assert problems == [
        "code_execution/RunCoff: Prebuilt 'csharp/prebuilt/RunCoff.exe' "
        + "must not pass through a symlink"
    ]
    assert (outside / "RunCoff.exe").read_bytes() == b"keep"


def test_build_prebuilt_removes_stale_output_when_beacon_check_fails(
    tmp_path, monkeypatch
):
    engine = _engine(tmp_path)
    repo, program = _prebuilt_pack(tmp_path)
    _mismatch_blob(program)
    stale = repo / "pack/module_source/csharp/prebuilt/RunCoff.exe"
    stale.parent.mkdir()
    stale.write_bytes(b"MZ-stale")
    _fake_run(monkeypatch)
    problems = compile_csharp.build_prebuilt(repo, engine, tmp_path / "m")
    assert any("not_in_blob" in p for p in problems)
    assert not stale.exists()


def test_build_prebuilt_keeps_program_cs_line_endings(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    repo, program = _prebuilt_pack(tmp_path)
    program.write_bytes(program.read_bytes().replace(b"\n", b"\r\n"))
    seen = _fake_run(monkeypatch)
    assert compile_csharp.build_prebuilt(repo, engine, tmp_path / "m") == []
    assert seen["embedded"][0].count(b"\r\n") == 3  # noqa: PLR2004
    assert b"\r\r" not in seen["embedded"][0]


def _pinned_module(name):
    doc = _module(name, libs=())
    doc["csharp"]["ReferenceAssemblies"] = [
        {
            "Name": "X.dll",
            "Source": {"NuGet": "X@1.0", "Path": "lib/X.dll"},
            "Sha256": "0" * 64,
            "Deploy": "OsProvided",
        }
    ]
    return doc


def _set_abi(engine, abi):
    (engine / "Data/abi").write_text(f"{abi}\n")


def test_reference_root_passed_on_abi4(tmp_path):
    engine = _engine(tmp_path)
    _set_abi(engine, 4)
    repo = _pack(tmp_path, {"a/Pinned": _pinned_module("Pinned")})
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 0
    (argv,) = _calls(engine)
    root = str(repo.resolve() / "pack/module_source/references")
    assert argv[argv.index("--reference-root") + 1] == root


def test_reference_root_omitted_on_abi3(tmp_path):
    engine = _engine(tmp_path)
    _set_abi(engine, 3)
    repo = _pack(tmp_path, {"a/Alpha": _module("Alpha")})
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 0
    (argv,) = _calls(engine)
    assert "--reference-root" not in argv


def test_pinned_module_fails_on_abi3(tmp_path, capsys):
    engine = _engine(tmp_path)
    _set_abi(engine, 3)
    repo = _pack(tmp_path, {"a/Pinned": _pinned_module("Pinned")})
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 1
    err = capsys.readouterr().err
    assert (
        "a/Pinned: declares pinned reference assemblies but the engine is ABI 3; "
        "needs ABI >= 4" in err
    )
    assert _calls(engine) == []


def test_unpinned_module_unaffected_on_abi3(tmp_path):
    engine = _engine(tmp_path)
    _set_abi(engine, 3)
    repo = _pack(
        tmp_path, {"a/Alpha": _module("Alpha"), "a/Pinned": _pinned_module("Pinned")}
    )
    assert compile_csharp.main([str(repo), "--engine", str(engine)]) == 1
    (argv,) = _calls(engine)
    assert "--reference-root" not in argv
    assert "Alpha" in base64.b64decode(argv[argv.index("--yaml") + 1]).decode()


def _pinned_prebuilt_pack(tmp_path):
    repo, _ = _prebuilt_pack(tmp_path)
    path = repo / "pack/modules/csharp/code_execution/RunCoff.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["csharp"]["ReferenceAssemblies"] = _pinned_module("P")["csharp"][
        "ReferenceAssemblies"
    ]
    path.write_text(yaml.safe_dump(doc))
    return repo


def test_prebuilt_gets_reference_root_on_abi4(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    _set_abi(engine, 4)
    repo = _pinned_prebuilt_pack(tmp_path)
    _fake_run(monkeypatch)
    assert compile_csharp.build_prebuilt(repo, engine, tmp_path / "m") == []
    (argv,) = _calls(engine)
    root = str(repo / "pack/module_source/references")
    assert argv[argv.index("--reference-root") + 1] == root


def test_prebuilt_pinned_fails_on_abi3(tmp_path, monkeypatch):
    engine = _engine(tmp_path)
    _set_abi(engine, 3)
    repo = _pinned_prebuilt_pack(tmp_path)
    _fake_run(monkeypatch)
    problems = compile_csharp.build_prebuilt(repo, engine, tmp_path / "m")
    assert problems == [
        "code_execution/RunCoff: declares pinned reference assemblies but the "
        "engine is ABI 3; needs ABI >= 4"
    ]
    assert _calls(engine) == []
