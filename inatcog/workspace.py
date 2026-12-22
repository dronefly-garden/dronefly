from pathlib import Path
from typing import Optional, Union

from discord import Member, User
from redbot.core.commands import Context

from dronefly.core.models import Workspace

from .utils import get_cog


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
    - ``user()`` / ``place_id()`` / ``project_id()`` delegate to the DB.

    The cog owns a single shared ``LayeredWorkspace`` and passes it to
    every ``LayeredContextWorkspace``; the connection is closed only in
    ``cog_unload``. Per-context workspaces never open their own connection.
    """

    def __init__(
        self,
        ctx: Context | None = None,
        discord_user: Optional[Union[Member, User]] = None,
        cog=None,
        *,
        layered_workspace=None,
        instance_name: Optional[str] = None,
    ):
        """Initialize with a Red context and optional injected store.

        ``ctx`` is optional: the cog builds a context-free holder at load
        time (there is no command context yet) and passes it to every
        per-command ``LayeredContextWorkspace`` via ``build_child``.
        """

        super().__init__()
        self.ctx = ctx
        self.cog = cog or get_cog(ctx) if ctx is not None else cog
        self.discord_user = discord_user
        if self.discord_user is None and ctx is not None:
            self.discord_user = ctx.author
        self.layered_workspace = layered_workspace
        self.instance_name = instance_name

    @property
    def workspace_scope_key(self) -> tuple[str, str]:
        """Return the guild's schema v5 workspace scope key."""

        if self.ctx is None or self.ctx.guild is None:
            return ("workspace", "global")
        guild_id = getattr(self.ctx.guild, "id", None)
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
        """Return a new context workspace sharing the same store.

        The child carries the current command context; the holder built at
        cog load time has ``ctx=None``.
        """
        return LayeredContextWorkspace(
            self.ctx,
            discord_user=discord_user or self.discord_user,
            cog=self.cog,
            layered_workspace=self.layered_workspace,
            instance_name=self.instance_name,
        )

    async def get_event_projects(self) -> dict[str, dict]:
        """Project schema v5 event scopes into the legacy event dict shape."""

        layered = self.ensure_layered_workspace()
        return await layered.get_event_projects(scope_key=self.workspace_scope_key)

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
        """Return the user record from the DB."""
        layered = self.ensure_layered_workspace()
        return await layered.user(name_or_id)

    async def place_id(
        self,
        abbrev: str,
        discord_user: Optional[Union[Member, User]] = None,
    ):
        """Return place id from the DB."""
        layered = self.ensure_layered_workspace()
        return await layered.place_id(
            abbrev,
            discord_user or self.discord_user,
            scope_key=self.workspace_scope_key,
        )

    async def project_id(
        self,
        abbrev: str,
        discord_user: Optional[Union[Member, User]] = None,
    ):
        """Return project id from the DB."""
        layered = self.ensure_layered_workspace()
        return await layered.project_id(
            abbrev,
            discord_user or self.discord_user,
            scope_key=self.workspace_scope_key,
        )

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
    """Compatibility shim kept until legacy callers are removed.

    Schema v5 callers use :class:`LayeredContextWorkspace`.
    """

    def __init__(self, ctx: Context | None = None, discord_user=None):
        super().__init__()
        self.ctx = ctx
        self.cog = get_cog(ctx) if ctx is not None else None
        self.discord_user = discord_user
        if self.discord_user is None and ctx is not None:
            self.discord_user = ctx.author

    @classmethod
    async def from_context(cls, ctx, discord_user=None):
        return cls(ctx, discord_user=discord_user)

    async def resolve_user_context(self, _user=None, anywhere: bool = True):
        raise LookupError("iNat member is not known.")

    async def user(self, _name_or_id: Union[str, int]) -> Optional[dict]:
        return None

    @property
    def workspace_scope_key(self):
        return ("workspace", "global")

    async def get_event_projects(self) -> dict[str, dict]:
        return {}

    async def is_member(self, _user: Union[str, int]) -> bool:
        return False

    async def member_event_profile_kwargs(self):
        return {"member_event_abbrev": None, "member_event_emoji": None}

    async def user_id(self, _user):
        return None

    async def place_id(self, _abbrev: str, _discord_user=None):
        return None

    async def project_id(self, _abbrev: str, _discord_user=None):
        return None
