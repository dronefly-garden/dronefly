"""Every logger in the cog must live under Red's ``red.dronefly.`` namespace.

Red attaches its console and file handlers to the root logger, so any logger
reaches ``latest.log``; the prefix keeps the cog's messages grouped and named
consistently with the rest (``red.dronefly.inatcog.taxa``, ...). The libraries
(``dronefly-core``, ``-discord``, ``-miner``) are deliberately not covered:
they stay independently configurable when used outside Red.
"""

import ast
from pathlib import Path

import pytest

COG_DIR = Path(__file__).resolve().parent.parent
PREFIX = "red.dronefly."


def _cog_sources() -> list[Path]:
    return sorted(
        path
        for path in COG_DIR.rglob("*.py")
        if "tests" not in path.relative_to(COG_DIR).parts
    )


def _is_get_logger(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr == "getLogger"
    return isinstance(func, ast.Name) and func.id == "getLogger"


def _is_prefixed(arg: ast.expr) -> bool:
    """True for ``"red.dronefly." + __name__`` or a ``"red.dronefly.*"`` literal."""
    if isinstance(arg, ast.Constant):
        return isinstance(arg.value, str) and arg.value.startswith(PREFIX)
    if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add):
        return _is_prefixed(arg.left)
    return False


def _unprefixed_loggers(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        f"{path.relative_to(COG_DIR.parent)}:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _is_get_logger(node)
        and not (node.args and _is_prefixed(node.args[0]))
    ]


def test_cog_sources_are_found():
    sources = _cog_sources()
    assert COG_DIR / "inatcog.py" in sources
    assert COG_DIR / "commands" / "event.py" in sources
    assert not [p for p in sources if COG_DIR / "tests" in p.parents]


@pytest.mark.parametrize(
    "source", _cog_sources(), ids=lambda p: str(p.relative_to(COG_DIR))
)
def test_loggers_use_red_dronefly_namespace(source):
    offenders = _unprefixed_loggers(source)
    assert not offenders, (
        f'use logging.getLogger("{PREFIX}" + __name__) so the messages share '
        f"Red's logs: {', '.join(offenders)}"
    )
