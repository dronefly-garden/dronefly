# How to Contribute to Dronefly

Dronefly is maintained by the Dronefly Project team. Contributions are welcome. Please
[join the Dronefly support Discord server](https://discord.gg/pUbZFDbDdD) and introduce
yourself.

`dronefly` is the primary repository for the Dronefly Project. The project's repositories
live in the [`dronefly-garden`](https://github.com/dronefly-garden) organization on GitHub:
the `dronefly` organization name was already taken, so the code is published under
`dronefly-garden` while the project itself is the Dronefly Project.

The Dronefly Discord bot is the first thing we've built — and still our main application.
The framework we're building out of its components is what will let us build the rest:
other chat platforms, chat-style interfaces, and biodiversity platforms.

Over time, platform-agnostic domain logic and specialized layers are extracted into
dedicated repositories:

- **`dronefly`** — Main repository and Red-DiscordBot cog implementation.
- **`dronefly-core`** — Platform-agnostic domain models, iNaturalist services, and persistence.
- **`dronefly-discord`** — Shared Discord helpers, formatters, and UI components (Red & `discord.py`).
- **`dronefly-cli`** — Command-line interface frontend.
- **`dronefly-miner`** — Fast full-text search of large datasets from iNaturalist and other sources.
- **`bombus`** — Standalone `discord.py` bot port.
- **`dronefly-doc`** — Project documentation (Read the Docs).

## Getting set up

Development and production share one layout: a `dronefly-monorepo` checkout whose parent
directory holds the sibling checkouts (`dronefly`, `dronefly-core`, `dronefly-discord`,
`dronefly-cli`, `dronefly-miner`, `dronefly-doc`, `dronefly-bots`, `Red-DiscordBot`), with
the single virtualenv in `dronefly-monorepo/.venv`.

From a clone of this repository (`dronefly`):

```
./setup.sh                 # or: ./setup.sh init - clone what is missing, sync the venv
./setup.sh status          # branches, HEADs, local changes, venv versions
./setup.sh update          # fast-forward every checkout, re-sync the venv
./setup.sh test            # run every test suite (or name repos: test core discord)
./setup.sh check           # uv lock --check in every repo + dependency-health checks
./setup.sh uplift PKG VER  # raise a dependency floor across the workspace (try --dry-run)
./setup.sh lint            # pre-commit run --all-files in the code checkouts
./setup.sh cli             # the Dronefly CLI (no arguments: the (=) prompt)
./setup.sh miner           # the Dronefly miner (e.g. miner build)
./setup.sh shell           # a shell where plain `uv run` uses the workspace venv anywhere
./setup.sh help            # all options
```

`init` clones the `dronefly-monorepo` root (its `pyproject.toml`, `uv.lock` and
`dronefly.code-workspace` are tracked there), clones whichever sibling checkouts are
missing, runs `uv sync --locked`, installs the pre-commit hooks, and writes per-checkout
VS Code settings where there are none. It never regenerates or overwrites a checkout that
already exists.

To work in a monorepo that already exists - the maintainers', say - point the script at
that root: `./setup.sh init --monorepo ~/work/dronefly-monorepo`. `--no-hooks` and
`--no-vscode` skip the two optional steps, and `--dry-run` prints the plan and changes
nothing.

`Red-DiscordBot` is our fork (`dronefly-garden/Red-DiscordBot`, branch `dronefly/3.5`), which the
bot's `pyproject.toml` resolves by path.

Each checkout keeps its own test suite (its own `tests/` package and pytest config), so the
suites run one repository at a time: `./setup.sh test` does that in the shared virtualenv,
or name the checkouts (`./setup.sh test core discord`). `./setup.sh run REPO CMD` runs any
other command inside a checkout with the same virtualenv, e.g.
`./setup.sh run core pytest -q tests/store_test.py`.

Dependency floor uplifts have their own verb: `./setup.sh uplift PACKAGE VERSION` raises a
package's `>=` floor in every pyproject that declares it (`dependencies` and
`tool.uv.constraint-dependencies`), mirrors `BASE_DEPS` and `inatcog/info.json`, relocks the
locks that carry the package, and verifies (`uv lock --check`, no unrelated lock changes,
`dep_health.py divergence`). It is deliberately narrow: it refuses internal matched-set
packages, pins and markers, caps the raise would cross, a package with no declared floor, and
disagreeing mirrors, and rolls back if a relock or check fails. `--dry-run` prints the plan;
`--commit` commits each changed repo.

The Dronefly CLI (`dronefly-cli`) has its own verb: `./setup.sh cli` opens its interactive
`(=)` prompt, `./setup.sh cli --help` lists its commands, and `init` / `import` / `export`
take the arguments shown there (`./setup.sh cli import workspace.toml --db ...`). The miner
works the same way: `./setup.sh miner build` (its database lives under
`~/.local/share/dronefly-miner`).

If you would rather type plain `uv run` after `cd`-ing into a checkout, start
`./setup.sh shell`: it activates the shared virtualenv and sets `UV_NO_PROJECT=1`, so
`cd ../dronefly-core && uv run pytest` uses that one environment from any directory and
never creates a per-repo `.venv`. Dependencies are still synced only from the monorepo
(`./setup.sh update`, or `uv sync` there) - a `uv sync` inside a checkout would make its own
environment.

### Dev loop: load, reload or restart

`[p]reload inatcog` picks up changes inside `inatcog/` (the cog package); anything outside
it - `dronefly-core`, `dronefly-discord`, `dronefly-miner`, `Red-DiscordBot`, the venv's
dependencies - stays imported in the running process and needs `[p]restart`. Start a dev
instance with `dronefly-bots/bin/run_dev_bot <Instance>` so `[p]restart` actually relaunches
it. `INSTALL.md` has the table and the other restart options.

## Branch Naming

Use lowercase `kebab-case` with a descriptive type prefix:

- `feature/<slug>` — New features or architectural capabilities
- `fix/<slug>` — Bug fixes
- `refactor/<slug>` — Code restructuring with no intended behavior change
- `docs/<slug>` — Documentation and contributor guidelines
- `chore/<slug>` — Maintenance, dependency updates, and release housekeeping

### Multi-Repo Branches

When a change spans multiple repositories:
1. Create branches **only in the repositories actively modified** for that step.
2. Use the **same branch name** across related repositories so paired PRs are easy to track.
3. Land and release upstream library changes (`dronefly-core`, `dronefly-discord`, `dronefly-miner`) before merging dependent changes in `dronefly`, `dronefly-cli`, or `bombus`.

## Development Tooling & Standards

- **Python & Packaging:** Python 3.11 (pinned) managed with `uv` (`uv_build`).
- **Code Style & Docstrings:** Format with `black`. Prefer NumPy-style docstrings on public classes, functions, and cross-repo interfaces.
- **Linting & Security:** Run `flake8`, `pylint`, and `bandit` via `pre-commit` (`.pre-commit-config.yaml`).
- **Testing:** Pure pytest (`def test_*` functions and fixtures, bare `assert`); `unittest.mock` is fine,
  `unittest.TestCase` is not. Run the suite of the repo you changed: `./setup.sh test <repo>` from
  the `dronefly` checkout.
- **Documentation:** Sphinx / Read the Docs (`dronefly-doc`).
- **Line endings:** everything is **LF** — in the blob, the index, and the worktree, on every OS.
  `.gitattributes` (`* text=auto eol=lf`), `.editorconfig`, and the `mixed-line-ending --fix=lf`
  pre-commit hook enforce it; do not commit CRLF.
- **Versioning:** the whole suite (`dronefly`, `dronefly-core`, `dronefly-discord`, `dronefly-cli`,
  `dronefly-miner`, `dronefly-doc`) shares one base version and ships as a matched set, developed on
  a `X.Y.Z.devN` series starting at `.dev1`. Bump every component, every pin, and
  `inatcog/info.json` `requirements` together, then relock each repo and the monorepo root.
- **Commits:** Prefer small, tightly scoped pull requests with clear commit messages (`feat:`, `fix:`, `refactor:`, `docs:`, `chore:`).

## Repository notes

- State lives in `dronefly-core`'s SQLite workspace DB, which for the bot sits in its Red data dir:
  `data/<instance>/cogs/INatCog/workspace.db` (`data_manager.cog_data_path(cog)`). That keeps it
  inside Red's instance backup and gives each bot instance its own DB and its own import. The
  standalone `~/.local/share/dronefly-core/workspace.db` belongs to `dronefly-cli` / dev runs. The
  Red `Config` import runs once per DB, gated by the `red_import_done` setting; do not delete the DB
  to re-run it.
- Member badges and full-member write permissions are computed, never stored: live Discord guild
  member + active `known_in` workspace membership + iNat observed-by for the workspace's
  `member_event` project. `known_all` never confers them, and a workspace without `member_event`
  has no badge.
- The iNat project record is fetched on demand through `INatAPI` (`cog.api.get_projects`); the
  pyinaturalist clients (`cog.inat_client`, `ctx.inat_client`) hold no project cache.
- Cog tests live in `inatcog/tests`; run `./setup.sh test` from this repository.
- All text files are LF (see *Line endings* above); check with `git ls-files --eol <path>`.
- Docs live with the thing they describe: design notes (`core-writable-workspace.md`,
  `workspace-toml-schema.md`) in `dronefly-core/docs/`, operations notes and runbooks in
  `dronefly-bots/docs/`, and the cross-repo backlog in `dronefly-monorepo/docs/backlog.md`.

## Donations

You can [BuyMeACoffee](https://www.buymeacoffee.com/SyntheticBee) if you like.
