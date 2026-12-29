"""Registry repo CI (spec R5): ``check.py --base <registry.yaml> --head
<registry.yaml> --simaptic-ce <checkout> [--local-rehearsal]``.

``--base`` is the registry as it is on ``1.x`` (a missing file is an empty
registry); ``--head`` is the proposed one. Run it under the Simaptic checkout's
uv environment so core's own schema code is importable:

    uv run --project <simaptic-ce>/server --no-sync python registry-ci/check.py --base ... --head ... --simaptic-ce <simaptic-ce>

Checks, all run so every problem is listed:

1. Schema: core's ``_validate_registry_document`` accepts the document and
   ``filter_v2_registry`` drops nothing (its error log is captured).
2. Form: every entry's ``tar_url`` is an API asset
   (``https://api.github.com/repos/Simaptic-Labs/.../releases/assets/<id>``) or a
   direct download
   (``https://github.com/Simaptic-Labs/.../releases/download/<tag>/<file>.tar.gz``),
   with no ``git_url`` and no ``subdirectory``. A pack carries
   ``plugin_api: 1`` and non-empty ``contents`` that is a subset of ``main``,
   ``modules``, ``parsers`` (and may list ``dependencies`` with no
   ``registry``; a ``modules`` id list needs ``modules`` in ``contents``); a
   metapackage (``dependencies`` and no ``contents``) lists only exact pins
   with no ``registry``. A plugin's optional ``kind`` must be one of ``KINDS``
   and its ``language`` a non-empty string.
3. Immutability: no base plugin or version is removed or changed, and no plugin
   or version name repeats. The one exception: a version with no ``modules`` may
   gain it (a backfill), with every other key equal. Plugin-level keys are never
   compared (the index is built from version entries only), so adding, changing,
   or removing ``kind``, ``language`` or ``description`` on an existing plugin
   passes.
4. Export dry run: ``marketplace export --plugin <changed> --relative`` against
   a throwaway ``location:`` config named ``simaptic`` must succeed with
   nothing failed or pruned. Assets download with the token the environment
   carries (``SIMAPTIC_PLUGIN_MARKETPLACE__GITHUB__TOKEN``). It runs only when
   checks 1-3 pass. Each version that is new or changed (a backfill) and
   lists ``modules`` must list exactly what the export computed from its
   archive; an unchanged published version is not re-checked.

``--local-rehearsal`` lets check 2 accept ``file://`` tar_urls (and check 1
core's ``allow_local``), for a registry kept on one machine before real assets
exist. It is never set by the workflow.
"""

import argparse
import logging
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

_API_ASSET = re.compile(
    r"https://api\.github\.com/repos/Simaptic-Labs/[A-Za-z0-9._-]+/releases/assets/\d+"
)
_DIRECT_ASSET = re.compile(
    r"https://github\.com/Simaptic-Labs/[A-Za-z0-9._-]+/releases/download/v[A-Za-z0-9._-]+/[A-Za-z0-9._-]+\.tar\.gz"
)
EXACT_PIN = re.compile(r"==\d+\.\d+\.\d+")
KINDS = ("pack", "plugin", "agent", "bundle")
CONTENT_KINDS = {"main", "modules", "parsers"}
REGISTRY_NAME = "simaptic"
SCHEMA_LOGGER = "simaptic.server.core.plugin_registry_schema"


class CheckError(Exception):
    """A problem that stops the check from continuing."""


def load_registry(path: Path, *, allow_missing: bool = False) -> dict:
    path = Path(path)
    if allow_missing and not path.exists():
        return {"schema_version": 2, "plugins": []}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise CheckError(f"{path}: cannot read as YAML: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), list):
        raise CheckError(f"{path}: not a registry document (no plugins list)")
    return data


def _entries(registry: dict):
    for plugin in registry.get("plugins") or []:
        if not isinstance(plugin, dict):
            continue
        for version in plugin.get("versions") or []:
            yield plugin.get("name"), version


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def import_core(simaptic_ce: Path):
    """Core's schema module from the checkout (no database or config import)."""
    sys.path.insert(0, str(Path(simaptic_ce).resolve() / "server/src"))  # server/ layout: the package is server/src/simaptic
    from simaptic.server.core import plugin_registry_schema  # noqa: PLC0415

    return plugin_registry_schema


def check_schema(head: dict, schema, *, local: bool) -> list[str]:
    """(1) The document validates and ``filter_v2_registry`` drops nothing."""
    from pydantic import ValidationError  # noqa: PLC0415

    try:
        schema._validate_registry_document(head)
    except ValidationError as e:
        return [f"schema: the document is malformed: {e}"]
    if schema._schema_number(head.get("schema_version")) != schema.SCHEMA_V2:
        return ["schema: schema_version must be 2"]
    capture, logger = _Capture(), logging.getLogger(SCHEMA_LOGGER)
    logger.addHandler(capture)
    try:
        kept = schema.filter_v2_registry("head", head, allow_local=local)
    finally:
        logger.removeHandler(capture)
    problems = [f"schema: {m}" for m in capture.messages]
    dropped = sum(1 for _ in _entries(head)) - sum(1 for _ in _entries(kept))
    if dropped and not problems:
        problems.append(f"schema: filter_v2_registry dropped {dropped} entries")
    return problems


def check_form(head: dict, *, local: bool) -> list[str]:
    """(2) Every entry is an API asset ``tar_url`` of the right shape."""
    problems = []
    for p in head.get("plugins") or []:
        if not isinstance(p, dict):
            continue
        if "kind" in p and p["kind"] not in KINDS:
            problems.append(
                f"form: {p.get('name')} kind must be one of {', '.join(KINDS)}, "
                f"not {p['kind']!r}"
            )
        if "language" in p:
            lang = p["language"]
            if not (isinstance(lang, str) and lang and lang == lang.strip()):
                problems.append(
                    f"form: {p.get('name')} language must be a non-empty string "
                    f"with no surrounding whitespace, not {lang!r}"
                )
    for plugin, v in _entries(head):
        label = f"form: {plugin} {v.get('name') if isinstance(v, dict) else v!r}"
        if not isinstance(v, dict):
            problems.append(f"{label} is not a mapping")
            continue
        url = v.get("tar_url")
        if v.get("git_url"):
            problems.append(f"{label} uses git_url; Simaptic-Labs entries use tar_url")
        if not isinstance(url, str):
            problems.append(f"{label} has no tar_url")
        elif not (
            _API_ASSET.fullmatch(url)
            or _DIRECT_ASSET.fullmatch(url)
            or (local and url.startswith("file://"))
        ):
            problems.append(
                f"{label} tar_url must be https://api.github.com/repos/"
                f"Simaptic-Labs/<repo>/releases/assets/<id> or https://github.com/"
                f"Simaptic-Labs/<repo>/releases/download/<tag>/<file>.tar.gz, "
                f"not {url!r}"
            )
        if v.get("subdirectory"):
            problems.append(
                f"{label} has a subdirectory; the archive root is the plugin"
            )
        if v.get("plugin_api") != 1:
            problems.append(f"{label} needs plugin_api: 1")
        contents = v.get("contents")
        is_content_pack = (
            isinstance(contents, list)
            and bool(contents)
            and len(set(map(str, contents))) == len(contents)
            and all(isinstance(c, str) and c in CONTENT_KINDS for c in contents)
        )
        if contents and not is_content_pack:
            problems.append(
                f"{label} contents must be a subset of main, modules, parsers"
            )
            continue
        if "modules" in v:
            modules = v["modules"]
            if not isinstance(modules, list) or not all(
                isinstance(m, str) and m for m in modules
            ):
                problems.append(f"{label} modules must be a list of non-empty strings")
            elif not contents:
                problems.append(f"{label} is a metapackage: modules must be absent")
            elif "modules" not in contents:
                problems.append(f"{label} lists modules but contents has no modules")
        deps = v.get("dependencies") or []
        if deps and not is_content_pack:
            # Past the `continue` above, falsy `is_content_pack` means `contents`
            # is empty here, so a metapackage with non-empty `contents` is
            # already impossible: just check the pins.
            for dep in deps:
                if not isinstance(dep, dict) or not EXACT_PIN.fullmatch(
                    str(dep.get("version") or "")
                ):
                    problems.append(f"{label} dependency {dep!r} is not an exact pin")
                elif dep.get("registry"):
                    problems.append(f"{label} dependency {dep['name']} sets registry")
        elif deps:
            # A content pack may depend on other plugins (any version range) but
            # only within this registry.
            for dep in deps:
                if not isinstance(dep, dict) or not dep.get("name"):
                    problems.append(f"{label} dependency {dep!r} has no name")
                elif dep.get("registry"):
                    problems.append(f"{label} dependency {dep['name']} sets registry")
        elif not is_content_pack:
            problems.append(
                f"{label} needs contents (a subset of main, modules, parsers)"
            )
    return problems


def _index(registry: dict) -> dict[str, dict[str, dict]]:
    return {
        p.get("name"): {
            str(v.get("name")): v
            for v in p.get("versions") or []
            if isinstance(v, dict)
        }
        for p in registry.get("plugins") or []
        if isinstance(p, dict)
    }


def _is_modules_backfill(entry: dict, now: dict) -> bool:
    """The one allowed change to a published version: it had no ``modules`` and
    gains one, every other key equal."""
    return (
        "modules" not in entry
        and isinstance(now.get("modules"), list)
        and {k: v for k, v in now.items() if k != "modules"} == entry
    )


def check_immutable(base: dict, head: dict) -> list[str]:
    """(3) Published versions never change or disappear; names never repeat."""
    problems = []
    seen = set()
    for plugin in head.get("plugins") or []:
        if not isinstance(plugin, dict):
            continue
        name = plugin.get("name")
        if name in seen:
            problems.append(f"immutability: plugin {name} appears twice")
        seen.add(name)
        names = [
            str(v.get("name"))
            for v in plugin.get("versions") or []
            if isinstance(v, dict)
        ]
        for dup in sorted({n for n in names if names.count(n) > 1}):
            problems.append(f"immutability: {name} {dup} appears twice")
    base_index, head_index = _index(base), _index(head)
    for name, versions in base_index.items():
        if name not in head_index:
            problems.append(f"immutability: plugin {name} was removed")
            continue
        for version, entry in versions.items():
            now = head_index[name].get(version)
            if now is None:
                problems.append(f"immutability: {name} {version} was removed")
            elif now != entry and not _is_modules_backfill(entry, now):
                problems.append(f"immutability: {name} {version} was changed")
    return problems


def changed_plugins(base: dict, head: dict) -> list[str]:
    base_index, head_index = _index(base), _index(head)
    return [n for n in head_index if head_index[n] != base_index.get(n)]


def changed_versions(
    base: dict, head: dict, plugins: list[str]
) -> dict[str, dict[str, dict]]:
    """The head versions of ``plugins`` that are new or differ from base (every
    version of a new plugin). Both registries are ``_index`` form. A published
    version can't be edited, so re-checking an unchanged one could only block
    later releases."""
    return {
        name: {
            version: entry
            for version, entry in head.get(name, {}).items()
            if base.get(name, {}).get(version) != entry
        }
        for name in plugins
    }


def check_modules(head: dict, exported: dict) -> list[str]:
    """(4b) A version's ``modules`` equals what the export computed from its
    archive. Both arguments are ``{plugin: {version: entry}}`` (see ``_index``);
    an exported entry without ``modules`` ships none. A version missing from
    the export is skipped: ``export_dry_run`` already reports it."""
    problems = []
    for name, versions in head.items():
        for version, v in versions.items():
            out = exported.get(name, {}).get(version)
            if "modules" not in v or out is None:
                continue
            listed = sorted(v["modules"])
            shipped = sorted(out.get("modules") or [])
            if listed != shipped:
                problems.append(
                    f"modules: {name} {version} lists {listed}, "
                    f"the archive ships {shipped}"
                )
    return problems


def export_dry_run(
    head_path: Path, plugins: list[str], simaptic_ce: Path, base: dict
) -> list[str]:
    """(4) ``marketplace export --plugin <changed> --relative`` into a tmp dir.
    ``base`` (the base registry document) limits the ``modules`` check to the
    versions that changed."""
    if not plugins:
        return []
    simaptic_ce = Path(simaptic_ce).resolve()
    with tempfile.TemporaryDirectory(prefix="registry-ci-") as tmp:
        tmp = Path(tmp)
        config = tmp / "config" / "simaptic"
        config.mkdir(parents=True)
        # Overlays the seeded config.yaml; the export reads its registries here.
        (config / "config.user.yaml").write_text(
            yaml.safe_dump(
                {
                    "plugin_marketplace": {
                        "enabled": True,
                        "registries": [
                            {
                                "name": REGISTRY_NAME,
                                "location": str(Path(head_path).resolve()),
                                "trusted": True,
                            }
                        ],
                    }
                }
            )
        )
        env = {
            **os.environ,
            "XDG_CONFIG_HOME": str(tmp / "config"),
            "XDG_DATA_HOME": str(tmp / "data"),
            "XDG_CACHE_HOME": str(tmp / "cache"),
        }
        cmd = [
            sys.executable, "-m", "simaptic", "marketplace", "export", str(tmp / "out"),
        ]  # fmt: skip
        for plugin in plugins:
            cmd += ["--plugin", plugin]
        cmd.append("--relative")
        run = subprocess.run(
            cmd, cwd=simaptic_ce, env=env, capture_output=True, text=True, check=False
        )
        output = (run.stdout + run.stderr).strip()
        if run.returncode != 0:
            return [f"export: marketplace export failed:\n{output}"]
        exported = _index(yaml.safe_load((tmp / "out/registry.yaml").read_text()))
    head = _index(yaml.safe_load(Path(head_path).read_text()))
    problems = [
        f"export: {name} {version} was not exported"
        for name in plugins
        for version in head.get(name, {})
        if version not in exported.get(name, {})
    ]
    changed = changed_versions(_index(base), head, plugins)
    return problems + check_modules(changed, exported)


def run_checks(base_path, head_path, simaptic_ce, *, local=False) -> list[str]:
    base = load_registry(base_path, allow_missing=True)
    head = load_registry(head_path)
    schema = import_core(simaptic_ce)
    problems = check_schema(head, schema, local=local)
    problems += check_form(head, local=local)
    problems += check_immutable(base, head)
    if problems:
        # Downloading assets for a registry that is already refused only adds noise.
        return problems
    return export_dry_run(Path(head_path), changed_plugins(base, head), simaptic_ce, base)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--head", required=True, type=Path)
    parser.add_argument("--simaptic-ce", required=True, type=Path)
    parser.add_argument("--local-rehearsal", action="store_true")
    args = parser.parse_args(argv)
    try:
        problems = run_checks(
            args.base, args.head, args.simaptic_ce, local=args.local_rehearsal
        )
    except CheckError as e:
        problems = [str(e)]
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if not problems:
        print("registry checks passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
