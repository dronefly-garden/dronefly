"""Module to handle projects."""

from typing import Union

from redbot.core import Config
from pyinaturalist.models import Project

from .client import iNatClient
from .converters.base import QuotedContextMemberConverter
from .utils import get_home_server, get_hub_server


async def get_event_project_config(guild_config: Config, abbrev: str):
    event_projects = await guild_config.event_projects()
    event_project = event_projects.get(abbrev)
    return event_project


async def get_event_project_id(guild_config: Config, abbrev: str):
    event_project = await get_event_project_config(guild_config, abbrev)
    event_project_id = int(event_project["project_id"]) if event_project else 0
    if not (event_project and event_project_id > 0):
        raise LookupError("Event project not known.")
    return event_project_id


async def get_event_project(guild_config: Config, abbrev: str, client: iNatClient):
    event_project_id = await get_event_project_id(guild_config, abbrev)
    paginator = client.projects.from_ids(event_project_id, limit=1)
    projects = await paginator.async_all() if paginator else None
    if projects:
        return projects[0]
    raise LookupError("iNat project not found.")


class INatProjectTable:
    """Lookup helper for projects."""

    def __init__(self, cog):
        self.cog = cog

    async def get_project(
        self,
        guild,
        query: Union[int, str],
        user: QuotedContextMemberConverter = None,
    ):
        """Get project by guild abbr or via id#/keyword lookup in API."""

        async def _get_project_abbrev(guild, abbrev):
            response = None
            guild_config = self.cog.config.guild(guild)
            projects = await guild_config.projects()
            if abbrev in projects:
                response = await self.cog.api.get_projects(projects[abbrev])
            return response

        abbrev = query.lower() if isinstance(query, str) else None
        project = None
        response = None
        _guild = guild or await get_home_server(self.cog, user)

        if _guild and abbrev:
            response = await _get_project_abbrev(_guild, abbrev)
            if not response:
                hub_server = await get_hub_server(self.cog, _guild)
                if hub_server:
                    response = await _get_project_abbrev(hub_server, abbrev)

        if not response:
            if isinstance(query, int) or query.isnumeric():
                project_id = int(query)
                response = await self.cog.api.get_projects(project_id)

        if not response:
            response = await self.cog.api.get_projects("autocomplete", q=query)

        if response:
            results = response.get("results")
            if results:
                project = results[0]

        if project:
            return Project.from_json(project)

        raise LookupError("iNat project not known.")
