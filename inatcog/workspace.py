from pathlib import Path
from typing import Optional, Union

from discord import Member, User
from redbot.core.commands import Context

from dronefly.core.models import Workspace
from dronefly.discord.users import resolve_user_context as resolve_discord_user_context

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

    def build_child(self, discord_user=None, *, ctx=None):  # noqa: F811
        """Return a new context workspace sharing the same store.

        The cog builds its holder once at load time with ``ctx=None``; the
        child carries the command context (``ctx`` or the holder's own
        ctx) so ``workspace_scope_key`` resolves to this guild's workspace.
        """
        return LayeredContextWorkspace(
            self.ctx if ctx is None else ctx,
            discord_user=discord_user or self.discord_user,
            cog=self.cog,
            layered_workspace=self.layered_workspace,
            instance_name=self.instance_name,
        )

    async def resolve_user_context(
        self,
        user: Union[Member, User, str, int, None] = None,
        anywhere: bool = True,
    ) -> tuple[Union[int, str], Optional[Member]]:
        """Resolve an iNat user id/login and optional guild Member.

        The Discord-side matching (mention/id/username, numeric iNat ids,
        string fallback) lives in ``dronefly.discord.users``; here we
        inject the DB lookups: the user is known in the current workspace
        when they have a workspace membership or ``known_all``, and the
        reverse iNat -> member lookup matches profiles known in this guild.
        """

        async def user_config_lookup(
            discord_user: Union[Member, User], anywhere: bool
        ) -> Optional[Union[int, str]]:
            layer = self.ensure_layered_workspace()
            scope = await layer.resolve_local_user(discord_user.id)
            if scope is None:
                return None
            profile = await layer.get_user_profile(scope)
            if profile is None or profile.inat_user_id is None:
                return None
            if anywhere:
                return profile.inat_user_id
            memberships = await layer.list_memberships_for_member(
                scope, scope_namespace="workspace"
            )
            known_here = any(
                m.active
                and m.scope_key is not None
                and m.scope_key == self.workspace_scope_key
                for m in memberships
            ) or bool(profile.known_all)
            return profile.inat_user_id if known_here else None

        async def find_member_by_inat_id(guild, inat_user_id: int):
            # Reverse lookup goes through the adapter's all_users, whose
            # known_in/known_all now come from the DB.
            from .utils import find_guild_member_by_inat_id as _find

            if self.cog is not None:
                return await _find(self.cog, guild, inat_user_id)
            return None

        value = user if user is not None else self.discord_user
        try:
            return await resolve_discord_user_context(
                self.ctx,
                value,
                default_user=self.discord_user,
                user_config_lookup=user_config_lookup,
                anywhere=anywhere,
                find_member_by_inat_id=find_member_by_inat_id,
            )
        except LookupError:
            raise
        except Exception as exc:  # pragma: no cover - surface as LookupError
            raise LookupError("iNat member is not known.") from exc

    async def get_event_projects(self) -> dict[str, dict]:
        """Project schema v5 event scopes into the legacy event dict shape."""

        layered = self.ensure_layered_workspace()
        return await layered.get_event_projects(scope_key=self.workspace_scope_key)

    async def is_member(
        self,
        user_ref: Union[str, int],
        *,
        scope_key=None,
        discord_guild_member=None,
        project_observed_by_ids=None,
        **kwargs,
    ) -> bool:
        """Return True for a fully computed, authority-backed member check.

        Authority chain (core never stores or imports Discord/iNat
        transport details):

        * Discord supplies whether ``user_ref`` is a guild member.
        * The workspace scope holds an explicit ``known_in`` membership;
          ``known_all`` (self-set) never counts.
        * iNat supplies observed-by user ids for the member-event project
          (``ever`` / ``member_event``) on the workspace scope.

        All three must hold. Discord's ``guild.get_member`` and iNat's
        ``observed_by_ids`` are injected by the bot's client/context
        layer. If callbacks are missing, the check fails closed.
        """
        layered = self.ensure_layered_workspace()
        workspace_key = (
            self.workspace_scope_key
            if getattr(self, "workspace_scope_key", None) is not None
            else ("workspace", "global")
        )
        if scope_key is not None:
            workspace_key = scope_key
        if discord_guild_member is None:
            ctx_guild = getattr(self.ctx, "guild", None) if self.ctx else None
            if ctx_guild is not None:

                def discord_guild_member(discord_id):  # type: ignore[no-redef]
                    return ctx_guild.get_member(discord_id)

        if project_observed_by_ids is None and getattr(self, "cog", None) is not None:
            cog_client = getattr(self.cog, "inat_client", None)
            if cog_client is not None:

                def project_observed_by_ids(project_id):  # type: ignore[no-redef]
                    cached = getattr(cog_client, "projects_cache", {}) or {}
                    record = cached.get(project_id) or cached.get(str(project_id))
                    if not record or not record.get("results"):
                        return []
                    from dronefly.core.models.project import UserProject

                    return UserProject.from_json(record["results"][0]).observed_by_ids()

        try:
            return await layered.is_member(
                user_ref,
                scope_key=workspace_key,
                discord_guild_member=discord_guild_member,
                project_observed_by_ids=project_observed_by_ids,
            )
        except TypeError:
            # Fallback for core < 0.5.4.dev7 in the current venv; computed
            # membership requires the new authority callbacks.
            return False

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
