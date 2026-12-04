import logging
import re
from typing import Optional, Union

from discord import Member, User
from redbot.core.commands import BadArgument, Context

from dronefly.core.models import Workspace

from .common import DEQUOTE
from .converters.base import QuotedContextMemberConverter
from .utils import (
    find_guild_member_by_inat_id,
    get_cog,
    get_home_server,
    get_hub_server,
    get_valid_user_config,
    valid_user_config,
)

LOWEST_DISCORD_ID = 10**16

logger = logging.getLogger("red.dronefly." + __name__)


class ContextWorkspace(Workspace):
    """Config for the current context."""

    def __init__(
        self,
        ctx: Context,
        discord_user: Optional[Union[Member, User]] = None,
    ):
        super().__init__()
        self.ctx = ctx
        self.cog = get_cog(ctx)
        self.discord_user = discord_user or self.ctx.author

    @classmethod
    async def from_context(
        cls, ctx: Context, discord_user: Optional[Union[Member, User]] = None
    ) -> "ContextWorkspace":
        """Build a ContextWorkspace populated with guild/hub event_projects."""
        workspace = cls(ctx, discord_user=discord_user)
        guild = ctx.guild or await get_home_server(
            workspace.cog, discord_user or ctx.author
        )
        if guild:
            guild_cfg = workspace.cog.config.guild(guild)
            event_projects = await guild_cfg.event_projects()
            if not event_projects:
                hub = await get_hub_server(workspace.cog, guild)
                if hub:
                    event_projects = await workspace.cog.config.guild(
                        hub
                    ).event_projects()
            if event_projects:
                workspace.event_projects = event_projects
        return workspace

    async def _try_quoted_context_member(self, raw: str) -> Optional[Member]:
        """Attempt QuotedContextMemberConverter; return None if not a matched member."""
        if not self.ctx.guild:
            logger.info(
                "_try_quoted_context_member skipped as not in a guild context: %s", raw
            )
            return None
        try:
            converted = await QuotedContextMemberConverter().convert(
                self.ctx, re.sub(DEQUOTE, r"\1", raw)
            )
        except (BadArgument, LookupError):
            logger.info(
                "_try_quoted_context_member failed to convert to a member: %s", raw
            )
            return None
        logger.info("converted: %r", converted)
        return getattr(
            converted,
            "member",
            converted if isinstance(converted, Member) else None,
        )

    async def resolve_user_context(
        self,
        user: Union[Member, User, str, int, None] = None,
        anywhere: bool = True,
    ) -> tuple[Union[int, str], Optional[Member]]:
        """Resolve an iNat user id/login and optional guild Member.

        Match in this order:
        - Member / User object (or numeric Discord ID >= LOWEST_DISCORD_ID) ->
          linked iNat user id if known in scope
        - Numeric ID < LOWEST_DISCORD_ID -> integer iNat user id
        - String matching a guild member via QuotedContextMemberConverter ->
          linked iNat user id if known in scope
        - String without spaces -> iNat login

        Specify `anywhere=False` to restrict Discord member lookup to users
        registered in the current server.
        """
        target = user if user is not None else self.discord_user
        guild = self.ctx.guild
        discord_user: Optional[Union[Member, User]] = None
        inat_ref: Union[int, str, None] = None

        if isinstance(target, (Member, User)):
            discord_user = (
                guild.get_member(target.id) or target
                if guild and not isinstance(target, Member)
                else target
            )
        else:
            raw = str(target).strip()
            if raw.startswith("<@") and raw.endswith(">"):
                raw = raw[2:-1].lstrip("!")
            if raw.isdigit():
                num_id = int(raw)
                if num_id >= LOWEST_DISCORD_ID:
                    discord_user = (
                        guild.get_member(num_id) if guild else None
                    ) or self.ctx.bot.get_user(num_id)
                else:
                    inat_ref = num_id

        if discord_user is not None:
            async with valid_user_config(
                self.cog, discord_user, anywhere=anywhere
            ) as user_cfg:
                if user_cfg:
                    inat_ref = await user_cfg.inat_user_id()

        logger.info("inat_ref: %r", inat_ref)
        logger.info("discord_user: %r", discord_user)
        logger.info("target: %r", target)
        if inat_ref is None and discord_user is None and isinstance(target, str):
            matched_member = await self._try_quoted_context_member(target)
            if matched_member is not None:
                async with valid_user_config(
                    self.cog, matched_member, anywhere=anywhere
                ) as user_cfg:
                    if user_cfg:
                        discord_user = matched_member
                        inat_ref = await user_cfg.inat_user_id()

        if inat_ref is None and isinstance(target, str) and " " not in target:
            inat_ref = target

        if not inat_ref:
            raise LookupError("iNat member is not known.")

        guild_member = discord_user if isinstance(discord_user, Member) else None
        if guild_member is None and guild and isinstance(inat_ref, int):
            guild_member = await find_guild_member_by_inat_id(self.cog, guild, inat_ref)

        return inat_ref, guild_member

    async def user(self, name_or_id: Union[str, int]) -> Optional[dict]:
        """Return Dronefly user record for name_or_id if configured in context."""
        try:
            inat_ref, guild_member = await self.resolve_user_context(name_or_id)
        except LookupError:
            return None
        record: dict = {"inat_user_id": inat_ref}
        target = guild_member or (
            name_or_id if isinstance(name_or_id, (Member, User)) else None
        )
        if target:
            try:
                user_cfg = await get_valid_user_config(self.cog, target, anywhere=True)
                home_id = await user_cfg.home()
                if home_id:
                    record["inat_place_id"] = home_id
            except LookupError:
                pass
        return record

    async def get_event_projects(self) -> dict[str, dict]:
        """Return configured event projects for the current guild or hub server."""
        guild = self.ctx.guild or await get_home_server(self.cog, self.discord_user)
        if not guild:
            return {}
        event_projects = await self.cog.config.guild(guild).event_projects()
        if not event_projects:
            hub_server = await get_hub_server(self.cog, guild)
            if hub_server:
                event_projects = await self.cog.config.guild(
                    hub_server
                ).event_projects()
        return event_projects or {}

    async def is_member(self, user: Union[str, int]) -> bool:
        """Return True if user resolves to a registered member in the current guild."""
        if not self.ctx.guild:
            return False
        try:
            _, guild_member = await self.resolve_user_context(user, anywhere=False)
        except LookupError:
            return False
        return guild_member is not None

    async def user_id(
        self, user: Union[Member, User, str, int], anywhere: bool = True
    ) -> Union[int, str]:
        """Get best matching iNat user id or login in this context."""
        inat_ref, _ = await self.resolve_user_context(user, anywhere=anywhere)
        return inat_ref

    async def place_id(
        self, abbrev: str, discord_user: Optional[Union[Member, User]] = None
    ):
        """Return place id for abbrev if the config defines one."""

        async def _get_place_id(guild, key):
            guild_config = self.cog.config.guild(guild)
            places = await guild_config.places()
            return places.get(key)

        _abbrev = abbrev.lower() if isinstance(abbrev, str) else None
        home_id = None
        place_id = None
        _discord_user = discord_user or self.discord_user
        _guild = self.ctx.guild or await get_home_server(
            self.cog, discord_user or self.ctx.author
        )

        if _abbrev == "home" and _discord_user:
            try:
                user_config = await get_valid_user_config(
                    self.cog, _discord_user, anywhere=True
                )
                home_id = await user_config.home()
            except LookupError:
                pass
            if not home_id and _guild:
                guild_config = self.cog.config.guild(_guild)
                home_id = await guild_config.home()
            if not home_id:
                home_id = await self.cog.config.home()

        if not home_id and _guild and _abbrev:
            place_id = await _get_place_id(_guild, abbrev)
            if not place_id:
                hub_server = await get_hub_server(self.cog, _guild)
                if hub_server:
                    place_id = await _get_place_id(hub_server, abbrev)

        if not place_id:
            if home_id or isinstance(abbrev, int) or (_abbrev and _abbrev.isnumeric()):
                place_id = int(home_id or abbrev)
        return place_id

    async def project_id(
        self, abbrev: str, discord_user: Optional[Union[Member, User]] = None
    ):
        """Return project id for abbrev if the config defines one."""

        async def _get_project_id(guild, key):
            guild_config = self.cog.config.guild(guild)
            projects = await guild_config.projects()
            return projects.get(key)

        project_id = None
        _abbrev = abbrev.lower() if isinstance(abbrev, str) else None
        _discord_user = discord_user or self.discord_user
        _guild = self.ctx.guild or await get_home_server(self.cog, _discord_user)

        if _guild and _abbrev:
            project_id = await _get_project_id(_guild, _abbrev)
            if not project_id:
                hub_server = await get_hub_server(self.cog, _guild)
                if hub_server:
                    project_id = await _get_project_id(hub_server, _abbrev)
        return project_id
