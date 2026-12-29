"""Module for abc interfaces."""

from abc import ABC
from asyncio import Event

from inflect import engine
from redbot.core import Config
from redbot.core.bot import Red
from .api import INatAPI
from .client import iNatClient
from .menu_sessions import MenuSessions
from .obs_query import INatObsQuery
from .places import INatPlaceTable
from .projects import INatProjectTable
from .search import INatSiteSearch
from .taxa import TaxonAutocompleteManager
from .taxon_query import INatTaxonQuery
from .query import INatQuery
from .users import INatUserTable


class MixinMeta(ABC):
    """
    Metaclass for well behaved type hint detection with composite class.
    """

    # https://github.com/python/mypy/issues/1996

    def __init__(self, *_args):
        self.config: Config
        self.api: INatAPI
        self.inat_client: iNatClient
        self.menu_sessions: MenuSessions
        self.bot: Red
        self.p: engine  # pylint: disable=invalid-name
        self.user_table: INatUserTable
        self.obs_query: INatObsQuery
        self.place_table: INatPlaceTable
        self.project_table: INatProjectTable
        self.site_search: INatSiteSearch
        self.taxon_autocomplete_manager: TaxonAutocompleteManager
        self.taxon_query: INatTaxonQuery
        self.query: INatQuery
        self.user_cache_init: dict
        self._ready_event: Event
