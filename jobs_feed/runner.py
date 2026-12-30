"""EN: Main loop: IMAP connectivity -> mail -> parsing -> PostgreSQL -> moving e-mails -> Telegram.

   2026-12-24 (1.2.0). One pass (run_once) every POLL_INTERVAL (120 s):
     1. purge e-mail copies (.eml) in the DB older than RAW_RETENTION_DAYS (7 days);
     2. check the IMAP_HOSTS addresses one by one: IMAP_HOST_GAP pause (10 s), IMAP_TIMEOUT (30 s).
        If no address is reachable, the pass is "offline": no alert, the service stays healthy, retry after
        IMAP_RETRY_DELAY (60 s) up to IMAP_RETRY_ATTEMPTS (5) times, then back to every POLL_INTERVAL.
        Losing one or all addresses is not alerted. When an address answers again, one silent
        "micro-alert" with the status of all addresses is sent;
     3. mail via the first reachable address (if the connection drops, the next address is used):
          INBOX, hh.ru/Avito e-mails; e-mails already known to the DB are not parsed again:
            parsed / no_vacancies / notice -> copy in the DB, the e-mail is moved to IMAP_DONE_FOLDER ("Processed"),
                                      which is purged once a week after the report (purge_processed)
            unrecognized / error   -> "Not parsed" folder + a message to the ops chat
            ignored (other mail)   -> stays in the inbox
            unsupported            -> stays in the inbox (failed DKIM: also reported to the ops chat)
          IMAP_CLEANUP_FOLDERS ("Processed", where e-mails were moved before 1.2.0): same, but without alerts;
          "Trash": only e-mails whose Message-ID is in our DB are deleted;
     4. a "📬 New e-mails: N" message to the channel, without details;
     5. alert queue: one message per vacancy TITLE. Out of several cities/addresses, PRIORITY_CITY
        is chosen, otherwise the nearest city. A title that was already sent is not repeated
        (TITLE_REPEAT_DAYS=0 means never), except when it was previously sent from another city
        and now comes from PRIORITY_CITY.
   Until service_state has history_import_done, the history import runs: everything is stored without alerts,
   titles are remembered as already sent, and a single summary goes to the ops chat.
RU: Основной цикл: связь IMAP -> почта -> разбор -> PostgreSQL -> перенос писем -> Telegram.

   2026-12-24 (1.2.0). Один проход (run_once) раз в POLL_INTERVAL (120 с):
     1. чистка копий писем (.eml) в БД старше RAW_RETENTION_DAYS (7 дней);
     2. проверка адресов IMAP_HOSTS по очереди: пауза IMAP_HOST_GAP (10 с), таймаут IMAP_TIMEOUT (30 с).
        Нет ни одного адреса - проход «без связи»: алерта нет, сервис остаётся healthy, повтор через
        IMAP_RETRY_DELAY (60 с) до IMAP_RETRY_ATTEMPTS (5) раз, дальше снова раз в POLL_INTERVAL.
        Пропадание одного или всех адресов не алертится. Когда адрес снова отвечает, уходит один беззвучный
        «микроалерт» со статусом всех адресов;
     3. почта через первый доступный адрес (соединение сорвалось - следующий адрес):
          INBOX, письма hh.ru/Avito; уже известные базе письма не разбираются заново:
            parsed / no_vacancies / notice -> копия в БД, письмо переносится в IMAP_DONE_FOLDER («Обработано»),
                                      эта папка чистится раз в неделю после сводки (purge_processed)
            unrecognized / error   -> папка «Не разобрано» + сообщение в служебный чат
            ignored (другие)       -> остаётся во входящих
            unsupported            -> остаётся во входящих (не прошло DKIM: ещё и сообщение в служебный чат)
          IMAP_CLEANUP_FOLDERS («Обработано», куда письма переносились до 1.2.0): так же, но без алертов;
          «Удалённые»: стираются только письма, Message-ID которых есть в нашей БД;
     4. сообщение «📬 Новые письма: N» в канал, без деталей;
     5. очередь алертов: одно сообщение на НАЗВАНИЕ вакансии. Из нескольких городов/адресов берётся
        PRIORITY_CITY, иначе ближайший город. Название, которое уже присылалось, не повторяется
        (TITLE_REPEAT_DAYS=0 - никогда), кроме случая, когда раньше оно было из другого города,
        а теперь пришло из PRIORITY_CITY.
   Пока в service_state нет history_import_done, идёт исторический импорт: всё сохраняется без алертов,
   названия запоминаются как уже присланные, в служебный чат уходит одна сводка.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Protocol

from .config import Settings
from .email_parser import (
    EmailParseError,
    NoVacanciesFound,
    UnsupportedSenderError,
    UnverifiedSenderError,
    avito_listing_kind,
    parse_email,
)
from .formatting import (
    BUTTON_TEXT,
    NOTICE_BUTTONS,
    NOTICE_SILENT,
    button_url,
    connection_message,
    new_mail_message,
    notice_message,
    ops_message,
    startup_message,
    vacancy_message,
)
from .filter_service import NOTE_STOP_WORD
from .hh_notices import Notice, parse_notice
from .geo import city_rank, set_extra_cities
from .weekly import last_slot, notice_report, purge_message, stop_word_counts, stop_word_items, stop_words_page, vacancy_report
from .filters import load_allow_words, load_stop_words
from .imap_client import CONNECTION_ERRORS, MailboxError, header_text
from .models import Source, Vacancy
from .postgres_store import EmailRecord, ParseStatus, ReportVacancy, SaveResult, StoredVacancy
from .telegram import TelegramError


log = logging.getLogger("jobs_feed")

UNVERIFIED_PREFIX = "unverified: "
# EN: destination(): delete the e-mail from the mailbox (the copy is already in the DB)
# RU: destination(): письмо удалить из ящика (копия уже в БД)
DELETE = ":delete:"
MAILING_STATUSES = ("parsed", "no_vacancies", "unrecognized", "error")
NOTE_DUPLICATE = "дубль названия"
NOTE_REPEAT = "название уже присылалось"
# EN: 2026-12-24: an Avito e-mail with a mailing subject but about another category (real estate, services): leave it alone
# RU: 2026-12-24: письмо Авито с темой рассылки, но про другой раздел (недвижимость, услуги) - не трогаем
NOTE_AVITO_NOT_JOBS = "Авито: объявления не о вакансиях"
# EN: NOTE_STOP_WORD ("stop word") is set by the filter process (filter_service); the import above is for compatibility.
#   2026-12-24: service_state keys for the weekly schedule (value: the scheduled moment in ISO format).
# RU: NOTE_STOP_WORD («стоп-слово») ставит процесс-фильтр (filter_service), импорт выше - для совместимости.
#   2026-12-24: ключи service_state недельного расписания (значение - момент расписания в ISO).
STATE_NOTICE_REPORT = "weekly_notice_report_slot"
STATE_VACANCY_REPORT = "weekly_vacancy_report_slot"
# EN: 2026-12-24: weekly stop-word totals, the text of the file behind the stop-words button (no separate alert).
# RU: 2026-12-24: итоги стоп-слов за неделю, текст файла по кнопке «🚫 Стоп-слова» (отдельного алерта нет).
STATE_STOP_WORD_COUNTS = "weekly_stop_word_counts"
STOP_WORDS_BUTTON = "🚫 Стоп-слова"
STATE_REPORT_SENT_AT = "weekly_report_sent_at"
STATE_PURGE = "processed_purge_slot"


class MailboxLike(Protocol):
    def __enter__(self) -> MailboxLike: ...
    def __exit__(self, *exc_info: object) -> None: ...
    def select(self, mailbox: str, *, readonly: bool = False, encoded: bool = False) -> int: ...
    def search_from(self, senders: Sequence[str]) -> list[int]: ...
    def fetch(self, uid: int) -> bytes: ...
    def fetch_message_id(self, uid: int) -> str | None: ...
    def folder_exists(self, folder: str) -> bool: ...
    def ensure_folder(self, folder: str) -> None: ...
    def trash_folder(self) -> str | None: ...
    def move(self, uids: Sequence[int], folder: str) -> int: ...
    def delete(self, uids: Sequence[int]) -> int: ...


class StoreLike(Protocol):
    def initialize_schema(self) -> None: ...
    def history_import_done(self) -> bool: ...
    def mark_history_import_done(self) -> None: ...
    def known_emails(self, mailbox: str, uid_validity: int) -> dict[int, ParseStatus]: ...
    def save_email(
        self,
        email: EmailRecord,
        vacancies: Sequence[Vacancy] = (),
        *,
        parse_status: ParseStatus = "parsed",
        parse_error: str | None = None,
        notify: bool = True,
        notice_data: str | None = None,
    ) -> SaveResult: ...
    def pending_alerts(self, limit: int = 100) -> list[StoredVacancy]: ...
    def mark_alerts(self, vacancy_ids: Sequence[int], state: str, note: str | None = None) -> int: ...
    def purge_expired_raw_emails(self, days: int = 7) -> int: ...
    def sent_titles(self, keys: Sequence[str], repeat_days: int = 0) -> dict[str, bool]: ...
    def remember_title(self, key: str, title: str, vacancy_id: int, city: str | None, priority: bool) -> None: ...
    def remember_history_titles(self, priority_city: str | None) -> int: ...
    def known_message_ids(self, message_ids: Sequence[str]) -> dict[str, str | None]: ...
    def stats(self) -> dict[str, object]: ...
    # EN: 2026-12-24: hh notifications, filter process, weekly schedule
    # RU: 2026-12-24: уведомления hh, процесс-фильтр, недельное расписание
    def pending_notices(self, limit: int = 20) -> list[tuple[int, bytes | None]]: ...
    def mark_notice(self, email_id: int, state: str) -> int: ...
    def count_new(self) -> int: ...
    def alert_states(self, vacancy_ids: Sequence[int]) -> dict[int, str]: ...
    def get_state(self, key: str) -> str | None: ...
    def set_state(self, key: str, value: str) -> None: ...
    def week_vacancies(self, since: datetime, until: datetime) -> list[ReportVacancy]: ...
    def week_notices(self, since: datetime, until: datetime) -> list[tuple[str | None, str | None]]: ...


class SenderLike(Protocol):
    def send(
        self, text: str, *, button_text: str | None = None, button_url: str | None = None, silent: bool = False
    ) -> int: ...


@dataclass(slots=True)
class Classified:
    status: ParseStatus
    vacancies: list[Vacancy]
    error: str | None
    source: Source | None
    sender: str | None
    subject: str | None
    message_id: str | None
    # EN: 2026-12-24: hh notification (status == "notice")
    # RU: 2026-12-24: уведомление hh (status == "notice")
    notice: Notice | None = None


@dataclass(slots=True)
class PassReport:
    history: bool = False
    imap_offline: bool = False
    imap_host: str | None = None
    emails_new: int = 0
    emails_moved: int = 0
    emails_deleted: int = 0
    trash_deleted: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    new_mail: dict[str, int] = field(default_factory=dict)
    vacancies_new: int = 0
    vacancies_silent: int = 0
    alerts_sent: int = 0
    alerts_skipped: int = 0
    alerts_duplicate: int = 0
    alerts_excluded: int = 0
    # EN: 2026-12-24: vacancies left in the queue after the pass (ALERT_PER_PASS limit or Telegram unavailable).
    # RU: 2026-12-24: вакансий осталось в очереди после прохода (лимит ALERT_PER_PASS или Telegram недоступен).
    alerts_queued: int = 0
    notices_sent: int = 0
    raw_purged: int = 0
    problems: list[str] = field(default_factory=list)
    # EN: 2026-12-24: e-mails of this pass with new vacancies (source, ids), for the «📬» message after the filter decides.
    # RU: 2026-12-24: письма прохода с новыми вакансиями (источник, id) - для «📬» после решения фильтра.
    mail_items: list[tuple[str, list[int]]] = field(default_factory=list)
    purge: dict[str, object] | None = None
    weekly_sent: bool = False


def _source_of(sender: str | None) -> Source | None:
    for _, address in getaddresses([sender or ""]):
        domain = address.lower().rsplit("@", 1)[-1].rstrip(".") if "@" in address else ""
        for base in ("hh.ru", "avito.ru"):
            if domain == base or domain.endswith("." + base):
                return base  # type: ignore[return-value]
    return None


def _notice_data(notice: Notice | None) -> str | None:
    """EN: hh notification details for the weekly report (the e-mail copy lives 7 days, the report needs the whole week).
    RU: Детали уведомления hh для недельной сводки (копия письма живёт 7 дней, сводке нужна вся неделя).
    """
    if notice is None:
        return None
    return json.dumps(
        {"kind": notice.kind, "count": notice.count, "employers": list(notice.employers), "vacancy": notice.vacancy},
        ensure_ascii=False,
    )


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone().isoformat(timespec="seconds")


class Runner:
    def __init__(
        self,
        settings: Settings,
        store: StoreLike,
        mailbox_factory: Callable[[str], MailboxLike],
        telegram: SenderLike,
        ops: SenderLike | None = None,
        *,
        probe: Callable[[str], str | None] = lambda host: None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        filter_kick: Callable[[], object] | None = None,
        filter_status: Callable[[], dict[str, object]] | None = None,
    ) -> None:
        self.settings = settings
        # EN: The city table is module-level (geo): the built-in cities plus EXTRA_CITIES of these settings.
        # RU: Таблица городов - на уровне модуля (geo): встроенные города плюс EXTRA_CITIES из этих настроек.
        set_extra_cities(settings.extra_cities)
        self.store = store
        self.mailbox_factory = mailbox_factory
        self.telegram = telegram
        self.ops = ops
        self.probe = probe
        self.sleep = sleep
        self.clock = clock
        # EN: 2026-12-24: stop-word filter process (the container's second process): wake-up "kick" and its status.
        # RU: 2026-12-24: процесс-фильтр стоп-слов (второй процесс контейнера): «пинок» и его состояние.
        self.filter_kick = filter_kick or (lambda: None)
        self.filter_status = filter_status
        self._startup_pending: list[tuple[str, bool]] | None = None
        self._purge_alert: str | None = None
        self._schema_ready = False
        self._trash_checked = False
        self._lock = threading.Lock()
        # EN: 2026-12-24: IMAP address state: host -> {"up": bool, "error": str|None, "since": unix}.
        # RU: 2026-12-24: состояние адресов IMAP: host -> {"up": bool, "error": str|None, "since": unix}.
        self.imap_hosts: dict[str, dict[str, object]] = {}
        # EN: Connection recovery not reported yet (Telegram was unavailable): the longest downtime.
        # RU: Восстановление связи, о котором ещё не сообщили (Telegram был недоступен): макс. длительность простоя.
        self._restored_pending: float | None = None
        self.offline_streak = 0
        self.state: dict[str, object] = {
            "started_at": clock(),
            "last_pass_at": None,
            "last_success_at": None,
            "last_mail_at": None,
            "last_error": None,
            "passes": 0,
            "failures_in_row": 0,
            "last_report": None,
            "db": None,
            "imap": {},
            "imap_offline": False,
            # EN: 2026-12-10: for /metrics - totals since startup and duration of the last pass
            # RU: 2026-12-10: для /metrics - суммы с момента старта и длительность последнего прохода
            "last_duration": None,
            "pass_failures": 0,
            "totals": {
                "emails_moved": 0,
                "emails_deleted": 0,
                "trash_deleted": 0,
                "vacancies_new": 0,
                "alerts_sent": 0,
                "alerts_skipped": 0,
                "alerts_duplicate": 0,
                "alerts_excluded": 0,
                "notices_sent": 0,
                "raw_purged": 0,
            },
            "emails_by_status": {},
        }

    # ---------------------------------------------------------------- parsing · разбор
    def classify(self, raw: bytes) -> Classified:
        headers = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
        sender = header_text(headers.get("From"))
        subject = header_text(headers.get("Subject"))
        message_id = header_text(headers.get("Message-ID"))
        source = _source_of(sender)

        def result(
            status: ParseStatus,
            vacancies: list[Vacancy] | None = None,
            error: str | None = None,
            notice: Notice | None = None,
        ) -> Classified:
            return Classified(status, vacancies or [], error, source, sender, subject, message_id, notice)

        if source is None:
            return result("unsupported", error="отправитель не hh.ru/avito.ru")
        listing = bool(subject and self.settings.alert_subjects.search(subject))
        if source == "avito.ru":
            # EN: 2026-12-24: Avito also sends "N new listings" for real estate/services - those are not vacancies;
            #   and a vacancy may arrive in an e-mail with a different subject (it should be posted too).
            # RU: 2026-12-24: Авито шлёт «N новых объявлений» и про недвижимость/услуги, это не вакансии;
            #   а вакансия может прийти и в письме с другой темой (её тоже нужно прислать).
            try:
                kind = avito_listing_kind(raw)
            except Exception:  # noqa: BLE001 - a failed check must not break the pass
                log.exception("ошибка проверки раздела письма Авито")
                kind = None
            if listing and kind == "other":
                return result("ignored", error=NOTE_AVITO_NOT_JOBS)
            if not listing and kind == "jobs" and self._has_cards(raw):
                listing = True
        if not listing:
            # EN: 2026-12-24: an hh notification (resume views, invitation, rejection, chat) or an Avito message
            #   gets a separate alert. DKIM is checked only for e-mails that look like notifications: a forged
            #   "invitation" is phishing.
            # RU: 2026-12-24: уведомление hh (просмотры резюме, приглашение, отказ, чат) или сообщение Авито
            #   уходит отдельным алертом. DKIM проверяется только у писем, похожих на уведомление: поддельное
            #   «приглашение» - это фишинг.
            if self.settings.hh_notices:
                notice: Notice | None = None
                try:
                    notice = parse_notice(raw)
                except UnverifiedSenderError as exc:
                    return result("unsupported", error=UNVERIFIED_PREFIX + str(exc))
                except Exception:  # noqa: BLE001 - a notification parse failure must not break the pass
                    log.exception("ошибка разбора уведомления %s", source)
                if notice is not None and notice.kind in self.settings.hh_notices:
                    return result("notice", notice=notice)
            # EN: Neither a mailing nor a notification: not our e-mail, leave it alone (and skip DKIM: no alarms needed).
            # RU: Не рассылка и не уведомление - не наше письмо, не трогаем (и не проверяем DKIM: тревоги не нужны).
            return result("ignored", error="не рассылка вакансий")

        try:
            vacancies = parse_email(raw, default_city=self.settings.default_city)
        except UnverifiedSenderError as exc:
            return result("unsupported", error=UNVERIFIED_PREFIX + str(exc))
        except UnsupportedSenderError as exc:
            return result("unsupported", error=str(exc))
        except EmailParseError as exc:
            # EN: NoVacanciesFound and "neither HTML nor a text card" for an e-mail with a mailing subject.
            # RU: NoVacanciesFound и «нет ни HTML, ни текстовой карточки» у письма с темой рассылки.
            kind = "no cards" if isinstance(exc, NoVacanciesFound) else "no html/text"
            return result("unrecognized", error=f"{kind}: {exc}")
        except Exception as exc:  # noqa: BLE001 - no parser failure may break the pass
            log.exception("ошибка разбора письма")
            return result("error", error=f"{type(exc).__name__}: {exc}")
        return result("parsed", vacancies)

    def _has_cards(self, raw: bytes) -> bool:
        """EN: Trial parse without the DKIM check: does the e-mail contain vacancy cards? The real parse (with DKIM)
           follows the normal path, so a forged e-mail with vacancies becomes unsupported, just like a mailing.
        RU: Пробный разбор без проверки DKIM: есть ли в письме карточки вакансий. Сам разбор (уже с DKIM)
           идёт дальше обычным путём - поддельное письмо с вакансиями станет unsupported, как и рассылка.
        """
        try:
            return bool(parse_email(raw, default_city=self.settings.default_city, verify_sender=False))
        except EmailParseError:
            return False
        except Exception:  # noqa: BLE001
            log.exception("ошибка пробного разбора письма")
            return False

    def destination(self, status: ParseStatus) -> str | None:
        """EN: DELETE: remove from the mailbox; folder name: move there; None: leave it where it is.
        RU: DELETE - удалить из ящика; имя папки - перенести; None - оставить где лежит.
        """
        if status in ("parsed", "no_vacancies", "notice"):
            # EN: 2026-12-24 (changed): e-mails are kept in "Processed" and deleted once a week
            #   after the report (purge_processed), not immediately.
            # RU: 2026-12-24 (изменено): письма хранятся в «Обработано» и удаляются раз в неделю
            #   после сводки (purge_processed), а не сразу.
            return self.settings.imap_done_folder
        if status in ("unrecognized", "error"):
            return self.settings.imap_failed_folder
        return None  # unsupported, ignored: leave alone · unsupported, ignored - не трогаем

    # ---------------------------------------------------------------- connectivity · связь
    def check_imap(self, report: PassReport) -> list[str]:
        """EN: Check the addresses one by one (not concurrently) and return the reachable ones in IMAP_HOSTS order.
        RU: Проверяет адреса по очереди (не одновременно), возвращает доступные в порядке IMAP_HOSTS.
        """
        s = self.settings
        up: list[str] = []
        restored: list[float] = []
        for index, host in enumerate(s.imap_hosts):
            if index:
                self.sleep(s.imap_host_gap)
            error = self.probe(host)
            now = self.clock()
            previous = self.imap_hosts.get(host)
            if error is None:
                up.append(host)
                if previous is not None and not previous["up"]:
                    restored.append(now - float(previous["since"]))  # type: ignore[arg-type]
                    log.info("IMAP %s снова доступен", host)
                if previous is None or not previous["up"]:
                    self.imap_hosts[host] = {"up": True, "error": None, "since": now}
            else:
                log.warning("IMAP %s недоступен: %s", host, error)
                if previous is None or previous["up"]:
                    self.imap_hosts[host] = {"up": False, "error": error, "since": now}
                else:
                    previous["error"] = error
        if restored:
            self._restored_pending = max(restored + [self._restored_pending or 0.0])
        report.imap_offline = not up
        return up

    def notify_restored(self) -> None:
        """EN: Micro-alert "mail is back online" with the status of all addresses. If it fails, retry on the next pass.
        RU: Микроалерт «почта снова на связи» со статусом всех адресов. Не ушёл - повтор в следующем проходе.
        """
        if self._restored_pending is None:
            return
        target = self.settings.connection_alerts
        sender = self.telegram if target == "main" else self.ops if target == "ops" else None
        if sender is None:
            self._restored_pending = None
            return
        statuses = [(host, bool(self.imap_hosts.get(host, {}).get("up"))) for host in self.settings.imap_hosts]
        try:
            sender.send(connection_message(statuses, self._restored_pending), silent=True)
        except TelegramError as exc:
            log.warning("сообщение о восстановлении связи не отправлено: %s", exc)
            return
        self._restored_pending = None

    def startup_check(self) -> list[tuple[str, bool]]:
        """EN: 2026-12-24: on startup, log in to each IMAP address in turn with an IMAP_HOST_GAP pause.
           The result is sent as the "jobs-feed started" alert (notify_startup); address statuses go
           into the shared table, so an address that is down now later yields the usual "mail is back online".
        RU: 2026-12-24: при запуске - вход (логин) в каждый адрес IMAP по очереди, с паузой IMAP_HOST_GAP.
           Итог уходит алертом «jobs-feed запущен» (notify_startup); статусы адресов идут в общую таблицу,
           поэтому адрес, который сейчас недоступен, позже даст обычное «почта снова на связи».
        """
        s = self.settings
        statuses: list[tuple[str, bool]] = []
        for index, host in enumerate(s.imap_hosts):
            if index:
                self.sleep(s.imap_host_gap)
            error: str | None = None
            try:
                with self.mailbox_factory(host):
                    pass
            except Exception as exc:  # noqa: BLE001 - timeout, refusal, wrong login: all mean the address is unavailable
                error = f"{type(exc).__name__}: {exc}"
                log.warning("IMAP %s: вход при запуске не удался: %s", host, error)
            now = self.clock()
            self.imap_hosts[host] = {"up": error is None, "error": error, "since": now}
            statuses.append((host, error is None))
        with self._lock:
            self.state["imap"] = {host: dict(info) for host, info in self.imap_hosts.items()}
        self._startup_pending = statuses
        log.info("запуск: вход в IMAP %s", ", ".join(f"{h} {'ok' if ok else 'нет'}" for h, ok in statuses))
        return statuses

    def notify_startup(self) -> None:
        """EN: Alert "jobs-feed started" with the login status of each address. If it fails, retry on the next pass.
        RU: Алерт «jobs-feed запущен» со статусом входа в каждый адрес. Не ушёл - повтор в следующем проходе.
        """
        if self._startup_pending is None:
            return
        target = self.settings.startup_alerts  # 2026-12-24: was connection_alerts · 2026-12-24: было connection_alerts
        sender = self.telegram if target == "main" else self.ops if target == "ops" else None
        if sender is not None:
            filter_up = bool(self.filter_status()["up"]) if self.filter_status else None
            try:
                sender.send(startup_message(self._startup_pending, filter_up), silent=True)
            except TelegramError as exc:
                log.warning("сообщение о запуске не отправлено: %s", exc)
                return
        self._startup_pending = None

    def next_delay(self, report: PassReport | None) -> float:
        """EN: Delay before the next pass: when offline, IMAP_RETRY_DELAY for IMAP_RETRY_ATTEMPTS times, then the normal one.
        RU: Пауза до следующего прохода: нет связи - IMAP_RETRY_ATTEMPTS раз по IMAP_RETRY_DELAY, потом обычная.
        """
        s = self.settings
        if report is not None and report.imap_offline:
            self.offline_streak += 1
            if self.offline_streak <= s.imap_retry_attempts:
                return float(s.imap_retry_delay)
            if self.offline_streak == s.imap_retry_attempts + 1:
                log.warning("IMAP: %d повторов без связи, дальше проверка раз в %d с", s.imap_retry_attempts, s.poll_interval)
            return float(s.poll_interval)
        self.offline_streak = 0
        return float(s.poll_interval)

    # ---------------------------------------------------------------- mail · почта
    def process_mail(self, report: PassReport, host: str) -> None:
        s = self.settings
        report.history = not self.store.history_import_done()
        deleted_ids: list[str] = []
        with self.mailbox_factory(host) as mailbox:
            folders_ready: set[str] = set()
            if report.history:
                # EN: History import: e-mails already in "Processed" (before 1.2.0) go to the DB without alerts.
                #   Only during the import and BEFORE the inbox: otherwise e-mails we moved would be read twice.
                # RU: Исторический импорт: письма, уже лежащие в «Обработано» (до 1.2.0), - в базу без алертов.
                #   Только при импорте и ДО входящих: иначе перенесённые нами письма читались бы повторно.
                for folder in s.imap_cleanup_folders:
                    if folder != s.imap_mailbox and mailbox.folder_exists(folder):
                        self._process_folder(mailbox, folder, report, folders_ready, deleted_ids, inbox=False)
            self._process_folder(mailbox, s.imap_mailbox, report, folders_ready, deleted_ids, inbox=True)
            slot = None if report.history else self._purge_due()
            if slot is not None:
                self._purge_processed(mailbox, report, deleted_ids)
                self.store.set_state(STATE_PURGE, slot.isoformat())
            if s.imap_trash_cleanup and (deleted_ids or not self._trash_checked):
                self._clean_trash(mailbox, report)
        # EN: The flag is set only after a FULL pass over the mail: if the import was interrupted,
        #   the next pass continues it, also without alerts.
        # RU: Отметка ставится только после ПОЛНОГО прохода по почте: если импорт оборвался,
        #   следующий проход продолжит его тоже без алертов.
        if report.history:
            self.store.mark_history_import_done()

    def _process_folder(
        self,
        mailbox: MailboxLike,
        folder: str,
        report: PassReport,
        folders_ready: set[str],
        deleted_ids: list[str],
        *,
        inbox: bool,
    ) -> None:
        s = self.settings
        notify = inbox and not report.history
        uid_validity = mailbox.select(folder)
        uids = mailbox.search_from(s.imap_senders)
        known = self.store.known_emails(folder, uid_validity) if uids else {}
        to_move: dict[str, list[int]] = {}

        def act(uid: int, target: str | None, message_id: str | None) -> None:
            # EN: Moves are batched into one command per folder (12-09: Yandex Mail dropped the session after ~24 MOVEs in a row).
            # RU: Переносы копятся и уходят одной командой на папку (12-09 Яндекс рвал сессию после ~24 MOVE подряд).
            if target and target != DELETE and target != folder:
                to_move.setdefault(target, []).append(uid)

        for uid in uids:
            if uid in known:
                # EN: Already in the DB: the e-mail stayed in the folder (DKIM/foreign sender, or deletion failed).
                # RU: Уже в базе: письмо осталось в папке (DKIM/чужой отправитель или удаление не прошло).
                act(uid, self.destination(known[uid]), None)
                continue

            raw = mailbox.fetch(uid)
            item = self.classify(raw)
            record = EmailRecord(
                mailbox=folder,
                uid_validity=uid_validity,
                uid=uid,
                raw_message=raw,
                source=item.source,
                sender=item.sender,
                subject=item.subject,
                message_id=item.message_id,
            )
            saved = self.store.save_email(
                record,
                item.vacancies,
                parse_status=item.status,
                parse_error=item.error,
                notify=notify,
                notice_data=_notice_data(item.notice),
            )
            report.emails_new += 1
            report.by_status[item.status] = report.by_status.get(item.status, 0) + 1
            report.vacancies_new += len(saved.new_vacancies)
            if not notify:
                report.vacancies_silent += len(saved.new_vacancies)
            elif item.status in MAILING_STATUSES and item.source:
                # EN: «📬» is counted after the filter decides (an e-mail consisting only of stop-word vacancies does not count).
                # RU: «📬» считается после решения фильтра (письмо целиком из стоп-слов - не повод).
                report.mail_items.append((item.source, [stored.id for stored in saved.new_vacancies]))
            log.info(
                "письмо %s uid=%s %s: %s, вакансий %d (новых %d)%s",
                folder,
                uid,
                item.source or "?",
                item.status,
                len(item.vacancies),
                len(saved.new_vacancies),
                f" - {item.error}" if item.error else "",
            )

            target = self.destination(item.status)
            act(uid, target, item.message_id)

            if notify:
                problem = self._problem_line(item, target)
                if problem:
                    report.problems.append(problem)

        for target, target_uids in to_move.items():
            if target not in folders_ready:
                mailbox.ensure_folder(target)
                folders_ready.add(target)
            report.emails_moved += mailbox.move(target_uids, target)

    def _purge_due(self) -> datetime | None:
        """EN: Whether it is time to clean "Processed": this slot's weekly report was sent, PROCESSED_PURGE_DELAY_MIN
           has passed since then, and this slot has not been cleaned yet.
        RU: Пора ли чистить «Обработано»: недельная сводка этого слота отправлена, с тех пор прошло
           PROCESSED_PURGE_DELAY_MIN, а чистки для этого слота ещё не было.
        """
        slot = self._current_slot()
        if slot is None:
            return None
        key = slot.isoformat()
        if self.store.get_state(STATE_VACANCY_REPORT) != key or self.store.get_state(STATE_PURGE) == key:
            return None
        sent_at = float(self.store.get_state(STATE_REPORT_SENT_AT) or slot.timestamp())
        if self.clock() < max(slot.timestamp(), sent_at) + self.settings.purge_delay:
            return None
        return slot

    def _purge_processed(self, mailbox: MailboxLike, report: PassReport, deleted_ids: list[str]) -> None:
        """EN: Delete hh/Avito e-mails from "Processed" that are in the DB (by Message-ID). Other e-mails are left alone.
        RU: Удаляет из «Обработано» письма hh/Avito, которые есть в базе (по Message-ID). Чужие не трогает.
        """
        folder = self.settings.imap_done_folder
        result: dict[str, object] = {"folder": folder, "deleted": 0, "by_source": {}, "kept": 0}
        if mailbox.folder_exists(folder):
            mailbox.select(folder)
            uids = mailbox.search_from(self.settings.imap_senders)
            ids = {uid: mailbox.fetch_message_id(uid) for uid in uids}
            ours = self.store.known_message_ids([value for value in ids.values() if value])
            doomed = [uid for uid, value in ids.items() if value and value in ours]
            by_source: dict[str, int] = {}
            for uid in doomed:
                source = ours[ids[uid]] or "?"  # type: ignore[index]
                by_source[source] = by_source.get(source, 0) + 1
                deleted_ids.append(ids[uid])  # type: ignore[arg-type]
            deleted = mailbox.delete(doomed) if doomed else 0
            report.emails_deleted += deleted
            result.update(deleted=deleted, by_source=by_source, kept=len(uids) - len(doomed))
        log.info("чистка «%s»: удалено %s, оставлено %s", folder, result["deleted"], result["kept"])
        report.purge = result

    def wait_filter(self, report: PassReport) -> None:
        """EN: 2026-12-24: wake the filter process and wait (up to FILTER_WAIT s) until it handles the new vacancies.
           Then count «📬»: an e-mail whose new vacancies were all dropped by stop words is not counted.
        RU: 2026-12-24: будим процесс-фильтр и ждём (до FILTER_WAIT с), пока он разберёт новые вакансии.
           Потом считаем «📬»: письмо, где все новые вакансии отсеяны стоп-словами, не считается.
        """
        new_ids = [vid for _, ids in report.mail_items for vid in ids]
        if new_ids:
            self.filter_kick()
            for _ in range(self.settings.filter_wait):
                if self.store.count_new() == 0:
                    break
                self.sleep(1)
            else:
                if self.settings.filter_wait and self.store.count_new():
                    log.warning("фильтр не успел за %d с: часть вакансий уйдёт в следующем проходе", self.settings.filter_wait)
        states = self.store.alert_states(new_ids) if new_ids else {}
        report.alerts_excluded += sum(1 for vid in new_ids if states.get(vid) == "skipped")
        for source, ids in report.mail_items:
            if ids and all(states.get(vid) == "skipped" for vid in ids):
                continue
            report.new_mail[source] = report.new_mail.get(source, 0) + 1

    def _clean_trash(self, mailbox: MailboxLike, report: PassReport) -> None:
        """EN: Trash folder: delete hh/Avito e-mails whose Message-ID is in our DB (their copy is already stored).
        RU: «Удалённые»: стираем письма hh/Avito, Message-ID которых есть в нашей базе (их копия уже в БД).
        """
        try:
            trash = mailbox.trash_folder()
            if not trash:
                self._trash_checked = True
                return
            mailbox.select(trash, encoded=True)
            uids = mailbox.search_from(self.settings.imap_senders)
            ids = {uid: mailbox.fetch_message_id(uid) for uid in uids}
            ours = self.store.known_message_ids([value for value in ids.values() if value])
            doomed = [uid for uid, value in ids.items() if value and value in ours]
            if doomed:
                report.trash_deleted += mailbox.delete(doomed)
            self._trash_checked = True
        except MailboxError as exc:
            log.warning("чистка «Удалённых» не удалась: %s", exc)

    def _problem_line(self, item: Classified, folder: str | None) -> str | None:
        subject = item.subject or "(без темы)"
        source = item.source or "?"
        if item.status in ("unrecognized", "error"):
            return f"📭 {source}: вакансий не найдено, письмо в «{folder}» — «{subject}» ({item.error})"
        if item.status == "unsupported" and (item.error or "").startswith(UNVERIFIED_PREFIX):
            return f"🛡 {source}: не прошло проверку DKIM, оставлено во входящих — «{subject}»"
        return None

    # ---------------------------------------------------------------- alerts · алерты
    def notify_new_mail(self, report: PassReport) -> None:
        if not (self.settings.new_mail_alerts and report.new_mail):
            return
        try:
            self.telegram.send(new_mail_message(report.new_mail))
        except TelegramError as exc:
            # EN: Not critical: vacancies from these e-mails are queued anyway and go out once Telegram responds.
            # RU: Не критично: вакансии из этих писем всё равно в очереди и уйдут, когда Telegram ответит.
            log.warning("сообщение о новых письмах не отправлено: %s", exc)

    # ---------------------------------------------------------------- weekly (2026-12-24) · неделя
    def _current_slot(self) -> datetime | None:
        weekly = self.settings.weekly_report
        if weekly is None:
            return None
        return last_slot(datetime.fromtimestamp(self.clock(), self.settings.report_tz), weekly)

    def weekly_reports(self, report: PassReport) -> None:
        """EN: Sunday 10:00 (WEEKLY_REPORT): hh notification summary, then the weekly vacancy report (with the stop-words
           link button to a text file underneath, if STOP_WORDS_URL is set). Each part is
           recorded in service_state separately: if Telegram fails midway, the rest goes out on the next pass.
           2026-12-24: there is no separate stop-word alert, only the link button under the report.
        RU: Воскресенье 10:00 (WEEKLY_REPORT): сводка уведомлений hh, затем сводка вакансий за неделю (под ней кнопка-ссылка
           стоп-слов на текстовый файл, если задан STOP_WORDS_URL). Каждая часть
           отмечается в service_state отдельно: если Telegram упал посередине, недостающее уйдёт в следующем проходе.
           2026-12-24: отдельного алерта по стоп-словам нет, только кнопка-ссылка под сводкой.
        """
        slot = self._current_slot()
        if slot is None or report.history:
            return
        key = slot.isoformat()
        if self.store.get_state(STATE_VACANCY_REPORT) is None:
            # EN: First run: no data for the previous week, so the first report comes next Sunday.
            # RU: Первый запуск: за прошлую неделю данных нет - первая сводка в ближайшее воскресенье.
            for state_key in (STATE_NOTICE_REPORT, STATE_VACANCY_REPORT, STATE_PURGE):
                self.store.set_state(state_key, key)
            return
        if self.store.get_state(STATE_VACANCY_REPORT) == key:
            return
        since = slot - timedelta(days=7)
        rows = self.store.week_vacancies(since, slot)
        # EN: Stop-word totals are saved before sending so the file behind the button is ready.
        # RU: Итоги стоп-слов - до отправки, чтобы файл по кнопке уже был готов.
        self.store.set_state(STATE_STOP_WORD_COUNTS, stop_word_counts(stop_word_items(rows), since, slot))
        url = self.settings.stop_words_url
        try:
            if self.store.get_state(STATE_NOTICE_REPORT) != key:
                self.telegram.send(notice_report(self.store.week_notices(since, slot), since, slot))
                self.store.set_state(STATE_NOTICE_REPORT, key)
            messages = vacancy_report(rows, since, slot)
            for index, text in enumerate(messages):
                self.sleep(self.settings.send_gap)
                last = index == len(messages) - 1
                # EN: A plain link button under the last part of the report: the bot does not handle presses.
                # RU: Обычная кнопка-ссылка под последней частью сводки: бот нажатия не обрабатывает.
                self.telegram.send(text, button_text=STOP_WORDS_BUTTON if url and last else None,
                                   button_url=url if last else None)
        except TelegramError as exc:
            log.warning("недельная сводка не отправлена (повтор в следующем проходе): %s", exc)
            return
        self.store.set_state(STATE_VACANCY_REPORT, key)
        self.store.set_state(STATE_REPORT_SENT_AT, str(self.clock()))
        report.weekly_sent = True
        log.info("недельная сводка за %s отправлена", key)

    def stop_words_text(self) -> str:
        """EN: File behind the stop-words button (GET <path from STOP_WORDS_URL>): last week's totals + the current list.
        RU: Файл по кнопке «🚫 Стоп-слова» (GET <путь из STOP_WORDS_URL>): итоги последней недели + действующий список.
        """
        path = self.settings.stop_words_file
        return stop_words_page(self.store.get_state(STATE_STOP_WORD_COUNTS), load_stop_words(path) if path else None,
                               load_allow_words(path))

    def notify_purge(self, report: PassReport) -> None:
        """EN: Alert about the "Processed" cleanup (after the weekly report). If it fails, retry on the next pass.
        RU: Алерт о чистке «Обработано» (после недельной сводки). Не ушёл - повтор в следующем проходе.
        """
        if report.purge is not None:
            purge = report.purge
            self._purge_alert = purge_message(
                str(purge["folder"]), int(purge["deleted"]), dict(purge["by_source"]),  # type: ignore[call-overload, arg-type]
                int(purge["kept"]), report.trash_deleted,  # type: ignore[call-overload]
            )
        if self._purge_alert is None:
            return
        try:
            self.telegram.send(self._purge_alert, silent=True)
        except TelegramError as exc:
            log.warning("сообщение о чистке не отправлено: %s", exc)
            return
        self._purge_alert = None

    def send_notices(self, report: PassReport) -> None:
        """EN: 2026-12-24: hh notifications as separate alerts. The text is built from the e-mail copy in the DB (DKIM
           was checked on receipt). If Telegram does not respond, the notification stays queued until the next pass.
        RU: 2026-12-24: уведомления hh отдельными алертами. Текст собирается из копии письма в БД (DKIM
           проверен при приёме). Telegram не ответил - уведомление остаётся в очереди до следующего прохода.
        """
        enabled = self.settings.hh_notices
        for email_id, raw in self.store.pending_notices():
            notice: Notice | None = None
            if raw is not None:
                try:
                    notice = parse_notice(raw, verify_sender=False)
                except Exception:  # noqa: BLE001
                    log.exception("уведомление hh id=%s не разобралось", email_id)
            if notice is None or notice.kind not in enabled:
                self.store.mark_notice(email_id, "skipped")
                continue
            if report.notices_sent:
                self.sleep(self.settings.send_gap)
            try:
                self.telegram.send(
                    notice_message(notice),
                    button_text=NOTICE_BUTTONS[notice.kind],
                    button_url=notice.url,
                    silent=notice.kind in NOTICE_SILENT,
                )
            except TelegramError as exc:
                log.warning("уведомление hh не отправлено (повтор в следующем проходе): %s", exc)
                return
            self.store.mark_notice(email_id, "sent")
            report.notices_sent += 1

    def select_alerts(self, report: PassReport) -> list[tuple[str, StoredVacancy, bool]]:
        """EN: Merge the queue by title: (title_key, chosen vacancy, whether it is from the priority city).
           Other vacancies with the same title are marked skipped (duplicate title / already sent).
        RU: Склейка очереди по названию: (title_key, выбранная вакансия, из приоритетного города ли).
           Остальные вакансии с тем же названием помечаются skipped («дубль названия»/«уже присылалось»).
        """
        s = self.settings
        pending = self.store.pending_alerts(limit=500)
        if not pending:
            return []
        groups: dict[str, list[StoredVacancy]] = {}
        for item in pending:
            groups.setdefault(item.vacancy.title_key or f"id:{item.id}", []).append(item)
        already = self.store.sent_titles(list(groups), s.title_repeat_days)
        chosen: list[tuple[str, StoredVacancy, bool]] = []
        for key, items in groups.items():
            # EN: min() is stable: on a tie, the vacancy that arrived first wins.
            # RU: min() устойчив: при равенстве берётся вакансия, пришедшая раньше.
            best = min(items, key=lambda item: city_rank(item.vacancy.city, s.priority_city))
            best_priority = city_rank(best.vacancy.city, s.priority_city)[0] == 0
            if key in already and (already[key] or not best_priority):
                ids = [item.id for item in items]
                report.alerts_skipped += self.store.mark_alerts(ids, "skipped", NOTE_REPEAT)
                report.alerts_duplicate += len(ids)
                continue
            others = [item.id for item in items if item is not best]
            if others:
                report.alerts_skipped += self.store.mark_alerts(others, "skipped", f"{NOTE_DUPLICATE}: отправлена id={best.id}")
                report.alerts_duplicate += len(others)
            chosen.append((key, best, best_priority))
        return chosen

    def _sent(self, report: PassReport, key: str, item: StoredVacancy, priority: bool, note: str | None = None) -> None:
        report.alerts_sent += self.store.mark_alerts([item.id], "sent", note)
        self.store.remember_title(key, item.vacancy.title, item.id, item.vacancy.city, priority)

    def send_alerts(self, report: PassReport) -> None:
        """EN: 2026-12-24: each vacancy is a separate message; digests of 10 are gone.
           The queue is the pending vacancies in the DB: at most ALERT_PER_PASS (40) go out per pass with an
           ALERT_SEND_GAP_MS pause (3 s), the rest on the following passes (every 2 min). Vacancies dropped by stop words
           never enter the queue (the filter process has already marked them).
        RU: 2026-12-24: каждая вакансия - отдельным сообщением, сводок «по 10» больше нет.
           Очередь - вакансии в состоянии pending в базе: за проход уходит не больше ALERT_PER_PASS (40) с паузой
           ALERT_SEND_GAP_MS (3 с), остальное - в следующих проходах (каждые 2 мин). Отсеянные стоп-словами в очередь
           не попадают (их уже пометил процесс-фильтр).
        """
        s = self.settings
        chosen = self.select_alerts(report)
        if not chosen:
            return

        batch = chosen[: s.alert_per_pass]
        report.alerts_queued = len(chosen) - len(batch)
        for index, (key, item, priority) in enumerate(batch):
            if index:
                self.sleep(s.send_gap)
            text = vacancy_message(item.vacancy)
            url = button_url(item.vacancy)
            try:
                self.telegram.send(text, button_text=BUTTON_TEXT if url else None, button_url=url)
            except TelegramError as exc:
                if not exc.permanent:
                    # EN: Telegram is temporarily unavailable: the rest of the queue waits for the next pass; the pass is not
                    #   failed, so weekly reports and cleanup are not delayed.
                    # RU: Telegram временно недоступен: остаток очереди ждёт следующего прохода, проход не роняем,
                    #   чтобы недельные сводки и чистка не откладывались.
                    report.alerts_queued = len(chosen) - index
                    report.problems.append(f"✉️ Telegram недоступен, в очереди {report.alerts_queued} вакансий: {exc}")
                    log.warning("вакансии: Telegram недоступен, в очереди %s: %s", report.alerts_queued, exc)
                    return
                # EN: 400: Telegram rejected the text/button. Retry without the button, otherwise skip it so the queue does not get stuck.
                # RU: 400 - Telegram не принял текст/кнопку. Пробуем без кнопки, иначе пропускаем, чтобы не застрять.
                log.warning("vacancy id=%s: %s - повтор без кнопки", item.id, exc)
                try:
                    self.telegram.send(text)
                except TelegramError as again:
                    if not again.permanent:
                        raise
                    report.alerts_skipped += self.store.mark_alerts([item.id], "skipped", f"telegram: {again}"[:200])
                    report.problems.append(f"✉️ вакансия id={item.id} не отправлена: {again}")
                    continue
            self._sent(report, key, item, priority)

    # ---------------------------------------------------------------- pass · проход
    def run_once(self) -> PassReport:
        report = PassReport()
        started = self.clock()
        try:
            if not self._schema_ready:
                self.store.initialize_schema()
                self._schema_ready = True
            report.raw_purged = self.store.purge_expired_raw_emails(self.settings.raw_retention_days)
            hosts = self.check_imap(report)
            for index, host in enumerate(hosts):
                try:
                    self.process_mail(report, host)
                    report.imap_host = host
                    break
                except CONNECTION_ERRORS as exc:
                    # EN: The connection dropped mid-pass: try the next address (processing is idempotent, e-mails are in the DB).
                    # RU: Связь сорвалась посреди работы - следующий адрес (обработка идемпотентна: письма в базе).
                    log.warning("IMAP %s: соединение сорвалось: %s: %s", host, type(exc).__name__, exc)
                    if index == len(hosts) - 1:
                        report.imap_offline = True
                    else:
                        self.sleep(self.settings.imap_host_gap)
            if report.vacancies_silent:
                self.store.remember_history_titles(self.settings.priority_city)
            self.wait_filter(report)
            self.notify_startup()
            self.notify_restored()
            self.notify_new_mail(report)
            self.send_notices(report)
            self.send_alerts(report)
            self.weekly_reports(report)
            self.notify_purge(report)
        except Exception as exc:
            self._finish(started, report, error=f"{type(exc).__name__}: {exc}")
            self._notify_ops(report)
            raise
        self._finish(started, report, error=None)
        self._notify_ops(report)
        return report

    def _finish(self, started: float, report: PassReport, *, error: str | None) -> None:
        with self._lock:
            self.state["passes"] = int(self.state["passes"]) + 1  # type: ignore[arg-type]
            self.state["last_pass_at"] = started
            self.state["last_duration"] = max(0.0, self.clock() - started)
            totals = self.state["totals"]
            for key in totals:  # type: ignore[union-attr]
                totals[key] += int(getattr(report, key))  # type: ignore[index]
            by_status = self.state["emails_by_status"]
            for name, count in report.by_status.items():
                by_status[name] = by_status.get(name, 0) + int(count)  # type: ignore[union-attr]
            self.state["imap_offline"] = report.imap_offline
            self.state["imap"] = {
                host: {"up": info["up"], "error": info["error"], "since": _iso(float(info["since"]))}  # type: ignore[arg-type]
                for host, info in self.imap_hosts.items()
            }
            self.state["last_report"] = {
                "history": report.history,
                "imap_offline": report.imap_offline,
                "imap_host": report.imap_host,
                "emails_new": report.emails_new,
                "emails_moved": report.emails_moved,
                "emails_deleted": report.emails_deleted,
                "trash_deleted": report.trash_deleted,
                "by_status": report.by_status,
                "vacancies_new": report.vacancies_new,
                "alerts_sent": report.alerts_sent,
                "alerts_skipped": report.alerts_skipped,
                "alerts_duplicate": report.alerts_duplicate,
                "alerts_excluded": report.alerts_excluded,
                "notices_sent": report.notices_sent,
                "raw_purged": report.raw_purged,
            }
            if error is None:
                # EN: 2026-12-24: a pass without IMAP connectivity also counts as successful; being offline is no reason
                #   for unhealthy (by design: no alert on connection loss).
                # RU: 2026-12-24: проход без связи с IMAP тоже считается успешным; отсутствие связи не повод
                #   для unhealthy (так задумано: алерта о пропаже связи нет).
                self.state["last_success_at"] = self.clock()
                self.state["last_error"] = None
                self.state["failures_in_row"] = 0
                if report.imap_host:
                    self.state["last_mail_at"] = self.clock()
            else:
                self.state["last_error"] = error
                self.state["failures_in_row"] = int(self.state["failures_in_row"]) + 1  # type: ignore[arg-type]
                self.state["pass_failures"] = int(self.state["pass_failures"]) + 1  # type: ignore[arg-type]
        if report.history and error is None and report.imap_host:
            statuses = ", ".join(f"{name} {count}" for name, count in sorted(report.by_status.items()))
            report.problems.insert(
                0,
                f"📥 исторический импорт: писем {report.emails_new} ({statuses or 'нет'}), "
                f"вакансий {report.vacancies_new}, алертов по ним не будет",
            )

    def _notify_ops(self, report: PassReport) -> None:
        if not report.problems:
            return
        for line in report.problems:
            log.warning("служебное: %s", line)
        if self.ops is None:
            return
        title = "импорт" if report.history else "письма"
        try:
            self.ops.send(ops_message(self.settings.host_label, title, report.problems[:15]))
        except TelegramError as exc:
            log.error("служебный чат недоступен: %s", exc)

    # ---------------------------------------------------------------- status · статус
    def health(self) -> tuple[bool, str]:
        now = self.clock()
        with self._lock:
            last_success = self.state["last_success_at"]
            started = float(self.state["started_at"])  # type: ignore[arg-type]
            last_error = self.state["last_error"]
            offline = bool(self.state["imap_offline"])
        max_age = self.settings.health_max_age
        # EN: 2026-12-24: the filter process has been down for over a minute (restart did not help), so the container
        #   is unhealthy: without the filter, vacancies are not posted to the chat.
        # RU: 2026-12-24: процесс-фильтр лежит дольше минуты (перезапуск не помог) - контейнер нездоров:
        #   без фильтра вакансии не уходят в чат.
        if self.filter_status is not None and not self.filter_status().get("healthy", True):
            return False, "процесс-фильтр стоп-слов не работает"
        if last_success is None:
            if now - started <= max_age:
                return True, "starting"
            return False, f"нет успешного прохода за {int(now - started)} с: {last_error}"
        age = now - float(last_success)  # type: ignore[arg-type]
        if age <= max_age:
            return True, f"ok, последний успешный проход {int(age)} с назад" + (", IMAP без связи" if offline else "")
        return False, f"последний успешный проход {int(age)} с назад: {last_error}"

    def status(self) -> dict[str, object]:
        ok, detail = self.health()
        with self._lock:
            state = dict(self.state)
        for key in ("started_at", "last_pass_at", "last_success_at", "last_mail_at"):
            value = state.get(key)
            if isinstance(value, (int, float)):
                state[key] = _iso(value)
        state["healthy"] = ok
        state["health"] = detail
        if self.filter_status is not None:
            state["filter"] = self.filter_status()
        return state

    def metrics(self) -> str:
        """EN: Metrics in the Prometheus text format (2026-12-10). No secrets or e-mail texts.
        RU: Метрики в текстовом формате Prometheus (2026-12-10). Секретов и текстов писем нет.
        """
        from . import __version__

        ok, _ = self.health()
        with self._lock:
            state = json.loads(json.dumps(self.state, default=str))
        out: list[str] = []

        def metric(name: str, kind: str, help_text: str, samples: list[tuple[dict[str, str], object]]) -> None:
            out.append(f"# HELP {name} {help_text}")
            out.append(f"# TYPE {name} {kind}")
            for labels, value in samples:
                if value is None:
                    continue
                label_text = ",".join(f'{k}="{_label(v)}"' for k, v in sorted(labels.items()))
                out.append(f"{name}{{{label_text}}} {float(value):g}" if label_text else f"{name} {float(value):g}")

        report = state.get("last_report") or {}
        db = state.get("db") or {}
        db_ok = bool(db) and "error" not in db
        metric("jobfeed_build_info", "gauge", "Версия jobs-feed.", [({"version": __version__}, 1)])
        metric("jobfeed_up", "gauge", "1 - сервис здоров (как /health).", [({}, 1 if ok else 0)])
        metric("jobfeed_start_time_seconds", "gauge", "Время старта процесса (unix).", [({}, state.get("started_at"))])
        metric("jobfeed_last_pass_timestamp_seconds", "gauge", "Начало последнего прохода (unix).", [({}, state.get("last_pass_at"))])
        metric("jobfeed_last_success_timestamp_seconds", "gauge", "Конец последнего успешного прохода (unix).",
               [({}, state.get("last_success_at"))])
        metric("jobfeed_last_mail_timestamp_seconds", "gauge", "Конец последнего прохода, прочитавшего почту (unix).",
               [({}, state.get("last_mail_at"))])
        metric("jobfeed_last_pass_duration_seconds", "gauge", "Длительность последнего прохода.", [({}, state.get("last_duration"))])
        metric("jobfeed_passes_total", "counter", "Проходов с момента старта.", [({}, state.get("passes", 0))])
        metric("jobfeed_pass_failures_total", "counter", "Неудачных проходов с момента старта.", [({}, state.get("pass_failures", 0))])
        metric("jobfeed_failures_in_row", "gauge", "Неудачных проходов подряд.", [({}, state.get("failures_in_row", 0))])
        metric("jobfeed_history_import", "gauge", "1 - идёт исторический импорт (алертов нет).", [({}, 1 if report.get("history") else 0)])
        metric("jobfeed_imap_offline", "gauge", "1 - ни один адрес IMAP не отвечает.", [({}, 1 if state.get("imap_offline") else 0)])
        metric("jobfeed_imap_host_up", "gauge", "1 - адрес IMAP отвечает (последняя проверка).",
               [({"host": host}, 1 if info.get("up") else 0) for host, info in sorted((state.get("imap") or {}).items())])
        metric("jobfeed_emails_processed_total", "counter", "Новых писем с момента старта по статусу разбора.",
               [({"status": k}, v) for k, v in sorted((state.get("emails_by_status") or {}).items())])
        totals = state.get("totals") or {}
        for key, help_text in (
            ("emails_moved", "Писем перенесено в папки."),
            ("emails_deleted", "Писем удалено из ящика после сохранения в БД."),
            ("trash_deleted", "Наших писем стёрто из «Удалённых»."),
            ("vacancies_new", "Новых вакансий."),
            ("alerts_sent", "Отправлено алертов в Telegram."),
            ("alerts_skipped", "Алертов пропущено (дубль названия, ошибка отправки)."),
            ("alerts_duplicate", "Вакансий склеено по названию."),
            ("alerts_excluded", "Вакансий отсеяно стоп-словами (процесс-фильтр, новые за проходы)."),
            ("notices_sent", "Отправлено уведомлений hh (просмотры резюме, приглашения, отказы, чат)."),
            ("raw_purged", "Удалено копий писем старше срока хранения."),
        ):
            metric(f"jobfeed_{key}_total", "counter", help_text + " С момента старта.", [({}, totals.get(key, 0))])
        if self.filter_status is not None:
            filter_state = self.filter_status()
            metric("jobfeed_filter_up", "gauge", "1 - процесс-фильтр стоп-слов работает.", [({}, 1 if filter_state.get("up") else 0)])
            metric("jobfeed_filter_restarts_total", "counter", "Перезапусков процесса-фильтра с момента старта.",
                   [({}, filter_state.get("restarts", 0))])
        metric("jobfeed_db_up", "gauge", "1 - статистика из базы получена.", [({}, 1 if db_ok else 0)])
        if db_ok:
            metric("jobfeed_db_emails", "gauge", "Писем в базе по статусу разбора.",
                   [({"status": k}, v) for k, v in sorted((db.get("emails_by_status") or {}).items())]
                   or [({"status": "all"}, db.get("emails"))])
            metric("jobfeed_db_vacancies", "gauge", "Вакансий в базе по источнику.",
                   [({"source": k}, v) for k, v in sorted((db.get("vacancies_by_source") or {}).items())]
                   or [({"source": "all"}, db.get("vacancies"))])
            metric("jobfeed_db_alerts", "gauge", "Вакансий в базе по состоянию алерта (new - ждут фильтра).",
                   [({"state": k}, db.get(f"alerts_{k}")) for k in ("new", "pending", "sent", "skipped")])
            metric("jobfeed_db_titles_sent", "gauge", "Названий, по которым уже был алерт.", [({}, db.get("titles_sent"))])
        return "\n".join(out) + "\n"

    def refresh_db_stats(self) -> None:
        try:
            stats = self.store.stats()
        except Exception as exc:  # noqa: BLE001 - statistics are not critical
            stats = {"error": f"{type(exc).__name__}"}  # type: ignore[dict-item]
        with self._lock:
            self.state["db"] = stats

    def serve_forever(self, stop: threading.Event) -> None:
        # EN: 2026-12-24: on startup, log in to each IMAP address and send the "jobs-feed started" alert (goes out on the first pass).
        # RU: 2026-12-24: при запуске - вход в каждый адрес IMAP и алерт «jobs-feed запущен» (уйдёт в первом проходе).
        try:
            self.startup_check()
        except Exception as exc:  # noqa: BLE001 - the startup check must not affect operation
            log.error("проверка IMAP при запуске не удалась: %s: %s", type(exc).__name__, exc)
        while not stop.is_set():
            report: PassReport | None = None
            try:
                report = self.run_once()
                log.info(
                    "проход: %s, писем %d (удалено %d), вакансий новых %d, отправлено %d, склеено %d, стоп-слова %d, уведомлений hh %d%s",
                    f"IMAP {report.imap_host}" if report.imap_host else "IMAP без связи",
                    report.emails_new,
                    report.emails_deleted,
                    report.vacancies_new,
                    report.alerts_sent,
                    report.alerts_duplicate,
                    report.alerts_excluded,
                    report.notices_sent,
                    " (исторический импорт)" if report.history else "",
                )
            except Exception as exc:  # noqa: BLE001
                log.error("проход не удался: %s: %s", type(exc).__name__, exc)
            self.refresh_db_stats()
            stop.wait(self.next_delay(report))


def _label(value: object) -> str:
    """EN: Escape a Prometheus label value.
    RU: Экранирование значения метки Prometheus.
    """
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def start_status_server(runner: Runner, host: str, port: int) -> ThreadingHTTPServer:
    """EN: GET /health -> 200 ok / 503; GET /status -> JSON; GET /metrics -> Prometheus (2026-12-10). No secrets exposed.
    RU: GET /health -> 200 ok / 503; GET /status -> JSON; GET /metrics -> Prometheus (2026-12-10). Секретов нет.
    """

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                ok, detail = runner.health()
                self._reply(200 if ok else 503, "text/plain; charset=utf-8", detail + "\n")
            elif self.path == "/metrics":
                self._reply(200, "text/plain; version=0.0.4; charset=utf-8", runner.metrics())
            elif runner.settings.stop_words_path and self.path == runner.settings.stop_words_path:
                # EN: 2026-12-24: the file for the stop-words button; only this path is exposed through the reverse proxy.
                # RU: 2026-12-24: файл для кнопки стоп-слов; через обратный прокси наружу открывается только этот путь.
                try:
                    self._reply(200, "text/plain; charset=utf-8", runner.stop_words_text())
                # EN: database unavailable: no details exposed
                # RU: база недоступна - без подробностей наружу
                except Exception as exc:
                    log.warning("stop-words.txt: %s", type(exc).__name__)
                    self._reply(503, "text/plain; charset=utf-8", "временно недоступно\n")
            elif self.path in ("/", "/status"):
                body = json.dumps(runner.status(), ensure_ascii=False, indent=2, default=str)
                self._reply(200, "application/json; charset=utf-8", body + "\n")
            else:
                self._reply(404, "text/plain; charset=utf-8", "not found\n")

        def _reply(self, code: int, content_type: str, body: str) -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - keep healthchecks out of the log
            return

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, name="status", daemon=True).start()
    return server
