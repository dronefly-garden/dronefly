"""Persistence and restoration of posted button menus across restarts.

``TaxonMenu`` and ``CountMenu`` serialize their formatter state here whenever
they change, and a cog startup rebuilds unexpired menus from those rows and
re-registers them with discord.py (all items now have stable ``custom_id``s).
Runtime state lives in ``menu_sessions`` in the cog's workspace DB; it is
never part of the TOML workspace schema.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Optional
import weakref

import discord

from dronefly.core.menus.state import (
    decode_count_source,
    decode_taxon_source,
    encode_count_source,
    encode_taxon_source,
)
from dronefly.discord.menus import CountMenu, CountSource, TaxonMenu, TaxonSource

from .partials import PartialContext

logger = logging.getLogger("red.dronefly." + __name__)

MENU_SESSION_VERSION = 1


def menu_session_key(guild_id: Optional[int], channel_id: int, message_id: int) -> str:
    """Stable key for a posted menu message (channel+message in DMs)."""
    if guild_id:
        return f"{guild_id}-{channel_id}-{message_id}"
    return f"{channel_id}-{message_id}"


def _live_registry(bot) -> Optional[weakref.WeakValueDictionary]:
    """Map of message key -> live menu view, shared across cog reloads."""
    if bot is None:
        return None
    registry = getattr(bot, "_dronefly_menu_views", None)
    if registry is None:
        registry = weakref.WeakValueDictionary()
        try:
            setattr(bot, "_dronefly_menu_views", registry)
        except (AttributeError, TypeError):
            return None
    return registry


def register_live_menu(bot, key: str, view) -> None:
    registry = _live_registry(bot)
    if registry is not None:
        registry[key] = view


def unregister_live_menu(bot, key: str) -> None:
    registry = getattr(bot, "_dronefly_menu_views", None)
    if registry is not None:
        registry.pop(key, None)


def has_live_menu(bot, key: str) -> bool:
    """Whether a view for this message is already alive in this process."""
    registry = getattr(bot, "_dronefly_menu_views", None)
    return registry is not None and registry.get(key) is not None


def _message_ids(message) -> tuple[Optional[int], Optional[int], Optional[int]]:
    guild = getattr(message, "guild", None)
    channel = getattr(message, "channel", None)
    guild_id = getattr(guild, "id", None)
    channel_id = getattr(channel, "id", None) or getattr(message, "channel_id", None)
    message_id = getattr(message, "id", None)
    return guild_id, channel_id, message_id


def encode_menu_session(menu) -> tuple[str, dict[str, Any]]:
    """Capture a posted TaxonMenu/CountMenu and its source state."""
    message = getattr(menu, "message", None)
    if message is None:
        raise ValueError("Cannot persist a menu without a posted message")
    guild_id, channel_id, message_id = _message_ids(message)
    if channel_id is None or message_id is None:
        raise ValueError("Cannot persist a menu without message identifiers")
    key = menu_session_key(guild_id, channel_id, message_id)
    author = getattr(menu, "author", None)
    author_id = getattr(author, "id", None)
    timeout = getattr(menu, "_session_full_timeout", None) or menu.timeout
    state: dict[str, Any] = {
        "version": MENU_SESSION_VERSION,
        "guild_id": guild_id,
        "channel_id": channel_id,
        "message_id": message_id,
        "author_id": author_id,
        "for_place": bool(getattr(menu, "for_place", False)),
        "timeout": float(timeout) if timeout else None,
    }
    if isinstance(menu, TaxonMenu):
        state["menu_kind"] = "taxon"
        state["source"] = encode_taxon_source(menu.source)
        related_embed = getattr(menu, "related_embed", None)
        state["related_embed"] = related_embed.to_dict() if related_embed else None
    elif isinstance(menu, CountMenu):
        state["menu_kind"] = "count"
        state["source"] = encode_count_source(menu.source)
    else:
        raise ValueError(f"Unsupported menu type: {type(menu)!r}")
    return key, state


class MenuSessions:
    """Session hooks attached to menus; uses the menu's live cog."""

    async def save(self, menu) -> None:
        cog = getattr(menu, "cog", None)
        if cog is None or getattr(cog, "_workspace_init_error", None) is not None:
            return
        try:
            key, state = encode_menu_session(menu)
            timeout = state.get("timeout")
            if not timeout:
                return
            expires_at = (
                datetime.now(timezone.utc) + timedelta(seconds=timeout)
            ).isoformat()
            await cog.config.set_menu_session(
                key, state["menu_kind"], state, expires_at
            )
            menu.session_key = key
            full_timeout = getattr(menu, "_session_full_timeout", None)
            if full_timeout and menu.timeout != full_timeout:
                # A restored menu starts with its remaining lifetime; the
                # first accepted interaction restores the full inactivity
                # window, matching discord.py's own timeout refresh.
                menu.timeout = full_timeout
            register_live_menu(getattr(cog, "bot", None), key, menu)
        except Exception:  # noqa: BLE001 - a persistence failure must not break a click
            logger.exception("Could not persist menu session for %r", menu)

    async def delete(self, menu) -> None:
        key = getattr(menu, "session_key", None)
        if key is None:
            with contextlib.suppress(Exception):
                key, _ = encode_menu_session(menu)
        if key is None:
            return
        cog = getattr(menu, "cog", None)
        bot = getattr(cog, "bot", None)
        unregister_live_menu(bot, key)
        if cog is None or getattr(cog, "_workspace_init_error", None) is not None:
            return
        try:
            await cog.config.delete_menu_session(key)
        except Exception:  # noqa: BLE001 - stale cog may have a closed store
            logger.debug("Could not delete menu session %s", key, exc_info=True)


def _parse_expiry(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _safe_partial_message(cog, state: dict):
    try:
        guild_id = state.get("guild_id")
        channel_id = state.get("channel_id")
        message_id = state.get("message_id")
        if not channel_id or not message_id:
            return None
        messageable = cog.bot.get_partial_messageable(channel_id, guild_id=guild_id)
        return messageable.get_partial_message(message_id)
    except Exception:  # noqa: BLE001 - best effort only
        return None


async def _discard_menu_session(cog, key: str, message=None) -> None:
    with contextlib.suppress(Exception):
        await cog.config.delete_menu_session(key)
    if message is not None:
        with contextlib.suppress(discord.HTTPException):
            await message.edit(view=None)


async def _discard_menu_state(cog, key: str, state) -> None:
    message = _safe_partial_message(cog, state) if isinstance(state, dict) else None
    await _discard_menu_session(cog, key, message)


def _resolve_author(cog, guild, author_id: Optional[int]):
    if not author_id:
        return None
    if guild is not None:
        author = guild.get_member(author_id)
        if author is not None:
            return author
    author = cog.bot.get_user(author_id)
    if author is not None:
        return author
    return discord.Object(id=author_id)


async def _restore_menu_session(
    cog, key: str, row: dict[str, Any], now: datetime
) -> bool:
    kind = row.get("menu_kind")
    state = row.get("state")
    if not isinstance(state, dict) or state.get("version") != MENU_SESSION_VERSION:
        logger.info("Discarding unknown menu session %s", key)
        await _discard_menu_state(cog, key, state)
        return False
    if state.get("menu_kind") != kind:
        logger.info("Discarding mismatched menu session %s", key)
        await _discard_menu_state(cog, key, state)
        return False
    expires_at = _parse_expiry(row.get("expires_at"))
    if expires_at is None or expires_at <= now:
        await _discard_menu_session(cog, key, _safe_partial_message(cog, state))
        return False
    remaining = (expires_at - now).total_seconds()
    message_id = state.get("message_id")
    channel_id = state.get("channel_id")
    author_id = state.get("author_id")
    if not message_id or not channel_id or not author_id:
        logger.info("Discarding incomplete menu session %s", key)
        await _discard_menu_state(cog, key, state)
        return False
    guild_id = state.get("guild_id")
    guild = cog.bot.get_guild(guild_id) if guild_id else None
    channel = None
    if guild is not None:
        channel = guild.get_channel(channel_id)
    if channel is None:
        channel = cog.bot.get_channel(channel_id)
    author = _resolve_author(cog, guild, author_id)
    messageable = cog.bot.get_partial_messageable(channel_id, guild_id=guild_id)
    message = messageable.get_partial_message(message_id)
    red_ctx = PartialContext(
        bot=cog.bot,
        guild=guild,
        channel=channel or messageable,
        author=author,
        message=message,
        cog=cog,
    )
    async with cog.inat_client.set_ctx_from_user(
        red_ctx, author=author, cog=cog
    ) as inat_client:
        if kind == "taxon":
            core_source = decode_taxon_source(state.get("source"), inat_client)
            source = TaxonSource(
                core_source.formatter, with_ancestors=core_source.with_ancestors
            )
            related_state = state.get("related_embed")
            related_embed = (
                discord.Embed.from_dict(related_state) if related_state else None
            )
            menu = TaxonMenu(
                inat_client=inat_client,
                source=source,
                cog=cog,
                message=message,
                for_place=bool(state.get("for_place")),
                image_number=source.formatter.image_number,
                related_embed=related_embed,
                timeout=remaining,
                session_hooks=cog.menu_sessions,
            )
        elif kind == "count":
            core_source = decode_count_source(state.get("source"), inat_client)
            source = CountSource(
                count=core_source.count, formatter=core_source.formatter
            )
            source.formatter.source = source
            menu = CountMenu(
                cog=cog,
                inat_client=inat_client,
                source=source,
                for_place=bool(state.get("for_place")),
                timeout=remaining,
                session_hooks=cog.menu_sessions,
            )
            menu._add_buttons()
        else:
            raise ValueError(f"Unknown menu kind: {kind!r}")
        menu.ctx = red_ctx
        menu.author = author
        menu.bot = cog.bot
        menu.message = message
        menu.session_key = key
        menu._session_full_timeout = state.get("timeout")
        cog.bot.add_view(menu, message_id=message_id)
        register_live_menu(cog.bot, key, menu)
    return True


async def restore_menu_sessions(cog) -> int:
    """Rebuild unexpired posted menus after a process restart."""
    if getattr(cog, "_workspace_init_error", None) is not None:
        return 0
    now = datetime.now(timezone.utc)
    try:
        sessions = await cog.config.all_menu_sessions()
    except Exception:  # noqa: BLE001 - startup must not fail over menu state
        logger.exception("Could not read persisted menu sessions")
        return 0
    restored = 0
    for key, row in sessions.items():
        if has_live_menu(cog.bot, key):
            # A cog reload leaves the old views registered; their own
            # interaction_check revives them, so do not replace them here.
            continue
        try:
            if await _restore_menu_session(cog, key, row, now):
                restored += 1
        except Exception:  # noqa: BLE001 - isolate one bad menu state
            logger.exception("Could not restore menu session %s", key)
            await _discard_menu_state(cog, key, row.get("state"))
    if restored:
        logger.info("Restored %s posted menu session(s)", restored)
    return restored
