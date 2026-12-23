"""The cog's workspace DB lives in its Red cog data dir (backup + isolation)."""

from pathlib import Path

from inatcog.workspace import cog_workspace_db_path


def test_workspace_db_lives_in_the_cog_data_dir(monkeypatch, tmp_path: Path) -> None:
    """Regression: a shared path let every instance share one DB (and cookie)."""
    seen: list[object] = []

    def fake_cog_data_path(cog):
        seen.append(cog)
        return tmp_path / str(cog)

    monkeypatch.setattr("redbot.core.data_manager.cog_data_path", fake_cog_data_path)

    first = cog_workspace_db_path("Dronefly")
    second = cog_workspace_db_path("Dumbo")

    assert seen == ["Dronefly", "Dumbo"]
    assert first == tmp_path / "Dronefly" / "workspace.db"
    assert second == tmp_path / "Dumbo" / "workspace.db"
    assert first != second
