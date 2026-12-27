#!/usr/bin/env bash
# Uploads a checked database backup, then deletes remote backups older than 30 days.
# Any failure stops the script. See README.md for restoring.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

remote=gdrive:gurtbot-backups
rclone=(rclone --config /opt/gurtbot/rclone.conf)

# Shared with update.sh, which can restart the database.
exec 9>/run/gurtbot.lock
flock 9

umask 077
workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT

name="gurtbot-$(date -u +%Y%m%dT%H%M%SZ).dump"
dump="$workdir/$name"

docker compose up -d --wait db
docker compose exec -T db pg_dump -U gurtbot -d gurtbot -Fc >"$dump"
docker compose exec -T db pg_restore --list <"$dump" >/dev/null

"${rclone[@]}" copyto "$dump" "$remote/$name"
"${rclone[@]}" delete "$remote" --min-age 30d --include "gurtbot-*.dump"

echo "Uploaded $name"
