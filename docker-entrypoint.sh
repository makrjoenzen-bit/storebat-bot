#!/bin/sh
set -e
# Ensure mounted ./data is writable by the non-root bot user, then drop privileges.
mkdir -p /app/data/backups /app/data/logs
chown -R bot:bot /app/data
exec gosu bot "$@"
