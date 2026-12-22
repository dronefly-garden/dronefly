"""Converters for command arguments."""

import argparse
import re
from typing import NamedTuple

import discord
from dronefly.core.parsers.natural import NaturalParser
from dronefly.core.query.query import Query
from dronefly.discord.users import MemberLookupError, convert_member
from redbot.core.commands import (
    BadArgument,
    Context,
    Converter,
)

from ..common import DEQUOTE


class MemberConverter(NamedTuple):
    """Context-aware member converter."""

    member: discord.Member

    @classmethod
    async def convert(cls, ctx: Context, arg: str):
        """Find best match for member from recent messages."""
        try:
            return cls(await convert_member(ctx, arg))
        except MemberLookupError as err:
            raise BadArgument(str(err)) from err


class QuotedContextMemberConverter(Converter):
    """Convert possibly quoted arg by dropping double-quotes."""

    async def convert(self, ctx, argument):
        dequoted = re.sub(DEQUOTE, r"\1", argument)
        return await MemberConverter.convert(ctx, dequoted)


class InheritableBoolConverter(Converter):
    """Convert truthy or 'inherit' to True, False, or None (inherit)."""

    async def convert(self, ctx, argument):
        lowered = argument.lower()
        if lowered in ("yes", "y", "true", "t", "1", "enable", "on"):
            return True
        if lowered in ("no", "n", "false", "f", "0", "disable", "off"):
            return False
        if lowered in ("i", "inherit", "inherits", "inherited"):
            return None
        raise BadArgument(f'{argument} is not a recognized boolean option or "inherit"')


class ServerScopeConverter(Converter):
    """Convert server scope to True, False, or None (threads)."""

    async def convert(self, ctx, argument):
        lowered = argument.lower()
        if lowered in ("yes", "y", "true", "t", "1", "enable", "on"):
            return True
        if lowered in ("no", "n", "false", "f", "0", "disable", "off"):
            return False
        if lowered in ("t", "thread", "threads"):
            return None
        raise BadArgument(f'{argument} is not a recognized boolean option or "threads"')


class NoExitParser(argparse.ArgumentParser):
    """Handle default error as bad argument, not sys.exit."""

    def error(self, message):
        raise BadArgument("Query not understood") from None


class NaturalQueryConverter(Query):
    """Convert query with natural language filters via argparse."""

    @classmethod
    # pylint: disable=unused-argument
    async def convert(cls, ctx: Context, argument: str):
        """Parse argument into compound taxon query."""

        try:
            parser = NaturalParser(return_class=cls)
            return parser.parse(argument)
        except ValueError as err:
            raise BadArgument(str(err)) from err
