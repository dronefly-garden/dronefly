"""Smoke tests for the workspace script at the repository root (setup.sh).

They cover the behaviour that matters when the script is pointed at an existing
workspace - it must adopt what is there instead of regenerating it - and the
developer commands that run through the shared virtualenv.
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


def _recording_uv(tmp_path: Path) -> tuple[dict, Path]:
    """PATH with a `uv` that records its working directory and arguments."""
    bindir = tmp_path / "logbin"
    bindir.mkdir()
    log = tmp_path / "uv.log"
    uv = bindir / "uv"
    uv.write_text(
        "#!/bin/sh\n" f'printf "%s|%s\\n" "$PWD" "$*" >> "{log}"\n' "exit 0\n"
    )
    uv.chmod(0o755)
    return dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}"), log


def _calls(log: Path) -> list[tuple[str, str]]:
    return [tuple(line.split("|", 1)) for line in log.read_text().splitlines()]


def test_help_lists_the_commands_and_options() -> None:
    result = _run("--help")
    assert result.returncode == 0
    for word in (
        "init",
        "update",
        "status",
        "sync",
        "test",
        "lint",
        "check",
        "uplift",
        "run",
        "cli",
        "miner",
        "shell",
        "--monorepo",
        "--from",
        "--dry-run",
        "--commit",
        "--allow-other-changes",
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


def test_test_runs_the_named_suites_in_the_shared_venv(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)
    env, log = _recording_uv(tmp_path)

    result = _run("test", "core", "--monorepo", str(monorepo), env=env)

    assert result.returncode == 0, result.stderr
    assert _calls(log) == [
        (str(tmp_path / "dronefly-core"), f"run --project {monorepo} pytest -q")
    ]


def test_test_defaults_to_every_suite(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)

    result = _run("test", "--monorepo", str(monorepo), "--dry-run")

    assert result.returncode == 0, result.stderr
    for repo in (
        "dronefly-core",
        "dronefly-discord",
        "dronefly",
        "dronefly-cli",
        "dronefly-miner",
    ):
        expected = f"+ (cd {tmp_path / repo} && uv run --project {monorepo} pytest -q)"
        assert expected in result.stdout


def test_run_passes_everything_after_the_repo_to_the_command(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)
    env, log = _recording_uv(tmp_path)

    result = _run(
        "--monorepo",
        str(monorepo),
        "run",
        "core",
        "pytest",
        "-q",
        "tests/store_test.py",
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert _calls(log) == [
        (
            str(tmp_path / "dronefly-core"),
            f"run --project {monorepo} pytest -q tests/store_test.py",
        )
    ]


def test_run_needs_a_command_after_the_repo(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)

    result = _run("--monorepo", str(monorepo), "run", "core")

    assert result.returncode == 2
    assert "run needs a repository and a command" in result.stderr


def test_check_verifies_every_lock_and_the_dep_health_checks(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)
    locks = (
        "dronefly",
        "dronefly-core",
        "dronefly-discord",
        "dronefly-cli",
        "dronefly-miner",
        "dronefly-doc",
    )
    for repo in locks:
        (tmp_path / repo / "uv.lock").write_text("")
    env, log = _recording_uv(tmp_path)

    result = _run("--monorepo", str(monorepo), "check", env=env)

    assert result.returncode == 0, result.stderr
    calls = _calls(log)
    lock_dirs = {cwd for cwd, args in calls if args == "lock --check"}
    assert lock_dirs == {str(monorepo), *(str(tmp_path / repo) for repo in locks)}
    dep_health = [args for _, args in calls if "scripts/dep_health.py" in args]
    assert dep_health == [
        f"run --project {monorepo} python scripts/dep_health.py audit",
        f"run --project {monorepo} python scripts/dep_health.py divergence --fail",
    ]


def test_check_fails_when_a_member_has_no_lock(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)

    result = _run("--monorepo", str(monorepo), "check", "--dry-run")

    assert result.returncode == 1
    assert "missing lock: dronefly" in result.stderr


def test_uplift_needs_a_package_and_a_version(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)

    result = _run("--monorepo", str(monorepo), "uplift", "pyarrow")

    assert result.returncode == 2
    assert "uplift needs a package and a version" in result.stderr


def test_uplift_runs_the_raise_floor_script(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)
    env, log = _recording_uv(tmp_path)

    result = _run(
        "--monorepo",
        str(monorepo),
        "uplift",
        "pyarrow",
        "26.0.1",
        "--dry-run",
        env=env,
    )

    assert result.returncode == 0, result.stderr
    script = SETUP.parent / "scripts" / "raise_floor.py"
    assert _calls(log) == [
        (
            str(monorepo),
            f"run --project {monorepo} python {script} --monorepo {monorepo} "
            "--dry-run pyarrow 26.0.1",
        )
    ]


def test_uplift_passes_commit_and_allow_other_changes(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)
    env, log = _recording_uv(tmp_path)

    result = _run(
        "--monorepo",
        str(monorepo),
        "uplift",
        "pyarrow",
        "26.0.1",
        "--commit",
        "--allow-other-changes",
        env=env,
    )

    assert result.returncode == 0, result.stderr
    _, args = _calls(log)[0]
    assert "--commit" in args
    assert "--allow-other-changes" in args


def test_lint_runs_all_files_and_skips_checkouts_without_a_hook_config(
    tmp_path: Path,
) -> None:
    monorepo = _fake_workspace(tmp_path)
    (tmp_path / "dronefly-core" / ".pre-commit-config.yaml").write_text("{}\n")

    result = _run("--monorepo", str(monorepo), "lint", "core", "--dry-run")

    assert result.returncode == 0, result.stderr
    assert f"+ (cd {tmp_path / 'dronefly-core'} && " in result.stdout
    assert "run --all-files" in result.stdout

    skipped = _run("--monorepo", str(monorepo), "lint", "cli", "--dry-run")
    assert skipped.returncode == 0, skipped.stderr
    assert "skip     : dronefly-cli" in skipped.stdout


def test_cli_runs_the_dronefly_command_with_its_arguments(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)
    env, log = _recording_uv(tmp_path)

    result = _run(
        "--monorepo",
        str(monorepo),
        "cli",
        "taxon",
        "--markdown",
        "picoides",
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert [args for _, args in _calls(log)] == [
        f"run --project {monorepo} dronefly taxon --markdown picoides"
    ]


def test_cli_without_arguments_starts_the_interactive_prompt(
    tmp_path: Path,
) -> None:
    monorepo = _fake_workspace(tmp_path)

    result = _run("--monorepo", str(monorepo), "--dry-run", "cli")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"+ uv run --project {monorepo} dronefly"


def test_miner_runs_the_dronefly_miner_command_with_its_arguments(
    tmp_path: Path,
) -> None:
    monorepo = _fake_workspace(tmp_path)
    env, log = _recording_uv(tmp_path)

    result = _run("--monorepo", str(monorepo), "miner", "build", env=env)

    assert result.returncode == 0, result.stderr
    assert [args for _, args in _calls(log)] == [
        f"run --project {monorepo} dronefly-miner build"
    ]


def test_shell_requires_the_shared_virtualenv(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)

    result = _run("--monorepo", str(monorepo), "shell")

    assert result.returncode == 2
    assert "no virtualenv" in result.stderr


def test_shell_dry_run_points_at_the_shared_virtualenv(tmp_path: Path) -> None:
    monorepo = _fake_workspace(tmp_path)
    python = monorepo / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n")
    python.chmod(0o755)

    result = _run("--monorepo", str(monorepo), "shell", "--dry-run")

    assert result.returncode == 0, result.stderr
    assert f"VIRTUAL_ENV={monorepo / '.venv'}" in result.stdout
    assert "UV_NO_PROJECT=1" in result.stdout
