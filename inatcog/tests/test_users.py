"""Test the DB-backed workspace membership and embed badge paths."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pyinaturalist.models import User as INatUser

from dronefly.core.formatters.generic import DEFAULT_MASTER_PROJECT_EMOJI
from dronefly.core.models.stats import ProjectUserStats, StatCount, UserProfile
from dronefly.core.models.workspace import LayeredWorkspace
from inatcog.tests.conftest import (
    MEMBER_DISCORD_ID,
    MEMBER_EVENT_PROJECT_ID,
    make_ctx,
    member_cog,
    member_ctx,
    seed_member_event,
)
from inatcog.workspace import LayeredContextWorkspace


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
