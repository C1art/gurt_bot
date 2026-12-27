#!/usr/bin/env bash
# Posts to ALERT_WEBHOOK_URL (a Discord webhook) that a systemd unit failed.
# Alerts once per unit until it succeeds again; the unit removes the marker.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

unit=$1
marker="/run/gurtbot-alerted-$unit"

url=$(sed -n 's/^ALERT_WEBHOOK_URL=//p' .env | tail -n 1 | tr -d "\"'\r")
if [[ -z $url || -e $marker ]]; then
  exit 0
fi

# The URL is a secret: passed on stdin so it doesn't show up in the process list.
printf 'url = "%s"\n' "$url" | curl --config - --fail --silent --show-error --output /dev/null \
  --max-time 20 --retry 3 --header "Content-Type: application/json" \
  --data "{\"content\": \"GurtBot: $unit failed. To see why, run: journalctl -u $unit\"}"
touch "$marker"
