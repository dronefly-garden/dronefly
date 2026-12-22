"""Module for user command group."""

import asyncio
import contextlib
from datetime import datetime
import re
from typing import Optional, Union

import discord
from discord.ext.commands import MemberConverter as DiscordMemberConverter, CommandError
from dronefly.core.formatters import (
    format_user_name,
    format_user_url,
)
from dronefly.core.models.project import UserProject
from dronefly.core.parsers.url import PAT_USER_LINK
from dronefly.core.query import build_user_profile, parse_user_reference
from dronefly.discord.embeds import make_embed
from dronefly.discord.members import (
    EventFilterError,
    MembershipReporter,
    event_info,
    resolve_event_filters,
)
from dronefly.discord.settings import (
    USER_SETTINGS_NAMES,
    build_settings,
    format_user_settings,
)
from dronefly.discord.users import make_user_embed
from pyinaturalist.models import User
from redbot.core import checks, commands
from redbot.core.commands import BadArgument
from redbot.core.utils.menus import menu, DEFAULT_CONTROLS
from redbot.core.utils.predicates import MessagePredicate

from ..checks import can_manage_users, known_inat_user
from ..common import DEQUOTE, grouper
from ..converters.base import (
    MemberConverter,
    NaturalQueryConverter,
)
from ..embeds.common import apologize
from ..embeds.inat import INatEmbeds
from ..interfaces import MixinMeta
from ..users import get_inat_user
from ..utils import cache_busting_id, get_valid_user_config, use_client

from ..utils import find_guild_member_by_inat_id
from ..workspace import LayeredContextWorkspace


class CommandsUser(INatEmbeds, MixinMeta):
    """Mixin providing user command group."""

    async def _build_lookup_workspace(
        self,
        ctx,
        member: Optional[discord.Member],
    ) -> LayeredContextWorkspace:
        """Build a DB-backed workspace scoped to the queried user/guild.

        Shares the cog's single LayeredWorkspace; the old Red
        ``event_projects`` fallback was dead code because
        ``get_event_projects`` is overridden.
        """
        target_discord_user = member or ctx.author
        cog_holder = getattr(self, "workspace", None)
        if cog_holder is not None and hasattr(cog_holder, "build_child"):
            holder = cog_holder
            # build_child resolves to the command context; pass the reply
            # user explicitly.
            return holder.build_child(target_discord_user, ctx=ctx)
        return LayeredContextWorkspace(
            ctx,
            discord_user=target_discord_user,
        )

    async def make_user_embed(
        self,
        ctx,
        member: Optional[discord.Member],
        inat_user,
        workspace: LayeredContextWorkspace,
        *,
        user_ref: Optional[Union[str, int]] = None,
    ):
        """Make an embed for user including user stats via UserFormatter."""
        member_event_kwargs = await workspace.member_event_profile_kwargs()

        discord_guild_member = None
        project_observed_by_ids = None
        guild = getattr(ctx, "guild", None) if ctx else None
        client = getattr(ctx, "inat_client", None) if ctx else None
        if guild is not None:
            discord_guild_member = guild.get_member
        if client is not None:

            async def _observed_by_ids(project_id: int) -> list[int]:
                # Use cached iNat projects; event join/leave refresh the cache
                # so this stays current without a second fetch.
                projects_by_id = getattr(client, "projects_cache", {}) or {}
                record = projects_by_id.get(project_id) or projects_by_id.get(
                    str(project_id)
                )
                if not record or not record.get("results"):
                    return []
                from dronefly.core.models.project import UserProject

                return UserProject.from_json(record["results"][0]).observed_by_ids()

            project_observed_by_ids = _observed_by_ids

        profile = await build_user_profile(
            client,
            inat_user,
            workspace,
            user_ref=user_ref,
            discord_guild_member=discord_guild_member,
            project_observed_by_ids=project_observed_by_ids,
            **member_event_kwargs,
        )
        return make_user_embed(
            profile, description_prefix=f"{member.mention} is " if member else ""
        )

    @commands.hybrid_group(aliases=["who"], fallback="show")
    @checks.bot_has_permissions(embed_links=True)
    @use_client
    async def user(self, ctx, *, who: Optional[str] = None):
        """Show user if their iNat id is known.

        `Aliases: [p]me, [p]who`

        Matches a server member (by mention, Discord ID, username, or nickname)
        or an iNaturalist user (by numeric user ID or login name).

        First characters of the nickname or username are matched provided that user is cached by the server (e.g. if they were recently active).
        Otherwise, the nickname or username must be exact.

        Examples:

        `[p]me`
          Matches yourself.

        Assuming a user is on the server with nickname `benarmstrong` and username `syntheticbee`:

        `[p]user syntheticbee`
          Exactly matches the username `syntheticbee` even if not recently active.
        `[p]user ben`
          May match syntheticbee by their nickname if they spoke recently.
        `[p]user syn`
          May match syntheticbee by their username if they spoke recently.
        `[p]user benarmstrong`
          Matches the iNaturalist user `benarmstrong` directly.

        If the server has defined any event_projects, then observations, species, & leaf taxa stats for each project are shown.
        Leaf taxa are explained here:
        https://www.inaturalist.org/pages/how_inaturalist_counts_taxa
        """  # noqa: E501
        error_msg = None
        async with ctx.typing():
            try:
                probe_workspace = LayeredContextWorkspace(ctx)
                # Shared me/empty/`#<id>`/iNat login-or-id normalization; Discord
                # member resolution remains frontend-specific.
                reference = parse_user_reference(who)
                inat_ref, member = await probe_workspace.resolve_user_context(
                    reference.resolver_value, anywhere=True
                )

                inat_user = await get_inat_user(ctx, str(inat_ref))
                if member is None and ctx.guild:
                    member = await find_guild_member_by_inat_id(
                        self, ctx.guild, inat_user.id
                    )

                workspace = await self._build_lookup_workspace(ctx, member)
                user_ref = member.id if member is not None else None
                embed = await self.make_user_embed(
                    ctx,
                    member,
                    inat_user,
                    workspace,
                    user_ref=user_ref,
                )
                await ctx.send(embed=embed)
            except LookupError as err:
                error_msg = str(err)
        if error_msg:
            await apologize(ctx, error_msg)

    @user.command(name="me")
    @checks.bot_has_permissions(embed_links=True)
    async def user_me(self, ctx):  # pylint: disable=invalid-name
        """Show your iNat info & stats for this server."""
        await self.user(ctx)

    @user.command(name="add_id")
    @checks.is_owner()
    async def user_add_id(self, ctx, discord_user_id: int, inat_user_id: int):
        """Add user by Discord id# and iNat id# regardless of membership in any server.

        - Only use this if the user config was removed in error and you need to add them back.
        - No validation is performed on arguments other than to ensure they are type int.
        """
        config = self.config.user_from_id(discord_user_id)
        known_in = await config.known_in()
        guild_id = ctx.guild.id if ctx.guild else 0
        if guild_id != 0 and guild_id not in known_in:
            known_in.append(guild_id)
            await config.known_in.set(known_in)
        await config.inat_user_id.set(inat_user_id)
        await ctx.send(
            f"<@{discord_user_id}> is added as "
            f"[{inat_user_id}](https://www.inaturalist.org/people/{inat_user_id})."
        )

    @user.command(name="add")
    @can_manage_users()
    async def user_add(self, ctx, discord_user: str, inat_user: str):
        """Add user in this server, or `me` to add yourself.

        `discord_user`
        - `me`, Discord user mention, ID, username, or nickname.
        - You can only add yourself in DM.
        - Username and nickname must be enclosed in double quotes if they contain blanks, so a mention or ID is easier.
        - Turn on `Developer Mode` in your Discord user settings to enable `Copy ID` when right-clicking/long-pressing a user's PFP.
          Depending on your platform, the setting is in `Behavior` or `Appearance > Advanced`.

        `inat_user`
        - iNat login id or iNat user profile URL
        """  # noqa: E501
        if discord_user == "me":
            if ctx.guild:
                await ctx.send(
                    f"`{ctx.clean_prefix}user add me` is only supported in DM with the bot.\n"
                    "To be added in this server, a mod must add you by your Discord username."
                )
                return
            discord_user = ctx.author
        else:
            if not ctx.guild:
                await ctx.send(
                    f"Add yourself with `{ctx.clean_prefix}user add me`.\n"
                    "Other users cannot be added in DM."
                )
                return
            try:
                ctx_member = await DiscordMemberConverter().convert(ctx, discord_user)
                discord_user = ctx_member
            except (BadArgument, CommandError):
                await ctx.send("Invalid or unknown Discord member.")
                return
        config = self.config.user(discord_user)

        inat_user_id = await config.inat_user_id()
        known_in = await config.known_in()
        guild_id = ctx.guild.id if ctx.guild else 0
        if inat_user_id and guild_id in known_in:
            await ctx.send("iNat user already added.")
            return

        mat_link = re.search(PAT_USER_LINK, inat_user)
        match = mat_link and (mat_link["user_id"] or mat_link["login"])
        if match:
            user_query = match
        else:
            user_query = inat_user

        user = None
        try:
            response = await self.api.get_users(user_query, refresh_cache=True)
        except LookupError:
            pass
        if response and response["results"]:
            user = User.from_json(response["results"][0])
            mat_login = user_query.lower()
            mat_id = int(user_query) if user_query.isnumeric() else None
            if not ((user.login == mat_login) or (user.id == mat_id)):
                user = None

        if not user:
            await ctx.send("iNat user not found.")
            return

        # We don't support registering one Discord user on different servers
        # to different iNat user IDs! Corrective action is: bot owner removes
        # the user (will be removed from all guilds) before they can be added
        # under the new iNat ID.
        if inat_user_id:
            if inat_user_id != user.id:
                await ctx.send(
                    "New iNat user id for user! Registration under old id must be removed first."
                )
                return
        else:
            await config.inat_user_id.set(user.id)

        known_in.append(guild_id)
        await config.known_in.set(known_in)

        await ctx.send(
            f"{discord_user.display_name} is added as {format_user_name(user)}."
        )

    @staticmethod
    async def _user_clear(ctx, config):
        # Removal from last server removes all traces of the user:
        await config.inat_user_id.clear()
        await config.known_all.clear()
        await config.known_in.clear()
        await ctx.send("iNat user completely removed.")

    @user.command(name="remove")
    @can_manage_users()
    async def user_remove(self, ctx, discord_user: str):
        """Remove user in this server, or `me` to remove yourself.

        `discord_user`
        - `me`, Discord user mention, ID, username, or nickname.
        - You can only remove yourself in DM.
        - enclose in double-quotes if it contains blanks
        - for this reason, a mention is easier
        """

        if discord_user == "me":
            if ctx.guild:
                await ctx.send(
                    f"`{ctx.clean_prefix}user remove me` is only supported in DM with the bot.\n"
                    "To be removed in this server, a mod must remove you by your Discord username."
                )
                return
            discord_user = ctx.author
        else:
            if not ctx.guild:
                await ctx.send(
                    f"Remove yourself with `{ctx.clean_prefix}user remove me`.\n"
                    "Other users cannot be added or removed in DM."
                )
                return
            try:
                ctx_member = await DiscordMemberConverter().convert(ctx, discord_user)
                discord_user = ctx_member
            except (BadArgument, CommandError):
                await ctx.send("Invalid or unknown Discord member.")
                return
        config = self.config.user(discord_user)
        inat_user_id = await config.inat_user_id()
        known_in = await config.known_in()
        known_all = await config.known_all()
        # User can only be removed from servers where they were added unless
        # in a DM (special value 0).
        guild_id = ctx.guild.id if ctx.guild else 0
        if not inat_user_id or not (known_all or guild_id in known_in):
            await ctx.send("iNat user not known.")
            return

        # DMs are a special case:
        if not guild_id:
            query = await ctx.send(
                "This action is irrevocable and will remove all your settings"
                " including on any servers where you may have been added.\n\n"
                "If you really want to remove yourself completely, type:\n"
                "  `I understand`"
            )
            try:
                response = await self.bot.wait_for(
                    "message_without_command",
                    check=MessagePredicate.same_context(
                        channel=ctx.channel, user=ctx.author
                    ),
                    timeout=30,
                )
            except asyncio.TimeoutError:
                with contextlib.suppress(discord.HTTPException):
                    await query.delete()
                    return
            if response.content.lower() == "i understand":
                await self._user_clear(ctx, config)
            return

        if known_in:
            if guild_id in known_in:
                known_in.remove(guild_id)
                await config.known_in.set(known_in)
                if known_in:
                    await ctx.send("iNat user removed from this server.")
                else:
                    # Removal from last server removes all traces of the user:
                    # - note: if they added themself via DM, only they can
                    #   completely remove themself because "server" 0 will
                    #   be in their DM
                    await self._user_clear(ctx, config)
            elif known_all:
                await ctx.send(
                    "iNat user was added on another server or in DM and can only be removed there."
                )

    async def user_show_settings(self, ctx, config, setting: str = "all"):
        """iNat user settings."""
        if setting != "all" and setting not in USER_SETTINGS_NAMES:
            await ctx.send(f"Unknown setting: {setting}")
            return

        settings = build_settings(
            known_all=await config.known_all(),
            server=await config.server(),
            home=await config.home(),
            lang=await config.lang(),
        )

        guild = ctx.guild
        home_server = None
        home_server_name = "none"
        server_id = settings["server"]
        if setting in ["all", "server"]:
            if server_id:
                guilds = ctx.author.mutual_guilds if guild else ctx.bot.guilds
                home_server = next(
                    (server for server in guilds if server.id == server_id), None
                )
                if home_server:
                    home_server_name = home_server.name
                else:
                    home_server_name = f"Unknown Discord server #{server_id}"
                if not guild and home_server:
                    # If in a DM and the user has a home server set, use it to
                    # look up the `home` place setting below.
                    guild = home_server

        home_place = None
        if setting in ["all", "home"]:
            home_id = settings["home"]
            if home_id:
                try:
                    home = await self.place_table.get_place(guild, home_id)
                    home_place = {"display_name": home.display_name, "url": home.url}
                except LookupError:
                    home_place = None

        for line in format_user_settings(
            settings,
            setting=setting,
            home_server_name=home_server_name,
            home_place=home_place,
        ):
            await ctx.send(line)

    @user.command(name="remove_all")
    @checks.is_owner()
    async def user_remove_all(self, ctx, discord_user: discord.User):
        """Remove a user's settings for all servers."""
        config = self.config.user(discord_user)
        query = await ctx.send(
            "This action is irrevocable and will remove all of this user's"
            " settings on all servers. Only do this if the user requested it.\n"
            "Settings removal does not prevent the user from later being re-added"
            " or from accessing other bot functions. To do that, ban them with"
            f" `{ctx.clean_prefix}userlocalblocklist add`.\n\n"
            f"If you really want to remove {discord_user.mention} completely, type:\n"
            "  `I understand`"
        )
        try:
            response = await self.bot.wait_for(
                "message_without_command",
                check=MessagePredicate.same_context(
                    channel=ctx.channel, user=ctx.author
                ),
                timeout=30,
            )
        except asyncio.TimeoutError:
            with contextlib.suppress(discord.HTTPException):
                await query.delete()
                return
        if response and response.content.lower() == "i understand":
            await self._user_clear(ctx, config)
        return

    @user.group(name="set", invoke_without_command=True)
    @known_inat_user()
    async def user_set(self, ctx, arg: str = None):
        """Show or set your iNat user settings.

        `[p]user set` shows all settings
        `[p]user set [name]` shows the named setting
        `[p]user set [name] [value]` set value of the named setting
        """
        if arg:
            await ctx.send(f"Unknown setting: {arg}")
            return
        try:
            config = await get_valid_user_config(self, ctx.author, anywhere=True)
        except LookupError as err:
            await ctx.send(err)
            return

        await self.user_show_settings(ctx, config)

    @user_set.command(name="server")
    @known_inat_user()
    async def user_set_server(self, ctx, *, value: str = None):
        """Set a Discord server as your home server.

        `[p]user set server` show your home Discord server
        `[p]user set server clear` clear your Discord home server
        `[p]user set server this` set this server as your Discord home server
        `[p]user set server [id]` set the Discord home server using its Server ID#

        Where [id] is a Discord Server ID. See:

        https://support.discord.com/hc/en-us/search?query=Find+my+server+ID

        The abbreviations saved on your home server with `,place add` and
        `,project add` can be used in commands that you DM to the bot so long
        as both you and the bot are members of that server.
        """
        try:
            config = await get_valid_user_config(self, ctx.author, anywhere=True)
        except LookupError as err:
            await ctx.send(err)
            return

        if value is not None:
            value = re.sub(DEQUOTE, r"\1", value)
            bot = self.bot.user.name
            if value.lower() in ["clear", "none", ""]:
                await config.server.clear()
                await ctx.send(
                    f"{bot} no longer has a home Discord server set for you."
                )
            else:
                try:
                    home_server = None
                    if value.lower() == "this":
                        if ctx.guild:
                            home_server = ctx.guild
                        else:
                            await ctx.send(
                                f"You must type `{ctx.clean_prefix}user set server this` in a "
                                "server channel."
                            )
                    else:
                        if ctx.guild:
                            guilds = ctx.author.mutual_guilds
                        else:
                            guilds = ctx.bot.guilds
                        server_id = int(value)
                        home_server = next(
                            (server for server in guilds if server.id == server_id),
                            None,
                        )
                        if not home_server:
                            await ctx.send(
                                f"Specify an ID for a server where both you and {bot} are members. "
                                f"Alternatively, type `{ctx.clean_prefix}user set server this` in "
                                "a channel on that server."
                            )
                    if home_server:
                        await config.server.set(home_server.id)
                        await ctx.send(
                            f"{bot} will use {home_server.name} as your Discord home server."
                        )
                except (LookupError, ValueError) as err:
                    await ctx.send(err)
                    return

        await self.user_show_settings(ctx, config, "server")

    @user_set.command(name="home")
    @known_inat_user()
    async def user_set_home(self, ctx, *, value: str = None):
        """Show or set your home iNat place.

        `[p]user set home` show your home place
        `[p]user set home clear` clear your home place
        `[p]user set home [place]` set your home place

        Set also: `[p]help user set lang`.
        """
        try:
            config = await get_valid_user_config(self, ctx.author, anywhere=True)
        except LookupError as err:
            await ctx.send(err)
            return

        if value is not None:
            value = re.sub(DEQUOTE, r"\1", value)
            bot = self.bot.user.name
            if value.lower() in ["clear", "none", ""]:
                await config.home.clear()
                await ctx.send(f"{bot} no longer has a home place set for you.")
            else:
                try:
                    home = await self.place_table.get_place(ctx.guild, value)
                    await config.home.set(home.id)
                    await ctx.send(
                        f"{bot} will use {home.display_name} as your home place."
                    )
                except LookupError as err:
                    await ctx.send(err)
                    return

        await self.user_show_settings(ctx, config, "home")

    @user_set.command(name="known")
    @known_inat_user()
    async def user_set_known(self, ctx, value: bool = None):
        """Show or set if your iNat user settings are known on other servers.

        `[p]user set known` show known on other servers (default: not known)
        `[p]user set known true` set known on other servers
        """
        try:
            config = await get_valid_user_config(self, ctx.author, anywhere=True)
        except LookupError as err:
            await ctx.send(err)
            return

        if value is not None:
            await config.known_all.set(value)

            bot = self.bot.user.name
            if value:
                await ctx.send(
                    f"{bot} will know your iNat settings when you join a server it is on."
                )
            else:
                await ctx.send(
                    f"{bot} will not know your iNat settings when you join a server it is on"
                    " until you have been added there."
                )

        await self.user_show_settings(ctx, config, "known")

    @user_set.command(name="lang")
    @known_inat_user()
    async def user_set_lang(self, ctx, *, lang: str = None):
        """Show or set your preferred language for common names.

        `[p]user set lang` show your preferred language for common names
        `[p]user set lang clear` clear your preferred language for common names
        `[p]user set lang [lang]` set your preferred language for common names

        It is recommended to only use this setting if the language of your home place is not your preferred language for common names.

        When set, the common name shown in bot displays will be the first name with a locale exactly equal to the `lang` value. If no matching name is found, then the preferred common name for your home place is used by default.

        Due to limitations of the API, the `lang` argument must be one of the locale abbreviations supported by iNaturalist, e.g. `en` for English, `de` for German, etc. Unfortunately, this means quite a number of minor languages that iNaturalist has translations for, but are not associated with a locale are not represented.

        See: `[p]help user set home`.
        """  # noqa: E501
        try:
            config = await get_valid_user_config(self, ctx.author, anywhere=True)
        except LookupError as err:
            await ctx.send(err)
            return

        if lang is not None:
            _lang = re.sub(DEQUOTE, r"\1", lang).lower()
            bot = self.bot.user.name
            if _lang in ["clear", "none", ""]:
                await config.lang.clear()
                await ctx.send(f"{bot} no longer has a preferred language set for you.")
            else:
                try:
                    if not re.search(r"^[a-z-]+$", lang):
                        raise LookupError(
                            "Language must contain only letters or a dash, "
                            "e.g. `en`, `de`, `zh`, `zh-CN`."
                        )
                    await config.lang.set(_lang)
                    await ctx.send(
                        f"{bot} will use `{_lang}` as your preferred language."
                    )
                except LookupError as err:
                    await ctx.send(err)
                    return

        await self.user_show_settings(ctx, config, "lang")

    async def _user_list_get_project(self, ctx, event_project_ids):
        responses = [
            await self.api.get_projects(prj_id, refresh_cache=True)
            for prj_id in event_project_ids
        ]
        projects = {
            response["results"][0]["id"]: UserProject.from_json(response["results"][0])
            for response in responses
            if response
        }
        return projects

    async def _fetch_inat_user(self, inat_user_id: int):
        """Return an iNat user by id, or None if unavailable."""
        try:
            user_json = await self.api.get_users(inat_user_id)
            results = user_json.get("results")
            if results:
                return User.from_json(results[0])
        except LookupError:
            pass
        return None

    @user.command(name="list")
    @can_manage_users()
    @checks.bot_has_permissions(embed_links=True, read_message_history=True)
    async def user_list(self, ctx, abbrev: str = None):
        """List members with known iNat ids on this server.

        The `abbrev` can be `active`, `inactive`, or an *event* abbreviation. The user list will only show known users with the associated role and/or in the event project. Discrepancies will be listed first.

        Note: If a user not known in the server holds an event role, or is added to an event project, those discrepancies won't be reported.

        See also: `[p]help inat set event`, `[p]help inat set active_role`, and `[p]help inat set inactive_role`.
        """  # noqa: E501
        if not ctx.guild:
            return

        config = self.config.guild(ctx.guild)
        event_projects = await config.event_projects()
        try:
            filters = await resolve_event_filters(
                ctx,
                abbrev,
                active_role_id=await config.active_role(),
                inactive_role_id=await config.inactive_role(),
                event_projects=event_projects,
            )
        except EventFilterError as err:
            await ctx.send(
                embed=make_embed(
                    title=f"Invalid abbreviation: {abbrev}", description=str(err)
                )
            )
            return

        error_msg = None
        pages = []
        async with ctx.typing():
            # If filter roles are given, names are partitioned into matching and
            # non-matching names, where "non-matching" is any discrepancy between
            # the role(s) assigned and the project they're in, or when a
            # non-server-member is in the specified event project.
            try:
                info = event_info(ctx.guild, abbrev, event_projects)
                projects = await self._user_list_get_project(
                    ctx, info.event_project_ids
                )
                all_users = await self.config.all_users()
                # Restrict event lists to users registered in this server, but
                # allow an unfiltered list to show also `known_all` users.
                anywhere = info.project_id in info.main_event_project_ids
                reporter = MembershipReporter(
                    guild=ctx.guild,
                    abbrev=abbrev,
                    event_projects=event_projects,
                    filters=filters,
                    info=info,
                    projects=projects,
                    all_users=all_users,
                    get_discord_user=self.bot.get_user,
                    fetch_inat_user=self._fetch_inat_user,
                    cached_inat_user_ids=set(self.api.users_cache),
                )
                member_pairs = self.user_table.get_member_pairs(
                    ctx.guild, all_users, anywhere
                )
                matching_names, non_matching_names = await reporter.match_members(
                    member_pairs
                )
                # Placing non matching names first allows an event manager to easily
                # spot and correct mismatches.
                pages = [
                    "\n".join(filter(None, names))
                    for names in grouper([*non_matching_names, *matching_names], 10)
                ]
            except LookupError as err:
                error_msg = str(err)

        if error_msg:
            await apologize(ctx, error_msg)
        elif pages:
            pages_len = len(pages)
            if abbrev in ["active", "inactive"]:
                list_name = f"{abbrev.capitalize()} known server members"
            elif abbrev:
                list_name = f"Membership report for event: {abbrev}"
            else:
                list_name = "Known server members"
            embeds = [
                make_embed(
                    title=f"{list_name} (page {index} of {pages_len})",
                    description=page,
                )
                for index, page in enumerate(pages, start=1)
            ]
            await menu(ctx, embeds, DEFAULT_CONTROLS)
        else:
            await apologize(ctx, "No known members matched.")

    @user.command(name="inatyear")
    @known_inat_user()
    @checks.bot_has_permissions(embed_links=True)
    async def user_inatyear(self, ctx, user: str = "me", year: int = None):
        """Display the URL for the user's iNat year graphs.

        Where `year` is a valid year on or after 1950, and `user` is a Discord user whose iNat profile is known to the bot.
        """  # noqa: E501

        this_year = datetime.today().year
        stats_year = this_year if year is None else year
        # 1950 experimentally determined (as of 2020-07-26) to be the floor year
        # as 1949 and earlier produces a 404 Error.
        if stats_year < 1950 or stats_year > this_year:
            await apologize(
                ctx,
                f"Sorry, iNat does not support stats for that year: `{stats_year}`",
            )
            return

        try:
            ctx_member = await MemberConverter.convert(ctx, user)
            member = ctx_member.member
            inat_user = await self.user_table.get_user(member)
        except (BadArgument, LookupError) as err:
            await ctx.send(err)
            return

        own_stats = member.id == ctx.author.id
        msgs = []
        if own_stats:
            msgs.append(
                "-# Note: If your stats are incomplete, press "
                "**Regenerate stats** at the bottom of your page:"
            )
        msgs.append(
            f"https://www.inaturalist.org/stats/{stats_year}/{inat_user.login}?{cache_busting_id()}"
        )
        await ctx.send("\n".join(msgs))

    @commands.command()
    async def iuser(self, ctx, *, login: str):
        """iNat user page for their login name.

        Examples:

        `[p]iuser kueda`
        """
        if not ctx.guild:
            return

        found = None
        try:
            response = await self.api.get_users(login, refresh_cache=True)
        except LookupError:
            pass
        if response and response["results"]:
            found = next(
                (
                    result
                    for result in response["results"]
                    if login in (str(result["id"]), result["login"])
                ),
                None,
            )
        if not found:
            await apologize(ctx, "Not found")
            return

        inat_user = User.from_json(found)
        await ctx.send(format_user_url(inat_user))

    @commands.command()
    @checks.bot_has_permissions(embed_links=True)
    async def me(self, ctx):  # pylint: disable=invalid-name
        """Show your iNat info & stats for this server."""
        await self.user_me(ctx)

    @commands.group(invoke_without_command=True)  # deprecated ,my group
    @known_inat_user()
    @checks.bot_has_permissions(embed_links=True)
    async def my(self, ctx, *, project: str):  # pylint: disable=invalid-name
        """Your rank in *project* (alias `[p]rank` *project* `me`).

        Use `[p]my` subcommands below to show other iNat info
        for your account.
        """
        await self.bot.get_command("project stats")(ctx, project, user="me")

    @my.command(name="inatyear")
    @known_inat_user()
    async def my_inatyear(self, ctx, year: int = None):
        """URL for your iNat year graphs.

        Where *year* is a valid year on or after 1950 (defaults to this year).

        To update your personal stats:
        - follow the URL for your stats page
        - login to iNaturalist
        - scroll to the page bottom
        - press the **Regenerate stats** button
        - wait for the page to fully update
        - use this command again to show the updated stats
        """  # noqa: E501
        await self.user_inatyear(ctx, user="me", year=year)

    @my.command(name="obs")
    @known_inat_user()
    async def my_obs(self, ctx, *, query=""):
        """Search your observations (alias `[p]s obs my`)."""
        my_query = await NaturalQueryConverter.convert(ctx, f"{query} by me")
        await self.bot.get_command("search obs")(ctx, query=my_query)

    @my.command(name="map")
    @known_inat_user()
    async def my_map(self, ctx, *, query=""):
        """Map observations by you (alias `[p]map obs my` *query*)."""
        my_query = await NaturalQueryConverter.convert(ctx, f"{query} by me")
        await self.bot.get_command("map obs")(ctx, query=my_query)

    @my.command(name="idmap")
    @known_inat_user()
    async def my_idmap(self, ctx, *, query=""):
        """Map ided by you (alias `[p]map obs` *query* `id by me`)."""
        my_query = await NaturalQueryConverter.convert(ctx, f"{query} id by me")
        await self.bot.get_command("map obs")(ctx, query=my_query)

    @commands.command()
    @checks.bot_has_permissions(embed_links=True)
    async def rank(
        self, ctx, project: str, *, user: str
    ):  # pylint: disable=invalid-name
        """Rank in *project* (alias `[p]prj stats `*project* *user*)."""
        await self.bot.get_command("project stats")(ctx, project, user=user)
