#!/usr/bin/env bash
# Deploy the latest Ardua Books image. Runs ON books, in /opt/ardua_books.
#
# The `deploy` job in .github/workflows/deploy.yml copies this file to books
# with scp and runs it over ssh:
#
#     printf '%s\n' "$GHCR_PAT" | ssh books 'bash /opt/ardua_books/remote_deploy.sh <registry-user>'
#
# The GHCR token arrives as the first line of stdin and goes to
# `docker login --password-stdin`, so it never appears in any command line.
# Before 3.3.14 it was inlined in the ssh command, where `ps` on the runner
# and on books could see it.
#
# Fails loudly, with the container state, rather than hanging. The
# 2026-12-12 outage was two of these deploys running at once and then
# waiting forever on `pg_isready`. The workflow now queues deploys and pins
# them to one runner. This script adds a lock on books and bounded waits.
#
# Tunables (environment; the defaults are what production uses):
#   DEPLOY_DIR         compose project directory    (/opt/ardua_books)
#   PG_WAIT_SECONDS    how long to wait for Postgres (120)
#   LOCK_WAIT_SECONDS  how long to wait for another deploy's lock (600)

set -euo pipefail

DEPLOY_DIR="${DEPLOY_DIR:-/opt/ardua_books}"
PG_WAIT_SECONDS="${PG_WAIT_SECONDS:-120}"
LOCK_WAIT_SECONDS="${LOCK_WAIT_SECONDS:-600}"
REGISTRY=ghcr.io

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo "usage: remote_deploy.sh <registry-user>   (registry token on stdin)" >&2
    exit 2
fi
registry_user="$1"

# `read` returns 1 when the token has no trailing newline but still sets it.
registry_token=""
IFS= read -r registry_token || true
if [ -z "$registry_token" ]; then
    echo "error: no registry token on stdin" >&2
    exit 2
fi

cd "$DEPLOY_DIR"

# One deploy at a time on books, whichever runner (or person) started it.
exec 9>"$DEPLOY_DIR/.deploy.lock"
if ! flock -w "$LOCK_WAIT_SECONDS" 9; then
    echo "error: another deploy still holds $DEPLOY_DIR/.deploy.lock after ${LOCK_WAIT_SECONDS}s" >&2
    exit 1
fi

# From here on, any failure prints the container state before exiting.
on_exit() {
    local rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "::error::deploy failed (exit $rc); container state follows" >&2
        docker compose ps -a </dev/null >&2 || true
    fi
}
trap on_exit EXIT

printf '%s\n' "$registry_token" | docker login "$REGISTRY" -u "$registry_user" --password-stdin
unset registry_token

docker compose pull web </dev/null
docker compose up -d --force-recreate --remove-orphans </dev/null
docker image prune -f </dev/null

echo "Waiting up to ${PG_WAIT_SECONDS}s for postgres..."
deadline=$((SECONDS + PG_WAIT_SECONDS))
until docker compose exec -T db pg_isready </dev/null; do
    if [ "$SECONDS" -ge "$deadline" ]; then
        echo "::error::postgres not ready after ${PG_WAIT_SECONDS}s; last 50 db log lines follow" >&2
        docker compose logs --no-color --tail 50 db </dev/null >&2 || true
        exit 1
    fi
    sleep 1
done

docker compose exec -T web python manage.py migrate </dev/null
docker compose exec -T web python manage.py collectstatic --noinput </dev/null

# Re-apply the read-only reporting role after migrate, so tables a migration
# just added are granted (or denied) on this deploy.
docker compose exec -T db sh -c 'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
    < "$DEPLOY_DIR/readonly_role.sql"

echo "Deploy finished."
