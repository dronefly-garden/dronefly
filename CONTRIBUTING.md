# Contributing to Dronefly

`dronefly` is the primary repository for the Dronefly project. Over time, platform-agnostic
domain logic and specialized layers are extracted into dedicated repositories under the
`dronefly-garden` organization:

- **`dronefly`** — Main repository and Red-DiscordBot cog implementation.
- **`dronefly-core`** — Platform-agnostic domain models, iNaturalist services, and persistence.
- **`dronefly-discord`** — Shared Discord helpers, formatters, and UI components (Red & `discord.py`).
- **`dronefly-cli`** — Command-line interface frontend.
- **`dronefly-miner`** — Fast full-text search of large datasets from iNaturalist and other sources.
- **`bombus`** — Standalone `discord.py` bot port.
- **`dronefly-doc`** — Project documentation (Read the Docs).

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

## Development Standards

- **Python & Packaging:** Python 3.11+ managed with `uv` workspaces (`uv_build`).
- **Code Quality:** Format with `black`, lint with `flake8` / `pylint`, and run security checks with `bandit` (`pre-commit` runs these automatically).
- **Testing:** Add or update `pytest` unit tests for new behavior (`uv run pytest`).
- **Commits:** Prefer small, tightly scoped pull requests with clear commit messages (`feat:`, `fix:`, `refactor:`, `docs:`, `chore:`).
