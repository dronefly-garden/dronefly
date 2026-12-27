"""Shared fixtures and helpers for INatCog tests."""

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from dronefly.core.models.workspace import LayeredWorkspace
from inatcog.store import WorkspaceConfig


def make_ctx(guild=None):
    ctx = MagicMock()
    ctx.guild = guild
    ctx.bot.get_cog.return_value = MagicMock()
    return ctx


def make_member(member_id, guild):
    member = MagicMock(spec=discord.Member)
    member.id = member_id
    member.guild = guild
    return member


@pytest.fixture
def guild():
    return MagicMock(spec=discord.Guild)


@pytest.fixture
def member(guild):
    member = make_member(10**16 + 42, guild)
    guild.get_member.return_value = member
    return member


@pytest.fixture
def ctx(guild, member):
    context = make_ctx(guild)
    context.bot.get_user.return_value = member
    return context


@pytest.fixture
def layered_store():
    store = LayeredWorkspace.from_paths(":memory:")
    cfg = WorkspaceConfig(store)
    cfg.register_global(home=97394, schema_version=4)
    cfg.register_guild(
        home=97394,
        server=None,
        places={},
        projects={},
        event_projects={},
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
    return store


GUILD_ID = 615263302485803019
MEMBER_DISCORD_ID = 443127883846647808
MEMBER_INAT_ID = 545640
MEMBER_EVENT_PROJECT_ID = 48611

# Minimal iNat project record: MEMBER_INAT_ID is an approved observer of
# MEMBER_EVENT_PROJECT_ID. Captured from
# https://api.inaturalist.org/v1/projects/48611 (a collection project whose
# only observation rules are `observed_by_user?`).
PROJECT_48611 = {
    "id": MEMBER_EVENT_PROJECT_ID,
    "title": "Discord iNaturalist Server",
    "project_type": "collection",
    "search_parameters": [],
    "user_ids": [MEMBER_INAT_ID],
    "project_observation_rules": [
        {"id": 1, "operand_id": MEMBER_INAT_ID, "operator": "observed_by_user?"}
    ],
}


async def seed_member_event(store, guild_id=GUILD_ID):
    """Seed the live `a.me` shape: member_event -> event:3 -> project 48611."""

    scope_key = ("workspace", str(guild_id))
    event_key = ("event", f"{guild_id}:3")
    user_key = ("user", str(MEMBER_DISCORD_ID))
    for key in (scope_key, event_key, user_key):
        await store.get_or_create_scope(key)
    await store.link_scopes(scope_key, event_key, relation="owns_event")
    await store.set_setting(scope_key, "member_event", ["event", event_key[1]])
    await store.set_setting(event_key, "inat_project_id", MEMBER_EVENT_PROJECT_ID)
    await store.set_setting(event_key, "main", True)
    await store.set_setting(event_key, "emoji", "<:rubberduck:644141290925195284>")
    await store.set_alias(event_key, "event", "ever", target_id=MEMBER_EVENT_PROJECT_ID)
    await store.upsert_user_profile(
        user_key, inat_user_id=MEMBER_INAT_ID, known_all=True
    )
    await store.upsert_membership(scope_key, user_key, role="member", active=True)


def member_ctx(guild_id=GUILD_ID):
    """Return a context whose guild contains the known member."""

    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    member = make_member(MEMBER_DISCORD_ID, guild)
    guild.get_member.side_effect = lambda discord_id: (
        member if discord_id == MEMBER_DISCORD_ID else None
    )
    ctx = make_ctx(guild)
    ctx.author = member
    return ctx


def member_cog(*, project_record=PROJECT_48611, error=None):
    """Return a cog whose INatAPI serves the member-event project.

    The real pyinaturalist client (`inat_client`) has no `projects_cache`;
    only the cog's `INatAPI` (`api`) exposes `get_projects`.
    """

    cog = MagicMock()
    cog.inat_client = object()
    cog.api = MagicMock()
    if error is not None:
        cog.api.get_projects = AsyncMock(side_effect=error)
    else:
        cog.api.get_projects = AsyncMock(return_value={"results": [project_record]})
    cog.config.guild.return_value.get_raw = AsyncMock(return_value=None)
    return cog
