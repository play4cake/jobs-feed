"""EN: Entry point: python -m jobs_feed <run|once|filter|dry-run|healthcheck>.

   run          - main loop (IMAP every POLL_INTERVAL s) + status page on STATUS_ADDR;
                  starts a second `filter` process and restarts it if it crashes (2026-12-24)
   filter       - stop-word filter process (new -> pending/skipped); normally started by run
   once         - single pass and exit (code 0/1); the filter is not started, vacancies stay new
   dry-run      - read-only: inbox opened readonly, parsing, table to stdout.
                  No database, no moving of e-mails, no Telegram.
   healthcheck  - for HealthCmd: GET /health on 127.0.0.1:<STATUS_ADDR port>, code 0/1
RU: Точка входа: python -m jobs_feed <run|once|filter|dry-run|healthcheck>.

   run          - основной цикл (IMAP раз в POLL_INTERVAL с) + страница статуса STATUS_ADDR;
                  запускает второй процесс `filter` и перезапускает его, если тот упал (2026-12-24)
   filter       - процесс-фильтр стоп-слов (new -> pending/skipped); обычно его запускает run
   once         - один проход и выход (код 0/1); фильтр не запускается - вакансии остаются new
   dry-run      - только чтение: входящие в режиме readonly, разбор, таблица в stdout.
                  Без БД, без переноса писем, без Telegram.
   healthcheck  - для HealthCmd: GET /health на 127.0.0.1:<порт STATUS_ADDR>, код 0/1
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import urllib.error
import urllib.request

from .config import ConfigError, load_settings
from .filter_service import FilterProcess, FilterService, serve
from .filters import StopWords, load_stop_words
from .imap_client import CONNECTION_ERRORS, Mailbox, probe
from .postgres_store import PostgresStore
from .runner import Runner, start_status_server
from .telegram import TelegramClient, VisorSender


def _setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(levelname)s %(message)s",  # journald adds the timestamp · время ставит journald
        stream=sys.stdout,
    )


def _healthcheck() -> int:
    port = os.environ.get("STATUS_ADDR", "0.0.0.0:8080").rpartition(":")[2] or "8080"
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as response:
            print(response.read().decode("utf-8", "replace").strip())
            return 0
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8", "replace").strip())
    except (urllib.error.URLError, OSError) as exc:
        print(f"статус недоступен: {exc}")
    return 1


def _build_runner(filter_process: FilterProcess | None = None) -> Runner:
    settings = load_settings()
    store = PostgresStore.from_dsn(settings.database_url)
    ops: TelegramClient | VisorSender | None = (
        TelegramClient(settings.ops_token, settings.ops_chat_id, settings.telegram_api_url)
        if settings.ops_token and settings.ops_chat_id
        else None
    )
    # EN: 1.4.0: ops channel via the gateway, the bot is the fallback
    # RU: 1.4.0: служебные сообщения через шлюз, бот - запасной путь
    if settings.tv_url and settings.tv_token:
        ops = VisorSender(settings.tv_url, settings.tv_token, fallback=ops)
    return Runner(
        settings,
        store,
        lambda host: Mailbox(
            host, settings.imap_port, settings.imap_user, settings.imap_password, timeout=settings.imap_timeout
        ),
        TelegramClient(settings.telegram_token, settings.telegram_chat_id, settings.telegram_api_url),
        ops,
        probe=lambda host: probe(host, settings.imap_port, timeout=settings.imap_timeout),
        filter_kick=filter_process.kick if filter_process else None,
        filter_status=filter_process.status if filter_process else None,
    )


def _filter() -> int:
    """EN: Filter process: SIGUSR1 processes the queue now, SIGTERM exits.
    RU: Процесс-фильтр: SIGUSR1 - разобрать очередь сейчас, SIGTERM - выход.
    """
    settings = load_settings()
    stop, wake = threading.Event(), threading.Event()

    def _stop(*_: object) -> None:
        stop.set()
        wake.set()

    signal.signal(signal.SIGUSR1, lambda *_: wake.set())
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    service = FilterService(PostgresStore.from_dsn(settings.database_url), settings.stop_words_file)
    logging.getLogger("jobs_feed").info("процесс-фильтр запущен, файл %s", settings.stop_words_file or "(выключен)")
    serve(service, settings.filter_interval, stop, wake)
    return 0


def _dry_run() -> int:
    settings = load_settings()
    runner = Runner(settings, store=None, mailbox_factory=None, telegram=None)  # type: ignore[arg-type]
    stop_words = StopWords(load_stop_words(settings.stop_words_file))
    totals: dict[str, int] = {}
    cards = 0
    # EN: 2026-12-24: try the addresses in order, as the main loop does; print the status of each.
    # RU: 2026-12-24: адреса по очереди, как в основном цикле; статус каждого - в вывод.
    host = None
    for candidate in settings.imap_hosts:
        error = probe(candidate, settings.imap_port, timeout=settings.imap_timeout)
        print(f"# IMAP {candidate}: {'ok' if error is None else error}")
        if error is None and host is None:
            host = candidate
    if host is None:
        print("# нет связи ни с одним адресом IMAP")
        return 1
    try:
        with Mailbox(
            host, settings.imap_port, settings.imap_user, settings.imap_password, timeout=settings.imap_timeout
        ) as mailbox:
            for folder in (settings.imap_mailbox, *settings.imap_cleanup_folders):
                if folder != settings.imap_mailbox and not mailbox.folder_exists(folder):
                    continue
                uid_validity = mailbox.select(folder, readonly=True)
                uids = mailbox.search_from(settings.imap_senders)
                print(f"# {folder} UIDVALIDITY={uid_validity}, писем hh/Avito: {len(uids)}")
                for uid in uids:
                    item = runner.classify(mailbox.fetch(uid))
                    totals[item.status] = totals.get(item.status, 0) + 1
                    cards += len(item.vacancies)
                    target = runner.destination(item.status)
                    action = target if target and target != folder else "(остаётся)"
                    # EN: 2026-12-24: how many cards the stop words would drop (with an example word).
                    # RU: 2026-12-24: сколько карточек отсеют стоп-слова (с примером слова).
                    stopped = [
                        word
                        for vacancy in item.vacancies
                        if (word := stop_words.match(vacancy.title, vacancy.card_text or vacancy.company, vacancy.location))
                    ]
                    stop = f"стоп {len(stopped)} ({stopped[0]}…)" if stopped else ""
                    status = f"{item.status}:{item.notice.kind}" if item.notice else item.status
                    print(
                        f"{uid}\t{item.source or '?'}\t{status}\t{len(item.vacancies)}\t{action}\t"
                        f"{item.subject or ''}\t{item.error or ''}\t{stop}"
                    )
    except CONNECTION_ERRORS as exc:
        print(f"# соединение с {host} сорвалось: {type(exc).__name__}: {exc}")
        return 1
    print(f"# итого: {totals}, карточек {cards}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "run"
    if command == "healthcheck":
        return _healthcheck()

    _setup_logging()
    log = logging.getLogger("jobs_feed")
    filter_process: FilterProcess | None = None
    try:
        if command == "dry-run":
            return _dry_run()
        if command == "filter":
            return _filter()
        if command == "run":
            # EN: 2026-12-24: the container's second process is the stop-word filter.
            # RU: 2026-12-24: второй процесс контейнера - фильтр стоп-слов.
            filter_process = FilterProcess([sys.executable, "-m", "jobs_feed", "filter"])
        runner = _build_runner(filter_process)
    except ConfigError as exc:
        log.error("настройки: %s", exc)
        return 2

    if command == "once":
        try:
            report = runner.run_once()
        except Exception as exc:  # noqa: BLE001
            log.error("проход не удался: %s: %s", type(exc).__name__, exc)
            return 1
        log.info("готово: %s", report)
        return 0

    if command != "run":
        log.error("неизвестная команда %r (run|once|filter|dry-run|healthcheck)", command)
        return 2

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    assert filter_process is not None
    filter_process.start()
    server = start_status_server(runner, runner.settings.status_host, runner.settings.status_port)
    log.info(
        "jobs-feed запущен: статус %s:%s, интервал %s с, IMAP %s",
        runner.settings.status_host,
        runner.settings.status_port,
        runner.settings.poll_interval,
        ", ".join(runner.settings.imap_hosts),
    )
    try:
        runner.serve_forever(stop)
    finally:
        server.shutdown()
        filter_process.stop()
    log.info("jobs-feed остановлен")
    return 0


if __name__ == "__main__":
    sys.exit(main())
