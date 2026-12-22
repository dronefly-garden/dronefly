"""Test the DB-backed workspace membership and embed badge paths."""

from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from pyinaturalist.models import User as INatUser

from dronefly.core.formatters.generic import DEFAULT_MASTER_PROJECT_EMOJI
from dronefly.core.models.stats import ProjectUserStats, StatCount, UserProfile
from dronefly.core.models.workspace import LayeredWorkspace
from inatcog.store import WorkspaceConfig
from inatcog.workspace import LayeredContextWorkspace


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
        await store.upsert_user_profile(user_key, inat_user_id=545640, known_all=False)
        await store.upsert_membership(scope_key, user_key, role="member", active=True)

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
        assert (
            await workspace.is_member(
                "42",
                discord_guild_member=lambda _id: True,
                project_observed_by_ids=lambda _pid: [545640],
            )
            is True
        )
        assert (
            await workspace.is_member(
                "42",
                discord_guild_member=lambda _id: None,
                project_observed_by_ids=lambda _pid: [545640],
            )
            is False
        )
        assert (
            await workspace.is_member(
                "42",
                discord_guild_member=lambda _id: True,
                project_observed_by_ids=lambda _pid: [],
            )
            is False
        )
        # known_all alone never confers membership: remove known_in and retry.
        await store.remove_membership(scope_key, user_key)
        assert (
            await workspace.is_member(
                "42",
                discord_guild_member=lambda _id: True,
                project_observed_by_ids=lambda _pid: [545640],
            )
            is False
        )
        assert await workspace.member_event_profile_kwargs() == {
            "member_event_abbrev": "ever",
            "member_event_emoji": "🦆",
        }
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_is_member_false_without_guild(layered_store):
    store = layered_store
    try:
        ctx = make_ctx(guild=None)
        workspace = LayeredContextWorkspace(
            ctx, layered_workspace=store, cog=MagicMock()
        )
        assert await workspace.is_member(10**16 + 42) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_is_member_fetches_observed_by_from_inat_api():
    """The member badge authority is the iNat project, fetched on demand.

    Regression: the old callback read `projects_cache` off the bot's
    pyinaturalist client (which has no such attribute), so `a.me` never
    showed the member badge even when the DB was correct.
    """

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        await seed_member_event(store)
        ctx = member_ctx()
        cog = member_cog()
        workspace = LayeredContextWorkspace(ctx, layered_workspace=store, cog=cog)

        assert await workspace.is_member(MEMBER_DISCORD_ID) is True
        cog.api.get_projects.assert_awaited_once_with(MEMBER_EVENT_PROJECT_ID)
        ctx.guild.get_member.assert_called_once_with(MEMBER_DISCORD_ID)
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_is_member_false_without_inat_api():
    """Without an iNat authority callback the check fails closed."""

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        await seed_member_event(store)
        cog = MagicMock()
        cog.api = None
        workspace = LayeredContextWorkspace(
            member_ctx(), layered_workspace=store, cog=cog
        )
        assert await workspace.is_member(MEMBER_DISCORD_ID) is False
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_is_member_false_when_project_lookup_fails():
    """An iNat lookup failure removes the badge without raising."""

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        await seed_member_event(store)
        cog = member_cog(error=LookupError("iNat not responding"))
        workspace = LayeredContextWorkspace(
            member_ctx(), layered_workspace=store, cog=cog
        )
        assert await workspace.is_member(MEMBER_DISCORD_ID) is False
        member_event_kwargs = await workspace.member_event_profile_kwargs()
        assert member_event_kwargs["member_event_abbrev"] == "ever"
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_manage_places_grants_full_member():
    """Full members may write shared place/project aliases."""

    from inatcog.checks import _can_manage

    store = LayeredWorkspace.from_paths(":memory:")
    try:
        await seed_member_event(store)
        ctx = member_ctx()
        cog = member_cog()
        # The cog holder carries no command context, like the real cog.
        cog.workspace = LayeredContextWorkspace(None, cog=cog, layered_workspace=store)
        ctx.bot.get_cog.return_value = cog
        ctx.bot.is_owner = AsyncMock(return_value=False)
        ctx.bot.is_admin = AsyncMock(return_value=False)
        ctx.guild.owner = MagicMock()

        assert await _can_manage(ctx, "places", dm_allowed=False) is True
        # User management stays role-gated, even for full members.
        assert await _can_manage(ctx, "users", dm_allowed=False) is None
    finally:
        store.close()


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
    workspace.project_observed_by_ids = AsyncMock(return_value=[545640])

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
    # The embed hands core a working iNat authority callback, not the
    # (nonexistent) pyinaturalist project cache.
    observed_by = mock_build.await_args.kwargs["project_observed_by_ids"]
    assert await observed_by(48611) == [545640]
