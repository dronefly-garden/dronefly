"""A cog for using the iNaturalist platform."""

import asyncio
import re
from abc import ABC
from datetime import datetime, timedelta, timezone
import logging
from functools import partial
from pathlib import Path
from typing import DefaultDict, Tuple

import inflect
from redbot.core import commands, Config, data_manager
from redbot.core.utils.antispam import AntiSpam

from dronefly.core.permissions import ROLE_SETTINGS
from dronefly.miner import DB_PATH

from .api import INatAPI
from .constants import COG_NAME, INTERACTION_CACHE_TTL
from .client import iNatClient
from .intents import log_missing_optional_intents
from .commands.event import CommandsEvent
from .commands.inat import CommandsInat
from .commands.last import CommandsLast
from .commands.map import CommandsMap
from .commands.obs import CommandsObs
from .commands.place import CommandsPlace
from .commands.project import CommandsProject
from .commands.search import CommandsSearch
from .commands.taxon import CommandsTaxon
from .commands.user import CommandsUser
from .obs_query import INatObsQuery
from .places import INatPlaceTable
from .projects import INatProjectTable
from .query import INatQuery
from .listeners import Listeners
from .search import INatSiteSearch
from .taxa import TaxonAutocompleteManager
from .taxon_query import INatTaxonQuery
from .users import INatUserTable
from .workspace import LayeredContextWorkspace, cog_workspace_db_path
from .store import WorkspaceConfig
from .workspace_migrate import migrate_red_json_to_store

_SCHEMA_VERSION = 4
_DEVELOPER_BOT_IDS = [614037008217800707, 620938327293558794]
_INAT_GUILD_ID = 525711945270296587
SPOILER_PAT = re.compile(r"\|\|")
DOUBLE_BAR_LIT = "\\|\\|"

logger = logging.getLogger("red.dronefly." + __name__)


class CompositeMetaClass(type(commands.Cog), type(ABC)):
    """
    See https://github.com/mikeshardmind/SinbadCogs/blob/v3/rolemanagement/core.py
    """


# pylint: disable=too-many-ancestors,too-many-instance-attributes
class INatCog(
    Listeners,
    commands.Cog,
    CommandsEvent,
    CommandsInat,
    CommandsLast,
    CommandsMap,
    CommandsObs,
    CommandsPlace,
    CommandsProject,
    CommandsSearch,
    CommandsTaxon,
    CommandsUser,
    name=COG_NAME,
    metaclass=CompositeMetaClass,
):
    """Commands provided by `inatcog`."""

    spam_intervals = [
        # spamming too fast is > 1 reaction a second for 3 seconds
        (timedelta(seconds=3), 5),
        # spamming too long is > 1 reaction every two seconds for 20 seconds
        (timedelta(seconds=20), 10),
        # spamming high volume is > 1 reaction every 4 seconds for 3 minutes
        (timedelta(minutes=3), 45),
    ]

    def __init__(self, bot: commands.Bot):
        super().__init__()
        self.bot = bot
        self.red_config = Config.get_conf(self, identifier=1607)
        # Single shared LayeredWorkspace owned by the cog, opened once at load
        # and closed in `cog_unload`.
        from dronefly.core.models.workspace import LayeredWorkspace

        instance_name = data_manager.instance_name()
        # Keep the workspace DB inside this cog's Red data dir
        # (`data/<instance>/cogs/INatCog/workspace.db`). That puts it inside
        # Red's own instance backup and gives every instance its own database
        # (and therefore its own `red_import_done` cookie, so each bot imports
        # its own settings.json). Standalone tools keep using WORKSPACE_DB_PATH.
        ws_db_path = cog_workspace_db_path(self)
        logger.info("Workspace DB: %s", ws_db_path)
        self._layered_workspace = LayeredWorkspace.from_paths(ws_db_path)
        self.config = WorkspaceConfig(
            self._layered_workspace, legacy_config=self.red_config
        )
        self.workspace = LayeredContextWorkspace(
            ctx=None,
            cog=self,
            layered_workspace=self._layered_workspace,
            instance_name=instance_name,
        )
        self.api = INatAPI()
        self.inat_client = iNatClient(loop=bot.loop, creds={"refresh": True})
        self.interactions = dict()
        self.p = inflect.engine()  # pylint: disable=invalid-name
        self.obs_query = INatObsQuery(self)
        self.taxon_query = INatTaxonQuery(self)
        self.query = INatQuery(self)
        self.user_table = INatUserTable(self)
        self.place_table = INatPlaceTable(self)
        self.project_table = INatProjectTable(self)
        self.site_search = INatSiteSearch(self)
        self.taxon_autocomplete_manager = None
        base_db = Path(DB_PATH)
        bot_name = data_manager.instance_name()
        instance_db = base_db.with_name(f"{base_db.stem}-{bot_name}{base_db.suffix}")
        db_path = instance_db if instance_db.exists() else base_db
        if Path(db_path).exists():
            try:
                self.taxon_autocomplete_manager = TaxonAutocompleteManager(
                    db_path=db_path
                )
            except IOError:
                logger.warning("Could not read: %s", db_path)
        if not self.taxon_autocomplete_manager:
            logger.warning(
                (
                    "Autocompletions will be empty; db missing or unreadable: %s ("
                    "see INSTALL.md for details)."
                ),
                db_path,
            )
        self.user_cache_init = {}  # Deprecated: no longer referenced
        self.reaction_locks = {}
        self.predicate_locks = {}
        self.member_as: DefaultDict[Tuple[int, int], AntiSpam] = DefaultDict(
            partial(AntiSpam, self.spam_intervals)
        )

        self.config.register_global(
            home=97394, schema_version=_SCHEMA_VERSION
        )  # North America
        self.config.register_guild(
            autoobs=False,
            autoobs_preview=False,
            dot_taxon=False,
            active_role=None,
            bot_prefixes=[],
            beta_role=None,
            inactive_role=None,
            listen=True,
            **{name: None for name in ROLE_SETTINGS.values()},
            user_projects={},  # deprecated (schema <=2); superseded by event_projects
            event_projects={},
            places={},
            home=97394,  # North America
            server=None,
            projects={},
            project_emojis={},  # deprecated
        )
        self.config.register_channel(
            autoobs=None,
            autoobs_preview=None,
            dot_taxon=None,
        )
        self.config.register_member(
            auto_respond=None,
        )
        self.config.register_user(
            home=None,
            inat_user_id=None,
            known_in=[],
            known_all=False,
            lang=None,
        )
        self._cleaned_up = False
        self._workspace_init_error: Exception | None = None
        self._init_task: asyncio.Task = self.bot.loop.create_task(self.initialize())
        self._log_ignored_reactions = False
        self._ready_event: asyncio.Event = asyncio.Event()

    async def cog_before_invoke(self, ctx: commands.Context):
        """Initialization before cog is invoked."""
        await self._ready_event.wait()
        if self._workspace_init_error is not None:
            raise commands.CheckFailure(
                "Dronefly's workspace database failed to initialize, so commands "
                "are unavailable. See the bot log for details."
            )

    async def initialize(self) -> None:
        """Initialization after bot is ready."""
        try:
            if self.taxon_autocomplete_manager is not None:
                await self.bot.loop.run_in_executor(
                    None, self.taxon_autocomplete_manager.warm_up
                )
            await self.bot.wait_until_ready()
            # Tell the owner once, after startup, about the optional privileged
            # intents this bot lacks. The features degrade rather than refuse,
            # so this is a warning and not a hard failure.
            log_missing_optional_intents(self.bot.intents)
            await self._migrate_config(
                await self.red_config.schema_version(), _SCHEMA_VERSION
            )
            # One-time Red JSON -> DB import (cookie-gated, safe to re-run). The
            # store is the only source of truth after this. A failure must not be
            # silent - it would leave the cog serving an empty workspace - so it
            # is recorded and `cog_before_invoke` then refuses commands loudly.
            migrated = await migrate_red_json_to_store(
                self._layered_workspace,
                instance_name=data_manager.instance_name(),
            )
            if migrated:
                logger.info("Red Config migrated to workspace DB")
        except Exception as exc:  # noqa: BLE001 - surfaced via cog_before_invoke
            self._workspace_init_error = exc
            logger.critical(
                "Workspace initialization failed; inatcog commands are disabled",
                exc_info=True,
            )
        finally:
            await self._load_interactions()
            self._ready_event.set()

    async def _load_interactions(self) -> None:
        """Restore cached reaction interactions from the workspace DB."""
        if getattr(self, "_workspace_init_error", None) is not None:
            return
        cutoff = (datetime.now(timezone.utc) - INTERACTION_CACHE_TTL).isoformat()
        try:
            pruned = await self.config.prune_interactions(cutoff)
        except Exception:  # noqa: BLE001 - cache maintenance must not break init
            logger.exception("Could not prune cached message interactions")
            pruned = 0
        if pruned:
            logger.info("Pruned %d stale cached message interactions", pruned)
        try:
            cached = await self.config.all_interactions()
        except Exception:  # noqa: BLE001 - the cache is best-effort
            logger.exception("Could not load cached message interactions")
            return
        if not cached:
            return
        from .embeds.inat import INatEmbed

        for key, payload in cached.items():
            try:
                self.interactions[key] = INatEmbed.from_dict(payload)
            except Exception:  # noqa: BLE001 - skip unreadable rows
                logger.warning("Ignoring unreadable cached interaction %s", key)
        logger.info("Loaded %d cached message interactions", len(self.interactions))

    async def _migrate_config(self, from_version: int, to_version: int) -> None:
        if from_version == to_version:
            return

        if from_version < 2 <= to_version:
            # Initial registrations via the developer's own bot were intended
            # to be for the iNat server only. Prevent leakage to other servers.
            # Any other servers using this feature with schema 1 must now
            # re-register each user, or the user must `[p]user set known
            # true` to be known in other servers.
            if self.bot.user.id in _DEVELOPER_BOT_IDS:
                all_users = await self.red_config.all_users()
                for user_id, user_value in all_users.items():
                    if user_value["inat_user_id"]:
                        await self.red_config.user_from_id(int(user_id)).known_in.set(
                            [_INAT_GUILD_ID]
                        )
            await self.red_config.schema_version.set(2)

        if from_version < 3 <= to_version:
            # User projects have been renamed to event projects, have changed
            # from a single string value to dict, are keyed by abbrev instead of
            # project id, and have optional creds and role attributes.
            # - see Issue #161
            all_guilds = await self.red_config.all_guilds()
            for guild_id, guild_value in all_guilds.items():
                user_projects = guild_value["user_projects"]
                if user_projects:
                    await self.red_config.guild_from_id(
                        int(guild_id)
                    ).user_projects.clear()
                    await self.red_config.guild_from_id(
                        int(guild_id)
                    ).event_projects.set(
                        {
                            user_projects[project_id]: {
                                "project_id": project_id,
                                "creds": None,
                                "role": None,
                            }
                            for project_id in user_projects
                        }
                    )
            await self.red_config.schema_version.set(3)

        if from_version < 4 <= to_version:
            # - The short-lived "creds" attribute has been removed. When we later introduced
            #   authenticated projects support, we relied on pyinaturalist obtaining the
            #   credentials via environment variables instead.
            # - A new boolean "main" has been added. All existing events are set to main=True,
            #   but event projects added hereafter via `[p]inat set event` default to main=False.
            # - A new string "teams" has been added to support team events.
            all_guilds = await self.red_config.all_guilds()
            for guild_id, guild_value in all_guilds.items():
                event_projects = guild_value["event_projects"]
                if event_projects:
                    await self.red_config.guild_from_id(
                        int(guild_id)
                    ).event_projects.set(
                        {
                            abbrev: {
                                "project_id": event_projects[abbrev]["project_id"],
                                "main": True,
                                "role": event_projects[abbrev]["role"],
                                "teams": None,
                            }
                            for abbrev in event_projects
                        }
                    )
            await self.red_config.schema_version.set(4)

    async def cog_unload(self):
        """Cleanup when the cog unloads."""
        if not self._cleaned_up:
            if self._init_task:
                self._init_task.cancel()

            if self.taxon_autocomplete_manager is not None:
                await self.bot.loop.run_in_executor(
                    None, self.taxon_autocomplete_manager.close
                )

            # Only the cog closes the shared store; per-context workspaces
            # must not.
            if getattr(self, "_layered_workspace", None) is not None:
                self._layered_workspace.close()
                self._layered_workspace = None
                self.workspace.layered_workspace = None

            await self.api.session.close()
            self._cleaned_up = True
