"""Listeners module for inatcog."""

from datetime import datetime, timedelta, timezone
import contextlib
import logging
import re

import discord
from redbot.core import commands
from redbot.core.commands import BadArgument
from .converters.base import NaturalQueryConverter
from .embeds.inat import INatEmbeds
from .interfaces import MixinMeta
from .menu_sessions import menu_session_key, unregister_live_menu
from .menus.generic import EmbedMenu, EmbedSource
from .obs import maybe_match_obs
from .partials import PartialContext
from dronefly.core.query import prepare_query_for_count, prepare_query_for_taxon
from dronefly.core.query.formatters import (
    get_query_count_formatter,
    get_query_taxon_formatter,
)
from dronefly.discord.embeds import MAX_EMBED_DESCRIPTION_LEN
from dronefly.discord.menus import (
    CountMenu,
    CountSource,
    TaxonMenu,
    TaxonSource,
)

logger = logging.getLogger("red.dronefly." + __name__)

# A Cog listener is not automatically a privileged-intent feature. Only
# on_message_without_command consumes optional privileged Message Content
# (autoobs / dot_taxon); on_raw_message_delete and on_raw_bulk_message_delete
# below are plain menu-session cleanup under the non-privileged
# guild_messages/messages intent, with ID-only payloads. Do not remove
# non-privileged listeners under the privileged-intent cleanup policy; see
# .clinerules "Optional privileged intents" and inatcog/intents.py.

# Minimum 4 characters, first dot must not be followed by a space. Last dot
# must not be preceded by a space.
DOT_TAXON_PAT = re.compile(r"(^|\s)\.(?P<query>[^\s\.].{2,}?[^\s\.])\.(\s|$)")

# pylint: disable=no-member, assigning-non-slot
# - See https://github.com/PyCQA/pylint/issues/981


class Listeners(INatEmbeds, MixinMeta):
    """Listeners mixin for inatcog."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Track when users last received the default-mode reminder to enforce the 24hr cooldown
        self._default_prompt_cooldowns: dict[int, datetime] = {}

    async def _handle_auto_response(self, message: discord.Message, coro) -> None:
        """Helper to evaluate member response settings, execute the display coroutine,

        and handle the 'default' mode self-deleting prompt with a 24hr cooldown.
        """
        if message.author.bot:
            return

        if message.guild is None:
            effective_setting = "always"
        else:
            member_setting = await self.config.member(message.author).auto_respond()
            effective_setting = member_setting if member_setting else "default"

        if effective_setting == "never":
            return

        display_message = await coro()

        if display_message and effective_setting == "default":
            now = datetime.now(timezone.utc)
            last_prompted = self._default_prompt_cooldowns.get(message.author.id)

            if not last_prompted or (now - last_prompted) > timedelta(hours=24):
                self._default_prompt_cooldowns[message.author.id] = now

                prefix_list = await self.bot.get_prefix(message)

                mention_regex = re.compile(r"^<@!?\d+>$")
                non_mention = [
                    p for p in prefix_list if not mention_regex.match(p.strip())
                ]

                if non_mention:
                    prefix = non_mention[0].strip()
                else:
                    # Non-mention prefix should can only be used when the bot
                    # has messages intent. If it's not defined, it implies the
                    # user should be using a slash-command instead.
                    prefix = "/"

                explanation = (
                    f"Use `{prefix}auto always` or `{prefix}auto never` to record "
                    "your preference for automatic displays like this.\n"
                    "I will not prompt again for 24 hrs.\n"
                )
                try:
                    reminder_msg = await message.reply(explanation)
                    await reminder_msg.delete(delay=60.0)
                except discord.HTTPException:
                    pass

    async def _delete_menu_session_for_message(
        self, guild_id, channel_id: int, message_id: int
    ) -> None:
        key = menu_session_key(guild_id, channel_id, message_id)
        unregister_live_menu(self.bot, key)
        with contextlib.suppress(Exception):
            await self.config.delete_menu_session(key)

    @commands.Cog.listener()
    async def on_raw_message_delete(
        self, payload: discord.RawMessageDeleteEvent
    ) -> None:
        """Drop persisted menu state when a posted menu message is deleted.

        This listener does not require a privileged intent. Discord's raw
        message-delete event is delivered under the non-privileged
        ``guild_messages``/``messages`` intent, which Red enables for normal
        operation; the payload contains only IDs, never message content. A bot
        without the optional Message Content intent (e.g. CuckooBee) still
        receives it. This is not an optional-privileged-intent feature and must
        not be removed as though it were one.
        """
        await self._ready_event.wait()
        await self._delete_menu_session_for_message(
            payload.guild_id, payload.channel_id, payload.message_id
        )

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(
        self, payload: discord.RawBulkMessageDeleteEvent
    ) -> None:
        """Drop persisted menu state for messages removed in a bulk delete.

        Discord sends this raw event instead of individual message-delete events
        for a purge or other bulk deletion. It has the same non-privileged,
        ID-only payload contract as ``on_raw_message_delete``.
        """
        await self._ready_event.wait()
        for message_id in payload.message_ids:
            await self._delete_menu_session_for_message(
                payload.guild_id, payload.channel_id, message_id
            )

    @commands.Cog.listener()
    async def on_message_without_command(self, message: discord.Message) -> None:
        """Handle links to iNat."""
        await self._ready_event.wait()
        if message.author.bot:
            return

        guild = message.guild
        channel = message.channel

        if guild:
            if not channel.permissions_for(guild.me).embed_links:
                return
            guild_config = self.config.guild(guild)
            server_listen_scope = await guild_config.listen()
            if server_listen_scope is False or (
                server_listen_scope is None
                and not isinstance(message.channel, discord.Thread)
            ):
                return

            bot_prefixes = await guild_config.bot_prefixes()
            if bot_prefixes:
                prefixes = r"|".join(re.escape(bp) for bp in bot_prefixes)
                if re.match(
                    r"^({prefixes})".format(prefixes=prefixes), message.content
                ):
                    return
        else:
            guild_config = None

        autoobs, autoobs_preview = await self._resolve_autoobs_config(
            guild, channel, guild_config
        )
        if autoobs:
            ctx = PartialContext(
                self.bot, guild, channel, message.author, message, "msg autoobs", None
            )
            obs, url = await maybe_match_obs(self, ctx, message.content)
            if obs:

                async def send_obs_menu():
                    async with self.inat_client.set_ctx_from_user(ctx) as inat_client:
                        ctx.inat_client = inat_client
                        embed = await self.make_obs_embed(
                            ctx, obs, url, preview=autoobs_preview
                        )
                        initial_message_params = {}
                        if obs.sounds:
                            async with self.sound_message_params(
                                ctx.channel, obs.sounds, embed=embed
                            ) as params:
                                if params:
                                    initial_message_params = params
                        if not initial_message_params:
                            initial_message_params["embed"] = embed

                        display_msg = await EmbedMenu(
                            source=EmbedSource([embed]),
                        ).start(ctx=ctx, **initial_message_params)
                        self.bot.dispatch("commandstats_action", ctx)
                        logger.info("autoobs_menu_message = %r", display_msg)
                        return display_msg

                await self._handle_auto_response(message, send_obs_menu)
                return

        dot_taxon = not guild or await self.config.channel(channel).dot_taxon()
        if dot_taxon is None and guild_config:
            dot_taxon = await guild_config.dot_taxon()

        if dot_taxon:
            mat = re.search(DOT_TAXON_PAT, message.content)
            if mat:
                ctx = PartialContext(
                    self.bot,
                    guild,
                    channel,
                    message.author,
                    message,
                    "msg dot_taxon",
                    None,
                )
                try:
                    query = await NaturalQueryConverter.convert(ctx, mat["query"])
                    if query.controlled_term:
                        return
                except (BadArgument, LookupError):
                    return

                async def send_query_menu():
                    async with self.inat_client.set_ctx_from_user(ctx) as inat_client:
                        ctx.inat_client = inat_client
                        try:
                            if query.user or query.place or query.project:
                                query_response = await prepare_query_for_count(
                                    ctx.inat_client, query
                                )
                                for_place = query_response.per == "place"
                                count_formatter = await get_query_count_formatter(
                                    client=ctx.inat_client,
                                    query_response=query_response,
                                )
                                menu = CountMenu(
                                    cog=self,
                                    inat_client=ctx.inat_client,
                                    source=CountSource(
                                        count=count_formatter.source.count,
                                        formatter=count_formatter,
                                    ),
                                    for_place=for_place,
                                    session_hooks=self.menu_sessions,
                                )
                            else:
                                query_response = await prepare_query_for_taxon(
                                    ctx.inat_client, query
                                )
                                if not query_response.per:
                                    query_response.per = (
                                        "obs"
                                        if (
                                            query_response.user
                                            or not query_response.place
                                        )
                                        else "place"
                                    )
                                formatter_params = {
                                    "lang": ctx.inat_client.ctx.get_inat_user_default(
                                        "inat_lang"
                                    ),
                                    "max_len": MAX_EMBED_DESCRIPTION_LEN,
                                    "with_url": False,
                                }
                                taxon_formatter = await get_query_taxon_formatter(
                                    ctx.inat_client, query_response, **formatter_params
                                )
                                for_place = query_response.per == "place"
                                menu = TaxonMenu(
                                    source=TaxonSource(taxon_formatter),
                                    inat_client=ctx.inat_client,
                                    for_place=for_place,
                                    cog=self,
                                    session_hooks=self.menu_sessions,
                                )

                            display_msg = await menu.start(ctx=ctx)
                            logger.info("dot_taxon_menu_message = %r", display_msg)
                            self.bot.dispatch("commandstats_action", ctx)
                            return display_msg
                        except LookupError as err:
                            logger.info("%s Ignoring query: %s", err, mat["query"])
                            return None

                await self._handle_auto_response(message, send_query_menu)

    async def _resolve_autoobs_config(
        self, guild, channel, guild_config
    ) -> tuple[bool, bool]:
        """Helper to parse channel vs guild autoobs and preview configurations."""
        if guild:
            channel_autoobs = await self.config.channel(channel).autoobs()
            channel_autoobs_preview = await self.config.channel(
                channel
            ).autoobs_preview()
        else:
            return True, False

        autoobs = (
            channel_autoobs
            if channel_autoobs is not None
            else await guild_config.autoobs()
        )
        autoobs_preview = (
            channel_autoobs_preview
            if channel_autoobs_preview is not None
            else await guild_config.autoobs_prevew()
        )
        return autoobs, autoobs_preview
