"""The optional privileged intents: notices, startup warnings, and help text."""

import logging
from types import SimpleNamespace

import discord
import pytest

from inatcog.inatcog import INatCog
from inatcog.intents import (
    OPTIONAL_INTENTS,
    intent_notice,
    log_missing_optional_intents,
    missing_intent_message,
    missing_optional_intents,
    send_with_notice,
)

LOGGER = "red.dronefly.inatcog.intents"

MESSAGE_CONTENT_HELP = [
    "describe_autoobs",
    "describe_dot_taxon",
    "set_autoobs",
    "set_autoobs_preview",
    "set_autoobs_server",
    "set_autoobs_server_preview",
    "set_dot_taxon",
    "dot_taxon_server",
    "show_autoobs",
    "show_dot_taxon",
]
GUILD_MEMBERS_HELP = ["user", "user_list"]


def _intents(**enabled) -> discord.Intents:
    return discord.Intents(guilds=True, messages=True, **enabled)


@pytest.mark.parametrize(
    ("members", "message_content", "expected"),
    [
        (True, True, set()),
        (False, True, {"members"}),
        (True, False, {"message_content"}),
        (False, False, {"members", "message_content"}),
    ],
)
def test_missing_optional_intents(members, message_content, expected):
    intents = _intents(members=members, message_content=message_content)
    assert set(missing_optional_intents(intents)) == expected


def test_notice_is_absent_when_the_intent_is_enabled():
    assert intent_notice(_intents(members=True), "members") is None


@pytest.mark.parametrize("name", sorted(OPTIONAL_INTENTS))
def test_notice_names_the_intent_and_what_is_unavailable(name):
    notice = intent_notice(_intents(members=False, message_content=False), name)
    assert notice == missing_intent_message(name)
    assert OPTIONAL_INTENTS[name].label in notice
    assert OPTIONAL_INTENTS[name].feature in notice


def test_startup_warns_once_per_missing_intent(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        log_missing_optional_intents(_intents(members=False, message_content=False))
    logged = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert len(logged) == len(OPTIONAL_INTENTS)
    for name in OPTIONAL_INTENTS:
        assert any(OPTIONAL_INTENTS[name].label in line for line in logged)


def test_startup_is_silent_when_the_intents_are_enabled(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        log_missing_optional_intents(_intents(members=True, message_content=True))
    assert [r for r in caplog.records if r.name == LOGGER] == []


@pytest.mark.parametrize("command_name", MESSAGE_CONTENT_HELP)
def test_message_content_features_mention_the_intent_in_help(command_name):
    command = getattr(INatCog, command_name)
    assert "Message Content" in command.help


@pytest.mark.parametrize("command_name", GUILD_MEMBERS_HELP)
def test_membership_features_mention_the_intent_in_help(command_name):
    command = getattr(INatCog, command_name)
    assert "Guild Members" in command.help


class _FakeContext:
    """Just enough of a context for `send_with_notice`."""

    def __init__(self, intents: discord.Intents) -> None:
        self.bot = SimpleNamespace(intents=intents)
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)


@pytest.mark.asyncio(loop_scope="session")
async def test_setting_line_gets_the_notice_appended_when_intent_is_off():
    ctx = _FakeContext(_intents(message_content=False))
    await send_with_notice(ctx, "Channel .taxon. lookup is on.", "message_content")
    assert ctx.sent == [
        "Channel .taxon. lookup is on.\n" + missing_intent_message("message_content")
    ]


@pytest.mark.asyncio(loop_scope="session")
async def test_setting_line_is_unchanged_when_intent_is_on():
    ctx = _FakeContext(_intents(message_content=True))
    await send_with_notice(ctx, "Channel .taxon. lookup is on.", "message_content")
    assert ctx.sent == ["Channel .taxon. lookup is on."]
