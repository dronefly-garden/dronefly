"""One-time Red Config -> schema v5 SQLite workspace migration.

The bot loads a single shared ``LayeredWorkspace`` for the cog instance.
On first load (when the DB has no ``red_import_done`` cookie), it builds a
bundle from Red's ``settings.json`` via ``red_json_importer`` and applies
it with ``WorkspaceController.apply_bundle``. After that Red Config is a
read-only fallback (``ContextWorkspace`` / ``red_fallback``) until the
cutover is complete.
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

    await asyncio.to_thread
    bundle = build_from_red_settings_json(settings_path)
    if not bundle.scopes:
        return False

    await store.apply_bundle(bundle)
    await store.set_setting(("workspace", "global"), COOKIE_SETTING, True)
    logger.info(
        "Imported %d scopes from %s into workspace",
        len(bundle.scopes),
        settings_path,
    )
    return True
