"""Smoke tests for the workspace script at the repository root (setup.sh).

They cover the behaviour that matters when the script is pointed at an existing
workspace: it must adopt what is there instead of regenerating it.
"""

import os
import subprocess
from pathlib import Path

SETUP = Path(__file__).resolve().parents[2] / "setup.sh"
SIBLINGS = (
    "dronefly-core",
    "dronefly-discord",
    "dronefly-cli",
    "dronefly-miner",
    "dronefly-doc",
    "dronefly-bots",
    "Red-DiscordBot",
)


def _run(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SETUP), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _fake_workspace(tmp_path: Path) -> Path:
    """An existing workspace: monorepo and checkouts present, nothing to clone."""
    monorepo = tmp_path / "dronefly-monorepo"
    monorepo.mkdir()
    (monorepo / "pyproject.toml").write_text("# sentinel: must not be rewritten\n")
    (monorepo / "uv.lock").write_text("")
    (monorepo / "dronefly.code-workspace").write_text("{}\n")
    for repo in ("dronefly", *SIBLINGS):
        (tmp_path / repo / ".git").mkdir(parents=True)
    return monorepo


def _stub_uv(tmp_path: Path) -> dict:
    """PATH with a `uv` that does nothing, so init does not sync a venv."""
    bindir = tmp_path / "stubbin"
    bindir.mkdir()
    uv = bindir / "uv"
    uv.write_text("#!/bin/sh\nexit 0\n")
    uv.chmod(0o755)
    return dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")


def test_help_lists_the_commands_and_options() -> None:
    result = _run("--help")
    assert result.returncode == 0
    for word in (
        "init",
        "update",
        "status",
        "sync",
        "--monorepo",
        "--from",
        "--dry-run",
    ):
        assert word in result.stdout


def test_unknown_option_is_rejected() -> None:
    result = _run("frobnicate")
    assert result.returncode == 2
    assert "unknown option" in result.stderr


def test_sync_needs_a_source_host() -> None:
    result = _run("sync")
    assert result.returncode == 2
    assert "--from" in result.stderr


def test_init_adopts_an_existing_monorepo_without_rewriting_it(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)

    result = _run(
        "init",
        "--monorepo",
        str(monorepo),
        "--no-hooks",
        "--no-vscode",
        env=_stub_uv(tmp_path),
    )

    assert result.returncode == 0, result.stderr
    assert "existing" in result.stdout
    # Nothing the script used to generate is written over a real checkout.
    assert (
        monorepo / "pyproject.toml"
    ).read_text() == "# sentinel: must not be rewritten\n"
    assert not (monorepo / ".gitignore").exists()
    assert (monorepo / "dronefly.code-workspace").read_text() == "{}\n"
    for repo in SIBLINGS:
        assert not (tmp_path / repo / ".vscode").exists()


def test_init_refuses_a_directory_that_is_not_a_monorepo(tmp_path: Path) -> None:
    (tmp_path / "kitchen-sink").mkdir()
    (tmp_path / "kitchen-sink" / "notes.txt").write_text("mine\n")

    result = _run("init", "--monorepo", str(tmp_path / "kitchen-sink"))

    assert result.returncode == 2
    assert "not a dronefly-monorepo checkout" in result.stderr
    assert (tmp_path / "kitchen-sink" / "notes.txt").read_text() == "mine\n"
