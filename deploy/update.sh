#!/usr/bin/env bash
# Updates GurtBot to the newest image. Any failure stops the script, so a failed
# migration leaves the old bot running and is retried on the next run.
# See README.md for rolling back.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Shared with backup.sh, because updating can restart the database.
exec 9>/run/gurtbot.lock
flock 9

docker compose pull
docker compose up -d --wait db

image=$(docker compose config --images | grep '/gurt_bot:')
newest=$(docker image inspect --format '{{.Id}}' "$image")
container=$(docker compose ps --quiet --status running bot)
running=
if [[ -n $container ]]; then
  running=$(docker inspect --format '{{.Image}}' "$container")
fi

if [[ $running == "$newest" ]]; then
  echo "The bot already runs the newest image"
else
  docker compose run --rm -T migrate
  docker compose up -d bot
fi

# Superseded images would otherwise fill the disk.
docker image prune -f --filter "label=org.opencontainers.image.source=https://github.com/C1art/gurt_bot"
