"""Tests for the persisted reaction-interaction cache."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from dronefly.core.models.workspace import LayeredWorkspace

from inatcog.embeds.inat import INatEmbed, INatEmbeds
from inatcog.inatcog import INatCog
from inatcog.listeners import Listeners
from inatcog.store import WorkspaceConfig
from inatcog.utils import interaction_key, message_interaction_key


def _make_inat_embed() -> INatEmbed:
    embed = discord.Embed(
        title="Taxon",
        url="https://www.inaturalist.org/taxa/48611",
        description="in:\nAnimalia",
    )
    return INatEmbed.from_discord_embed(embed)


def test_interaction_keys():
    assert interaction_key(111, 222, 333) == "111-222-333"
    assert interaction_key(None, 222, 333) == "222-333"
    message = SimpleNamespace(
        id=333,
        channel=SimpleNamespace(id=222),
        guild=SimpleNamespace(id=111),
    )
    assert message_interaction_key(message) == "111-222-333"
    message.guild = None
    assert message_interaction_key(message) == "222-333"


@pytest.mark.asyncio(loop_scope="session")
async def test_saved_interaction_survives_reload(tmp_path):
    db_path = tmp_path / "workspace.db"
    embed = _make_inat_embed()

    store = LayeredWorkspace.from_paths(str(db_path))
    try:
        config = WorkspaceConfig(store)
        cog = SimpleNamespace(
            interactions={}, config=config, _workspace_init_error=None
        )
        await INatEmbeds.save_interaction(cog, "111-222-333", embed)
        assert cog.interactions["111-222-333"] is embed
        assert await config.get_interaction("111-222-333") == embed.to_dict()
    finally:
        store.close()

    store = LayeredWorkspace.from_paths(str(db_path))
    try:
        config = WorkspaceConfig(store)
        reloaded = SimpleNamespace(
            interactions={}, config=config, _workspace_init_error=None
        )
        await INatCog._load_interactions(reloaded)
        restored = reloaded.interactions["111-222-333"]
        assert isinstance(restored, INatEmbed)
        assert restored.title == "Taxon"
        assert restored.description == "in:\nAnimalia"
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_load_interactions_prunes_and_skips_unreadable():
    embed = _make_inat_embed()
    config = SimpleNamespace(
        prune_interactions=AsyncMock(return_value=2),
        all_interactions=AsyncMock(
            return_value={"111-222-333": embed.to_dict(), "bad-key": "not-a-dict"}
        ),
    )
    cog = SimpleNamespace(interactions={}, config=config, _workspace_init_error=None)
    await INatCog._load_interactions(cog)

    config.prune_interactions.assert_awaited_once()
    cutoff = datetime.fromisoformat(config.prune_interactions.await_args.args[0])
    assert cutoff < datetime.now(timezone.utc) - timedelta(days=13)
    assert isinstance(cog.interactions["111-222-333"], INatEmbed)
    assert "bad-key" not in cog.interactions


@pytest.mark.asyncio(loop_scope="session")
async def test_save_interaction_skips_db_when_workspace_failed():
    config = SimpleNamespace(set_interaction=AsyncMock())
    cog = SimpleNamespace(
        interactions={}, config=config, _workspace_init_error=RuntimeError("boom")
    )
    embed = _make_inat_embed()
    await INatEmbeds.save_interaction(cog, "111-222-333", embed)
    assert cog.interactions["111-222-333"] is embed
    config.set_interaction.assert_not_awaited()


@pytest.mark.asyncio(loop_scope="session")
async def test_raw_message_delete_forgets_cached_interaction():
    config = SimpleNamespace(delete_interaction=AsyncMock(return_value=True))
    cog = SimpleNamespace(
        interactions={"111-222-333": object()},
        config=config,
        _workspace_init_error=None,
        _ready_event=SimpleNamespace(wait=AsyncMock()),
    )
    payload = SimpleNamespace(guild_id=111, channel_id=222, message_id=333)
    await Listeners.on_raw_message_delete(cog, payload)
    assert cog.interactions == {}
    config.delete_interaction.assert_awaited_once_with("111-222-333")
