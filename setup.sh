#!/usr/bin/env bash
# Dronefly workspace setup: create, adopt, update, inspect or mirror a workspace.
#
# Development and production have the same shape: a `dronefly-monorepo` checkout whose
# parent directory holds the sibling checkouts (`dronefly`, `dronefly-core`,
# `dronefly-discord`, `dronefly-cli`, `dronefly-miner`, `dronefly-doc`, `dronefly-bots`,
# `Red-DiscordBot`), with the one virtualenv in `dronefly-monorepo/.venv`. This script
# makes that shape, keeps it current, reports on it, and can put this host's checkouts on
# the refs another host (production) is running.
#
# Nothing here generates a monorepo: the root is cloned from its own repository
# (`dronefly-garden/dronefly-monorepo`), so its `pyproject.toml`, `uv.lock` and workspace file are
# the real ones. An existing monorepo checkout is adopted unchanged.
set -euo pipefail

PROG="$(basename "$0")"

usage() {
    cat <<'EOF'
Usage: setup.sh [command] [options]

Commands:
  init      Create or complete this workspace: clone the missing checkouts beside this
            one, sync the monorepo virtualenv, install the git hooks and (optionally)
            write VS Code settings. This is the default when no command is given. An
            existing monorepo checkout is adopted as it is - nothing in it is rewritten.
  update    Fast-forward every checkout to its upstream branch, then re-sync the
            virtualenv. A checkout with uncommitted changes, no upstream, or a detached
            HEAD is skipped and reported, never forced.
  status    Report what is here: each checkout's branch and HEAD, whether it has local
            changes, and the virtualenv's Python and key package versions. Read-only.
  sync      Put this host's checkouts on the refs another host is running, then re-sync
            the virtualenv. For the standby mirroring production.
  test      Run the test suite of each checkout in the shared virtualenv: all five that
            have one by default, or the repositories named (core, discord, dronefly, cli,
            miner; full checkout names work too). Suites stay per repository because each
            ships its own tests/ package and pytest config.
  lint      Run `pre-commit run --all-files` in the checkout(s) that carry a hook config,
            or only those named.
  check     Verify without changing anything: `uv lock --check` in the monorepo and every
            member that owns a lock, plus the dependency-health checks (audit, divergence).
  uplift    Raise a dependency floor across the workspace - the simple advisory uplift:
            `uplift PACKAGE VERSION`, e.g. `uplift pyarrow 26.0.1`. Raises the >= floor in
            every pyproject that declares it (dependencies and constraint-dependencies),
            mirrors BASE_DEPS and inatcog/info.json, relocks every lock that carries the
            package, and verifies (`uv lock --check`, no unrelated version changes,
            divergence). Refuses anything that is not a plain floor raise and rolls back on
            failure. Changes are left uncommitted unless --commit is given.
  run       Run a command inside a checkout with the shared virtualenv:
            `run REPO CMD [ARGS...]`, e.g. `run core pytest -q tests/store_test.py`.
            Everything after REPO goes to the command untouched, so put setup.sh options
            (--monorepo, --dry-run) before `run`.
  cli       Run the Dronefly CLI (`dronefly`) from the shared virtualenv: `cli [ARGS...]`.
            No arguments starts the interactive prompt; everything after `cli` goes to the
            CLI untouched (put setup.sh options before it). The CLI's own config and
            database paths are absolute, so relative file arguments resolve against the
            directory you run this from.
  miner     Run the Dronefly miner (`dronefly-miner`) from the shared virtualenv:
            `miner [ARGS...]`, e.g. `miner --help` or `miner build`. Everything after
            `miner` goes to it untouched (put setup.sh options before it). Its files live
            under `~/.local/share/dronefly-miner`, so it works from any directory.
  shell     Start a shell in which plain `uv run ...` uses the shared virtualenv from any
            checkout (VIRTUAL_ENV set, UV_NO_PROJECT=1): `cd ../dronefly-core && uv run
            pytest` needs no switches and creates no per-repo .venv. Sync dependencies
            only from the monorepo (`uv sync` here, or `update`).

  help      Show this text (also -h, --help).

Options:
  --monorepo DIR    Use DIR as the monorepo root instead of ../dronefly-monorepo; its
                    parent directory holds the sibling checkouts. Use this to work in an
                    existing monorepo - the developer's, say - instead of a new one.
  --python VERSION  Interpreter for the virtualenv, passed to `uv sync`. Default: what
                    the monorepo's .python-version asks for (3.11).
  --org NAME        GitHub organisation for checkouts that have to be cloned
                    (default: dronefly-garden). Red-DiscordBot always comes from our fork.
  --no-hooks        Do not install pre-commit hooks (init).
  --no-vscode       Do not write per-checkout VS Code settings (init).
  --from USER@HOST  sync: the host to copy refs from, e.g. --from redbot@bgpc.
  --from-dir DIR    sync: that host's checkout directory (default: /home/redbot).
  --dry-run         Print what would be done and change nothing.
  --commit          uplift: commit the changed files in each repository (does not push).
  --allow-other-changes
                    uplift: accept lock changes to packages other than the uplifted one.

Environment: DRONEFLY_ORG, DRONEFLY_MONOREPO_SLUG, DRONEFLY_FORK_SLUG, DRONEFLY_FORK_BRANCH.
EOF
}

DRY_RUN=0
COMMIT=0
ALLOW_OTHER_CHANGES=0
NO_HOOKS=0
NO_VSCODE=0
TARGET_PYTHON=""
FROM_HOST=""
FROM_DIR="/home/redbot"
MONOREPO_OPT=""
COMMAND=""
POSITIONAL=()
PASSTHROUGH=0

ORG="${DRONEFLY_ORG:-dronefly-garden}"
MONOREPO_SLUG="${DRONEFLY_MONOREPO_SLUG:-dronefly-garden/dronefly-monorepo}"
FORK_SLUG="${DRONEFLY_FORK_SLUG:-dronefly-garden/Red-DiscordBot}"
FORK_BRANCH="${DRONEFLY_FORK_BRANCH:-dronefly/3.5}"

# The checkouts in the workspace, in report order. `dronefly-monorepo` is resolved
# through --monorepo; `dronefly` is usually the checkout this script lives in.
REPOS="dronefly-monorepo dronefly dronefly-core dronefly-discord dronefly-cli dronefly-miner dronefly-doc Red-DiscordBot dronefly-bots"
# What init clones beside the monorepo (dronefly itself and the monorepo are handled apart).
SIBLINGS="dronefly-core dronefly-discord dronefly-cli dronefly-miner dronefly-doc dronefly-bots Red-DiscordBot"
# Defaults for the developer commands. Suites are per checkout (each has its own tests/
# package and pytest config), and `lint` covers the checkouts that carry a hook config.
TEST_REPOS="dronefly-core dronefly-discord dronefly dronefly-cli dronefly-miner"
LINT_REPOS="dronefly dronefly-core dronefly-discord dronefly-cli dronefly-miner dronefly-doc"
# Checkouts that own a uv.lock (the monorepo root is checked as well).
LOCK_REPOS="dronefly dronefly-core dronefly-discord dronefly-cli dronefly-miner dronefly-doc"

say() { printf '%s\n' "$*"; }
warn() { printf '%s: %s\n' "$PROG" "$*" >&2; }
die() { printf '%s: %s\n' "$PROG" "$*" >&2; exit 2; }
have() { command -v "$1" >/dev/null 2>&1; }

run() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '+'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

while [ $# -gt 0 ]; do
    if [ "$PASSTHROUGH" -eq 1 ]; then
        POSITIONAL+=("$1")
        shift
        continue
    fi
    case "$1" in
        init|update|status|sync|test|lint|check|run|cli|miner|shell|uplift)
            if [ -n "$COMMAND" ]; then
                case "$COMMAND" in
                    # `test cli` / `lint cli` name the dronefly-cli checkout, not a
                    # second command; `uplift` takes a package and a version, not a
                    # command.
                    test|lint|uplift) POSITIONAL+=("$1"); shift; continue ;;
                esac
                die "two commands given: $COMMAND and $1"
            fi
            COMMAND="$1"
            case "$COMMAND" in
                # Everything after `run REPO` / `cli` / `miner` is passed through untouched:
                # `run core pytest -q` and `cli --markdown taxon ...` must not have their
                # options consumed here.
                run|cli|miner) PASSTHROUGH=1 ;;
            esac
            ;;
        help|-h|--help) usage; exit 0 ;;
        --monorepo)
            shift
            [ $# -gt 0 ] || die "--monorepo needs a directory"
            MONOREPO_OPT="$1"
            ;;
        --python)
            shift
            [ $# -gt 0 ] || die "--python needs a version"
            TARGET_PYTHON="$1"
            ;;
        --org)
            shift
            [ $# -gt 0 ] || die "--org needs a name"
            ORG="$1"
            ;;
        --from)
            shift
            [ $# -gt 0 ] || die "--from needs USER@HOST"
            FROM_HOST="$1"
            ;;
        --from-dir)
            shift
            [ $# -gt 0 ] || die "--from-dir needs a directory"
            FROM_DIR="$1"
            ;;
        --no-hooks) NO_HOOKS=1 ;;
        --no-vscode) NO_VSCODE=1 ;;
        --dry-run) DRY_RUN=1 ;;
        --commit) COMMIT=1 ;;
        --allow-other-changes) ALLOW_OTHER_CHANGES=1 ;;
        -*)
            die "unknown option: $1 (try '$PROG help')"
            ;;
        *)
            case "$COMMAND" in
                test|lint|uplift) POSITIONAL+=("$1") ;;
                *) die "unknown option: $1 (try '$PROG help')" ;;
            esac
            ;;
    esac
    shift
done
[ -n "$COMMAND" ] || COMMAND=init

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRONEFLY_DIR="$SCRIPT_DIR"

if [ -n "$MONOREPO_OPT" ]; then
    MONOREPO_DIR="$MONOREPO_OPT"
else
    MONOREPO_DIR="$(dirname "$DRONEFLY_DIR")/dronefly-monorepo"
fi
case "$MONOREPO_DIR" in
    /*) : ;;
    *) MONOREPO_DIR="$PWD/$MONOREPO_DIR" ;;
esac
while [ "${MONOREPO_DIR%/}" != "$MONOREPO_DIR" ] && [ "$MONOREPO_DIR" != "/" ]; do
    MONOREPO_DIR="${MONOREPO_DIR%/}"
done
WORKSPACE_DIR="$(dirname "$MONOREPO_DIR")"

# Where a checkout lives. `dronefly-monorepo` is the root we were pointed at, and
# `dronefly` is this checkout when it does not sit beside that root.
repo_dir() {
    case "$1" in
        dronefly-monorepo) printf '%s\n' "$MONOREPO_DIR" ;;
        dronefly)
            if [ -d "$WORKSPACE_DIR/dronefly/.git" ] || [ "$WORKSPACE_DIR" = "$DRONEFLY_DIR" ]; then
                printf '%s\n' "$WORKSPACE_DIR/dronefly"
            else
                printf '%s\n' "$DRONEFLY_DIR"
            fi
            ;;
        *) printf '%s\n' "$WORKSPACE_DIR/$1" ;;
    esac
}

is_checkout() { [ -d "$1/.git" ]; }

is_dirty() { [ -n "$(git -C "$1" status --porcelain 2>/dev/null || true)" ]; }

# Accept either a checkout name (dronefly-core) or its short form (core) on the command
# line; anything else is passed through so a typo surfaces as "no checkout at ...".
resolve_repo() {
    case "$1" in
        core|discord|cli|miner|doc|bots) printf 'dronefly-%s\n' "$1" ;;
        *) printf '%s\n' "$1" ;;
    esac
}

# The one virtualenv of the workspace. Commands run through it with `uv run --project`,
# so a checkout's own .venv is never created or used.
venv_dir() { printf '%s\n' "$MONOREPO_DIR/.venv"; }

sync_env() {
    local dir="$MONOREPO_DIR" args
    if [ -f "$dir/pyproject.toml" ]; then
        if [ -f "$dir/uv.lock" ]; then
            args="sync --locked"
        else
            args="sync"
            warn "$dir has no uv.lock; syncing without --locked"
        fi
    elif [ "$DRY_RUN" -eq 1 ]; then
        # A dry run may be about to clone the monorepo; show the intent, change nothing.
        args="sync --locked"
    else
        die "no monorepo at $dir - run '$PROG init', or pass --monorepo DIR"
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        say "+ (cd $dir && uv $args${TARGET_PYTHON:+ --python $TARGET_PYTHON})"
        return
    fi
    say "venv     : syncing $dir/.venv"
    # $args is a fixed list ("sync --locked" or "sync") and must split into words.
    if [ -n "$TARGET_PYTHON" ]; then
        ( cd "$dir" && uv $args --python "$TARGET_PYTHON" )
    else
        ( cd "$dir" && uv $args )
    fi
}

clone_repo() {
    local repo="$1" dir
    dir="$(repo_dir "$repo")"
    if [ "$repo" = "Red-DiscordBot" ]; then
        run git clone --branch "$FORK_BRANCH" "https://github.com/$FORK_SLUG.git" "$dir"
    else
        run git clone "https://github.com/$ORG/$repo.git" "$dir"
    fi
}

install_hooks() {
    local repo dir runner
    if have uvx; then
        runner="uvx"
    elif have pre-commit; then
        runner="pre-commit"
    else
        die "neither uvx nor pre-commit is installed (needed for the git hooks; --no-hooks skips this)"
    fi
    for repo in $SIBLINGS dronefly; do
        dir="$(repo_dir "$repo")"
        is_checkout "$dir" || continue
        [ -f "$dir/.pre-commit-config.yaml" ] || continue
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ (cd $dir && $runner pre-commit install)"
            continue
        fi
        if [ "$runner" = "uvx" ]; then
            ( cd "$dir" && uvx pre-commit install >/dev/null )
        else
            ( cd "$dir" && pre-commit install >/dev/null )
        fi
        say "hooks    : $repo"
    done
}

write_vscode() {
    local dir repo settings paths other
    dir="$MONOREPO_DIR"
    if [ -f "$dir/dronefly.code-workspace" ]; then
        say "vscode   : $dir/dronefly.code-workspace (existing)"
    else
        warn "$dir has no dronefly.code-workspace (it is tracked in $MONOREPO_SLUG)"
    fi
    # Per-checkout settings, for opening a checkout on its own. Skipped when the file
    # already exists, or is tracked by git (dronefly-miner tracks its own).
    for repo in $SIBLINGS dronefly; do
        dir="$(repo_dir "$repo")"
        is_checkout "$dir" || continue
        settings="$dir/.vscode/settings.json"
        [ -e "$settings" ] && continue
        if git -C "$dir" ls-files --error-unmatch .vscode/settings.json >/dev/null 2>&1; then
            continue
        fi
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ write $settings"
            continue
        fi
        paths=""
        for other in dronefly dronefly-core dronefly-discord dronefly-miner dronefly-cli dronefly-doc dronefly-bots Red-DiscordBot; do
            paths="$paths
        \"../$other\","
        done
        paths="${paths%,}"
        mkdir -p "$dir/.vscode"
        cat > "$settings" <<EOF
{
    "python.defaultInterpreterPath": "$MONOREPO_DIR/.venv/bin/python",
    "python.analysis.diagnosticMode": "workspace",
    "python.analysis.extraPaths": [$paths
    ]
}
EOF
        say "vscode   : $repo/.vscode/settings.json"
    done
}

cmd_init() {
    have git || die "git is not installed"
    have uv || die "uv is not installed (https://docs.astral.sh/uv)"
    local repo dir

    if [ -f "$MONOREPO_DIR/pyproject.toml" ]; then
        say "monorepo : $MONOREPO_DIR (existing)"
    elif [ -e "$MONOREPO_DIR" ] && [ -n "$(ls -A "$MONOREPO_DIR" 2>/dev/null || true)" ]; then
        die "$MONOREPO_DIR exists but is not a dronefly-monorepo checkout (no pyproject.toml)"
    else
        say "monorepo : cloning $MONOREPO_SLUG into $MONOREPO_DIR"
        mkdir -p "$(dirname "$MONOREPO_DIR")"
        run git clone "https://github.com/$MONOREPO_SLUG.git" "$MONOREPO_DIR"
    fi

    for repo in $SIBLINGS; do
        dir="$(repo_dir "$repo")"
        if is_checkout "$dir"; then
            say "present  : $repo"
            continue
        fi
        if [ -e "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null || true)" ]; then
            warn "skip $repo: $dir exists and is not a git checkout"
            continue
        fi
        say "clone    : $repo"
        clone_repo "$repo" || warn "could not clone $repo"
    done

    dir="$(repo_dir dronefly)"
    is_checkout "$dir" || warn "dronefly is not a git checkout at $dir"

    sync_env
    [ "$NO_HOOKS" -eq 1 ] || install_hooks
    [ "$NO_VSCODE" -eq 1 ] || write_vscode

    say ""
    say "Workspace: $WORKSPACE_DIR"
    say "  tests    $PROG test"
    say "  check    $PROG check"
    say "  cli      $PROG cli"
    say "  miner    $PROG miner build"
    say "  shell    $PROG shell"
    say "  status   $PROG status"
    say "  update   $PROG update"
    say "  editor   code $MONOREPO_DIR/dronefly.code-workspace"
}

cmd_update() {
    have git || die "git is not installed"
    have uv || die "uv is not installed"
    local repo dir branch before after failed=0
    for repo in $REPOS; do
        dir="$(repo_dir "$repo")"
        if ! is_checkout "$dir"; then
            warn "missing: $repo ($dir)"
            failed=1
            continue
        fi
        if is_dirty "$dir"; then
            say "skip     : $repo (uncommitted changes)"
            continue
        fi
        branch="$(git -C "$dir" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
        if [ "$branch" = "HEAD" ]; then
            say "skip     : $repo (detached HEAD at $(git -C "$dir" rev-parse --short HEAD))"
            continue
        fi
        before="$(git -C "$dir" rev-parse --short HEAD)"
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ git -C $dir fetch --prune --quiet"
            say "+ git -C $dir merge --ff-only origin/$branch"
            continue
        fi
        if ! git -C "$dir" fetch --prune --quiet; then
            say "FAILED   : $repo (could not fetch)"
            failed=1
            continue
        fi
        # Prefer the configured upstream; fall back to origin/<branch> for a local branch
        # that tracks nothing yet (the fork's dronefly/3.5 was created that way).
        if git -C "$dir" rev-parse --verify -q '@{upstream}' >/dev/null 2>&1; then
            target='@{upstream}'
        elif git -C "$dir" rev-parse --verify -q "refs/remotes/origin/$branch" >/dev/null 2>&1; then
            target="origin/$branch"
        else
            say "skip     : $repo ($branch has no upstream)"
            continue
        fi
        if ! git -C "$dir" merge --ff-only --quiet "$target" >/dev/null 2>&1; then
            say "FAILED   : $repo ($branch did not fast-forward from $target; sort it out by hand)"
            failed=1
            continue
        fi
        after="$(git -C "$dir" rev-parse --short HEAD)"
        if [ "$before" = "$after" ]; then
            say "current  : $repo $branch $after"
        else
            say "updated  : $repo $branch $before -> $after"
        fi
    done

    sync_env
    [ "$failed" -eq 0 ] || exit 1
}

cmd_status() {
    local repo dir branch head state venv
    say "workspace: $WORKSPACE_DIR"
    say "monorepo : $MONOREPO_DIR"
    say ""
    printf '%-18s %-22s %-9s %s\n' CHECKOUT BRANCH HEAD STATE
    for repo in $REPOS; do
        dir="$(repo_dir "$repo")"
        if ! is_checkout "$dir"; then
            printf '%-18s %s\n' "$repo" "missing"
            continue
        fi
        branch="$(git -C "$dir" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
        head="$(git -C "$dir" rev-parse --short HEAD 2>/dev/null || echo '?')"
        if is_dirty "$dir"; then state="dirty"; else state="clean"; fi
        printf '%-18s %-22s %-9s %s\n' "$repo" "$branch" "$head" "$state"
    done

    venv="$MONOREPO_DIR/.venv/bin/python"
    say ""
    if [ ! -x "$venv" ]; then
        say "venv     : missing (no $venv); run '$PROG init'"
        return 0
    fi
    "$venv" - <<'PY'
import platform
import sys
from importlib.metadata import PackageNotFoundError, version

print("python   :", platform.python_version(), f"({sys.executable})")
for name in (
    "Red-DiscordBot",
    "aiohttp",
    "filelock",
    "discord.py",
    "dronefly-core",
    "dronefly-discord",
    "dronefly-miner",
):
    try:
        print(f"{name:<17}: {version(name)}")
    except PackageNotFoundError:
        print(f"{name:<17}: MISSING")
PY
}

cmd_sync() {
    [ -n "$FROM_HOST" ] || die "sync needs --from USER@HOST (the host whose refs to mirror)"
    have git || die "git is not installed"
    have ssh || die "ssh is not installed"
    have uv || die "uv is not installed"

    local repo rdir info sha branch url dir failed=0
    for repo in $REPOS; do
        rdir="$FROM_DIR/$repo"
        if ! info="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$FROM_HOST" \
            "git -C '$rdir' rev-parse --verify HEAD 2>/dev/null && git -C '$rdir' branch --show-current 2>/dev/null && git -C '$rdir' remote get-url origin 2>/dev/null")"; then
            warn "not on $FROM_HOST: $rdir"
            failed=1
            continue
        fi
        sha="$(printf '%s\n' "$info" | sed -n 1p)"
        branch="$(printf '%s\n' "$info" | sed -n 2p)"
        url="$(printf '%s\n' "$info" | sed -n 3p)"
        dir="$(repo_dir "$repo")"
        say "ref      : $repo ${branch:-(detached)} $sha (from $FROM_HOST)"

        if ! is_checkout "$dir"; then
            if [ -e "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null || true)" ]; then
                warn "skip $repo: $dir exists and is not a git checkout"
                failed=1
                continue
            fi
            if [ -n "$branch" ]; then
                run git clone --branch "$branch" "$url" "$dir"
            else
                run git clone "$url" "$dir"
            fi
            [ "$DRY_RUN" -eq 1 ] && continue
        fi

        if is_dirty "$dir"; then
            warn "skip $repo: uncommitted changes in $dir"
            failed=1
            continue
        fi
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ git -C $dir fetch --prune --quiet origin"
            say "+ git -C $dir checkout -B ${branch:---detach} $sha"
            continue
        fi
        if ! git -C "$dir" fetch --prune --quiet origin; then
            warn "FAILED $repo: could not fetch from origin ($url)"
            failed=1
            continue
        fi
        # The mirror can only take what is on origin: a commit that exists only on the
        # source host has to be pushed first.
        if ! git -C "$dir" cat-file -e "$sha^{commit}" 2>/dev/null; then
            warn "FAILED $repo: $sha on $FROM_HOST is not on origin - push it first"
            failed=1
            continue
        fi
        if [ -n "$branch" ]; then
            if ! git -C "$dir" checkout --quiet -B "$branch" "$sha"; then
                warn "FAILED $repo: could not check out $branch at $sha"
                failed=1
                continue
            fi
        elif ! git -C "$dir" checkout --quiet --detach "$sha"; then
            warn "FAILED $repo: could not detach at $sha"
            failed=1
            continue
        fi
        say "synced   : $repo ${branch:-(detached)} $(git -C "$dir" rev-parse --short HEAD)"
    done

    sync_env
    say ""
    say "Refs mirrored from $FROM_HOST:$FROM_DIR."
    say "Not done here, by design: systemd units, /etc/systemd/system/red.env, instance"
    say "data (bin/restore_redbot) and the miner database. On the standby the venv Python"
    say "must be the primary's (pyenv 3.11.10): run this in redbot's pyenv shell, or pass"
    say "--python 3.11.10. Verify from the primary with bin/check_standby."
    [ "$failed" -eq 0 ] || exit 1
}

cmd_test() {
    have uv || die "uv is not installed"
    local arg repo dir failed=0
    local repos=()
    if [ "${#POSITIONAL[@]}" -eq 0 ]; then
        for repo in $TEST_REPOS; do repos+=("$repo"); done
    else
        for arg in "${POSITIONAL[@]}"; do repos+=("$(resolve_repo "$arg")"); done
    fi
    for repo in "${repos[@]}"; do
        dir="$(repo_dir "$repo")"
        if ! is_checkout "$dir"; then
            warn "no checkout for $repo at $dir"
            failed=1
            continue
        fi
        say "test     : $repo"
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ (cd $dir && uv run --project $MONOREPO_DIR pytest -q)"
            continue
        fi
        if ! ( cd "$dir" && uv run --project "$MONOREPO_DIR" pytest -q ); then
            warn "FAILED $repo"
            failed=1
        fi
    done
    [ "$failed" -eq 0 ] || exit 1
}

cmd_lint() {
    local arg repo dir failed=0
    local repos=()
    local runner=()
    if [ "${#POSITIONAL[@]}" -eq 0 ]; then
        for repo in $LINT_REPOS; do repos+=("$repo"); done
    else
        for arg in "${POSITIONAL[@]}"; do repos+=("$(resolve_repo "$arg")"); done
    fi
    if have uvx; then
        runner=(uvx pre-commit)
    elif have pre-commit; then
        runner=(pre-commit)
    else
        die "neither uvx nor pre-commit is installed"
    fi
    for repo in "${repos[@]}"; do
        dir="$(repo_dir "$repo")"
        if ! is_checkout "$dir"; then
            warn "no checkout for $repo at $dir"
            failed=1
            continue
        fi
        if [ ! -f "$dir/.pre-commit-config.yaml" ]; then
            say "skip     : $repo (no .pre-commit-config.yaml)"
            continue
        fi
        say "lint     : $repo"
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ (cd $dir && ${runner[*]} run --all-files)"
            continue
        fi
        if ! ( cd "$dir" && "${runner[@]}" run --all-files ); then
            warn "FAILED $repo"
            failed=1
        fi
    done
    [ "$failed" -eq 0 ] || exit 1
}

cmd_check() {
    have uv || die "uv is not installed"
    local repo dir failed=0
    for repo in dronefly-monorepo $LOCK_REPOS; do
        dir="$(repo_dir "$repo")"
        if [ ! -f "$dir/uv.lock" ]; then
            warn "missing lock: $repo ($dir)"
            failed=1
            continue
        fi
        say "lock     : $repo"
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ (cd $dir && uv lock --check)"
            continue
        fi
        if ! ( cd "$dir" && uv lock --check ); then
            warn "FAILED $repo: uv lock --check"
            failed=1
        fi
    done
    say "dep health: audit, divergence"
    if [ "$DRY_RUN" -eq 1 ]; then
        say "+ (cd $MONOREPO_DIR && uv run --project $MONOREPO_DIR python scripts/dep_health.py audit)"
        say "+ (cd $MONOREPO_DIR && uv run --project $MONOREPO_DIR python scripts/dep_health.py divergence --fail)"
    else
        if ! ( cd "$MONOREPO_DIR" && uv run --project "$MONOREPO_DIR" python scripts/dep_health.py audit ); then
            warn "FAILED: dep_health.py audit"
            failed=1
        fi
        if ! ( cd "$MONOREPO_DIR" && uv run --project "$MONOREPO_DIR" python scripts/dep_health.py divergence --fail ); then
            warn "FAILED: dep_health.py divergence"
            failed=1
        fi
    fi
    [ "$failed" -eq 0 ] || exit 1
    [ "$DRY_RUN" -eq 1 ] || say "check    : all clean"
}

cmd_uplift() {
    have uv || die "uv is not installed"
    [ "${#POSITIONAL[@]}" -eq 2 ] || die "uplift needs a package and a version: $PROG uplift PACKAGE VERSION"
    local script="$DRONEFLY_DIR/scripts/raise_floor.py"
    [ -f "$script" ] || die "no uplift script at $script"
    local args=(--monorepo "$MONOREPO_DIR")
    [ "$DRY_RUN" -eq 1 ] && args+=(--dry-run)
    [ "$ALLOW_OTHER_CHANGES" -eq 1 ] && args+=(--allow-other-changes)
    [ "$COMMIT" -eq 1 ] && args+=(--commit)
    ( cd "$MONOREPO_DIR" && uv run --project "$MONOREPO_DIR" python "$script" "${args[@]}" "${POSITIONAL[@]}" )
}

cmd_run() {
    have uv || die "uv is not installed"
    [ "${#POSITIONAL[@]}" -ge 2 ] || die "run needs a repository and a command: $PROG run REPO CMD [ARGS...]"
    local repo dir
    repo="$(resolve_repo "${POSITIONAL[0]}")"
    dir="$(repo_dir "$repo")"
    is_checkout "$dir" || die "no checkout for $repo at $dir"
    local cmd=("${POSITIONAL[@]:1}")
    if [ "$DRY_RUN" -eq 1 ]; then
        say "+ (cd $dir && uv run --project $MONOREPO_DIR ${cmd[*]})"
        return 0
    fi
    ( cd "$dir" && uv run --project "$MONOREPO_DIR" "${cmd[@]}" )
}

# Run one of the workspace's console scripts (dronefly, dronefly-miner) from the shared
# virtualenv, with its arguments passed through untouched.
run_console() {
    local exe="$1"
    have uv || die "uv is not installed"
    [ -f "$MONOREPO_DIR/pyproject.toml" ] || die "no monorepo at $MONOREPO_DIR - run '$PROG init', or pass --monorepo DIR"
    if [ "${#POSITIONAL[@]}" -gt 0 ]; then
        if [ "$DRY_RUN" -eq 1 ]; then
            say "+ uv run --project $MONOREPO_DIR $exe ${POSITIONAL[*]}"
            return 0
        fi
        exec uv run --project "$MONOREPO_DIR" "$exe" "${POSITIONAL[@]}"
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        say "+ uv run --project $MONOREPO_DIR $exe"
        return 0
    fi
    exec uv run --project "$MONOREPO_DIR" "$exe"
}

cmd_cli() { run_console dronefly; }

cmd_miner() { run_console dronefly-miner; }

cmd_shell() {
    local venv shell_bin
    venv="$(venv_dir)"
    [ -x "$venv/bin/python" ] || die "no virtualenv at $venv; run '$PROG init' or '$PROG update'"
    shell_bin="${SHELL:-/bin/bash}"
    if [ "$DRY_RUN" -eq 1 ]; then
        say "+ VIRTUAL_ENV=$venv PATH=$venv/bin:\$PATH UV_NO_PROJECT=1 $shell_bin"
        return 0
    fi
    say "shell    : $venv (plain 'uv run' uses it from any checkout; exit to leave)"
    say "           sync dependencies only from the monorepo ('$PROG update' or 'uv sync' there)"
    export VIRTUAL_ENV="$venv"
    export PATH="$venv/bin:$PATH"
    export UV_NO_PROJECT=1
    exec "$shell_bin"
}

case "$COMMAND" in
    init) cmd_init ;;
    update) cmd_update ;;
    status) cmd_status ;;
    sync) cmd_sync ;;
    test) cmd_test ;;
    lint) cmd_lint ;;
    check) cmd_check ;;
    uplift) cmd_uplift ;;
    run) cmd_run ;;
    cli) cmd_cli ;;
    miner) cmd_miner ;;
    shell) cmd_shell ;;
esac

