"""
Tests for deploy/remote_deploy.sh -- the script the CI deploy job runs on books.

The script is run for real with bash, against fake `docker` and `flock`
executables placed first on PATH. The fake docker records each call's argv
(and the stdin given to `docker login`), so the tests can check the order of
steps, that the registry token never reaches a command line, and that a
Postgres that never comes up ends the deploy with its container state
instead of hanging (the 2026-12-12 outage).
"""

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "remote_deploy.sh"
TOKEN = "ghp_FAKEtokenFORtestsONLY0123456789"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

FAKE_DOCKER = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    # Record argv, one call per line, fields separated by spaces.
    printf '%s\\n' "$*" >> "$FAKE_DIR/calls.log"
    case "$*" in
      login*) cat > "$FAKE_DIR/login_stdin" ;;
      "compose ps -a") echo "FAKE-PS: ardua_books-db-1 Created" ;;
      "compose logs"*) echo "FAKE-DB-LOG: database system is shutting down" ;;
      "compose exec -T db pg_isready")
        [ "${FAKE_PG:-ready}" = ready ] || exit 2 ;;
      "compose exec -T db sh -c"*) cat > "$FAKE_DIR/psql_stdin" ;;
    esac
    if [ -n "${FAKE_FAIL:-}" ] && [[ "$*" == *"$FAKE_FAIL"* ]]; then
      echo "fake docker: failing '$*'" >&2
      exit 1
    fi
    exit 0
    """
)

FAKE_FLOCK = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    printf 'flock %s\\n' "$*" >> "$FAKE_DIR/calls.log"
    exit "${FAKE_FLOCK_RC:-0}"
    """
)


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("flock", FAKE_FLOCK)):
        path = bindir / name
        path.write_text(body)
        path.chmod(0o755)
    deploy_dir = tmp_path / "opt"
    deploy_dir.mkdir()
    (deploy_dir / "readonly_role.sql").write_text("-- role sql\n")
    return {
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "FAKE_DIR": str(tmp_path),
        "DEPLOY_DIR": str(deploy_dir),
        "PG_WAIT_SECONDS": "2",
        "LOCK_WAIT_SECONDS": "1",
    }


def run(env, args=("deploy-bot",), stdin=TOKEN + "\n", **extra):
    return subprocess.run(
        ["bash", str(_SCRIPT), *args],
        input=stdin,
        env={**env, **extra},
        capture_output=True,
        text=True,
        timeout=30,
    )


def calls(env):
    log = Path(env["FAKE_DIR"]) / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def test_happy_path_runs_steps_in_order(env):
    result = run(env)
    assert result.returncode == 0, result.stderr
    assert calls(env) == [
        "flock -w 1 9",
        "login ghcr.io -u deploy-bot --password-stdin",
        "compose pull web",
        "compose up -d --force-recreate --remove-orphans",
        "image prune -f",
        "compose exec -T db pg_isready",
        "compose exec -T web python manage.py migrate",
        "compose exec -T web python manage.py collectstatic --noinput",
        'compose exec -T db sh -c psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
    ]
    fake_dir = Path(env["FAKE_DIR"])
    assert (fake_dir / "psql_stdin").read_text() == "-- role sql\n"
    assert "Deploy finished." in result.stdout


def test_token_goes_to_login_stdin_and_never_to_argv(env):
    result = run(env)
    assert result.returncode == 0, result.stderr
    fake_dir = Path(env["FAKE_DIR"])
    assert (fake_dir / "login_stdin").read_text() == TOKEN + "\n"
    assert TOKEN not in "\n".join(calls(env))
    assert TOKEN not in result.stdout + result.stderr


def test_token_without_trailing_newline_is_accepted(env):
    result = run(env, stdin=TOKEN)
    assert result.returncode == 0, result.stderr
    assert (Path(env["FAKE_DIR"]) / "login_stdin").read_text() == TOKEN + "\n"


@pytest.mark.parametrize("stdin", ["", "\n"])
def test_missing_token_fails_before_touching_docker(env, stdin):
    result = run(env, stdin=stdin)
    assert result.returncode == 2
    assert "no registry token" in result.stderr
    assert calls(env) == []


@pytest.mark.parametrize("args", [(), ("",), ("a", "b")])
def test_bad_usage_fails_before_touching_docker(env, args):
    result = run(env, args=args)
    assert result.returncode == 2
    assert "usage:" in result.stderr
    assert calls(env) == []


def test_postgres_never_ready_times_out_with_container_state(env):
    result = run(env, FAKE_PG="never")
    assert result.returncode == 1
    assert "postgres not ready after 2s" in result.stderr
    assert "FAKE-DB-LOG" in result.stderr
    assert "FAKE-PS: ardua_books-db-1 Created" in result.stderr
    log = calls(env)
    assert not any("migrate" in c for c in log)
    # Bounded: about PG_WAIT_SECONDS of one-second polls, not forever.
    polls = [c for c in log if c.endswith("pg_isready")]
    assert 2 <= len(polls) <= 5


def test_lock_held_by_another_deploy_fails_without_deploying(env):
    result = run(env, FAKE_FLOCK_RC="1")
    assert result.returncode == 1
    assert "another deploy still holds" in result.stderr
    assert calls(env) == ["flock -w 1 9"]


@pytest.mark.parametrize(
    "failing, not_reached",
    [
        ("login", "compose pull web"),
        ("compose pull web", "compose up"),
        ("compose up", "pg_isready"),
        # The pre-3.3.14 inline script had no `set -e`: a failed migrate was
        # ignored and the step's result came from the last psql alone.
        ("manage.py migrate", "collectstatic"),
    ],
)
def test_any_failing_step_stops_the_deploy_and_shows_state(env, failing, not_reached):
    result = run(env, FAKE_FAIL=failing)
    assert result.returncode != 0
    assert "deploy failed" in result.stderr
    assert "FAKE-PS:" in result.stderr
    assert not any(not_reached in c for c in calls(env))


def test_real_flock_serialises_deploys(env):
    """With util-linux flock (CI, books), a held lock blocks a second deploy."""
    real_flock = shutil.which("flock", path=os.environ["PATH"])
    if real_flock is None:
        pytest.skip("flock not installed (macOS)")
    (Path(env["PATH"].split(os.pathsep)[0]) / "flock").unlink()
    lock = Path(env["DEPLOY_DIR"]) / ".deploy.lock"
    holder = subprocess.Popen([real_flock, str(lock), "sleep", "5"])
    try:
        # Give the holder time to take the lock.
        for _ in range(50):
            if subprocess.run([real_flock, "-n", str(lock), "true"]).returncode != 0:
                break
            subprocess.run(["sleep", "0.1"])
        result = run(env)
    finally:
        holder.kill()
        holder.wait()
    assert result.returncode == 1
    assert "another deploy still holds" in result.stderr
    assert calls(env) == []
