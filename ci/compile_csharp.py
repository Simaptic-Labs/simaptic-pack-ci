"""csharp-build: ``compile_csharp.py <pack repo> --engine <SimapticCompiler dir>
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
Ported from Simaptic core's ``server/src/simaptic/test/test_compile_csharp.py`` (PR 5c).
"""

import argparse
import base64
import hashlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_common import report  # noqa: E402
from references import pinned_references  # noqa: E402

# The heaviest compiles (SharpHound ~60 s, Rubeus ~20 s): release runs only.
RELEASE_ONLY = {"situational_awareness/SharpHound", "credentials/Rubeus"}
ENGINE_PER_TASK = "engine_per_task"


def compiler_yaml(raw: dict) -> str:
    """The engine YAML for a module, as Simaptic's ModuleService._load_module
    builds it."""
    dict_yaml = dict(raw.get("csharp") or {})
    for server_only in ("CompileMode", "Prebuilt"):
        dict_yaml.pop(server_only, None)  # Simaptic strips these before the engine
    dict_yaml.update(
        {
            "Name": raw.get("name", ""),
            "Language": raw.get("language", ""),
            "TokenTask": False,
        }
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
    return yaml.safe_dump(
        [dict_yaml], sort_keys=False, default_flow_style=False, allow_unicode=True
    )


def compile_mode(raw: dict) -> str:
    """Simaptic's derive_compile_mode, over the raw YAML."""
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


def engine_abi(engine: Path) -> int:
    """The engine's ABI from ``Data/abi``; 0 when the file is absent."""
    abi = engine / "Data/abi"
    return int(abi.read_text().strip()) if abi.is_file() else 0


def reference_gate(
    repo: Path, abi: int, module_id: str, raw: dict
) -> tuple[Path | None, str | None]:
    """(reference root to pass, problem) for one module on an engine of ``abi``.

    ABI >= 4 engines get the pack's reference root; older engines reject the
    flag, so a module with pinned references cannot build on them.
    """
    if abi >= 4:
        return repo / "pack/module_source/references", None
    if pinned_references(raw):
        return None, (
            f"{module_id}: declares pinned reference assemblies but the engine "
            f"is ABI {abi}; needs ABI >= 4"
        )
    return None, None


def compile_one(
    engine: Path,
    raw: dict,
    source_root: Path,
    out: Path | None = None,
    reference_root: Path | None = None,
) -> str | None:
    """Compile one module; None on success, else the engine's error output.

    The output is discarded unless ``out`` is given, in which case it is kept there.
    """
    csharp = raw.get("csharp") or {}
    versions = csharp.get("CompatibleDotNetVersions") or []
    if not versions:
        return "no CompatibleDotNetVersions"
    with tempfile.TemporaryDirectory() as tmp:
        target = out if out is not None else Path(tmp) / "module.exe"
        target.parent.mkdir(parents=True, exist_ok=True)
        args = [
            "./SimapticCompiler",
            "--output",
            str(target),
            "--dotnet-version",
            str(versions[0]).lower(),
            "--yaml",
            base64.b64encode(compiler_yaml(raw).encode()).decode(),
            "--source-root",
            str(source_root),
        ]
        if csharp.get("MergeReferences"):
            args.append("--merge-references")
        if reference_root is not None:
            args += ["--reference-root", str(reference_root)]
        result = subprocess.run(
            args, cwd=engine, capture_output=True, text=True, check=False
        )
        if result.returncode or not target.is_file():
            if target.is_file():
                target.unlink()
            return (
                result.stderr or result.stdout or f"exit {result.returncode}"
            ).strip()
    return None


AMD64 = 0x8664
IMAGE_SYM_CLASS_EXTERNAL = 2
# machine, sections, time, symtab ptr, nsyms, opt size, flags
COFF_HEADER = struct.Struct("<HHIIIHH")
# name, value, section, type, storage class, aux count
COFF_SYMBOL = struct.Struct("<8sIhHBB")
BEACON_LITERAL = re.compile(r'(\s+byte\[\] beacon_data = Decode\(")[^"]*("\);)')
COFF_LOADER = "CS_COFFLoader"
BEACON_SOURCE = "beacon_object/src/beacon_compatibility.c"
BEACON_INCLUDE = "beacon_object/include"


def coff_info(data: bytes) -> tuple[int, set[str]]:
    """The machine field and the names of the defined external symbols of a COFF object."""
    machine, _, _, symtab, count, _, _ = COFF_HEADER.unpack_from(data)
    strtab = symtab + count * COFF_SYMBOL.size
    names: set[str] = set()
    index = 0
    while index < count:
        name, _, section, _, storage, aux = COFF_SYMBOL.unpack_from(
            data, symtab + index * COFF_SYMBOL.size
        )
        if storage == IMAGE_SYM_CLASS_EXTERNAL and section > 0:
            if name[:4] == b"\0\0\0\0":
                offset = strtab + struct.unpack("<I", name[4:])[0]
                name = data[offset : data.index(b"\0", offset)]
            names.add(name.rstrip(b"\0").decode("ascii", "replace"))
        index += 1 + aux
    return machine, names


def check_beacon_object(rebuilt: bytes, committed: bytes) -> list[str]:
    """Problems with the rebuilt beacon object against the committed blob.

    It must be AMD64 and define the same external symbols; byte differences
    alone are fine (a different compiler emits different bytes).
    """
    problems = []
    machine, symbols = coff_info(rebuilt)
    if machine != AMD64:
        problems.append(
            f"beacon_compatibility.o: machine {machine:#x}, expected {AMD64:#x} (AMD64)"
        )
    _, expected = coff_info(committed)
    if symbols != expected:
        added, missing = sorted(symbols - expected), sorted(expected - symbols)
        problems.append(
            f"beacon_compatibility.o: defined symbols differ from the committed blob "
            f"(added: {', '.join(added) or 'none'}; missing: {', '.join(missing) or 'none'})"
        )
    return problems


def embed_beacon(program_cs: str, obj: bytes) -> str:
    """``program_cs`` with the beacon_data base64 literal replaced by ``obj``.

    The same replacement as the pack's Scripts/embed_blob.py, done here so CI
    never executes pack code.
    """
    match = BEACON_LITERAL.search(program_cs)
    if not match:
        raise ValueError(
            'no `byte[] beacon_data = Decode("...");` literal in Program.cs'
        )
    encoded = base64.b64encode(obj).decode("ascii")
    return (
        program_cs[: match.start()]
        + match.group(1)
        + encoded
        + match.group(2)
        + program_cs[match.end() :]
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rebuild_beacon(loader: Path) -> tuple[bytes | None, str]:
    """Compile the beacon object with MinGW inside ``loader``; (bytes, "") or (None, error)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "beacon_compatibility.o"
        args = [
            "x86_64-w64-mingw32-gcc",
            "-c",
            "-Os",
            "-I",
            BEACON_INCLUDE,
            BEACON_SOURCE,
            "-o",
            str(out),
        ]
        try:
            result = subprocess.run(
                args, cwd=loader, capture_output=True, text=True, check=False
            )
        except OSError as exc:
            return None, str(exc)
        if result.returncode or not out.is_file():
            return None, (
                result.stderr or result.stdout or f"exit {result.returncode}"
            ).strip()
        return out.read_bytes(), ""


def _embed_rebuilt_beacon(temp_root: Path, log: list[str]) -> list[str]:
    """Rebuild the beacon object, check it, and embed it into the TEMP copy's Program.cs."""
    loader = temp_root / COFF_LOADER
    program = loader / "CoffLoader/Program.cs"
    rebuilt, error = _rebuild_beacon(loader)
    if rebuilt is None:
        return [f"beacon_compatibility.o: build failed: {_summary(error)}"]
    # Bytes, not text: keeps any BOM (as \ufeff) and CRLF line endings intact.
    source = program.read_bytes().decode("utf-8")
    committed = BEACON_LITERAL.search(source)
    if committed is None:
        return [f"{COFF_LOADER}/CoffLoader/Program.cs: no beacon_data literal"]
    blob = base64.b64decode(
        re.search(r'Decode\("([^"]*)"', committed.group(0)).group(1)
    )
    problems = check_beacon_object(rebuilt, blob)
    if problems:
        return problems
    if rebuilt != blob:
        print(
            "notice: rebuilt beacon_compatibility.o differs byte-wise from the committed blob; "
            "same machine and external symbols",
            file=sys.stderr,
        )
    program.write_bytes(embed_beacon(source, rebuilt).encode("utf-8"))
    log.append(f"beacon_compatibility.o sha256={_sha256(rebuilt)}")
    return []


def build_prebuilt(
    repo: Path, engine: Path, manifest: Path, log: list[str] | None = None
) -> list[str]:
    """Build each module's ``csharp.Prebuilt`` artifact into ``pack/module_source/``.

    Writes one ``pack/``-relative path per built file to ``manifest`` (always,
    empty when no module declares one) and returns the problems. Provenance
    lines for the engine manifest are appended to ``log``.
    """
    log = log if log is not None else []
    abi = engine_abi(engine)
    base = repo / "pack/module_source"
    real_base = repo.resolve() / "pack/module_source"
    source_root = base / "csharp"
    problems: list[str] = []
    built: list[str] = []
    declared: set[str] = set()
    for path in sorted((repo / "pack/modules/csharp").rglob("*.yaml")):
        raw = yaml.safe_load(path.read_text()) or {}
        prebuilt = (raw.get("csharp") or {}).get("Prebuilt")
        if not prebuilt:
            continue
        label = (
            path.relative_to(repo / "pack/modules/csharp").with_suffix("").as_posix()
        )
        if (
            not isinstance(prebuilt, str)
            or not prebuilt.startswith("csharp/prebuilt/")
            or not prebuilt.endswith(".exe")
            or ".." in Path(prebuilt).parts
        ):
            problems.append(
                f"{label}: Prebuilt {prebuilt!r} must be a .exe under csharp/prebuilt/"
            )
            continue
        if prebuilt in declared:
            problems.append(
                f"{label}: Prebuilt {prebuilt!r} is already declared by another module"
            )
            continue
        declared.add(prebuilt)
        out = base / prebuilt
        if out.resolve() != real_base / prebuilt:
            problems.append(
                f"{label}: Prebuilt {prebuilt!r} must not pass through a symlink"
            )
            continue
        if out.is_file():
            out.unlink()  # a stale build must not survive a failed one
        reference_root, problem = reference_gate(repo, abi, label, raw)
        if problem:
            problems.append(problem)
            continue
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp) / "csharp"
            shutil.copytree(source_root, temp_root)
            libs = raw["csharp"].get("ReferenceSourceLibraries") or []
            if any(
                str(lib.get("Location", "")).startswith(COFF_LOADER) for lib in libs
            ):
                found = _embed_rebuilt_beacon(temp_root, log)
                if found:
                    problems.extend(f"{label}: {p}" for p in found)
                    continue
            error = compile_one(
                engine, raw, temp_root, out, reference_root=reference_root
            )
        if error is not None:
            problems.append(f"{label}: prebuilt compile failed: {_summary(error)}")
            print(f"--- {label}\n{error}", file=sys.stderr)
            continue
        built.append(out.relative_to(repo).as_posix())
        log.append(f"prebuilt: {built[-1]} sha256={_sha256(out.read_bytes())}")
    manifest.write_text("".join(f"{b}\n" for b in built))
    return problems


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
    parser.add_argument(
        "--engine",
        type=Path,
        required=True,
        help="SimapticCompiler dir (changed in place)",
    )
    parser.add_argument(
        "--release", action="store_true", help="also compile the release-only modules"
    )
    parser.add_argument(
        "--prebuilt-manifest",
        type=Path,
        help="build csharp.Prebuilt artifacts; list them here",
    )
    parser.add_argument(
        "--manifest", type=Path, help="write the build provenance record here"
    )
    args = parser.parse_args(argv)
    repo, engine = args.pack_dir.resolve(), args.engine.resolve()
    source_root = repo / "pack/module_source/csharp"
    libraries = pack_libraries(repo)  # before build_prebuilt adds prebuilt/
    hide_bundled(engine, libraries)
    modules = modules_to_compile(repo, release=args.release)
    abi = engine_abi(engine)
    problems = []
    for module_id, raw in modules:
        reference_root, problem = reference_gate(repo, abi, module_id, raw)
        if problem:
            problems.append(problem)
            continue
        error = compile_one(engine, raw, source_root, reference_root=reference_root)
        if error is not None:
            problems.append(f"{module_id}: compile failed: {_summary(error)}")
            print(f"--- {module_id}\n{error}", file=sys.stderr)
    compiled = len(modules) - len(problems)
    provenance: list[str] = []
    if args.prebuilt_manifest:
        problems += build_prebuilt(repo, engine, args.prebuilt_manifest, provenance)
    if args.manifest:
        args.manifest.write_text(
            f"engine: {engine.parent.name}\nabi: {abi}\n"
            f"modules compiled: {compiled}\n"
            f"bundled libraries hidden: {', '.join(libraries) or 'none'}\n"
            + "".join(f"{line}\n" for line in provenance)
        )
    return report(problems)


if __name__ == "__main__":
    sys.exit(main())
