"""Runs inside the Simaptic environment under a scratch XDG tree: what
``./ps-empire setup`` does for the bundle (``sync_module_bundle``, then the
default install), reported as JSON to ``argv[1]``. ``--sync-only`` stops after
the sync (the tamper check)."""

import json
import sys


def main() -> None:
    from simaptic.server.core import module_bundle
    from simaptic.server.core.config import data_manager

    sync_only = "--sync-only" in sys.argv
    result = {"sync": module_bundle.sync_module_bundle()}
    result["attempts"] = [list(a) for a in module_bundle.bundle_attempts()]
    result["bundle_dir_exists"] = module_bundle.bundle_dir().exists()
    result["default"] = None
    result["module_ids"] = []
    if result["sync"] and not sync_only:
        result["default"] = data_manager.default_install_step()
        from simaptic.server.core.db import base, models

        with base.SessionLocal() as db:
            result["module_ids"] = sorted(
                m.id
                for m in db.query(models.Module).filter(
                    models.Module.plugin_id.isnot(None)
                )
            )
    with open(sys.argv[1], "w") as f:
        json.dump(result, f)


main()
