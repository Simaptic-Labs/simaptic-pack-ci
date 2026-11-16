"""package_bofs job: ``package_bofs.py <pack dir> --tag vX.Y.Z --out <dir>``.

For BOF packs only. Writes ``<id>-<version>-bofs.tar.gz`` and its
``.sha256`` sidecar into ``--out`` from the ``.o`` files CI built into
``pack/module_source/bof/``. The archive root matches ``package.py``
(contents of ``pack/``), so a BOF ``.o`` lands at
``module_source/bof/<module>/<name>.o``.

Members are sorted, uid/gid are 0, mtime is 0, uname/gname are empty and
mode is 0o644 on every file, so the same ``.o`` bytes produce the same
archive bytes. The CI ``bof-build`` job's compiler version is the only
source of non-determinism; that's documented and accepted for now.

The archive is *not* verified against ``git archive``: ``.o`` is
gitignored on purpose. Refuses to write an empty archive.
"""

import argparse
import gzip
import hashlib
import io
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ci_common import TAG, CIError, pack_root, plugin_config, plugin_id, report  # noqa: E402

BOF_SUBDIR = "module_source/bof"


def built_objects(repo: Path) -> list[Path]:
    """Every ``.o`` under ``<repo>/pack/module_source/bof/``, sorted."""
    root = pack_root(repo) / BOF_SUBDIR
    if not root.is_dir():
        raise CIError(f"{root} not found; nothing to package")
    return sorted(p for p in root.rglob("*.o") if p.is_file())


def build(repo: Path, objects: list[Path], out: Path) -> bytes:
    pack = pack_root(repo)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in objects:
            if path.is_symlink():
                raise CIError(f"{path.relative_to(pack)} is a symlink")
            info = tarfile.TarInfo(path.relative_to(pack).as_posix())
            data = path.read_bytes()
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    repo = args.pack_dir.resolve()
    try:
        config = plugin_config(repo)
        version = str(config.get("version", ""))
        match = TAG.fullmatch(args.tag)
        if not match or match[1] != version:
            return report([f"tag {args.tag!r} does not equal v{version}"])
        objects = built_objects(repo)
        if not objects:
            return report([f"no .o files found under pack/{BOF_SUBDIR}/"])
        args.out.mkdir(parents=True, exist_ok=True)
        name = f"{plugin_id(config['name'])}-{version}-bofs.tar.gz"
        archive = build(repo, objects, args.out / name)
    except CIError as e:
        return report([str(e)])
    digest = hashlib.sha256(archive).hexdigest()
    (args.out / f"{name}.sha256").write_text(f"{digest}  {name}\n")
    print(f"{name} sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
