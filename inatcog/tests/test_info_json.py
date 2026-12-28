"""The cog's info.json metadata, validated the way Red validates it."""

import json
from pathlib import Path
import tomllib

from redbot.core._downloader.info_schemas import ensure_privileged_intents

INFO = Path(__file__).resolve().parents[1] / "info.json"


def _info() -> dict:
    return json.loads(INFO.read_text(encoding="utf-8"))


def test_declared_privileged_intents_pass_reds_validator() -> None:
    """Red's own validator accepts the declaration (a typo would yield None)."""
    info = _info()

    # Red's schema requires both keys or neither.
    assert "optional_privileged_intents" in info
    assert "required_privileged_intents" in info

    optional = ensure_privileged_intents(
        INFO, "optional_privileged_intents", info["optional_privileged_intents"]
    )
    required = ensure_privileged_intents(
        INFO, "required_privileged_intents", info["required_privileged_intents"]
    )

    assert optional is not None
    assert set(optional) == {"members", "message_content"}
    assert required == {}
    assert all(reason.strip() for reason in optional.values())


def test_end_user_data_statement_covers_the_declared_intents() -> None:
    """The statement users see (`,mydata`) must mention both optional intents."""
    statement = _info()["end_user_data_statement"]
    assert statement.strip()
    for name in ("Guild Members", "Message Content"):
        assert name in statement


def test_requirements_mirror_the_bot_pyproject() -> None:
    """Every pinned requirement here is the one the bot's pyproject declares.

    Red installs a cog's requirements from info.json, so a pin updated only in
    pyproject.toml never reaches users (and a stale floor here silently holds an
    old version). ebirdcog declares its own requirements in ebirdcog/info.json.
    """
    project = tomllib.loads(
        (INFO.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    bot_deps = set(project["project"]["dependencies"])

    requirements = _info()["requirements"]
    assert requirements
    assert [req for req in requirements if req not in bot_deps] == []


def test_metadata_names_the_project_team() -> None:
    """The cog and repo listings credit the Dronefly Project team, not a person."""
    team = ["Dronefly Project team"]
    repo = INFO.parents[1]
    for path in (INFO, repo / "ebirdcog" / "info.json", repo / "info.json"):
        assert json.loads(path.read_text(encoding="utf-8"))["author"] == team

    project = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["authors"] == [{"name": "Dronefly Project team"}]
