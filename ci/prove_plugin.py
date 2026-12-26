"""prove-plugin job: ``prove_plugin.py <extracted root> --simaptic-ce <checkout>``.

Run under the Simaptic checkout's uv environment, on the directory a plugin
pack's tarball extracts to (the plugin root: ``plugin.yaml`` at its top; a
repo-style ``pack/plugin.yaml`` is accepted too). Before the release uploads
the tarball this proves it loads as shipped (an import check, not a run of its
runtime behavior):

- ``./simaptic plugin validate`` passes on the extracted tree, and
- every ``.py`` file under it compiles (siblings may be imported lazily), and
- its ``main`` imports the way Simaptic's plugin service loads it
  (``plugin_imports.register`` + ``load_main``, so ``from . import x`` and
  ``from <package>.x import y`` resolve) and defines ``Plugin``.

``Plugin`` is not instantiated: ``on_load`` needs a live main_menu. A sibling
imported only inside ``on_load`` is compiled but not imported here, so its
runtime behavior is the pack's own ``ci.yml``'s job, not this gate's.
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import validate  # noqa: E402
from ci_common import load_yaml, plugin_id, report  # noqa: E402


def _plugin_dir(root: Path) -> Path:
    if (root / "plugin.yaml").is_file():
        return root
    if (root / "pack" / "plugin.yaml").is_file():
        return root / "pack"
    raise FileNotFoundError(f"{root}/plugin.yaml not found")


def _compile_problems(plugin_dir: Path) -> list[str]:
    """Syntax-check every .py: a plugin may import siblings lazily in on_load."""
    problems = []
    for path in sorted(plugin_dir.rglob("*.py")):
        try:
            compile(path.read_bytes(), str(path), "exec")
        except (SyntaxError, ValueError) as e:
            rel = path.relative_to(plugin_dir)
            problems.append(f"{rel} does not compile: {type(e).__name__}: {e}")
        except (OSError, RecursionError, MemoryError) as e:
            rel = path.relative_to(plugin_dir)
            problems.append(f"{rel} could not be checked: {type(e).__name__}: {e}")
    return problems


def _import_main(simaptic_ce: Path, plugin_dir: Path, config: dict) -> list[str]:
    main = config.get("main")
    if not main:
        return ["plugin.yaml sets no main"]
    # server/ layout: the package is server/src/simaptic.
    sys.path.insert(0, str(simaptic_ce / "server/src"))
    # Importing Simaptic core opens its database at import time, and the default
    # is MySQL, which a CI runner has none of. generate.py forces sqlite the
    # same way for module packs.
    os.environ["DATABASE_USE"] = "sqlite"
    try:
        from simaptic.server.core import plugin_imports
    except Exception as e:  # noqa: BLE001
        return [f"cannot import Simaptic's plugin loader from {simaptic_ce}: {e!r}"]
    try:
        pid = plugin_id(config["name"])
    except Exception as e:  # noqa: BLE001
        return [
            f"cannot derive the plugin id from plugin.yaml name: {type(e).__name__}: {e}"
        ]
    plugin_imports.register(pid, plugin_dir)
    try:
        module = plugin_imports.load_main(pid, main, plugin_dir / main)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        return [f"importing {main} failed: {type(e).__name__}: {e}"]
    if not isinstance(getattr(module, "Plugin", None), type):
        return [f"{main} defines no Plugin class"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", type=Path, help="the extracted tarball root")
    parser.add_argument("--simaptic-ce", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        plugin_dir = _plugin_dir(args.root.resolve())
    except FileNotFoundError as e:
        return report([str(e)])
    simaptic_ce = args.simaptic_ce.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        # plugin_validate takes a repo whose plugin lives in pack/.
        (Path(tmp) / "pack").symlink_to(plugin_dir)
        problems = validate.plugin_validate(Path(tmp), simaptic_ce)
    if problems:
        return report(problems)
    try:
        config = load_yaml(plugin_dir / "plugin.yaml")
        problems = _compile_problems(plugin_dir)
    except Exception as e:  # noqa: BLE001
        return report([f"unexpected error reading the plugin: {type(e).__name__}: {e}"])
    if problems:
        return report(problems)
    return report(_import_main(simaptic_ce, plugin_dir, config))


if __name__ == "__main__":
    sys.exit(main())
