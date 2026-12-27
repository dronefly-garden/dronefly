# Dronefly cog repository

**Dronefly** bot is based on [Red Discord
Bot](https://github.com/Cog-Creators/Red-DiscordBot). Its iNaturalist and
eBird commands are provided from two cogs, `inatcog` and `ebirdcog`
respectively.

While some developers and some users may have an interest in running their
own Dronefly instance, most will find it simplest to just use Dronefly
bot on Discord. You don't need to download anything from this site to do
that.

Otherwise, if you do want to run your own bot, there are two ways to run the cogs:

- **From a checkout** - the way the Dronefly bots themselves run, and the one that works
  today: one virtualenv carrying Red from our fork and the `dronefly-*` libraries, with the
  cog loaded by path. See [Running from a checkout](#running-from-a-checkout).
- **In your own Red install, through Red's Downloader** - the usual cog route, but
  `inatcog` cannot be installed that way right now. See
  [Installing Dronefly cogs](#installing-dronefly-cogs).

# Running from a checkout

The cog is loaded from the `dronefly` checkout by path (`[p]addpath`), so it needs the
virtualenv that `setup.sh` in this repository builds: that is the one that has Red from
our fork and the `dronefly-core`, `dronefly-discord` and `dronefly-miner` libraries
installed editable from the sibling checkouts. Those are the versions the 0.7 code needs,
and they are not on PyPI yet.

**Prerequisites:** `git` and [`uv`](https://docs.astral.sh/uv) (Python 3.11 comes from uv),
plus a Discord bot application and token as for any Red bot.

## 1. Get the workspace

```
git clone https://github.com/dronefly-garden/dronefly
cd dronefly
./setup.sh
```

`setup.sh` clones `dronefly-monorepo` and the sibling checkouts next to `dronefly` (including
`Red-DiscordBot`, our fork), syncs the single virtualenv `dronefly-monorepo/.venv` with
`uv sync --locked`, and installs the git hooks. `dronefly-monorepo` is the directory you
run Red from; `./setup.sh status` reports what is there, `./setup.sh help` lists the options.

## 2. Create and start a Red instance

```
cd ../dronefly-monorepo
uv run redbot-setup
uv run redbot <Instance>
```

`redbot-setup` is Red's usual wizard (instance name, data path, token, owner) - see
https://red-discordbot.readthedocs.io/en/latest/setup.html. `uv run` uses the monorepo
virtualenv, so the instance runs on our Red fork with the `dronefly-*` libraries available.

## 3. Load the cog

In Discord, as the bot owner:

```
[p]addpath /path/to/dronefly
[p]load inatcog
```

`[p]addpath` takes the directory that holds the cog folders (`inatcog/`, `ebirdcog/`), which
in the layout above is the `dronefly` checkout itself. It is remembered across restarts,
and `[p]paths` lists it. Load `ebirdcog` too if you want it:

```
[p]load ebirdcog
```

`inatcog` works without the two optional privileged intents. Enable **Guild Members** and
**Message Content** in the Discord developer portal if you want membership status in user
lists and the `autoobs` / `dot_taxon` listeners.

Taxon name autocompletion needs its database built once, from the same virtualenv:

```
uv run --directory ../dronefly-monorepo dronefly-miner build
```

See https://github.com/dronefly-garden/dronefly-miner.

## Updating

From the `dronefly` checkout:

```
./setup.sh update      # fast-forwards every checkout, re-syncs the virtualenv
./setup.sh status      # branches, HEADs, local changes, venv versions
```

### load, reload or restart

What to run in Discord depends on what moved:

| what changed | command |
|---|---|
| `inatcog/` itself - the cog's own code | `[p]reload inatcog` |
| `dronefly-core`, `dronefly-discord`, `dronefly-miner`, `Red-DiscordBot`, or a dependency in the venv | `[p]restart` |
| the cog is not loaded yet (first install, or after `[p]unload`) | `[p]load inatcog` |

`[p]reload` unloads the cog and re-imports everything under `inatcog/`, so edits inside the
cog package are picked up. The libraries are separate packages, installed editable from the
sibling checkouts and imported once into the running process - a reload does not re-read
them - so **any `./setup.sh update` that touches `dronefly-*` or `Red-DiscordBot` needs
`[p]restart`**. When in doubt, restart. `ebirdcog` follows the same rules (`[p]reload
ebirdcog`).

### Making `[p]restart` work

`[p]restart` quits with exit code 26 and leaves it to whatever started the bot to bring it
back; `[p]shutdown` (exit 0) stops it for good. Three ways to have that handled:

- **The launcher** - start the bot with `dronefly-bots/bin/run_dev_bot <Instance>` (next to
  the checkouts): it relaunches on exit code 26 and stops on any other. It runs Red with
  `--mentionable --dev` (Red's developer commands), as our development instances do.
- **systemd** - the unit in `dronefly-bots/systemd/red@.service` has
  `RestartForceExitStatus=26`, so `[p]restart` works under it; `systemctl restart
  red@<Instance>` works too.
- **A bare `uv run redbot <Instance>`** - `[p]restart` just exits the process, and you
  start it again yourself.

## Notes

- **`[p]addpath` only works inside this virtualenv.** Adding the checkout to a separate Red
  install will not import: the `dronefly-*` libraries are not on PyPI yet, and the 0.7 code
  needs the dependency pins our Red fork carries.
- This is the 0.7 development line, which is alpha and can break between commits.
- Keep the checkout outside the instance's data directory - `[p]addpath` refuses a path
  inside it.

# Installing Dronefly cogs

**Caveat: Dronefly is in alpha stage of development and may break from one release to the next. At particular times in the development cycle, the cog may be uninstallable from the cog repo or contain regressions. Reach out to us on the [Support and Development Discord](README.md#support-and-development) if you need assistance.**

**`inatcog` is uninstallable at present.** The 0.7 development code needs library
versions that are not published yet, and its dependency floors conflict with the
pins Red itself carries (Red 3.5.25 and later pin `filelock==3.16.1`, while this
cog requires the security fixes in `filelock` 4.x). Restoring Downloader
installs is planned for Red's 3.6 release, whose updated pins (aiohttp 3.14,
filelock 4.x) are the ones this cog needs, together with publishing the 0.7
libraries. `ebirdcog` has no such problem and installs normally.

To run the 0.7 code today, run it from a checkout instead - see
[Running from a checkout](#running-from-a-checkout).

## Prerequisites

1. Install Red Bot V3: https://red-discordbot.readthedocs.io/en/latest/index.html
2. Create a bot instance and start it.
3. Load the Red V3 downloader cog:
```
[p]load downloader
```

## inatcog

The Downloader installs `inatcog` from the repository's default branch, whose
requirements pin library versions that are not on PyPI, so `[p]cog install`
fails with `No matching distribution found`. Until the 0.7 line is installable
again, install the last revision that still is.

### Installing from the legacy-0.6 branch

The `legacy-0.6` branch is the 0.6 line of the cog - the last revision whose
requirements resolve from PyPI. Add it as a repo and install from there:

```
[p]repo add Dronefly-legacy https://github.com/dronefly-garden/dronefly legacy-0.6
[p]cog install Dronefly-legacy inatcog
[p]load inatcog
```

If you previously added the `Dronefly` repo, you can leave it in place: the
branch above is added under a different name, and only the repo you install from
matters. `[p]repo delete Dronefly` removes the unused one; it does not uninstall
the cog.

Caveats:

- **Unsupported.** This is 0.6-era code, superseded by the 0.7 rewrite. We do
  not run it, we do not fix bugs in it, and we do not backport later security
  floors to it.
- **It pulls an extra copy of Red into the Downloader library directory.** The
  branch requires `Red-DiscordBot>=3.5.24,<3.6`, which now resolves to 3.5.24
  (3.5.25 and later pin `filelock==3.16.1`). That copy is inert - the library
  directory is appended to `sys.path` after the bot's own environment - but it
  is disk space you did not ask for.

### Taxon name autocompletion

Taxon name autocompletion in some `inatcog` commands
is supported via a database that must be built
separately. See:

https://github.com/dronefly-garden/dronefly-miner

If the database is absent, users of slash commands
with a `taxon` parameter, such as `/taxon show`
will show an empty autocompletion select list. The
command will still work, though, returning a
"best match" for the text that was typed.

## ebirdcog

*Note: This cog is no longer being actively developed. It is still supported, but no new features will be added.*

Add the repo, then install & load ebirdcog:

```
[p]repo add Dronefly https://github.com/dronefly-garden/dronefly
[p]cog install Dronefly ebirdcog
[p]load ebirdcog
```

# Configuration

## inatcog

To configure `inatcog`, follow the [server owner guide](https://github.com/dronefly-garden/dronefly/wiki/Server-owner-guide)

## ebirdcog

Before you can access the eBird API, you must [generate an eBird API key](https://ebird.org/api/keygen) and set it in the [API key storage](https://docs.discord.red/en/stable/framework_apikeys.html) as follows (making sure to do this in DM so as to not expose the key to others!)

```
[p]set api ebird api_key,your-key-goes-here
```

Change default settings to values suitable for your bot, e.g.

```
[p]ebird setregion US-MA
[p]ebird setdays 7
```

Set a `[p]hybrids` global alias (as bot owner):

```
[p]load alias
[p]set global alias hybrids ebird hybrids
```

An example command to verify the alias works:

```
[p]hybrids US-MA 7
```

> **Hybrids in US-MA from past 7 days** \
> **Mallard x American Black Duck** \
> · 12:25, 18 Sep: 2 at 210 Herring Creek Rd, Edgartown US-MA (41.3515,-70.5317)

*Tip: Hybrids are uncommon in some regions & some times of year. Try a larger # of days (up to 30) and/or a more interesting part of the world with greater hybrid activity year-round (e.g. BR for Brazil)*

```
[p]hybrids BR 30
```

> **Hybrids in BR from past 30 days** \
> **Red-capped x Crimson-fronted Cardinal** \
> · 14:47, 05 Oct: 1 at PE do Cantão--sede \
> **White-barred x Ochre-collared Piculet** \
> · 07:04, 04 Oct: 1 at Ponto De Escuta 01 - Parque Municipal Arthur Thomas, Londrina, Paraná, BR (-23,345, -51,137) \
> **White-barred x White-wedged Piculet** \
> · 07:10, 15 Sep: 1 at Ipeúna--Mata do vira-folha

*Tip: For scheduling execution of the hybrids command, use a scheduled command execution cog. We recommend `fifo` by Bobloy from the https://github.com/bobloy/Fox-V3 repository.*

