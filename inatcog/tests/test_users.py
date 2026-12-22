"""Test inatcog.workspace.ContextWorkspace membership resolution."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from pyinaturalist.models import User as INatUser

from dronefly.core.formatters.generic import DEFAULT_MASTER_PROJECT_EMOJI
from dronefly.core.models.stats import ProjectUserStats, StatCount, UserProfile

from inatcog.workspace import ContextWorkspace, LayeredContextWorkspace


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


def fake_valid_user_config(user_cfg):
    @asynccontextmanager
    async def _valid_user_config(_cog_or_ctx, _user, anywhere=True):
        yield user_cfg

    return _valid_user_config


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
    try:
        from dronefly.core.models.workspace import LayeredWorkspace
    except Exception:
        pytest.skip("dronefly-core LayeredWorkspace is unavailable")

    store = LayeredWorkspace.from_paths(":memory:")
    return store


@pytest.mark.asyncio(loop_scope="session")
async def test_layered_context_workspace_event_projects_and_member(ctx, layered_store):
    store = layered_store
    try:
        scope_key = ("workspace", str(ctx.guild.id))
        event_key = ("event", f"{ctx.guild.id}:1")
        user_key = ("user", "42")

        await store.get_or_create_scope(scope_key)
        await store.get_or_create_scope(event_key)
        await store.get_or_create_scope(user_key)
        await store.link_scopes(scope_key, event_key, relation="owns_event")
        await store.set_setting(scope_key, "member_event", ["event", event_key[1]])
        await store.set_setting(event_key, "inat_project_id", 29487)
        await store.set_setting(event_key, "main", True)
        await store.set_setting(event_key, "emoji", "🦆")
        await store.set_alias(event_key, "event", "ever", target_id=29487, metadata={})
        await store.upsert_membership(event_key, user_key, role="member", active=True)

        workspace = LayeredContextWorkspace(
            ctx, layered_workspace=store, cog=MagicMock()
        )

        assert await workspace.get_event_projects() == {
            "ever": {
                "project_id": 29487,
                "main": True,
                "teams": "",
                "role": None,
                "emoji": "🦆",
                "message": None,
            }
        }
        assert await workspace.is_member("42") is True
        assert await workspace.is_member("43") is False
        assert await workspace.member_event_profile_kwargs() == {
            "member_event_abbrev": "ever",
            "member_event_emoji": "🦆",
        }
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_is_member_accepts_numeric_discord_id(ctx, member):
    user_cfg = MagicMock()
    user_cfg.inat_user_id = AsyncMock(return_value=545640)

    workspace = ContextWorkspace(ctx)
    with patch("inatcog.workspace.valid_user_config", fake_valid_user_config(user_cfg)):
        assert await workspace.is_member(member.id) is True


@pytest.mark.asyncio(loop_scope="session")
async def test_is_member_false_for_unregistered_discord_id(ctx, member):
    workspace = ContextWorkspace(ctx)
    with patch("inatcog.workspace.valid_user_config", fake_valid_user_config(None)):
        assert await workspace.is_member(member.id) is False


@pytest.mark.asyncio(loop_scope="session")
async def test_is_member_false_without_guild():
    ctx = make_ctx(guild=None)
    workspace = ContextWorkspace(ctx)
    assert await workspace.is_member(10**16 + 42) is False


@pytest.mark.asyncio(loop_scope="session")
async def test_make_user_embed_inlines_badge_for_member(ctx, member):
    from inatcog.commands.user import CommandsUser

    inat_user = INatUser(id=545640, login="tester", name="Test User")
    ever_stats = ProjectUserStats(
        project_id=0,
        project=None,
        main=True,
        abbrev="ever",
        emoji=None,
        obs=StatCount(count=5),
        spp=StatCount(count=3),
        taxa=StatCount(count=3),
    )
    profile = UserProfile(user=inat_user, project_stats=[ever_stats], is_member=True)
    member.mention = "<@999>"
    member.id = 999
    cog = object.__new__(CommandsUser)
    workspace = MagicMock()
    workspace.member_event_profile_kwargs = AsyncMock(
        return_value={"member_event_abbrev": None, "member_event_emoji": None}
    )

    with patch(
        "inatcog.commands.user.build_user_profile", AsyncMock(return_value=profile)
    ) as mock_build:
        embed = await cog.make_user_embed(
            ctx, member, inat_user, workspace, user_ref=member.id
        )

    assert mock_build.await_args.kwargs["user_ref"] == member.id
    assert embed.description.startswith("<@999> is ")
    assert embed.description.endswith(DEFAULT_MASTER_PROJECT_EMOJI)
    # The badge stays inline in the description; no separate Discord embed title.
    assert not embed.title
    assert len(embed.fields) == 3
