"""One-time Red Config -> schema v5 SQLite workspace migration.

The bot loads a single shared ``LayeredWorkspace`` for the cog instance.
On first load (when the DB has no ``red_import_done`` cookie), it builds a
bundle from Red's ``settings.json`` via ``red_json_importer`` and applies
it with ``WorkspaceController.apply_bundle``. The store is then the only
source of truth; Red Config is used only by the pre-DB schema 2 -> 4
migration.
"""

import asyncio
import logging

logger = logging.getLogger("red.dronefly.workspace_migrate")

COOKIE_SETTING = "red_import_done"


async def migrate_red_json_to_store(store, *, instance_name: str) -> bool:
    """Import Red INatCog settings into the store once.

    Returns True if the import ran, False if it was already done or if
    there is nothing to import (no settings file).
    """
    # Cookie lives on the global workspace scope so re-imports are safe.
    resolved = await store.resolve_setting(COOKIE_SETTING, [("workspace", "global")])
    if resolved.value:
        return False

    from dronefly.core.workspace.red_json_importer import (
        build_from_red_settings_json,
        resolve_red_inat_settings_path,
    )

    try:
        settings_path = resolve_red_inat_settings_path(instance_name)
    except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
        logger.warning("Red settings.json not found for migration: %s", exc)
        return False

    try:
        bundle = await asyncio.to_thread(build_from_red_settings_json, settings_path)
    except FileNotFoundError as exc:
        # Nothing to import: a fresh install, or the cog was never configured.
        # Anything else (e.g. malformed JSON) is a real error and must surface.
        logger.warning("Nothing to import for %s: %s", instance_name, exc)
        return False
    if not bundle.scopes:
        # Red writes `{}` for a cog that has never stored anything. No cookie is
        # set, so anything configured in Red later is still imported once.
        logger.info(
            "Nothing to import for %s: %s has no configuration",
            instance_name,
            settings_path,
        )
        return False

    await store.apply_bundle(bundle)
    await store.set_setting(("workspace", "global"), COOKIE_SETTING, True)
    logger.info(
        "Imported %d scopes from %s into workspace",
        len(bundle.scopes),
        settings_path,
    )
    return True
