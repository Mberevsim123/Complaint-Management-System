#!/bin/sh
# Container entrypoint: optional migrations, then the web server.
# On Railway, migrations run once per deploy via `preDeployCommand` (railway.json),
# so RUN_MIGRATIONS=0 there; plain `docker run` defaults to migrating on start.
set -e

# Informational pre-flight: the app auto-configures missing values (see config.platform_defaults).
[ -z "${SECRET_KEY:-}" ] && echo "entrypoint: SECRET_KEY not set — a unique app key will be generated and stored in the database"
[ -z "${DATABASE_URL:-}" ] && echo "entrypoint: DATABASE_URL not set — using Railway PG* variables, a volume SQLite file, or (last resort) ephemeral SQLite"

if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  echo "entrypoint: applying database migrations"
  flask --app wsgi db upgrade
fi

if [ -n "${UPLOAD_FOLDER:-}" ] && [ ! -w "${UPLOAD_FOLDER}" ] 2>/dev/null; then
  mkdir -p "${UPLOAD_FOLDER}" 2>/dev/null || echo "entrypoint: WARNING upload folder ${UPLOAD_FOLDER} is not writable"
fi

exec gunicorn -c gunicorn.conf.py wsgi:app
