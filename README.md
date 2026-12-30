<p align="center"><img src="docs/banner.png" alt="jobs-feed" width="100%"></p>

<p align="center">
  <a href="https://github.com/play4cake/jobs-feed/releases"><img src="https://img.shields.io/github/v/release/play4cake/jobs-feed?style=flat-square&amp;color=7cc4ff&amp;labelColor=231b4a" alt="Release"></a>
  <a href="https://github.com/play4cake/jobs-feed/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/play4cake/jobs-feed/ci.yml?branch=main&amp;label=CI&amp;style=flat-square&amp;labelColor=231b4a" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/play4cake/jobs-feed?style=flat-square&amp;color=a99be0&amp;labelColor=231b4a" alt="License: MIT"></a>
  <img src="docs/badges/hh-avito.svg" alt="hh.ru and Avito emails">
  <img src="docs/badges/telegram.svg" alt="Telegram">
  <img src="docs/badges/postgresql.svg" alt="PostgreSQL">
  <img src="docs/badges/prometheus.svg" alt="Prometheus metrics">
  <a href="https://github.com/play4cake/jobs-feed/pkgs/container/jobs-feed"><img src="docs/badges/container-image.svg" alt="Container image: Docker, Podman"></a>
</p>

<p align="center"><a href="#english">🇬🇧 English</a> · <a href="#russian">🇷🇺 Русский</a></p>

<a id="contents"></a>

## 📖 Contents · Содержание

| 🇬🇧 English | 🇷🇺 Русский |
| --- | --- |
| [💼 jobs-feed](#english) | [💼 jobs-feed](#russian) |
| [📦 What you need](#en-need) | [📦 Что нужно](#ru-need) |
| [⚙️ 1. Settings](#en-settings-file) | [⚙️ 1. Настройки](#ru-settings-file) |
| [🐳 2a. Docker compose](#en-compose) | [🐳 2а. Docker compose](#ru-compose) |
| [🐳 2b. docker run](#en-docker-run) | [🐳 2б. docker run](#ru-docker-run) |
| [🦭 2c. podman run](#en-podman-run) | [🦭 2в. podman run](#ru-podman-run) |
| [🦭 2d. podman compose](#en-podman-compose) | [🦭 2г. podman compose](#ru-podman-compose) |
| [🦭 2e. Podman Quadlet](#en-quadlet) | [🦭 2д. Podman Quadlet](#ru-quadlet) |
| [🧩 2f. Without containers (systemd)](#en-systemd) | [🧩 2е. Без контейнеров (systemd)](#ru-systemd) |
| [🐘 Your own PostgreSQL](#en-own-db) | [🐘 Свой PostgreSQL](#ru-own-db) |
| [🔍 Status and metrics](#en-status) | [🔍 Статус и метрики](#ru-status) |
| [🛠️ Commands](#en-commands) | [🛠️ Команды](#ru-commands) |
| [🧾 All settings](#en-all-settings) | [🧾 Все настройки](#ru-all-settings) |
| [⚙️ How it works](#en-how) | [⚙️ Как работает](#ru-how) |
| [🔒 Safety](#en-safety) | [🔒 Безопасность](#ru-safety) |
| [🧪 Tests](#en-tests) | [🧪 Тесты](#ru-tests) |
| [📄 License](#en-license) | [📄 Лицензия](#ru-license) |

<a id="english"></a>

# 💼 jobs-feed

Reads the vacancy emails of **hh.ru** and **Avito** from a Yandex mailbox and sends every new vacancy to a Telegram channel: title, company, salary, place and an "Open" button.

Both job sites are Russian, so the messages are in Russian. It is built for one person looking for a job in one city (`PRIORITY_CITY`, `DEFAULT_CITY`).

- one message per title: the same vacancy in several emails or cities comes once, from your city or the nearest one;
- **stop words**: professions and big companies you don't want (`stop-words.txt`, read again on change);
- hh.ru notices as their own messages: who viewed your CV, invitations, refusals, employer chat; Avito messages;
- a weekly report on Sunday, then the processed emails are deleted from the mailbox (a copy stays in PostgreSQL for 7 days);
- the sender is checked by DKIM, so a fake "invitation" is not sent to you;
- three IMAP addresses of Yandex are tried one by one, Telegram outages are waited out with a queue in the database;
- `/status`, `/health` and Prometheus `/metrics`.

<p align="center"><img src="docs/messages-vacancies.png" alt="A Telegram channel: a message about 2 new emails, then three vacancies with company, salary, place and an Open button" width="60%"><br><sub>New vacancies, each with an “Open” button (messages are in Russian; example data)</sub></p>

<p align="center"><img src="docs/messages-notices.png" alt="Telegram messages: who viewed the CV, an invitation, a refusal, a message from an employer and an Avito message, each with a button" width="65%"><br><sub>hh.ru notices and an Avito message; 🔕 marks the silent ones (example data)</sub></p>

<p align="center"><img src="docs/weekly-report.png" alt="Weekly messages: hh.ru and Avito summary, vacancies of the week by title with the stop words button, cleanup of the processed folder" width="70%"><br><sub>Sunday: two reports, and two hours later the cleanup of the processed emails (example data)</sub></p>

<a id="en-need"></a>
## 📦 What you need

- a Yandex mailbox with IMAP on and an **app password** (Yandex ID → Security → App passwords → Mail);
- saved searches on hh.ru and Avito that send emails to that mailbox;
- a Telegram bot from [@BotFather](https://t.me/BotFather), an admin of your channel (or a chat with it);
- PostgreSQL: the compose file, the `run` steps and Quadlet bring their own; or use yours;
- one of: Docker with the compose plugin, Podman 4.4+, or Python 3.11+ with systemd.

<a id="en-settings-file"></a>
## ⚙️ 1. Settings

```sh
git clone https://github.com/play4cake/jobs-feed && cd jobs-feed
cp .env.example .env && chmod 600 .env && nano .env
```

Fill in the first block (mailbox, bot, chat) and set one password for the database in both `POSTGRES_PASSWORD` and `DATABASE_URL`. Set your city in `PRIORITY_CITY` and `DEFAULT_CITY` (there is no default city). Everything else has a default, see [All settings](#en-all-settings).

`stop-words.txt` is a short example. Put your own list there before the build, or mount your file over `/app/stop-words.txt` (read-only is enough) when you use the ready image. For an allow list, mount `allow-words.txt` next to it, for example over `/app/allow-words.txt`.

Before the first real start, look at the mailbox without changing anything (no database writes, no moves, no Telegram). Each way below shows how. **Always give the `dry-run` command**: without a command the image starts the real loop (`run`).

**Ready image.** Each release is also published to the GitHub Container Registry: `ghcr.io/play4cake/jobs-feed:<version>` (and `:latest`). No login is needed. To skip the build, pull it (`docker pull ghcr.io/play4cake/jobs-feed:1.5.0` or `podman pull …`) and use that name instead of the locally built `jobs-feed` image in the commands below.

**Signed image.** Since 1.5.0 every published image has a signed build provenance attestation (SLSA). It proves that the release workflow of this repository built the image from the tagged commit. Check it with GitHub CLI:

```sh
gh attestation verify oci://ghcr.io/play4cake/jobs-feed:1.6.0 --repo play4cake/jobs-feed
```

The command compares the image digest with the attestation.

<a id="en-compose"></a>
## 🐳 2a. Docker compose

```sh
docker compose run --rm jobs-feed dry-run
```

This looks at the mailbox and changes nothing. Then start PostgreSQL and the service:

```sh
docker compose up -d --build
curl -s http://127.0.0.1:8080/health
docker compose logs -f jobs-feed
```

<p align="center"><img src="docs/terminal-start.svg" alt="Animated terminal: dry-run lists four emails, docker compose up, the log of the first pass, health" width="95%"><br><sub>dry-run, start, the first pass, health (output is in Russian; example data). A still frame: <a href="docs/terminal-start.png">terminal-start.png</a></sub></p>

The service gets no rights at all: a read-only root file system, no capabilities, 256 MB of memory. Everything it keeps is in PostgreSQL. `/status`, `/health` and `/metrics` are published only on `127.0.0.1:8080`.

Your own stop words without a rebuild: uncomment the `volumes:` line of `jobs-feed` in `compose.yaml`.

<a id="en-docker-run"></a>
## 🐳 2b. docker run

The same without compose:

```sh
docker build -t jobs-feed -f Containerfile .
docker network create jobs-feed
docker run -d --name jobs-feed-postgres --network jobs-feed --network-alias postgres \
  --env-file .env -v jobs-feed-pgdata:/var/lib/postgresql --shm-size 128m --restart unless-stopped \
  --health-cmd 'pg_isready -h 127.0.0.1' --health-interval 10s docker.io/library/postgres:18-alpine
docker run --rm --network jobs-feed --env-file .env jobs-feed dry-run
docker run -d --name jobs-feed --network jobs-feed --env-file .env -p 127.0.0.1:8080:8080 \
  --read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m --pids-limit 64 \
  --health-cmd 'python -m jobs_feed healthcheck' --health-interval 30s --health-start-period 60s \
  --restart unless-stopped jobs-feed
```

The database container reads only `POSTGRES_*` from `.env`, but it gets the whole file. If you don't want the mail password and the bot token there, pass `-e POSTGRES_DB=… -e POSTGRES_USER=… -e POSTGRES_PASSWORD=…` instead of `--env-file .env` for it.

<a id="en-podman-run"></a>
## 🦭 2c. podman run

The same commands work with `podman` in place of `docker`; the image is `localhost/jobs-feed`:

```sh
podman build -t localhost/jobs-feed .
podman network create jobs-feed
podman run -d --name jobs-feed-postgres --network jobs-feed --network-alias postgres \
  --env-file .env -v jobs-feed-pgdata:/var/lib/postgresql --shm-size 128m \
  --health-cmd 'pg_isready -h 127.0.0.1' docker.io/library/postgres:18-alpine
podman run --rm --network jobs-feed --env-file .env localhost/jobs-feed dry-run
podman run -d --name jobs-feed --network jobs-feed --env-file .env -p 127.0.0.1:8080:8080 \
  --read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m --pids-limit 64 \
  --health-cmd 'python -m jobs_feed healthcheck' localhost/jobs-feed
```

Containers started by `podman run` don't come back after a reboot: for that use Quadlet (2e).

If `jobs-feed` can't find `postgres` (`failed to resolve host 'postgres'` or a timeout), a firewall drops traffic inside the Podman network: often ufw with Docker on the same host. Put both containers in one pod instead, then the database is on `127.0.0.1`:

```sh
podman pod create --name jobs-feed-pod -p 127.0.0.1:8080:8080
podman run -d --name jobs-feed-postgres --pod jobs-feed-pod --env-file .env \
  -v jobs-feed-pgdata:/var/lib/postgresql --shm-size 128m docker.io/library/postgres:18-alpine
```

Change the address of the database in `.env`:

```ini
DATABASE_URL=postgresql://jobsfeed:<password>@127.0.0.1:5432/jobsfeed
```

Then start the service:

```sh
podman run -d --name jobs-feed --pod jobs-feed-pod --env-file .env --read-only --cap-drop ALL localhost/jobs-feed
```

<a id="en-podman-compose"></a>
## 🦭 2d. podman compose

The same `compose.yaml`, through `podman compose` (it runs `docker-compose` or `podman-compose`, whichever is installed):

```sh
podman compose run --rm jobs-feed dry-run
podman compose up -d --build
```

With `docker-compose` as the provider, turn on the Podman socket first: `systemctl enable --now podman.socket` (or `systemctl --user …` for rootless).

<a id="en-quadlet"></a>
## 🦭 2e. Podman Quadlet

systemd units for rootful Podman, in `deploy/quadlet/`: the network, PostgreSQL and the service.

```sh
podman build -t localhost/jobs-feed .
install -m 600 .env.example /etc/jobs-feed.env && nano /etc/jobs-feed.env
install -m 644 deploy/quadlet/jobs-feed.network deploy/quadlet/jobs-feed-postgres.container \
  deploy/quadlet/jobs-feed.container /etc/containers/systemd/
systemctl daemon-reload
systemctl start jobs-feed-postgres
podman run --rm --network jobs-feed --env-file /etc/jobs-feed.env localhost/jobs-feed dry-run
systemctl start jobs-feed
journalctl -u jobs-feed -f
```

With your own PostgreSQL, skip `jobs-feed-postgres.container` and remove its two lines in `jobs-feed.container`.

<a id="en-systemd"></a>
## 🧩 2f. Without containers (systemd)

A Python venv and one unit, `deploy/systemd/jobs-feed.service`. PostgreSQL is yours (see below).

```sh
sudo install -d /opt/jobs-feed && sudo cp -r jobs_feed stop-words.txt requirements.txt /opt/jobs-feed/
sudo python3 -m venv /opt/jobs-feed/venv
sudo /opt/jobs-feed/venv/bin/pip install -r /opt/jobs-feed/requirements.txt
sudo install -m 600 .env.example /etc/jobs-feed.env && sudo nano /etc/jobs-feed.env
```

In `/etc/jobs-feed.env` point `DATABASE_URL` to your PostgreSQL. Then install the unit, look at the mailbox and start the service:

```sh
sudo install -m 644 deploy/systemd/jobs-feed.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemd-run --pipe --wait --collect -p DynamicUser=yes -p EnvironmentFile=/etc/jobs-feed.env \
  -p WorkingDirectory=/opt/jobs-feed /opt/jobs-feed/venv/bin/python -m jobs_feed dry-run
sudo systemctl enable --now jobs-feed
journalctl -u jobs-feed -f
```

The unit runs under a user systemd makes for it (`DynamicUser=yes`), with no capabilities and a read-only system. The status page is on `127.0.0.1:8080`.

<a id="en-own-db"></a>
## 🐘 Your own PostgreSQL

A database and a role only for jobs-feed; the tables are made on the first pass.

```sql
CREATE ROLE jobsfeed LOGIN PASSWORD 'change-me';
CREATE DATABASE jobsfeed OWNER jobsfeed;
```

Then `DATABASE_URL=postgresql://jobsfeed:change-me@<host>:5432/jobsfeed`. With compose, start only the service: `docker compose up -d --no-deps jobs-feed`. For Grafana, make a separate read-only role.

<a id="en-status"></a>
## 🔍 Status and metrics

- `curl 127.0.0.1:8080/status`: JSON with counters, the state of every IMAP address and of the filter;
- `/health`: 200 or 503. Healthy while the last successful pass (database + Telegram) is at most 15 minutes old (`HEALTH_MAX_AGE`). A pass without IMAP still counts: a mail outage does not make the service unhealthy;
- `/metrics`: Prometheus, all named `jobfeed_*`.

<p align="center"><img src="docs/terminal-status.png" alt="Terminal: healthcheck, a part of the /status JSON and the jobfeed_* metrics: version, IMAP addresses, alerts, emails and vacancies in the database" width="85%"><br><sub>healthcheck, a part of <code>/status</code> and of <code>/metrics</code> (example data)</sub></p>

Keep this port on a private network. If you use `STOP_WORDS_URL`, open only that one path on your reverse proxy.

<a id="en-commands"></a>
## 🛠️ Commands

| Command | What it does |
|---|---|
| `run` | the loop, the status page and the stop-word filter (the default) |
| `dry-run` | look at the mailbox: no database, no moves, no Telegram |
| `once` | one pass, without the filter |
| `filter` | the stop-word filter alone (`run` starts it by itself) |
| `healthcheck` | exit 0 if the running service is healthy |

In a container: `docker exec jobs-feed python -m jobs_feed <command>`; without containers: `/opt/jobs-feed/venv/bin/python -m jobs_feed <command>`.

<a id="en-all-settings"></a>
## 🧾 All settings

All of them are in [.env.example](.env.example) with comments; the code is `jobs_feed/config.py`.

| Group | Settings |
|---|---|
| Required | `IMAP_USER`, `IMAP_PASSWORD`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DATABASE_URL` |
| Service chat | `TG_BOT_TOKEN`, `TG_CHAT_ID`, `HOST_LABEL`: failures go there (otherwise only to the log) |
| Alert gateway (optional) | `TV_URL`, `TV_TOKEN`: ops messages go to `POST <TV_URL>/v1/send` with a Bearer token; if the gateway rejects the key or does not answer, the message goes straight to the ops bot above. Without them the ops bot sends everything |
| Cities | `PRIORITY_CITY`, `DEFAULT_CITY` (both empty by default), `EXTRA_CITIES` (towns missing from `jobs_feed/geo.py`), `TITLE_REPEAT_DAYS` (0 = never again) |
| Filter | `STOP_WORDS_FILE` (empty = off), `STOP_WORDS_URL`, `FILTER_INTERVAL`, `FILTER_WAIT` |
| Messages | `HH_NOTICES`, `CONNECTION_ALERTS`, `STARTUP_ALERTS` (main / ops / off), `NEW_MAIL_ALERTS` |
| Week | `WEEKLY_REPORT` (sun 10:00 / off), `REPORT_TZ` (empty = `TZ`, then `/etc/localtime`, then UTC), `PROCESSED_PURGE_DELAY_MIN`, `IMAP_TRASH_CLEANUP` |
| IMAP | `IMAP_HOSTS`, `IMAP_PORT`, `IMAP_TIMEOUT`, `IMAP_HOST_GAP`, `IMAP_RETRY_ATTEMPTS`, `IMAP_RETRY_DELAY`, folders, `IMAP_SENDERS`, `ALERT_SUBJECTS` |
| Queue | `POLL_INTERVAL`, `ALERT_PER_PASS`, `ALERT_SEND_GAP_MS`, `RAW_RETENTION_DAYS` |
| Service | `STATUS_ADDR`, `HEALTH_MAX_AGE`, `TELEGRAM_API_URL` |

<a id="en-how"></a>
## ⚙️ How it works

<p align="center"><img src="docs/how-it-works.png" alt="How it works: Yandex mailbox with three IMAP addresses, DKIM check and parsing, stop-word filter process, one message per title, sending queue, weekly reports, PostgreSQL, Telegram channel, service chat and the status page" width="100%"></p>

The container (or the unit) has two processes: the main one (mail, alerts, schedule, status page) and the **stop-word filter** (`python -m jobs_feed filter`). The main process starts the filter and restarts it 10 s after a crash. If the filter is down for more than a minute, the service becomes unhealthy.

**At the start** the main process logs in to every IMAP address in turn with a pause of 10 s and sends a silent message «🚀 jobs-feed запущен · почта 3/3» ("jobs-feed started, mail 3/3") with the state of every address and of the filter.

Every 2 minutes (`POLL_INTERVAL`) it makes one pass:

1. Copies of emails (`.eml`) older than 7 days (`RAW_RETENTION_DAYS`) are deleted from the database. Vacancies, email metadata and the keys for finding duplicates stay.
2. **IMAP connection.** Three addresses of one mailbox (`IMAP_HOSTS`: `imap.yandex.ru`, `imap.ya.ru`, `imap.yandex.com`) are checked in turn with a pause of 10 s (`IMAP_HOST_GAP`) and a timeout of 30 s (`IMAP_TIMEOUT`). If none answers, it retries every 60 s up to 5 times (`IMAP_RETRY_DELAY`, `IMAP_RETRY_ATTEMPTS`). When an address is back, a silent «🟢 Почта снова на связи · не было N мин» ("mail is back after N min") goes to the chat set by `CONNECTION_ALERTS`.
3. **Mail** is read through the first address that answers. If the connection breaks in the middle, the pass goes on through the next one; an email that is already in the database is not processed twice.
   - **Vacancy emails** («подходящие вакансии», "matching vacancies", from hh.ru; «вакансии по подписке», "vacancies by subscription", also from hh.ru; «новые объявления», "new listings", and «подборка вакансий», "a selection of vacancies", from Avito; `ALERT_SUBJECTS`): the top `Authentication-Results` header of the Yandex server must have `dkim=pass`. The email is parsed, a copy goes to the database, the email is moved to the «Обработано» ("Processed") folder.
   - If no vacancies are found (the template has changed), the email goes to «Не разобрано» ("Not parsed") and a message goes to the service chat. If DKIM fails, the email stays in the inbox and a message goes to the service chat.
   - **Avito emails that are not about vacancies**: real estate also has the subject «N новых объявлений» ("N new listings"). Signs of vacancies are «ваканси» in the subject, the saved search caption «→ Вакансии» and `vakansii` in a link. An email from another category gets the status `ignored`.
   - **hh.ru notices and Avito messages** (`HH_NOTICES`): CV views, an invitation, a refusal, a chat, the Avito email «Вам пришло новое сообщение» ("you have a new message"). DKIM is checked, a copy goes to the database, the status is `notice`.
   - Any other hh.ru or Avito email (ads, «Новый вход», "new login") gets the status `ignored` and stays in the inbox.
   - New vacancies are saved as `new`. The main process wakes the filter and waits for it up to 30 s (`FILTER_WAIT`).
4. A message «📬 Новые письма: N · Авито N · hh.ru N» ("new emails") is sent without details (`NEW_MAIL_ALERTS`).
5. **hh notices**: 👀 views (a daily summary and single ones, silent), 🎉 an invitation (with sound), ✖️ a refusal (silent), 💬 a message from an employer (with sound). Their buttons lead only to `hh.ru`, and the parameters of the link are removed: auto-login tokens can be there.
6. **Vacancies** are sent one per message, right after the email is parsed. The queue is the `pending` vacancies in the database: at most `ALERT_PER_PASS` (40) per pass with a pause of `ALERT_SEND_GAP_MS` (3 s).
   - **One message per title** (case, quotes and the letters «ё/е» make no difference). The vacancy from `PRIORITY_CITY` is sent, otherwise the one from the nearest city (coordinates are in `jobs_feed/geo.py`). A title that was already sent does not come again (`TITLE_REPEAT_DAYS`). The exception is a vacancy from your city when the earlier one was from another city.
   - **Stop words** (`STOP_WORDS_FILE`, `/app/stop-words.txt` in the image) have two sections, professions and `[компании]` (companies). A profession is also found inside words and with any ending («Мойщик», "washer", catches «Посудомойщик», "dishwasher"), a company only at the start of a word. A rejected vacancy is saved as `skipped` with the note «стоп-слово: …» ("stop word").
   - **Allow list** (`allow-words.txt`, optional, in the same folder as `STOP_WORDS_FILE`): one word or phrase per line. A vacancy with such a word in its **title** is sent even if a stop word or a company matched. Only the start of a word counts: «Чат» ("chat") matches «Чат-поддержка» but not «Печатник». A `!` before a stop word (`!Example Ltd`) makes the ban final: the allow list does not lift it. Both files are read again on change.
7. **Week** (`WEEKLY_REPORT`, by default Sunday 10:00 in `REPORT_TZ`): an hh report (views, invitations, refusals), then a report on the vacancies of the week with the button «🚫 Стоп-слова» ("Stop words", if `STOP_WORDS_URL` is set). 2 hours later (`PROCESSED_PURGE_DELAY_MIN`) our emails are deleted from «Обработано» and from the trash folder.

Duplicates of one ad are found by its ID on the site: `/vacancy/<id>` on hh.ru, the `itemId` parameter on Avito. There is no salary filter.

**History import.** While the database has no `history_import_done` mark, emails are saved without alerts, their titles count as already sent, and one summary goes to the service chat. The mark is set only after a complete pass.

<a id="en-safety"></a>
## 🔒 Safety

- The settings file holds the mail password and the bot token: `chmod 600`, never in git (`.gitignore` has it).
- Only emails from hh.ru and Avito with `dkim=pass` from the Yandex server are taken as alerts and notices. Buttons go only to `hh.ru` / `avito.ru`. The hh.ru links are stripped of their parameters (auto-login tokens can be there); the Avito vacancy link keeps its parameters, because Avito does not open the ad without them.
- The container is read-only, without capabilities, as user 65534; the unit without containers runs as a dynamic user with a read-only system.
- The status port gives counters and vacancy titles, no secrets, but keep it private anyway.

<a id="en-tests"></a>
## 🧪 Tests

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest
```

They also run during the image build: if they fail, there is no image. `tests/test_samples.py` checks real emails from a local `samples/` folder and is skipped without it. The history of changes is in [CHANGELOG.md](CHANGELOG.md).

<a id="en-license"></a>
## 📄 License

[MIT](LICENSE).

<p align="right"><a href="#contents">⬆️ Contents</a></p>

<a id="russian"></a>

# 💼 jobs-feed

Разбирает письма-рассылки вакансий **hh.ru** и **Авито** из почтового ящика Яндекса и присылает каждую новую вакансию в Telegram-канал: название, компания, зарплата, место и кнопка «Открыть».

Оба сайта российские, поэтому сообщения на русском. Сервис сделан для одного человека, который ищет работу в одном городе (`PRIORITY_CITY`, `DEFAULT_CITY`).

- одно сообщение на название: одна и та же вакансия из разных писем и городов приходит один раз, из вашего города или ближайшего;
- **стоп-слова**: профессии и крупные компании, которые не нужны (`stop-words.txt`, перечитывается при изменении);
- уведомления hh.ru отдельными сообщениями: кто смотрел резюме, приглашения, отказы, чат с работодателем; сообщения Авито;
- недельная сводка в воскресенье, после неё обработанные письма удаляются из ящика (копия в PostgreSQL 7 дней);
- отправитель проверяется по DKIM: поддельное «приглашение» не придёт;
- три адреса IMAP Яндекса по очереди; если Telegram недоступен, вакансии ждут в очереди в базе;
- `/status`, `/health` и `/metrics` для Prometheus.

<p align="center"><img src="docs/messages-vacancies.png" alt="Канал Telegram: сообщение о двух новых письмах, затем три вакансии с компанией, зарплатой, местом и кнопкой «Открыть»" width="60%"><br><sub>Новые вакансии, у каждой кнопка «Открыть» (данные вымышленные)</sub></p>

<p align="center"><img src="docs/messages-notices.png" alt="Сообщения Telegram: кто смотрел резюме, приглашение, отказ, сообщение работодателя и сообщение Авито, у каждого своя кнопка" width="65%"><br><sub>Уведомления hh.ru и сообщение Авито; 🔕 значит «без звука» (данные вымышленные)</sub></p>

<p align="center"><img src="docs/weekly-report.png" alt="Недельные сообщения: сводка hh.ru и Авито, вакансии за неделю по названиям с кнопкой «Стоп-слова», чистка папки «Обработано»" width="70%"><br><sub>Воскресенье: две сводки, а через два часа чистка обработанных писем (данные вымышленные)</sub></p>

<a id="ru-need"></a>
## 📦 Что нужно

- ящик Яндекса с включённым IMAP и **паролем приложения** (Яндекс ID → Безопасность → Пароли приложений → Почта);
- сохранённые поиски на hh.ru и Авито, которые присылают письма в этот ящик;
- бот Telegram от [@BotFather](https://t.me/BotFather), администратор вашего канала (или чат с ним);
- PostgreSQL: compose-файл, команды `run` и Quadlet поднимают свой, можно и свой;
- одно из: Docker с плагином compose, Podman 4.4+ или Python 3.11+ с systemd.

<a id="ru-settings-file"></a>
## ⚙️ 1. Настройки

```sh
git clone https://github.com/play4cake/jobs-feed && cd jobs-feed
cp .env.example .env && chmod 600 .env && nano .env
```

Заполните первый блок (ящик, бот, чат) и задайте один пароль базы в `POSTGRES_PASSWORD` и в `DATABASE_URL`. Укажите свой город в `PRIORITY_CITY` и `DEFAULT_CITY` (города по умолчанию нет). У остального есть значения по умолчанию, см. [Все настройки](#ru-all-settings).

В `stop-words.txt` лежит короткий пример. Впишите туда свой список перед сборкой или, с готовым образом, смонтируйте свой файл поверх `/app/stop-words.txt` (достаточно только для чтения). Белый список `allow-words.txt` монтируется рядом, например в `/app/allow-words.txt`.

Перед первым настоящим запуском посмотрите ящик без изменений (без записи в базу, переносов и Telegram), в каждом способе ниже показано как. **Команду `dry-run` указывайте обязательно**: без команды образ запускает рабочий цикл (`run`).

**Готовый образ.** Каждый релиз публикуется и в GitHub Container Registry: `ghcr.io/play4cake/jobs-feed:<версия>` (и `:latest`). Входить в реестр не нужно. Чтобы не собирать образ, скачайте его (`docker pull ghcr.io/play4cake/jobs-feed:1.5.0` или `podman pull …`) и в командах ниже подставляйте это имя вместо собранного локально `jobs-feed`.

**Подпись образа.** С версии 1.5.0 у каждого опубликованного образа есть подписанная аттестация сборки (SLSA). Она подтверждает, что образ собран процессом релиза этого репозитория из коммита с тегом. Проверка через GitHub CLI:

```sh
gh attestation verify oci://ghcr.io/play4cake/jobs-feed:1.6.0 --repo play4cake/jobs-feed
```

Команда сверяет дайджест образа с аттестацией.

<a id="ru-compose"></a>
## 🐳 2а. Docker compose

```sh
docker compose run --rm jobs-feed dry-run
```

Команда смотрит ящик и ничего не меняет. Потом запустите PostgreSQL и сервис:

```sh
docker compose up -d --build
curl -s http://127.0.0.1:8080/health
docker compose logs -f jobs-feed
```

<p align="center"><img src="docs/terminal-start.svg" alt="Анимированный терминал: dry-run показывает четыре письма, docker compose up, журнал первого прохода, health" width="95%"><br><sub>dry-run, запуск, первый проход, health (данные вымышленные). Статичный кадр: <a href="docs/terminal-start.png">terminal-start.png</a></sub></p>

У сервиса нет никаких прав: корневая файловая система только для чтения, без capabilities, 256 МБ памяти. Всё, что он хранит, лежит в PostgreSQL. `/status`, `/health` и `/metrics` опубликованы только на `127.0.0.1:8080`.

Свои стоп-слова без пересборки: раскомментируйте строку `volumes:` у `jobs-feed` в `compose.yaml`.

<a id="ru-docker-run"></a>
## 🐳 2б. docker run

То же без compose:

```sh
docker build -t jobs-feed -f Containerfile .
docker network create jobs-feed
docker run -d --name jobs-feed-postgres --network jobs-feed --network-alias postgres \
  --env-file .env -v jobs-feed-pgdata:/var/lib/postgresql --shm-size 128m --restart unless-stopped \
  --health-cmd 'pg_isready -h 127.0.0.1' --health-interval 10s docker.io/library/postgres:18-alpine
docker run --rm --network jobs-feed --env-file .env jobs-feed dry-run
docker run -d --name jobs-feed --network jobs-feed --env-file .env -p 127.0.0.1:8080:8080 \
  --read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m --pids-limit 64 \
  --health-cmd 'python -m jobs_feed healthcheck' --health-interval 30s --health-start-period 60s \
  --restart unless-stopped jobs-feed
```

Контейнер базы читает из `.env` только `POSTGRES_*`, но получает весь файл. Если не хотите отдавать ему пароль почты и токен бота, передайте ему `-e POSTGRES_DB=… -e POSTGRES_USER=… -e POSTGRES_PASSWORD=…` вместо `--env-file .env`.

<a id="ru-podman-run"></a>
## 🦭 2в. podman run

Те же команды работают с `podman` вместо `docker`, образ называется `localhost/jobs-feed`:

```sh
podman build -t localhost/jobs-feed .
podman network create jobs-feed
podman run -d --name jobs-feed-postgres --network jobs-feed --network-alias postgres \
  --env-file .env -v jobs-feed-pgdata:/var/lib/postgresql --shm-size 128m \
  --health-cmd 'pg_isready -h 127.0.0.1' docker.io/library/postgres:18-alpine
podman run --rm --network jobs-feed --env-file .env localhost/jobs-feed dry-run
podman run -d --name jobs-feed --network jobs-feed --env-file .env -p 127.0.0.1:8080:8080 \
  --read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m --pids-limit 64 \
  --health-cmd 'python -m jobs_feed healthcheck' localhost/jobs-feed
```

Контейнеры из `podman run` после перезагрузки сами не поднимутся: для этого есть Quadlet (2д).

Если `jobs-feed` не находит `postgres` (`failed to resolve host 'postgres'` или таймаут), трафик внутри сети Podman режет файрвол: часто это ufw рядом с Docker на том же хосте. Тогда положите оба контейнера в один pod, база будет на `127.0.0.1`:

```sh
podman pod create --name jobs-feed-pod -p 127.0.0.1:8080:8080
podman run -d --name jobs-feed-postgres --pod jobs-feed-pod --env-file .env \
  -v jobs-feed-pgdata:/var/lib/postgresql --shm-size 128m docker.io/library/postgres:18-alpine
```

Поменяйте адрес базы в `.env`:

```ini
DATABASE_URL=postgresql://jobsfeed:<пароль>@127.0.0.1:5432/jobsfeed
```

Потом запустите сервис:

```sh
podman run -d --name jobs-feed --pod jobs-feed-pod --env-file .env --read-only --cap-drop ALL localhost/jobs-feed
```

<a id="ru-podman-compose"></a>
## 🦭 2г. podman compose

Тот же `compose.yaml` через `podman compose` (он вызывает `docker-compose` или `podman-compose`, что установлено):

```sh
podman compose run --rm jobs-feed dry-run
podman compose up -d --build
```

Если установлен `docker-compose`, сначала включите сокет Podman: `systemctl enable --now podman.socket` (или `systemctl --user …` без root).

<a id="ru-quadlet"></a>
## 🦭 2д. Podman Quadlet

Юниты systemd для Podman с root, в `deploy/quadlet/`: сеть, PostgreSQL и сервис.

```sh
podman build -t localhost/jobs-feed .
install -m 600 .env.example /etc/jobs-feed.env && nano /etc/jobs-feed.env
install -m 644 deploy/quadlet/jobs-feed.network deploy/quadlet/jobs-feed-postgres.container \
  deploy/quadlet/jobs-feed.container /etc/containers/systemd/
systemctl daemon-reload
systemctl start jobs-feed-postgres
podman run --rm --network jobs-feed --env-file /etc/jobs-feed.env localhost/jobs-feed dry-run
systemctl start jobs-feed
journalctl -u jobs-feed -f
```

Со своим PostgreSQL пропустите `jobs-feed-postgres.container` и уберите две строки про него в `jobs-feed.container`.

<a id="ru-systemd"></a>
## 🧩 2е. Без контейнеров (systemd)

Python venv и один юнит, `deploy/systemd/jobs-feed.service`. PostgreSQL ваш (см. ниже).

```sh
sudo install -d /opt/jobs-feed && sudo cp -r jobs_feed stop-words.txt requirements.txt /opt/jobs-feed/
sudo python3 -m venv /opt/jobs-feed/venv
sudo /opt/jobs-feed/venv/bin/pip install -r /opt/jobs-feed/requirements.txt
sudo install -m 600 .env.example /etc/jobs-feed.env && sudo nano /etc/jobs-feed.env
```

В `/etc/jobs-feed.env` укажите в `DATABASE_URL` свой PostgreSQL. Потом установите юнит, посмотрите ящик и запустите сервис:

```sh
sudo install -m 644 deploy/systemd/jobs-feed.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemd-run --pipe --wait --collect -p DynamicUser=yes -p EnvironmentFile=/etc/jobs-feed.env \
  -p WorkingDirectory=/opt/jobs-feed /opt/jobs-feed/venv/bin/python -m jobs_feed dry-run
sudo systemctl enable --now jobs-feed
journalctl -u jobs-feed -f
```

Юнит работает под учётной записью, которую создаёт systemd (`DynamicUser=yes`), без capabilities, система для него только для чтения. Страница статуса открыта на `127.0.0.1:8080`.

<a id="ru-own-db"></a>
## 🐘 Свой PostgreSQL

Отдельная база и роль только для jobs-feed; таблицы создаются при первом проходе.

```sql
CREATE ROLE jobsfeed LOGIN PASSWORD 'change-me';
CREATE DATABASE jobsfeed OWNER jobsfeed;
```

Затем `DATABASE_URL=postgresql://jobsfeed:change-me@<хост>:5432/jobsfeed`. С compose запускайте только сервис: `docker compose up -d --no-deps jobs-feed`. Для Grafana сделайте отдельную роль только для чтения.

<a id="ru-status"></a>
## 🔍 Статус и метрики

- `curl 127.0.0.1:8080/status`: JSON со счётчиками, статусом каждого адреса IMAP и фильтра;
- `/health`: 200 или 503. Сервис healthy, пока последний успешный проход (база + Telegram) был не больше 15 минут назад (`HEALTH_MAX_AGE`). Проход без IMAP тоже считается: сбой почты не делает сервис unhealthy;
- `/metrics`: Prometheus, всё с префиксом `jobfeed_*`.

<p align="center"><img src="docs/terminal-status.png" alt="Терминал: healthcheck, часть JSON из /status и метрики jobfeed_*: версия, адреса IMAP, алерты, письма и вакансии в базе" width="85%"><br><sub>healthcheck, часть <code>/status</code> и <code>/metrics</code> (данные вымышленные)</sub></p>

Порт держите во внутренней сети. Если задан `STOP_WORDS_URL`, на обратном прокси наружу открывайте только этот путь.

<a id="ru-commands"></a>
## 🛠️ Команды

| Команда | Что делает |
|---|---|
| `run` | цикл, страница статуса и фильтр стоп-слов (по умолчанию) |
| `dry-run` | посмотреть ящик: без базы, переносов и Telegram |
| `once` | один проход, без фильтра |
| `filter` | только фильтр стоп-слов (`run` запускает его сам) |
| `healthcheck` | код 0, если работающий сервис healthy |

В контейнере: `docker exec jobs-feed python -m jobs_feed <команда>`; без контейнеров: `/opt/jobs-feed/venv/bin/python -m jobs_feed <команда>`.

<a id="ru-all-settings"></a>
## 🧾 Все настройки

Все они с комментариями в [.env.example](.env.example), код в `jobs_feed/config.py`.

| Группа | Настройки |
|---|---|
| Обязательные | `IMAP_USER`, `IMAP_PASSWORD`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DATABASE_URL` |
| Служебный чат | `TG_BOT_TOKEN`, `TG_CHAT_ID`, `HOST_LABEL`: туда идут сбои (иначе только в журнал) |
| Шлюз алертов (необязательно) | `TV_URL`, `TV_TOKEN`: служебные сообщения идут в `POST <TV_URL>/v1/send` с ключом Bearer; если шлюз не принял ключ или не ответил, сообщение сразу отправляет служебный бот из строки выше. Без них всё отправляет служебный бот |
| Города | `PRIORITY_CITY`, `DEFAULT_CITY` (по умолчанию пусто), `EXTRA_CITIES` (города, которых нет в `jobs_feed/geo.py`), `TITLE_REPEAT_DAYS` (0 = больше никогда) |
| Фильтр | `STOP_WORDS_FILE` (пусто = выключен), `STOP_WORDS_URL`, `FILTER_INTERVAL`, `FILTER_WAIT` |
| Сообщения | `HH_NOTICES`, `CONNECTION_ALERTS`, `STARTUP_ALERTS` (main / ops / off), `NEW_MAIL_ALERTS` |
| Неделя | `WEEKLY_REPORT` (sun 10:00 / off), `REPORT_TZ` (пусто = `TZ`, затем `/etc/localtime`, затем UTC), `PROCESSED_PURGE_DELAY_MIN`, `IMAP_TRASH_CLEANUP` |
| IMAP | `IMAP_HOSTS`, `IMAP_PORT`, `IMAP_TIMEOUT`, `IMAP_HOST_GAP`, `IMAP_RETRY_ATTEMPTS`, `IMAP_RETRY_DELAY`, папки, `IMAP_SENDERS`, `ALERT_SUBJECTS` |
| Очередь | `POLL_INTERVAL`, `ALERT_PER_PASS`, `ALERT_SEND_GAP_MS`, `RAW_RETENTION_DAYS` |
| Служебное | `STATUS_ADDR`, `HEALTH_MAX_AGE`, `TELEGRAM_API_URL` |

<a id="ru-how"></a>
## ⚙️ Как работает

<p align="center"><img src="docs/how-it-works.png" alt="Как работает: ящик Яндекса с тремя адресами IMAP, проверка DKIM и разбор, процесс-фильтр стоп-слов, одно сообщение на название, очередь отправки, недельные сводки, PostgreSQL, канал Telegram, служебный чат и страница статуса" width="100%"><br><sub>Схема (подписи на английском)</sub></p>

В контейнере (или юните) два процесса: основной (почта, алерты, расписание, страница статуса) и **процесс-фильтр стоп-слов** (`python -m jobs_feed filter`). Основной запускает фильтр сам и перезапускает через 10 с, если тот упал. Если фильтр не работает дольше минуты, сервис становится unhealthy.

**При запуске** основной процесс входит в каждый адрес IMAP по очереди с паузой 10 с и присылает беззвучное «🚀 jobs-feed запущен · почта 3/3» со статусом каждого адреса и фильтра.

Раз в 2 минуты (`POLL_INTERVAL`) он делает один проход:

1. Из базы удаляются копии писем (`.eml`) старше 7 дней (`RAW_RETENTION_DAYS`). Вакансии, метаданные писем и ключи для поиска дублей остаются.
2. **Связь с IMAP.** Три адреса одного ящика (`IMAP_HOSTS`: `imap.yandex.ru`, `imap.ya.ru`, `imap.yandex.com`) проверяются по очереди с паузой 10 с (`IMAP_HOST_GAP`) и таймаутом 30 с (`IMAP_TIMEOUT`). Если не отвечает ни один, проверка повторяется каждые 60 с, до 5 раз (`IMAP_RETRY_DELAY`, `IMAP_RETRY_ATTEMPTS`). Когда адрес снова отвечает, приходит беззвучное «🟢 Почта снова на связи · не было N мин». Куда его слать, задаёт `CONNECTION_ALERTS`.
3. **Почта** читается через первый доступный адрес. Если соединение сорвалось посреди работы, проход продолжается через следующий; письмо, которое уже есть в базе, второй раз не обрабатывается.
   - **Рассылка вакансий** («подходящие вакансии» у hh.ru, «вакансии по подписке» тоже у hh.ru, «новые объявления» и «подборка вакансий» у Авито, `ALERT_SUBJECTS`): верхний заголовок `Authentication-Results` сервера Яндекса должен содержать `dkim=pass`. Письмо разбирается, копия идёт в базу, письмо переносится в «Обработано».
   - Если вакансий не нашлось (сменился шаблон), письмо уходит в «Не разобрано», а сообщение в служебный чат. Если DKIM не пройден, письмо остаётся во «Входящих», а сообщение уходит в служебный чат.
   - **Письма Авито не про вакансии**: тема «N новых объявлений» бывает и у недвижимости. Признаки вакансий: «ваканси» в теме, подпись автопоиска «→ Вакансии» и `vakansii` в ссылке. Письмо из другого раздела получает статус `ignored`.
   - **Уведомления hh.ru и сообщения Авито** (`HH_NOTICES`): просмотры резюме, приглашение, отказ, чат, письмо Авито «Вам пришло новое сообщение». DKIM проверяется, копия идёт в базу, статус `notice`.
   - Любое другое письмо hh.ru или Авито (реклама, «Новый вход») получает статус `ignored` и остаётся во «Входящих».
   - Новые вакансии сохраняются как `new`. Основной процесс будит фильтр и ждёт его до 30 с (`FILTER_WAIT`).
4. Сообщение «📬 Новые письма: N · Авито N · hh.ru N» приходит без деталей (`NEW_MAIL_ALERTS`).
5. **Уведомления hh**: 👀 просмотры (сводка за день и моментальные, без звука), 🎉 приглашение (со звуком), ✖️ отказ (без звука), 💬 сообщение работодателя (со звуком). Их кнопки ведут только на `hh.ru`, параметры ссылки убираются: там бывают токены автовхода.
6. **Вакансии** приходят по одной в сообщении, сразу после разбора письма. Очередь состоит из вакансий `pending` в базе: за проход не больше `ALERT_PER_PASS` (40) с паузой `ALERT_SEND_GAP_MS` (3 с).
   - **Одно сообщение на название** (без регистра, кавычек и разницы «ё/е»). Отправляется вакансия из `PRIORITY_CITY`, иначе из ближайшего города (координаты в `jobs_feed/geo.py`). Название, по которому уже был алерт, больше не присылается (`TITLE_REPEAT_DAYS`). Исключение: пришла вакансия из вашего города, а раньше уходила из другого.
   - **Стоп-слова** (`STOP_WORDS_FILE`, в образе `/app/stop-words.txt`) делятся на два раздела, профессии и `[компании]`. Профессия ищется и внутри слов, с любым окончанием («Мойщик» ловит «Посудомойщик»), компания только с начала слова. Отсеянная вакансия сохраняется как `skipped` с пометкой «стоп-слово: …».
   - **Белый список** (`allow-words.txt`, необязательный, в одной папке с `STOP_WORDS_FILE`): слово или фраза в строке. Вакансия с таким словом в **названии** уходит в чат, даже если сработало стоп-слово или компания. Считается только начало слова: «Чат» ловит «Чат-поддержка», но не «Печатник». Знак `!` перед стоп-словом (`!Example Ltd`) делает запрет окончательным: белый список его не отменяет. Оба файла перечитываются при изменении.
7. **Неделя** (`WEEKLY_REPORT`, по умолчанию воскресенье 10:00 по `REPORT_TZ`): сводка hh (просмотры, приглашения, отказы), потом сводка вакансий за неделю с кнопкой «🚫 Стоп-слова» (если задан `STOP_WORDS_URL`). Через 2 часа (`PROCESSED_PURGE_DELAY_MIN`) наши письма удаляются из «Обработано» и из «Удалённых».

Дубли одного объявления ищутся по ID на сайте: `/vacancy/<id>` у hh.ru, параметр `itemId` у Авито. Фильтра по зарплате нет.

**Исторический импорт.** Пока в базе нет отметки `history_import_done`, письма сохраняются без алертов, их названия считаются уже присланными, в служебный чат уходит одна сводка. Отметка ставится только после полного прохода.

<a id="ru-safety"></a>
## 🔒 Безопасность

- В файле настроек пароль почты и токен бота: `chmod 600`, в git его нет (`.gitignore`).
- Алертами и уведомлениями считаются только письма hh.ru и Авито с `dkim=pass` от сервера Яндекса. Кнопки ведут только на `hh.ru` / `avito.ru`. Из ссылок hh.ru параметры убираются (там бывают токены автовхода); ссылка на вакансию Авито остаётся с параметрами: без них Авито не открывает объявление.
- Контейнер только для чтения, без capabilities, с UID 65534. Юнит без контейнеров работает под динамической учётной записью systemd, система для него только для чтения.
- Порт статуса отдаёт счётчики и названия вакансий, без секретов, но всё равно держите его во внутренней сети.

<a id="ru-tests"></a>
## 🧪 Тесты

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest
```

Тесты идут и при сборке образа: если они упали, образа нет. `tests/test_samples.py` проверяет настоящие письма из локальной папки `samples/` и без неё пропускается. История изменений в [CHANGELOG.md](CHANGELOG.md).

<a id="ru-license"></a>
## 📄 Лицензия

[MIT](LICENSE).

<p align="right"><a href="#contents">⬆️ Содержание</a></p>
