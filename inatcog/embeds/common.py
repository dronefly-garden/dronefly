"""Module to make embeds."""

from functools import wraps

from dronefly.discord.embeds import (  # noqa: F401
    apologize,
    make_embed,
    sorry,
    MAX_EMBED_NAME_LEN,
)

from inatcog.common import make_decorator


class NoRoomInDisplay(Exception):
    """Size of embed exceeded."""


@make_decorator
def format_items_for_embed(function, max_len=MAX_EMBED_NAME_LEN):
    """Format items as delimited list not exceeding Discord length limits."""

    @wraps(function)
    def wrap_format_items_for_embed(*args, **kwargs):
        kwargs["max_len"] = max_len
        return function(*args, **kwargs)

    return wrap_format_items_for_embed
