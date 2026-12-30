from __future__ import annotations

from collections.abc import Sequence
import unittest

from jobs_feed.models import Vacancy
from jobs_feed.postgres_store import schema_statements
from jobs_feed.postgres_store import (
    HISTORY_IMPORT_NOTE,
    RAW_EMAIL_RETENTION_DAYS,
    EmailRecord,
    PostgresStore,
)

# EN: Tests without a real PostgreSQL: FakeConnection returns predefined results
#   in the order of execute() calls and records the SQL with its parameters.
# RU: Тесты без настоящего PostgreSQL: FakeConnection отдаёт заранее заданные ответы
#   по порядку вызовов execute() и запоминает SQL с параметрами.


class FakeResult:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self._rows.pop(0) if self._rows else None

    def fetchall(self) -> list[tuple[object, ...]]:
        rows, self._rows = self._rows, []
        return rows


class FakeConnection:
    def __init__(self, results: list[list[tuple[object, ...]]] | None = None) -> None:
        self.results = list(results or [])
        self.calls: list[tuple[str, Sequence[object] | None]] = []

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def execute(
        self,
        query: str,
        params: Sequence[object] | None = None,
    ) -> FakeResult:
        self.calls.append((query, params))
        rows = self.results.pop(0) if self.results else []
        return FakeResult(rows)

    def params_of(self, fragment: str) -> list[Sequence[object] | None]:
        return [params for query, params in self.calls if fragment in query]


EMAIL = EmailRecord(
    mailbox="INBOX",
    uid_validity=123,
    uid=7,
    raw_message=b"From: alerts@hh.ru\r\n\r\nraw email",
    source="hh.ru",
    sender="alerts@hh.ru",
    subject="New vacancy",
    message_id="<message@example.test>",
)


def make_vacancy(source_id: str, title: str = "Accountant") -> Vacancy:
    return Vacancy(
        source="hh.ru",
        source_id=source_id,
        title=title,
        company="Example",
        salary=None,
        city="Kazan",
        location=None,
        url=f"https://hh.ru/vacancy/{source_id}",
        link_kind="vacancy",
        email_date=None,
    )


class PostgresStoreTests(unittest.TestCase):
    def test_new_email_reports_new_and_known_vacancies(self) -> None:
        connection = FakeConnection(
            results=[
                [(10,)],  # new e-mail · новое письмо
                [],  # raw e-mail · исходное письмо
                [(20,)],  # vacancy 1 is new · вакансия 1 новая
                [],  # link · связь
                [],  # vacancy 2 already exists (ON CONFLICT) · вакансия 2 уже есть (ON CONFLICT)
                [(21,)],  # lookup of existing vacancy 2 · поиск существующей вакансии 2
                [],  # link · связь
            ]
        )
        store = PostgresStore(lambda: connection)
        first, second = make_vacancy("1"), make_vacancy("2")

        result = store.save_email(EMAIL, [first, second])

        self.assertEqual(result.email_id, 10)
        self.assertTrue(result.email_created)
        self.assertEqual([(v.id, v.vacancy) for v in result.new_vacancies], [(20, first)])
        self.assertEqual([(v.id, v.vacancy) for v in result.known_vacancies], [(21, second)])
        self.assertEqual(connection.params_of("INSERT INTO raw_emails"), [(10, EMAIL.raw_message)])
        # EN: New vacancies wait for the filter process (2026-12-24: new; the filter moves them to pending/skipped).
        # RU: Новые вакансии ждут процесса-фильтра (2026-12-24: new, фильтр переводит в pending/skipped).
        for params in connection.params_of("INSERT INTO vacancies"):
            self.assertEqual(tuple(params[-5:-2]), ("new", None, "new"))  # type: ignore[index]

    def test_history_import_stores_vacancies_as_skipped(self) -> None:
        connection = FakeConnection(results=[[(10,)], [], [(20,)], []])
        store = PostgresStore(lambda: connection)

        result = store.save_email(EMAIL, [make_vacancy("1")], notify=False)

        self.assertEqual(len(result.new_vacancies), 1)
        [params] = connection.params_of("INSERT INTO vacancies")
        self.assertEqual(tuple(params[-5:-2]), ("skipped", HISTORY_IMPORT_NOTE, "skipped"))  # type: ignore[index]

    def test_existing_email_and_vacancy_are_linked_without_reinserting_raw(self) -> None:
        connection = FakeConnection(
            results=[
                [],  # e-mail already exists · письмо уже есть
                [(10,)],  # e-mail lookup · поиск письма
                [],  # status update · обновление статуса
                [],  # removal of old links · очистка старых связей
                [],  # vacancy already exists · вакансия уже есть
                [(20,)],  # vacancy lookup · поиск вакансии
            ]
        )
        store = PostgresStore(lambda: connection)

        result = store.save_email(EMAIL, [make_vacancy("123")])

        self.assertEqual(result.email_id, 10)
        self.assertFalse(result.email_created)
        self.assertEqual(result.new_vacancies, ())
        self.assertEqual([v.id for v in result.known_vacancies], [20])
        self.assertEqual(connection.params_of("INSERT INTO raw_emails"), [])
        self.assertTrue(connection.params_of("ON CONFLICT DO NOTHING"))

    def test_pending_alerts_returns_vacancies_in_order(self) -> None:
        row = (
            20, "hh.ru", "1", "Accountant", "Example", None, "Kazan", None,
            "https://hh.ru/vacancy/1", "vacancy", None,
        )
        connection = FakeConnection(results=[[row]])
        store = PostgresStore(lambda: connection)

        [stored] = store.pending_alerts(limit=5)

        self.assertEqual(stored.id, 20)
        self.assertEqual(stored.vacancy, make_vacancy("1"))
        query, params = connection.calls[0]
        self.assertIn("alert_state = 'pending'", query)
        self.assertIn("ORDER BY id", query)
        self.assertEqual(params, (5,))

    def test_mark_alerts_updates_only_pending(self) -> None:
        connection = FakeConnection(results=[[(20,), (21,)]])
        store = PostgresStore(lambda: connection)

        self.assertEqual(store.mark_alerts([20, 21], "skipped", "city"), 2)

        query, params = connection.calls[0]
        self.assertIn("AND alert_state = %s", query)
        self.assertEqual(params, ("skipped", "city", [20, 21], "pending"))

        # EN: Filter process: new -> pending
        # RU: Процесс-фильтр: new -> pending
        connection = FakeConnection(results=[[(22,)]])
        PostgresStore(lambda: connection).mark_alerts([22], "pending", from_state="new")
        self.assertEqual(connection.calls[0][1], ("pending", None, [22], "new"))

    def test_mark_alerts_validates_input(self) -> None:
        connection = FakeConnection()
        store = PostgresStore(lambda: connection)

        self.assertEqual(store.mark_alerts([], "sent"), 0)
        self.assertEqual(connection.calls, [])
        with self.assertRaises(ValueError):
            store.mark_alerts([1], "pending")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            store.pending_alerts(limit=0)

    def test_raw_email_cleanup_uses_seven_day_retention(self) -> None:
        # EN: 2026-12-24 (1.2.0): 15 -> 7 days
        # RU: 2026-12-24 (1.2.0): 15 -> 7 дней
        connection = FakeConnection(results=[[(1,), (2,)]])
        store = PostgresStore(lambda: connection)

        self.assertEqual(store.purge_expired_raw_emails(), 2)

        query, params = connection.calls[0]
        self.assertIn("DELETE FROM raw_emails", query)
        self.assertEqual(params, (7,))
        self.assertEqual(RAW_EMAIL_RETENTION_DAYS, 7)

    def test_sent_titles_and_remember(self) -> None:
        connection = FakeConnection(results=[[("кассир", True)], [], [("повар",)]])
        store = PostgresStore(lambda: connection)

        self.assertEqual(store.sent_titles(["кассир", "кассир", "", "повар"], 30), {"кассир": True})
        query, params = connection.calls[0]
        self.assertIn("FROM sent_titles", query)
        self.assertEqual(params, (["кассир", "повар"], 30, 30))
        self.assertEqual(store.sent_titles([]), {})

        store.remember_title("кассир", "Кассир", 5, "Казань", True)
        self.assertIn("sent_titles.priority OR EXCLUDED.priority", connection.calls[1][0])
        self.assertEqual(store.remember_history_titles("Казань"), 1)
        self.assertEqual(connection.calls[2][1], ("Казань", HISTORY_IMPORT_NOTE))

    def test_vacancy_insert_carries_title_key(self) -> None:
        connection = FakeConnection(results=[[(1,)], [], [(10,)]])
        store = PostgresStore(lambda: connection)

        store.save_email(EMAIL, [make_vacancy("1", "Кассир «Пятёрочка»")])

        [params] = connection.params_of("INSERT INTO vacancies")
        self.assertEqual(params[-2], "кассир пятерочка")
        # EN: card_text: a manually created vacancy has no card text
        # RU: card_text: у созданной вручную вакансии нет текста карточки
        self.assertIsNone(params[-1])

    def test_notice_queue(self) -> None:
        # EN: 2026-12-24: an hh notice gets notice_state pending (history import - skipped), other e-mails get NULL.
        # RU: 2026-12-24: уведомление hh - notice_state pending (история - skipped), у остальных писем NULL.
        connection = FakeConnection(results=[[(10,)], []])
        store = PostgresStore(lambda: connection)
        store.save_email(EMAIL, parse_status="notice", notice_data='{"kind": "chat"}')
        self.assertEqual(connection.params_of("INSERT INTO email_messages")[0][-4:],  # type: ignore[index]
                         ("notice", None, "pending", '{"kind": "chat"}'))

        connection = FakeConnection(results=[[(11,)], []])
        PostgresStore(lambda: connection).save_email(EMAIL, parse_status="notice", notify=False)
        self.assertEqual(connection.params_of("INSERT INTO email_messages")[0][-2], "skipped")  # type: ignore[index]

        connection = FakeConnection(results=[[(11,)], []])
        PostgresStore(lambda: connection).save_email(EMAIL, parse_status="ignored")
        self.assertIsNone(connection.params_of("INSERT INTO email_messages")[0][-2])  # type: ignore[index]

        connection = FakeConnection(results=[[(10, b"raw"), (12, None)], [(10,)]])
        store = PostgresStore(lambda: connection)
        self.assertEqual(store.pending_notices(), [(10, b"raw"), (12, None)])
        self.assertEqual(store.mark_notice(10, "sent"), 1)
        self.assertEqual(connection.params_of("UPDATE email_messages SET notice_state")[0], ("sent", 10))

    def test_state_and_week_queries(self) -> None:
        # EN: 2026-12-24: service_state for the schedule, the filter queue, source by Message-ID.
        # RU: 2026-12-24: service_state для расписания, очередь фильтра, источник по Message-ID.
        connection = FakeConnection(results=[[], [("x",)], [(5, "avito.ru", "Повар", None, "Победа", "Повар 50 000 ₽")],
                                             [(3,)], [("<a@x>", "avito.ru")]])
        store = PostgresStore(lambda: connection)
        store.set_state("weekly_vacancy_report_slot", "2026-12-27T20:00:00+03:00")
        self.assertEqual(connection.calls[0][1], ("weekly_vacancy_report_slot", "2026-12-27T20:00:00+03:00"))
        self.assertEqual(store.get_state("k"), "x")
        [item] = store.filter_queue()
        self.assertEqual((item.id, item.title, item.card_text), (5, "Повар", "Повар 50 000 ₽"))
        self.assertEqual(store.count_new(), 3)
        self.assertEqual(store.known_message_ids(["<a@x>", "<a@x>"]), {"<a@x>": "avito.ru"})

    def test_rejects_invalid_uid_and_empty_raw_message(self) -> None:
        store = PostgresStore(FakeConnection)

        with self.subTest("invalid UID"):
            with self.assertRaises(ValueError):
                store.save_email(
                    EmailRecord(
                        mailbox="INBOX",
                        uid_validity=0,
                        uid=0,
                        raw_message=b"raw email",
                        source=None,
                        sender=None,
                        subject=None,
                        message_id=None,
                    ),
                    parse_status="error",
                )

        with self.subTest("empty raw message"):
            with self.assertRaises(ValueError):
                store.save_email(
                    EmailRecord(
                        mailbox="INBOX",
                        uid_validity=0,
                        uid=1,
                        raw_message=b"",
                        source=None,
                        sender=None,
                        subject=None,
                        message_id=None,
                    ),
                    parse_status="error",
                )



class SchemaFileTests(unittest.TestCase):
    """EN: 2026-12-24: the real schema.sql (not a mock): a ";" inside a comment split a statement, and a fresh database failed
       with a syntax error at a word from that comment. Every statement must start with SQL, not with a fragment of text.
    RU: 2026-12-24: настоящий schema.sql (не имитация): «;» в комментарии резала команду, и на чистой базе была
       синтаксическая ошибка на слове из этого комментария. Каждая команда должна начинаться с SQL, а не с обрывка текста.
    """

    def test_every_statement_is_sql(self) -> None:
        statements = schema_statements()
        self.assertGreater(len(statements), 10)
        for statement in statements:
            with self.subTest(statement=statement[:60]):
                self.assertRegex(statement, r"^(CREATE|ALTER|DROP|UPDATE|INSERT|DO|COMMENT)\b")
                self.assertNotIn("--", statement)


if __name__ == "__main__":
    unittest.main()


class ReadonlyRoleTests(unittest.TestCase):
    """EN: 2026-12-10: the jobfeed_grafana role gets SELECT only on the allowed tables.
    RU: 2026-12-10: роль jobfeed_grafana получает SELECT только на разрешённые таблицы.
    """

    def test_grants_when_role_exists(self) -> None:
        connection = FakeConnection(results=[[(1,)]])
        store = PostgresStore(lambda: connection)
        self.assertTrue(store.grant_readonly_role())
        grants = [query for query, _ in connection.calls if query.startswith("GRANT")]
        self.assertEqual(len(grants), 2)
        self.assertNotIn("raw_emails", grants[1])
        self.assertIn("vacancies", grants[1])

    def test_no_grants_without_role(self) -> None:
        connection = FakeConnection(results=[[]])
        store = PostgresStore(lambda: connection)
        self.assertFalse(store.grant_readonly_role())
        self.assertFalse([q for q, _ in connection.calls if q.startswith("GRANT")])

    def test_stats_breakdown(self) -> None:
        connection = FakeConnection(
            results=[
                [("parsed", 3), ("ignored", 2)],
                [("hh.ru", 5), ("avito.ru", 1)],
                [("sent", 4), ("skipped", 2)],
            ]
        )
        stats = PostgresStore(lambda: connection).stats()
        self.assertEqual(stats["emails"], 5)
        self.assertEqual(stats["vacancies"], 6)
        self.assertEqual((stats["alerts_pending"], stats["alerts_sent"], stats["alerts_skipped"]), (0, 4, 2))
        self.assertEqual(stats["vacancies_by_source"], {"hh.ru": 5, "avito.ru": 1})
