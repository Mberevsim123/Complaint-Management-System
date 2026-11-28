#!/bin/sh
# Container entrypoint: optional migrations, then the web server.
# On Railway, migrations run once per deploy via `preDeployCommand` (railway.json),
# so RUN_MIGRATIONS=0 there; plain `docker run` defaults to migrating on start.
set -e

# Pre-flight: fail with a clear message (not a traceback) when required variables are absent.
if [ "${APP_ENV:-production}" = "production" ]; then
  missing=""
  for var in SECRET_KEY DATABASE_URL; do
    eval "value=\${$var:-}"
    [ -z "$value" ] && missing="$missing $var"
  done
  if [ -n "$missing" ]; then
    echo "entrypoint: FATAL — required environment variables are not set:$missing"
    echo "entrypoint: Railway → this web service → Variables → Raw Editor → paste deploy/railway.production.env,"
    echo "entrypoint: then click 'Deploy' to apply the staged changes. See DEPLOYMENT.md §1."
    exit 1
  fi
fi

if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  echo "entrypoint: applying database migrations"
  flask --app wsgi db upgrade
fi

if [ -n "${UPLOAD_FOLDER:-}" ] && [ ! -w "${UPLOAD_FOLDER}" ] 2>/dev/null; then
  mkdir -p "${UPLOAD_FOLDER}" 2>/dev/null || echo "entrypoint: WARNING upload folder ${UPLOAD_FOLDER} is not writable"
fi

exec gunicorn -c gunicorn.conf.py wsgi:app
