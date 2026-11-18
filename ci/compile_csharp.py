"""csharp-build: ``compile_csharp.py <pack repo> --engine <EmpireCompiler dir>
[--release] [--manifest FILE]``.

Compiles every ``ci_prebuilt`` / ``compile_at_install`` C# module in the pack
with the real engine, against ``--source-root pack/module_source/csharp``,
after deleting the engine's own bundled copy of each library the pack ships.
The engine falls back to its bundled copy when a source root lacks a library,
so hiding it is what makes a missing or broken pack library fail here instead
of compiling from source the pack does not ship. ``--engine`` is therefore
changed in place: pass a disposable copy (CI's runner copy is one).

``engine_per_task`` modules (``custom_generate``, or an explicit
``csharp.CompileMode``) and modules with no ``Code`` (Spawn delegates to
Assembly) are not compiled here; their inputs exist only at task time, and the
generate job drives them. The two heaviest compiles are release-only.

Exits 0 when every module compiled, 1 after naming each failure on stderr.
Ported from Empire core's ``empire/test/test_compile_csharp.py`` (PR 5c).
"""

import argparse
import base64
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_common import report  # noqa: E402

# The heaviest compiles (SharpHound ~60 s, Rubeus ~20 s): release runs only.
RELEASE_ONLY = {"situational_awareness/SharpHound", "credentials/Rubeus"}
ENGINE_PER_TASK = "engine_per_task"


def compiler_yaml(raw: dict) -> str:
    """The engine YAML for a module, as Empire's ModuleService._load_module
    builds it."""
    dict_yaml = dict(raw.get("csharp") or {})
    dict_yaml.pop("CompileMode", None)  # Empire strips it before the engine
    dict_yaml.update(
        {"Name": raw.get("name", ""), "Language": raw.get("language", ""), "TokenTask": False}
    )
    dict_yaml["ReferenceSourceLibraries"] = [
        {
            "Name": lib.get("Name", ""),
            "Description": lib.get("Description", ""),
            "Location": lib.get("Location", ""),
            "Language": lib.get("Language", "CSharp"),
            "CompatibleDotNetVersions": lib.get("CompatibleDotNetVersions", []),
            "ReferenceAssemblies": lib.get("ReferenceAssemblies", []),
            "EmbeddedResources": lib.get("EmbeddedResources", []),
        }
        for lib in dict_yaml.get("ReferenceSourceLibraries") or []
    ]
    return yaml.safe_dump([dict_yaml], sort_keys=False, default_flow_style=False, allow_unicode=True)


def compile_mode(raw: dict) -> str:
    """Empire's derive_compile_mode, over the raw YAML."""
    csharp = raw.get("csharp") or {}
    if csharp.get("CompileMode"):
        return str(csharp["CompileMode"])
    if (raw.get("advanced") or {}).get("custom_generate"):
        return ENGINE_PER_TASK
    if csharp.get("ReferenceSourceLibraries"):
        return "compile_at_install"
    return "ci_prebuilt"


def modules_to_compile(repo: Path, *, release: bool) -> list[tuple[str, dict]]:
    """(module id relative to modules/csharp, raw YAML) for each module to compile."""
    base = repo / "pack/modules/csharp"
    found = []
    for path in sorted(base.rglob("*.yaml")):
        raw = yaml.safe_load(path.read_text()) or {}
        module_id = path.relative_to(base).with_suffix("").as_posix()
        if raw.get("language") != "csharp" or not (raw.get("csharp") or {}).get("Code"):
            continue
        if compile_mode(raw) == ENGINE_PER_TASK:
            continue
        if module_id in RELEASE_ONLY and not release:
            continue
        found.append((module_id, raw))
    return found


def pack_libraries(repo: Path) -> list[str]:
    """Top-level library directories the pack ships under module_source/csharp/."""
    base = repo / "pack/module_source/csharp"
    return sorted(p.name for p in base.iterdir() if p.is_dir()) if base.is_dir() else []


def hide_bundled(engine: Path, libs: list[str]) -> None:
    """Delete the engine's bundled copy of each library in ``libs``."""
    bundled = engine / "Data/ReferenceSourceLibraries"
    for lib in libs:
        shutil.rmtree(bundled / lib, ignore_errors=True)


def compile_one(engine: Path, raw: dict, source_root: Path) -> str | None:
    """Compile one module; None on success, else the engine's error output."""
    csharp = raw.get("csharp") or {}
    versions = csharp.get("CompatibleDotNetVersions") or []
    if not versions:
        return "no CompatibleDotNetVersions"
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "module.exe"
        args = [
            "./EmpireCompiler",
            "--output", str(out),
            "--dotnet-version", str(versions[0]).lower(),
            "--yaml", base64.b64encode(compiler_yaml(raw).encode()).decode(),
            "--source-root", str(source_root),
        ]
        if csharp.get("MergeReferences"):
            args.append("--merge-references")
        result = subprocess.run(args, cwd=engine, capture_output=True, text=True, check=False)
        if result.returncode or not out.is_file():
            return (result.stderr or result.stdout or f"exit {result.returncode}").strip()
    return None


def _summary(error: str) -> str:
    """The engine's error line, not the stack trace that follows it."""
    lines = [line.strip() for line in error.splitlines() if line.strip()]
    for line in lines:
        if "error" in line.lower() and not line.startswith("at "):
            return line
    return lines[0] if lines else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--engine", type=Path, required=True, help="EmpireCompiler dir (changed in place)")
    parser.add_argument("--release", action="store_true", help="also compile the release-only modules")
    parser.add_argument("--manifest", type=Path, help="write the build provenance record here")
    args = parser.parse_args(argv)
    repo, engine = args.pack_dir.resolve(), args.engine.resolve()
    source_root = repo / "pack/module_source/csharp"
    hide_bundled(engine, pack_libraries(repo))
    modules = modules_to_compile(repo, release=args.release)
    problems = []
    for module_id, raw in modules:
        error = compile_one(engine, raw, source_root)
        if error is not None:
            problems.append(f"{module_id}: compile failed: {_summary(error)}")
            print(f"--- {module_id}\n{error}", file=sys.stderr)
    if args.manifest:
        abi = (engine / "Data/abi").read_text().strip() if (engine / "Data/abi").is_file() else "0"
        args.manifest.write_text(
            f"engine: {engine.parent.name}\nabi: {abi}\n"
            f"modules compiled: {len(modules) - len(problems)}\n"
            f"bundled libraries hidden: {', '.join(pack_libraries(repo)) or 'none'}\n"
        )
    return report(problems)


if __name__ == "__main__":
    sys.exit(main())
