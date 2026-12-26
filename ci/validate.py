"""validate job: ``validate.py <pack dir> --simaptic-ce <checkout>`` (spec R3).

1. ``./simaptic plugin validate pack/`` must report no error and no "an
   install skips this module" warning.
2. Every module YAML lies under one of the lock's ``roots``.
3. Every ``script_path``, ``bof.x86``/``bof.x64`` and source-like string literal
   (a ``/`` and a known extension) in a module ``.py`` resolves to a file under
   ``pack/module_source/``. A literal naming one of Simaptic's own non-module-source
   files under ``server/src/simaptic/server/data`` (``data/misc/...``) is a core-data
   reference: allowed, with a note.
4. No ``.py`` under ``pack/`` other than in ``module_source/`` or paired with a
   same-named module YAML (it would count as server Python,
   ``plugin_content.py``).
5. A pack that ships a ``language: bof`` module declares ``csharp-core`` in its
   ``plugin.yaml`` ``dependencies`` (any range): .NET agents run every BOF through
   the RunCOFF loader that pack ships. csharp-core itself is exempt.
"""

import argparse
import ast
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import provenance  # noqa: E402
import references  # noqa: E402

from ci_common import (  # noqa: E402
    CIError,
    load_yaml,
    pack_kind,
    pack_root,
    plugin_config,
    read_lock,
    report,
)

SKIPPED = "an install skips this module"
SOURCE_EXTENSIONS = frozenset(
    {
        ".ps1",
        ".psm1",
        ".psd1",
        ".py",
        ".o",
        ".dll",
        ".exe",
        ".bin",
        ".cs",
        ".c",
        ".h",
        ".json",
        ".xml",
        ".txt",
        ".dat",
        ".zip",
    }
)
MAX_LITERAL = 300
RUNCOFF_PACK = "csharp-core"


def plugin_validate(repo: Path, simaptic_ce: Path) -> list[str]:
    result = subprocess.run(
        [str(simaptic_ce / "simaptic"), "plugin", "validate", str(repo / "pack")],
        cwd=simaptic_ce,
        capture_output=True,
        text=True,
        check=False,
    )
    problems = []
    lines = (result.stdout + result.stderr).splitlines()
    if result.returncode:
        problems.append(
            "plugin validate failed:\n  "
            + "\n  ".join(line for line in lines if line.strip())
        )
    problems += [f"plugin validate: {line}" for line in lines if SKIPPED in line]
    return problems


def _module_yamls(modules: Path) -> list[Path]:
    return sorted(
        p for p in modules.rglob("*") if p.is_file() and p.suffix in {".yaml", ".yml"}
    )


def check_roots(repo: Path, modules: Path, roots: list[str]) -> list[str]:
    problems = []
    for path in _module_yamls(modules):
        rel = path.relative_to(modules).as_posix()
        if not any(rel.startswith(f"{root.rstrip('/')}/") for root in roots):
            problems.append(
                f"{path.relative_to(repo).as_posix()} is outside the pack's roots "
                f"({', '.join(roots)})"
            )
    return problems


def _resolves(source_dir: Path, value: str) -> bool:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        return False
    return (source_dir / path).is_file()


def _is_source_like(value: str) -> bool:
    return (
        0 < len(value) <= MAX_LITERAL
        and "/" in value
        and "://" not in value
        and not value.startswith(("/", "~"))
        and not any(c in value for c in "\n\0\\ \t")
        and Path(value).suffix.lower() in SOURCE_EXTENSIONS
    )


def _core_data(simaptic_ce: Path, value: str) -> bool:
    """A literal that names a file of Simaptic's own ``server/src/simaptic/server/data``
    tree other than a module source (``data/misc/python_modules/mss.zip``): the module
    reads it from the install, not from the pack."""
    data = simaptic_ce / "server/src/simaptic/server/data"
    path = data / Path(value).relative_to("data") if value.startswith("data/") else None
    return (
        path is not None
        and ".." not in Path(value).parts
        and path.is_file()
        and not path.is_relative_to(data / "module_source")
    )


def check_sources(
    repo: Path, modules: Path, source_dir: Path, simaptic_ce: Path
) -> list[str]:
    problems = []
    for path in _module_yamls(modules):
        label = path.relative_to(repo).as_posix()
        try:
            doc = load_yaml(path)
        except CIError as e:
            problems.append(str(e))
            continue
        doc = doc if isinstance(doc, dict) else {}
        bof = doc.get("bof") if isinstance(doc.get("bof"), dict) else {}
        refs = {
            "script_path": doc.get("script_path"),
            "bof.x86": bof.get("x86"),
            "bof.x64": bof.get("x64"),
        }
        for key, value in refs.items():
            if value and not _resolves(source_dir, str(value)):
                problems.append(
                    f"{label}: {key} {value!r} is not a file under pack/module_source/"
                )
        generator = path.with_suffix(".py")
        if generator.is_file():
            try:
                tree = ast.parse(generator.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError) as e:
                problems.append(f"{generator.relative_to(repo).as_posix()}: {e}")
                continue
            literals = {
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _is_source_like(node.value)
            }
            name = generator.relative_to(repo).as_posix()
            for value in sorted(literals):
                if _resolves(source_dir, value):
                    continue
                if _core_data(simaptic_ce, value):
                    print(f"note: {name} reads core file {value}")
                else:
                    problems.append(
                        f"{name}: source path {value!r} "
                        "is not a file under pack/module_source/"
                    )
    return problems


def check_python(repo: Path, root: Path, modules: Path, source_dir: Path) -> list[str]:
    problems = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if Path(dirpath, d) != source_dir and d != "__pycache__"
        )
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            path = Path(dirpath) / name
            in_modules = path.is_relative_to(modules)
            paired = in_modules and any(
                path.with_suffix(ext).is_file() for ext in (".yaml", ".yml")
            )
            if not paired:
                problems.append(
                    f"{path.relative_to(repo).as_posix()}: Python outside "
                    "pack/module_source/ that is not a generator paired with a "
                    "same-named module YAML (it would count as server Python)"
                )
    return problems


def check_bof_dependency(repo: Path, root: Path, modules: Path) -> list[str]:
    """Rule 5: a pack with BOF modules declares the csharp-core dependency."""
    bofs = []
    for path in _module_yamls(modules):
        try:
            doc = load_yaml(path)
        except CIError:
            continue  # check_sources reports it
        if isinstance(doc, dict) and str(doc.get("language", "")).lower() == "bof":
            bofs.append(path.relative_to(repo).as_posix())
    if not bofs:
        return []
    try:
        config = plugin_config(repo)
    except CIError as e:
        return [str(e)]
    if config.get("name") == RUNCOFF_PACK:
        return []
    deps = config.get("dependencies") or []
    if isinstance(deps, list) and any(
        isinstance(d, dict) and d.get("name") == RUNCOFF_PACK for d in deps
    ):
        return []
    shown = bofs[0] if len(bofs) == 1 else f"{bofs[0]} and {len(bofs) - 1} more"
    return [
        f"{root.relative_to(repo).as_posix()}/plugin.yaml: the pack ships BOF "
        f"modules ({shown}) but does not declare the {RUNCOFF_PACK} dependency; "
        f".NET agents run BOFs through its RunCOFF loader. Add "
        f"{{name: {RUNCOFF_PACK}, version: '>=1.1.0'}} to dependencies"
    ]


def check_references(repo: Path, modules: Path) -> list[str]:
    problems, loaded = [], []
    for path in _module_yamls(modules):
        try:
            raw = load_yaml(path)
        except CIError as e:
            problems.append(str(e))
            continue
        if isinstance(raw, dict) and isinstance(raw.get("csharp"), dict):
            label = path.relative_to(repo).as_posix()
            loaded.append((label, raw))
            problems += references.reference_problems(label, raw)
    problems += references.location_conflicts(loaded)
    problems += references.tracked_dll_problems(repo, loaded)
    return problems


def validate_plugin_pack(repo: Path, simaptic_ce: Path) -> int:
    try:
        kind = pack_kind(repo)
    except CIError as e:
        return report([str(e)])
    if kind != "plugin":
        return report(
            [
                "--plugin given but pack/plugin.yaml is not a plugin pack "
                "(needs main and no modules_dir)"
            ]
        )
    problems = plugin_validate(repo, simaptic_ce)
    if provenance.has_sources(repo):
        problems += provenance.check(repo)
    return report(problems)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--simaptic-ce", required=True, type=Path)
    parser.add_argument(
        "--plugin",
        action="store_true",
        help="validate a plugin pack (plugin.yaml sets main, no modules_dir)",
    )
    args = parser.parse_args(argv)
    repo, simaptic_ce = args.pack_dir.resolve(), args.simaptic_ce.resolve()
    if args.plugin:
        return validate_plugin_pack(repo, simaptic_ce)
    try:
        root = pack_root(repo)
        lock = read_lock(repo)
    except CIError as e:
        return report([str(e)])
    roots = lock.get("roots")
    problems = []
    if not isinstance(roots, list) or not roots:
        problems.append("shared-sources.lock has no roots")
        roots = []
    problems += plugin_validate(repo, simaptic_ce)
    modules, source_dir = root / "modules", root / "module_source"
    if modules.is_dir():
        problems += check_roots(repo, modules, roots)
        problems += check_sources(repo, modules, source_dir, simaptic_ce)
        problems += check_python(repo, root, modules, source_dir)
        problems += check_references(repo, modules)
        problems += check_bof_dependency(repo, root, modules)
    else:
        problems.append("pack/modules is not a directory")
    # BOF packs vendor upstream C under src/, C# packs library source under
    # pack/module_source/csharp/; verify provenance + licenses.
    if provenance.has_sources(repo):
        problems += provenance.check(repo)
    return report(problems)


if __name__ == "__main__":
    sys.exit(main())
