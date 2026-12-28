[![Red cogs](https://img.shields.io/badge/Red--DiscordBot-cogs-red.svg)](https://github.com/Cog-Creators/Red-DiscordBot/tree/V3/develop)
[![discord.py](https://img.shields.io/badge/discord-py-blue.svg)](https://github.com/Rapptz/discord.py)
[![ReadTheDocs](https://img.shields.io/readthedocs/dronefly/latest?label=documentation)](https://dronefly.readthedocs.io)

# Dronefly bot

Dronefly is a bot for naturalists that gives users access to
[iNaturalist](https://www.inaturalist.org) on [Discord](https://discord.com)
chat. It is developed and maintained by the Dronefly Project team.

The Dronefly Discord bot is the first thing we've built — and still our main
application. The framework we're building out of its components is what will let
us build the rest: other chat platforms, chat-style interfaces, and biodiversity
platforms.

## The Dronefly Project

The Dronefly Project's code lives in the
[dronefly-garden](https://github.com/dronefly-garden) organization on GitHub. The
`dronefly` organization name was already taken, so the repositories are published
under `dronefly-garden`, while the project itself is the Dronefly Project and its
maintainers are the Dronefly Project team.

## Installing inatcog

**`inatcog` cannot be installed with Red's Downloader (`[p]cog install`) at
present.** The 0.7 libraries are published to PyPI as pre-releases, but the
cog's dependency floors conflict with the pins Red itself carries: Red 3.5.25
and later pin `filelock==3.16.1`, while this cog requires the security fixes in
`filelock` 4.x. Restoring Downloader installs is planned for Red's 3.6 release,
whose updated pins (aiohttp 3.14, filelock 4.x) are the ones this cog needs.

The last revision that still installs is the `legacy-0.6` branch: see
[Installing from the legacy-0.6 branch](INSTALL.md#installing-from-the-legacy-06-branch).
That is 0.6-era code, superseded by the 0.7 rewrite - we do not run it and do
not support it. `ebirdcog` is unaffected and installs normally.

To run the 0.7 code itself without the Downloader, run it from a checkout - the
way the Dronefly bots do: see
[Running from a checkout](INSTALL.md#running-from-a-checkout).

## Documentation

- [Dronefly Bot Wiki](https://github.com/dronefly-garden/dronefly/wiki)
- [Dronefly Project Documentation](https://dronefly.readthedocs.io/)
- [Dronefly Contributors](https://github.com/dronefly-garden/dronefly/blob/main/CONTRIBUTORS.md)
- [Dronefly Privacy Policy](https://github.com/dronefly-garden/dronefly/blob/main/PRIVACY-POLICY.md)
- [Dronefly Self-hosted Installation](https://github.com/dronefly-garden/dronefly/blob/main/INSTALL.md)
- [Contributing and workspace setup](https://github.com/dronefly-garden/dronefly/blob/main/CONTRIBUTING.md)

## Support and Development

Join the Dronefly support Discord server with this invite
https://discord.gg/pUbZFDbDdD if:

- you own a Discord server and want Dronefly on it
- you already use Dronefly and need support
- you want to be involved with Dronefly development

## iNaturalist Discord Community

Dronefly was made by and for members of the iNaturalist Discord server. You
are welcome to join our community using this invite link:
https://discord.gg/uskv2yx

## TODO

Check the [Issues](https://github.com/dronefly-garden/dronefly/issues) for a comprehensive list of TODO items that are either already actionable, or on their way to becoming so.
