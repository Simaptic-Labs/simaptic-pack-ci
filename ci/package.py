"""package job: ``package.py <pack dir> --tag vX.Y.Z --out <dir>
[--built-manifest <file>]`` (spec R3).

Writes ``<id>-<version>.tar.gz`` and its ``.sha256`` sidecar into ``--out``.
The archive root is the plugin root (contents of ``pack/``, so the registry
entry needs no ``subdirectory``): sorted regular-file members, no ``.git``,
fixed owner (uid/gid=0) and mtime (0), so the same tree produces the same
bytes.

For a BOF pack, the ``bof-build`` CI job uploads a ``bofs.manifest`` naming
the ``.o`` files it built under ``pack/module_source/bof/``. Passing that
file via ``--built-manifest`` adds those built files to the same tarball,
so the one archive carries the git source AND the CI-built objects. The
checks:

- Every tracked file under ``pack/`` appears in the archive with the same
  content and mode.
- Every ``--built-manifest`` entry is a ``.o`` under ``pack/module_source/bof/``,
  is not tracked in git, and resolves to a real file on disk.
- No ``.o`` is tracked anywhere under ``pack/`` (committing a ``.o`` would
  bypass the "built from source in CI" guarantee).
- Every module YAML's non-empty ``bof.x86`` / ``bof.x64`` path resolves to a
  tarball member under ``module_source/<path>``.

Without ``--built-manifest`` the behaviour matches the pre-BOF-packs script:
the tarball holds only the git-tracked pack files and the no-``.o``-tracked
rule still applies (empty manifest = no built files allowed).
"""

import argparse
import gzip
import hashlib
import io
import subprocess
import sys
import tarfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import TAG, CIError, plugin_config, plugin_id, report  # noqa: E402

PREFIX = "pack/"
BOF_PREFIX = "pack/module_source/bof/"
CSHARP_PREBUILT_PREFIX = "pack/module_source/csharp/prebuilt/"
REFERENCES_NUGET_PREFIX = "pack/module_source/references/nuget/"
# The C# areas: an .exe, .compiled or .dll there is a build output or a
# reference assembly. Elsewhere in module_source it is a module payload
# (e.g. invoke_ntsd's ntsd_x64.exe), tracked like any other source file.
# Same scope as references.tracked_dll_problems.
CSHARP_AREAS = ("pack/module_source/csharp/", "pack/module_source/references/")


def _git(repo: Path, *args: str, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=text,
        check=False,
    )


def tracked_files(repo: Path) -> list[str]:
    """Every ``pack/``-prefixed path git has at HEAD, sorted."""
    listing = _git(repo, "ls-files", "-z", "--", "pack").stdout
    return sorted(p for p in listing.split("\0") if p)


def read_manifest(manifest: Path) -> list[Path]:
    """Parse the ``bof-build`` manifest into pack-relative Path objects.

    One ``pack/``-prefixed path per line; blank lines and ``#`` comments ignored.
    """
    paths: list[Path] = []
    for line in manifest.read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        paths.append(Path(s))
    return paths


def build(repo: Path, out: Path, built: list[Path] | tuple[Path, ...] = ()) -> bytes:
    """Write the deterministic tarball to ``out`` and return its bytes.

    The archive root is ``pack/``; every git-tracked file under ``pack/`` is
    added with its own mode, then every ``built`` path (pack-relative on
    disk) is added with mode 0o644. The archive is sorted on the served
    path (git files first through ``tracked_files`` order, then ``built``
    sorted by served path), de-duplicated against the git set.
    """
    raw = io.BytesIO()
    served_from_tracked: set[str] = set()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for rel in tracked_files(repo):
            path = repo / rel
            if path.is_symlink() or not path.is_file():
                raise CIError(f"{rel} is not a regular file")
            served = rel[len(PREFIX):]
            served_from_tracked.add(served)
            info = tarfile.TarInfo(served)
            data = path.read_bytes()
            info.size = len(data)
            info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
        # Sort by served path so determinism does not depend on manifest ordering.
        for path in sorted(set(built), key=lambda p: p.as_posix()):
            served = path.as_posix()[len(PREFIX):] if path.as_posix().startswith(PREFIX) else path.as_posix()
            if served in served_from_tracked:
                # A built file and a tracked file at the same path: the tracked
                # one wins (check_built already flags this as an error, but
                # avoid writing two members with the same name).
                continue
            abs_path = repo / path
            if abs_path.is_symlink() or not abs_path.is_file():
                raise CIError(f"{path.as_posix()} named by manifest is not a regular file")
            info = tarfile.TarInfo(served)
            data = abs_path.read_bytes()
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    out.write_bytes(buffer.getvalue())
    return buffer.getvalue()


def _members(tar: tarfile.TarFile, strip: str) -> dict[str, tuple[str, int]]:
    found = {}
    for member in tar.getmembers():
        if not member.isfile():
            continue
        extracted = tar.extractfile(member)
        if extracted is None:
            continue
        data = extracted.read()
        found[member.name.removeprefix(strip)] = (
            hashlib.sha256(data).hexdigest(),
            member.mode & 0o111,
        )
    return found


def check_against_git(
    repo: Path,
    tag: str,
    archive: bytes,
    built_names: set[str] = frozenset(),
) -> list[str]:
    """Verify every git-archive member is in the tarball, byte-for-byte.

    Extras are allowed only when their served path is in ``built_names``
    (the ``--built-manifest`` paths with ``pack/`` stripped).
    """
    exported = _git(repo, "archive", "--format=tar", tag, "pack/", text=False)
    if exported.returncode:
        err = exported.stderr
        if isinstance(err, bytes):
            err = err.decode().strip()
        return [f"git archive {tag} pack/ failed: {err}"]
    with tarfile.open(fileobj=io.BytesIO(exported.stdout)) as tar:
        expected = _members(tar, PREFIX)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        actual = _members(tar, "")
    problems = [
        f"{n}: in git archive {tag}, not in the tarball"
        for n in sorted(expected.keys() - actual.keys())
    ]
    problems += [
        f"{n}: in the tarball, not in git archive {tag} and not in the built manifest"
        for n in sorted(actual.keys() - expected.keys() - built_names)
    ]
    problems += [
        f"{n}: differs from git archive {tag}"
        for n in sorted(expected.keys() & actual.keys())
        if expected[n] != actual[n]
    ]
    return problems


def check_built(repo: Path, built: list[Path]) -> list[str]:
    """Every ``built`` path is an untracked CI-built artifact: a ``.o`` under
    ``pack/module_source/bof/``, an ``.exe`` under
    ``pack/module_source/csharp/prebuilt/`` or a ``.dll`` under
    ``pack/module_source/references/nuget/``.

    Also: no ``.o`` anywhere under ``pack/``, and no ``.exe`` in the C#
    areas, is tracked (closing the committed-binary hole the pre-BOF-pack
    ``package.py`` could not catch because ``git archive`` compared members by
    name only).
    """
    problems: list[str] = []
    tracked_pack = set(tracked_files(repo))
    for ext, scope in ((".o", PREFIX), (".exe", CSHARP_AREAS)):
        for p in sorted(
            p for p in tracked_pack if p.endswith(ext) and p.startswith(scope)
        ):
            problems.append(
                f"{p}: committed {ext} under pack/ (every {ext} must be built "
                "in CI, not tracked in git)"
            )
    for p in sorted(
        p for p in tracked_pack
        if p.startswith(REFERENCES_NUGET_PREFIX) and p.lower().endswith(".dll")
    ):
        problems.append(
            f"{p}: committed .dll under {REFERENCES_NUGET_PREFIX} (NuGet "
            "references are fetched in CI, not tracked in git)"
        )
    for path in built:
        posix = path.as_posix()
        # Defense-in-depth: reject traversal in manifest paths even though
        # the manifest is CI-generated from find(1) output. A path like
        # pack/module_source/bof/../../.ssh/id_rsa.o would satisfy the
        # "startswith" check and escape pack/ at open time.
        if ".." in path.parts:
            problems.append(
                f"{posix}: built-manifest path contains '..' (parent-dir traversal)"
            )
            continue
        if posix.startswith(BOF_PREFIX):
            ext = ".o"
        elif posix.startswith(CSHARP_PREBUILT_PREFIX):
            ext = ".exe"
        elif posix.startswith(REFERENCES_NUGET_PREFIX):
            ext = ".dll"
        else:
            problems.append(
                f"{posix}: built-manifest path must be under {BOF_PREFIX!r}, "
                f"{CSHARP_PREBUILT_PREFIX!r} or {REFERENCES_NUGET_PREFIX!r}"
            )
            continue
        if not posix.endswith(ext):
            problems.append(
                f"{posix}: built-manifest path must be a {ext} file"
            )
            continue
        if posix in tracked_pack:
            problems.append(
                f"{posix}: built-manifest names a git-tracked file; {ext} must be built, not committed"
            )
            continue
        if not (repo / path).is_file():
            problems.append(f"{posix}: built-manifest names a path that does not exist")
    return problems


def declared_built_paths(archive: bytes) -> set[str]:
    """Return every ``<module_source_dir>/<path>`` a module YAML in the archive
    declares via ``bof.x86`` / ``bof.x64`` / ``csharp.Prebuilt``. These are
    the only extras a pack tarball is allowed to carry beyond the git-tracked
    files; use the returned set as ``built_names`` for
    :func:`check_against_git` when you don't have the build manifest (e.g. at
    bundle-cut verify time). Packs declaring none return an empty set.
    """
    paths: set[str] = set()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        plugin_cfg: dict = {}
        for m in tar.getmembers():
            if m.name == "plugin.yaml":
                extracted = tar.extractfile(m)
                if extracted is not None:
                    plugin_cfg = yaml.safe_load(extracted.read()) or {}
                break
        modules_dir = plugin_cfg.get("modules_dir") or "modules"
        source_dir = plugin_cfg.get("module_source_dir") or "module_source"
        for m in tar.getmembers():
            if not (
                m.isfile()
                and m.name.startswith(modules_dir + "/")
                and m.name.endswith((".yaml", ".yml"))
            ):
                continue
            extracted = tar.extractfile(m)
            if extracted is None:
                continue
            try:
                doc = yaml.safe_load(extracted.read()) or {}
            except yaml.YAMLError:
                continue
            bof = doc.get("bof") or {}
            if isinstance(bof, dict):
                for arch in ("x86", "x64"):
                    rel = bof.get(arch)
                    if rel:
                        paths.add(f"{source_dir}/{rel}")
            csharp = doc.get("csharp") or {}
            if isinstance(csharp, dict) and csharp.get("Prebuilt"):
                paths.add(f"{source_dir}/{csharp['Prebuilt']}")
            for rel in _nuget_locations(doc):
                paths.add(f"{source_dir}/references/{rel}")
    return paths


def _nuget_entries(doc) -> list[dict]:
    from references import pinned_references

    out = []
    for entry in pinned_references(doc):
        source = entry.get("Source")
        if (
            isinstance(source, dict)
            and source.get("NuGet")
            and isinstance(entry.get("Location"), str)
        ):
            out.append(entry)
    return out


def _nuget_locations(doc) -> list[str]:
    return [e["Location"] for e in _nuget_entries(doc)]


def reference_hash_problems(archive: bytes) -> list[str]:
    """Every file under ``<module_source_dir>/references/nuget/`` in the archive
    is declared by a pinned NuGet entry and has that entry's ``Sha256``."""
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = [m for m in tar.getmembers() if m.isfile()]
        plugin_cfg: dict = {}
        for m in members:
            if m.name == "plugin.yaml":
                plugin_cfg = yaml.safe_load(tar.extractfile(m).read()) or {}
                break
        modules_dir = plugin_cfg.get("modules_dir") or "modules"
        source_dir = plugin_cfg.get("module_source_dir") or "module_source"
        root = f"{source_dir}/references/"
        expected: dict[str, set[str]] = {}
        for m in members:
            if not (
                m.name.startswith(modules_dir + "/")
                and m.name.endswith((".yaml", ".yml"))
            ):
                continue
            try:
                doc = yaml.safe_load(tar.extractfile(m).read()) or {}
            except yaml.YAMLError:
                continue
            for entry in _nuget_entries(doc):
                expected.setdefault(root + entry["Location"], set()).add(
                    str(entry.get("Sha256"))
                )
        problems = []
        for m in members:
            if not m.name.startswith(root + "nuget/"):
                continue
            digest = hashlib.sha256(tar.extractfile(m).read()).hexdigest()
            want = expected.get(m.name)
            if want is None:
                problems.append(f"{m.name}: reference file is not declared by any module YAML")
            elif digest not in want:
                problems.append(
                    f"{m.name}: sha256 is {digest}, the module YAML says "
                    f"{', '.join(sorted(want))}"
                )
    return sorted(problems)


def check_bof_objects(archive: bytes) -> list[str]:
    """Every module YAML's non-empty ``bof.x86`` / ``bof.x64`` resolves inside
    the archive to ``<module_source_dir>/<path>``.
    """
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = {m.name for m in tar.getmembers() if m.isfile()}
        plugin_cfg: dict = {}
        for m in tar.getmembers():
            if m.name == "plugin.yaml":
                extracted = tar.extractfile(m)
                if extracted is not None:
                    plugin_cfg = yaml.safe_load(extracted.read()) or {}
                break
        modules_dir = plugin_cfg.get("modules_dir") or "modules"
        source_dir = plugin_cfg.get("module_source_dir") or "module_source"
        yaml_members = [
            m for m in tar.getmembers()
            if m.isfile() and m.name.startswith(modules_dir + "/")
            and m.name.endswith((".yaml", ".yml"))
        ]
        problems: list[str] = []
        for m in yaml_members:
            extracted = tar.extractfile(m)
            if extracted is None:
                continue
            try:
                doc = yaml.safe_load(extracted.read()) or {}
            except yaml.YAMLError as exc:
                problems.append(f"{m.name}: YAML error: {exc}")
                continue
            bof = doc.get("bof") or {}
            if not isinstance(bof, dict):
                continue
            for arch in ("x86", "x64"):
                rel = bof.get(arch)
                if not rel:
                    continue
                served = f"{source_dir}/{rel}"
                if served not in members:
                    problems.append(
                        f"{m.name}: bof.{arch} {rel!r} has no file at {served} in the tarball"
                    )
    return sorted(set(problems))


BINARY_SUFFIXES = (".exe", ".compiled")


def _tracked_modules(repo: Path) -> list[tuple[str, dict]]:
    """(path, parsed YAML) for each tracked module YAML under ``pack/<modules_dir>/``."""
    modules_dir = plugin_config(repo).get("modules_dir") or "modules"
    prefix = f"{PREFIX}{modules_dir}/"
    modules = []
    for p in tracked_files(repo):
        if p.startswith(prefix) and p.endswith((".yaml", ".yml")):
            try:
                doc = yaml.safe_load((repo / p).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                continue  # check_bof_objects reports YAML errors
            if isinstance(doc, dict):
                modules.append((p, doc))
    return modules


def check_no_binaries(repo: Path) -> list[str]:
    """No ``.exe`` or ``.compiled`` is tracked in the C# areas; a tracked
    ``.dll`` must be the committed COM reference a module YAML declares
    (``references.tracked_dll_problems``).

    C# packs ship library source; the engine compiles it, and fetched NuGet
    references are added by CI, so only pinned COM interop DLLs are tracked.
    """
    from references import tracked_dll_problems

    problems = [
        f"{p}: committed binary in a C# area (C# packs ship source; the engine "
        "supplies reference assemblies)"
        for p in tracked_files(repo)
        if p.lower().endswith(BINARY_SUFFIXES) and p.startswith(CSHARP_AREAS)
    ]
    return problems + tracked_dll_problems(repo, _tracked_modules(repo))


def check_csharp_libraries(archive: bytes) -> list[str]:
    """Every ``csharp.ReferenceSourceLibraries[].Location`` a module YAML names
    is a directory under ``<module_source_dir>/csharp/`` holding at least one
    ``.cs`` file in the archive.

    The engine falls back to its own bundled copy of a library a
    ``--source-root`` lacks, so without this check a pack missing a library
    would still compile, from source it does not ship.
    """
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = [m for m in tar.getmembers() if m.isfile()]
        plugin_cfg: dict = {}
        for m in members:
            if m.name == "plugin.yaml":
                plugin_cfg = yaml.safe_load(tar.extractfile(m).read()) or {}
                break
        modules_dir = plugin_cfg.get("modules_dir") or "modules"
        source_dir = plugin_cfg.get("module_source_dir") or "module_source"
        sources = [m.name for m in members if m.name.lower().endswith(".cs")]
        problems: list[str] = []
        for m in members:
            if not (
                m.name.startswith(modules_dir + "/")
                and m.name.endswith((".yaml", ".yml"))
            ):
                continue
            try:
                doc = yaml.safe_load(tar.extractfile(m).read()) or {}
            except yaml.YAMLError:
                continue  # check_bof_objects reports YAML errors
            csharp = doc.get("csharp") if isinstance(doc, dict) else None
            libraries = (csharp or {}).get("ReferenceSourceLibraries") or []
            for library in libraries:
                location = str((library or {}).get("Location") or "")
                rel = location.replace("\\", "/").strip("/")
                served = f"{source_dir}/csharp/{rel}"
                if not any(name.startswith(served + "/") for name in sources):
                    problems.append(
                        f"{m.name}: ReferenceSourceLibraries Location {location!r} "
                        f"has no source at {served} in the tarball"
                    )
    return sorted(set(problems))


def check_csharp_prebuilt(archive: bytes) -> list[str]:
    """Every module YAML's ``csharp.Prebuilt`` resolves inside the archive to
    ``<module_source_dir>/<path>``, so a module never ships naming an artifact
    the CI build did not produce."""
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = [m for m in tar.getmembers() if m.isfile()]
        names = {m.name for m in members}
        plugin_cfg: dict = {}
        for m in members:
            if m.name == "plugin.yaml":
                plugin_cfg = yaml.safe_load(tar.extractfile(m).read()) or {}
                break
        modules_dir = plugin_cfg.get("modules_dir") or "modules"
        source_dir = plugin_cfg.get("module_source_dir") or "module_source"
        problems: list[str] = []
        for m in members:
            if not (
                m.name.startswith(modules_dir + "/")
                and m.name.endswith((".yaml", ".yml"))
            ):
                continue
            try:
                doc = yaml.safe_load(tar.extractfile(m).read()) or {}
            except yaml.YAMLError:
                continue  # check_bof_objects reports YAML errors
            csharp = doc.get("csharp") if isinstance(doc, dict) else None
            prebuilt = csharp.get("Prebuilt") if isinstance(csharp, dict) else None
            if prebuilt and f"{source_dir}/{prebuilt}" not in names:
                problems.append(
                    f"{m.name}: csharp.Prebuilt {prebuilt!r} has no file at "
                    f"{source_dir}/{prebuilt} in the tarball"
                )
    return sorted(set(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--built-manifest",
        type=Path,
        default=None,
        help="path to the bof-build manifest (one pack/-prefixed .o path per line)",
    )
    args = parser.parse_args(argv)
    repo = args.pack_dir.resolve()
    try:
        config = plugin_config(repo)
        version = str(config.get("version", ""))
        match = TAG.fullmatch(args.tag)
        if not match or match[1] != version:
            return report([f"tag {args.tag!r} does not equal v{version}"])
        if _git(repo, "rev-parse", "--verify", "-q", f"refs/tags/{args.tag}").returncode:
            return report([f"tag {args.tag} does not exist in {repo}"])
        built: list[Path] = []
        if args.built_manifest is not None:
            if not args.built_manifest.is_file():
                return report([f"--built-manifest {args.built_manifest} does not exist"])
            built = read_manifest(args.built_manifest)
        # pack/ must be clean except for files named by the built manifest
        # (which are by design untracked: CI just dropped them there). Use
        # -uall so every untracked file is listed individually; default
        # mode collapses untracked directories to one "?? pack/<dir>/" row.
        status = _git(
            repo, "status", "--porcelain", "-uall", "--", "pack"
        ).stdout.strip()
        allowed_untracked = {str(p) for p in built}
        dirty = []
        for line in status.splitlines():
            # status --porcelain: "XY path" where XY is the status code; untracked = "?? path"
            if len(line) < 4:
                continue
            code, path = line[:2], line[3:]
            if code == "??" and path in allowed_untracked:
                continue
            dirty.append(f"{code} {path}")
        if dirty:
            return report(["pack/ has uncommitted changes; package a clean tag:"] + dirty)
        problems = check_built(repo, built) + check_no_binaries(repo)
        if problems:
            return report(problems)
        args.out.mkdir(parents=True, exist_ok=True)
        name = f"{plugin_id(config['name'])}-{version}.tar.gz"
        archive = build(repo, args.out / name, built)
        built_names = {
            p.as_posix()[len(PREFIX):] if p.as_posix().startswith(PREFIX) else p.as_posix()
            for p in built
        }
        problems = check_against_git(repo, args.tag, archive, built_names)
        problems += check_bof_objects(archive)
        problems += check_csharp_libraries(archive)
        problems += check_csharp_prebuilt(archive)
        problems += reference_hash_problems(archive)
    except CIError as e:
        return report([str(e)])
    if problems:
        return report(problems)
    digest = hashlib.sha256(archive).hexdigest()
    (args.out / f"{name}.sha256").write_text(f"{digest}  {name}\n")
    print(f"{name} sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
