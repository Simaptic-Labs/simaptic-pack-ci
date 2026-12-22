"""THROWAWAY one-off migration tool: role-scoped Empire -> Simaptic rename for one pack.

Not wired into CI. Delete or leave unexported once the pack-ecosystem migration
is done.

``rename_pack.py <pack_dir> [--apply | --dry-run]`` walks the text files of one
``simaptic-pack-*`` checkout and rewrites only the Empire-era tokens below, each
under its own role. Without ``--apply`` (the default) nothing is written; the
change list is printed. Re-running on an already-rewritten tree is a no-op,
because every rule matches only a token that the rule itself removes.

Rules (applied in this order, to each line):

* ``import``  ``empire.server.`` dotted module path in ``.py`` files -> ``simaptic.server.``
* ``pointer`` ``empire-pack-ci`` CI pointer string -> ``simaptic-pack-ci``
* ``brand``   ``$Empire<name>`` PowerShell local -> ``$Simaptic<name>``
* ``brand``   the word ``Empire`` on a YAML ``description:`` line -> ``Simaptic``

Protected (never rewritten):

* any URL or ``github.com/...`` slug, e.g. ``github.com/PowerShellEmpire/PowerTools``
* attribution text spans: ``BC-SECURITY``, ``BC-SECURITY/Empire``, ``BC Security``,
  ``harmj0y``. Only those spans are shielded; the rest of the line still rewrites
* any contract denylist literal (``DENYLIST``), e.g. the BOF file marker
"""

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

DENYLIST = ("[EMPIRE-BOF-FILE v1]",)

ATTRIBUTION_SPAN_RE = re.compile(r"BC-SECURITY(?:/Empire)?|BC Security|harmj0y")
PROTECTED_URL_RE = re.compile(r"\S*(?:https?://|github\.com/)\S*")

IMPORT_RE = re.compile(r"(?<![\w.])empire\.server\.")
POINTER_RE = re.compile(r"(?<![A-Za-z0-9_-])empire-pack-ci(?![A-Za-z0-9_-])")
PS_LOCAL_RE = re.compile(r"\$Empire(?=\w)")
DESCRIPTION_RE = re.compile(r"^\s*description:")
DESCRIPTION_WORD_RE = re.compile(r"(?<![\w-])Empire(?![\w-])")


@dataclass(frozen=True)
class Change:
    file: str
    line: int
    before: str
    after: str
    role: str


def _protected_spans(line: str) -> list[tuple[int, int]]:
    spans = [m.span() for m in PROTECTED_URL_RE.finditer(line)]
    spans += [m.span() for m in ATTRIBUTION_SPAN_RE.finditer(line)]
    for literal in DENYLIST:
        start = line.find(literal)
        while start != -1:
            spans.append((start, start + len(literal)))
            start = line.find(literal, start + 1)
    return spans


def _overlaps(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in spans)


def _sub_unprotected(pattern: re.Pattern, repl: str, line: str) -> str:
    spans = _protected_spans(line)

    def _replace(match: re.Match) -> str:
        if _overlaps(match.span(), spans):
            return match.group(0)
        return match.expand(repl)

    return pattern.sub(_replace, line)


def _rule_import(path: Path, line: str) -> str:
    if path.suffix != ".py":
        return line
    return _sub_unprotected(IMPORT_RE, "simaptic.server.", line)


def _rule_pointer(_path: Path, line: str) -> str:
    return _sub_unprotected(POINTER_RE, "simaptic-pack-ci", line)


def _rule_ps_local(_path: Path, line: str) -> str:
    return _sub_unprotected(PS_LOCAL_RE, "$Simaptic", line)


def _rule_description(path: Path, line: str) -> str:
    if path.suffix not in (".yaml", ".yml") or not DESCRIPTION_RE.match(line):
        return line
    return _sub_unprotected(DESCRIPTION_WORD_RE, "Simaptic", line)


RULES = (
    ("import", _rule_import),
    ("pointer", _rule_pointer),
    ("brand", _rule_ps_local),
    ("brand", _rule_description),
)


def _rewrite_line(path: Path, line: str) -> tuple[str, list[str]]:
    """Apply every rule to ``line``; return ``(final_line, roles_that_changed)``.

    Roles are deduplicated, in rule order.
    """
    current = line
    roles: list[str] = []
    for role, rule in RULES:
        updated = rule(path, current)
        if updated != current:
            current = updated
            if role not in roles:
                roles.append(role)
    return current, roles


def _text_files(pack_dir: Path):
    for path in sorted(pack_dir.rglob("*")):
        if not path.is_file() or ".git" in path.relative_to(pack_dir).parts:
            continue
        yield path


def rename_pack(pack_dir: Path, *, apply: bool) -> list[Change]:
    """Rewrite Empire-era tokens under ``pack_dir``; return the changes made.

    With ``apply=False`` nothing is written. With ``apply=True`` each changed
    file is rewritten in place, with its line endings preserved.
    """
    changes: list[Change] = []
    for path in _text_files(pack_dir):
        try:
            with path.open(encoding="utf-8", newline="") as handle:
                text = handle.read()
        except (UnicodeDecodeError, IsADirectoryError):
            continue

        rel = path.relative_to(pack_dir).as_posix()
        out_lines = []
        file_changed = False
        for number, raw in enumerate(text.splitlines(keepends=True), start=1):
            body = raw.rstrip("\r\n")
            ending = raw[len(body) :]
            final, roles = _rewrite_line(path, body)
            for role in roles:
                changes.append(Change(rel, number, body, final, role))
            if roles:
                file_changed = True
            out_lines.append(final + ending)

        if file_changed and apply:
            with path.open("w", encoding="utf-8", newline="") as handle:
                handle.write("".join(out_lines))
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="THROWAWAY role-scoped Empire -> Simaptic pack rename."
    )
    parser.add_argument("pack_dir", type=Path, help="pack working tree to rewrite")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write the changes")
    mode.add_argument(
        "--dry-run", action="store_true", help="only list changes (default)"
    )
    args = parser.parse_args(argv)

    if not args.pack_dir.is_dir():
        print(f"not a directory: {args.pack_dir}", file=sys.stderr)
        return 2

    changes = rename_pack(args.pack_dir, apply=args.apply)
    for change in changes:
        print(
            f"{change.file}:{change.line} [{change.role}] {change.before!r} -> {change.after!r}"
        )
    verb = "applied" if args.apply else "would apply"
    print(f"{verb} {len(changes)} change(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
