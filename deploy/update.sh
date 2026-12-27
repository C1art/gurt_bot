#!/usr/bin/env bash
# Updates GurtBot to the newest image. Any failure stops the script, so a failed
# migration leaves the old bot running.
#
# To roll back, don't use this script: an older image can't run migrations on a
# newer database. Instead:
#   1. sudo systemctl stop gurtbot-update.timer
#   2. set GURTBOT_VERSION in .env
#   3. docker compose up -d bot
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

docker compose pull
docker compose up -d --wait db
docker compose run --rm -T migrate
docker compose up -d bot

# Superseded images would otherwise fill the disk.
docker image prune -f --filter "label=org.opencontainers.image.source=https://github.com/C1art/gurt_bot"
