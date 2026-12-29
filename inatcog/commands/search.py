"""Module for search command group."""

from copy import copy
from math import ceil
import re
from typing import Optional, Union
import urllib.parse

import discord
from dronefly.core.formatters.constants import WWW_BASE_URL
from dronefly.core.parsers.url import (
    PAT_PLACE_LINK,
    PAT_PROJECT_LINK,
    PAT_TAXON_LINK,
    PAT_USER_LINK,
)
from dronefly.core.query.query import Query
from dronefly.discord.embeds import make_embed
from redbot.core import checks, commands

from ..common import grouper
from ..converters.base import NaturalQueryConverter
from ..converters.reply import TaxonReplyConverter
from ..embeds.common import apologize
from ..embeds.inat import INatEmbeds
from ..interfaces import MixinMeta
from ..menus.generic import SearchMenu
from ..utils import use_client


class CommandsSearch(INatEmbeds, MixinMeta):
    """Mixin providing search command group."""

    async def _search(self, ctx, query: Union[Query, str], keyword: Optional[str]):
        async def _display_selected(ctx, result):
            mat = re.search(PAT_TAXON_LINK, result)
            if mat:
                query = await NaturalQueryConverter.convert(ctx, mat["taxon_id"])
                try:
                    query_response = await self.query.get(ctx, query)
                except LookupError as err:
                    await apologize(ctx, str(err))
                    return
                await self.bot.get_command("taxon")(
                    ctx, query=str(query_response.taxon.id)
                )
                return
            mat = re.search(PAT_USER_LINK, result)
            if mat:
                url = f"{WWW_BASE_URL}/people/{mat['user_id'] or mat['login']}"
                interaction = getattr(ctx, "interaction", None)
                if interaction is not None:
                    await interaction.followup.send(url)
                else:
                    await ctx.send(url)
                return
            mat = re.search(PAT_PROJECT_LINK, result)
            if mat:
                await self.bot.get_command("project")(ctx, query=mat["project_id"])
                return
            mat = re.search(PAT_PLACE_LINK, result)
            if mat:
                await self.bot.get_command("place")(ctx, query=mat["place_id"])

        def make_search_embeds(
            query_title, page, thumbnails, index, per_embed_page, pages_len
        ):  # pylint: disable=too-many-arguments
            embed = make_embed(
                title=f"Search: {query_title} (page {index + 1} of {pages_len})",
                url=url,
                description=page,
            )
            try:
                thumbnail = thumbnails[index * per_embed_page]
                embed.set_image(url=thumbnail)
            except IndexError:
                pass
            return embed

        def get_inactive_query_args(query):
            kwargs = {}
            url = (
                f"{WWW_BASE_URL}/taxa/search?"
                f"q={urllib.parse.quote_plus(query)}"
                "&is_active=any&sources=inactive"
            )
            kwargs["is_active"] = "any"
            return (url, kwargs)

        async def get_query_args(query, keyword):
            kwargs = {}
            kw_lowered = ""
            query_title = ""
            url = ""
            if isinstance(query, str):
                query_title = query
                url = f"{WWW_BASE_URL}/search?q={urllib.parse.quote_plus(query)}"
            if keyword:
                kw_lowered = keyword.lower()
                if kw_lowered == "inactive":
                    url, kwargs = get_inactive_query_args(query)
                else:
                    kwargs["sources"] = kw_lowered
                    url += f"&sources={keyword}"
            return (kw_lowered, query_title, url, kwargs)

        async def query_formatted_results(query, kwargs):
            thumbnails = []
            results, total_results, per_api_page = await self.site_search.search(
                ctx, query, **kwargs
            )
            per_embed_page = 10
            return (total_results, results, thumbnails, per_api_page, per_embed_page)

        def make_search_option(result, index):
            text = re.sub(r"^:[A-Za-z0-9_]+:\s*", "", result)
            match = re.match(r"\[(?P<label>[^\]]+)\]\((?P<url>[^)]+)\)", text)
            if match:
                label = match.group("label")
                description = match.group("url")
            else:
                label = text
                description = None
            label = label[:100] or f"Result {index + 1}"
            kwargs = {"label": label, "value": str(index)}
            if description:
                kwargs["description"] = description[:100]
            return discord.SelectOption(**kwargs)

        def format_embeds(results, total_results, per_api_page, per_embed_page):
            groups = [
                list(filter(None, group)) for group in grouper(results, per_embed_page)
            ]
            pages = ["\n".join(group) for group in groups]

            pages_len = len(pages)  # Causes enumeration (works against lazy load).
            if len(results) < total_results:
                pages_len = (
                    f"{pages_len}; "
                    f"{ceil((total_results - per_api_page)/per_embed_page)} more not shown"
                )
            embeds = [
                make_search_embeds(
                    query_title, page, thumbnails, index, per_embed_page, pages_len
                )
                for index, page in enumerate(pages, start=0)
            ]
            options = [
                [
                    make_search_option(result, page_index * per_embed_page + local)
                    for local, result in enumerate(group)
                ]
                for page_index, group in enumerate(groups)
            ]
            return embeds, options

        error_msg = None
        embeds = []
        options = []
        results = []
        async with ctx.typing():
            try:
                _query = query
                _, query_title, url, kwargs = await get_query_args(_query, keyword)
                (
                    total_results,
                    results,
                    thumbnails,
                    per_api_page,
                    per_embed_page,
                ) = await query_formatted_results(_query, kwargs)
                if not results:
                    if isinstance(_query, str) and "in" in _query.split():
                        raise LookupError(
                            "The `in` keyword is not supported by this command.\n"
                            f"Try `{ctx.clean_prefix}taxon` instead or omit the `in` clause.\n"
                            f"Type `{ctx.clean_prefix}help search` for help.",
                        )
                    else:
                        raise LookupError(
                            "Nothing matches that query. "
                            "Check for mistakes in spelling or syntax.\n"
                            f"Type `{ctx.clean_prefix}help search` for help.",
                        )
                embeds, options = format_embeds(
                    results, total_results, per_api_page, per_embed_page
                )

            except LookupError as err:
                error_msg = str(err)

        if error_msg:
            await apologize(ctx, error_msg)
        else:

            async def on_select(interaction, value):
                result = results[int(value)]
                await interaction.response.defer()
                selected_ctx = copy(ctx)
                selected_ctx.interaction = interaction
                await _display_selected(selected_ctx, result)

            await SearchMenu(
                embeds=embeds, options=options, on_select=on_select, cog=self
            ).start(ctx)

    @commands.group(
        aliases=["s"], invoke_without_command=True
    )  # deprecated ,search group
    @checks.bot_has_permissions(embed_links=True, read_message_history=True)
    @use_client
    async def search(self, ctx, *, query: Optional[TaxonReplyConverter] = None):
        """Search iNat observations, taxa, places, projects.

        • Observations are searched by default.
        • Use the arrow buttons to navigate through pages.
        • Select a result from the menu to display it in more detail.
        • See subcommand help topics for more information on each kind
          of result, e.g. `[p]help search taxa` describes taxa results,
          whether from `[p]search` or `[p]search taxa`.
        """
        await self.bot.get_command("obs search")(ctx, taxon="", query=str(query))

    @search.command(name="site")
    @checks.bot_has_permissions(embed_links=True)
    @use_client
    async def search_site(self, ctx, *, query):
        """Search iNat.

        • The results are similar to entering a query in the `Search`
          textbox on the website, matching taxa, places, projects, or users.
        • Use one of the subcommands to match one kind of result, up to 100
          results instead of 30.
        • Matching a taxon within another taxon via `in` is only supported
          in `[p]search obs` and not in `[p]search site` or other subcommands.
          Use `[p]t` with `in` to match a single taxon within another taxon
          instead.
        """
        await self._search(ctx, query, None)

    @search.command(name="places", aliases=["place"])
    @use_client
    async def search_places(self, ctx, *, query):
        """Search iNat places.

        • The results are similar to entering a query in the website's `Search`
          textbox, then clicking the `Places` tab.
        • Place matches are indicated with the :round_pushpin: emoji to
          distinguish places from other kinds of `[p]search` result.
        """
        await self._search(ctx, query, "places")

    @search.command(name="projects", aliases=["prj", "project"])
    @use_client
    async def search_projects(self, ctx, *, query):
        """Search iNat projects.

        • The results are similar to entering a query into the website's `Search`
          textbox, then clicking the `Projects` tab.
        • Project matches are indicated with the :briefcase: emoji to
          distinguish projects from other kinds of `[p]search` result.
        """
        await self._search(ctx, query, "projects")

    @search.command(name="taxa", aliases=["taxon"])
    @use_client
    async def search_taxa(self, ctx, *, query):
        """Search iNat taxa.

        • The results are similar to entering a query into the website's `Search`
          textbox, then clicking the `Taxa` tab.
        • Taxa matches are indicated with :green_circle: emoji to distinguish
          taxa from other kinds of `[p]search` result.
        • *Note: If you need `in` to find a matching taxon within another taxon,
          or want to list user/place stats with `from` or `by`, use `[p]taxon`.*
        """
        await self._search(ctx, query, "taxa")

    @search.command(name="inactive")
    @use_client
    async def search_inactive(self, ctx, *, query):
        """Search iNat taxa (includes inactive).

        • The results are similar to entering a query into
          `More > Taxa Info > Search` textbox on the website,
          then clicking `Show active and inactive taxa`.
        • This subcommand can be used instead of `[p]search taxa` if you need
          to see more pages of results (up to 500 results instead of 100).
        • *Note: just as on the website, the search engine ranks the results
          differently from `[p]search taxa`, so you may find the order in
          which they are listed differs from that command.*
        """
        await self._search(ctx, query, "inactive")

    @search.command(name="users", aliases=["user", "person", "people"])
    @use_client
    async def search_users(self, ctx, *, query):
        """Search iNat users.

        • The results are similar to typing a query into the website's `Search`
          textbox, then clicking the `Users` tab.
        • User matches are indicated with :bust_in_silhouette: emoji to
          distinguish users from other kinds of `[p]search` result.

        • *Note: only iNat login IDs and names can be searched with this command.
        To find an iNat login ID for a registered Discord user, use the
        `[p]user` command instead. See `[p]help user` for more information.*
        """
        await self._search(ctx, query, "users")

    @search.command(name="obs", aliases=["observation", "observations"])
    @use_client
    async def search_obs(self, ctx, *, query: Optional[TaxonReplyConverter] = None):
        """Search iNat observations.

        • Command operation is similar to `[p]obs`, except multiple results are
          returned; see `[p]help obs` for more details and examples.
        • The mechanic for selecting observations is slightly different from
          the main command and other subcommands:

        **1.** Use the arrow buttons and menu to select a specific observation.
        **2.** *Reply* to the menu with [p]obs to show just the selected observation.
        **3.** You can continue to select and show other observations until the menu times out.
        """
        await self.bot.get_command("obs search")(ctx, taxon="", query=str(query))
