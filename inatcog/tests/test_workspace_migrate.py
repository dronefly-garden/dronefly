"""Per-instance Red Config -> workspace DB import (cookie gating + isolation)."""

import json
from pathlib import Path

import pytest

from dronefly.core.models.workspace import LayeredWorkspace

from inatcog.workspace_migrate import COOKIE_SETTING, migrate_red_json_to_store


def _settings(home: int) -> dict:
    return {
        "1607": {
            "GLOBAL": {"home": home},
            "GUILD": {"111": {"autoobs": True, "places": {"can": 6712}}},
            "USER": {"222": {"inat_user_id": 424242, "known_in": [111]}},
        }
    }


def _write_settings(tmp_path: Path, name: str, home: int) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(_settings(home)), encoding="utf-8")
    return path


@pytest.fixture
def settings_by_instance(monkeypatch):
    """Map instance name -> settings.json path for the migration lookup."""
    paths: dict[str, Path] = {}

    def fake_resolve(instance_name: str, **kwargs):
        return paths[instance_name]

    monkeypatch.setattr(
        "dronefly.core.workspace.red_json_importer.resolve_red_inat_settings_path",
        fake_resolve,
    )
    return paths


@pytest.fixture
def store_factory(tmp_path: Path):
    """Open a DB per instance under its own data dir, like the cog does."""
    opened: list[LayeredWorkspace] = []

    def make(instance: str) -> LayeredWorkspace:
        data_dir = tmp_path / instance
        data_dir.mkdir()
        store = LayeredWorkspace.from_paths(data_dir / "workspace.db")
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


async def _setting(store: LayeredWorkspace, name: str) -> object:
    resolved = await store.resolve_setting(name, [("workspace", "global")])
    return resolved.value


async def _imported(store: LayeredWorkspace) -> bool:
    return bool(await _setting(store, COOKIE_SETTING))


@pytest.mark.asyncio(loop_scope="session")
async def test_import_is_cookie_gated_and_runs_once(
    tmp_path, settings_by_instance, store_factory
):
    settings_by_instance["A"] = _write_settings(tmp_path, "a.json", 97394)
    store = store_factory("A")

    assert await migrate_red_json_to_store(store, instance_name="A") is True
    assert await _imported(store) is True
    assert await _setting(store, "home") == 97394

    # Second load: cookie is set, so nothing is re-applied.
    assert await migrate_red_json_to_store(store, instance_name="A") is False


@pytest.mark.asyncio(loop_scope="session")
async def test_missing_settings_json_skips_without_cookie(
    tmp_path, settings_by_instance, store_factory
):
    settings_by_instance["A"] = tmp_path / "does-not-exist.json"
    store = store_factory("A")

    # The resolver raises FileNotFoundError inside the migration, which is
    # caught and reported as "nothing to import".
    assert await migrate_red_json_to_store(store, instance_name="A") is False
    assert await _imported(store) is False


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("content", [{}, {"1607": {}}])
async def test_empty_settings_json_skips_without_cookie(
    tmp_path, settings_by_instance, store_factory, content
):
    """Regression: Red writes `{}` on a bot's first start.

    That used to raise "Could not locate GUILD/USER section" and disable every
    command. It is a fresh install: skip quietly, set no cookie, and still
    import if the file is configured on a later start.
    """
    path = tmp_path / "a.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    settings_by_instance["A"] = path
    store = store_factory("A")

    assert await migrate_red_json_to_store(store, instance_name="A") is False
    assert await _imported(store) is False

    settings_by_instance["A"] = _write_settings(tmp_path, "later.json", 97394)
    assert await migrate_red_json_to_store(store, instance_name="A") is True
    assert await _setting(store, "home") == 97394


@pytest.mark.asyncio(loop_scope="session")
async def test_unrecognized_settings_json_still_surfaces(
    tmp_path, settings_by_instance, store_factory
):
    """A non-empty file we can't read is a real error, not "nothing to import"."""
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"foo": 1}), encoding="utf-8")
    settings_by_instance["A"] = path
    store = store_factory("A")

    with pytest.raises(ValueError):
        await migrate_red_json_to_store(store, instance_name="A")
    assert await _imported(store) is False


@pytest.mark.asyncio(loop_scope="session")
async def test_instances_import_independently(
    tmp_path, settings_by_instance, store_factory
):
    """Regression: a shared cookie used to let only the first instance import.

    Each instance owns its own DB, so each gets its own cookie and its own
    settings.json contents.
    """
    settings_by_instance["A"] = _write_settings(tmp_path, "a.json", 97394)
    settings_by_instance["B"] = _write_settings(tmp_path, "b.json", 4242)
    store_a = store_factory("A")
    store_b = store_factory("B")

    assert await migrate_red_json_to_store(store_a, instance_name="A") is True
    # B's DB is untouched by A's import.
    assert await _imported(store_b) is False

    assert await migrate_red_json_to_store(store_b, instance_name="B") is True
    assert await _setting(store_a, "home") == 97394
    assert await _setting(store_b, "home") == 4242
