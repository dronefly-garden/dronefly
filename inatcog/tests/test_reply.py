"""Tests for reply-based query conversion."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest

from inatcog.converters.reply import parse_combined_query


def taxon_display_embed():
    """A bot taxon display for Aves, scoped to a place."""
    return discord.Embed(
        title="Class Aves (Birds)",
        url="https://www.inaturalist.org/observations?place_id=6712&taxon_id=3",
    )


def make_ctx(interaction=True, replied_display=None):
    """A command context whose message is, optionally, a reply to a display."""
    reference = None
    if replied_display is not None:
        replied_message = SimpleNamespace(
            author=SimpleNamespace(bot=True),
            embeds=[replied_display],
            content="",
        )
        reference = SimpleNamespace(cached_message=replied_message, message_id=1)
    ctx = MagicMock()
    ctx.interaction = MagicMock() if interaction else None
    ctx.message = SimpleNamespace(reference=reference)
    return ctx


@pytest.mark.asyncio(loop_scope="session")
async def test_message_command_uses_replied_display():
    # Replying to a taxon display is how `taxon list` drills down: the reply
    # supplies the taxon (and the query) when the command has no arguments.
    ctx = make_ctx(interaction=False, replied_display=taxon_display_embed())

    query = await parse_combined_query(ctx, "", "")

    assert str(query.main.taxon_id) == "3"
    assert str(query.place) == "6712"


@pytest.mark.asyncio(loop_scope="session")
async def test_interaction_command_ignores_replied_display():
    # A menu opened by replying to a display (`taxon list` chained off a taxon
    # display) re-invokes the taxon command with a copy of that message's
    # context. Pressing its show button must display the selected taxon with
    # no part of the replied-to display's query.
    ctx = make_ctx(interaction=True, replied_display=taxon_display_embed())

    query = await parse_combined_query(ctx, "52527", "")

    assert str(query.main.taxon_id) == "52527"
    assert not query.place
