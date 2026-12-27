# Deploying GurtBot

Everything runs from `/opt/gurtbot` on the server. Changes to these files don't reach it by themselves: copy them over again. Run all commands as root (`sudo -i`), in that folder.

| Job | When | Log |
|---|---|---|
| `gurtbot-update` | every 5 minutes | `journalctl -u gurtbot-update` |
| `gurtbot-backup` | 04:00 server time, or at startup if missed | `journalctl -u gurtbot-backup` |

## Install

Needs Docker with the Compose plugin, `rclone` and `curl`.

1. Copy the files from this folder to `/opt/gurtbot`, then:

   ```sh
   cd /opt/gurtbot
   chmod +x update.sh backup.sh alert.sh
   cp .env.example .env
   chmod 600 .env
   ```

2. Fill in `.env`.
3. Run `rclone config --config /opt/gurtbot/rclone.conf` and create a Google Drive remote named `gdrive`:
   - Choose the `drive.file` scope, which only gives access to files rclone created.
   - If you use your own Google client ID, publish its app. Logins for apps in "Testing" expire after 7 days.
   - Then run `chmod 600 rclone.conf`.
4. Run both jobs once by hand:

   ```sh
   ./update.sh
   docker compose logs bot
   ./backup.sh
   rclone --config rclone.conf lsf gdrive:gurtbot-backups
   ```

5. Install the services and start the timers:

   ```sh
   cp gurtbot-*.service gurtbot-*.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now gurtbot-update.timer gurtbot-backup.timer
   systemctl list-timers 'gurtbot-*'
   ```

6. If you set `ALERT_WEBHOOK_URL`, send a test alert:

   ```sh
   ./alert.sh test
   rm /run/gurtbot-alerted-test
   ```

Backups don't include `.env` or `rclone.conf`. Keep copies in a password manager.

## Update

New releases install themselves within about 5 minutes. To update now, run `systemctl start gurtbot-update`.

The job skips the bot if it already runs the newest image, so after changing `.env` or `compose.yaml`, run `docker compose up -d bot`.

You get one alert when a job starts failing, then no more until it has succeeded or the server restarts.

## Roll back

`update.sh` can't switch to an older release, because an older image can't run migrations on a newer database.

1. `systemctl stop gurtbot-update.timer`
2. Set `GURTBOT_VERSION` in `.env` to the older release, such as `0.1.0`.
3. `docker compose up -d bot`
4. `systemctl start gurtbot-update.timer`

The bot stays on that release until you remove `GURTBOT_VERSION`.

## Restore a backup

This restores into a new database and swaps it in, so the current one is kept until you delete it.

1. Stop the timers, wait for any running job, then stop the bot:

   ```sh
   systemctl stop gurtbot-update.timer gurtbot-backup.timer
   flock /run/gurtbot.lock true
   docker compose stop bot
   docker compose up -d --wait db
   ```

2. Pick a backup and download it:

   ```sh
   rclone --config rclone.conf lsf gdrive:gurtbot-backups
   rclone --config rclone.conf copyto gdrive:gurtbot-backups/<name>.dump restore.dump
   ```

3. Restore it. If this fails, the current database is untouched; run `docker compose exec -T db dropdb -U gurtbot gurtbot_restored` before trying again.

   ```sh
   docker compose exec -T db createdb -U gurtbot gurtbot_restored
   docker compose exec -T db pg_restore -U gurtbot -d gurtbot_restored --exit-on-error < restore.dump
   ```

4. Swap the databases, then migrate and start the bot:

   ```sh
   docker compose exec -T db psql -U gurtbot -d postgres -v ON_ERROR_STOP=1 \
     -c 'ALTER DATABASE gurtbot RENAME TO gurtbot_old' \
     -c 'ALTER DATABASE gurtbot_restored RENAME TO gurtbot'
   ./update.sh
   ```

5. Check that the bot works and its data is right. Then clean up:

   ```sh
   rm restore.dump
   docker compose exec -T db dropdb -U gurtbot gurtbot_old
   systemctl start gurtbot-update.timer gurtbot-backup.timer
   ```

Try this now and then: the nightly check only reads a backup's index, not all of its data.
