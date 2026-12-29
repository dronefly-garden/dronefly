"""Tests for persistence and restoration of posted community menus."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest
from pyinaturalist import Taxon

from dronefly.core.formatters import (
    CountFormatter,
    CountsFormatter,
    QualifiedTaxonFormatter,
)
from dronefly.core.menus.counts import CountsSource
from dronefly.core.models import UserCount
from dronefly.core.models.workspace import LayeredWorkspace
from dronefly.core.query import QueryResponse
from dronefly.discord.menus import (
    COMMUNITY_MENU_TIMEOUT,
    CountMenu,
    CountSource,
    TaxonMenu,
    TaxonSource,
)

from inatcog.client import iNatClient
from inatcog.menu_sessions import (
    MENU_SESSION_VERSION,
    MenuSessions,
    encode_menu_session,
    has_live_menu,
    menu_session_key,
    restore_menu_sessions,
)
from inatcog.store import WorkspaceConfig
from inatcog.workspace import LayeredContextWorkspace


class DummyPaginator:
    def __init__(self, count=42):
        self.total_results = count

    def count(self):
        return self.total_results


class FakeObservations:
    def __init__(self):
        self.search_calls = []

    def search(self, **kwargs):
        self.search_calls.append(kwargs)
        return DummyPaginator()

    async def species_count(self, **kwargs):
        return 3


class FakeClient:
    def __init__(self):
        self.observations = FakeObservations()


class FakeMessage:
    def __init__(self, channel_id, message_id):
        self.id = message_id
        self.channel = SimpleNamespace(id=channel_id)
        self.guild = None
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)


class FakeBot:
    def __init__(self, cog=None):
        self.cog = cog
        self.views = []
        self.guilds = []
        self.messages = {}

    def get_cog(self, name):
        return self.cog

    def get_guild(self, guild_id):
        return None

    def get_user(self, user_id):
        return None

    def get_channel(self, channel_id):
        return None

    def get_partial_messageable(self, channel_id, guild_id=None):
        def make_message(message_id):
            message = FakeMessage(channel_id, message_id)
            self.messages[message_id] = message
            return message

        return SimpleNamespace(get_partial_message=make_message)

    def add_view(self, view, message_id=None):
        self.views.append((view, message_id))


class FakeCog:
    def __init__(self, bot, store):
        self.bot = bot
        self.qualified_name = "INatCog"
        self._workspace_init_error = None
        self.menu_sessions = MenuSessions()
        self.store = store
        self.config = WorkspaceConfig(store)
        self.config.register_global(home=97394, schema_version=5)
        self.config.register_guild(home=97394, server=None, places={}, projects={})
        self.workspace = LayeredContextWorkspace(
            ctx=None, cog=self, layered_workspace=store
        )
        self.inat_client = iNatClient(loop=asyncio.get_running_loop())


def make_query_response():
    taxon = Taxon(
        id=1,
        name="Aves",
        rank="class",
        preferred_common_name="Birds",
        ancestor_ids=[48460],
        parent_id=48460,
        observations_count=42,
        is_active=True,
    )
    return QueryResponse(taxon=taxon, options={"verifiable": "true"})


def make_user_count():
    return UserCount.from_json(
        {
            "id": 545640,
            "login": "benarmstrong",
            "name": "Ben Armstrong",
            "observation_count": 5,
            "species_count": 3,
        }
    )


def make_taxon_source(client):
    query_response = make_query_response()
    count = make_user_count()
    counts_formatter = CountsFormatter()
    counts_source = CountsSource(
        entries=[count],
        inat_client=client,
        query_response=query_response,
        counts_formatter=counts_formatter,
        per_page=15,
    )
    counts_formatter.source = counts_source
    formatter = QualifiedTaxonFormatter(
        query_response,
        DummyPaginator(),
        taxon=query_response.taxon,
        with_url=False,
        max_len=100,
        counts_formatter=counts_formatter,
        counts_page=[count],
    )
    return TaxonSource(formatter, with_ancestors=False)


def make_count_source(client):
    query_response = make_query_response()
    count = make_user_count()
    counts_formatter = CountsFormatter()
    counts_source = CountsSource(
        entries=[count],
        inat_client=client,
        query_response=query_response,
        counts_formatter=counts_formatter,
        per_page=15,
    )
    counts_formatter.source = counts_source
    formatter = CountFormatter(
        query_response, counts_formatter=counts_formatter, counts_page=[count]
    )
    source = CountSource(count=count, formatter=formatter)
    formatter.source = source
    return source


def make_menu(cog, kind="taxon", channel_id=600, message_id=700):
    if kind == "taxon":
        menu = TaxonMenu(
            inat_client=cog.inat_client,
            source=make_taxon_source(FakeClient()),
            cog=cog,
            for_place=False,
            timeout=COMMUNITY_MENU_TIMEOUT,
            session_hooks=cog.menu_sessions,
        )
    else:
        menu = CountMenu(
            cog=cog,
            inat_client=cog.inat_client,
            source=make_count_source(FakeClient()),
            for_place=False,
            timeout=COMMUNITY_MENU_TIMEOUT,
            session_hooks=cog.menu_sessions,
        )
        menu._add_buttons()
    menu.ctx = SimpleNamespace(author=discord.Object(id=123))
    menu.author = discord.Object(id=123)
    menu.bot = cog.bot
    menu.message = FakeMessage(channel_id, message_id)
    return menu


@pytest.fixture
def store():
    workspace = LayeredWorkspace.from_paths(":memory:")
    yield workspace
    workspace.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_taxon_menu_survives_restart(store):
    bot = FakeBot()
    cog = FakeCog(bot, store)
    bot.cog = cog
    menu = make_menu(cog, "taxon")
    before = await menu.source.format_page()

    await cog.menu_sessions.save(menu)
    key = menu_session_key(None, 600, 700)
    row = await cog.config.get_menu_session(key)
    assert row["menu_kind"] == "taxon"
    assert row["state"]["version"] == MENU_SESSION_VERSION
    assert row["state"]["menu_kind"] == "taxon"

    bot2 = FakeBot()
    cog2 = FakeCog(bot2, store)
    bot2.cog = cog2
    assert await restore_menu_sessions(cog2) == 1
    assert len(bot2.views) == 1
    view, message_id = bot2.views[0]
    assert message_id == 700
    assert isinstance(view, TaxonMenu)
    assert view.cog is cog2
    assert view.author.id == 123
    assert view.source.with_ancestors is False
    assert await view.source.format_page() == before
    assert {item.custom_id for item in view.children} == {
        "user",
        "query_user",
        "taxonomy",
        "stop",
    }
    assert 0 < view.timeout <= COMMUNITY_MENU_TIMEOUT

    # A second load in the same process leaves the live view alone (reload).
    assert await restore_menu_sessions(cog2) == 0
    assert len(bot2.views) == 1

    # The first save after restore restores the full inactivity window.
    await view._save_session()
    assert view.timeout == COMMUNITY_MENU_TIMEOUT
    await view.cleanup()
    assert await cog2.config.get_menu_session(key) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_count_menu_survives_restart(store):
    bot = FakeBot()
    cog = FakeCog(bot, store)
    bot.cog = cog
    menu = make_menu(cog, "count")
    before = menu.source.format_page()

    await cog.menu_sessions.save(menu)
    bot2 = FakeBot()
    cog2 = FakeCog(bot2, store)
    bot2.cog = cog2
    assert await restore_menu_sessions(cog2) == 1
    view, message_id = bot2.views[0]
    assert message_id == 700
    assert isinstance(view, CountMenu)
    assert view.source.formatter.source is view.source
    assert view.source.format_page() == before
    assert {item.custom_id for item in view.children} == {
        "user",
        "query_user",
        "stop",
    }


@pytest.mark.asyncio(loop_scope="session")
async def test_deleted_message_drops_menu_session(store):
    bot = FakeBot()
    cog = FakeCog(bot, store)
    bot.cog = cog
    menu = make_menu(cog, "taxon")
    await cog.menu_sessions.save(menu)
    key = menu_session_key(None, 600, 700)
    assert await cog.config.get_menu_session(key) is not None

    from inatcog.listeners import Listeners

    listeners = object.__new__(Listeners)
    listeners.bot = bot
    listeners.config = cog.config
    listeners._ready_event = asyncio.Event()
    listeners._ready_event.set()
    payload = SimpleNamespace(guild_id=None, channel_id=600, message_id=700)

    await Listeners.on_raw_message_delete(listeners, payload)
    assert await cog.config.get_menu_session(key) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_bulk_deleted_messages_drop_menu_sessions(store):
    bot = FakeBot()
    cog = FakeCog(bot, store)
    bot.cog = cog
    menus = [
        make_menu(cog, "taxon", message_id=700),
        make_menu(cog, "count", message_id=701),
        make_menu(cog, "taxon", message_id=702),
    ]
    for menu in menus:
        await cog.menu_sessions.save(menu)
    keys = [menu_session_key(None, 600, message_id) for message_id in (700, 701, 702)]
    for key in keys:
        assert await cog.config.get_menu_session(key) is not None
        assert has_live_menu(bot, key)

    from inatcog.listeners import Listeners

    listeners = object.__new__(Listeners)
    listeners.bot = bot
    listeners.config = cog.config
    listeners._ready_event = asyncio.Event()
    listeners._ready_event.set()
    payload = SimpleNamespace(
        guild_id=None, channel_id=600, message_ids=[700, 701, 999]
    )

    await Listeners.on_raw_bulk_message_delete(listeners, payload)
    assert await cog.config.get_menu_session(keys[0]) is None
    assert await cog.config.get_menu_session(keys[1]) is None
    assert await cog.config.get_menu_session(keys[2]) is not None
    assert not has_live_menu(bot, keys[0])
    assert not has_live_menu(bot, keys[1])
    assert has_live_menu(bot, keys[2])


@pytest.mark.asyncio(loop_scope="session")
async def test_expired_and_unknown_menu_states_are_discarded(store):
    bot = FakeBot()
    cog = FakeCog(bot, store)
    bot.cog = cog
    menu = make_menu(cog, "taxon")
    await cog.menu_sessions.save(menu)
    key, state = encode_menu_session(menu)
    assert key == menu_session_key(None, 600, 700)

    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    await cog.config.set_menu_session(key, "taxon", state, past)

    bot2 = FakeBot()
    cog2 = FakeCog(bot2, store)
    bot2.cog = cog2
    assert await restore_menu_sessions(cog2) == 0
    assert await cog2.config.get_menu_session(key) is None
    assert bot2.messages[700].edits == [{"view": None}]

    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    bad_state = {**state, "version": MENU_SESSION_VERSION + 1}
    await cog.config.set_menu_session(key, "taxon", bad_state, future)
    assert await restore_menu_sessions(cog2) == 0
    assert await cog2.config.get_menu_session(key) is None
    assert len(bot2.views) == 0
