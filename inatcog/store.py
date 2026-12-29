"""Schema v5 SQLite implementation of the Red Config subset used by INatCog.

``WorkspaceConfig`` deliberately keeps the group/value call convention
(``config.guild(guild).autoobs()`` and ``.set(...)``), but there are no Red
reads: guild, channel and member values live in scoped settings, places and
projects in aliases, and users in profiles plus workspace memberships. Legacy
Red config is retained only for the historical schema 2 -> 4 migration.
"""

from copy import deepcopy
from typing import Any, Optional

from dronefly.core.models.workspace import LayeredWorkspace, ScopeKey


def _id(obj_or_id: Any) -> Any:
    return getattr(obj_or_id, "id", obj_or_id)


def _numeric_key(key: str) -> int | str:
    return int(key) if key.isdecimal() else key


def _server_id(value: Optional[list]) -> Optional[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    if value[0] != "workspace":
        return None
    raw = value[1]
    return int(raw) if str(raw).isdecimal() else raw


class WorkspaceValue:
    """One registered value in a group (get via call, write via ``set``)."""

    def __init__(self, group: "WorkspaceGroup", name: str):
        self.group = group
        self.name = name

    async def __call__(self):
        return await self.group.get_raw(self.name)

    async def set(self, value: Any) -> None:
        await self.group.write_value(self.name, value)

    async def clear(self) -> None:
        await self.group.clear(self.name)


class WorkspaceGroup:
    """A scope-backed Red Config group with its registered defaults."""

    def __init__(self, config: "WorkspaceConfig", kind: str, scope_key: ScopeKey):
        self.config = config
        self.kind = kind
        self.scope_key = scope_key

    @property
    def store(self) -> LayeredWorkspace:
        return self.config.store

    def __getattr__(self, name: str) -> WorkspaceValue:
        return WorkspaceValue(self, name)

    async def read_value(self, name: str, default: Any) -> Any:
        if self.kind == "guild" and name in ("places", "projects"):
            return await self.config.get_aliases(self.scope_key, name[:-1])
        if self.kind == "guild" and name == "event_projects":
            return await self.store.get_event_projects(scope_key=self.scope_key)
        if self.kind == "user":
            profile = await self.store.get_user_profile(self.scope_key)
            if name == "inat_user_id":
                return profile.inat_user_id if profile else default
            if name == "home":
                return profile.inat_place_id if profile else default
            if name == "lang":
                return profile.lang if profile else default
            if name == "known_all":
                return profile.known_all if profile else default
            if name == "known_in":
                memberships = await self.store.list_memberships_for_member(
                    self.scope_key, scope_namespace="workspace"
                )
                result = [
                    _numeric_key(m.scope_key[1])
                    for m in memberships
                    if m.active and m.scope_key is not None
                ]
                found, known_dm = await self.store.controller.get_setting(
                    self.scope_key, "known_dm"
                )
                if found and known_dm:
                    result.append(0)
                return result
        if name == "server":
            found, value = await self.store.controller.get_setting(self.scope_key, name)
            return _server_id(value) if found else default
        found, value = await self.store.controller.get_setting(self.scope_key, name)
        return value if found else default

    async def get_raw(self, name: str) -> Any:
        default = deepcopy(self.config.defaults[self.kind].get(name))
        return await self.read_value(name, default)

    async def write_value(self, name: str, value: Any) -> None:
        if self.kind == "guild" and name in ("places", "projects"):
            await self.config.set_aliases(self.scope_key, name[:-1], value)
            return
        if self.kind == "guild" and name == "event_projects":
            await self.config.set_events(self.scope_key, value)
            return
        if self.kind == "user":
            if name in ("home", "inat_user_id", "lang", "known_all"):
                field = "inat_place_id" if name == "home" else name
                await self.store.update_user_profile(self.scope_key, **{field: value})
                return
            if name == "known_in":
                await self.config.set_known_in(self.scope_key, value)
                return
        if name == "server":
            value = ["workspace", str(value)] if value is not None else None
        if value is None:
            await self.store.delete_setting(self.scope_key, name)
        else:
            await self.store.set_setting(self.scope_key, name, value)

    async def clear(self, name: str) -> None:
        default = deepcopy(self.config.defaults[self.kind].get(name))
        await self.write_value(name, default)

    def get_attr(self, name: str) -> WorkspaceValue:
        return WorkspaceValue(self, name)

    async def set_raw(self, name: str, *, value: Any) -> None:
        await self.write_value(name, value)

    async def clear_raw(self, name: str) -> None:
        await self.clear(name)

    async def all(self) -> dict:
        values = {
            name: await self.get_raw(name) for name in self.config.defaults[self.kind]
        }
        if self.kind == "user" and self.scope_key == ("user", "0"):
            return values
        if self.kind == "guild" and self.scope_key == ("workspace", "global"):
            return values
        for setting in await self.store.list_settings(self.scope_key):
            if setting.name not in values:
                values[setting.name] = setting.value
        return values


class WorkspaceConfig:
    """Async, writable scope config shared by all INatCog command mixins."""

    def __init__(self, store: LayeredWorkspace, legacy_config=None):
        self.store = store
        self.legacy_config = legacy_config
        self.defaults: dict[str, dict[str, Any]] = {
            "global": {},
            "guild": {},
            "channel": {},
            "member": {},
            "user": {},
        }
        self._global = WorkspaceGroup(self, "global", ("workspace", "global"))

    def _register(self, kind: str, **kwargs: Any) -> None:
        self.defaults[kind].update(deepcopy(kwargs))
        if self.legacy_config is not None:
            getattr(self.legacy_config, f"register_{kind}")(**kwargs)

    def register_global(self, **kwargs: Any) -> None:
        self._register("global", **kwargs)

    def register_guild(self, **kwargs: Any) -> None:
        self._register("guild", **kwargs)

    def register_channel(self, **kwargs: Any) -> None:
        self._register("channel", **kwargs)

    def register_member(self, **kwargs: Any) -> None:
        self._register("member", **kwargs)

    def register_user(self, **kwargs: Any) -> None:
        self._register("user", **kwargs)

    def guild(self, guild: Any) -> WorkspaceGroup:
        return self.guild_from_id(_id(guild))

    def guild_from_id(self, guild_id: Any) -> WorkspaceGroup:
        return WorkspaceGroup(self, "guild", ("workspace", str(guild_id)))

    def channel(self, channel: Any) -> WorkspaceGroup:
        return WorkspaceGroup(self, "channel", ("channel", str(_id(channel))))

    def member(self, member: Any) -> WorkspaceGroup:
        return WorkspaceGroup(
            self, "member", ("member", f"{member.guild.id}:{member.id}")
        )

    def user(self, user: Any) -> WorkspaceGroup:
        return self.user_from_id(_id(user))

    def user_from_id(self, user_id: Any) -> WorkspaceGroup:
        return WorkspaceGroup(self, "user", ("user", str(user_id)))

    def get_attr(self, name: str) -> WorkspaceValue:
        return self._global.get_attr(name)

    async def get_raw(self, name: str) -> Any:
        return await self._global.get_raw(name)

    async def set_raw(self, name: str, *, value: Any) -> None:
        await self._global.set_raw(name, value=value)

    async def clear_raw(self, name: str) -> None:
        await self._global.clear(name)

    async def all(self) -> dict:
        return await self._global.all()

    async def all_users(self) -> dict:
        result = {}
        for profile in await self.store.list_user_profiles():
            key = profile.user_scope_key or ("user", profile.user_key)
            result[_numeric_key(key[1])] = await WorkspaceGroup(self, "user", key).all()
        return result

    async def all_guilds(self) -> dict:
        result = {}
        for scope in await self.store.list_scopes(namespace="workspace"):
            if scope.key == "global":
                continue
            result[_numeric_key(scope.key)] = await WorkspaceGroup(
                self, "guild", scope.scope_key
            ).all()
        return result

    async def all_channels(self) -> dict:
        result = {}
        for scope in await self.store.list_scopes(namespace="channel"):
            result[_numeric_key(scope.key)] = await WorkspaceGroup(
                self, "channel", scope.scope_key
            ).all()
        return result

    async def all_members(self) -> dict:
        result = {}
        for scope in await self.store.list_scopes(namespace="member"):
            guild_id, user_id = scope.key.split(":", 1)
            result.setdefault(_numeric_key(guild_id), {})[_numeric_key(user_id)] = (
                await WorkspaceGroup(self, "member", scope.scope_key).all()
            )
        return result

    async def get_aliases(self, scope_key: ScopeKey, kind: str) -> dict[str, int]:
        return {
            alias.alias: alias.target_id
            for alias in await self.store.list_aliases(scope_key, kind=kind)
            if alias.target_id is not None
        }

    async def set_aliases(
        self, scope_key: ScopeKey, kind: str, aliases: dict[str, int]
    ) -> None:
        current = await self.store.list_aliases(scope_key, kind=kind)
        for alias in current:
            if alias.alias not in aliases:
                await self.store.delete_alias(scope_key, kind, alias.alias)
        for name, target_id in aliases.items():
            await self.store.set_alias(scope_key, kind, name, target_id=target_id)

    async def set_known_in(self, user_key: ScopeKey, guild_ids: list) -> None:
        memberships = await self.store.list_memberships_for_member(
            user_key, scope_namespace="workspace"
        )
        current = {
            m.scope_key for m in memberships if m.active and m.scope_key is not None
        }
        desired = {int(gid) for gid in guild_ids if int(gid) != 0}
        for scope_key in current:
            if int(scope_key[1]) not in desired:
                await self.store.remove_membership(scope_key, user_key)
        for guild_id in desired:
            await self.store.upsert_membership(
                ("workspace", str(guild_id)), user_key, active=True
            )
        if int(0) in {int(gid) for gid in guild_ids}:
            await self.store.set_setting(user_key, "known_dm", True)
        else:
            await self.store.delete_setting(user_key, "known_dm")

    async def _event_aliases(self, workspace_key: ScopeKey) -> dict:
        """Return {event scope: [aliases]} and {alias: event scope}."""
        by_scope: dict[ScopeKey, list[str]] = {}
        for link in await self.store.list_links(workspace_key):
            event_key = link.target_scope_key
            if link.relation != "owns_event" or not event_key:
                continue
            aliases = await self.store.list_aliases(event_key, kind="event")
            by_scope[event_key] = [alias.alias for alias in aliases]
        by_alias = {
            alias: event_key
            for event_key, aliases in by_scope.items()
            for alias in aliases
        }
        return by_scope, by_alias

    async def set_events(self, workspace_key: ScopeKey, events: dict) -> None:
        """Reconcile legacy event config with v5 event scopes and aliases."""
        by_scope, by_alias = await self._event_aliases(workspace_key)
        numeric_ids = [
            int(key[1].partition(":")[2])
            for key in by_scope
            if key[1].partition(":")[2].isdecimal()
        ]
        next_id = max(numeric_ids, default=0) + 1
        assigned: dict[ScopeKey, list[str]] = {}
        used: set[ScopeKey] = set()
        for abbrev, config in events.items():
            event_key = by_alias.get(abbrev)
            if event_key is None:
                event_key = ("event", f"{workspace_key[1]}:{next_id}")
                next_id += 1
                await self.store.link_scopes(
                    workspace_key, event_key, relation="owns_event"
                )
            assigned.setdefault(event_key, []).append(abbrev)
            used.add(event_key)
            values = dict(config)
            project_id = values.pop("project_id", None)
            if project_id is not None:
                values["inat_project_id"] = int(project_id)
            values["main"] = bool(values.get("main", False))
            for name, value in values.items():
                if value is None:
                    await self.store.delete_setting(event_key, name)
                else:
                    await self.store.set_setting(event_key, name, value)
            if abbrev == "ever":
                if values["main"]:
                    await self.store.set_setting(
                        workspace_key, "member_event", ["event", event_key[1]]
                    )
                else:
                    await self.store.delete_setting(workspace_key, "member_event")

        for event_key, aliases in by_scope.items():
            keep = assigned.get(event_key, [])
            for alias in aliases:
                if alias not in keep:
                    await self.store.delete_alias(event_key, "event", alias)
            if event_key not in used:
                if await self.store.member_event(workspace_key) == event_key:
                    await self.store.delete_setting(workspace_key, "member_event")
                await self.store.unlink_scopes(
                    workspace_key, event_key, relation="owns_event"
                )

        for event_key, aliases in assigned.items():
            project_id = await self.store.list_settings(event_key)
            project_id = next(
                (s.value for s in project_id if s.name == "inat_project_id"), None
            )
            for abbrev in aliases:
                await self.store.set_alias(
                    event_key, "event", abbrev, target_id=project_id
                )

    # --- Posted menu sessions (for revival after a restart) ---

    async def all_menu_sessions(self) -> dict[str, dict[str, Any]]:
        return await self.store.list_menu_sessions()

    async def get_menu_session(self, message_key: str) -> Optional[dict[str, Any]]:
        return await self.store.get_menu_session(message_key)

    async def set_menu_session(
        self,
        message_key: str,
        menu_kind: str,
        state: dict[str, Any],
        expires_at: str,
    ) -> None:
        await self.store.set_menu_session(message_key, menu_kind, state, expires_at)

    async def delete_menu_session(self, message_key: str) -> bool:
        return await self.store.delete_menu_session(message_key)

    async def prune_menu_sessions(self, before: str) -> int:
        return await self.store.prune_menu_sessions(before)
