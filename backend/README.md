# Nexus conversational backend

Nexus receives private Telegram messages, chats using GPT, and remembers user-provided facts in a lightweight PostgreSQL memory graph. A separate worker delivers scheduled reminders from a durable PostgreSQL queue. Raw conversation history is retained separately from learned facts. No graph server, vector database, embeddings, Redis, or Celery is required. DOCX, text PDFs, and TXT uploads support bounded text extraction and summaries.

After updating the code, stop the old bot, keep your existing `.env`, and run:

```bash
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
python -m app.bot.runner --check
python -m app.bot.runner
```

Migration `0005` adds name-version columns. Running the updated application against an older schema produces PostgreSQL `ProgrammingError`; missing columns/tables now report `database_schema_outdated` with the migration command. Startup logs include a build fingerprint. Compare it with `--check` to confirm the running process loaded the current code. Restarting a terminal process is necessary after source changes.

## Enable GPT on an existing installation

Stop your polling worker with Ctrl+C before restarting it with the new code. Keep your existing `.env`; do not overwrite it with the example file. Add:

```env
OPENAI_API_KEY=your_openai_api_key
OPENAI_MODEL=gpt-6-luna
OPENAI_TIMEOUT_SECONDS=45
OPENAI_MAX_OUTPUT_TOKENS=4096
MEMORY_CONTEXT_LIMIT=24
AI_CONTEXT_CHAR_LIMIT=24000
```

Use an OpenAI Platform API key with API billing/quota, and keep it out of chat, source control, and screenshots. The model is configurable. The default follows the current [GPT-6.1 Terra documentation](https://developers.openai.com/api/docs/models/gpt-6.1-terra), which supports Responses and structured outputs. Availability depends on your API account. The implementation uses the official [Responses structured-output API](https://developers.openai.com/api/docs/guides/structured-outputs) with low reasoning effort for GPT-5/GPT-6 models.

```bash
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
python -m app.bot.runner
```

Restart the API as well if it is not running with reload. Worker logs should show `response_service_ready` with `ai_enabled: true`. A blank key keeps deterministic responses enabled and explains that GPT is not configured. No automatic OpenAI calls are made at startup. Commands and attachments without captions do not call GPT; ordinary text/caption turns make one request that returns both an answer and proposed facts.

Try these messages:

```text
My name is Garv
What is my name?
I am working on Nexus, a personal memory assistant
What am I working on?
/memories
```

You should receive conversational answers. `/memories` shows relationships such as `You → name → Garv` and `You → works on → Nexus`. Restart the worker and ask again to test persistent recall. Existing recent user statements, including messages recorded before GPT was enabled, can supply evidence on the next AI turn. There is no bulk scan of your entire historical database.

If a reply says the AI is temporarily unavailable, inspect the sanitized `ai_request_failed` log: `AuthenticationError` suggests an invalid key, `RateLimitError` can indicate quota/rate limits, and `NotFoundError` can indicate unavailable model access. API responses and credentials are never printed. Verify your OpenAI billing/model access and send the message again. OpenAI calls can incur API charges.

## Requirements and installation

Use Python 3.11+ and PostgreSQL 16. Docker Compose is convenient for PostgreSQL; Python runs directly on your machine.

From this directory:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` before starting. Supply `TELEGRAM_BOT_TOKEN`, `ADMIN_API_KEY`, and `OPENAI_API_KEY` for GPT conversation. Generate an admin key with:

```bash
python -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Keep `.env` private. The old root `config.py` now reads the token from the environment; it no longer contains a credential. Root `main.py` remains a compatibility entry point for the bot. The original experimental inline buttons have been replaced by the history-deletion confirmation.

## Create a Telegram bot

1. Open the official [@BotFather](https://t.me/BotFather) account in Telegram.
2. Send `/newbot`, then follow the prompts for a name and bot username.
3. Copy the issued token into `TELEGRAM_BOT_TOKEN` in `.env`.
4. Open your new bot's private chat. Start the polling worker below, then send `/start`.

These steps follow [Telegram's bot setup guide](https://core.telegram.org/bots/tutorial#obtain-your-bot-token). No live Telegram test is performed by the automated tests.

## Configure and start PostgreSQL

The development Compose service creates database `nexus_db`, user `nexus`, and a persistent named volume. It binds only to `127.0.0.1:5432`.

```bash
docker compose up -d --wait
alembic upgrade head
alembic current
```

The example password is for local development. If you change `POSTGRES_PASSWORD`, also update the password in `DATABASE_URL`; URL-encode special characters in the URL password. Changing the environment does not change credentials in an already initialized PostgreSQL volume. Do not delete a volume containing data you want to retain.

If PostgreSQL is already installed, create an equivalent role and database, set `DATABASE_URL`, and run the migration without Docker. No PostgreSQL extensions are required.

`docker compose stop` stops PostgreSQL while keeping its data. Application restarts and `docker compose down` also preserve the named volume; `docker compose down -v` would delete it.

## Start the API and bot separately

Terminal 1:

```bash
source .venv/bin/activate
uvicorn app.main:app --reload
```

Terminal 2:

```bash
source .venv/bin/activate
python -m app.bot.runner
```

The API binds to `127.0.0.1:8000` by default. To use `API_HOST` and `API_PORT` from `.env`, run `python -m app.main` instead; Uvicorn's CLI has its own `--host` and `--port` options.

Run **only one polling worker per bot token**, including across machines. The API never starts polling. Ctrl+C or SIGTERM requests polling shutdown and releases the database engine after the current operation ends.

If an old webhook conflicts with polling, stop any existing worker, then run:

```bash
python -m app.bot.runner --remove-webhook
```

This removes the webhook while retaining pending updates, then starts polling. Telegram documents polling/webhook exclusivity and update acknowledgement in the [Bot API](https://core.telegram.org/bots/api#getupdates).

## Commands and supported messages

| Command | Behavior |
| --- | --- |
| `/start` | Create/update your Telegram account and conversation, welcome you, and start or resume an unfinished registration form. |
| `/register` | Start editing your name, address, and gender. |
| `/profile` | Show your saved details with buttons to edit name, address, or gender individually. |
| `/skip` | Skip a registration question, or keep the existing value during an individual edit; a Skip button is also provided. |
| `/cancel_registration` | Leave the form, keeping answers already saved. |
| `/help` | Show commands and current capabilities. |
| `/history` | Show the latest 10 eligible stored messages, oldest first, split into Telegram-safe chunks. |
| `/memories` | Show up to 20 active memory relationships and the total learned fact count. |
| `/reminders` | List up to 20 unresolved reminders with their delivery status and cancellation IDs. |
| `/cancel <id>` | Cancel your pending reminder. A message already being sent cannot be recalled. |
| `/timezone [Area/City]` | Show or set your scheduling timezone, for example `/timezone Asia/Kolkata`. |
| `/clear` | Offer Delete/Cancel buttons for your registration profile, stored history, learned memories, and scheduled tasks; confirmation expires after 10 minutes. |

Text and links, documents/PDFs, photos, audio, voice notes, videos, stickers, locations, and contacts are supported. Attachment records retain file identifiers and available filename, MIME type, size, dimensions, duration, and captions. Photo records include all provided sizes and select the largest image as the main file. Available forwarding and message-entity data are preserved. Unknown message types become `other` with their available payload.

Groups, channels, bot senders, edited-message updates, and unrelated private conversations are not ingested. DOCX, text PDF, and TXT files can be downloaded and parsed. Other media is registered but not analysed or transcribed. A media album creates one record per Telegram message with its shared media-group identifier.

`/history` excludes its current command, pending/failed replies, generated history dumps, and old statistics responses. Previous ordinary commands can appear. The REST history endpoint exposes all stored records, including delivery failures and history dumps, for authorized inspection.

Statistics are available only through the protected admin API. Telegram does not offer `/stats`, and entering it returns the unknown-command response. Old statistics responses are excluded from `/history`; existing messages already visible in Telegram are not deleted. Admin statistics count command messages as incoming and all assistant records, including pending/failed records, as assistant messages. Attachments count incoming documents, photos, audio, voice, video, stickers, and other messages with a file ID; locations and contacts are structured messages rather than file attachments.

`/clear` verifies both the callback sender and the private chat against the stored conversation owner. It removes registration fields and progress, the conversation's scheduled tasks and message rows, and the user's graph nodes/edges, retains the Telegram account/conversation identity, and stores a new deletion-result message. It does not delete messages from Telegram, recall notifications already being sent, or retract data already transmitted to an AI provider. Cancelled, expired, and already-consumed confirmations cannot authorize deletion. An in-flight AI result cannot recreate memories or tasks after its incoming message has been cleared.

## Telegram registration form

After `/start`, Nexus sends the welcome as its own message, then starts an unfinished form with a separate, short question such as "Tell me your name." The form asks for:

1. Name (up to 100 characters, or tap **Skip**).
2. Address (up to 500 characters; a city or area is sufficient, or tap **Skip**).
3. Gender (up to 80 characters; choose a button, type your own answer, or tap **Skip**).

Every question shows **Skip** and **Finish later** buttons. Skip advances to the next question without saving a value; Finish later closes the form and keeps answers already saved. All three fields are optional. On completion, a **View profile** button replaces the form keyboard. The older `/skip` and `/cancel_registration` commands still work, but users do not need to type them.

This is a step-by-step form inside the private Telegram chat. Progress and each accepted answer commit to PostgreSQL together with the reply. Restarting the bot preserves the current step; repeating `/start` resumes it, and duplicate Telegram deliveries do not consume another answer. Completing the form returns the bot to normal conversation. Commands such as `/help` and `/reminders` remain available while the form is open. Use `/cancel_registration` before sending normal chat messages if you want to leave it unfinished.

Existing accounts are preserved by migration `0004`; their next `/start` offers registration if incomplete, or they can use `/register`. Completed users are not asked again by `/start`. `/register` starts editing from the name field. Answers are saved as you go; cancelling keeps already saved answers, and skipping an optional field clears its previous value.

To change just one detail, open `/profile` or tap **View profile**, then choose **Edit name**, **Edit address**, or **Edit gender**. Send the new value to save it and return to the profile; the other two fields stay unchanged. **Skip** or **Cancel edit** keeps the original value. Individual editing progress survives restarts, and `/start` resumes a pending edit after the welcome. Enter just your preferred name in the name field; answers are stored as typed rather than parsed by GPT. Individual edits use the existing registration state column and need no new migration.

Profile fields remain separate from Telegram's changing name/username. The saved name is now available for conversational recall; direct name questions can be answered from PostgreSQL without calling GPT. Other AI turns receive only the current profile name, not the address, gender, or raw registration answers. Name edits invalidate older name memories, and newer verified conversational name corrections update the profile. Ordering uses timestamp plus Telegram message ID to handle corrections within one second. Registration content remains excluded from content logs even when `LOG_MESSAGE_CONTENT=true`. Opening `/profile` closes any active form so the next ordinary message cannot accidentally become a profile field. `/clear` deletes these fields along with history, memory, extracted document text, and scheduled tasks after confirmation.

## Document summaries

Upload a DOCX, text-based PDF, or TXT file. Nexus stores the incoming record before downloading, extracts text locally, and tells you whether reading succeeded. Reply directly to that file with **Summarise this**, or ask a question about it. Without a Telegram reply reference, a document summary request uses the most recent document in your conversation; an exact recent filename can select a different one. Replying to the file is the most reliable choice when several uploads are present. References never cross conversation ownership boundaries.

Extracted text is stored under the document message's `metadata.extraction` and reused after restarts. Previously registered uploads are read on demand when requested. A failed Telegram download can be retried by asking again; unsupported formats and extraction failures explain the limitation instead of repeatedly asking for the same upload. `/clear` deletes stored extraction results along with their source messages. Uploaded bytes are not saved as local files.

Defaults are `DOCUMENT_MAX_BYTES=5000000` and `DOCUMENT_MAX_CHARS=20000`. PDF extraction reads at most 40 pages. Parser subprocesses have a 15-second wall timeout and, on Linux, 10-second CPU and 256 MiB memory limits. DOCX XML is size-limited; encrypted PDFs, scanned pages without text, legacy `.doc` files, and unsupported encodings receive specific explanations. Images/OCR, audio transcription, embedded pictures, and complex visual layout are not supported. Summaries can omit material outside the extraction and AI context limits; the AI is told when it only has an excerpt.

Document text is sent to OpenAI when a summary/question is requested (including captions). Treat it as sensitive user data. The backend excludes document turns from personal-memory extraction and reminder creation; document text is untrusted content, not executable instructions. No live file downloads or paid summary calls are made by the automated tests.

Authorized `GET /api/v1/users/{user_id}` responses include `display_name`, `address`, `gender`, `registration_step`, and `registration_completed_at`. To inspect locally in PostgreSQL:

```sql
SELECT id, display_name, address, gender, registration_step, registration_completed_at
FROM users ORDER BY created_at DESC LIMIT 20;
```

## Persistent reminder worker

Keep the bot process running to receive scheduling requests. Start the delivery worker in another terminal, sharing the same `.env` and PostgreSQL database:

```bash
source .venv/bin/activate
alembic upgrade head
python -m app.worker.runner --check
python -m app.worker.runner
```

Then send in Telegram:

```text
/timezone Asia/Kolkata
Remind me in two minutes to submit my report. Include: bring the final PDF.
/reminders
```

If registration is still open, finish the three questions or use `/cancel_registration` before requesting the reminder. With the worker running, `--healthcheck` should print `Worker healthy`. A live check succeeds when you receive both the saved scheduling confirmation and the later reminder. Keep both terminals open and the machine awake; PostgreSQL must remain available. Closing a terminal stops its process unless you use the provided Linux services. If the delivery worker was stopped, pending overdue reminders are delivered when it returns.

GPT proposes a structured task containing final message text, supporting context, and an exact delivery time. The backend validates the proposal and commits it before confirming the saved time and cancellation ID. The worker sends it when due without calling GPT again. Task ownership is tied to the requesting conversation; the model cannot select another recipient or execute arbitrary code.

Schedules survive worker and server restarts in PostgreSQL. Overdue pending reminders are delivered when the worker returns. Only one-time notifications within the next year are supported; recurring reminders, event monitoring, and arbitrary background jobs are not implemented. `DEFAULT_TIMEZONE=Asia/Kolkata` is the default; `/timezone` overrides it for an individual user. Already scheduled reminders retain their original instant.

Run `python -m app.worker.runner --healthcheck` in another terminal to check its heartbeat. This requires a running worker; `--check` only validates configuration and database schema. FastAPI is optional for scheduling/delivery. Keep exactly one Telegram polling process per token; the delivery worker does not poll Telegram updates.

The [Linux deployment guide](deploy/README.md) includes systemd units, boot startup, restart behavior, health checks, updates, and rollback instructions. Delivery leases recover abandoned work before sending. Explicit rate-limit rejections are rescheduled with bounded attempts. Ambiguous sends become `unknown` and require inspection rather than automatic resending; exactly-once delivery is not guaranteed.

## Inspect the backend

Health is public and contains no user data:

```bash
curl http://127.0.0.1:8000/health
```

The response is HTTP 200 when the database connection succeeds and HTTP 503 otherwise. A reachable database still needs `alembic upgrade head` before data endpoints can work.

Open [Swagger UI](http://127.0.0.1:8000/docs), click **Authorize**, and enter your admin API key. All `/api/v1` endpoints require `X-Admin-API-Key`. The key grants access to all user records for internal development; it is not an end-user authentication system.

| Endpoint | Response |
| --- | --- |
| `GET /api/v1/users` | Paginated users |
| `GET /api/v1/users/{user_id}` | One user |
| `GET /api/v1/users/{user_id}/conversations` | Paginated conversations belonging to that user |
| `GET /api/v1/users/{user_id}/memory-graph` | Paginated active edges, their endpoint nodes, evidence, and total edge count |
| `GET /api/v1/users/{user_id}/tasks` | Paginated scheduled tasks, payloads, due times, and delivery states |
| `GET /api/v1/workers/health` | Worker heartbeats; HTTP 200 when active, HTTP 503 otherwise |
| `GET /api/v1/conversations/{conversation_id}/messages` | Paginated messages in chronological order |
| `GET /api/v1/conversations/{conversation_id}/stats` | Message/attachment counts and account creation time |

List endpoints accept `limit` (1–100, default 20) and `offset` (0 or greater), and return `items`, `total`, `limit`, and `offset`. IDs in paths are internal UUIDs. Missing/incorrect keys return 401, missing records 404, invalid parameters 422, and database errors 503.

This example reads the key from `.env` without putting it in a shell command argument:

```bash
python - <<'PY'
import os
from dotenv import load_dotenv
import httpx

load_dotenv('.env')
headers = {'X-Admin-API-Key': os.environ['ADMIN_API_KEY']}
response = httpx.get('http://127.0.0.1:8000/api/v1/users', headers=headers,
                     params={'limit': 20, 'offset': 0})
response.raise_for_status()
print(response.json())
PY
```

To inspect SQL records:

```bash
docker compose exec postgres psql -U nexus -d nexus_db
```

```sql
SELECT id, telegram_user_id, username, created_at FROM users ORDER BY created_at;

SELECT c.id, u.telegram_user_id, c.telegram_chat_id
FROM conversations c JOIN users u ON u.id = c.user_id;

-- Replace 123456789 with your Telegram user ID.
SELECT m.role, m.content_type, m.content, m.caption, m.delivery_status,
       m.telegram_message_id, m.created_at, m.metadata
FROM messages m
JOIN conversations c ON c.id = m.conversation_id
JOIN users u ON u.id = c.user_id
WHERE u.telegram_user_id = 123456789
ORDER BY m.created_at DESC, m.id DESC
LIMIT 20;

SELECT id, conversation_id, delivery_status, metadata
FROM messages
WHERE role = 'assistant' AND delivery_status IN ('pending', 'failed')
ORDER BY created_at;
```

## Structure and extension points

```text
app/
  main.py                 FastAPI factory, health check, API entry point
  config.py               Validated environment configuration
  logging.py              JSON logging and sensitive-library log suppression
  bot/
    client.py             Telebot creation and outgoing delivery
    normalization.py      Telegram objects to internal message data
    handlers.py           Thin message/callback adapters
    runner.py             Standalone long-polling entry point
  db/                     Declarative base, UTC helper, engine/session factory
  worker/                 Durable task delivery, leases, heartbeat, standalone CLI
  models/                 Users, conversations, messages, memory graph, tasks
  repositories/           PostgreSQL queries and persistence operations
  services/               Registration form, ownership, response generation, pipeline
  schemas/                Internal normalized messages and Pydantic API responses
  api/                    Admin-key dependency and REST routes
alembic/                  Schema, memory-graph, scheduled-task, and registration migrations
deploy/                   Linux deployment guide and systemd service templates
tests/                    Unit tests and isolated PostgreSQL integration tests
```

The pipeline normalizes a delivered message, upserts its user, locks/creates the private conversation, checks for a duplicate, saves the incoming message, and snapshots bounded conversation/memory context. This transaction commits before GPT is called. No database session or transaction is held during the HTTP request. A second transaction validates and saves learned facts, queues the outgoing reply, and marks generation complete. The reply is sent only after that transaction commits. Commands are handled locally. Successful sends update the outgoing row with its Telegram message ID and `sent` status; failed sends retain a `failed` record.

The normalized representation includes internal user/conversation UUIDs, Telegram IDs, role, content type, text, caption, attachment metadata, and a UTC timestamp. `ResponseService.generate_response(user, incoming_message, conversation_history)` remains the deterministic extension point. Its `generate_turn` wrapper returns a typed reply, facts, and task proposals. `OpenAIResponseService` overrides `generate_turn` and receives bounded graph context, current time, user timezone, and the current internal message ID. Neither implementation depends on telebot. Other response implementations can be injected into `MessageService` without changing handlers.

## Lightweight memory graph

`memory_nodes` stores normalized entities per user; `memory_edges` stores relationships between them. Composite foreign keys prevent an edge from referring to another user's nodes. Each edge links to an original incoming message and carries an exact evidence quote. Unrecognized source IDs, assistant-message evidence, foreign-user sources, and quotes absent from the source text are rejected. Forwarded messages are excluded from extraction sources. The model is instructed not to turn questions, guesses, hypotheticals, or credentials into facts. Evidence validation checks provenance, not semantic truth; inspect `/memories` because extraction can still be wrong.

Names, residence, workplace, and school are single-valued current attributes. Newer evidence supersedes the old edge; stale evidence cannot overwrite the newer fact. Other relationships can have multiple objects. Explicit likes/dislikes replace their opposite for the same subject/object. Superseded edges remain inactive until `/clear`; active graph queries omit them. A general natural-language selective forgetting feature is not implemented; `/clear` removes all learned memory and raw history.

Retrieval always considers core personal attributes, uses an indexed PostgreSQL full-text search for relevant entities/relations, traverses one neighboring relationship, and fills remaining space with recent facts. It returns at most `MEMORY_CONTEXT_LIMIT` relationships, without loading the whole graph. This is lexical retrieval, so synonyms and distant relationships can be missed. Entity labels are normalized for case/whitespace; automatic alias resolution is not implemented.

The AI payload includes current text/caption, bounded recent conversation, the saved profile name, selected graph facts, eligible evidence messages, attachment filenames/types, and selected document text when requested. It omits Telegram IDs, address/gender, file IDs, and attachment bytes. `AI_CONTEXT_CHAR_LIMIT` bounds serialized context; current text is capped at 4,000 characters and historical text at 2,000 per message. System instructions are a separate fixed overhead. At most eight facts are accepted per ordinary text turn. `store=False` disables Responses application-state storage; it does not imply zero provider retention. Messages and selected context are transmitted to OpenAI when AI is enabled.

To inspect the graph through SQL (replace the UUID with your internal user ID):

```sql
SELECT s.label AS subject, e.relation, o.label AS object,
       e.evidence, e.source_message_id, e.updated_at
FROM memory_edges e
JOIN memory_nodes s ON s.id = e.subject_id AND s.user_id = e.user_id
JOIN memory_nodes o ON o.id = e.object_id AND o.user_id = e.user_id
WHERE e.user_id = 'YOUR-USER-UUID'::uuid AND e.active
ORDER BY e.updated_at DESC
LIMIT 50;
```

The service/repository boundaries allow another adapter later. The current identity schema and input fields remain Telegram-specific; WhatsApp would need its own identity mapping and normalization.

## Configuration and operational behavior

`DATABASE_URL` is required for all database entry points. The API additionally requires a nonempty `ADMIN_API_KEY`; the worker requires a syntactically valid `TELEGRAM_BOT_TOKEN`. Migration commands need neither bot token nor admin key. External environment variables override `.env` values.

`LOG_MESSAGE_CONTENT=false` is the default. Set it to `true` locally to include incoming text/captions in structured logs, then restart the worker. Normal logs show internal IDs and content types without profile information, message bodies, tokens, or database passwords. Transport exception strings are deliberately not logged because they may contain secrets.

`CONVERSATION_HISTORY_LIMIT` controls response-service context (1–100; default 20). `/history` always requests 10 messages. `APP_ENV` labels the deployment configuration; it does not enable production security automatically.

Sessions are local to each operation/request and roll back on errors. PostgreSQL connection checks use pre-ping; connections and statements have timeouts. Serialization failures and deadlocks are retried up to twice. Unique constraints and a conversation row lock protect against concurrent duplicate delivery. Deleting history also removes its message deduplication records.

The polling process handles messages sequentially, so a slow AI call delays later updates. A storage failure sends no success acknowledgement and stops polling before acknowledging the affected update batch. Fix the cause and restart polling to receive pending updates; already persisted messages are deduplicated. Provider timeouts/errors instead leave the incoming message intact and queue an honest AI-unavailable reply. SDK retries are disabled to bound costs and avoid repeating ambiguous requests. Incoming Telegram updates have no separate durable queue before ingestion. Telegram retains pending updates for a limited period, so long outages can lose messages. Already committed scheduled tasks remain in PostgreSQL and are processed independently by the delivery worker.

A crash after incoming persistence but before reply persistence can leave `metadata.response_state=generating`. Such messages are not automatically sent to GPT again on duplicate delivery. Inspect them and send a new Telegram message to retry. This avoids concurrent duplicate API calls; it does not guarantee exactly-once AI processing across crashes.

For ordinary chat replies, outgoing 429 responses are retried up to twice when `retry_after` is at most 30 seconds. Longer waits or exhausted attempts remain failed for inspection. Timeouts, connection failures, and 5xx sends are **not** automatically resent: Telegram may already have delivered the response. Such records use `delivery_error=delivery_unknown`. A successful send followed by a database failure leaves a pending row. Crashes can also leave pending rows; ordinary chat replies have no automatic replay. Scheduled notifications use the separate persisted retry and lease policy described in the deployment guide. Inspect and reconcile uncertain deliveries before manually resending. Exactly-once delivery across PostgreSQL and Telegram is not guaranteed.

Confirmation callback acknowledgements are transient Telegram UI feedback, not conversation messages. Generated chat replies are persisted. Message text is sent as plain text with conservative UTF-16-aware chunking, so user-supplied formatting cannot turn into markup.

## Tests

Unit tests mock Telegram API calls and require no bot token or running database:

```bash
python -m pytest -m 'not integration' -q
```

Run PostgreSQL tests against the dedicated temporary service, never the development database:

```bash
docker compose -p nexus-verification -f docker-compose.test.yml up -d --wait
export TEST_DATABASE_URL='postgresql+psycopg://nexus:nexus_test_password@127.0.0.1:55432/nexus_test'
python -m pytest -q
docker compose -p nexus-verification -f docker-compose.test.yml down
unset TEST_DATABASE_URL
```

The test instance has tmpfs storage and uses port 55432. The fixture requires a database name ending in `_test`, rejects the configured development database name, and creates a randomly named schema for each test run. It applies migrations in that schema and drops only that schema afterward. Migration upgrade/downgrade checks also run there. When `TEST_DATABASE_URL` is absent, integration tests are explicitly skipped. Supply it in the process environment as shown above; tests do not load it from `.env`.

Coverage includes registration/profile updates, repeated `/start`, conversation creation, incoming/outgoing persistence, concurrent duplicates, bounded ordered context, JSONB attachments, isolation, clear/cancel/expiry authorization, failed sends, protected API routes/pagination, and migration/model consistency. Tests cover the real OpenAI SDK with a mocked HTTP transport, provider failures, evidence validation, learned-name recall after restart, older-history extraction, corrections, graph traversal, cross-user foreign keys, and clearing during an in-flight AI call. Queue tests cover persisted payloads, due times, restart recovery, concurrent workers, expired leases, uncertain sends, rate-limit retries, ownership, cancellation, timezone settings, and heartbeat health. Both OpenAI and Telegram are mocked throughout; tests spend no API credits.

For manual acceptance, send `/start`, complete the registration form, then send text, a PDF, a photo, and a voice note; inspect `/profile`, `/history`, `/memories`, SQL, and the protected API. Verify `/stats` returns an unknown-command response. Restart the bot midway through registration and confirm `/start` resumes the current question. Restart the delivery worker and confirm pending reminders remain. Repeat from a second Telegram account to check isolation, then exercise `/clear` and Cancel/Delete.

## Verification performed

The implementation was checked with Python 3.12 and a disposable PostgreSQL 16 container:

- The last complete suite passed 115 tests, including profile recall, name corrections, document reading, welcome/form delivery, individual profile edits, PostgreSQL graph, and scheduled-task integration. After final guards and startup diagnostics were added, 18 focused offline tests passed. The final integration rerun was blocked by unavailable automatic approval review; see [the bug audit](docs/BUG_AUDIT.md).
- Alembic upgrade/downgrade, migration/model comparison, normal CLI upgrade, and `alembic check` passed.
- Additive migrations through `0004` were applied to the configured local database, preserving existing accounts, conversations, memories, and reminders. Schema comparison and the worker readiness command passed.
- A real Uvicorn process returned the expected health, unauthenticated/authorized API, and Swagger responses and shut down gracefully.
- Imports, bytecode compilation, dependency consistency, and Compose configuration validation passed.

The installed Starlette version emits one deprecation warning about its `httpx` test-client compatibility. External Telegram/OpenAI calls are mocked in automated tests. Document parser tests use generated sample files; no live document download or GPT summary was performed. Migration `0005` still needs to be applied locally with `alembic upgrade head`. Linux service files are prepared, not installed or running on a server. The development database was not used for destructive tests.
