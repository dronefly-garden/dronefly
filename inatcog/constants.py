"""Module for constants."""

from datetime import timedelta

COG_NAME = "iNat"
# ToDo: make this configurable:
# - currently only contains iNaturalist and Dronefly server ids
HUB_SERVERS = [525711945270296587, 615263302485803019]
# Cached reaction interactions (parsed embeds) are dropped after this long
# without use; Red's message cache has usually dropped the message by then.
INTERACTION_CACHE_TTL = timedelta(days=14)
