"""Tests for the link command's forwarding to the taxon command."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from inatcog.commands.obs import CommandsObs

TAXON_URL = "https://www.inaturalist.org/taxa/52527"


@pytest.mark.asyncio(loop_scope="session")
async def test_link_forwards_taxon_url_as_taxon_argument():
    # `link` is a hybrid command, so a slash invocation reaches the taxon
    # command with an interaction context. The taxon command then parses the
    # taxon and query arguments separately: the id must be the taxon argument,
    # or the taxon argument is empty and the command raises EmptyArgument.
    taxon_command = AsyncMock()
    cog = SimpleNamespace(bot=SimpleNamespace(get_command=lambda name: taxon_command))
    ctx = MagicMock()
    ctx.interaction = MagicMock()

    await CommandsObs.link.callback.__wrapped__(cog, ctx, query=TAXON_URL)

    taxon_command.assert_awaited_once_with(ctx, taxon="52527")
