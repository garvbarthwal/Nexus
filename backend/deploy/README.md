# Run Nexus workers on a Linux server

These files are deployment templates. They have not been installed or started on your server. They assume a Linux server running systemd, Python 3.11+, an application directory at `/opt/nexus/backend`, and an existing PostgreSQL 16 database.

There are two independent processes:

- `nexus-bot.service` receives Telegram updates, calls GPT when needed, and saves notification tasks.
- `nexus-worker.service` reads due tasks from PostgreSQL and delivers Telegram messages. It does **not** call `getUpdates` or start polling, and does not need an OpenAI key.

FastAPI is optional for scheduling and delivery. It provides protected inspection endpoints when running. Both processes can run on one server, or on separate servers connected to the same PostgreSQL database. PostgreSQL is the durable queue; process memory holds no schedule that would be lost on restart.

## Prepare the server

Install Python, venv support, and either PostgreSQL 16 or Docker Compose for the existing `docker-compose.yml`. Keep PostgreSQL on localhost or your private network. If a worker connects over an untrusted network, use PostgreSQL TLS with certificate verification and restrict network access.

Create the service user once:

```bash
sudo useradd --system --home-dir /opt/nexus --shell /usr/sbin/nologin nexus
sudo install -d -o nexus -g nexus -m 0750 /opt/nexus/backend
```

Copy the project into `/opt/nexus/backend`, excluding `.venv`, `.env`, caches, and `.git`. For example, from a project checkout already on that server:

```bash
sudo rsync -a --exclude='.venv' --exclude='.env' --exclude='.git' \
  --exclude='__pycache__' --exclude='.pytest_cache' ./ /opt/nexus/backend/
sudo chown -R nexus:nexus /opt/nexus/backend
sudo -u nexus python3 -m venv /opt/nexus/backend/.venv
sudo -u nexus /opt/nexus/backend/.venv/bin/pip install -r /opt/nexus/backend/requirements.txt
```

Provide server configuration using the existing environment-variable contract. The templates read a root-owned environment file; you can provision that file from your deployment secret manager. No secret values belong in the service files or repository.

```bash
sudo install -d -m 0700 /etc/nexus
sudo install -m 0600 /opt/nexus/backend/.env.example /etc/nexus/nexus.env
sudoedit /etc/nexus/nexus.env
```

Set the real `DATABASE_URL`, `TELEGRAM_BOT_TOKEN`, `ADMIN_API_KEY`, and `OPENAI_API_KEY` there. Use a model your API key can access. Keep plain `KEY=value` assignments, without shell commands or variable substitutions. The OpenAI key is used by the bot process; the notification worker only requires the Telegram token and database connection. If deploying the worker alone, omit the OpenAI/admin keys from its environment file.

Suggested scheduling settings:

```env
DEFAULT_TIMEZONE=Asia/Kolkata
WORKER_NAME=nexus-worker-1
WORKER_POLL_SECONDS=5
WORKER_LEASE_SECONDS=120
WORKER_MAX_ATTEMPTS=5
WORKER_HEALTH_MAX_AGE_SECONDS=120
MAX_PENDING_TASKS_PER_USER=100
```

Set a distinct `WORKER_NAME` for each server/worker group when inspecting health. Keep the server clock synchronized. Individual Telegram users can override the default with `/timezone Area/City`; scheduled instants are stored in UTC.

## Migrate, install, and start

Start PostgreSQL first. The provided development Compose file uses a named volume and `restart: unless-stopped`; do not use the temporary test Compose file for real reminders. Keep normal database backups.

Run migrations with the same service environment, without placing the database password in the command line:

```bash
sudo systemd-run --unit=nexus-migrate --wait --pipe --collect \
  --property=User=nexus \
  --property=WorkingDirectory=/opt/nexus/backend \
  --property=EnvironmentFile=/etc/nexus/nexus.env \
  /opt/nexus/backend/.venv/bin/alembic upgrade head
```

Install the two service files. If you chose another application path/user, edit `WorkingDirectory`, `ExecStart`, `ExecStartPre`, `User`, and `Group` first. The hardened units intentionally cannot access home directories; keep the checkout under `/opt` or adjust that policy deliberately.

```bash
sudo install -m 0644 /opt/nexus/backend/deploy/systemd/nexus-worker.service /etc/systemd/system/
sudo install -m 0644 /opt/nexus/backend/deploy/systemd/nexus-bot.service /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/nexus-worker.service /etc/systemd/system/nexus-bot.service
sudo systemctl daemon-reload
```

Stop any existing polling worker for this token, including the one on your laptop, before starting the bot service. There must be only one Telegram polling process per token. Multiple notification workers can claim tasks safely, but start with one.

```bash
sudo systemctl enable --now nexus-worker.service nexus-bot.service
sudo systemctl status nexus-worker.service nexus-bot.service
```

`enable` starts the services at boot. `Restart=always` recovers from unexpected exits; explicitly running `systemctl stop` keeps a service stopped. Both services have resource limits, journal logging, restricted filesystem access, and graceful-stop timeouts. The worker validates its database schema before starting. If PostgreSQL is not ready at boot, systemd retries startup.

## Verify and monitor

```bash
sudo journalctl -u nexus-worker.service -u nexus-bot.service -f
```

Look for `task_worker_started`, `polling_started`, and `scheduled_task_updated`. Logs contain task IDs and statuses, not notification contents or credentials.

Check worker readiness and heartbeat using the configured environment:

```bash
sudo systemd-run --unit=nexus-worker-check --wait --pipe --collect \
  --property=User=nexus \
  --property=WorkingDirectory=/opt/nexus/backend \
  --property=EnvironmentFile=/etc/nexus/nexus.env \
  /opt/nexus/backend/.venv/bin/python -m app.worker.runner --healthcheck
```

Exit code 0 means a recent running heartbeat exists for the configured worker name; exit code 1 means none was found or the database is unavailable. This checks liveness/database access, not whether Telegram is reachable. `--check` validates configuration and schema without needing an already-running worker or sending a message.

If FastAPI is running, authorized operators can inspect:

- `GET /api/v1/workers/health`: HTTP 200 with an active heartbeat, HTTP 503 otherwise.
- `GET /api/v1/users/{user_id}/tasks`: paginated task payload, due time, attempts, delivery status, and sanitized last error.

Both endpoints require `X-Admin-API-Key`. The public `/health` endpoint remains a database/API check only. Configure your monitoring to poll worker health and report `unknown`/`failed` tasks; systemd restart alone cannot resolve uncertain Telegram delivery.

In Telegram, finish the registration questions shown by `/start` (or leave the form with `/cancel_registration`), then test:

```text
/timezone Asia/Kolkata
Remind me in two minutes to submit my report. Include: bring the final PDF.
/reminders
```

The bot should confirm the exact saved date/time and a cancellation ID. The later message should include the reminder and supplied context. For persistence testing, stop the worker after scheduling, wait past the due time, then start it again: the overdue pending task should be delivered. Do this with a test reminder, not important notifications.

## Delivery guarantees and recovery

Tasks move through `pending → leased → sending → sent`. Claiming uses PostgreSQL row locks with `SKIP LOCKED`. A lease token prevents an older worker from acting after another worker reclaims an abandoned task.

- A worker that dies while a task is merely `leased` has not begun sending. After lease expiry, another worker returns it to `pending`.
- A worker that dies after the durable `sending` marker may already have delivered the message. After lease expiry, that task becomes `unknown` and is not automatically resent. Timeouts and Telegram 5xx errors are also uncertain.
- Explicit Telegram 429 rejections are rescheduled using `retry_after`, with a bounded attempt count. The retry time survives restarts. Other explicit 4xx rejections become `failed`.
- Every notification has an outgoing message row and delivery status. A successful retry reuses the same outgoing row. No database transaction remains open during the Telegram HTTP call.
- Pending jobs missed during an outage are delivered when the worker returns. They do not expire automatically. A large overdue queue is drained gradually.
- `/cancel <id>` can invalidate pending or leased jobs. Once sending has begun, cancellation cannot promise to stop delivery. `/clear` removes the registration profile, stored jobs, history, and memories, but cannot recall a message already sent or in transit.

This design prevents concurrent automatic sends of the same task; it does not promise exactly-once delivery across PostgreSQL and Telegram. Inspect `unknown` tasks and the Telegram chat before creating a replacement reminder. Do not manually reset unknown tasks to pending without checking delivery.

Only one-time Telegram notifications are currently supported. The task payload contains final message text plus supporting context. The worker does not execute arbitrary code or call GPT at delivery time. More task types would require explicit schemas and handlers; a model cannot introduce a new executable task type by inventing a name.

## Updates and rollback

For an update, stop the services, deploy the new checkout/dependencies, apply additive migrations, then restart and verify heartbeat plus a test reminder:

```bash
sudo systemctl stop nexus-bot.service nexus-worker.service
# Deploy the new version and run the migration command above.
sudo systemctl start nexus-worker.service nexus-bot.service
```

For rollback, stop both services, restore the previous known-working code/dependencies, and restart the compatible services. Preserve the database and pending tasks. Do not downgrade migration `0003` on a database with real scheduled jobs: its downgrade drops the queue. If rolling back to code without scheduling support, leave the queue intact and the notification worker stopped until a compatible version is restored. Check `/health`, worker heartbeat, logs, and a test reminder after recovery.

The design uses PostgreSQL's [queue locking behavior](https://www.postgresql.org/docs/16/sql-select.html), systemd's [restart and service controls](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html), and Telegram's [sendMessage API](https://core.telegram.org/bots/api#sendmessage).
