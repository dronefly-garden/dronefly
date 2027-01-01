from typing import Any, Awaitable, Callable, Optional

import discord
from discord.ext import commands
from dronefly.core.menus import (
    BaseMenu as CoreBaseMenu,
    ListPageSource,
)
from dronefly.discord.menus import (
    DATA_MENU_TIMEOUT,
    DiscordBaseMenu,
    BackButton,
    ForwardButton,
    StopButton,
)

# Custom ids of this module's menu items, registered with the inactive-menu
# fallback views so a SearchMenu left over from before a restart answers
# instead of timing out unacknowledged in the client.
SEARCH_MENU_BUTTON_CUSTOM_IDS = frozenset({"show_result"})
SEARCH_MENU_SELECT_CUSTOM_IDS = frozenset({"search_result"})


class EmbedSource(list[discord.Embed]):
    def __init__(self, iterable=()):
        super().__init__()
        self.extend(iterable)

    def _coerce(self, v):
        if isinstance(v, discord.Embed):
            return v
        return discord.Embed(v)

    def append(self, v):
        super().append(self._coerce(v))

    def extend(self, it):
        super().extend(self._coerce(v) for v in it)


class EmbedListSource(ListPageSource):
    def __init__(self, entries: list[EmbedSource], per_page: int = 1):
        super().__init__(entries=entries, per_page=per_page)


class EmbedMenu(DiscordBaseMenu, CoreBaseMenu):
    """Generic single page view of embed(s) with stop button."""

    ctx: commands.Context = None
    author: discord.Member = None
    message: discord.Message = None
    stop_button: discord.Button = None

    def __init__(
        self,
        source: EmbedSource,
        timeout: float = 60,
        allow_any_user: bool = False,
        **kwargs: Any,
    ) -> None:
        self.source = source
        self.allow_any_user = allow_any_user
        super().__init__(timeout=timeout)
        self.stop_button = StopButton(discord.ButtonStyle.grey, 0)

    async def send_initial_message(self, ctx: commands.Context, **params):
        self.ctx = ctx
        self.message = await ctx.send(view=self, **params)
        return self.message

    async def start(self, ctx: commands.Context, **initial_message_params):
        self.ctx = ctx
        self.author = ctx.author
        if getattr(self, "cog", None) is None:
            self.cog = getattr(ctx, "cog", None)
        if getattr(self, "bot", None) is None:
            self.bot = getattr(self.cog, "bot", None) or getattr(ctx, "bot", None)
        self.add_item(self.stop_button)
        return await self.send_initial_message(ctx, **initial_message_params)

    async def interaction_check(self, interaction: discord.Interaction):
        """Allow the owner, or anyone for a community-paged list."""
        if not await self._ensure_live(interaction):
            return False
        if self.allow_any_user:
            return True
        if interaction.user.id not in (
            *interaction.client.owner_ids,
            getattr(self.author, "id", None),
        ):
            await interaction.response.send_message(
                content="Only the command owner can do this.", ephemeral=True
            )
            return False
        return True


class EmbedListMenu(EmbedMenu):
    """Generic paginated view of list of embed(s) with stop & nav buttons."""

    ctx: commands.Context = None
    author: discord.Member = None
    message: discord.Message = None
    back_button: discord.Button = None
    stop_button: discord.Button = None
    forward_button: discord.Button = None

    def __init__(
        self,
        source: EmbedListSource,
        current_page: int = 0,
        timeout: float = DATA_MENU_TIMEOUT,
        allow_any_user: bool = False,
        **kwargs: Any,
    ) -> None:
        self.source = source
        self.current_page = current_page
        super().__init__(
            source=source,
            timeout=timeout,
            allow_any_user=allow_any_user,
            **kwargs,
        )
        self.back_button = BackButton(discord.ButtonStyle.grey, 0)
        self.forward_button = ForwardButton(discord.ButtonStyle.grey, 0)
        self.stop_button = StopButton(discord.ButtonStyle.grey, 0)

    async def start(self, ctx: commands.Context, **initial_message_params):
        self.ctx = ctx
        self.author = ctx.author
        if getattr(self, "cog", None) is None:
            self.cog = getattr(ctx, "cog", None)
        if getattr(self, "bot", None) is None:
            self.bot = getattr(self.cog, "bot", None) or getattr(ctx, "bot", None)
        self.add_item(self.back_button)
        self.add_item(self.forward_button)
        self.add_item(self.stop_button)
        embed = await self.source.get_page(self.current_page)
        return await self.send_initial_message(
            ctx, embed=embed, **initial_message_params
        )

    async def show_page(
        self, page_number: int, interaction: discord.Interaction, selected: int = 0
    ):
        embed = await self.source.get_page(page_number)
        self.current_page = page_number
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def show_checked_page(
        self, page_number: int, interaction: discord.Interaction
    ) -> None:
        max_pages = self.source.get_max_pages()
        try:
            if max_pages is None:
                # If it doesn't give maximum pages, it cannot be checked
                await self.show_page(page_number, interaction)
            elif page_number >= max_pages:
                await self.show_page(0, interaction)
            elif page_number < 0:
                await self.show_page(max_pages - 1, interaction)
            elif max_pages > page_number >= 0:
                await self.show_page(page_number, interaction)
        except IndexError:
            # An error happened that can be handled, so ignore it.
            pass


class SearchResultSelect(discord.ui.Select):
    """Select one result from the current page of a SearchMenu."""

    def __init__(
        self,
        view: "SearchMenu",
        options: list[discord.SelectOption],
        selected: int = 0,
    ) -> None:
        self._search_menu = view
        super().__init__(
            placeholder="Select a result",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="search_result",
            row=1,
        )
        self.selected = selected

    async def callback(self, interaction: discord.Interaction):
        await self._search_menu.select_result(interaction, self.values[0])


class ShowSearchResultButton(discord.ui.Button):
    """Open the result selected in a SearchMenu."""

    def __init__(
        self,
        style: discord.ButtonStyle,
        row: Optional[int],
    ) -> None:
        super().__init__(style=style, row=row, custom_id="show_result")
        self.style = style
        self.emoji = "\N{WHITE HEAVY CHECK MARK}"

    async def callback(self, interaction: discord.Interaction):
        await self.view.show_selected(interaction)


class SearchMenu(DiscordBaseMenu):
    """Owner-only paginated search results with a select of the current page."""

    ctx: commands.Context = None
    author: discord.Member = None
    message: discord.Message = None
    back_button: discord.Button = None
    forward_button: discord.Button = None
    show_button: discord.Button = None
    stop_button: discord.Button = None
    result_select: SearchResultSelect = None
    selected_value: Optional[str] = None

    def __init__(
        self,
        embeds: list[discord.Embed],
        options: list[list[discord.SelectOption]],
        on_select: Callable[[discord.Interaction, str], Awaitable[None]],
        cog: Any = None,
        timeout: float = DATA_MENU_TIMEOUT,
        **kwargs: Any,
    ) -> None:
        super().__init__(timeout=timeout, **kwargs)
        self.cog = cog
        self.bot = getattr(cog, "bot", None)
        self.embeds = embeds
        self.options = options
        self.on_select = on_select
        self.current_page = 0
        self.back_button = BackButton(discord.ButtonStyle.grey, 0)
        self.forward_button = ForwardButton(discord.ButtonStyle.grey, 0)
        self.show_button = ShowSearchResultButton(discord.ButtonStyle.grey, 0)
        self.stop_button = StopButton(discord.ButtonStyle.grey, 0)
        if options and options[0]:
            self.selected_value = options[0][0].value
        self._mark_selected_option()
        self.result_select = SearchResultSelect(self, options[0] if options else [])

    async def send_initial_message(self, ctx: commands.Context):
        self.ctx = ctx
        self.message = await ctx.send(embed=self.embeds[self.current_page], view=self)
        return self.message

    async def start(self, ctx: commands.Context):
        self.ctx = ctx
        self.author = ctx.author
        if getattr(self, "cog", None) is None:
            self.cog = getattr(ctx, "cog", None)
        if getattr(self, "bot", None) is None:
            self.bot = getattr(self.cog, "bot", None) or getattr(ctx, "bot", None)
        if len(self.embeds) > 1:
            self.add_item(self.back_button)
            self.add_item(self.forward_button)
        self.add_item(self.show_button)
        self.add_item(self.stop_button)
        self.add_item(self.result_select)
        return await self.send_initial_message(ctx)

    async def show_page(
        self, page_number: int, interaction: discord.Interaction, selected: int = 0
    ):
        self.current_page = page_number
        if self.options:
            self.selected_value = (
                self.options[page_number][0].value
                if self.options[page_number]
                else None
            )
            self._mark_selected_option()
            self.result_select.options = self.options[page_number]
        if interaction.response.is_done():
            await interaction.edit_original_response(
                embed=self.embeds[page_number], view=self
            )
        else:
            await interaction.response.edit_message(
                embed=self.embeds[page_number], view=self
            )

    async def show_checked_page(
        self, page_number: int, interaction: discord.Interaction
    ) -> None:
        max_pages = len(self.embeds)
        if not max_pages:
            return
        if page_number >= max_pages:
            page_number = 0
        elif page_number < 0:
            page_number = max_pages - 1
        await self.show_page(page_number, interaction)

    async def select_result(self, interaction: discord.Interaction, value: str):
        self.selected_value = value
        self._mark_selected_option()
        self.result_select.options = self.options[self.current_page]
        await interaction.response.defer()

    def _mark_selected_option(self):
        page_options = self.options[self.current_page] if self.options else []
        for option in page_options:
            option.default = option.value == self.selected_value

    async def show_selected(self, interaction: discord.Interaction):
        value = self.selected_value
        if value is None and self.options and self.options[self.current_page]:
            value = self.options[self.current_page][0].value
        if value is None:
            await interaction.response.send_message(
                "No result selected.", ephemeral=True
            )
            return
        await self.on_select(interaction, value)

    async def interaction_check(self, interaction: discord.Interaction):
        """Allow only the command owner to use interactions."""
        if not await self._ensure_live(interaction):
            return False
        if interaction.user.id not in (
            *interaction.client.owner_ids,
            getattr(self.author, "id", None),
        ):
            await interaction.response.send_message(
                content="Only the command owner can do this.", ephemeral=True
            )
            return False
        return True
