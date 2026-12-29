"""Bundle cut (spec R6): ``cut.py --simaptic-ce <checkout> --registry <registry.yaml>
--default-set <default-set.yaml> --out <dir> [--local-rehearsal]``.

Steps (local only: nothing is uploaded; ``bundle/publish.py`` publishes the output):

1. Select: for each pack in ``default-set.yaml``, the newest version in the
   major ``simaptic-default`` pins, never below its pin, dependency-aware.
2. Pin: the newest ``simaptic-default`` entry must pin exactly that selection.
   If not, print the ``simaptic-default`` release that is needed and stop (1 or
   more packs moved: release it, merge its registry PR, run again). If it does
   and ``--current-ref`` is that version, print "pins unchanged" and stop: the
   bundle core pins is already current. Both stop before anything is fetched.
3. Gate: ``test_pack_generation.py --runslow`` over all of them together
   (``--skip-gate``, tests only, needs ``--local-rehearsal``).
4. Trim: ``bundle-src/registry.yaml`` holds only ``simaptic-default@<v>`` and its
   pins, copied verbatim (export takes every version).
5. Export: ``marketplace export <dir> --registry simaptic --relative`` under
   a throwaway config.
6. Package: ``<out>/<ref>/`` holds ``simaptic-module-bundle-<ref>.tar.gz``
   (``registry.yaml`` at the root), ``registry.yaml.sha256``, ``SHA256SUMS`` and
   ``handoff.yaml`` (``rehearsal: true`` under ``--local-rehearsal``).
7. Verify: (a) the bundle installs through core's ``sync_module_bundle`` plus the
   default install from a mock HTTPS release API, a relocated ``directory:`` and
   a ``file://`` mirror, and a tampered ``registry.yaml`` is refused; the
   installed module ids equal the selected packs' ids. (b) each pack tarball's
   tree equals ``git archive <tag> pack/`` of its repository in ``--packs-dir``.
8. Print ``ref``, ``sha256`` and ``release_repo``.

Run it under the Simaptic checkout's uv environment
(``uv run --project <simaptic-ce>/server --no-sync python bundle/cut.py ...``):
core's code, ``requests`` and ``cryptography`` are
imported or launched from it. Asset downloads use
``SIMAPTIC_PLUGIN_MARKETPLACE__GITHUB__TOKEN`` and only reach
``https://api.github.com/repos/Simaptic-Labs/...``. Exit codes: 0 done or
"pins unchanged"; 1 a check failed; 2 an ``simaptic-default`` release is needed;
3 ``<out>/<ref>/`` already holds a file of this ref (a ref is never rebuilt).
"""

import argparse
import contextlib
import copy
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ci"))
sys.path.insert(0, str(HERE))

import package as package_job  # noqa: E402
import selection as selection_rule  # noqa: E402
from ci_common import (  # noqa: E402
    COMMIT,
    SHA256,
    VERSION,
    CIError,
    plugin_id,
    version_key,
)
from gh_api import GhApi  # noqa: E402
from release_origin import TOKEN_ENV as ORIGIN_TOKEN_ENV  # noqa: E402
from release_origin import (  # noqa: E402
    check_origin,
    load_exemptions,
    repo_from_tar_url,
    tag_commit,
)

REGISTRY_NAME = "simaptic"
DEFAULT_PACK = "simaptic-default"
RELEASE_REPO = "Simaptic-Labs/simaptic-module-bundle"
ASSET = "simaptic-module-bundle-{ref}.tar.gz"
EXACT_PIN = re.compile(r"==(\d+\.\d+\.\d+)")
_API_ASSET = re.compile(
    r"https://api\.github\.com/repos/Simaptic-Labs/[A-Za-z0-9._-]+/releases/assets/\d+"
)
_DIRECT_ASSET = re.compile(
    r"https://github\.com/Simaptic-Labs/[A-Za-z0-9._-]+/releases/download/v[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.tar\.gz"
)
TOKEN_ENV = "SIMAPTIC_PLUGIN_MARKETPLACE__GITHUB__TOKEN"  # noqa: S105 - the env var's name
# Credentials the packs' own code must not inherit.
GATE_STRIPPED = frozenset(
    {TOKEN_ENV, ORIGIN_TOKEN_ENV, "GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"}
)
# Core's Python project (a uv project) lives under server/; GENERATION_TEST is
# relative to it.
SERVER = "server"
GENERATION_TEST = "src/simaptic/test/test_pack_generation.py"


EXIT_FAILED, EXIT_RELEASE_NEEDED, EXIT_EXISTS = 1, 2, 3


class Stop(Exception):
    """The cut stops with this exit code and message."""

    def __init__(self, message: str, code: int = EXIT_FAILED):
        super().__init__(message)
        self.code = code


# --- registry reading, select, pin, trim (pure) -------------------------------


def load_yaml(path: Path):
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise Stop(f"{path}: cannot read as YAML: {e}") from e


def plugins_by_name(registry: dict) -> dict[str, dict]:
    return {
        p["name"]: p
        for p in registry.get("plugins") or []
        if isinstance(p, dict) and p.get("name")
    }


def versions_of(plugin: dict) -> dict[str, dict]:
    return {
        str(v["name"]): v
        for v in plugin.get("versions") or []
        if isinstance(v, dict) and VERSION.fullmatch(str(v.get("name")))
    }


def newest(plugin: dict) -> str:
    versions = versions_of(plugin)
    if not versions:
        raise Stop(f"{plugin.get('name')} has no X.Y.Z version in the registry")
    return max(versions, key=version_key)


def select_newest(
    registry: dict, default_set: dict, warn=lambda text: None
) -> dict[str, str]:
    """``{pack: version}`` for each pack in ``default-set.yaml``: the newest in
    the major ``simaptic-default`` pins, never below its pin, dependency-aware
    (``ci/selection.py``). ``warn`` gets each held pack's warning."""
    names = default_set.get("packs") if isinstance(default_set, dict) else None
    if not names:
        raise Stop("default-set.yaml lists no packs")
    plugins = plugins_by_name(registry)
    missing = [n for n in names if n not in plugins]
    if missing:
        raise Stop(f"packs not in the registry: {', '.join(missing)}")
    for name in names:
        newest(plugins[name])  # a pack with no X.Y.Z version stops here
    current = latest_default(registry)
    try:
        chosen = selection_rule.select(
            registry, default_set, current[1] if current else {}
        )
    except ValueError as e:
        raise Stop(f"selection: {e}") from e
    for text in chosen.held.values():
        warn(text)
    return chosen.pins


def pins_of(entry: dict) -> dict[str, str]:
    """``{pack: version}`` from a metapackage entry's exact pins."""
    pins = {}
    for dep in entry.get("dependencies") or []:
        match = EXACT_PIN.fullmatch(str(dep.get("version") or ""))
        if not match or dep.get("registry"):
            raise Stop(f"{DEFAULT_PACK} dependency {dep!r} is not an exact pin")
        pins[dep["name"]] = match.group(1)
    return pins


def latest_default(registry: dict) -> tuple[str, dict[str, str]] | None:
    plugin = plugins_by_name(registry).get(DEFAULT_PACK)
    if plugin is None or not versions_of(plugin):
        return None
    version = newest(plugin)
    return version, pins_of(versions_of(plugin)[version])


def next_release(registry: dict, selection: dict[str, str]) -> str:
    current = latest_default(registry)
    if current is None:
        return "1.0.0"
    return selection_rule.bump_version(current[0], current[1], selection)


def decide(registry: dict, selection: dict[str, str], current_ref: str | None):
    """``("cut", version)``, ``("unchanged", version)`` or
    ``("release", next version)``."""
    current = latest_default(registry)
    if current is None or current[1] != selection:
        return "release", next_release(registry, selection)
    if current_ref and current_ref == current[0]:
        return "unchanged", current[0]
    return "cut", current[0]


def trim(registry: dict, version: str, selection: dict[str, str]) -> dict:
    """The registry holding only ``simaptic-default@version`` and its pins, the
    entries copied verbatim."""
    plugins = plugins_by_name(registry)
    wanted = {DEFAULT_PACK: version, **selection}
    out = []
    for name, pinned in wanted.items():
        plugin = plugins.get(name)
        entry = versions_of(plugin).get(pinned) if plugin else None
        if entry is None:
            raise Stop(f"{name} {pinned} is not in the registry")
        out.append(
            {
                **{k: copy.deepcopy(v) for k, v in plugin.items() if k != "versions"},
                "versions": [copy.deepcopy(entry)],
            }
        )
    return {"schema_version": registry.get("schema_version", 2), "plugins": out}


def check_urls(trimmed: dict, *, local: bool) -> None:
    """Every kept entry is an API asset (or, rehearsing, an absolute file://)."""
    for plugin in trimmed["plugins"]:
        for v in plugin["versions"]:
            url = str(v.get("tar_url") or "")
            ok = (
                _API_ASSET.fullmatch(url)
                or _DIRECT_ASSET.fullmatch(url)
                or (local and url.startswith("file://"))
            )
            if not ok:
                raise Stop(
                    f"{plugin['name']} {v['name']}: tar_url {url!r} must be an "
                    "https://api.github.com/repos/Simaptic-Labs/<repo>/releases/"
                    "assets/<id> or https://github.com/Simaptic-Labs/<repo>/"
                    "releases/download/<tag>/<file>.tar.gz URL"
                    + (" (or file://)" if local else "")
                )
            if not SHA256.fullmatch(str(v.get("sha256") or "")):
                raise Stop(f"{plugin['name']} {v['name']}: no sha256")


# --- fetching the selected packs ---------------------------------------------


def fetch_bytes(url: str) -> bytes:
    if url.startswith("file://"):
        return Path(url.removeprefix("file://")).read_bytes()
    import requests  # noqa: PLC0415 - only the uv env has it

    if not (_API_ASSET.fullmatch(url) or _DIRECT_ASSET.fullmatch(url)):
        raise Stop(f"refusing to fetch {url!r}")
    headers = {"Accept": "application/octet-stream"}
    token = os.environ.get(TOKEN_ENV)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # requests drops Authorization when a redirect changes host.
    response = requests.get(url, headers=headers, timeout=60)
    if response.status_code != requests.codes.ok:
        raise Stop(f"{url}: HTTP {response.status_code} (is {TOKEN_ENV} set?)")
    return response.content


def fetch_packs(
    registry: dict, selection: dict[str, str], dest: Path
) -> dict[str, Path]:
    """Each selected pack's tarball fetched (sha256 checked against its entry)
    and extracted under ``dest``; ``{pack: extracted plugin root}``."""
    roots = {}
    plugins = plugins_by_name(registry)
    for name, version in selection.items():
        entry = versions_of(plugins[name])[version]
        data = fetch_bytes(entry["tar_url"])
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise Stop(
                f"{name} {entry['name']}: tarball differs from its entry's sha256"
            )
        root = dest / name
        root.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            tar.extractall(root, filter="data")
        roots[name] = root
    return roots


# --- gate, export -------------------------------------------------------------


def gate(simaptic_ce: Path, roots: dict[str, Path]) -> None:
    if not (simaptic_ce / SERVER / GENERATION_TEST).is_file():
        raise Stop(
            f"{simaptic_ce / SERVER / GENERATION_TEST} not found: "
            "is --simaptic-ce a simaptic-ce checkout?"
        )
    command = [
        "uv", "run", "--project", str(simaptic_ce / SERVER), "--no-sync",
        "pytest", GENERATION_TEST, "--runslow", "-p", "no:cacheprovider",
    ]  # fmt: skip
    for root in roots.values():
        # "--pack=PATH": see ci/generate.py (a separate value is read as a path).
        command.append(f"--pack={root}")
    # The packs' own code runs here: it never sees the marketplace token.
    env = {k: v for k, v in os.environ.items() if k not in GATE_STRIPPED}
    env["DATABASE_USE"] = "sqlite"
    if subprocess.run(command, cwd=simaptic_ce / SERVER, env=env, check=False).returncode:
        raise Stop("gate: pack generation failed over the selected set")


def throwaway_env(tmp: Path, registry_file: Path | None = None) -> dict[str, str]:
    """XDG dirs under ``tmp``; with ``registry_file``, a config naming it as the
    trusted ``simaptic`` location registry."""
    config = tmp / "config" / "simaptic"
    config.mkdir(parents=True)
    if registry_file is not None:
        (config / "config.user.yaml").write_text(
            yaml.safe_dump(
                {
                    "plugin_marketplace": {
                        "enabled": True,
                        "registries": [
                            {
                                "name": REGISTRY_NAME,
                                "location": str(registry_file),
                                "trusted": True,
                            }
                        ],
                    }
                }
            )
        )
    return {
        **{k: v for k, v in os.environ.items() if k != ORIGIN_TOKEN_ENV},
        "XDG_CONFIG_HOME": str(tmp / "config"),
        "XDG_DATA_HOME": str(tmp / "data"),
        "XDG_CACHE_HOME": str(tmp / "cache"),
    }


def export(simaptic_ce: Path, registry_file: Path, out: Path, tmp: Path) -> None:
    env = throwaway_env(tmp / "export-xdg", registry_file)
    command = [
        sys.executable, "-m", "simaptic", "marketplace", "export", str(out),
        "--registry", REGISTRY_NAME, "--relative",
    ]  # fmt: skip
    run = subprocess.run(
        command, cwd=simaptic_ce, env=env, capture_output=True, text=True, check=False
    )
    if run.returncode:
        raise Stop(f"marketplace export failed:\n{run.stdout}{run.stderr}")


# --- package ------------------------------------------------------------------


def write_bundle(exported: Path, dest: Path, ref: str) -> tuple[Path, str]:
    """``dest/simaptic-module-bundle-<ref>.tar.gz`` from the export directory:
    ``registry.yaml`` at the root and ``plugins/``; the export's marker is left
    out. Sorted members, fixed owner and mtime, so the same export gives the
    same bytes. Returns the tarball and the sha256 of ``registry.yaml``."""
    files = [exported / "registry.yaml"] + sorted(
        p for p in (exported / "plugins").rglob("*") if p.is_file()
    )
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in files:
            info = tarfile.TarInfo(path.relative_to(exported).as_posix())
            data = path.read_bytes()
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    tarball = dest / ASSET.format(ref=ref)
    tarball.write_bytes(buffer.getvalue())
    return tarball, hashlib.sha256(
        (exported / "registry.yaml").read_bytes()
    ).hexdigest()


def bundle_files(ref: str) -> list[str]:
    return [
        ASSET.format(ref=ref), "registry.yaml.sha256", "SHA256SUMS", "handoff.yaml",
    ]  # fmt: skip


def write_sums(
    dest: Path, tarball: Path, sha256: str, ref: str, *, rehearsal: bool = False
) -> None:
    """The hand-off files, beside the tarball in ``dest`` (the ref's own
    directory)."""
    (dest / "registry.yaml.sha256").write_text(f"{sha256}  registry.yaml\n")
    tar_digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    (dest / "SHA256SUMS").write_text(
        f"{tar_digest}  {tarball.name}\n{sha256}  registry.yaml\n"
    )
    handoff = {"ref": ref, "release_repo": RELEASE_REPO, "sha256": sha256}
    if rehearsal:
        handoff["rehearsal"] = True
    (dest / "handoff.yaml").write_text(yaml.safe_dump(handoff, sort_keys=False))


# --- verify -------------------------------------------------------------------


def pack_tarballs(bundle_tree: Path) -> dict[str, tuple[str, Path]]:
    """``{pack: (version, tarball)}`` from an extracted bundle's registry."""
    registry = load_yaml(bundle_tree / "registry.yaml")
    found = {}
    for plugin in registry["plugins"]:
        entry = plugin["versions"][0]
        found[plugin["name"]] = (
            str(entry["name"]),
            bundle_tree / urllib.parse.unquote(entry["tar_url"]),
        )
    return found


def expected_module_ids(tarball: Path) -> set[str]:
    """The module ids a pack tarball provides (core's rule: the YAMLs under its
    ``modules_dir``, minus ``*template.yaml``, slugified)."""
    with tarfile.open(tarball) as tar:
        manifest = tar.extractfile("plugin.yaml")
        config = yaml.safe_load(manifest.read())
        root = Path(str(config.get("modules_dir") or ""))
        ids = set()
        for member in tar.getmembers():
            path = Path(member.name)
            if (
                config.get("modules_dir")
                and member.isfile()
                and path.suffix in (".yaml", ".yml")
                and path.is_relative_to(root)
                and not path.name.endswith("template.yaml")
            ):
                ids.add(plugin_id(path.relative_to(root).with_suffix("").as_posix()))
        return ids


def verify_trees(
    bundle_tree: Path, selection: dict[str, str], packs_dir: Path
) -> list[str]:
    """(b) Each selected pack's tarball in the bundle holds exactly the files of
    ``git archive v<version> pack/`` in its repository (``package.py``'s check)."""
    problems = []
    tarballs = pack_tarballs(bundle_tree)
    for name, version in selection.items():
        repo = packs_dir / f"simaptic-pack-{name}"
        if name not in tarballs or tarballs[name][0] != version:
            problems.append(f"{name} {version} is not in the bundle")
            continue
        if not repo.is_dir():
            problems.append(f"{name}: no repository at {repo}")
            continue
        archive = tarballs[name][1].read_bytes()
        # Packs carry CI-built files (BOF .o, C# prebuilt) that are NOT in git
        # archive by design; derive the allowed extras from the module YAMLs'
        # bof.x86 / bof.x64 / csharp.Prebuilt paths (declared_built_paths
        # returns ∅ for packs that declare none).
        # The registry entry's sha256 pins the whole tarball; this check
        # catches a tarball that smuggled extras beyond what the YAMLs
        # declare, or a tarball whose git-tracked part drifted from the tag.
        built_names = package_job.declared_built_paths(archive)
        problems += [
            f"{name}: {p}"
            for p in package_job.check_against_git(
                repo, f"v{version}", archive, built_names=built_names
            )
        ]
    return problems


def verify(
    bundle_tree: Path, tarball: Path, ref: str, sha256: str,
    selection: dict[str, str], packs_dir: Path, tmp: Path, simaptic_ce: Path,
) -> None:  # fmt: skip
    import verify_install  # noqa: PLC0415

    problems = verify_trees(bundle_tree, selection, packs_dir)
    expected = set()
    for _version, archive in pack_tarballs(bundle_tree).values():
        expected |= expected_module_ids(archive)
    problems += verify_install.verify_sources(
        simaptic_ce=simaptic_ce, tarball=tarball, ref=ref, sha256=sha256,
        expected_ids=expected, tmp=tmp,
        pack_tarballs=[path for _v, path in pack_tarballs(bundle_tree).values()],
    )  # fmt: skip
    if problems:
        raise Stop("verify:\n  " + "\n  ".join(problems))


# --- main ---------------------------------------------------------------------


def extract(tarball: Path, dest: Path) -> Path:
    dest.mkdir(parents=True)
    with tarfile.open(tarball) as tar:
        tar.extractall(dest, filter="data")
    return dest


WORK_MARKER = ".bundle-cut-work"


def check_work_dir(work: Path, out: Path) -> None:
    """``--work`` is emptied before use, so refuse anything but a new or empty
    directory, or one this tool made before (it holds its marker file), and
    never ``--out``, a parent of it, or the home directory."""
    home = Path.home().resolve()
    if work == out or work in out.parents or work == home or work in home.parents:
        raise Stop(f"--work {work} is --out, contains it or is the home directory")
    if out in work.parents:
        raise Stop(f"--work {work} is inside --out")
    if work.exists() and (
        not work.is_dir()
        or (any(work.iterdir()) and not (work / WORK_MARKER).is_file())
    ):
        raise Stop(
            f"--work {work} exists and was not made by this tool; not emptying it"
        )


@contextlib.contextmanager
def scratch_dir(keep: Path | None, out: Path):
    """A scratch tree: ``keep`` (checked, emptied, marked and left in place for
    inspection) or a temp directory removed on exit."""
    if keep is None:
        with tempfile.TemporaryDirectory(prefix="bundle-cut-") as scratch:
            yield Path(scratch)
        return
    check_work_dir(keep, out)
    shutil.rmtree(keep, ignore_errors=True)
    keep.mkdir(parents=True)
    (keep / WORK_MARKER).write_text("")
    yield keep


def _repo_of(plugins: dict, name: str, version: str) -> str:
    return repo_from_tar_url(str(versions_of(plugins[name])[version].get("tar_url")))


def resolve_pins(
    registry: dict, selection: dict[str, str], api
) -> list[tuple[str, str, str, str]]:
    """``(pack, version, repo, sha)`` per selected pack: the release tag
    ``v<version>`` of the repo its ``tar_url`` names, resolved to a commit once.
    The clone fetches exactly that commit and the origin check verifies it."""
    plugins, out = plugins_by_name(registry), []
    for name, version in selection.items():
        repo = _repo_of(plugins, name, version)
        sha = tag_commit(api, repo, f"v{version}")
        if not COMMIT.fullmatch(str(sha)):
            raise ValueError(f"{name} {version}: tag resolved to {sha!r}")
        out.append((name, version, repo, sha))
    return out


def read_pins(path: Path) -> dict[str, tuple[str, str, str]]:
    """``--pins-file``: ``<pack> <version> <repo> <sha>`` lines -> pack -> rest."""
    pins = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise Stop(f"{path}: {e}") from e
    for line in filter(str.strip, lines):
        fields = line.split()
        if len(fields) != 4 or not COMMIT.fullmatch(fields[3]) or fields[0] in pins:
            raise Stop(f"{path}: bad pin line {line!r}")
        pins[fields[0]] = (fields[1], fields[2], fields[3])
    return pins


def local_tag_commit(repo: Path, version: str) -> str:
    """The commit ``v<version>`` names in the local clone ("" when absent)."""
    done = subprocess.run(  # noqa: S603 - fixed git argv
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
         f"refs/tags/v{version}^{{commit}}"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    return done.stdout.strip() if done.returncode == 0 else ""


def check_origins(
    registry: dict,
    selection: dict[str, str],
    exempt: Path,
    packs_dir: Path,
    pins_file: Path | None = None,
) -> None:
    """Every selected pack version must have a verified release origin, at the
    commit its clone in ``packs_dir`` holds.

    The commit comes from ``pins_file`` (what the clone step fetched) or, without
    one, from resolving each tag once. Either way the clone's ``v<version>`` must
    name that commit, and ``check_origin`` verifies exactly it, so a moved tag or
    a same-named branch cannot swap the code that was checked."""
    token = os.environ.get(ORIGIN_TOKEN_ENV)
    if not token:
        raise Stop(f"--check-origin needs {ORIGIN_TOKEN_ENV} in the environment")
    try:
        exemptions = load_exemptions(exempt)
    except ValueError as e:
        raise Stop(str(e)) from e
    api, plugins, problems = GhApi(token), plugins_by_name(registry), []
    if pins_file is None:
        try:
            resolved = resolve_pins(registry, selection, api)
        except ValueError as e:
            raise Stop(f"release-origin check failed: {e}") from e
        pins = {n: (v, repo, sha) for n, v, repo, sha in resolved}
    else:
        pins = read_pins(pins_file)
    if {n: p[0] for n, p in pins.items()} != selection:
        raise Stop(f"pins {sorted(pins.items())} do not match the selection")
    for name, version in selection.items():
        _, repo, sha = pins[name]
        try:
            expected = _repo_of(plugins, name, version)
        except ValueError as e:
            problems.append(f"{name} {version}: {e}")
            continue
        if repo != expected:
            problems.append(f"{name} {version}: pinned repo {repo}, tar_url {expected}")
            continue
        cloned = local_tag_commit(packs_dir / f"simaptic-pack-{name}", version)
        if cloned != sha:
            problems.append(
                f"{name} {version}: the clone's v{version} is {cloned or 'missing'}, "
                f"not the pinned {sha}"
            )
            continue
        problems += check_origin(api, repo, name, version, exemptions, commit=sha)
    if problems:
        raise Stop(
            "release-origin check failed:\n  " + "\n  ".join(problems), EXIT_FAILED
        )
    print(f"origin: {len(selection)} packs verified")


def cut(args) -> int:
    registry = load_yaml(args.registry)
    selection = select_newest(
        registry,
        load_yaml(args.default_set),
        lambda text: print(f"::warning::{text}", file=sys.stderr),
    )
    print(f"select: {len(selection)} packs")
    action, ref = decide(registry, selection, args.current_ref)
    if action == "release":
        pins = ", ".join(f"{n}=={v}" for n, v in selection.items())
        raise Stop(
            f"the newest {DEFAULT_PACK} does not pin the selection: release "
            f"{DEFAULT_PACK} {ref} with {pins}, merge its registry PR, then "
            "run the cut again",
            EXIT_RELEASE_NEEDED,
        )
    if action == "unchanged":
        print(f"pins unchanged: {DEFAULT_PACK} {ref} is the pinned bundle")
        return 0
    # Every file of a ref lives in <out>/<ref>/, so another ref's pin is never
    # touched; a ref with any file already there is never rebuilt.
    dest = args.out / ref
    present = [n for n in bundle_files(ref) if (dest / n).exists()]
    if present or (dest.exists() and not dest.is_dir()):
        raise Stop(
            f"{dest} already holds {', '.join(present) or 'a file'}; "
            "a ref is never rebuilt",
            EXIT_EXISTS,
        )
    trimmed = trim(registry, ref, selection)
    if args.check_origin:
        check_origins(registry, selection, args.exempt, args.packs_dir, args.pins_file)
    check_urls(trimmed, local=args.local_rehearsal)
    with scratch_dir(args.work, args.out) as tmp:
        if args.skip_gate:
            print("gate: skipped (--skip-gate)")
        else:
            roots = fetch_packs(registry, selection, tmp / "packs")
            print("gate: test_pack_generation.py over the selection")
            gate(args.simaptic_ce, roots)
        src = tmp / "bundle-src"
        src.mkdir()
        registry_file = src / "registry.yaml"
        registry_file.write_text(yaml.safe_dump(trimmed, sort_keys=False))
        exported = tmp / "out"
        export(args.simaptic_ce, registry_file, exported, tmp)
        tarball, sha256 = write_bundle(exported, tmp, ref)
        tree = extract(tarball, tmp / "bundle-tree")
        verify(tree, tarball, ref, sha256, selection, args.packs_dir, tmp, args.simaptic_ce)
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tarball, dest / tarball.name)
        write_sums(
            dest, dest / tarball.name, sha256, ref, rehearsal=args.local_rehearsal
        )
    print(f"ref: {ref}\nsha256: {sha256}\nrelease_repo: {RELEASE_REPO}")
    print(f"written to {dest} (not uploaded)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--simaptic-ce", required=True, type=Path)
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument("--default-set", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--local-rehearsal", action="store_true")
    parser.add_argument(
        "--current-ref", help="the simaptic-default version core pins now"
    )
    parser.add_argument(
        "--packs-dir", type=Path, default=HERE.parent.parent / "packs",
        help="holds simaptic-pack-<name> repositories with v<version> tags",
    )  # fmt: skip
    parser.add_argument("--work", type=Path, help="keep the scratch tree here")
    parser.add_argument(
        "--check-origin", action="store_true",
        help=f"verify each selected pack's release origin (needs {ORIGIN_TOKEN_ENV})",
    )  # fmt: skip
    parser.add_argument(
        "--exempt", type=Path, default=HERE.parent / "release-origin-exempt.yaml"
    )
    parser.add_argument(
        "--pins-file", type=Path,
        help="'<pack> <version> <repo> <sha>' lines the clone step fetched; "
        "--check-origin verifies these commits",
    )  # fmt: skip
    parser.add_argument("--skip-gate", action="store_true", help="tests only")
    args = parser.parse_args(argv)
    args.simaptic_ce, args.out = args.simaptic_ce.resolve(), args.out.resolve()
    if args.work:
        args.work = args.work.resolve()
    if args.skip_gate and not args.local_rehearsal:
        parser.error("--skip-gate is only allowed with --local-rehearsal")
    try:
        return cut(args)
    except (Stop, CIError) as e:
        print(f"error: {e}", file=sys.stderr)
        return e.code if isinstance(e, Stop) else EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
