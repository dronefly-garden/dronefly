from pathlib import Path
from typing import Optional, Union

from discord import Member, User
from dronefly.discord.users import resolve_user_context as resolve_discord_user_context
from redbot.core.commands import Context

from dronefly.core.models import Workspace

from .utils import (
    find_guild_member_by_inat_id,
    get_cog,
    get_home_server,
    get_hub_server,
    get_valid_user_config,
    valid_user_config,
)


class LayeredContextWorkspace(Workspace):
    """Schema v5, DB-backed workspace adapter for the bot.

    This is the writable-workspace successor to ``ContextWorkspace``. It
    keeps the cog-facing ``Workspace`` contract while using
    ``dronefly.core.models.workspace.LayeredWorkspace`` as the source of
    truth:

    - ``get_event_projects()`` projects ``owns_event`` scopes and
      ``kind="event"`` aliases into the legacy
      ``{abbrev: cfg}`` shape consumed by query/discord helpers.
    - ``is_member()`` delegates to ``LayeredWorkspace.is_member()`` with
      the Discord user id -> local user scope mapping supplied by core.
    - ``member_event_profile_kwargs()`` exposes the configured member
      event abbrev/emoji.
    - ``user()`` / ``place_id()`` / ``project_id()`` delegate to the DB;
      Red Config is a migration fallback only.

    The cog owns a single shared ``LayeredWorkspace`` and passes it to
    every ``LayeredContextWorkspace``; the connection is closed only in
    ``cog_unload``. Per-context workspaces never open their own connection.
    """

    def __init__(
        self,
        ctx: Context,
        discord_user: Optional[Union[Member, User]] = None,
        cog=None,
        *,
        layered_workspace=None,
        instance_name: Optional[str] = None,
        red_fallback: bool = True,
    ):
        """Initialize with a Red context and optional injected store."""

        super().__init__()
        self.ctx = ctx
        self.cog = cog or get_cog(ctx)
        self.discord_user = discord_user or self.ctx.author
        self.layered_workspace = layered_workspace
        self.instance_name = instance_name
        self.red_fallback = red_fallback

    @property
    def workspace_scope_key(self) -> tuple[str, str]:
        """Return the guild's schema v5 workspace scope key."""

        guild_id = getattr(self.ctx.guild, "id", None) if self.ctx.guild else None
        return (
            ("workspace", str(guild_id))
            if guild_id is not None
            else ("workspace", "global")
        )

    def ensure_layered_workspace(self):
        """Return the writable workspace, opening the instance DB lazily.

        In production the cog owns the single shared store and injects it;
        this fallback exists only for tests that construct a context
        workspace directly.
        """
        if self.layered_workspace is not None:
            return self.layered_workspace

        from dronefly.core.constants import WORKSPACE_DB_PATH
        from dronefly.core.models.workspace import LayeredWorkspace

        db_path = Path(WORKSPACE_DB_PATH)
        if self.instance_name:
            candidate = db_path.with_name(
                f"{db_path.stem}-{self.instance_name}{db_path.suffix}"
            )
            db_path = candidate if candidate.exists() else db_path
        self.layered_workspace = LayeredWorkspace.from_paths(
            db_path,
            config_path=None,
        )
        self._owned_store = True
        return self.layered_workspace

    @property
    def store(self):
        """Return the shared LayeredWorkspace without opening a new one."""
        return self.ensure_layered_workspace()

    def build_child(self, discord_user=None):
        """Return a new context workspace sharing the same store."""
        return LayeredContextWorkspace(
            self.ctx,
            discord_user=discord_user or self.discord_user,
            cog=self.cog,
            layered_workspace=self.layered_workspace,
            instance_name=self.instance_name,
            red_fallback=self.red_fallback,
        )

    async def get_event_projects(self) -> dict[str, dict]:
        """Project schema v5 event scopes into the legacy event dict shape."""

        layered = self.ensure_layered_workspace()
        events = await layered.get_event_projects(scope_key=self.workspace_scope_key)
        if events or not self.red_fallback:
            return events
        # Migration fallback: Red Config is still authoritative on first run.
        if self.ctx.guild:
            red_events = await self.cog.config.guild(self.ctx.guild).event_projects()
            if red_events:
                return red_events
        return events

    async def is_member(self, user: Union[str, int]) -> bool:
        """Return True for an active membership in ``member_event``."""

        layered = self.ensure_layered_workspace()
        # Core resolves the Discord id via find_users_by_inat_id / profile;
        # do not raw-cast to ("user", str(id)).
        return await layered.is_member(
            user,
            scope_key=self.workspace_scope_key,
        )

    async def member_event_profile_kwargs(
        self,
    ) -> dict[str, Optional[str]]:
        """Return the configured member event abbrev/emoji."""

        layered = self.ensure_layered_workspace()
        scope_key = self.workspace_scope_key
        abbrev = await layered.member_event_abbrev(scope_key)
        settings = await layered.member_event_settings(scope_key)
        emoji = settings.get("emoji")
        if isinstance(emoji, (list, tuple)):
            emoji = emoji[0] if emoji else None
        return {
            "member_event_abbrev": abbrev,
            "member_event_emoji": str(emoji) if emoji is not None else None,
        }

    async def user(self, name_or_id: Union[str, int]) -> Optional[dict]:
        """Return the user record from the DB; Red Config is fallback only."""
        layered = self.ensure_layered_workspace()
        record = await layered.user(name_or_id)
        if record is not None or not self.red_fallback:
            return record
        # Migration fallback: resolve through the Red user config.
        try:
            inat_ref, guild_member = await self.resolve_user_context(name_or_id)
        except LookupError:
            return None
        record = {"inat_user_id": inat_ref}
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

    async def place_id(
        self,
        abbrev: str,
        discord_user: Optional[Union[Member, User]] = None,
    ):
        """Return place id from the DB; Red Config is fallback only."""
        layered = self.ensure_layered_workspace()
        found = await layered.place_id(
            abbrev,
            discord_user or self.discord_user,
            scope_key=self.workspace_scope_key,
        )
        if found is not None or not self.red_fallback:
            return found
        return await self._red_place_id(abbrev, discord_user or self.discord_user)

    async def project_id(
        self,
        abbrev: str,
        discord_user: Optional[Union[Member, User]] = None,
    ):
        """Return project id from the DB; Red Config is fallback only."""
        layered = self.ensure_layered_workspace()
        found = await layered.project_id(
            abbrev,
            discord_user or self.discord_user,
            scope_key=self.workspace_scope_key,
        )
        if found is not None or not self.red_fallback:
            return found
        return await self._red_project_id(abbrev, discord_user or self.discord_user)

    async def _red_place_id(
        self, abbrev: str, discord_user: Optional[Union[Member, User]] = None
    ):
        """Red Config place lookup (migration fallback, kept from ContextWorkspace)."""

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

    async def _red_project_id(
        self, abbrev: str, discord_user: Optional[Union[Member, User]] = None
    ):
        """Red Config project lookup (migration fallback)."""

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

    def close(self) -> None:
        """Close the writable store if this workspace owns it.

        In production the cog owns the shared store; per-context workspaces
        must not close it. Only close when this instance opened its own
        connection (test fallback).
        """
        if getattr(self, "_owned_store", False) and self.layered_workspace is not None:
            self.layered_workspace.close()
            self.layered_workspace = None


class ContextWorkspace(Workspace):
    """Red-Config-backed compatibility shim.

    Kept for schema 4 callers. New schema v5 paths should use
    :class:`LayeredContextWorkspace`.
    """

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

    async def resolve_user_context(
        self,
        user: Union[Member, User, str, int, None] = None,
        anywhere: bool = True,
    ) -> tuple[Union[int, str], Optional[Member]]:
        """Resolve an iNat user id/login and optional guild Member.

        Discord member resolution is provided by `dronefly.discord.users`; the
        Red user-config lookup is injected here.
        """

        async def user_config_lookup(discord_user, _anywhere):
            async with valid_user_config(
                self.cog, discord_user, anywhere=_anywhere
            ) as user_cfg:
                if user_cfg:
                    return await user_cfg.inat_user_id()
            return None

        async def find_member_by_inat_id(guild, inat_user_id):
            return await find_guild_member_by_inat_id(self.cog, guild, inat_user_id)

        return await resolve_discord_user_context(
            self.ctx,
            user,
            default_user=self.discord_user,
            user_config_lookup=user_config_lookup,
            anywhere=anywhere,
            find_member_by_inat_id=find_member_by_inat_id,
        )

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

    @property
    def workspace_scope_key(self) -> tuple[str, str]:
        """Schema v5 scope key for the current guild/workspace.

        Discord guild ids are the workspace ids in schema v5 (matching the
        Red importer and the workspace TOML layout).
        """
        guild_id = getattr(self.ctx.guild, "id", None) if self.ctx.guild else None
        return (
            ("workspace", str(guild_id))
            if guild_id is not None
            else ("workspace", "global")
        )

    async def get_event_projects(self) -> dict[str, dict]:
        """Return configured event projects for the current guild or hub server.

        Red `Config` is still the authority during the migration; callers
        that only need the legacy dict shape use this directly.
        """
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
        """Return True if user resolves to a registered member in the current guild.

        Schema v5 note: in the migrated store, full membership is an active
        membership in the workspace's `member_event` scope
        (`LayeredWorkspace.is_member`). During the Red-config migration this
        shim still answers from Discord guild membership, which is the
        authority the cog has today.
        """
        if not self.ctx.guild:
            return False
        try:
            _, guild_member = await self.resolve_user_context(user, anywhere=False)
        except LookupError:
            return False
        return guild_member is not None

    async def member_event_profile_kwargs(
        self,
    ) -> dict[str, Optional[str]]:
        """Return member_event abbrev/emoji kwargs for `build_user_profile`.

        This is the hook a schema v5 backend supplies: the workspace's
        configured member event and its emoji. The Red shim has no
        configured member event (it falls back to the legacy "ever"),
        so it returns empty kwargs.
        """
        return {"member_event_abbrev": None, "member_event_emoji": None}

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
