"""Test the capability/permission checks used by commands."""

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from dronefly.core.models.workspace import LayeredWorkspace
from inatcog.checks import _can_manage
from inatcog.store import WorkspaceConfig
from inatcog.tests.conftest import (
    GUILD_ID,
    MEMBER_DISCORD_ID,
    make_ctx,
    make_member,
    member_cog,
    seed_member_event,
)
from inatcog.workspace import LayeredContextWorkspace

OTHER_DISCORD_ID = 10**16 + 99
ROLE_ID = 669129647841345547


def make_check_ctx(discord_id=MEMBER_DISCORD_ID, *, roles=(), guild_id=GUILD_ID):
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.owner = MagicMock()
    guild.get_role.side_effect = lambda _rid: None
    member = make_member(discord_id, guild)
    member.roles = list(roles)
    guild.get_member.side_effect = lambda uid: member if uid == discord_id else None
    ctx = make_ctx(guild)
    ctx.author = member
    ctx.bot.is_owner = AsyncMock(return_value=False)
    ctx.bot.is_admin = AsyncMock(return_value=False)
    return ctx


def make_role(role_id=ROLE_ID):
    role = MagicMock(spec=discord.Role)
    role.id = role_id
    return role


def make_manage_cog(store):
    """A cog whose config reads the store and whose workspace shares it."""

    cog = member_cog()
    config = WorkspaceConfig(store)
    config.register_guild(
        manage_places_role=None,
        manage_projects_role=None,
        manage_users_role=None,
    )
    config.register_user(inat_user_id=None, known_in=[], known_all=False)
    cog.config = config
    cog.workspace = LayeredContextWorkspace(None, cog=cog, layered_workspace=store)
    return cog


async def set_role_setting(store, name, value, guild_id=GUILD_ID):
    await store.set_setting(("workspace", str(guild_id)), name, value)


async def register_known_member(store, discord_id, guild_id=GUILD_ID):
    """Register a user as `known_in` this guild without making them a full member."""

    workspace_key = ("workspace", str(guild_id))
    user_key = ("user", str(discord_id))
    for key in (workspace_key, user_key):
        await store.get_or_create_scope(key)
    await store.upsert_user_profile(user_key, inat_user_id=999001)
    await store.upsert_membership(workspace_key, user_key, role="member", active=True)


@pytest.mark.asyncio(loop_scope="session")
async def test_full_member_grants_places_and_projects_not_users():
    """Full members may write shared place/project aliases; users stay role-only."""

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        await seed_member_event(store)
        ctx = make_check_ctx(MEMBER_DISCORD_ID)
        cog = make_manage_cog(store)
        ctx.bot.get_cog.return_value = cog

        assert await _can_manage(ctx, "places", dm_allowed=False) is True
        assert await _can_manage(ctx, "projects", dm_allowed=False) is True
        assert await _can_manage(ctx, "users", dm_allowed=False) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_role_holder_without_membership_can_manage():
    """Regression: the manage_* role grants permission independently of membership."""

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        role = make_role()
        ctx = make_check_ctx(OTHER_DISCORD_ID, roles=[role])
        ctx.guild.get_role.side_effect = lambda rid: role if rid == ROLE_ID else None
        cog = make_manage_cog(store)
        ctx.bot.get_cog.return_value = cog
        await set_role_setting(store, "manage_places_role", ROLE_ID)
        await set_role_setting(store, "manage_users_role", ROLE_ID)

        assert await _can_manage(ctx, "places", dm_allowed=False) is True
        assert await _can_manage(ctx, "users", dm_allowed=False) is True
        # No manage_projects_role set and the account is not known in this guild.
        assert await _can_manage(ctx, "projects", dm_allowed=False) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_known_in_default_for_places_when_role_unset():
    """Leaving the role unset is how a server trusts known_in users (places/projects only)."""

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        ctx = make_check_ctx(OTHER_DISCORD_ID)
        cog = make_manage_cog(store)
        ctx.bot.get_cog.return_value = cog
        await register_known_member(store, OTHER_DISCORD_ID)

        assert await _can_manage(ctx, "places", dm_allowed=False) is True
        assert await _can_manage(ctx, "projects", dm_allowed=False) is True
        # No known_in default for user management.
        assert await _can_manage(ctx, "users", dm_allowed=False) is False

        # A configured role switches places to role-only (this account lacks it).
        await set_role_setting(store, "manage_places_role", ROLE_ID)
        assert await _can_manage(ctx, "places", dm_allowed=False) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_stale_role_id_denies_instead_of_falling_back_to_known_in():
    store = LayeredWorkspace.from_paths(":memory:")
    try:
        ctx = make_check_ctx(OTHER_DISCORD_ID)
        cog = make_manage_cog(store)
        ctx.bot.get_cog.return_value = cog
        await register_known_member(store, OTHER_DISCORD_ID)
        # The configured role no longer exists in the guild.
        await set_role_setting(store, "manage_places_role", ROLE_ID)

        assert await _can_manage(ctx, "places", dm_allowed=False) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_can_manage_places_predicate_denies_stale_role_for_known_user():
    """The command check must not fall back to known_in when the role is stale."""

    from inatcog.checks import can_manage_places

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        ctx = make_check_ctx(OTHER_DISCORD_ID)
        cog = make_manage_cog(store)
        ctx.bot.get_cog.return_value = cog
        await register_known_member(store, OTHER_DISCORD_ID)
        await set_role_setting(store, "manage_places_role", ROLE_ID)

        check = can_manage_places().predicate
        assert await check(ctx) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_unregistered_non_member_is_denied():
    store = LayeredWorkspace.from_paths(":memory:")
    try:
        ctx = make_check_ctx(OTHER_DISCORD_ID)
        cog = make_manage_cog(store)
        ctx.bot.get_cog.return_value = cog

        assert await _can_manage(ctx, "places", dm_allowed=False) is False
        assert await _can_manage(ctx, "projects", dm_allowed=False) is False
        assert await _can_manage(ctx, "users", dm_allowed=False) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_and_admin_short_circuit():
    store = LayeredWorkspace.from_paths(":memory:")
    try:
        ctx = make_check_ctx(OTHER_DISCORD_ID)
        cog = make_manage_cog(store)
        ctx.bot.get_cog.return_value = cog
        ctx.bot.is_admin = AsyncMock(return_value=True)

        assert await _can_manage(ctx, "places", dm_allowed=False) is True
        assert await _can_manage(ctx, "users", dm_allowed=False) is True
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_dm_policy():
    ctx = make_ctx(guild=None)
    ctx.author = MagicMock()

    assert await _can_manage(ctx, "users", dm_allowed=True) is True
    assert await _can_manage(ctx, "places", dm_allowed=False) is False
    assert await _can_manage(ctx, "projects", dm_allowed=False) is False
