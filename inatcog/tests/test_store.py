"""Test the schema v5 implementation of INatCog's Red Config call seam."""

from types import SimpleNamespace

import pytest

from dronefly.core.models.workspace import LayeredWorkspace

from inatcog.store import WorkspaceConfig


@pytest.fixture
def config():
    store = LayeredWorkspace.from_paths(":memory:")
    cfg = WorkspaceConfig(store)
    cfg.register_global(home=97394, schema_version=4)
    cfg.register_guild(
        home=97394,
        server=None,
        places={},
        projects={},
        event_projects={},
        autoobs=False,
    )
    cfg.register_channel(autoobs=None, autoobs_preview=None, dot_taxon=None)
    cfg.register_member(auto_respond=None)
    cfg.register_user(
        home=None,
        inat_user_id=None,
        known_in=[],
        known_all=False,
        lang=None,
    )
    yield cfg
    store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_scoped_values_aliases_and_defaults(config):
    guild = SimpleNamespace(id=111)
    channel = SimpleNamespace(id=222)
    member = SimpleNamespace(id=333, guild=guild)
    guild_cfg = config.guild(guild)
    channel_cfg = config.channel(channel)
    member_cfg = config.member(member)
    assert await guild_cfg.home() == 97394
    assert await channel_cfg.autoobs() is None
    assert await member_cfg.auto_respond() is None

    await guild_cfg.autoobs.set(True)
    await channel_cfg.autoobs.set(False)
    await member_cfg.auto_respond.set("never")
    await guild_cfg.server.set(999)
    assert await guild_cfg.autoobs() is True
    assert await channel_cfg.autoobs() is False
    assert await member_cfg.auto_respond() == "never"
    assert await guild_cfg.server() == 999
    await channel_cfg.autoobs.clear()
    assert await channel_cfg.autoobs() is None

    await guild_cfg.places.set({"ns": 6853})
    await guild_cfg.projects.set({"ever": 48611})
    assert await guild_cfg.places() == {"ns": 6853}
    assert (await config.all_guilds())[111]["places"] == {"ns": 6853}
    await guild_cfg.places.set({"hfx": 27573})
    assert await guild_cfg.places() == {"hfx": 27573}
    assert (await config.all_channels())[222]["autoobs"] is None
    assert (await config.all_members())[111][333]["auto_respond"] == "never"


@pytest.mark.asyncio(loop_scope="session")
async def test_event_scope_reconciliation_and_member_event(config):
    guild_cfg = config.guild_from_id(111)
    events = {
        "ever": {
            "project_id": 29487,
            "main": True,
            "role": 42,
            "emoji": ":duck:",
            "teams": None,
        }
    }
    await guild_cfg.event_projects.set(events)
    assert (await guild_cfg.event_projects())["ever"]["project_id"] == 29487
    assert (await guild_cfg.event_projects())["ever"]["role"] == 42
    assert await config.store.member_event(("workspace", "111")) == ("event", "111:1")

    await guild_cfg.event_projects.set(
        {**events, "year": {"project_id": 226845, "main": False}}
    )
    assert set(await guild_cfg.event_projects()) == {"ever", "year"}
    await guild_cfg.event_projects.set({"year": {"project_id": 226845}})
    assert set(await guild_cfg.event_projects()) == {"year"}
    assert await config.store.member_event(("workspace", "111")) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_user_profile_memberships_and_clear(config):
    user_cfg = config.user_from_id(333)
    await user_cfg.inat_user_id.set(424242)
    await user_cfg.home.set(6789)
    await user_cfg.lang.set("en")
    await user_cfg.known_all.set(True)
    await user_cfg.known_in.set([111, 0])
    await user_cfg.server.set(111)
    assert await user_cfg.inat_user_id() == 424242
    assert await user_cfg.home() == 6789
    assert await user_cfg.lang() == "en"
    assert await user_cfg.known_all() is True
    assert set(await user_cfg.known_in()) == {0, 111}
    assert await user_cfg.server() == 111
    users = await config.all_users()
    assert users[333]["inat_user_id"] == 424242
    assert set(users[333]["known_in"]) == {0, 111}

    await user_cfg.inat_user_id.clear()
    await user_cfg.lang.clear()
    await user_cfg.known_all.clear()
    await user_cfg.known_in.clear()
    assert await user_cfg.inat_user_id() is None
    assert await user_cfg.lang() is None
    assert await user_cfg.known_all() is False
    assert await user_cfg.known_in() == []
    # Matching Red semantics, clearing registration does not remove home.
    assert await user_cfg.home() == 6789
