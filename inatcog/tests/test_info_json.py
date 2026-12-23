"""The cog's info.json metadata, validated the way Red validates it."""

import json
from pathlib import Path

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
