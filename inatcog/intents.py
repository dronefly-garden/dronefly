"""Optional privileged intents the cog can use, and how it discloses them.

Red 3.5 reads ``optional_privileged_intents`` from ``info.json`` (see the
adjacent file) and shows the reasons to whoever installs the cog, and the
end-user data statement covers them via `,mydata`.

The intents really are optional: the affected features degrade rather than
break, so nothing here refuses or blocks a setting. We only make the
degradation visible - once to the bot owner in the log at startup, and again
wherever a setting or status for an affected feature is shown.

Privileged intents are reserved for optional features only: the existing
Message Content features (autoobs and `.taxon.`) and Guild Members features
(membership lists/status), and new optional features using the same mechanics
(e.g. listening for another special markup or URL and auto-responding). They
are not a new required way to use the bot. Prefer a no-intent path for anything
a privileged feature provides; see issue #214
(https://github.com/dronefly-garden/dronefly/issues/214) for an example of
emulating reply chains with saved references and parsing member messages' iNat
URLs without privileged Message Content.

A ``@commands.Cog.listener()`` does not make a feature privileged by itself:
for example ``inatcog.listeners.on_raw_message_delete`` and
``on_raw_bulk_message_delete`` clean up menu sessions under the non-privileged
``guild_messages`` intent from ID-only payloads and need no Message Content.
"""

import logging
from typing import Dict, Mapping, NamedTuple, Optional

import discord
from redbot.core import commands

logger = logging.getLogger("red.dronefly." + __name__)


class OptionalIntent(NamedTuple):
    """A privileged intent the cog can use, described for humans."""

    label: str
    """How Discord names the intent in the developer portal."""

    feature: str
    """What is unavailable without the intent."""


OPTIONAL_INTENTS: Mapping[str, OptionalIntent] = {
    "members": OptionalIntent(
        label="Guild Members",
        feature="membership lists and member status",
    ),
    "message_content": OptionalIntent(
        label="Message Content",
        feature="automatic observation displays (autoobs) and .taxon. lookup",
    ),
}


def missing_optional_intents(intents: discord.Intents) -> Dict[str, OptionalIntent]:
    """Return the optional intents this bot lacks, keyed by intent name."""
    return {
        name: intent
        for name, intent in OPTIONAL_INTENTS.items()
        if not getattr(intents, name)
    }


def missing_intent_message(name: str) -> str:
    """Explain what is unavailable without the named optional intent."""
    intent = OPTIONAL_INTENTS[name]
    return (
        f"The bot's {intent.label} privileged intent is not enabled, so these "
        f"features are unavailable: {intent.feature}. An admin of the bot can "
        "enable it in the Discord developer portal and restart the bot."
    )


def intent_notice(intents: discord.Intents, name: str) -> Optional[str]:
    """Return the notice for a missing optional intent, or None if it is enabled."""
    if getattr(intents, name):
        return None
    return missing_intent_message(name)


async def send_with_notice(ctx: commands.Context, text: str, name: str) -> None:
    """Send a setting or status line, adding a notice if the intent is off."""
    notice = intent_notice(ctx.bot.intents, name)
    await ctx.send(f"{text}\n{notice}" if notice else text)


def log_missing_optional_intents(intents: discord.Intents) -> None:
    """Log one warning per missing optional intent, once startup has finished."""
    for name in missing_optional_intents(intents):
        logger.warning("%s", missing_intent_message(name))
