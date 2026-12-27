"""Checks for iNatcog."""

from redbot.core import commands
from dronefly.core.permissions import (
    CAPABILITY_POLICIES,
    Capability,
    check_capability,
)
from .utils import get_cog, has_valid_user_config


def known_inat_user():
    """Allow command to be used by iNat user known in any guild."""

    async def check(ctx: commands.Context):
        """Check if iNat user is known anywhere.

        Note: Even if the user is known in another guild, they
        are not considered known anywhere until they permit it
        with `,user set known True`.
        """
        return await has_valid_user_config(ctx, ctx.author, anywhere=True)

    return commands.check(check)


def known_inat_user_here():
    """Allow command to be used by iNat user known in this guild."""

    async def check(ctx: commands.Context):
        """Check if iNat user is known here."""
        return await has_valid_user_config(ctx, ctx.author, anywhere=False)

    return commands.check(check)


def _discord_role_holder(member, guild):
    """Return a ``role_holder`` resolving a Discord role id on the live guild."""

    async def holds(role_id) -> bool:
        role = guild.get_role(int(role_id))
        return bool(role and role in member.roles)

    return holds


async def _can_manage(ctx: commands.Context, what: str, dm_allowed: bool) -> bool:
    """Manage permission granted by membership or role (see core policy).

    The owner/admin and DM rules are port policy; the independent grants
    (full member, configured role holder, and - for places/projects only -
    ``known_in`` when no role is configured) live in
    ``dronefly.core.permissions``.
    """
    guild = ctx.guild
    if not guild:
        return dm_allowed

    member = ctx.author
    if (
        member == guild.owner
        or await ctx.bot.is_owner(member)
        or await ctx.bot.is_admin(member)
    ):
        return True

    capability = Capability(f"manage_{what}")
    policy = CAPABILITY_POLICIES[capability]
    cog = get_cog(ctx)
    member_check = None
    workspace = getattr(cog, "workspace", None)
    if (
        policy.member_grants
        and workspace is not None
        and hasattr(workspace, "is_member")
    ):
        # Full member (Discord authority + known_in + main event) grants
        # shared-resource writes (place/project aliases). It does not grant
        # user-management. The cog holder has no command context, so build a
        # child for this guild's scope.
        member_workspace = (
            workspace.build_child(ctx.author, ctx=ctx)
            if hasattr(workspace, "build_child")
            else workspace
        )

        async def is_member_check() -> bool:
            return await member_workspace.is_member(ctx.author.id)

        member_check = is_member_check

    role_value = await cog.config.guild(guild).get_raw(policy.role_setting)
    return await check_capability(
        capability,
        role_value=role_value,
        is_member=member_check,
        is_known=lambda: has_valid_user_config(ctx, ctx.author, anywhere=False),
        role_holder=_discord_role_holder(member, guild),
    )


def can_manage_places():
    """Check if guild member can manage places."""

    async def check(ctx: commands.Context) -> bool:
        """Author is bot owner, guild owner or admin, a full member, or has the
        manage places role.

        If no manage places role is set, users that were added by a user
        manager in the current server are implicitly trusted to manage places.
        """
        return await _can_manage(ctx, "places", dm_allowed=False)

    return commands.check(check)


def can_manage_projects():
    """Check if guild member can manage projects."""

    async def check(ctx: commands.Context) -> bool:
        """Author is bot owner, guild owner or admin, a full member, or has the
        manage projects role.

        If no manage projects role is set, users that were added by a user
        manager in the current server are implicitly trusted to manage projects.
        """
        return await _can_manage(ctx, "projects", dm_allowed=False)

    return commands.check(check)


def can_manage_users():
    """Check if guild member can manage users."""

    async def check(ctx: commands.Context) -> bool:
        """Author is bot owner, guild owner or admin, or has the manage users role.

        User management has no implicit grant: with no manage users role set,
        only the port's owner/mod permissions allow it.
        """
        return await _can_manage(ctx, "users", dm_allowed=True)

    return commands.check(check)
