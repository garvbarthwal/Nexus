# Nexus bug audit — 11 December 2026

## Summary

Review the reported registration, name recall, document-summary, and startup failures, then fix their causes while preserving private-user isolation and durable reminder delivery.

The supplied screenshot shows working reminder delivery but broken name recall and misleading document behavior. It also shows an older combined welcome/form response; the latest source already sends those separately. This review covers the exercised pipeline and related persistence paths, not a proof that every possible bug has been eliminated.

## Findings and fixes

| Priority | Finding | Resolution |
| --- | --- | --- |
| Major | The registered name was absent from conversational context. | Direct name questions use the saved profile; GPT receives the current name for other conversations. Address and gender are excluded. |
| Major | Profile edits and memory facts could disagree. | Migration `0005` versions name changes by source timestamp/message ID. Profile edits invalidate older name edges; newer verified chat corrections update the profile. Stale in-flight replies are discarded with an explanatory response. |
| Major | “Summarise this” lost the uploaded-file reference and summarised chat history. | Resolve Telegram reply references within the requesting conversation, or use a named/recent document. Supply filename/type and extracted text to the model. |
| Capability gap, now authorized | DOCX/PDF/TXT extraction did not exist under the original scope. | Added a bounded downloader and subprocess text extraction, persistent extraction results, and GPT summary context. |
| Major | Upload acknowledgements implied content availability and encouraged repeated uploads. | Distinguish received metadata, readable text, unsupported format, encrypted/scanned files, size limits, and download failures. Reuse cached text; failed downloads can retry without re-upload. |
| Major | Viewing `/profile` during registration left the next chat message eligible as a form answer. | Opening the profile closes the active form. Individual edit buttons explicitly reopen the selected field. |
| Minor | Name answers could be entire sentences. | Reject common introductory sentences/multiline names and ask for just the desired name. Existing malformed names can be corrected using Edit name; stored user data is not silently rewritten. |
| Major | Repository memory validation did not independently reject forwarded content. | Reject forwarded, registration, and non-text sources at the repository boundary; document turns cannot create personal facts or reminders. |
| Operational | It was difficult to identify an old running version. | Startup logs and `python -m app.bot.runner --check` include a source fingerprint. A restart is still required to load changed code. |
| Major | New code against schema `0004` exits with an unhelpful `ProgrammingError`. | Added a safe missing-table/column diagnostic directing operators to `alembic upgrade head`. The local migration still needs to be run. |

For example, AI context now includes only `profile: {name: ...}` instead of requiring registration answers to appear in general history. A missing PostgreSQL column (`42703`) now produces `database_schema_outdated` and the migration command, without logging SQL parameters or credentials.

## Plan and implementation status

1. Trace screenshot behavior to the profile, context-building, attachment, and startup code — complete.
2. Fix name recall, correction ordering, form state, and forwarded-source validation — implemented.
3. Add the user-authorized DOCX/text-PDF/TXT summarization path and specific failure responses — implemented.
4. Add regression coverage for persistence, ownership, parsing limits, references, and startup diagnostics — implemented; final integration rerun remains outstanding.
5. Apply the additive local migration, verify readiness, and restart the running bot — requires the local terminal commands below.

## Validation

- The last complete PostgreSQL regression run passed **115 tests**, including migration round trips, profile fixes, document parsing, ownership, restart/cache behavior, and existing reminder tests.
- After the final download guards and startup diagnostic additions, **18 focused offline tests passed**. They cover actual DOCX/PDF/TXT parsing, bounded mock downloads, AI payload limits, and the missing-column diagnostic.
- Imports/bytecode compilation and dependency consistency passed.
- A final additional document-to-action isolation integration test still needs execution. No live Telegram downloads, live OpenAI summaries, or end-to-end Telegram exchanges were performed for these changes.
- The existing Starlette test-client deprecation warning remains; it is unrelated to the startup failure.

Automatic approval review could not complete further database-backed test commands because of a usage limit. This was a review-system failure, not a determination that the commands were unsafe. No further privileged commands were attempted. Migration `0005` has not been applied by this agent to the development database.

## Run locally

Stop the old bot process, retain `.env`, then run:

```bash
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
alembic current
python -m app.bot.runner --check
python -m app.bot.runner
```

The current Alembic revision should be `0005`. The check must succeed before polling. In Telegram, verify registered-name recall, Edit name, and a DOCX upload followed by a direct reply saying “Summarise this”.

To finish the isolated integration verification and remove its disposable container:

```bash
TEST_DATABASE_URL=postgresql+psycopg://nexus:nexus_test_password@127.0.0.1:55432/nexus_test python -m pytest -q
docker compose -p nexus-verification -f docker-compose.test.yml down
```

The test container was left running after approval review became unavailable. Its port/storage are separate from the development database. Never point the test URL at development data.

## Limits and positive findings

Existing user ownership checks, explicit transactions, duplicate protection, and cautious handling of uncertain Telegram delivery were preserved. Downloads, parsing, and AI requests run outside database transactions. Attachment text is treated as untrusted data and parsing does not execute document macros or scripts.

Only DOCX, text PDFs, and TXT are readable. No OCR, audio transcription, legacy DOC extraction, arbitrary background execution, or guarantee of complete layout reconstruction is provided. File/page/text/context limits can produce partial summaries, and model answers still need human checking. Generic document references use recent uploads; reply directly to a file for precise selection.

## Questions and verdict

The document-scope question was answered: text extraction and summaries are authorized. No further product decision is blocking the fixes.

**Verdict:** implementation ready for the final local migration/readiness check and outstanding integration rerun; do not describe live integration as verified yet.
