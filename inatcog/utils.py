"""Utilities module."""

import asyncio
from contextlib import asynccontextmanager
import functools
from time import time
from typing import Optional, Union

import discord
from dronefly.core.models.user import User as DroneflyUser
from redbot.core import commands

from .constants import COG_NAME, HUB_SERVERS
from .partials import PartialContext

COG_TO_CORE_USER_KEY = {
    "inat_user_id": "inat_user_id",
    "home": "inat_place_id",
    "lang": "inat_lang",
}
COG_HAS_USER_DEFAULTS = ["home"]


def cache_busting_id():
    """A unique id suitable to bust Discord's cache of a URL unfurl.

    Append this string to any URL that Discord previews as an embed (an "unfurl" in
    Discord parlance) to bust the cache.

    The Discord URL unfurl is reported here to be cached "up to 30 minutes":
    https://github.com/discord/discord-api-docs/issues/1663#issuecomment-632970964

    Since that would be 4 digits, we're generous and generate IDs from 0 through 9999,
    so should work to bust their cache for roughly 2.78 hours.
    """
    return str(int(time() % 10000)).zfill(4)


def use_client(coro_or_command):
    is_command = isinstance(coro_or_command, commands.Command)
    if not is_command and not asyncio.iscoroutinefunction(coro_or_command):
        raise TypeError(
            "@use_client can only be used on commands or `async def` functions"
        )

    coro = coro_or_command.callback if is_command else coro_or_command

    @functools.wraps(coro)
    async def wrapped(*args, **kwargs):
        context: Union[commands.Context, PartialContext] = None
        cog: commands.Cog = None

        for arg in args:
            if isinstance(arg, commands.Context) or isinstance(arg, PartialContext):
                context = arg
                cog = get_cog(context)
                break
        async with cog.inat_client.set_ctx_from_user(context) as inat_client:
            context.inat_client = inat_client
            await coro(*args, **kwargs)

    if not is_command:
        return wrapped
    else:
        wrapped.__module__ = coro_or_command.callback.__module__
        coro_or_command.callback = wrapped
        return coro_or_command


def get_cog(cog_or_ctx=Union[commands.Cog, commands.Context]) -> commands.Cog:
    bot_attr = getattr(cog_or_ctx, "bot", None)
    cog = cog_or_ctx.bot.get_cog(COG_NAME) if bot_attr else cog_or_ctx
    if not cog:
        # Something is seriously wrong if we ever get here:
        raise discord.BadArugment(f"Cog not found: {COG_NAME}")
    return cog


async def get_valid_user_config(
    cog_or_ctx: Union[commands.Cog, commands.Context],
    user: Union[discord.Member, discord.User],
    anywhere: bool = True,
):
    """Return iNat user config if known in this server.

    Note 1: Even if the user is known in another guild, they are not considered
    known anywhere until they permit it with `,user set known True`. This setting
    is ignored if anywhere=False (e.g. permission checks).

    Note 2: A user may be registered to a certain user id#, but the id# is
    invalid (e.g. account deleted). If that is the case, they'll still have
    access to functions that only require that their user ID be known to the
    bot!
    """
    cog = get_cog(cog_or_ctx)
    user_config = cog.config.user(user)
    inat_user_id = await user_config.inat_user_id()
    if not inat_user_id:
        known_here = False
    else:
        known_in = await user_config.known_in()
        if isinstance(user, discord.Member):
            known_here = user.guild.id in known_in
            if anywhere and not known_here:
                known_here = bool(await user_config.known_all())
        else:
            # always known in DM so long as `,user add` has been performed anywhere
            known_here = bool(known_in)
    if not known_here:
        where = "" if anywhere else " in this server"
        raise LookupError(f"iNat user not known{where}.")
    return user_config


async def has_valid_user_config(
    cog_or_ctx: Union[commands.Cog, commands.Context],
    user: Union[discord.Member, discord.User],
    anywhere: bool = True,
):
    """Check if user is known in the specified scope.

    See Note 2 on get_valid_user_config() for how validity is determined (i.e.
    the config is considered valid even if the iNat account isn't)."""
    try:
        await get_valid_user_config(cog_or_ctx, user, anywhere)
    except LookupError:
        return False
    return True


@asynccontextmanager
async def valid_user_config(
    cog_or_ctx: Union[commands.Cog, commands.Context],
    user: Union[discord.Member, discord.User],
    anywhere: bool = True,
):
    user_config = None
    try:
        user_config = await get_valid_user_config(cog_or_ctx, user, anywhere)
    except LookupError:
        pass
    yield user_config


async def get_dronefly_user_defaults(
    ctx: commands.Context,
    user: Optional[Union[discord.Member, discord.User]] = None,
    anywhere: bool = True,
) -> dict:
    """Return the user's Dronefly defaults.

    Each default setting is supplied from the most specific config in the
    current scope that has one defined: first, the user's own config, then
    the guild config, and finally the global config.

    1. **User default:** Selected if the user is known either in the
      guild scope (`anywhere=False`) or globally (`anywhere=True`) and
      their user config defines a default for the setting.
    2. **Guild/home server default:** Selected when in a guild, or the user
      has `home_server` set to a guild and the guild config defines a
      default for the setting.
    3. **Global default:** Any default not already supplied by the user or
      guild config will fall back to the global default if defined.
    """
    _user = user or ctx.author
    try:
        user_config = await get_valid_user_config(ctx, _user, anywhere)
        user_config_dict = await user_config.all()
    except LookupError:
        user_config_dict = None
    cog = get_cog(ctx)
    guild = ctx.guild or await get_home_server(cog, _user)
    global_config = cog.config
    guild_config = cog.config.guild(guild) if guild else None

    # Not all defaults are defined in all scopes. Retrieve
    # all applicable defaults and map them to DroneflyUser params.
    dronefly_user_params = {}
    for cog_key, core_key in COG_TO_CORE_USER_KEY.items():
        value = None
        if user_config_dict:
            value = user_config_dict.get(cog_key)
        if value is None and cog_key in COG_HAS_USER_DEFAULTS:
            if guild_config:
                value = await guild_config.get_attr(cog_key)()
            if value is None:
                value = await global_config.get_attr(cog_key)()
        dronefly_user_params[core_key] = value
    return dronefly_user_params


async def get_dronefly_user(
    ctx: commands.Context,
    user: Optional[Union[discord.Member, discord.User]] = None,
    anywhere: bool = True,
) -> DroneflyUser:
    """Get a Dronefly user with defaults supplied from the current context."""
    discord_user_id = user.id if user else ctx.author.id
    dronefly_user_defaults = await get_dronefly_user_defaults(ctx, user, anywhere)
    return DroneflyUser(discord_user_id, **dronefly_user_defaults)


async def get_home(
    ctx: commands.Context,
    user: Optional[Union[discord.Member, discord.User]] = None,
    anywhere: bool = True,
) -> dict:
    """Get configured home place for user."""
    dronefly_user_defaults = await get_dronefly_user_defaults(ctx, user, anywhere)
    return dronefly_user_defaults.get(COG_TO_CORE_USER_KEY["home"])


async def get_lang(
    ctx: commands.Context,
    user: Optional[Union[discord.Member, discord.User]] = None,
    anywhere: bool = True,
) -> dict:
    """Get configured preferred language for user."""
    dronefly_user_defaults = await get_dronefly_user_defaults(ctx, user, anywhere)
    return dronefly_user_defaults.get(COG_TO_CORE_USER_KEY["lang"])


async def get_home_server(
    cog: commands.Cog,
    user: Union[discord.Member, discord.User],
) -> discord.Guild:
    guild = None
    try:
        user_config = await get_valid_user_config(cog, user, anywhere=True)
        server_id = await user_config.server()
        guild = next(
            (server for server in cog.bot.guilds if server.id == server_id),
            None,
        )
    except LookupError:
        pass
    return guild


async def get_hub_server(
    cog: commands.Cog,
    guild: discord.Guild,
) -> discord.Guild:
    if guild.id in HUB_SERVERS:
        return None

    hub_server = None
    guild_config = cog.config.guild(guild)
    if guild_config:
        server_id = await guild_config.server()
        hub_server = next(
            (server for server in cog.bot.guilds if server.id == server_id),
            None,
        )
    return hub_server


async def find_guild_member_by_inat_id(
    cog_or_ctx: Union[commands.Cog, commands.Context],
    guild: Optional[discord.Guild],
    inat_user_id: int,
) -> Optional[discord.Member]:
    """Return the guild Member linked to `inat_user_id` if visible in `guild`."""
    if not guild:
        return None
    cog = get_cog(cog_or_ctx)
    all_users = await cog.config.all_users()
    for discord_id, data in all_users.items():
        if data.get("inat_user_id") != inat_user_id:
            continue
        member = guild.get_member(int(discord_id))
        if not member:
            continue
        known_in = data.get("known_in") or []
        known_all = bool(data.get("known_all"))
        if guild.id in known_in or known_all:
            return member
    return None
