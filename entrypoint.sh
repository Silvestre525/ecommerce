#!/bin/sh
set -eu
umask 027

if [ "$#" -eq 0 ]; then
    echo "entrypoint: a command is required" >&2
    exit 2
fi

# Dependency waiting is opt-in; migrations/collectstatic belong to separate jobs.
case "${WAIT_FOR_DB:-false}" in
    1|true|yes|on) exec /wait-for-postgres.sh "$@" ;;
    *) exec "$@" ;;
esac
