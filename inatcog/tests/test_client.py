"""Client context workspace resolution for listener and command contexts.

Regression (2026-12-28): a taxon display created by the `dot_taxon` listener
answered its user button with "Your iNat account is not known here."
`dot_taxon` (like `autoobs` and the reaction handlers) builds a
`PartialContext`, which has no `.cog`. Without a cog, `get_dronefly_ctx`
built a `LayeredContextWorkspace` with no shared store, so it opened the
standalone DB (`~/.local/share/dronefly-core/workspace.db`) on first use
instead of the cog's instance DB, and the bot's known users were not found.
Command displays worked because a Red `commands.Context` carries `.cog`.
"""

import asyncio
from unittest.mock import MagicMock

import discord
import pytest

from inatcog.client import iNatClient
from inatcog.partials import PartialContext
from inatcog.store import WorkspaceConfig
from inatcog.tests.conftest import (
    GUILD_ID,
    MEMBER_DISCORD_ID,
    MEMBER_INAT_ID,
    make_member,
)
from inatcog.workspace import LayeredContextWorkspace


def make_dot_taxon_context(store):
    """Build the pieces a `dot_taxon` listener creates for its menu context."""

    guild = MagicMock(spec=discord.Guild)
    guild.id = GUILD_ID
    member = make_member(MEMBER_DISCORD_ID, guild)
    guild.get_member.side_effect = lambda discord_id: (
        member if discord_id == MEMBER_DISCORD_ID else None
    )
    cog = MagicMock()
    config = WorkspaceConfig(store)
    config.register_global(home=97394, schema_version=4)
    config.register_guild(
        home=97394, server=None, places={}, projects={}, event_projects={}
    )
    config.register_channel(autoobs=None, autoobs_preview=None, dot_taxon=None)
    config.register_member(auto_respond=None)
    config.register_user(
        home=None, inat_user_id=None, known_in=[], known_all=False, lang=None
    )
    cog.config = config
    cog.workspace = LayeredContextWorkspace(None, cog=cog, layered_workspace=store)
    bot = MagicMock()
    bot.get_cog.return_value = cog
    bot.get_user.return_value = member
    ctx = PartialContext(
        bot, guild, MagicMock(), member, MagicMock(), "msg dot_taxon", None
    )
    return ctx, member


async def seed_known_user(store):
    user_key = ("user", str(MEMBER_DISCORD_ID))
    await store.get_or_create_scope(user_key)
    await store.upsert_user_profile(
        user_key, inat_user_id=MEMBER_INAT_ID, known_all=True
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_dot_taxon_context_shares_cog_workspace(layered_store):
    store = layered_store
    try:
        await seed_known_user(store)
        ctx, member = make_dot_taxon_context(store)

        client = iNatClient(loop=asyncio.get_running_loop(), creds={"refresh": True})
        async with client.set_ctx_from_user(ctx) as scoped_client:
            workspace = scoped_client.ctx.workspace
            assert workspace.layered_workspace is store
            # What TaxonMenu.interaction_check asks when the user button is pressed.
            assert await workspace.user_id(member) == MEMBER_INAT_ID
    finally:
        store.close()
