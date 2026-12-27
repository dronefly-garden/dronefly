"""Workspace place/project aliases resolve through core's query helpers.

Regression (2026-12-27): `,tab birds from cantest` failed with
"Place not found." on 0.7. Core's query layer (`match_place` / `match_project`
in `dronefly.core.query.query`) calls `workspace.inat_place_id()` and
`workspace.inat_project_id()`, but the bot adapter only overrode `place_id()`
and `project_id()`, so the call fell through to the read-only `Workspace`
base - whose alias dicts are always empty - and every alias was sent to
iNat autocomplete/search instead of being resolved from the workspace DB.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from dronefly.core.query.query import match_place, match_project
from inatcog.tests.conftest import GUILD_ID, member_ctx
from inatcog.workspace import LayeredContextWorkspace

PLACE_ID = 6712  # iNat "Canada", the live `cantest` alias target
PROJECT_ID = 48611


async def _empty():
    """An empty async generator (pyinaturalist's paginated calls are iterable)."""
    return
    yield  # noqa: unreachable


class _FakePlaces:
    """pyinaturalist `client.places` stand-in; autocomplete must not be reached."""

    def __init__(self, by_id):
        self._by_id = by_id
        self.autocomplete_calls = []

    async def from_ids(self, place_id):
        yield self._by_id[int(place_id)]

    def autocomplete(self, q, limit=1):
        self.autocomplete_calls.append(q)
        return _empty()


class _FakeProjects:
    """pyinaturalist `client.projects` stand-in; search must not be reached."""

    def __init__(self, by_id):
        self._by_id = by_id
        self.search_calls = []

    async def from_ids(self, project_id):
        yield self._by_id[int(project_id)]

    def search(self, q, limit=1):
        self.search_calls.append(q)
        return _empty()


def _client(workspace, places, projects):
    return SimpleNamespace(
        ctx=SimpleNamespace(workspace=workspace), places=places, projects=projects
    )


async def _seed_alias(store, kind, alias, target_id):
    scope_key = ("workspace", str(GUILD_ID))
    await store.get_or_create_scope(scope_key)
    await store.set_alias(scope_key, kind, alias, target_id=target_id)
    return scope_key


@pytest.mark.asyncio(loop_scope="session")
async def test_workspace_place_alias_resolves_for_query_helpers(layered_store):
    store = layered_store
    try:
        await _seed_alias(store, "place", "cantest", PLACE_ID)
        workspace = LayeredContextWorkspace(
            member_ctx(), layered_workspace=store, cog=MagicMock()
        )
        place = SimpleNamespace(id=PLACE_ID)
        places = _FakePlaces({PLACE_ID: place})
        client = _client(workspace, places, _FakeProjects({}))

        assert await workspace.inat_place_id("cantest") == PLACE_ID
        # A numeric id is still a place id, alias or not.
        assert await workspace.inat_place_id(str(PLACE_ID)) == PLACE_ID
        # The path `,tab birds from cantest` actually takes.
        assert await match_place(client, "cantest") is place
        assert places.autocomplete_calls == []
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_workspace_project_alias_resolves_for_query_helpers(layered_store):
    store = layered_store
    try:
        await _seed_alias(store, "project", "ever", PROJECT_ID)
        workspace = LayeredContextWorkspace(
            member_ctx(), layered_workspace=store, cog=MagicMock()
        )
        project = SimpleNamespace(id=PROJECT_ID)
        projects = _FakeProjects({PROJECT_ID: project})
        client = _client(workspace, _FakePlaces({}), projects)

        assert await workspace.inat_project_id("ever") == PROJECT_ID
        assert await match_project(client, "ever") is project
        assert projects.search_calls == []
    finally:
        store.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_unknown_place_alias_falls_back_to_autocomplete(layered_store):
    """An alias that is not configured still goes to iNat autocomplete."""

    store = layered_store
    try:
        workspace = LayeredContextWorkspace(
            member_ctx(), layered_workspace=store, cog=MagicMock()
        )
        places = _FakePlaces({})
        client = _client(workspace, places, _FakeProjects({}))

        assert await workspace.inat_place_id("nowhere") is None
        with pytest.raises(LookupError, match="Place not found"):
            await match_place(client, "nowhere")
        assert places.autocomplete_calls == ["nowhere"]
    finally:
        store.close()
