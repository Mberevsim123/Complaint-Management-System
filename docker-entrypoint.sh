#!/bin/sh
# Container entrypoint.
#   docker-entrypoint.sh          → (optional) release steps, then the web server
#   docker-entrypoint.sh release  → release steps only: migrate + seed, exit (Railway preDeployCommand)
# Release steps run in ONE process before any web worker starts, so first-run seeding never races.
set -e

release() {
  echo "release: applying database migrations"
  flask --app wsgi db upgrade
  echo "release: seeding defaults / first super admin"
  flask --app wsgi bootstrap
}

[ -z "${SECRET_KEY:-}" ] && echo "entrypoint: SECRET_KEY not set — a unique app key is generated once and stored in the database"
[ -z "${DATABASE_URL:-}" ] && echo "entrypoint: DATABASE_URL not set — auto-mapping Railway PG* variables / volume SQLite"

if [ "${1:-web}" = "release" ]; then
  release
  exit 0
fi

if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  release
fi

exec gunicorn -c gunicorn.conf.py wsgi:app
