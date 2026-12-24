"""Command help must fit Red's embed limits, or Red silently cuts off its tail.

`scripts/check_help_limits.py` is the pre-commit check (static, no Red import).
These tests run it over the whole cog, so a stale baseline entry fails here too,
and prove it agrees with what Red really does with every command's help.
"""

import importlib.util
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest
from redbot.core.commands import Command

from inatcog.inatcog import INatCog

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_help_limits.py"


@pytest.fixture(scope="module")
def checker():
    spec = importlib.util.spec_from_file_location("check_help_limits", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _all_commands():
    seen = set()
    for name in dir(INatCog):
        top = getattr(INatCog, name, None)
        if not isinstance(top, Command):
            continue
        walk = top.walk_commands() if hasattr(top, "walk_commands") else ()
        for command in (top, *walk):
            if id(command) not in seen:
                seen.add(id(command))
                yield command


def test_no_new_help_is_truncated(checker, capsys):
    """Fails on a new over-long help, or on a baseline entry that was fixed."""
    assert checker.main([]) == 0, capsys.readouterr().out


def test_baseline_entries_exist():
    """The baseline is a shrinking list, not a place to hide new problems."""
    baseline = SCRIPT.with_name("help_limits_baseline.txt")
    entries = [
        line
        for line in baseline.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    assert entries == sorted(entries)
    assert len(entries) == len(set(entries))


def test_static_check_agrees_with_red(checker):
    """Every command Red would truncate is found, and nothing else is flagged."""
    ctx = SimpleNamespace(
        clean_prefix=checker.ASSUMED_PREFIX,
        me=SimpleNamespace(display_name=checker.ASSUMED_BOTNAME),
    )
    root = checker.REPO_ROOT
    red = set()
    commands = list(_all_commands())
    assert len(commands) > 100  # guard against enumerating nothing
    for command in commands:
        func = inspect.unwrap(command.callback)
        path = Path(func.__code__.co_filename).resolve().relative_to(root).as_posix()
        key = f"{path}::{func.__name__}"
        text = command.format_help_for_context(ctx)
        parts = list(filter(None, text.split("\n\n"))) if text else []
        if parts and len(parts[0]) > checker.TITLE_LIMIT:
            red.add(f"{key}::title")
        if len("\n\n".join(parts[1:])) > checker.FIELD_LIMIT:
            red.add(f"{key}::field")
        short = command.format_shortdoc_for_context(ctx)
        if len(f"**{command.name}** {short}") >= checker.LIST_LINE_LIMIT:
            red.add(f"{key}::list")

    static = {
        p.key for p in checker.check_files(sorted(checker.COMMANDS_DIR.glob("*.py")))
    }
    assert static == red


def test_user_help_shows_the_guild_members_note(checker):
    """Regression: the note was past the 1024-char cut, so Red never showed it."""
    ctx = SimpleNamespace(
        clean_prefix=checker.ASSUMED_PREFIX,
        me=SimpleNamespace(display_name=checker.ASSUMED_BOTNAME),
    )
    text = INatCog.user.format_help_for_context(ctx)
    value = "\n\n".join(list(filter(None, text.split("\n\n")))[1:])
    assert "Guild Members" in value[: checker.FIELD_LIMIT]
