from contextlib import asynccontextmanager
from copy import copy
from functools import partial
from typing import Optional, Union

import asyncio
import discord
from dronefly.core.clients.inat import iNatClient as CoreiNatClient
from dronefly.core.models import Context as DroneflyContext
from redbot.core import commands

from .workspace import LayeredContextWorkspace
from .utils import get_cog, get_dronefly_user


def asyncify(self, method):
    async def async_wrapper(*args, **kwargs):
        future = self.loop.run_in_executor(None, partial(method, *args, **kwargs))
        try:
            return await asyncio.wait_for(future, timeout=20)
        except TimeoutError:
            raise LookupError("iNaturalist API request timed out")

    return async_wrapper


async def get_dronefly_ctx(
    red_ctx: commands.Context,
    user: Optional[Union[discord.Member, discord.User]] = None,
    anywhere=True,
    *,
    cog=None,
):
    """Build a Dronefly context backed by the writable workspace DB."""

    discord_user = user or red_ctx.author
    if cog is None:
        # Listener and context-menu contexts (`PartialContext`) carry no
        # `.cog`, unlike a Red command context. Resolve the loaded cog so the
        # workspace shares its instance store instead of falling back to the
        # standalone DB, which does not hold the bot's users.
        cog = get_cog(red_ctx)
    dronefly_user = await get_dronefly_user(red_ctx, discord_user, anywhere=anywhere)
    # Share the cog's single LayeredWorkspace; never open a new connection.
    if cog is not None and getattr(cog, "workspace", None) is not None:
        workspace = cog.workspace
        # Cog workspace is a LayeredContextWorkspace sharing the store.
        if hasattr(workspace, "build_child"):
            child = workspace.build_child(discord_user, ctx=red_ctx)
            return DroneflyContext(author=dronefly_user, workspace=child)
    return DroneflyContext(
        author=dronefly_user,
        workspace=LayeredContextWorkspace(
            red_ctx,
            discord_user,
            cog=cog,
            layered_workspace=(
                getattr(cog, "workspace", None) and cog.workspace.layered_workspace
            ),
        ),
    )


class iNatClient(CoreiNatClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ctx = None
        self.red_ctx = None

        self.projects.add_users = asyncify(self, self.projects.add_users)
        self.projects.delete_users = asyncify(self, self.projects.delete_users)

    @asynccontextmanager
    async def set_ctx_from_user(
        self,
        red_ctx: commands.Context,
        author: Optional[Union[discord.Member, discord.User]] = None,
        dronefly_ctx: Optional[DroneflyContext] = None,
        *,
        cog=None,
    ):
        """A client with both Red and Dronefly command contexts."""
        client = copy(self)
        client.red_ctx = red_ctx
        if cog is not None:
            client.cog = cog
        ctx_cog = cog or getattr(red_ctx, "cog", None) or getattr(client, "cog", None)
        client.ctx = dronefly_ctx or await get_dronefly_ctx(
            red_ctx, author or red_ctx.author, cog=ctx_cog
        )
        yield client
