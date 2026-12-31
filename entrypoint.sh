#!/bin/sh
set -e

echo "Applying database migrations..."
python manage.py migrate --noinput

echo "Collecting static files..."
python manage.py collectstatic --noinput >/dev/null

if [ -n "$SEED_ADMIN_EMAIL" ] && [ -n "$SEED_ADMIN_PASSWORD" ]; then
  echo "Running idempotent seed..."
  python seed.py || true
fi

if [ "$1" = "worker" ]; then
  shift
  exec celery -A config worker -l "${LOG_LEVEL:-info}" --concurrency "${CELERY_CONCURRENCY:-2}" "$@"
fi
if [ "$1" = "beat" ]; then
  shift
  exec celery -A config beat -l "${LOG_LEVEL:-info}" "$@"
fi

# exec daphne -b 0.0.0.0 -p 8000 config.asgi:application
exec daphne -b 0.0.0.0 -p "${PORT:-8000}" config.asgi:application
