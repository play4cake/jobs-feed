from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from .models import Source, Vacancy


# EN: 2026-12-24 (1.2.0): 15 -> 7 days; overridden by RAW_RETENTION_DAYS.
# RU: 2026-12-24 (1.2.0): 15 -> 7 дней; переопределяется RAW_RETENTION_DAYS.
RAW_EMAIL_RETENTION_DAYS = 7
# EN: 2026-12-10: read-only role for Grafana (jobs-feed dashboard). The role is created manually in PostgreSQL;
#   if it exists, it is granted SELECT on the tables below at every startup.
#   raw_emails (full original e-mails) is deliberately NOT granted.
# RU: 2026-12-10: роль только для чтения для Grafana (дашборд jobs-feed). Роль создаётся в PostgreSQL вручную;
#   если она есть, при каждом старте выдаём ей SELECT на таблицы ниже.
#   raw_emails (исходные письма целиком) сознательно НЕ выдаём.
READONLY_ROLE = "jobfeed_grafana"
READONLY_TABLES = ("email_messages", "vacancies", "email_vacancies", "service_state", "sent_titles")

log = logging.getLogger("jobs_feed")
ParseStatus = Literal["parsed", "no_vacancies", "unrecognized", "unsupported", "error", "ignored", "notice"]
AlertState = Literal["new", "pending", "sent", "skipped"]
HISTORY_IMPORT_NOTE = "history-import"

_VACANCY_COLUMNS = (
    "id, source, source_id, title, company, salary, city, location, url, link_kind, email_date"
)


class _Result(Protocol):
    def fetchone(self) -> tuple[object, ...] | None: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...


class _Connection(Protocol):
    def __enter__(self) -> _Connection: ...

    def __exit__(self, *exc_info: object) -> object: ...

    def execute(
        self,
        query: str,
        params: Sequence[object] | None = None,
    ) -> _Result: ...


@dataclass(frozen=True, slots=True)
class EmailRecord:
    mailbox: str
    uid_validity: int
    uid: int
    raw_message: bytes
    source: Source | None
    sender: str | None
    subject: str | None
    message_id: str | None


@dataclass(frozen=True, slots=True)
class StoredVacancy:
    id: int
    vacancy: Vacancy


@dataclass(frozen=True, slots=True)
class FilterItem:
    """EN: 2026-12-24: a vacancy in the filter process queue (alert_state = 'new').
    RU: 2026-12-24: вакансия в очереди процесса-фильтра (alert_state = 'new').
    """

    id: int
    source: str
    title: str
    company: str | None
    location: str | None
    card_text: str | None


@dataclass(frozen=True, slots=True)
class ReportVacancy:
    """EN: 2026-12-24: a vacancy for the weekly report.
    RU: 2026-12-24: вакансия для недельной сводки.
    """

    source: str
    source_id: str | None
    title: str
    title_key: str | None
    city: str | None
    location: str | None
    salary: str | None
    alert_state: str
    alert_note: str | None


@dataclass(frozen=True, slots=True)
class SaveResult:
    """EN: Result of save_email(): what in the e-mail is new and what was already in the database.

       new_vacancies: vacancies seen for the first time (queued for alerts as pending,
       or skipped when notify=False). known_vacancies: already in the database,
       no new alert is created for them.
    RU: Итог save_email(): что из письма новое, а что уже было в базе.

       new_vacancies: впервые увиденные вакансии (в очереди алертов как pending,
       либо skipped при notify=False). known_vacancies: уже были в базе,
       новый алерт по ним не создаётся.
    """

    email_id: int
    email_created: bool
    new_vacancies: tuple[StoredVacancy, ...]
    known_vacancies: tuple[StoredVacancy, ...]


def _vacancy_from_row(row: Sequence[object]) -> StoredVacancy:
    (
        vacancy_id,
        source,
        source_id,
        title,
        company,
        salary,
        city,
        location,
        url,
        link_kind,
        email_date,
    ) = row
    return StoredVacancy(
        id=int(vacancy_id),  # type: ignore[arg-type]
        vacancy=Vacancy(
            source=source,  # type: ignore[arg-type]
            source_id=source_id,  # type: ignore[arg-type]
            title=title,  # type: ignore[arg-type]
            company=company,  # type: ignore[arg-type]
            salary=salary,  # type: ignore[arg-type]
            city=city,  # type: ignore[arg-type]
            location=location,  # type: ignore[arg-type]
            url=url,  # type: ignore[arg-type]
            link_kind=link_kind,  # type: ignore[arg-type]
            email_date=email_date,  # type: ignore[arg-type]
        ),
    )


def schema_statements() -> list[str]:
    """EN: Statements from schema.sql. 2026-12-24: "--" comment lines are removed BEFORE splitting on ";" - a semicolon
       inside a comment cut a statement in two and the schema failed to create on an empty database (1.2.0 rollout).
    RU: Команды schema.sql. 2026-12-24: строки-комментарии «--» убираются ДО деления по «;» - точка с запятой
       в комментарии резала команду, и схема на чистой базе не создавалась (выкатка 1.2.0).
    """
    text = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("--")]
    return [statement.strip() for statement in "\n".join(lines).split(";") if statement.strip()]


class PostgresStore:
    def __init__(self, connect: Callable[[], _Connection]) -> None:
        self._connect = connect

    @classmethod
    def from_dsn(cls, dsn: str) -> PostgresStore:
        import psycopg

        return cls(lambda: psycopg.connect(dsn))

    def initialize_schema(self) -> None:
        with self._connect() as connection:
            for statement in schema_statements():
                connection.execute(statement)
        self.grant_readonly_role()

    def grant_readonly_role(self) -> bool:
        """EN: Grant privileges to the read-only role (Grafana) if it exists. Failure does not affect operation.
        RU: Права роли только для чтения (Grafana), если такая роль есть. Ошибка не мешает работе.
        """
        try:
            with self._connect() as connection:
                exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READONLY_ROLE,)).fetchone()
                if not exists:
                    return False
                connection.execute(f'GRANT USAGE ON SCHEMA public TO "{READONLY_ROLE}"')
                connection.execute(f'GRANT SELECT ON {", ".join(READONLY_TABLES)} TO "{READONLY_ROLE}"')
            return True
        except Exception as exc:  # noqa: BLE001 - dashboard privileges are not critical
            log.warning("права для %s не выданы: %s: %s", READONLY_ROLE, type(exc).__name__, exc)
            return False

    def save_email(
        self,
        email: EmailRecord,
        vacancies: Sequence[Vacancy] = (),
        *,
        parse_status: ParseStatus = "parsed",
        parse_error: str | None = None,
        notify: bool = True,
        notice_data: str | None = None,
    ) -> SaveResult:
        """EN: Save the e-mail and its vacancies in a single transaction.

           notify=False means history import: new vacancies are stored
           (for deduplication) but immediately marked skipped, so no alerts are sent.
        RU: Сохраняет письмо и вакансии одной транзакцией.

           notify=False - исторический импорт: новые вакансии попадают в базу
           (для дедупликации), но сразу помечаются skipped и алертов не будет.
        """
        if email.uid_validity < 0 or email.uid < 1:
            raise ValueError("IMAP UIDVALIDITY must be non-negative and UID must be positive")
        if not email.raw_message:
            raise ValueError("raw_message must not be empty")
        if parse_status == "parsed" and not vacancies:
            raise ValueError("parsed emails must contain at least one vacancy")
        if parse_status != "parsed" and vacancies:
            raise ValueError("only parsed emails can contain vacancies")
        # EN: 2026-12-24: hh notifications go to the alert queue (skipped right away during history import).
        # RU: 2026-12-24: уведомление hh - в очередь алертов (при историческом импорте сразу skipped).
        notice_state: AlertState | None = ("pending" if notify else "skipped") if parse_status == "notice" else None

        with self._connect() as connection:
            created = connection.execute(
                """
                INSERT INTO email_messages (
                    mailbox, uid_validity, uid, message_id, source, sender, subject,
                    parse_status, parse_error, notice_state, notice_data
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (mailbox, uid_validity, uid) DO NOTHING
                RETURNING id
                """,
                (
                    email.mailbox,
                    email.uid_validity,
                    email.uid,
                    email.message_id,
                    email.source,
                    email.sender,
                    email.subject,
                    parse_status,
                    parse_error,
                    notice_state,
                    notice_data,
                ),
            ).fetchone()

            email_created = created is not None
            if created is not None:
                email_id = int(created[0])
                connection.execute(
                    """
                    INSERT INTO raw_emails (email_id, raw_content)
                    VALUES (%s, %s)
                    """,
                    (email_id, email.raw_message),
                )
            else:
                existing = connection.execute(
                    """
                    SELECT id
                    FROM email_messages
                    WHERE mailbox = %s AND uid_validity = %s AND uid = %s
                    """,
                    (email.mailbox, email.uid_validity, email.uid),
                ).fetchone()
                if existing is None:
                    raise RuntimeError("Email row disappeared during duplicate lookup")
                email_id = int(existing[0])
                connection.execute(
                    """
                    UPDATE email_messages
                    SET parse_status = %s, parse_error = %s
                    WHERE id = %s
                    """,
                    (parse_status, parse_error, email_id),
                )
                connection.execute(
                    "DELETE FROM email_vacancies WHERE email_id = %s",
                    (email_id,),
                )

            # EN: 2026-12-24: new vacancies wait for the filter process (new), which moves them to pending/skipped.
            # RU: 2026-12-24: новые вакансии ждут процесса-фильтра (new), он переводит их в pending/skipped.
            alert_state: AlertState = "new" if notify else "skipped"
            alert_note = None if notify else HISTORY_IMPORT_NOTE
            new_vacancies: list[StoredVacancy] = []
            known_vacancies: list[StoredVacancy] = []
            for vacancy in vacancies:
                inserted = connection.execute(
                    """
                    INSERT INTO vacancies (
                        dedupe_key, source, source_id, title, company, salary, city,
                        location, url, link_kind, email_date,
                        alert_state, alert_note, alert_changed_at, title_key, card_text
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, CASE WHEN %s::text IN ('new', 'pending') THEN NULL ELSE CURRENT_TIMESTAMP END, %s, %s
                    )
                    ON CONFLICT (dedupe_key) DO NOTHING
                    RETURNING id
                    """,
                    (
                        vacancy.dedupe_key,
                        vacancy.source,
                        vacancy.source_id,
                        vacancy.title,
                        vacancy.company,
                        vacancy.salary,
                        vacancy.city,
                        vacancy.location,
                        vacancy.url,
                        vacancy.link_kind,
                        vacancy.email_date,
                        alert_state,
                        alert_note,
                        alert_state,
                        vacancy.title_key,
                        vacancy.card_text,
                    ),
                ).fetchone()
                if inserted is None:
                    existing_vacancy = connection.execute(
                        "SELECT id FROM vacancies WHERE dedupe_key = %s",
                        (vacancy.dedupe_key,),
                    ).fetchone()
                    if existing_vacancy is None:
                        raise RuntimeError("Vacancy row disappeared during duplicate lookup")
                    vacancy_id = int(existing_vacancy[0])
                    known_vacancies.append(StoredVacancy(vacancy_id, vacancy))
                else:
                    vacancy_id = int(inserted[0])
                    new_vacancies.append(StoredVacancy(vacancy_id, vacancy))

                connection.execute(
                    """
                    INSERT INTO email_vacancies (email_id, vacancy_id)
                    VALUES (%s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    (email_id, vacancy_id),
                )

        return SaveResult(
            email_id=email_id,
            email_created=email_created,
            new_vacancies=tuple(new_vacancies),
            known_vacancies=tuple(known_vacancies),
        )

    def pending_alerts(self, limit: int = 100) -> list[StoredVacancy]:
        """EN: Alert queue: pending vacancies, oldest first.

           The Telegram sender applies filters (city, etc.) and then calls
           mark_alerts(): sent ones become sent, filtered ones become skipped with a reason.
           If sending fails, the vacancy stays pending and goes out on the next pass.
        RU: Очередь алертов: вакансии в pending, старые первыми.

           Отправитель Telegram применяет фильтры (город и т. п.), затем вызывает
           mark_alerts(): отправленные - sent, отсеянные - skipped с причиной.
           Если отправка упала, вакансия остаётся pending и уйдёт в следующий проход.
        """
        if limit < 1:
            raise ValueError("limit must be positive")
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT {_VACANCY_COLUMNS}
                FROM vacancies
                WHERE alert_state = 'pending'
                ORDER BY id
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [_vacancy_from_row(row) for row in rows]

    def mark_alerts(
        self,
        vacancy_ids: Sequence[int],
        state: Literal["pending", "sent", "skipped"],
        note: str | None = None,
        *,
        from_state: Literal["new", "pending"] = "pending",
    ) -> int:
        """EN: Move vacancies from from_state (pending; new for the filter) to state. Return the number changed.
        RU: Переводит вакансии из from_state (pending; у фильтра - new) в state. Возвращает число изменённых.
        """
        if state not in ("pending", "sent", "skipped") or from_state not in ("new", "pending") or state == from_state:
            raise ValueError("state must be 'sent'/'skipped' (or 'pending' from 'new')")
        ids = [int(vacancy_id) for vacancy_id in vacancy_ids]
        if not ids:
            return 0
        with self._connect() as connection:
            updated = connection.execute(
                """
                UPDATE vacancies
                SET alert_state = %s, alert_note = %s, alert_changed_at = CURRENT_TIMESTAMP
                WHERE id = ANY(%s) AND alert_state = %s
                RETURNING id
                """,
                (state, note, ids, from_state),
            ).fetchall()
        return len(updated)

    def history_import_done(self) -> bool:
        """EN: Whether the history import (first pass without alerts) has finished.
        RU: Завершён ли исторический импорт (первый проход без алертов).
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM service_state WHERE key = 'history_import_done'"
            ).fetchone()
        return row is not None

    def mark_history_import_done(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO service_state (key, value)
                VALUES ('history_import_done', CURRENT_TIMESTAMP::text)
                ON CONFLICT (key) DO NOTHING
                """
            )

    def known_emails(self, mailbox: str, uid_validity: int) -> dict[int, ParseStatus]:
        """EN: UIDs of already stored e-mails in the folder -> parse_status.

           Used to avoid re-parsing e-mails that remained in the folder
           (failed the sender check, or the move failed last time).
        RU: UID уже сохранённых писем папки -> parse_status.

           Нужно, чтобы не разбирать заново письма, которые остались в папке
           (непрошедшие проверку отправителя, или перенос не удался в прошлый раз).
        """
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT uid, parse_status
                FROM email_messages
                WHERE mailbox = %s AND uid_validity = %s
                """,
                (mailbox, uid_validity),
            ).fetchall()
        return {int(uid): status for uid, status in rows}  # type: ignore[misc]

    def stats(self) -> dict[str, object]:
        """EN: Counters for the status page and /metrics (2026-12-10: + breakdown by status/source).
        RU: Счётчики для страницы статуса и /metrics (2026-12-10: + разбивка по статусам/источникам).
        """
        with self._connect() as connection:
            emails_by_status = dict(
                connection.execute("SELECT parse_status, count(*) FROM email_messages GROUP BY 1").fetchall()
            )
            vacancies_by_source = dict(
                connection.execute("SELECT source, count(*) FROM vacancies GROUP BY 1").fetchall()
            )
            alerts_by_state = dict(
                connection.execute("SELECT alert_state, count(*) FROM vacancies GROUP BY 1").fetchall()
            )
            titles = connection.execute("SELECT count(*) FROM sent_titles").fetchone()
        return {
            "emails": sum(int(v) for v in emails_by_status.values()),  # type: ignore[arg-type]
            "vacancies": sum(int(v) for v in vacancies_by_source.values()),  # type: ignore[arg-type]
            "alerts_new": int(alerts_by_state.get("new", 0)),  # type: ignore[arg-type]
            "alerts_pending": int(alerts_by_state.get("pending", 0)),  # type: ignore[arg-type]
            "alerts_sent": int(alerts_by_state.get("sent", 0)),  # type: ignore[arg-type]
            "alerts_skipped": int(alerts_by_state.get("skipped", 0)),  # type: ignore[arg-type]
            "emails_by_status": {str(k): int(v) for k, v in emails_by_status.items()},  # type: ignore[arg-type]
            "vacancies_by_source": {str(k): int(v) for k, v in vacancies_by_source.items()},  # type: ignore[arg-type]
            "titles_sent": int(titles[0]) if titles else 0,  # type: ignore[arg-type]
        }

    def purge_expired_raw_emails(self, days: int = RAW_EMAIL_RETENTION_DAYS) -> int:
        """EN: Delete e-mail copies (.eml) older than days days. E-mail metadata, vacancies and dedupe keys are kept.
        RU: Копии писем (.eml) старше days дней. Метаданные писем, вакансии и ключи дублей остаются.
        """
        with self._connect() as connection:
            deleted = connection.execute(
                """
                DELETE FROM raw_emails
                WHERE stored_at < CURRENT_TIMESTAMP - (%s * INTERVAL '1 day')
                RETURNING email_id
                """,
                (days,),
            ).fetchall()
        return len(deleted)

    # ------------------------------------------------------------ hh notifications (2026-12-24) · уведомления hh
    def pending_notices(self, limit: int = 20) -> list[tuple[int, bytes | None]]:
        """EN: hh notification queue: (e-mail id, e-mail copy or None if the copy has already been purged).
        RU: Очередь уведомлений hh: (id письма, копия письма или None, если копию уже вычистили).
        """
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT m.id, r.raw_content
                FROM email_messages m
                LEFT JOIN raw_emails r ON r.email_id = m.id
                WHERE m.notice_state = 'pending'
                ORDER BY m.id
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [(int(row[0]), bytes(row[1]) if row[1] is not None else None) for row in rows]

    def mark_notice(self, email_id: int, state: Literal["sent", "skipped"]) -> int:
        with self._connect() as connection:
            updated = connection.execute(
                """
                UPDATE email_messages SET notice_state = %s
                WHERE id = %s AND notice_state = 'pending'
                RETURNING id
                """,
                (state, email_id),
            ).fetchall()
        return len(updated)

    # ------------------------------------------------------------ titles (1.2.0) · названия
    def sent_titles(self, keys: Sequence[str], repeat_days: int = 0) -> dict[str, bool]:
        """EN: Which titles have already been sent: title_key -> priority (whether a vacancy came from the priority city).
           With repeat_days > 0, only sends within the last repeat_days days count.
        RU: Какие названия уже отправлялись: title_key -> priority (была ли вакансия из приоритетного города).
           repeat_days > 0 - учитываются только отправки за последние repeat_days дней.
        """
        keys = [key for key in dict.fromkeys(keys) if key]
        if not keys:
            return {}
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT title_key, priority
                FROM sent_titles
                WHERE title_key = ANY(%s)
                  AND (%s = 0 OR last_sent_at > CURRENT_TIMESTAMP - (%s * INTERVAL '1 day'))
                """,
                (keys, repeat_days, repeat_days),
            ).fetchall()
        return {str(key): bool(priority) for key, priority in rows}

    def remember_title(self, key: str, title: str, vacancy_id: int, city: str | None, priority: bool) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO sent_titles (title_key, title, vacancy_id, city, priority)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (title_key) DO UPDATE
                SET title = EXCLUDED.title, vacancy_id = EXCLUDED.vacancy_id, city = EXCLUDED.city,
                    priority = sent_titles.priority OR EXCLUDED.priority, last_sent_at = CURRENT_TIMESTAMP
                """,
                (key, title, vacancy_id, city, priority),
            )

    def remember_history_titles(self, priority_city: str | None) -> int:
        """EN: Titles from e-mails without alerts (history import, the old "Processed" folder) are treated as
           already sent: before 1.2.0 alerts went out for them, so they should not be repeated.
        RU: Названия из писем без алертов (исторический импорт, старая папка «Обработано») считаются
           уже присланными: до 1.2.0 по ним уходили алерты, повторять их не нужно.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """
                INSERT INTO sent_titles (title_key, title, vacancy_id, city, priority)
                SELECT DISTINCT ON (title_key) title_key, title, id, city,
                       COALESCE(lower(city) = lower(%s), FALSE)
                FROM vacancies
                WHERE alert_note = %s AND title_key IS NOT NULL AND title_key <> ''
                ORDER BY title_key, id
                ON CONFLICT (title_key) DO NOTHING
                RETURNING title_key
                """,
                (priority_city, HISTORY_IMPORT_NOTE),
            ).fetchall()
        return len(rows)

    def known_message_ids(self, message_ids: Sequence[str]) -> dict[str, str | None]:
        """EN: Which Message-IDs are in the database -> source ("Processed"/"Trash" cleanup deletes only our own e-mails).
        RU: Какие Message-ID есть в базе -> источник (чистка «Обработано»/«Удалённых»: стираем только свои).
        """
        ids = [value for value in dict.fromkeys(message_ids) if value]
        if not ids:
            return {}
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT ON (message_id) message_id, source FROM email_messages WHERE message_id = ANY(%s)",
                (ids,),
            ).fetchall()
        return {str(row[0]): (str(row[1]) if row[1] is not None else None) for row in rows}

    # ------------------------------------------------------------ filter (2026-12-24) · фильтр
    def filter_queue(self, limit: int = 500) -> list[FilterItem]:
        """EN: Vacancies waiting for the filter process (alert_state = 'new'), oldest first.
        RU: Вакансии, ждущие процесса-фильтра (alert_state = 'new'), старые первыми.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, source, title, company, location, card_text
                FROM vacancies
                WHERE alert_state = 'new'
                ORDER BY id
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [FilterItem(int(r[0]), str(r[1]), str(r[2]), r[3], r[4], r[5]) for r in rows]  # type: ignore[arg-type]

    def count_new(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT count(*) FROM vacancies WHERE alert_state = 'new'").fetchone()
        return int(row[0]) if row else 0  # type: ignore[arg-type]

    def alert_states(self, vacancy_ids: Sequence[int]) -> dict[int, str]:
        ids = [int(value) for value in vacancy_ids]
        if not ids:
            return {}
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, alert_state FROM vacancies WHERE id = ANY(%s)", (ids,)
            ).fetchall()
        return {int(row[0]): str(row[1]) for row in rows}  # type: ignore[arg-type]

    # ------------------------------------------------------------ state and reports (2026-12-24) · состояние и отчёты
    def get_state(self, key: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute("SELECT value FROM service_state WHERE key = %s", (key,)).fetchone()
        return str(row[0]) if row else None

    def set_state(self, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO service_state (key, value) VALUES (%s, %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, changed_at = CURRENT_TIMESTAMP
                """,
                (key, value),
            )

    def week_vacancies(self, since: datetime, until: datetime) -> list[ReportVacancy]:
        """EN: Vacancies first seen in [since, until), excluding history import.
        RU: Вакансии, впервые увиденные в [since, until), без исторического импорта.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT source, source_id, title, title_key, city, location, salary, alert_state, alert_note
                FROM vacancies
                WHERE first_seen_at >= %s AND first_seen_at < %s
                  AND alert_note IS DISTINCT FROM %s
                ORDER BY id
                """,
                (since, until, HISTORY_IMPORT_NOTE),
            ).fetchall()
        return [ReportVacancy(*row) for row in rows]  # type: ignore[arg-type]

    def week_notices(self, since: datetime, until: datetime) -> list[tuple[str | None, str | None]]:
        """EN: hh notifications in [since, until): (Message-ID, notice_data JSON), excluding history import.
        RU: Уведомления hh за [since, until): (Message-ID, notice_data JSON), без исторического импорта.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT message_id, notice_data
                FROM email_messages
                WHERE parse_status = 'notice' AND notice_state IN ('pending', 'sent')
                  AND stored_at >= %s AND stored_at < %s
                ORDER BY id
                """,
                (since, until),
            ).fetchall()
        return [(row[0], row[1]) for row in rows]  # type: ignore[misc]

    def check_connection(self) -> bool:
        with self._connect() as connection:
            result = connection.execute("SELECT 1").fetchone()
        return result == (1,)
