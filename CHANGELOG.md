# Changelog

## 1.6.0 — 2026-12-30: allow list, more hh.ru and Avito emails

- **Allow list**: an optional `allow-words.txt` in the same folder as the stop words file. A word from it in the vacancy title beats any stop word or company. It matches from the start of a word and is read again on change. Without the file nothing changes. The page behind the stop words button gets a section with the list.
- **`!` before a stop word** makes the ban final: the allow list does not lift it.
- **New email subjects**: «Вакансии по подписке: …» ("vacancies by subscription", hh.ru) and «Подборка вакансий на основе ваших поисков» ("a selection of vacancies based on your searches", Avito).
- **hh.ru cards**: the line «Company, City, м. Station» is split into company, city and metro stations. The button caption no longer gets into the company name.
- **Avito selection email**: its own card layout is parsed. The button in the message leads to `avito.ru/<number>`, because the link in the email contains the recipient's token.
- README: a banner, pictures (Telegram messages, weekly report, terminals, diagram) and one row of badges; no code changes.
- README: the English and Russian parts now say the same, explanations moved out of the code blocks; documentation only.

## 1.5.0 — 2026-12-28: the city is a setting, neutral stop-word example, signed image

- **No default city.** `DEFAULT_CITY` and `PRIORITY_CITY` are empty by default (was a fixed city). Without `DEFAULT_CITY` a card gets only the city found in it (location line, Avito link, hh address, then any known city in the card text); without `PRIORITY_CITY` no city takes precedence and the first vacancy of a title is sent. Set both to keep the old behaviour.
- **City table** (`jobs_feed/geo.py`): large cities and regional centres of Russia. Towns that are not there go into the new `EXTRA_CITIES` setting (`Name=lat,lon[,avito-slug]; ...`), which also adds their Avito link names.
- **`REPORT_TZ`** defaults to `TZ`, then to the system zone (`/etc/localtime`, which Podman `--tz` / Quadlet `Timezone=` set), then UTC (was a fixed zone with a built-in fixed-offset fallback). An invalid `REPORT_TZ` stops the start with a config error, as before.
- **`stop-words.txt`** and the built-in fallback list are now a short example. Mount your own list over `/app/stop-words.txt` or point `STOP_WORDS_FILE` to it.
- Tests use neutral cities and their own stop-word fixtures.
- **Signed image.** The release image gets a signed build provenance attestation (SLSA); README shows how to check it with `gh attestation verify`.

## 1.4.0 — 2026-12-28: optional alert gateway for ops messages

- Ops messages (mail failures, connection, startup) can go through an optional alert gateway: set `TV_URL` and `TV_TOKEN`. The service sends `POST <TV_URL>/v1/send` with a Bearer token and the body `{service: "jobs-feed", text, level, silent, reply_markup}`, where `level` is `warn` for problems and `info` for silent messages.
- Ops messages are not retried, so nothing waits: if the gateway rejects the key (401/403) or does not answer, the message goes straight to the ops bot (`TG_BOT_TOKEN` / `TG_CHAT_ID`) with the note «⚠️ мимо шлюза» ("bypassed the gateway"). On 400/413 the message is dropped.
- Without `TV_*` everything works as before: ops messages go directly to the ops bot.
- The vacancy feed (its own bot and channel) is unchanged.
- `.env.example`: commented-out `TV_URL` / `TV_TOKEN` next to the ops bot settings.
- `tests/test_visor.py`: 7 tests (stubs for the gateway and the Bot API).

## 1.3.1 — 2026-12-27: run methods and documentation (no code changes)

- `compose.yaml` (PostgreSQL + service) and `.env.example`: start with a single `docker compose up -d --build` or `podman compose up -d --build`.
- Without compose: `docker run` and `podman run` commands in the README, plus a single-pod variant for Podman (for when the firewall blocks traffic inside the Podman network).
- Podman Quadlet: `deploy/quadlet/` (network, PostgreSQL, service).
- Without containers: `deploy/systemd/jobs-feed.service` (venv in `/opt/jobs-feed`, `DynamicUser`, the full set of systemd hardening options).
- README in English and Russian, MIT license, `.dockerignore` (Docker does not read `.containerignore`).
- GitHub CI: unit tests, Quadlet and systemd unit checks, an end-to-end compose run (the service answers on `/status`, the schema is created in the database). Dependabot for actions and pip.
- All methods were tested on a test machine: Docker compose, `docker run`, `podman run`, `podman compose`, Quadlet (`-dryrun`), systemd with `DynamicUser`.

## 1.3.1 — 2026-12-24: "💼 link" in hh rejections

- In an hh rejection ("You can view the vacancy via this link") the vacancy link text is just the word "link", and the alert showed "💼 link". Link texts such as "link", "here" are no longer taken as a vacancy title. Found while checking 1.3.0 on real e-mails.

## 1.3.0 — 2026-12-24: Avito messages, hh employer replies, Avito e-mails that are not about vacancies

Findings from the first real e-mails in the mailbox (12-24):
- "Reply to your resume" from an employer (`employer@<city>.hh.ru`, hh.ru DKIM) was `ignored`, so the invitation was never delivered. It is now a notice, with the kind taken from the body (`invite`/`reject`/`chat`).
- "🔎🏬 20 new listings" was a real-estate digest, but the subject matched the vacancy digest pattern: 20 offices and premises were stored as vacancies (a history import was running, so no alerts went out). Avito e-mails are now checked for the category (`avito_listing_kind`): an e-mail about another category is `ignored` ("Avito: listings that are not vacancies").
- Vacancies in Avito e-mails with a non-standard subject (e.g. a single "new vacancy found"): if there is a vacancy sign and at least one card, the e-mail is parsed as a digest (with DKIM verification).
- **Avito messages** (`avito_chat` in `HH_NOTICES`, on by default; an alert for every Avito message): "💬 Avito: new message · N more", the listing, the sender, the text, and an "Open chat" button to `avito.ru/profile/messenger` (e-mail links with login parameters are never posted to the channel). The weekly summary shows "💬 Avito messages: N" under the heading "hh.ru and Avito".
- **`STARTUP_ALERTS`** (main/ops/off, default main): the "🚀 jobs-feed started" alert is now separate from `CONNECTION_ALERTS`. You can turn off "Mail is back online" (`CONNECTION_ALERTS=off`, useful if a fallback IMAP address often drops the connection for a single pass) and keep the startup alert.

## 1.2.1 — 2026-12-24: schema on a fresh database

- The 1.2.0 rollout failed while creating the schema: `schema.sql` was split on ";", and a semicolon inside a comment made a statement start with a fragment of text (`syntax error at or near "фильтр"`). Comment lines are now removed before splitting (`schema_statements()`), the comment was fixed, and a new test checks the real `schema.sql`. The failed pass did not touch the mail: the error happened before IMAP.

## 1.2.0 — 2026-12-24: deleting e-mails, merging by title, three IMAP addresses

- 2026-12-24: the separate "🚫 Stop words this week" alert was removed. The weekly vacancy summary now has a plain link button "🚫 Stop words" (`STOP_WORDS_URL`): a text file with the week's per-word totals and the full alphabetical list, served by jobs-feed itself on a path with a token.

- 2026-12-24: stop words - both lists are sorted alphabetically, a new `[компании]` (companies) section (large telecoms, banks, retail chains and ~40 other big companies; matched only at the start of a word), and the note records the longest match.

- 2026-12-24: no more "10 at a time" digests - each vacancy is a separate alert sent through a queue in the database (`ALERT_PER_PASS`, 40 per pass by default, the rest in later passes). An unreachable Telegram no longer fails the pass: vacancies stay in the queue. `ALERT_DIGEST_OVER` was removed.

Reason: on 12-24 the channel received the same vacancy 20 times (one store-manager vacancy for different metro stations). On the same day Yandex did not answer on `imap.yandex.ru` and `imap.ya.ru`, and the container became unhealthy. The service was stopped until these fixes were released.

- **Merging by title** (`models.title_key`, the `sent_titles` table, the `vacancies.title_key` column). One message per title: case-insensitive, ignoring quotes and the yo/ye letter difference. `PRIORITY_CITY` wins, otherwise the nearest city (`jobs_feed/geo.py`: coordinates, straight-line distance). A repeated title is not sent (`TITLE_REPEAT_DAYS=0`). Exception: the earlier one was not from the priority city and the new one is. Merged vacancies are marked `skipped` with a "duplicate title" or "title already sent" note.
- **Stop words for Avito and hh.ru** (`jobs_feed/filters.py`, `STOP_WORDS`; 51 words by default). A word is searched in the title and the card text, including inside other words ("washer" matches "dishwasher"), with any ending, and Russian stem rules for fleeting vowels and adjective endings. Such vacancies are immediately `skipped` with a "stop word: …" note; the title is not counted as sent. For a plain-text hh invitation only the title, company and address are checked (a "manager will contact you" line in the e-mail body would filter it out). An e-mail where every new vacancy was filtered out does not trigger "📬 New e-mails". Metric `jobfeed_alerts_excluded_total`, a "stop" column in `dry-run`.
- **Stop-word filter process** - a second process in the container (`jobs_feed/filter_service.py`, `python -m jobs_feed filter`). New vacancies are stored as `new` (plus a `card_text` column), the filter moves them to `pending` or `skipped "stop word: …"`, and the main process sends only `pending`. The list is the `stop-words.txt` file (`STOP_WORDS_FILE`), re-read on change; the `STOP_WORDS` env variable was removed. The main process starts and restarts the filter, wakes it with SIGUSR1 and waits up to `FILTER_WAIT`; if the filter is down for more than a minute, the service is unhealthy. Metrics `jobfeed_filter_up`, `jobfeed_filter_restarts_total`.
- **Startup alert** "🚀 jobs-feed started · mail N/3": a login to each IMAP address in turn, plus the filter status.
- **E-mails go to the processed folder again** (instead of immediate deletion): moved with a single `UID MOVE` per folder. The processed folder is read only during the history import. Once a week, on Sunday at 12:00 (2 hours after the summary), e-mails with our `Message-ID`s are deleted (also from Trash), with a "🧹 Processed folder cleanup" alert.
- **Weekly summaries** (`jobs_feed/weekly.py`, Sunday 10:00 in `REPORT_TZ`): first hh (resume views, invitations, rejections, chat; notice details are stored in `email_messages.notice_data`), then vacancies: total, by source, by title with addresses, filtered out by stop words; a vacancy that came in several e-mails is counted once. The schedule lives in `service_state`; the first run does not send last week's summary.
- **hh.ru notices as separate alerts** (`jobs_feed/hh_notices.py`, `HH_NOTICES`): daily and instant resume views, invitations, rejections, chat messages. The e-mail status is `notice`, and the `email_messages.notice_state` column is the alert queue; the text is built from the stored copy of the e-mail at send time. DKIM is verified. There were no samples, so parsing relies on hh.ru links and the subject; without details the alert shows the subject. The real subjects "You have a new message" and "The employer is not ready to invite you to an interview" (previously `ignored`) are now notices. Metric `jobfeed_notices_sent_total`.
- **Card city.** Previously every card got `DEFAULT_CITY`. Now the city is taken from the Avito location line, from the Avito link path, and from the "Address:" line of an hh e-mail; otherwise `DEFAULT_CITY`. `FILTER_CITY` (a hard filter) was replaced by `PRIORITY_CITY` (the old name is still accepted).
- **E-mails are deleted from the mailbox** after a copy is stored in the DB (`parsed`/`no_vacancies`). Deletion uses a single `UID EXPUNGE` per folder: on 12-09 Yandex dropped the session after ~24 MOVEs in a row. `.eml` copies are kept for 7 days (was 15, `RAW_RETENTION_DAYS`). The processed folder is parsed without alerts and cleaned (`IMAP_CLEANUP_FOLDERS`). Only e-mails with our `Message-ID`s are erased from Trash (`IMAP_TRASH_CLEANUP`).
- **IMAP connectivity.**
  - Three addresses (`IMAP_HOSTS`, default `imap.yandex.ru`, `imap.ya.ru`, `imap.yandex.com`). Tried in turn with a 10 s pause, 30 s timeout, every 2 min (`POLL_INTERVAL` 300 → 120).
  - If no address is reachable - 5 retries every 60 s, no alert.
  - A lost address is not alerted. Recovery sends one silent "🟢 Mail is back online" message with the status of every address (`CONNECTION_ALERTS`).
  - A dropped session moves on to the next address.
  - A pass without connectivity counts as successful for `/health`: losing mail does not make the container unhealthy.
- **"📬 New e-mails: N"** posted to the channel before the vacancies, without details (`NEW_MAIL_ALERTS`).
- Metrics: `jobfeed_imap_host_up{host}`, `jobfeed_imap_offline`, `jobfeed_last_mail_timestamp_seconds`, `jobfeed_emails_deleted_total`, `jobfeed_trash_deleted_total`, `jobfeed_alerts_duplicate_total`, `jobfeed_db_titles_sent`.
- `dry-run` shows the status of every address and also goes through the processed folder.

## 1.1.0 — 2026-12-10: Prometheus metrics and Grafana dashboard

- `/metrics` (Prometheus text format) on the same status page (port 8080, private network only):
  - `jobfeed_up`, `jobfeed_build_info{version}`, start time, last pass and last successful pass, pass duration;
  - counters since start: `jobfeed_passes_total`, `jobfeed_pass_failures_total`, `jobfeed_emails_processed_total{status}`, `jobfeed_vacancies_new_total`, `jobfeed_alerts_sent_total`, `jobfeed_alerts_skipped_total`, `jobfeed_emails_moved_total`, `jobfeed_raw_purged_total`;
  - from the database: `jobfeed_db_up`, `jobfeed_db_emails{status}`, `jobfeed_db_vacancies{source}`, `jobfeed_db_alerts{state}`.
- Store `stats()`: e-mails by status, vacancies by source, alerts by state (also shown in `/status`).
- Read-only role `jobfeed_grafana` (for Grafana): if the role exists, it gets `SELECT` on `email_messages`, `vacancies`, `email_vacancies`, `service_state` at every start. It has no rights on `raw_emails` (full e-mails). A failure to grant rights is only logged.
- `/metrics` is meant for Prometheus scraping over a private network and a Grafana dashboard.
- Tests: 58.

## 1.0.0 – 1.0.2 — 2026-12-09 (evening): first deployment

- Main loop (`jobs_feed/runner.py`, `python -m jobs_feed run|once|dry-run|healthcheck`):
  - IMAP: `imap_client.py` - `BODY.PEEK`, MOVE, folder names in modified UTF-7.
  - Storage in PostgreSQL, moving e-mails to the `Обработано` ("Processed") / `Не разобрано` ("Not parsed") folders.
  - Posting to Telegram (`telegram.py`, `formatting.py`): one vacancy - one message with an "Open" button; more than 10 per pass - digests of 10.
  - Failure messages go to a separate ops chat (optional).
  - Status page `/health`, `/status`.
  - Settings from env (`config.py`).
- Vacancy digests are recognised by the subject (`ALERT_SUBJECTS`). Other hh.ru/Avito e-mails get a new `ignored` status and stay untouched in the inbox. Verified on all 66 e-mails in the mailbox: 33 digests and 33 others.
- The history import is recorded in a new `service_state` table (`history_import_done`) only after a complete pass. An interrupted import continues without alerts.
- DKIM verification also trusts the old names of Yandex inbound servers `*.qloud-c.yandex.net` (2021-2023 e-mails).
- Store: `history_import_done()`, `mark_history_import_done()`, `known_emails()`, `stats()`.
- 1.0.1: retry on DNS failures. Some DNS queries from the host got lost, and the musl resolver does not retry on its own and returns `EAI_AGAIN`. The IMAP connection is retried up to 3 times, a Telegram network error once.
- 1.0.2: reconnect on `* BYE problems with connection` from Yandex.
- Deployment:
  - The `localhost/jobs-feed` image is built on the host, with tests during the build.
  - Container: ReadOnly, USER 65534, DropCapability=ALL, 256 MB.
  - Status page only on the private network.
  - A dedicated database and `jobfeed` role with its own password; PostgreSQL is reachable only over the private network.
- Deployment incident.
  - What happened. At 22:24 an accidental container start without the `dry-run` argument (the default is `run`) performed an import with the old logic: 63 e-mails were moved to folders and a digest went to the ops chat. Nothing was posted to the vacancy channel.
  - Rollback. All e-mails were returned to the inbox, both created folders were deleted, and the database tables were dropped. The import was then run again with the new logic.
  - Yandex interrupted the first import pass (`BYE` after about 24 MOVEs in 25 s). The second pass completed the import.
  - Result: 66 e-mails, 203 vacancies (all `skipped history-import`), 33 e-mails in the processed folder, 33 in the inbox.
- Tests: 52.

## 2026-12-09

- Salary: ranges such as "from X to Y ₽", "X – Y ₽", "from X ₽ to Y ₽", "thousand rubles", $/€, "per shift", "take-home" are recognised. Work-schedule digits ("2/2") and times no longer end up in the amount, and the start of a range no longer ends up in the company name. There is no salary filter: all vacancies are sent.
- Sender verification: an e-mail is accepted only if the top `Authentication-Results` from Yandex's inbound MX contains `dkim=pass` for hh.ru/avito.ru. New error `UnverifiedSenderError`; verification can be disabled with `verify_sender=False`.
- Avito: the listing ID is taken from the `itemId` link parameter (or from a direct `…_<id>` link) and used for deduplication. Different vacancies with identical fields are no longer merged.
- Cards without an ID get an "e-mail + card position" key: they are not merged within an e-mail, and reprocessing the same e-mail is idempotent. With several links to the same hh.ru vacancy the first one (the title) is used, not the last.
- Store: `save_email()` returns a `SaveResult` with new and already known vacancies. The `vacancies` table got an alert queue (`alert_state` pending/sent/skipped, `alert_note`, `alert_changed_at`); methods `pending_alerts()` and `mark_alerts()`; `notify=False` for the history import. The schema has not been deployed anywhere yet, so no migration is needed.
- Tests: 32 (added `tests/__init__.py`, run with `python3 -m unittest`); `tests/test_samples.py` checks real e-mails from a local `samples/` folder and is skipped without it. The PostgreSQL code was tested only against a mock connection, not a real database.

## PostgreSQL persistence

- Added a PostgreSQL store for raw e-mails, parse results and the links between them.
- Added idempotent writes keyed by IMAP UID and vacancy key.
- Added an operation that deletes raw e-mails older than 15 days; parsed vacancies and deduplication data are kept.
- The cleanup is not yet wired into the IMAP loop.

## 2026-12-08

- Created the local repository and saved the project plan.
- Added an initial parser for hh.ru and Avito HTML e-mails and a city filter.
- Added eight unit tests; all pass.
- Checked six local samples: 2 hh.ru e-mails and 1 Avito e-mail were recognised; the rest need a format check.
- Checked all 66 hh.ru and Avito e-mails in `INBOX` in read-only mode; found HTML and plain-text variants that need refinement.
- Posted a single test mock-up card (no real vacancy) to the target Telegram channel.
- IMAP processing, storage (PostgreSQL was chosen later), Telegram posting and deployment are not implemented yet.
