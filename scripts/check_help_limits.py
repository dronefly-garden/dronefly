#!/usr/bin/env python3
"""Fail when a Red command's help text would be cut off by Red's help formatter.

Red builds help from each command's docstring and silently truncates what does
not fit, so an over-long docstring loses its tail (we only noticed when the
`Guild Members` note on `[p]user` fell off the end). The limits come from
`redbot/core/commands/help.py`:

- the first paragraph of the docstring is the field *name*: cut at 250 chars;
- the rest of the docstring is one field *value*: cut at 1024 chars;
- each line of a command/subcommand list is `**name** <first docstring line>`;
  a line of 70 chars or more is cut to 67 plus `...`.

`[p]` and `[botname]` are substituted before any of that, so they count at their
expanded length (see ASSUMED_PREFIX / ASSUMED_BOTNAME).

This script reads the source with `ast` and imports nothing from Red, so it is
fast enough for a pre-commit hook. `inatcog/tests/test_help_limits.py` runs it
over the whole cog in CI and cross-checks it against Red's real formatting.

Existing offenders are listed in `scripts/help_limits_baseline.txt` so the check
only blocks *new* problems; fix an entry and remove it (a stale entry fails too).

Usage: check_help_limits.py [--baseline FILE] [--no-baseline] [FILE ...]
With no files, every module under inatcog/commands is checked.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path
from typing import Iterable, Iterator, NamedTuple, Optional

TITLE_LIMIT = 250
FIELD_LIMIT = 1024
LIST_LINE_LIMIT = 70  # a list line of this many chars or more is shortened
# What `[p]` / `[botname]` expand to. Our longest prefixes are `a.` and `c.`;
# CuckooBee is our longest bot name.
ASSUMED_PREFIX = "a."
ASSUMED_BOTNAME = "CuckooBee"

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMANDS_DIR = REPO_ROOT / "inatcog" / "commands"
DEFAULT_BASELINE = Path(__file__).resolve().parent / "help_limits_baseline.txt"

_DECORATORS = {"command", "group", "hybrid_command", "hybrid_group"}
_CONTEXT = re.compile(r"\[p\]|\[botname\]")


class Problem(NamedTuple):
    path: str  # relative to the repo root, posix style
    line: int
    function: str
    kind: str  # "title" | "field" | "list"
    message: str

    @property
    def key(self) -> str:
        """Stable id for the baseline: survives line moves, not renames."""
        return f"{self.path}::{self.function}::{self.kind}"


def format_for_context(text: str) -> str:
    """Red's `format_text_for_context`, with our assumed prefix and bot name."""
    return _CONTEXT.sub(
        lambda m: ASSUMED_PREFIX if m.group(0) == "[p]" else ASSUMED_BOTNAME, text
    )


def _command_decorator(node) -> Optional[ast.expr]:
    """The `@x.command(...)`-style decorator that makes `node` a Red command."""
    for deco in node.decorator_list:
        target = deco.func if isinstance(deco, ast.Call) else deco
        if isinstance(target, ast.Attribute) and target.attr in _DECORATORS:
            return deco
    return None


def _command_name(node, deco) -> str:
    if isinstance(deco, ast.Call):
        for kw in deco.keywords:
            if (
                kw.arg == "name"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                return kw.value.value
    return node.name


def _explicit_help(deco) -> bool:
    """True if `help=`/`brief=` overrides the docstring, which we don't model."""
    return isinstance(deco, ast.Call) and any(
        kw.arg in ("help", "brief", "description") for kw in deco.keywords
    )


def help_problems(name: str, docstring: str) -> Iterator[tuple[str, str]]:
    """Yield (kind, message) for what Red would truncate for command `name`."""
    text = format_for_context(docstring)
    parts = list(filter(None, text.split("\n\n")))
    if parts:
        title, value = parts[0], "\n\n".join(parts[1:])
        if len(title) > TITLE_LIMIT:
            yield (
                "title",
                f"first paragraph is {len(title)} chars (limit {TITLE_LIMIT}); "
                f"Red cuts it after {title[:TITLE_LIMIT][-30:]!r}",
            )
        if len(value) > FIELD_LIMIT:
            yield (
                "field",
                f"help body is {len(value)} chars (limit {FIELD_LIMIT}), "
                f"{len(value) - FIELD_LIMIT} too many; Red cuts it after "
                f"{value[:FIELD_LIMIT][-40:]!r}",
            )
    first_line = text.split("\n", 1)[0]
    line = f"**{name}** {first_line}"
    if len(line) >= LIST_LINE_LIMIT:
        yield (
            "list",
            f"first line makes a {len(line)}-char list entry (must be under "
            f"{LIST_LINE_LIMIT}); Red shows "
            f"`{line[: LIST_LINE_LIMIT - 3].rstrip()}...`",
        )


def check_source(source: str, path: str) -> list[Problem]:
    problems: list[Problem] = []
    for node in ast.walk(ast.parse(source, filename=path)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        deco = _command_decorator(node)
        docstring = ast.get_docstring(node)
        if deco is None or not docstring or _explicit_help(deco):
            continue
        for kind, message in help_problems(_command_name(node, deco), docstring):
            problems.append(Problem(path, node.lineno, node.name, kind, message))
    return sorted(problems, key=lambda p: (p.path, p.line, p.kind))


def check_files(paths: Iterable[Path]) -> list[Problem]:
    problems: list[Problem] = []
    for path in paths:
        try:
            rel = path.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            rel = path.as_posix()
        problems.extend(check_source(path.read_text(encoding="utf-8"), rel))
    return problems


def read_baseline(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return {
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def write_baseline(path: Path, problems: list[Problem]) -> int:
    keys = sorted({p.key for p in problems})
    header = (
        "# Commands whose help Red already truncates (see check_help_limits.py).\n"
        "# Fix one, then delete its line: a line that no longer applies fails the check.\n"
    )
    path.write_text(header + "\n".join(keys) + "\n", encoding="utf-8")
    return len(keys)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--no-baseline", action="store_true")
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="record every current problem as accepted (use once, then shrink it)",
    )
    args = parser.parse_args(argv)

    scanning_all = not args.files
    files = args.files or sorted(COMMANDS_DIR.glob("*.py"))
    problems = check_files(files)

    if args.write_baseline:
        print(f"wrote {write_baseline(args.baseline, problems)} entries")
        return 0

    baseline = set() if args.no_baseline else read_baseline(args.baseline)
    new = [p for p in problems if p.key not in baseline]
    for p in new:
        print(f"{p.path}:{p.line}: {p.function}: {p.message}")

    stale: list[str] = []
    if scanning_all and not args.no_baseline:
        stale = sorted(baseline - {p.key for p in problems})
        for key in stale:
            print(f"{args.baseline.name}: stale entry, now fixed - remove it: {key}")
    return 1 if new or stale else 0


if __name__ == "__main__":
    sys.exit(main())
