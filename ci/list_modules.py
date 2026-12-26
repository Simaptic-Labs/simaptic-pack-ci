"""Print the module ids of one pack archive as a JSON list (one line).

    uv run --project simaptic-ce/server --no-sync python ci/list_modules.py dist/<archive>.tar.gz

Imports Simaptic, so it runs in Simaptic's environment. The package job captures
the output for the publish job's ``publish_entry.py --modules``.
"""

import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: list_modules.py <archive>", file=sys.stderr)
        return 2
    from simaptic.server.core.plugin_validation import module_ids_in_tar  # noqa: PLC0415

    print(json.dumps(module_ids_in_tar(Path(args[0])), separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
