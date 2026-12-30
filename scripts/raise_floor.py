#!/usr/bin/env python3
"""Raise a dependency floor across the workspace - the simple, clean case.

`setup.sh uplift PACKAGE VERSION` runs this. It automates the routine security
advisory uplift (the pyarrow>=25.0.1 -> >=26.0.1 case):

- raises the `>=` floor of PACKAGE everywhere it is declared: each member's
  `project.dependencies` and every `tool.uv.constraint-dependencies` list
  (members and the monorepo root), the `BASE_DEPS` mirror in
  `dronefly/scripts/update_dev_deps.py`, and the bot's `inatcog/info.json`
  requirements mirror;
- relocks every repo whose `uv.lock` carries PACKAGE (and any repo whose
  pyproject changed);
- verifies `uv lock --check` in the monorepo and every lock-owning member, that
  every lock carrying PACKAGE resolves it at or above VERSION, that no other
  package changed version in any lock, and that the dep-health divergence check
  still passes.

It refuses the cases that are not a plain floor uplift, changing nothing:
internal matched-set packages (`dronefly-*`, Red), requirements that are not a
`>=` floor (exact pins, `~=`, markers, direct references), a floor that would
cross a `<` cap, a package with no declared floor (transitive-only), or a
mirror (`BASE_DEPS`, `inatcog/info.json`) that disagrees with its pyproject.

Any change is rolled back if a relock or check fails. Changes are left
uncommitted for review; `--commit` commits each repository whose files changed
(`--allow-other-changes` accepts lock changes to packages other than PACKAGE).

Usage: raise_floor.py [--monorepo DIR] [--dry-run] [--allow-other-changes]
                      [--commit] PACKAGE VERSION
"""

from __future__ import annotations

import argparse
import ast
import json
import shutil
import subprocess  # nosec B404
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import tomlkit
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

# .../dronefly/scripts/raise_floor.py
SCRIPT_DIR = Path(__file__).resolve().parent
DRONEFLY_DIR = SCRIPT_DIR.parent
DEFAULT_MONOREPO = (DRONEFLY_DIR / "../dronefly-monorepo").resolve()

MEMBER_REPOS = (
    "dronefly",
    "dronefly-core",
    "dronefly-discord",
    "dronefly-cli",
    "dronefly-miner",
    "dronefly-doc",
)
# The monorepo root plus every member that owns a uv.lock.
LOCK_REPOS = ("dronefly-monorepo", *MEMBER_REPOS)
# Members whose project.dependencies are mirrored in update_dev_deps.py's BASE_DEPS.
BASE_DEPS_REPOS = ("dronefly", "dronefly-discord", "dronefly-core", "dronefly-miner")
INTERNAL_PACKAGES = frozenset(
    canonicalize_name(name) for name in (*MEMBER_REPOS, "Red-DiscordBot")
)
UPDATE_DEV_DEPS = Path("scripts/update_dev_deps.py")
INATCOG_INFO = Path("inatcog/info.json")
DEP_HEALTH = Path("scripts/dep_health.py")


class Refusal(Exception):
    """Not a plain floor uplift; nothing has been changed."""


class Failure(Exception):
    """A relock or verification failed after edits; the caller rolls back."""


@dataclass(frozen=True)
class Edit:
    """One requirement string to raise, and where it lives."""

    repo: str  # the workspace repo that owns the file
    path: Path
    label: str  # human description of the location
    kind: str  # "toml" | "base-deps" | "info-json"
    old_spec: str
    new_spec: str
    toml_path: tuple[str, ...] = ()
    base_repo: str = ""


@dataclass
class Plan:
    package: str  # canonical name
    version: Version
    edits: list[Edit] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    affected: list[str] = field(default_factory=list)
    old_locks: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)


@dataclass(frozen=True)
class Workspace:
    monorepo: Path

    @property
    def root(self) -> Path:
        """The directory holding the monorepo and its sibling checkouts."""
        return self.monorepo.parent

    def repo_dir(self, repo: str) -> Path:
        """Resolve a checkout the way setup.sh's repo_dir does."""
        if repo == "dronefly-monorepo":
            return self.monorepo
        if repo == "dronefly":
            candidate = self.root / "dronefly"
            if (candidate / ".git").exists() or self.root.resolve() == DRONEFLY_DIR:
                return candidate
            return DRONEFLY_DIR
        return self.root / repo


def _requirement(spec: str) -> Requirement:
    try:
        return Requirement(spec)
    except InvalidRequirement as exc:
        raise Refusal(f"cannot parse requirement {spec!r}: {exc}") from exc


def raised_spec(req: Requirement, spec: str, version: Version) -> str | None:
    """Return ``spec`` with its ``>=`` floor raised to ``version``.

    None means the floor is already at or above ``version``. Anything that
    cannot be safely rewritten (exact pin, ``~=``, marker, direct reference, a
    floor missing or a cap it would cross) is a Refusal.
    """
    if req.url:
        raise Refusal(f"{spec!r} is a direct reference, not a floor")
    if req.marker is not None:
        raise Refusal(f"{spec!r} has an environment marker; not a plain floor")
    specifiers = list(req.specifier)
    floors = [s for s in specifiers if s.operator == ">="]
    caps = [s for s in specifiers if s.operator == "<"]
    others = [s for s in specifiers if s.operator not in (">=", "<")]
    if others or len(floors) != 1 or len(caps) > 1:
        raise Refusal(f"{spec!r} is not a plain >= floor with an optional < cap")
    try:
        floor = Version(floors[0].version)
        cap = Version(caps[0].version) if caps else None
    except InvalidVersion as exc:
        raise Refusal(f"cannot parse the version in {spec!r}: {exc}") from exc
    if floor >= version:
        return None
    if cap is not None and version >= cap:
        raise Refusal(
            f"{spec!r}: raising the floor to {version} would cross the <{cap} cap"
        )
    name = req.name
    if req.extras:
        name += "[" + ",".join(sorted(req.extras)) + "]"
    out = f"{name}>={version}"
    if cap is not None:
        out += f",<{cap}"
    return out


def _literal_constant(source: str, name: str):
    """Read a literal module-level constant from Python source via ast."""
    tree = ast.parse(source)
    for node in tree.body:
        value = None
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
            value = node.value
        if value is None:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                try:
                    return ast.literal_eval(value)
                except ValueError as exc:
                    raise Refusal(f"cannot read {name}: {exc}") from exc
    return None


def load_base_deps(path: Path) -> tuple[dict[str, list[str]], frozenset[str]]:
    """Return (BASE_DEPS, EBIRDCOG_ONLY_DEPS) from update_dev_deps.py."""
    source = path.read_text(encoding="utf-8")
    base = _literal_constant(source, "BASE_DEPS")
    ebird = _literal_constant(source, "EBIRDCOG_ONLY_DEPS") or ()
    if not isinstance(base, dict):
        raise Refusal(f"BASE_DEPS not found in {path}")
    return (
        {str(repo): [str(dep) for dep in deps] for repo, deps in base.items()},
        frozenset(canonicalize_name(str(name)) for name in ebird),
    )


def _toml_lists(doc: dict, toml_path: Sequence[str]) -> list[str]:
    node = doc
    for key in toml_path:
        if not isinstance(node, dict):
            return []
        node = node.get(key)
    if not isinstance(node, list):
        return []
    return [str(item) for item in node]


def _raise_in_list(
    repo: str,
    path: Path,
    label: str,
    toml_path: tuple[str, ...],
    specs: Sequence[str],
    target: str,
    version: Version,
    plan: Plan,
) -> tuple[str | None, bool]:
    """Plan the edits for one list; return (the target's current spec, seen)."""
    old: str | None = None
    seen = False
    for spec in specs:
        req = _requirement(spec)
        if canonicalize_name(req.name) != target:
            continue
        seen = True
        if old is not None and old != spec:
            raise Refusal(
                f"{repo}/{label} lists {target} more than once with different specs"
            )
        old = spec
        new = raised_spec(req, spec, version)
        if new is None:
            plan.already.append(f"{repo}/{label}: {spec}")
            continue
        plan.edits.append(
            Edit(repo, path, label, "toml", spec, new, toml_path=toml_path)
        )
    return old, seen


def plan_uplift(ws: Workspace, package: str, version: Version) -> Plan:
    target = canonicalize_name(package)
    if target in INTERNAL_PACKAGES:
        raise Refusal(
            f"{package} is part of the matched set; bump the versions and pins instead"
        )
    plan = Plan(package=target, version=version)
    found = False

    deps_by_repo: dict[str, str | None] = {}
    for repo in MEMBER_REPOS:
        path = ws.repo_dir(repo) / "pyproject.toml"
        if not path.is_file():
            raise Refusal(f"missing {path}")
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
        old, seen = _raise_in_list(
            repo,
            path,
            "project.dependencies",
            ("project", "dependencies"),
            _toml_lists(doc, ("project", "dependencies")),
            target,
            version,
            plan,
        )
        found = found or seen
        deps_by_repo[repo] = old
        _, seen = _raise_in_list(
            repo,
            path,
            "tool.uv.constraint-dependencies",
            ("tool", "uv", "constraint-dependencies"),
            _toml_lists(doc, ("tool", "uv", "constraint-dependencies")),
            target,
            version,
            plan,
        )
        found = found or seen

    root = ws.monorepo / "pyproject.toml"
    if not root.is_file():
        raise Refusal(f"missing {root}")
    doc = tomllib.loads(root.read_text(encoding="utf-8"))
    _, seen = _raise_in_list(
        "dronefly-monorepo",
        root,
        "tool.uv.constraint-dependencies",
        ("tool", "uv", "constraint-dependencies"),
        _toml_lists(doc, ("tool", "uv", "constraint-dependencies")),
        target,
        version,
        plan,
    )
    found = found or seen

    if not found:
        raise Refusal(
            f"no floor declared for {package} in any member's project.dependencies "
            "or constraint-dependencies; this only raises existing floors (add a "
            "constraint-dependencies floor first for a transitive-only package)"
        )

    update_script = ws.repo_dir("dronefly") / UPDATE_DEV_DEPS
    base_deps: dict[str, list[str]] = {}
    ebird_only: frozenset[str] = frozenset()
    if update_script.is_file():
        base_deps, ebird_only = load_base_deps(update_script)

    if any(deps_by_repo.get(repo) is not None for repo in BASE_DEPS_REPOS):
        if not update_script.is_file():
            raise Refusal(f"cannot check BASE_DEPS: {update_script} is missing")
        for repo in BASE_DEPS_REPOS:
            py_old = deps_by_repo.get(repo)
            base_list = base_deps.get(repo)
            if base_list is None:
                raise Refusal(f"BASE_DEPS has no {repo} entry in {update_script}")
            base_specs = [
                spec
                for spec in base_list
                if canonicalize_name(_requirement(spec).name) == target
            ]
            if len(base_specs) > 1:
                raise Refusal(f"BASE_DEPS[{repo}] lists {target} more than once")
            base_old = base_specs[0] if base_specs else None
            if py_old != base_old:
                raise Refusal(
                    f"BASE_DEPS[{repo}] and {repo}/pyproject.toml disagree for "
                    f"{target}: {base_old!r} vs {py_old!r}; reconcile manually"
                )
            if base_old is None:
                continue
            new = raised_spec(_requirement(base_old), base_old, version)
            if new is not None:
                plan.edits.append(
                    Edit(
                        repo,
                        update_script,
                        f"BASE_DEPS[{repo}]",
                        "base-deps",
                        base_old,
                        new,
                        base_repo=repo,
                    )
                )

    dronefly_old = deps_by_repo.get("dronefly")
    if dronefly_old is not None:
        info_path = ws.repo_dir("dronefly") / INATCOG_INFO
        if not info_path.is_file():
            raise Refusal(f"missing {info_path}")
        info = json.loads(info_path.read_text(encoding="utf-8"))
        info_specs = [str(spec) for spec in info.get("requirements", [])]
        matching = [
            spec
            for spec in info_specs
            if canonicalize_name(_requirement(spec).name) == target
        ]
        if len(matching) > 1:
            raise Refusal(f"{INATCOG_INFO} lists {target} more than once")
        info_old = matching[0] if matching else None
        if target in ebird_only:
            if info_old is not None:
                raise Refusal(
                    f"{INATCOG_INFO} lists {target}, but it is in EBIRDCOG_ONLY_DEPS"
                )
        elif info_old != dronefly_old:
            raise Refusal(
                f"{INATCOG_INFO} and dronefly/pyproject.toml disagree for {target}: "
                f"{info_old!r} vs {dronefly_old!r}; reconcile manually"
            )
        if info_old is not None:
            new = raised_spec(_requirement(info_old), info_old, version)
            if new is not None:
                plan.edits.append(
                    Edit(
                        "dronefly",
                        info_path,
                        "inatcog/info.json",
                        "info-json",
                        info_old,
                        new,
                    )
                )

    edited_repos = {edit.repo for edit in plan.edits}
    for repo in sorted(edited_repos):
        if not (ws.repo_dir(repo) / "uv.lock").is_file():
            raise Refusal(f"{repo} has no uv.lock to relock")
    old_locks = {
        repo: lock_versions(ws.repo_dir(repo) / "uv.lock") for repo in LOCK_REPOS
    }
    plan.old_locks = old_locks
    plan.affected = [
        repo for repo in LOCK_REPOS if repo in edited_repos or target in old_locks[repo]
    ]
    return plan


def _apply_toml_edits(edits: Sequence[Edit]) -> None:
    by_path: dict[Path, list[Edit]] = {}
    for edit in edits:
        by_path.setdefault(edit.path, []).append(edit)
    for path, group in by_path.items():
        doc = tomlkit.parse(path.read_text(encoding="utf-8"))
        for edit in group:
            node = doc
            for key in edit.toml_path:
                node = node[key]
            replaced = 0
            for index, item in enumerate(node):
                if str(item) == edit.old_spec:
                    node[index] = edit.new_spec
                    replaced += 1
            if replaced != 1:
                raise Failure(
                    f"{path}: expected one {edit.old_spec!r} in "
                    f"{'.'.join(edit.toml_path)}, found {replaced}"
                )
        path.write_text(tomlkit.dumps(doc), encoding="utf-8")


def _apply_base_deps_edits(edits: Sequence[Edit]) -> None:
    by_path: dict[Path, list[Edit]] = {}
    for edit in edits:
        by_path.setdefault(edit.path, []).append(edit)
    for path, group in by_path.items():
        text = path.read_text(encoding="utf-8")
        for edit in group:
            marker = f'    "{edit.base_repo}": ['
            start = text.find(marker)
            if start == -1:
                raise Failure(f"{path}: no BASE_DEPS[{edit.base_repo}] block")
            end = text.find("\n    ],", start)
            if end == -1:
                raise Failure(
                    f"{path}: no end for the BASE_DEPS[{edit.base_repo}] block"
                )
            block = text[start:end]
            old_quoted = f'"{edit.old_spec}"'
            if block.count(old_quoted) != 1:
                raise Failure(
                    f"{path}: expected one {old_quoted} in "
                    f"BASE_DEPS[{edit.base_repo}]"
                )
            block = block.replace(old_quoted, f'"{edit.new_spec}"')
            text = text[:start] + block + text[end:]
        path.write_text(text, encoding="utf-8")
        parsed, _ = load_base_deps(path)
        for edit in group:
            if edit.new_spec not in parsed.get(edit.base_repo, []):
                raise Failure(f"{path}: BASE_DEPS[{edit.base_repo}] was not updated")


def _apply_json_edits(edits: Sequence[Edit]) -> None:
    by_path: dict[Path, list[Edit]] = {}
    for edit in edits:
        by_path.setdefault(edit.path, []).append(edit)
    for path, group in by_path.items():
        info = json.loads(path.read_text(encoding="utf-8"))
        requirements = [str(spec) for spec in info.get("requirements", [])]
        for edit in group:
            replaced = 0
            for index, spec in enumerate(requirements):
                if spec == edit.old_spec:
                    requirements[index] = edit.new_spec
                    replaced += 1
            if replaced != 1:
                raise Failure(f"{path}: expected one {edit.old_spec!r}")
        info["requirements"] = requirements
        path.write_text(
            json.dumps(info, indent=2, separators=(",", " : "), ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )


def apply_edits(plan: Plan) -> None:
    _apply_toml_edits([e for e in plan.edits if e.kind == "toml"])
    _apply_base_deps_edits([e for e in plan.edits if e.kind == "base-deps"])
    _apply_json_edits([e for e in plan.edits if e.kind == "info-json"])


def lock_versions(path: Path) -> dict[str, frozenset[str]]:
    """Map canonical package name -> locked version(s) from a uv.lock."""
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    versions: dict[str, set[str]] = {}
    for package in data.get("package", []):
        name = package.get("name")
        version = package.get("version")
        if name and version:
            versions.setdefault(canonicalize_name(str(name)), set()).add(str(version))
    return {name: frozenset(found) for name, found in versions.items()}


def _run_uv(args: Sequence[str], cwd: Path, what: str) -> None:
    uv = shutil.which("uv") or "uv"
    proc = subprocess.run(  # nosec: B603
        [uv, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        output = (proc.stderr or proc.stdout).strip()
        detail = f"\n{output}" if output else ""
        raise Failure(f"{what} failed (exit {proc.returncode}){detail}")


def relock_and_verify(
    ws: Workspace, plan: Plan, allow_other_changes: bool
) -> dict[str, dict[str, frozenset[str]]]:
    """Relock the affected repos, then verify the result is a clean uplift."""
    for repo in plan.affected:
        _run_uv(["lock"], ws.repo_dir(repo), f"uv lock in {repo}")
    for repo in LOCK_REPOS:
        _run_uv(
            ["lock", "--check"],
            ws.repo_dir(repo),
            f"uv lock --check in {repo}",
        )
    new_locks = {
        repo: lock_versions(ws.repo_dir(repo) / "uv.lock") for repo in LOCK_REPOS
    }
    for repo in LOCK_REPOS:
        before = plan.old_locks.get(repo, {})
        after = new_locks.get(repo, {})
        if plan.package in before and plan.package not in after:
            raise Failure(f"{repo}: {plan.package} disappeared from uv.lock")
        for raw in after.get(plan.package, frozenset()):
            try:
                locked = Version(raw)
            except InvalidVersion as exc:
                raise Failure(
                    f"{repo}: cannot parse {plan.package} {raw}: {exc}"
                ) from exc
            if locked < plan.version:
                raise Failure(
                    f"{repo}: uv.lock resolves {plan.package} {raw}, "
                    f"below {plan.version}"
                )
    collateral: list[str] = []
    for repo in LOCK_REPOS:
        before = plan.old_locks.get(repo, {})
        after = new_locks.get(repo, {})
        for name in sorted((before.keys() | after.keys()) - {plan.package}):
            if before.get(name) != after.get(name):
                was = ",".join(sorted(before.get(name, ()))) or "-"
                now = ",".join(sorted(after.get(name, ()))) or "-"
                collateral.append(f"{repo}: {name} {was} -> {now}")
    if collateral and not allow_other_changes:
        raise Failure(
            "relocking changed other packages (not a clean uplift; rerun with "
            "--allow-other-changes if intended):\n  " + "\n  ".join(collateral)
        )
    dep_health = ws.monorepo / DEP_HEALTH
    if dep_health.is_file():
        _run_uv(
            [
                "run",
                "--project",
                str(ws.monorepo),
                "python",
                str(dep_health),
                "divergence",
                "--fail",
            ],
            ws.monorepo,
            "dep_health divergence",
        )
    if collateral:
        print("note     : other lock changes accepted (--allow-other-changes):")
        for line in collateral:
            print(f"  {line}")
    return new_locks


def _snapshot(paths: Iterable[Path]) -> dict[Path, bytes | None]:
    return {path: path.read_bytes() if path.is_file() else None for path in paths}


def _restore(snapshot: dict[Path, bytes | None]) -> None:
    for path, data in snapshot.items():
        if data is None:
            if path.is_file():
                path.unlink()
        else:
            path.write_bytes(data)


def _display_path(ws: Workspace, path: Path) -> str:
    try:
        return path.resolve().relative_to(ws.root.resolve()).as_posix()
    except ValueError:
        return str(path)


def commit_changes(ws: Workspace, plan: Plan) -> int:
    """Commit the uplift in each repository that changed; never push."""
    by_repo: dict[str, set[Path]] = {}
    for edit in plan.edits:
        by_repo.setdefault(edit.repo, set()).add(edit.path)
    for repo in plan.affected:
        lock = ws.repo_dir(repo) / "uv.lock"
        if lock.is_file():
            by_repo.setdefault(repo, set()).add(lock)
    git = shutil.which("git") or "git"
    subject = f"Raise {plan.package} floor to >={plan.version}"
    for repo in LOCK_REPOS:
        files = by_repo.get(repo)
        if not files:
            continue
        repo_dir = ws.repo_dir(repo)
        relative = sorted(
            path.relative_to(repo_dir).as_posix()
            for path in files
            if path.resolve().is_relative_to(repo_dir.resolve())
        )
        if not relative:
            continue
        status = subprocess.run(  # nosec: B603
            [git, "-C", str(repo_dir), "status", "--porcelain", "--", *relative],
            capture_output=True,
            text=True,
            check=False,
        )
        if status.returncode != 0:
            print(
                f"raise_floor: git status failed in {repo}: "
                f"{status.stderr.strip()}",
                file=sys.stderr,
            )
            return 1
        if not status.stdout.strip():
            continue
        body = (
            f"Uplifted with setup.sh uplift {plan.package} {plan.version}: "
            + ", ".join(relative)
        )
        add = subprocess.run(  # nosec: B603
            [git, "-C", str(repo_dir), "add", "--", *relative],
            capture_output=True,
            text=True,
            check=False,
        )
        commit = None
        if add.returncode == 0:
            commit = subprocess.run(  # nosec: B603
                [git, "-C", str(repo_dir), "commit", "-m", subject, "-m", body],
                capture_output=True,
                text=True,
                check=False,
            )
        proc = commit if commit is not None else add
        if proc.returncode != 0:
            print(
                f"raise_floor: git failed in {repo}:\n{proc.stderr or proc.stdout}",
                file=sys.stderr,
            )
            return 1
        print(f"commit   : {repo}: {subject}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="raise_floor.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--monorepo",
        type=Path,
        default=DEFAULT_MONOREPO,
        help="monorepo root (default: %(default)s)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan and change nothing",
    )
    parser.add_argument(
        "--allow-other-changes",
        action="store_true",
        help="accept lock changes to packages other than PACKAGE",
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        help="commit each changed repository (does not push)",
    )
    parser.add_argument("package")
    parser.add_argument("version")
    args = parser.parse_args(argv)

    try:
        version = Version(args.version)
    except InvalidVersion as exc:
        print(f"raise_floor: invalid version {args.version!r}: {exc}", file=sys.stderr)
        return 2
    ws = Workspace(args.monorepo.resolve())
    try:
        plan = plan_uplift(ws, args.package, version)
    except Refusal as exc:
        print(f"raise_floor: {exc}", file=sys.stderr)
        return 1
    if not plan.edits:
        print(
            f"raise_floor: {args.package} already at or above {version}; "
            "nothing to do"
        )
        for label in plan.already:
            print(f"  {label}")
        return 0
    for edit in plan.edits:
        print(
            f"edit     : {_display_path(ws, edit.path)} ({edit.label}): "
            f"{edit.old_spec} -> {edit.new_spec}"
        )
    for repo in plan.affected:
        print(f"relock   : {repo}")
    if args.dry_run:
        print("dry-run  : nothing changed")
        return 0

    paths = {edit.path for edit in plan.edits}
    paths.update(ws.repo_dir(repo) / "uv.lock" for repo in plan.affected)
    snapshot = _snapshot(paths)
    try:
        apply_edits(plan)
        new_locks = relock_and_verify(ws, plan, args.allow_other_changes)
    except Failure as exc:
        _restore(snapshot)
        print(f"raise_floor: {exc}", file=sys.stderr)
        print("raise_floor: rolled back all changes", file=sys.stderr)
        return 1
    except BaseException:
        _restore(snapshot)
        raise

    for repo in LOCK_REPOS:
        after = new_locks.get(repo, {})
        if plan.package not in after:
            continue
        before = plan.old_locks.get(repo, {}).get(plan.package, frozenset())
        was = ",".join(sorted(before)) or "-"
        now = ",".join(sorted(after[plan.package]))
        print(f"lock     : {repo} {plan.package} {was} -> {now}")
    for label in plan.already:
        print(f"note     : already at or above {version}: {label}")
    print("check    : all clean")
    if args.commit:
        status = commit_changes(ws, plan)
        if status != 0:
            return status
        print("done     : committed; push when ready")
    else:
        print(
            "done     : changes uncommitted (review, then commit or rerun with "
            "--commit)"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
