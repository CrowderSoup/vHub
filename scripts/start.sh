#!/bin/sh
# The container's entry point: migrate, then serve.
#
# migrate is retried a few times, a little longer apart each time, because the
# shared Postgres sometimes has no connection slot free for a moment (one
# deploy failed that way). It's bounded (3, 6 and 9 s of waiting) so a database
# that's really down still fails the deploy inside Kamal's deploy timeout.
set -eu

attempt=1
until python manage.py migrate --noinput; do
  if [ "$attempt" -ge 4 ]; then
    echo "migrate failed $attempt times, giving up" >&2
    exit 1
  fi
  wait=$((attempt * 3))
  echo "migrate failed (attempt $attempt), trying again in ${wait}s" >&2
  sleep "$wait"
  attempt=$((attempt + 1))
done

# One worker: the kitchen screen and a few phones are the whole load, and the
# droplet is short on memory. Photo processing runs in Django's thread pool.
exec uvicorn config.asgi:application --host 0.0.0.0 --port 8000 --workers "${WEB_WORKERS:-1}" \
  --proxy-headers --forwarded-allow-ips '*'
