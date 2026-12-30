"""Tests for scripts/raise_floor.py (the `setup.sh uplift` verb).

The script raises one dependency's floor across the workspace: the member
pyprojects and constraint-dependencies, the BASE_DEPS and inatcog/info.json
mirrors, and the locks that carry the package. These tests run it against a
temporary workspace with a stub `uv`, and cover the floor-rewriting rules, the
mirror checks, the refusals and the rollback.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "raise_floor.py"

STUB_UV = """\
#!/usr/bin/env python3
import os
import re
import sys
from pathlib import Path

log = Path(os.environ["STUB_UV_LOG"])
with log.open("a", encoding="utf-8") as fp:
    fp.write(f"{os.getcwd()}|{' '.join(sys.argv[1:])}\\n")
args = sys.argv[1:]
if args == ["lock"]:
    lock = Path("uv.lock")
    if lock.exists():
        text = lock.read_text(encoding="utf-8")
        package = os.environ.get("STUB_PACKAGE", "")
        old = os.environ.get("STUB_OLD", "")
        new = os.environ.get("STUB_NEW", "")
        if package and old and new:
            pattern = re.compile(
                r'(name = "%s"\\nversion = )"%s"'
                % (re.escape(package), re.escape(old))
            )
            text = pattern.sub(lambda m: m.group(1) + '"%s"' % new, text)
        collateral = os.environ.get("STUB_COLLATERAL", "")
        if collateral:
            name, old_v, new_v = collateral.split(":")
            text = text.replace(
                f'name = "{name}"\\nversion = "{old_v}"',
                f'name = "{name}"\\nversion = "{new_v}"',
            )
        lock.write_text(text, encoding="utf-8")
if args == ["lock", "--check"] and os.environ.get("STUB_CHECK_FAIL"):
    sys.stderr.write("lock check failed\\n")
    sys.exit(1)
if args[:1] == ["run"] and os.environ.get("STUB_DEP_HEALTH_FAIL"):
    sys.stderr.write("divergence failed\\n")
    sys.exit(1)
sys.exit(0)
"""

BASE_DEPS_SOURCE = '''"""Stub update_dev_deps for tests."""

BASE_DEPS: dict[str, list[str]] = {
    "dronefly": [
        "dronefly-miner>=0.7.0.dev3",
        "filelock>=4.3.2,<5",
    ],
    "dronefly-discord": [
        "requests>=2.34.2",
    ],
    "dronefly-core": [
        "requests>=2.34.2",
        "filelock>=4.3.2,<5",
    ],
    "dronefly-miner": [
        "pyarrow>=25.0.1",
    ],
}

EBIRDCOG_ONLY_DEPS = ("ebird-api",)
'''


@pytest.fixture(scope="module")
def raise_floor():
    spec = importlib.util.spec_from_file_location("raise_floor", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["raise_floor"] = module
    spec.loader.exec_module(module)
    return module


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _lock(*packages: tuple[str, str]) -> str:
    lines = ["version = 1"]
    for name, version in packages:
        lines += ["", "[[package]]", f'name = "{name}"', f'version = "{version}"']
    return "\n".join(lines) + "\n"


def _pyproject(name: str, deps: list[str], constraints: list[str] | None = None) -> str:
    lines = [
        "[project]",
        f'name = "{name}"',
        'version = "0.7.0.dev3"',
        "dependencies = [",
    ]
    lines += [f'    "{dep}",' for dep in deps]
    lines += ["]"]
    if constraints:
        lines += ["", "[tool.uv]", "constraint-dependencies = ["]
        lines += [f'    "{dep}",' for dep in constraints]
        lines += ["]"]
    return "\n".join(lines) + "\n"


def _workspace(tmp_path: Path) -> Path:
    """A minimal workspace shaped like the real one, with stub uv-able locks."""
    monorepo = tmp_path / "dronefly-monorepo"
    _write(
        monorepo / "pyproject.toml",
        _pyproject(
            "dronefly-monorepo", [], ["certifi>=2026.10.18", "filelock>=4.3.2,<5"]
        ),
    )
    constraints = ["filelock>=4.3.2,<5"]
    _write(
        tmp_path / "dronefly" / "pyproject.toml",
        _pyproject(
            "dronefly",
            ["dronefly-miner>=0.7.0.dev3", "filelock>=4.3.2,<5"],
            constraints,
        ),
    )
    _write(
        tmp_path / "dronefly-core" / "pyproject.toml",
        _pyproject(
            "dronefly-core",
            ["requests>=2.34.2", "filelock>=4.3.2,<5"],
            constraints,
        ),
    )
    _write(
        tmp_path / "dronefly-discord" / "pyproject.toml",
        _pyproject("dronefly-discord", ["requests>=2.34.2"], constraints),
    )
    _write(
        tmp_path / "dronefly-cli" / "pyproject.toml",
        _pyproject("dronefly-cli", ["rich>=13.2,<16"], constraints),
    )
    _write(
        tmp_path / "dronefly-miner" / "pyproject.toml",
        _pyproject("dronefly-miner", ["pyarrow>=25.0.1"], constraints),
    )
    _write(
        tmp_path / "dronefly-doc" / "pyproject.toml",
        _pyproject("dronefly-doc", ["Sphinx>=9"], constraints),
    )
    _write(
        tmp_path / "dronefly" / "scripts" / "update_dev_deps.py",
        BASE_DEPS_SOURCE,
    )
    info = {"requirements": ["dronefly-miner>=0.7.0.dev3", "filelock>=4.3.2,<5"]}
    _write(
        tmp_path / "dronefly" / "inatcog" / "info.json",
        json.dumps(info, indent=2, separators=(",", " : "), ensure_ascii=False) + "\n",
    )
    locks = {
        "dronefly-monorepo": [("filelock", "4.3.2"), ("pyarrow", "26.0.1")],
        "dronefly": [("filelock", "4.3.2"), ("pyarrow", "25.0.1")],
        "dronefly-core": [("filelock", "4.3.2")],
        "dronefly-discord": [("filelock", "4.3.2")],
        "dronefly-cli": [("filelock", "4.3.2")],
        "dronefly-miner": [
            ("filelock", "4.3.2"),
            ("numpy", "2.4.6"),
            ("pyarrow", "25.0.1"),
        ],
        "dronefly-doc": [("filelock", "4.3.2"), ("pyarrow", "26.0.1")],
    }
    for repo, packages in locks.items():
        repo_dir = monorepo if repo == "dronefly-monorepo" else tmp_path / repo
        _write(repo_dir / "uv.lock", _lock(*packages))
        subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
    _write(monorepo / "scripts" / "dep_health.py", "# stub\n")
    return monorepo


def _stub_uv(tmp_path: Path, monkeypatch, **settings: str) -> Path:
    bindir = tmp_path / "stubbin"
    bindir.mkdir(exist_ok=True)
    uv = bindir / "uv"
    uv.write_text(
        STUB_UV.replace("#!/usr/bin/env python3", f"#!{sys.executable}"),
        encoding="utf-8",
    )
    uv.chmod(0o755)
    log = tmp_path / "uv.log"
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("STUB_UV_LOG", str(log))
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    return log


def _calls(log: Path) -> list[tuple[str, str]]:
    if not log.exists():
        return []
    return [tuple(line.split("|", 1)) for line in log.read_text().splitlines()]


def test_raised_spec_raises_a_floor_and_keeps_extras_and_caps(raise_floor):
    spec = "pyarrow>=25.0.1"
    assert (
        raise_floor.raised_spec(Requirement(spec), spec, Version("26.0.1"))
        == "pyarrow>=26.0.1"
    )

    capped = "filelock>=4.3.2,<5"
    req = Requirement(capped)
    assert (
        raise_floor.raised_spec(req, capped, Version("4.5.0")) == "filelock>=4.5.0,<5"
    )
    assert raise_floor.raised_spec(req, capped, Version("4.3.2")) is None
    assert raise_floor.raised_spec(req, capped, Version("4.0.0")) is None

    extra = "pyinat[convert]>=1.0"
    assert (
        raise_floor.raised_spec(Requirement(extra), extra, Version("1.2"))
        == "pyinat[convert]>=1.2"
    )


@pytest.mark.parametrize(
    "spec, version",
    [
        ("rich==15.0.0", "15.1.0"),
        ("rich~=15.0", "15.1.0"),
        ("rich!=14.0,>=13", "15.0"),
        ("rich>=13; python_version >= '3.11'", "15.0"),
        ("rich @ https://example.com/rich.tar.gz", "15.0"),
        ("filelock>=4.3.2,<5", "5.0.0"),
    ],
)
def test_raised_spec_refuses_anything_but_a_plain_floor(raise_floor, spec, version):
    with pytest.raises(raise_floor.Refusal):
        raise_floor.raised_spec(Requirement(spec), spec, Version(version))


def test_uplift_direct_dependency_updates_pyproject_mirror_and_locks(
    raise_floor, tmp_path, monkeypatch, capsys
):
    monorepo = _workspace(tmp_path)
    log = _stub_uv(
        tmp_path,
        monkeypatch,
        STUB_PACKAGE="pyarrow",
        STUB_OLD="25.0.1",
        STUB_NEW="27.0.0",
    )

    code = raise_floor.main(["--monorepo", str(monorepo), "pyarrow", "26.0.1"])

    captured = capsys.readouterr()
    assert code == 0, captured.err
    miner = tomllib.loads((tmp_path / "dronefly-miner" / "pyproject.toml").read_text())
    assert "pyarrow>=26.0.1" in miner["project"]["dependencies"]
    base = (tmp_path / "dronefly" / "scripts" / "update_dev_deps.py").read_text()
    assert '"pyarrow>=26.0.1"' in base
    assert '"pyarrow>=25.0.1"' not in base
    miner_lock = tomllib.loads((tmp_path / "dronefly-miner" / "uv.lock").read_text())
    versions = {pkg["name"]: pkg["version"] for pkg in miner_lock["package"]}
    assert versions["pyarrow"] == "27.0.0"

    calls = _calls(log)
    relocked = {cwd for cwd, args in calls if args == "lock"}
    assert relocked == {
        str(monorepo),
        str(tmp_path / "dronefly"),
        str(tmp_path / "dronefly-doc"),
        str(tmp_path / "dronefly-miner"),
    }
    checked = {cwd for cwd, args in calls if args == "lock --check"}
    assert str(tmp_path / "dronefly-core") in checked
    assert str(monorepo) in checked
    assert any("dep_health.py divergence --fail" in args for _, args in calls)
    assert "pyarrow>=25.0.1 -> pyarrow>=26.0.1" in captured.out


def test_uplift_constraint_updates_dependencies_constraints_and_info_mirror(
    raise_floor, tmp_path, monkeypatch, capsys
):
    monorepo = _workspace(tmp_path)
    _stub_uv(
        tmp_path,
        monkeypatch,
        STUB_PACKAGE="filelock",
        STUB_OLD="4.3.2",
        STUB_NEW="4.5.0",
    )

    code = raise_floor.main(["--monorepo", str(monorepo), "filelock", "4.5.0"])

    captured = capsys.readouterr()
    assert code == 0, captured.err
    members = (
        "dronefly",
        "dronefly-core",
        "dronefly-discord",
        "dronefly-cli",
        "dronefly-miner",
        "dronefly-doc",
    )
    for repo in members:
        doc = tomllib.loads((tmp_path / repo / "pyproject.toml").read_text())
        assert "filelock>=4.5.0,<5" in doc["tool"]["uv"]["constraint-dependencies"]
    dronefly = tomllib.loads((tmp_path / "dronefly" / "pyproject.toml").read_text())
    assert "filelock>=4.5.0,<5" in dronefly["project"]["dependencies"]
    root = tomllib.loads((monorepo / "pyproject.toml").read_text())
    assert "filelock>=4.5.0,<5" in root["tool"]["uv"]["constraint-dependencies"]
    base = (tmp_path / "dronefly" / "scripts" / "update_dev_deps.py").read_text()
    assert base.count('"filelock>=4.5.0,<5"') == 2
    assert '"filelock>=4.3.2,<5"' not in base
    info = json.loads((tmp_path / "dronefly" / "inatcog" / "info.json").read_text())
    assert "filelock>=4.5.0,<5" in info["requirements"]
    for repo in (*members, "dronefly-monorepo"):
        repo_dir = monorepo if repo == "dronefly-monorepo" else tmp_path / repo
        lock = tomllib.loads((repo_dir / "uv.lock").read_text())
        versions = {pkg["name"]: pkg["version"] for pkg in lock["package"]}
        assert versions["filelock"] == "4.5.0"


def _workspace_files(root: Path) -> dict[Path, bytes]:
    """Workspace files only (not the test's stub bin or uv log, nor .git)."""
    return {
        path: path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
        and ".git" not in path.parts
        and path != root / "uv.log"
        and root / "stubbin" not in path.parents
    }


def test_uplift_dry_run_prints_the_plan_and_changes_nothing(
    raise_floor, tmp_path, capsys
):
    monorepo = _workspace(tmp_path)
    before = _workspace_files(tmp_path)

    code = raise_floor.main(
        ["--monorepo", str(monorepo), "--dry-run", "pyarrow", "26.0.1"]
    )

    captured = capsys.readouterr()
    assert code == 0
    assert "edit     :" in captured.out
    assert "relock   : dronefly-miner" in captured.out
    assert "dry-run  : nothing changed" in captured.out
    assert _workspace_files(tmp_path) == before


def test_uplift_is_a_no_op_when_the_floor_is_already_at_the_version(
    raise_floor, tmp_path, capsys
):
    monorepo = _workspace(tmp_path)

    code = raise_floor.main(["--monorepo", str(monorepo), "pyarrow", "25.0.1"])

    captured = capsys.readouterr()
    assert code == 0
    assert "nothing to do" in captured.out


def test_uplift_refuses_internal_packages(raise_floor, tmp_path, capsys):
    monorepo = _workspace(tmp_path)
    before = _workspace_files(tmp_path)

    code = raise_floor.main(
        ["--monorepo", str(monorepo), "dronefly-core", "0.7.0.dev4"]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "matched set" in captured.err
    assert _workspace_files(tmp_path) == before


def test_uplift_refuses_a_package_with_no_declared_floor(raise_floor, tmp_path, capsys):
    monorepo = _workspace(tmp_path)

    code = raise_floor.main(["--monorepo", str(monorepo), "not-declared", "1.0.0"])

    captured = capsys.readouterr()
    assert code == 1
    assert "no floor declared" in captured.err


def test_uplift_refuses_when_base_deps_disagrees(raise_floor, tmp_path, capsys):
    monorepo = _workspace(tmp_path)
    path = tmp_path / "dronefly" / "scripts" / "update_dev_deps.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            '"pyarrow>=25.0.1"', '"pyarrow>=25.5.0"'
        ),
        encoding="utf-8",
    )
    changed = _workspace_files(tmp_path)

    code = raise_floor.main(["--monorepo", str(monorepo), "pyarrow", "26.0.1"])

    captured = capsys.readouterr()
    assert code == 1
    assert "BASE_DEPS[dronefly-miner]" in captured.err
    assert _workspace_files(tmp_path) == changed


def test_uplift_refuses_when_info_json_disagrees(raise_floor, tmp_path, capsys):
    monorepo = _workspace(tmp_path)
    path = tmp_path / "dronefly" / "inatcog" / "info.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["requirements"] = [
        spec.replace("filelock>=4.3.2,<5", "filelock>=4.4.0,<5")
        for spec in data["requirements"]
    ]
    path.write_text(
        json.dumps(data, indent=2, separators=(",", " : "), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    changed = _workspace_files(tmp_path)

    code = raise_floor.main(["--monorepo", str(monorepo), "filelock", "4.5.0"])

    captured = capsys.readouterr()
    assert code == 1
    assert "inatcog/info.json" in captured.err
    assert _workspace_files(tmp_path) == changed


def test_uplift_rolls_back_when_relocking_changes_another_package(
    raise_floor, tmp_path, monkeypatch, capsys
):
    monorepo = _workspace(tmp_path)
    before = _workspace_files(tmp_path)
    _stub_uv(
        tmp_path,
        monkeypatch,
        STUB_PACKAGE="pyarrow",
        STUB_OLD="25.0.1",
        STUB_NEW="27.0.0",
        STUB_COLLATERAL="numpy:2.4.6:2.5.0",
    )

    code = raise_floor.main(["--monorepo", str(monorepo), "pyarrow", "26.0.1"])

    captured = capsys.readouterr()
    assert code == 1
    assert "not a clean uplift" in captured.err
    assert "rolled back" in captured.err
    assert _workspace_files(tmp_path) == before


def test_uplift_rolls_back_when_lock_check_fails(
    raise_floor, tmp_path, monkeypatch, capsys
):
    monorepo = _workspace(tmp_path)
    before = _workspace_files(tmp_path)
    _stub_uv(
        tmp_path,
        monkeypatch,
        STUB_PACKAGE="pyarrow",
        STUB_OLD="25.0.1",
        STUB_NEW="27.0.0",
        STUB_CHECK_FAIL="1",
    )

    code = raise_floor.main(["--monorepo", str(monorepo), "pyarrow", "26.0.1"])

    captured = capsys.readouterr()
    assert code == 1
    assert "uv lock --check" in captured.err
    assert "rolled back" in captured.err
    assert _workspace_files(tmp_path) == before


def test_uplift_accepts_other_lock_changes_when_allowed(
    raise_floor, tmp_path, monkeypatch, capsys
):
    monorepo = _workspace(tmp_path)
    _stub_uv(
        tmp_path,
        monkeypatch,
        STUB_PACKAGE="pyarrow",
        STUB_OLD="25.0.1",
        STUB_NEW="27.0.0",
        STUB_COLLATERAL="numpy:2.4.6:2.5.0",
    )

    code = raise_floor.main(
        ["--monorepo", str(monorepo), "--allow-other-changes", "pyarrow", "26.0.1"]
    )

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert "other lock changes accepted" in captured.out


def test_uplift_commit_commits_only_the_changed_repos(
    raise_floor, tmp_path, monkeypatch, capsys
):
    monorepo = _workspace(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    for key, value in (
        ("GIT_AUTHOR_NAME", "Test"),
        ("GIT_AUTHOR_EMAIL", "test@example.com"),
        ("GIT_COMMITTER_NAME", "Test"),
        ("GIT_COMMITTER_EMAIL", "test@example.com"),
    ):
        monkeypatch.setenv(key, value)
    repos = (
        "dronefly-monorepo",
        "dronefly",
        "dronefly-core",
        "dronefly-discord",
        "dronefly-cli",
        "dronefly-miner",
        "dronefly-doc",
    )
    for repo in repos:
        repo_dir = monorepo if repo == "dronefly-monorepo" else tmp_path / repo
        subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-q", "-m", "baseline"],
            check=True,
        )
    _stub_uv(
        tmp_path,
        monkeypatch,
        STUB_PACKAGE="pyarrow",
        STUB_OLD="25.0.1",
        STUB_NEW="27.0.0",
    )

    code = raise_floor.main(
        ["--monorepo", str(monorepo), "--commit", "pyarrow", "26.0.1"]
    )

    captured = capsys.readouterr()
    assert code == 0, captured.err
    subject = "Raise pyarrow floor to >=26.0.1"
    for repo in ("dronefly-miner", "dronefly"):
        latest = subprocess.run(
            ["git", "-C", str(tmp_path / repo), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert latest == subject
    for repo in ("dronefly-doc", "dronefly-monorepo"):
        latest = subprocess.run(
            ["git", "-C", str(tmp_path / repo), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert latest == "baseline"
