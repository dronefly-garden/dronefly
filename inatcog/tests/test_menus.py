"""Tests for the generic embed/search menus and menu control migration."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from dronefly.discord.menus import (
    MENU_BUTTON_CUSTOM_IDS,
    MENU_SELECT_CUSTOM_IDS,
    InactiveMenuButton,
    InactiveMenuSelect,
    add_inactive_menu_views,
)
from inatcog.menus.generic import (
    SEARCH_MENU_BUTTON_CUSTOM_IDS,
    SEARCH_MENU_SELECT_CUSTOM_IDS,
    EmbedListMenu,
    EmbedListSource,
    EmbedMenu,
    EmbedSource,
    SearchMenu,
)


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.edits = []
        self.deferred = False

    def is_done(self):
        return self.deferred or bool(self.messages or self.edits)

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)

    async def defer(self):
        self.deferred = True

    async def edit_message(self, **kwargs):
        self.edits.append(kwargs)

    async def edit_original_response(self, **kwargs):
        self.edits.append(kwargs)


class FakeInteraction:
    def __init__(self, user_id=1, owner_ids=()):
        self.user = SimpleNamespace(id=user_id)
        self.client = SimpleNamespace(owner_ids=set(owner_ids))
        self.response = FakeResponse()
        self.data = {"custom_id": "search_result"}
        self.message = SimpleNamespace(edit=AsyncMock())

    async def edit_original_response(self, **kwargs):
        self.response.edits.append(kwargs)


def make_embed_list_menu(allow_any_user=False):
    source = EmbedListSource(
        entries=[discord.Embed(title="Page 1"), discord.Embed(title="Page 2")],
        per_page=1,
    )
    menu = EmbedListMenu(source=source, allow_any_user=allow_any_user)
    menu.author = SimpleNamespace(id=10)
    return menu


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_only_embed_menu_rejects_other_users():
    menu = EmbedMenu(source=EmbedSource([discord.Embed(title="One")]))
    menu.author = SimpleNamespace(id=10)
    interaction = FakeInteraction(user_id=99, owner_ids={1})
    assert await menu.interaction_check(interaction) is False
    assert interaction.response.messages


@pytest.mark.asyncio(loop_scope="session")
async def test_community_embed_list_menu_allows_any_user_and_pages():
    menu = make_embed_list_menu(allow_any_user=True)
    interaction = FakeInteraction(user_id=99, owner_ids={1})
    assert await menu.interaction_check(interaction) is True
    await menu.show_checked_page(1, interaction)
    assert menu.current_page == 1
    assert interaction.response.edits[0]["embed"].title == "Page 2"
    await menu.show_checked_page(2, interaction)
    assert menu.current_page == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_only_embed_list_menu_stays_owner_only():
    menu = make_embed_list_menu()
    interaction = FakeInteraction(user_id=99, owner_ids={1})
    assert await menu.interaction_check(interaction) is False
    assert interaction.response.messages


def make_search_menu():
    embeds = [discord.Embed(title="Page 1"), discord.Embed(title="Page 2")]
    options = [
        [
            discord.SelectOption(label="First", value="0"),
            discord.SelectOption(label="Second", value="1"),
        ],
        [discord.SelectOption(label="Third", value="2")],
    ]
    selected = []

    async def on_select(interaction, value):
        selected.append((interaction, value))

    menu = SearchMenu(embeds=embeds, options=options, on_select=on_select)
    menu.author = SimpleNamespace(id=10)
    return menu, selected


@pytest.mark.asyncio(loop_scope="session")
async def test_search_menu_pages_updates_options_and_shows_selected_result():
    menu, selected = make_search_menu()
    interaction = FakeInteraction(user_id=10, owner_ids={1})
    assert menu.selected_value == "0"
    assert menu.result_select.options[0].default is True
    assert menu.result_select.options[1].default is False

    await menu.show_checked_page(1, interaction)
    assert menu.current_page == 1
    assert [opt.value for opt in menu.result_select.options] == ["2"]
    assert menu.result_select.options[0].default is True
    assert menu.selected_value == "2"
    assert interaction.response.edits[0]["embed"].title == "Page 2"

    await menu.show_checked_page(2, interaction)
    assert menu.current_page == 0
    assert [opt.value for opt in menu.result_select.options] == ["0", "1"]
    assert menu.result_select.options[0].default is True
    assert menu.selected_value == "0"

    await menu.show_checked_page(-1, interaction)
    assert menu.current_page == 1
    await menu.show_checked_page(0, interaction)

    await menu.select_result(interaction, "1")
    assert menu.selected_value == "1"
    assert menu.result_select.options[0].default is False
    assert menu.result_select.options[1].default is True
    assert selected == []
    assert interaction.response.deferred is True

    await menu.show_selected(interaction)
    assert selected == [(interaction, "1")]
    assert menu.result_select.custom_id == "search_result"
    assert menu.show_button.custom_id == "show_result"
    assert str(menu.show_button.emoji) == "\N{WHITE HEAVY CHECK MARK}"


@pytest.mark.asyncio(loop_scope="session")
async def test_search_menu_is_owner_only():
    menu, _ = make_search_menu()
    owner = FakeInteraction(user_id=10, owner_ids={1})
    stranger = FakeInteraction(user_id=99, owner_ids={1})
    assert await menu.interaction_check(owner) is True
    assert await menu.interaction_check(stranger) is False
    assert stranger.response.messages


@pytest.mark.asyncio(loop_scope="session")
async def test_search_menu_start_includes_paging_buttons_for_multiple_pages():
    menu, _ = make_search_menu()

    async def send(**kwargs):
        return SimpleNamespace(**kwargs)

    ctx = SimpleNamespace(author=SimpleNamespace(id=10), send=send)
    message = await menu.start(ctx)
    assert message.embed.title == "Page 1"
    assert menu.result_select.options[0].default is True
    assert [item.custom_id for item in menu.children] == [
        "back",
        "forward",
        "show_result",
        "stop",
        "search_result",
    ]


def test_inactive_menu_views_cover_search_menu_items():
    # The SearchMenu items are registered with the inactive-menu fallback
    # views, so a SearchMenu left over from before a restart answers a press
    # instead of timing out unacknowledged in the client.
    menu, _ = make_search_menu()
    assert menu.show_button.custom_id == "show_result"
    assert menu.result_select.custom_id == "search_result"
    assert SEARCH_MENU_BUTTON_CUSTOM_IDS == {menu.show_button.custom_id}
    assert SEARCH_MENU_SELECT_CUSTOM_IDS == {menu.result_select.custom_id}


def test_inactive_menu_views_registered_once_for_bot():
    class FakeBot:
        def __init__(self):
            self.views = []

        def add_view(self, view):
            self.views.append(view)

    bot = FakeBot()
    kwargs = {
        "extra_button_ids": SEARCH_MENU_BUTTON_CUSTOM_IDS,
        "extra_select_ids": SEARCH_MENU_SELECT_CUSTOM_IDS,
    }
    views = add_inactive_menu_views(bot, **kwargs)
    assert bot.views == views
    items = {view.children[0].custom_id: view.children[0] for view in views}
    assert isinstance(items["show_result"], InactiveMenuButton)
    assert isinstance(items["search_result"], InactiveMenuSelect)
    assert isinstance(items["select_taxon"], InactiveMenuSelect)
    assert isinstance(items["stop"], InactiveMenuButton)
    assert all(view.is_persistent() for view in views)
    assert set(items) == (
        MENU_BUTTON_CUSTOM_IDS
        | MENU_SELECT_CUSTOM_IDS
        | SEARCH_MENU_BUTTON_CUSTOM_IDS
        | SEARCH_MENU_SELECT_CUSTOM_IDS
    )

    # Registering again (e.g. after a cog reload) reuses the same views.
    assert add_inactive_menu_views(bot, **kwargs) == views
    assert len(bot.views) == len(views)


def test_no_reaction_menu_machinery_remains_in_inatcog():
    package_root = Path(__file__).resolve().parents[1]
    forbidden = (
        "add_reaction",
        "remove_reaction",
        "start_adding_reactions",
        "ReactionPredicate",
        "on_raw_reaction",
        "handle_member_reaction",
        "maybe_get_reaction",
        "REACTION_EMOJI",
        "maybe_update_",
        "send_embed_for_taxon",
        "send_obs_embed",
        "add_reactions_with_cancel",
    )
    hits = []
    for path in package_root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            if token in text:
                hits.append(f"{path.relative_to(package_root)}: {token}")
    assert hits == []
