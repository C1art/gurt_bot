# Deploying GurtBot

Everything runs from `/opt/gurtbot` on the server. Changes to these files don't reach it by themselves: copy them over again. Run all commands as root (`sudo -i`), in that folder.

`gurtbot-update` runs every 5 minutes. See its log with `journalctl -u gurtbot-update`.

## Install

Needs Docker with the Compose plugin.

1. Copy the files from this folder to `/opt/gurtbot`, then:

   ```sh
   cd /opt/gurtbot
   chmod +x update.sh
   cp .env.example .env
   chmod 600 .env
   ```

2. Fill in `.env`.
3. Run the update once by hand:

   ```sh
   ./update.sh
   docker compose logs bot
   ```

4. Install the service and start the timer:

   ```sh
   cp gurtbot-update.service gurtbot-update.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl enable --now gurtbot-update.timer
   systemctl list-timers gurtbot-update.timer
   ```

Keep a copy of `.env` in a password manager. Database backups don't include it.

## Update

New releases install themselves within about 5 minutes. To update now, run `systemctl start gurtbot-update`.

The job skips the bot if it already runs the newest image, so after changing `.env` or `compose.yaml`, run `docker compose up -d bot`.

## Roll back

`update.sh` can't switch to an older release, because an older image can't run migrations on a newer database.

1. `systemctl stop gurtbot-update.timer`
2. Set `GURTBOT_VERSION` in `.env` to the older release, such as `0.1.0`.
3. `docker compose up -d bot`
4. `systemctl start gurtbot-update.timer`

The bot stays on that release until you remove `GURTBOT_VERSION`.

## Restore a backup

This restores into a new database and swaps it in, so the current one is kept until you delete it.

You need a `.dump` file made with `pg_dump -Fc`.

1. On your PC, copy the file to the server:

   ```sh
   scp <name>.dump <user>@<server>:restore.dump
   ```

   Then, on the server, move it into place:

   ```sh
   mv /home/<user>/restore.dump /opt/gurtbot/restore.dump
   ```

2. Stop the timer, wait for any running update, then stop the bot:

   ```sh
   systemctl stop gurtbot-update.timer
   flock /run/gurtbot.lock true
   docker compose stop bot
   docker compose up -d --wait db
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
   systemctl start gurtbot-update.timer
   ```
