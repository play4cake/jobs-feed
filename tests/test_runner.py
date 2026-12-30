"""EN: Main loop against fakes: in-memory mailbox, store and Telegram.
RU: Основной цикл на подделках: почтовый ящик, хранилище и Telegram в памяти.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
import os
from pathlib import Path
import tempfile
import time
import unittest
import zoneinfo

from jobs_feed.config import ConfigError, _report_tz, load_settings
from jobs_feed.filters import (COMPANY_MARK, COMPANY_STOP_WORDS, DEFAULT_STOP_WORDS, PROFESSION_STOP_WORDS, StopWords,
                               WordFilter, load_allow_words, load_stop_words)
from jobs_feed.formatting import notice_message, vacancy_message
from jobs_feed.hh_notices import detect_kind, parse_notice, safe_hh_url
from jobs_feed.imap_client import encode_mailbox_name
from jobs_feed.models import Vacancy
from jobs_feed.filter_service import FilterService
from jobs_feed.postgres_store import EmailRecord, FilterItem, ReportVacancy, SaveResult, StoredVacancy
from jobs_feed.runner import NOTE_DUPLICATE, NOTE_REPEAT, NOTE_STOP_WORD, Runner
from jobs_feed.weekly import last_slot, stop_words_page
from jobs_feed.telegram import TelegramError
from tests.test_email_parser import auth_results, make_email


ENV = {
    "IMAP_HOSTS": "imap.example.test",
    "IMAP_USER": "jobs@example.test",
    "IMAP_PASSWORD": "secret",
    "DATABASE_URL": "postgresql://u:p@db/x",
    "TELEGRAM_BOT_TOKEN": "token",
    "TELEGRAM_CHAT_ID": "-100",
    "ALERT_SEND_GAP_MS": "0",
    # EN: Stop words are disabled in the general tests (they use cashier titles); StopWordTests covers them.
    # RU: Стоп-слова в общих тестах выключены (там вакансии кассиров); их проверяет StopWordTests.
    "STOP_WORDS_FILE": "",
    # EN: Weekly reports and the "Processed" cleanup are tested only in WeeklyTests.
    # RU: Недельные сводки и чистка «Обработано» проверяются только в WeeklyTests.
    "WEEKLY_REPORT": "off",
    "REPORT_TZ": "Europe/Moscow",
    # EN: The city of the saved searches and the priority city (no default city).
    # RU: Город сохранённых поисков и приоритетный город (умолчания нет).
    "DEFAULT_CITY": "Казань",
    "PRIORITY_CITY": "Казань",
}

# EN: Stop words for the matcher tests: word forms, compounds, companies at the start of a word, the longest match.
# RU: Стоп-слова для тестов сопоставления: формы слова, составные, компании с начала слова, самое длинное совпадение.
TEST_STOP_WORDS: tuple[str, ...] = (
    "Автослесарь", "Бухгалтер", "Грузчик", "Кладовщик", "Монтажник", "Монтер", "Мойщик", "Ночной", "Оператор", "Повар",
    "Приемосдатчик", "Продавец", "Рабочий", "Разнорабочий", "Слесарь", "Танцовщица", "Торговый агент",
    "Укладчик-упаковщик", "Упаковщик", "ЧПУ",
) + tuple(COMPANY_MARK + word for word in (
    "Вкусно и точка", "Красное&Белое", "Лента", "МегаФон", "Пятёрочка", "Сбер", "Сбербанк",
))


def with_subject(raw: bytes, subject: str) -> bytes:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    message.replace_header("Subject", subject)
    return message.as_bytes()


def hh_email(*vacancy_ids: int, city_text: str = "") -> bytes:
    rows = "".join(
        f'<tr><td><a href="https://hh.ru/vacancy/{vid}">Бухгалтер {vid}</a></td></tr>'
        f"<tr><td>от 50 000 ₽ за месяц</td></tr><tr><td>Компания {vid}{city_text}</td></tr>"
        for vid in vacancy_ids
    )
    return with_subject(
        make_email("notifications@hh.ru", f'<table class="fullwidth">{rows}</table>'),
        "Анна, подходящие вакансии",
    )


def service_email(subject: str) -> bytes:
    message = EmailMessage()
    message["Authentication-Results"] = auth_results("avito.ru")
    message["From"] = "noreply@avito.ru"
    message["Subject"] = subject
    message["Date"] = "Tue, 08 Dec 2026 10:00:00 +0000"
    message.set_content("text")
    message.add_alternative("<p>Здравствуйте! Мы заметили вход.</p>", subtype="html")
    return message.as_bytes()


def spoofed_email(subject: str = "Подходящие вакансии для резюме") -> bytes:
    raw = make_email(
        "notifications@hh.ru",
        '<a href="https://hh.ru/vacancy/1">Фишинг</a>',
        auth=[auth_results("evil.example", dkim="pass")],
    )
    return with_subject(raw, subject)


class FakeMailbox:
    """EN: In-memory mailbox: folder -> {uid: message}. messages is the INBOX (as in older tests).
    RU: Ящик в памяти: папка -> {uid: письмо}. messages - это INBOX (как раньше в тестах).
    """

    # EN: the "Trash" folder in modified UTF-7, the name as LIST returns it
    # RU: папка «Удаленные» в modified UTF-7, имя как отдаёт LIST
    TRASH = "&BCMENAQwBDsENQQ9BD0ESwQ1-"

    def __init__(self, messages: dict[int, bytes], uid_validity: int = 7) -> None:
        self.boxes: dict[str, dict[int, bytes]] = {"INBOX": dict(messages)}
        self.uid_validity = uid_validity
        self.folders: dict[str, list[int]] = {}
        self.fetched: list[int] = []
        self.deleted: dict[str, list[int]] = {}
        self.moves: list[tuple[str, list[int]]] = []
        self.selected = "INBOX"
        self.trash: str | None = None

    @property
    def messages(self) -> dict[int, bytes]:
        return self.boxes["INBOX"]

    def __enter__(self) -> FakeMailbox:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def select(self, mailbox: str, *, readonly: bool = False, encoded: bool = False) -> int:
        self.selected = mailbox
        self.boxes.setdefault(mailbox, {})
        return self.uid_validity

    def search_from(self, senders: Sequence[str]) -> list[int]:
        return sorted(self.boxes[self.selected])

    def fetch(self, uid: int) -> bytes:
        self.fetched.append(uid)
        return self.boxes[self.selected][uid]

    def fetch_message_id(self, uid: int) -> str | None:
        raw = self.boxes[self.selected][uid]
        return BytesParser(policy=policy.default).parsebytes(raw, headersonly=True).get("Message-ID")

    def folder_exists(self, folder: str) -> bool:
        return folder in self.boxes

    def ensure_folder(self, folder: str) -> None:
        self.folders.setdefault(folder, [])
        self.boxes.setdefault(folder, {})

    def trash_folder(self) -> str | None:
        return self.trash

    def move(self, uids, folder: str) -> int:
        assert folder in self.folders, "папка не создана перед переносом"
        uids = [uids] if isinstance(uids, int) else list(uids)
        self.moves.append((folder, uids))  # 2026-12-24: one command per folder · 2026-12-24: одна команда на папку
        for uid in uids:
            self.folders[folder].append(uid)
            self.boxes[folder][uid] = self.boxes[self.selected].pop(uid)
        return len(uids)

    def delete(self, uids: Sequence[int]) -> int:
        for uid in uids:
            del self.boxes[self.selected][uid]
        self.deleted.setdefault(self.selected, []).extend(uids)
        return len(uids)


class FakeStore:
    def __init__(self) -> None:
        self.emails: dict[tuple[str, int, int], tuple[int, str]] = {}
        self.vacancies: dict[str, dict[str, object]] = {}
        self.history_done = False
        self.schema_calls = 0
        self.titles: dict[str, dict[str, object]] = {}
        self.message_ids: dict[str, str | None] = {}
        self.notices: dict[int, dict[str, object]] = {}
        self.state: dict[str, str] = {}

    def initialize_schema(self) -> None:
        self.schema_calls += 1

    def history_import_done(self) -> bool:
        return self.history_done

    def mark_history_import_done(self) -> None:
        self.history_done = True

    def known_emails(self, mailbox: str, uid_validity: int) -> dict[int, str]:
        return {uid: status for (mb, uv, uid), (_, status) in self.emails.items() if (mb, uv) == (mailbox, uid_validity)}

    def save_email(self, email: EmailRecord, vacancies=(), *, parse_status="parsed", parse_error=None, notify=True,
                   notice_data=None) -> SaveResult:
        key = (email.mailbox, email.uid_validity, email.uid)
        created = key not in self.emails
        email_id = self.emails[key][0] if not created else len(self.emails) + 1
        self.emails[key] = (email_id, parse_status)
        if parse_status == "notice" and created:
            self.notices[email_id] = {"raw": email.raw_message, "state": "pending" if notify else "skipped",
                                      "message_id": email.message_id, "data": notice_data}
        if email.message_id:
            self.message_ids[email.message_id] = email.source
        new, known = [], []
        for vacancy in vacancies:
            row = self.vacancies.get(vacancy.dedupe_key)
            if row is None:
                row = {
                    "id": len(self.vacancies) + 1,
                    "vacancy": vacancy,
                    # EN: 2026-12-24: new ones wait for the filter process (new)
                    # RU: 2026-12-24: новые ждут процесса-фильтра (new)
                    "state": "new" if notify else "skipped",
                    "note": None if notify else "history-import",
                }
                self.vacancies[vacancy.dedupe_key] = row
                new.append(StoredVacancy(int(row["id"]), vacancy))
            else:
                known.append(StoredVacancy(int(row["id"]), vacancy))
        return SaveResult(email_id, created, tuple(new), tuple(known))

    def pending_notices(self, limit: int = 20) -> list[tuple[int, bytes | None]]:
        return [(key, row["raw"]) for key, row in sorted(self.notices.items()) if row["state"] == "pending"][:limit]  # type: ignore[misc]

    def mark_notice(self, email_id: int, state: str) -> int:
        row = self.notices.get(email_id)
        if row is None or row["state"] != "pending":
            return 0
        row["state"] = state
        return 1

    def pending_alerts(self, limit: int = 100) -> list[StoredVacancy]:
        rows = [row for row in self.vacancies.values() if row["state"] == "pending"]
        rows.sort(key=lambda row: row["id"])
        return [StoredVacancy(int(row["id"]), row["vacancy"]) for row in rows[:limit]]  # type: ignore[arg-type]

    def filter_queue(self, limit: int = 500):
        rows = sorted((row for row in self.vacancies.values() if row["state"] == "new"), key=lambda row: row["id"])
        return [FilterItem(int(row["id"]), row["vacancy"].source, row["vacancy"].title, row["vacancy"].company,  # type: ignore[union-attr]
                           row["vacancy"].location, row["vacancy"].card_text) for row in rows[:limit]]  # type: ignore[union-attr]

    def count_new(self) -> int:
        return sum(1 for row in self.vacancies.values() if row["state"] == "new")

    def alert_states(self, vacancy_ids) -> dict[int, str]:
        return {int(row["id"]): str(row["state"]) for row in self.vacancies.values() if row["id"] in vacancy_ids}

    def get_state(self, key: str) -> str | None:
        return self.state.get(key)

    def set_state(self, key: str, value: str) -> None:
        self.state[key] = value

    def week_vacancies(self, since, until):
        # EN: Time is not modelled: all vacancies except the history import.
        # RU: Время не моделируем: все вакансии кроме исторического импорта.
        return [ReportVacancy(row["vacancy"].source, row["vacancy"].source_id, row["vacancy"].title,  # type: ignore[union-attr]
                              row["vacancy"].title_key, row["vacancy"].city, row["vacancy"].location,  # type: ignore[union-attr]
                              row["vacancy"].salary, str(row["state"]), row["note"])  # type: ignore[union-attr, arg-type]
                for row in sorted(self.vacancies.values(), key=lambda row: row["id"]) if row["note"] != "history-import"]

    def week_notices(self, since, until):
        return [(row["message_id"], row["data"]) for _, row in sorted(self.notices.items()) if row["state"] != "skipped"]

    def mark_alerts(self, vacancy_ids, state, note=None, *, from_state="pending") -> int:
        changed = 0
        for row in self.vacancies.values():
            if row["id"] in vacancy_ids and row["state"] == from_state:
                row["state"], row["note"] = state, note
                changed += 1
        return changed

    def purge_expired_raw_emails(self, days: int = 7) -> int:
        self.purge_days = days
        return 0

    def sent_titles(self, keys, repeat_days=0) -> dict[str, bool]:
        return {key: bool(self.titles[key]["priority"]) for key in keys if key in self.titles}

    def remember_title(self, key, title, vacancy_id, city, priority) -> None:
        old = self.titles.get(key)
        self.titles[key] = {"title": title, "id": vacancy_id, "city": city,
                            "priority": bool(priority or (old and old["priority"]))}

    def remember_history_titles(self, priority_city) -> int:
        added = 0
        for row in sorted(self.vacancies.values(), key=lambda row: row["id"]):
            vacancy = row["vacancy"]
            if row["note"] == "history-import" and vacancy.title_key not in self.titles:
                self.titles[vacancy.title_key] = {"title": vacancy.title, "id": row["id"], "city": vacancy.city,
                                                  "priority": (vacancy.city or "").lower() == (priority_city or "").lower()}
                added += 1
        return added

    def known_message_ids(self, message_ids) -> dict[str, str | None]:
        return {value: self.message_ids[value] for value in message_ids if value in self.message_ids}

    def stats(self) -> dict[str, int]:
        return {"emails": len(self.emails)}

    def state_of(self, state: str) -> list[int]:
        return sorted(int(row["id"]) for row in self.vacancies.values() if row["state"] == state)


class FakeTelegram:
    def __init__(self, fail: TelegramError | None = None, fail_times: int = 0) -> None:
        self.sent: list[dict[str, object]] = []
        self.fail = fail
        self.fail_times = fail_times

    def send(self, text: str, *, button_text: str | None = None, button_url: str | None = None, silent: bool = False) -> int:
        if self.fail is not None and self.fail_times > 0:
            self.fail_times -= 1
            raise self.fail
        self.sent.append({"text": text, "button_text": button_text, "button_url": button_url, "silent": silent})
        return len(self.sent)


def make_runner(mailbox: FakeMailbox, store: FakeStore, telegram: FakeTelegram | None = None, ops: FakeTelegram | None = None,
                probe=None, sleeps: list[float] | None = None, clock=None, **env: str):
    settings = load_settings({**ENV, **env})
    telegram = telegram or FakeTelegram()
    ops = ops or FakeTelegram()
    # EN: In tests the filter process runs synchronously, on the main process's "kick".
    # RU: Процесс-фильтр в тестах - синхронно, по «пинку» основного процесса.
    service = FilterService(store, settings.stop_words_file)
    runner = Runner(settings, store, lambda host: mailbox, telegram, ops, probe=probe or (lambda host: None),
                    sleep=(sleeps.append if sleeps is not None else lambda _: None),
                    clock=clock or time.time, filter_kick=service.run_once)
    return runner, telegram, ops


def only_vacancies(telegram: FakeTelegram) -> list[dict[str, object]]:
    """EN: Vacancy messages (excluding the «📬» new-mail message and connectivity messages).
    RU: Сообщения о вакансиях (без «📬» о новых письмах и сообщений о связи).
    """
    return [m for m in telegram.sent if not str(m["text"]).startswith(("📬", "🟢"))]


def avito_email(*cards: tuple[int, str, str], subject: str = "Новые объявления", message_id: str | None = None) -> bytes:
    """EN: Avito cards: (itemId, title, location line).
    RU: Карточки Avito: (itemId, название, строка местоположения).
    """
    rows = "".join(
        f'<tr><td class="item-body"><a href="https://www.avito.ru/autosearch/get/t?itemId={item}&fromEmail=x">{title}</a>'
        f"<p>73 350 ₽</p><p>Сегодня 08:26</p><p>{place}</p></td></tr>"
        for item, title, place in cards
    )
    raw = with_subject(make_email("mailings@avito.ru", f"<table>{rows}</table>"), subject)
    if message_id:
        message = BytesParser(policy=policy.default).parsebytes(raw)
        del message["Message-ID"]
        message["Message-ID"] = message_id
        raw = message.as_bytes()
    return raw


class HistoryImportTests(unittest.TestCase):
    def test_first_pass_imports_without_alerts_and_moves_mail(self) -> None:
        mailbox = FakeMailbox({10: hh_email(1, 2), 11: service_email("Новый вход в профиль"), 12: spoofed_email()})
        store = FakeStore()
        runner, telegram, ops = make_runner(mailbox, store)

        report = runner.run_once()

        self.assertTrue(report.history)
        self.assertTrue(store.history_done)
        self.assertEqual(telegram.sent, [])
        self.assertEqual(store.state_of("skipped"), [1, 2])
        # EN: 2026-12-24: a processed e-mail goes to "Processed" (deleted weekly after the report)
        # RU: 2026-12-24: обработанное письмо - в «Обработано» (удаление раз в неделю после сводки)
        self.assertEqual(mailbox.folders, {"Обработано": [10]})
        self.assertEqual(mailbox.deleted, {})
        # EN: titles from the history count as already sent
        # RU: названия из истории считаются присланными
        self.assertEqual(sorted(store.titles), ["бухгалтер 1", "бухгалтер 2"])
        # EN: a "new sign-in" e-mail is not a mailing (ignored), one failed DKIM: both stay in the inbox
        # RU: «Новый вход» - не рассылка (ignored), DKIM не прошёл - оба остаются во входящих
        self.assertEqual(list(mailbox.messages), [11, 12])
        # EN: The ops chat gets one import summary, no messages for individual e-mails.
        # RU: В служебный чат - одна сводка импорта, без сообщений по отдельным письмам.
        self.assertEqual(len(ops.sent), 1)
        self.assertIn("исторический импорт", str(ops.sent[0]["text"]))

    def test_history_continues_without_alerts_if_first_pass_failed(self) -> None:
        mailbox = FakeMailbox({10: hh_email(1)})
        store = FakeStore()
        runner, telegram, _ = make_runner(mailbox, store)
        original = mailbox.search_from
        mailbox.search_from = lambda senders: (_ for _ in ()).throw(OSError("imap down"))  # type: ignore[assignment]
        # EN: 1.2.0: a dropped connection is not a pass error but an "offline" pass
        # RU: 1.2.0: обрыв связи - не ошибка прохода, а «без связи»
        report = runner.run_once()
        self.assertTrue(report.imap_offline)
        self.assertFalse(store.history_done)

        mailbox.search_from = original  # type: ignore[assignment]
        report = runner.run_once()
        self.assertTrue(report.history)
        self.assertEqual(telegram.sent, [])


class NewMailTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = FakeStore()
        self.store.history_done = True

    def test_new_vacancy_is_sent_once_with_button(self) -> None:
        mailbox = FakeMailbox({20: hh_email(5)})
        runner, telegram, ops = make_runner(mailbox, self.store)

        report = runner.run_once()

        self.assertEqual(report.alerts_sent, 1)
        notice, message = telegram.sent
        self.assertEqual(notice["text"], "📬 <b>Новые письма: 1</b> · hh.ru 1")
        self.assertIn("<b>Бухгалтер 5</b>", str(message["text"]))
        self.assertEqual(message["button_text"], "Открыть")
        self.assertEqual(message["button_url"], "https://hh.ru/vacancy/5")
        self.assertEqual(ops.sent, [])

        # EN: The same listing in the next e-mail: no repeated alert.
        # RU: То же объявление в следующем письме - без повторного алерта.
        mailbox.messages[21] = hh_email(5)
        runner.run_once()
        self.assertEqual(len(only_vacancies(telegram)), 1)
        self.assertEqual(mailbox.folders["Обработано"], [20, 21])
        self.assertEqual(mailbox.messages, {})

    def test_many_new_vacancies_go_one_by_one_through_queue(self) -> None:
        # EN: 2026-12-24: no digests - each vacancy is a separate message, limited per pass, the rest goes on the next pass.
        # RU: 2026-12-24: сводок нет - каждая вакансия отдельным сообщением, лимит за проход, остаток - следующим проходом.
        mailbox = FakeMailbox({30: hh_email(*range(100, 112))})
        runner, telegram, _ = make_runner(mailbox, self.store, ALERT_PER_PASS="5")

        report = runner.run_once()
        self.assertEqual(report.alerts_sent, 5)
        self.assertEqual(report.alerts_queued, 7)
        self.assertEqual(len(only_vacancies(telegram)), 5)
        self.assertTrue(all(m["button_text"] == "Открыть" for m in only_vacancies(telegram)))

        runner.run_once()
        report = runner.run_once()
        self.assertEqual(report.alerts_queued, 0)
        self.assertEqual(len(only_vacancies(telegram)), 12)
        self.assertEqual(len(self.store.state_of("sent")), 12)

    def test_unrecognized_goes_to_failed_folder_and_ops_chat(self) -> None:
        mailbox = FakeMailbox({40: with_subject(make_email("notifications@hh.ru", "<p>Новый дизайн письма</p>"), "Подходящие вакансии")})
        runner, telegram, ops = make_runner(mailbox, self.store)

        runner.run_once()

        self.assertEqual(mailbox.folders["Не разобрано"], [40])
        self.assertEqual(only_vacancies(telegram), [])
        self.assertEqual(len(ops.sent), 1)
        self.assertIn("вакансий не найдено", str(ops.sent[0]["text"]))

    def test_non_alert_mail_is_ignored_and_notices_are_sent(self) -> None:
        # EN: Real-world subjects: ads, correspondence, service e-mails - not vacancy mailings.
        # RU: Реальные темы из ящика: реклама, переписка, служебные - не рассылки вакансий.
        subjects = ["📫 Привязка почты к профилю", "Это популярно 📈", "Вам пришло новое сообщение",
                    "Работодатель не готов пригласить вас на интервью", "🛎 Закажите услугу"]
        mailbox = FakeMailbox({41 + i: with_subject(hh_email(500 + i), subject) for i, subject in enumerate(subjects)})
        runner, telegram, ops = make_runner(mailbox, self.store)

        runner.run_once()
        runner.run_once()

        # EN: 2026-12-24: "new message" (chat) and "not ready to invite" (rejection) are now hh notifications:
        #   copy in the DB, e-mail moved away, one alert each. The other three are still left alone.
        # RU: 2026-12-24: «новое сообщение» (чат) и «не готов пригласить» (отказ) теперь уведомления hh:
        #   копия в БД, письмо перенесено, по алерту на каждое. Остальные три по-прежнему не трогаем.
        self.assertEqual(sorted(mailbox.messages), [41, 42, 45])
        self.assertEqual(mailbox.folders, {"Обработано": [43, 44]})
        self.assertEqual(mailbox.moves, [("Обработано", [43, 44])])  # in a single command · одной командой
        # EN: the second pass does not re-read
        # RU: второй проход не перечитывает
        self.assertEqual(mailbox.fetched, [41, 42, 43, 44, 45])
        self.assertEqual(self.store.vacancies, {})
        self.assertEqual([str(m["text"]).split("\n")[0] for m in telegram.sent],
                         ["💬 <b>Сообщение от работодателя</b>", "✖️ <b>Отказ по отклику</b>"])
        self.assertEqual(ops.sent, [])

    def test_unverified_non_alert_mail_is_ignored_quietly(self) -> None:
        mailbox = FakeMailbox({46: spoofed_email("Подтвердите ваш email")})
        runner, _, ops = make_runner(mailbox, self.store)

        runner.run_once()

        self.assertEqual(list(mailbox.messages), [46])
        self.assertEqual(ops.sent, [])

    def test_alert_subjects_match_real_mailbox(self) -> None:
        settings = load_settings(ENV)
        for subject in ["Анна, подходящие вакансии", "Подходящие вакансии для резюме: «Специалист»",
                        "Новые объявления", "🔎🏬 20 новых объявлений",
                        "Вакансии по подписке: Поиск вакансий", "Подходящие вакансии к резюме: «Оператор»",
                        "💼 Подборка вакансий на основе ваших поисков"]:
            self.assertTrue(settings.alert_subjects.search(subject), subject)
        for subject in ["Вакансия Администратор (удаленно): вам написали из «ЦЕНТР»", "Большие компании ищут людей",
                        "Анна, c днем рождения!", "Новый вход в профиль", "Вы не читаете, а мы ищем 🔍"]:
            self.assertFalse(settings.alert_subjects.search(subject), subject)

    def test_unverified_sender_stays_in_inbox_and_is_reported_once(self) -> None:
        mailbox = FakeMailbox({50: spoofed_email()})
        runner, telegram, ops = make_runner(mailbox, self.store)

        runner.run_once()
        runner.run_once()

        self.assertEqual(list(mailbox.messages), [50])
        self.assertEqual(mailbox.fetched, [50])  # the second pass does not re-read it · второй проход его не перечитывает
        self.assertEqual(telegram.sent, [])
        self.assertEqual(len(ops.sent), 1)
        self.assertIn("DKIM", str(ops.sent[0]["text"]))

    def test_known_mail_left_in_inbox_is_moved_without_refetch(self) -> None:
        mailbox = FakeMailbox({60: hh_email(7)})
        runner, telegram, _ = make_runner(mailbox, self.store)
        mailbox.move = lambda uids, folder: (_ for _ in ()).throw(OSError("connection reset"))  # type: ignore[assignment]
        report = runner.run_once()
        self.assertTrue(report.imap_offline)
        self.assertEqual(list(mailbox.messages), [60])

        del mailbox.move  # back to the class method · обратно к методу класса
        runner.run_once()

        self.assertEqual(mailbox.fetched, [60])
        self.assertEqual(mailbox.folders["Обработано"], [60])
        self.assertEqual(len(only_vacancies(telegram)), 1)

    def test_other_city_is_sent_when_no_priority_city(self) -> None:
        # EN: 1.2.0: FILTER_CITY no longer drops anything - without an option from the priority city the nearest city is sent.
        # RU: 1.2.0: FILTER_CITY больше не отсекает - без варианта из приоритетного города уходит ближайший город.
        vacancy = Vacancy("hh.ru", "9", "Кассир", None, None, "Ульяновск", None, "https://hh.ru/vacancy/9", "vacancy", None)
        self.store.vacancies[vacancy.dedupe_key] = {"id": 1, "vacancy": vacancy, "state": "pending", "note": None}
        runner, telegram, _ = make_runner(FakeMailbox({}), self.store)

        report = runner.run_once()

        self.assertEqual(report.alerts_sent, 1)
        self.assertIn("Ульяновск", str(telegram.sent[0]["text"]))

    def test_telegram_outage_keeps_alert_pending(self) -> None:
        mailbox = FakeMailbox({70: hh_email(8)})
        telegram = FakeTelegram(fail=TelegramError("timeout"), fail_times=1)
        runner, _, _ = make_runner(mailbox, self.store, telegram=telegram)

        # EN: the «📬» new-mail message (not critical) and the vacancy itself
        # RU: «📬» о новых письмах (не критично) и сама вакансия
        telegram.fail_times = 2
        # EN: 2026-12-24: the pass does not fail, the vacancy stays queued
        # RU: 2026-12-24: проход не падает, вакансия остаётся в очереди
        report = runner.run_once()
        self.assertEqual(report.alerts_queued, 1)
        self.assertTrue(any("очереди 1" in line for line in report.problems))
        self.assertEqual(self.store.state_of("pending"), [1])
        ok, _ = runner.health()
        self.assertTrue(ok)  # within HEALTH_MAX_AGE after startup · в пределах HEALTH_MAX_AGE после старта

        runner.run_once()
        self.assertEqual(self.store.state_of("sent"), [1])

    def test_rejected_button_is_retried_without_it(self) -> None:
        mailbox = FakeMailbox({80: hh_email(9)})
        telegram = FakeTelegram(fail=TelegramError("Telegram 400: bad url", permanent=True), fail_times=1)
        runner, _, _ = make_runner(mailbox, self.store, telegram=telegram, NEW_MAIL_ALERTS="0")

        runner.run_once()

        [message] = only_vacancies(telegram)
        self.assertIsNone(message["button_url"])
        self.assertEqual(self.store.state_of("sent"), [1])


class HealthTests(unittest.TestCase):
    def test_health_turns_bad_after_max_age_without_success(self) -> None:
        now = [1000.0]
        settings = load_settings({**ENV, "HEALTH_MAX_AGE": "600"})
        runner = Runner(settings, FakeStore(), lambda host: FakeMailbox({}), FakeTelegram(), clock=lambda: now[0])
        self.assertEqual(runner.health(), (True, "starting"))
        now[0] += 601
        self.assertFalse(runner.health()[0])
        runner.run_once()
        self.assertTrue(runner.health()[0])
        now[0] += 601
        self.assertFalse(runner.health()[0])


class NetworkRetryTests(unittest.TestCase):
    def test_imap_connect_retries_dns_failure(self) -> None:
        import socket
        from unittest import mock
        from jobs_feed import imap_client

        attempts = []

        class FakeIMAP:
            state = "AUTH"
            capabilities = ()

            def login(self, user, password):
                return "OK", [b"ok"]

            def logout(self):
                return "BYE", []

        def factory(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise socket.gaierror(-3, "Try again")
            if len(attempts) == 2:
                raise imap_client.imaplib.IMAP4.abort("command: CAPABILITY => problems with connection")
            return FakeIMAP()

        with mock.patch.object(imap_client.imaplib, "IMAP4_SSL", factory), mock.patch.object(imap_client.time, "sleep"):
            with imap_client.Mailbox("imap.example.test", 993, "u", "p"):
                pass
        self.assertEqual(len(attempts), 3)

    def test_telegram_retries_network_error_once(self) -> None:
        from unittest import mock
        from jobs_feed import telegram as tg

        calls = []

        def call(self, method, payload):
            calls.append(method)
            if len(calls) == 1:
                raise tg._NetworkError("dns")
            return 42

        with mock.patch.object(tg.TelegramClient, "_call", call), mock.patch.object(tg.time, "sleep"):
            self.assertEqual(tg.TelegramClient("t", "c").send("x"), 42)
        self.assertEqual(len(calls), 2)


class HelpersTests(unittest.TestCase):
    def test_mailbox_names_are_modified_utf7(self) -> None:
        # EN: Checked against RFC 3501: Cyrillic -> &...- , "&" -> "&-".
        # RU: Проверено по RFC 3501: кириллица -> &...- , «&» -> «&-».
        self.assertEqual(encode_mailbox_name("INBOX"), "INBOX")
        self.assertEqual(encode_mailbox_name("A&B"), "A&-B")
        self.assertEqual(encode_mailbox_name("Обработано"), "&BB4EMQRABDAEMQQ+BEIEMAQ9BD4-")
        self.assertEqual(encode_mailbox_name("Не разобрано"), "&BB0ENQ- &BEAEMAQ3BD4EMQRABDAEPQQ+-")

    def test_message_escapes_html(self) -> None:
        vacancy = Vacancy(
            "avito.ru", "1", "Повар <шеф> & су-шеф", "ООО «Ромашка»", "65 000 ₽", "Казань", "м. Центральная",
            "https://www.avito.ru/x?itemId=1&a=b", "vacancy", datetime(2026, 12, 9, 17, 40, tzinfo=timezone.utc),
        )
        text = vacancy_message(vacancy)
        self.assertIn("Повар &lt;шеф&gt; &amp; су-шеф", text)
        self.assertIn("📍 Казань · м. Центральная", text)
        self.assertIn("Авито", text)

    def test_config_requires_secrets(self) -> None:
        env = dict(ENV)
        del env["IMAP_PASSWORD"]
        with self.assertRaises(ConfigError):
            load_settings(env)



class MetricsTests(unittest.TestCase):
    """EN: 2026-12-10: /metrics for Prometheus (jobs-feed Grafana dashboard).
    RU: 2026-12-10: /metrics для Prometheus (дашборд Grafana jobs-feed).
    """

    def test_metrics_after_pass(self) -> None:
        from jobs_feed import __version__

        store = FakeStore()
        runner = Runner(load_settings(ENV), store, lambda host: FakeMailbox({}), FakeTelegram(), clock=lambda: 1000.0)
        runner.run_once()
        runner.refresh_db_stats()
        text = runner.metrics()
        self.assertIn(f'jobfeed_build_info{{version="{__version__}"}} 1', text)
        self.assertIn("jobfeed_up 1", text)
        self.assertIn("jobfeed_passes_total 1", text)
        self.assertIn("jobfeed_pass_failures_total 0", text)
        self.assertIn("jobfeed_db_up 1", text)
        self.assertIn("# TYPE jobfeed_vacancies_new_total counter", text)
        self.assertIn('jobfeed_imap_host_up{host="imap.example.test"} 1', text)
        self.assertIn("jobfeed_imap_offline 0", text)
        self.assertTrue(text.endswith("\n"))

    def test_metrics_http_endpoint(self) -> None:
        import urllib.request
        from jobs_feed.runner import start_status_server

        runner = Runner(load_settings(ENV), FakeStore(), lambda host: FakeMailbox({}), FakeTelegram())
        server = start_status_server(runner, "127.0.0.1", 0)
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as response:
                body = response.read().decode()
                self.assertEqual(response.status, 200)
                self.assertIn("text/plain", response.headers["Content-Type"])
            self.assertIn("jobfeed_up ", body)
        finally:
            server.shutdown()
            server.server_close()

    def test_stop_words_file_only_on_secret_path(self) -> None:
        # EN: 2026-12-24: the file for the stop-words button - only at the path from STOP_WORDS_URL, no caching.
        # RU: 2026-12-24: файл для кнопки стоп-слов - только по пути из STOP_WORDS_URL, без кэша.
        import urllib.error
        import urllib.request
        from jobs_feed.runner import start_status_server

        settings = load_settings({**ENV, "STOP_WORDS_FILE": "/nonexistent/stop-words.txt", "STOP_WORDS_URL": "https://jobs.example.test/0123456789abcdef0123/stop-words.txt"})
        self.assertEqual(settings.stop_words_path, "/0123456789abcdef0123/stop-words.txt")
        runner = Runner(settings, FakeStore(), lambda host: FakeMailbox({}), FakeTelegram())
        server = start_status_server(runner, "127.0.0.1", 0)
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with urllib.request.urlopen(base + settings.stop_words_path, timeout=5) as response:
                body = response.read().decode()
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn("  Грузчик\n", body)  # no file - built-in list · файла нет - встроенный список
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(base + "/stop-words.txt", timeout=5)
        finally:
            server.shutdown()
            server.server_close()
        for bad in ("http://jobs.example.test/0123456789abcdef0123/stop-words.txt", "https://jobs.example.test/s.txt",
                    "https://jobs.example.test/0123456789abcdef0123/stop-words.txt?x=1"):
            with self.subTest(url=bad), self.assertRaises(ConfigError):
                load_settings({**ENV, "STOP_WORDS_URL": bad})
        self.assertIsNone(load_settings(ENV).stop_words_url)

    def test_label_escaping(self) -> None:
        from jobs_feed.runner import _label

        self.assertEqual(_label('a"b\\c\nd'), 'a\\"b\\\\c\\nd')


class TitleDedupeTests(unittest.TestCase):
    """EN: 2026-12-24 (1.2.0): one vacancy per title; the priority city first, otherwise the nearest city.
    RU: 2026-12-24 (1.2.0): одна вакансия на название; приоритетный город, иначе ближайший.
    """

    def setUp(self) -> None:
        self.store = FakeStore()
        self.store.history_done = True

    def test_same_title_at_different_addresses_is_sent_once(self) -> None:
        # EN: Real-world case (12-24): the same store manager vacancy x4 at different metro stations of one city.
        # RU: Случай из жизни (12-24): одна и та же вакансия администратора магазина x4 у разных станций метро одного города.
        cards = [(101, "Администратор магазина Пятёрочка", "м. Северная"),
                 (102, "Администратор магазина «Пятерочка»", "м. Южная"),
                 (103, "Администратор магазина Пятёрочка", "м. Речная"),
                 (104, "Продавец-кассир", "м. Центральная")]
        mailbox = FakeMailbox({1: avito_email(*cards)})
        runner, telegram, _ = make_runner(mailbox, self.store)

        report = runner.run_once()

        sent = only_vacancies(telegram)
        self.assertEqual(len(sent), 2)
        self.assertIn("Пятёрочка", str(sent[0]["text"]))
        self.assertIn("Северная", str(sent[0]["text"]))  # the first one to arrive · первая пришедшая
        self.assertEqual(report.alerts_duplicate, 2)
        notes = [row["note"] for row in self.store.vacancies.values() if row["state"] == "skipped"]
        self.assertTrue(all(str(note).startswith(NOTE_DUPLICATE) for note in notes))

        # EN: One pass later, the same title with a new itemId is not repeated.
        # RU: Через проход то же название с новым itemId - не повторяем.
        mailbox.messages[2] = avito_email((105, "администратор магазина пятёрочка", "м. Парковая"))
        runner.run_once()
        self.assertEqual(len(only_vacancies(telegram)), 2)
        self.assertEqual(self.store.vacancies["avito.ru:105"]["note"], NOTE_REPEAT)

    def test_priority_city_wins_over_other_cities(self) -> None:
        mailbox = FakeMailbox({1: avito_email((201, "Кладовщик", "Ульяновск, ул. Мира"),
                                              (202, "Кладовщик", "м. Московская"),
                                              (203, "Кладовщик", "Чебоксары"))})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        [message] = only_vacancies(telegram)
        self.assertIn("Казань", str(message["text"]))
        self.assertEqual(self.store.state_of("sent"), [2])

    def test_nearest_city_when_no_priority_city(self) -> None:
        mailbox = FakeMailbox({1: avito_email((301, "Грузчик", "Пенза"),
                                              (302, "Грузчик", "Ульяновск"),
                                              (303, "Грузчик", "Чебоксары, ул. Ленина"),
                                              (304, "Грузчик", "Москва"))})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        [message] = only_vacancies(telegram)
        self.assertIn("Чебоксары", str(message["text"]))

    def test_no_priority_city_sends_the_first_one(self) -> None:
        mailbox = FakeMailbox({1: avito_email((311, "Грузчик", "Пенза"), (312, "Грузчик", "Чебоксары"))})
        runner, telegram, _ = make_runner(mailbox, self.store, PRIORITY_CITY="", DEFAULT_CITY="")

        runner.run_once()

        [message] = only_vacancies(telegram)
        self.assertIn("Пенза", str(message["text"]))

    def test_priority_city_after_other_city_is_sent_once_more(self) -> None:
        mailbox = FakeMailbox({1: avito_email((401, "Курьер", "Ульяновск"))})
        runner, telegram, _ = make_runner(mailbox, self.store)
        runner.run_once()
        mailbox.messages[2] = avito_email((402, "Курьер", "м. Заречная"))
        runner.run_once()
        mailbox.messages[3] = avito_email((403, "Курьер", "м. Вокзальная"), (404, "Курьер", "Йошкар-Ола"))
        runner.run_once()

        sent = only_vacancies(telegram)
        # EN: Ulyanovsk, then Kazan; after that neither Kazan nor Yoshkar-Ola
        # RU: Ульяновск, потом Казань; дальше ни Казань, ни Йошкар-Ола
        self.assertEqual(len(sent), 2)
        self.assertIn("Ульяновск", str(sent[0]["text"]))
        self.assertIn("Казань", str(sent[1]["text"]))

    def test_old_processed_folder_imported_once_in_history(self) -> None:
        # EN: 2026-12-24: "Processed" is read only during the history import (before the inbox); e-mails stay
        #   there until the weekly cleanup; e-mails we moved there are not read again.
        # RU: 2026-12-24: «Обработано» читается только при историческом импорте (до входящих), письма остаются
        #   там до недельной чистки; перенесённые нами письма повторно не читаются.
        store = FakeStore()
        mailbox = FakeMailbox({})
        mailbox.boxes["Обработано"] = {7: avito_email((500, "повар", "м. Центральная")), 8: hh_email(9)}
        runner, telegram, _ = make_runner(mailbox, store)
        runner.run_once()  # history import · исторический импорт
        mailbox.messages[1] = avito_email((501, "Повар", "м. Заводская"))
        runner.run_once()
        runner.run_once()

        self.assertEqual(sorted(mailbox.boxes["Обработано"]), [1, 7, 8])
        self.assertEqual(mailbox.fetched, [7, 8, 1])
        # EN: the cook vacancy was in the old folder - a new e-mail with the same title is not alerted
        # RU: вакансия повара была в старой папке - новое письмо с тем же названием не алертится
        self.assertEqual(only_vacancies(telegram), [])
        self.assertEqual(store.vacancies["avito.ru:501"]["note"], NOTE_REPEAT)
        self.assertEqual([m["text"] for m in telegram.sent], ["📬 <b>Новые письма: 1</b> · Авито 1"])


class ConnectionTests(unittest.TestCase):
    """EN: 2026-12-24 (1.2.0): three IMAP addresses, sequential checks, retries, recovery micro-alert.
    RU: 2026-12-24 (1.2.0): три адреса IMAP, проверка по очереди, повторы, микроалерт о восстановлении.
    """

    HOSTS = "imap.yandex.ru,imap.ya.ru,imap.yandex.com"

    def setUp(self) -> None:
        self.store = FakeStore()
        self.store.history_done = True
        self.down: set[str] = set()
        self.probed: list[str] = []

    def probe(self, host: str) -> str | None:
        self.probed.append(host)
        return "TimeoutError: timed out" if host in self.down else None

    def make(self, mailbox: FakeMailbox, sleeps: list[float] | None = None, **env: str):
        return make_runner(mailbox, self.store, probe=self.probe, sleeps=sleeps, IMAP_HOSTS=self.HOSTS, **env)

    def test_defaults(self) -> None:
        env = {k: v for k, v in ENV.items() if k != "IMAP_HOSTS"}
        settings = load_settings({**env, "IMAP_HOST": "imap.yandex.ru"})
        self.assertEqual(settings.imap_hosts, ("imap.yandex.ru", "imap.ya.ru", "imap.yandex.com"))
        self.assertEqual((settings.poll_interval, settings.imap_timeout, settings.imap_host_gap), (120, 30, 10.0))
        self.assertEqual((settings.imap_retry_attempts, settings.imap_retry_delay), (5, 60))
        self.assertEqual((settings.raw_retention_days, settings.priority_city, settings.default_city), (7, "Казань", "Казань"))
        env = {k: v for k, v in env.items() if k not in ("DEFAULT_CITY", "PRIORITY_CITY")}
        settings = load_settings({**env, "IMAP_HOST": "imap.yandex.ru"})
        # EN: no default city
        # RU: города по умолчанию нет
        self.assertEqual((settings.priority_city, settings.default_city, settings.extra_cities), (None, None, ()))

    def test_hosts_are_probed_one_by_one_with_gap(self) -> None:
        sleeps: list[float] = []
        runner, _, _ = self.make(FakeMailbox({}), sleeps)

        runner.run_once()

        self.assertEqual(self.probed, ["imap.yandex.ru", "imap.ya.ru", "imap.yandex.com"])
        self.assertEqual(sleeps, [10.0, 10.0])

    def test_all_down_is_quiet_healthy_and_retried(self) -> None:
        self.down = {"imap.yandex.ru", "imap.ya.ru", "imap.yandex.com"}
        mailbox = FakeMailbox({1: hh_email(1)})
        runner, telegram, ops = self.make(mailbox)

        delays = []
        for _ in range(7):
            report = runner.run_once()
            self.assertTrue(report.imap_offline)
            delays.append(runner.next_delay(report))

        self.assertEqual(delays, [60.0] * 5 + [120.0, 120.0])
        self.assertEqual((telegram.sent, ops.sent), ([], []))
        self.assertEqual(mailbox.fetched, [])
        ok, detail = runner.health()
        self.assertTrue(ok)
        self.assertIn("IMAP без связи", detail)

        self.down.clear()
        report = runner.run_once()
        self.assertEqual(runner.next_delay(report), 120.0)
        self.assertEqual(runner.offline_streak, 0)
        restored = [m for m in telegram.sent if str(m["text"]).startswith("🟢")]
        self.assertEqual(len(restored), 1)
        self.assertTrue(restored[0]["silent"])
        for host in ("imap.yandex.ru", "imap.ya.ru", "imap.yandex.com"):
            self.assertIn(f"🟢 <code>{host}</code>", str(restored[0]["text"]))

    def test_one_host_down_no_alert_then_restored_with_status(self) -> None:
        self.down = {"imap.ya.ru"}
        mailbox = FakeMailbox({})
        runner, telegram, _ = self.make(mailbox)

        report = runner.run_once()
        self.assertFalse(report.imap_offline)
        self.assertEqual(report.imap_host, "imap.yandex.ru")
        self.assertEqual(telegram.sent, [])

        self.down = {"imap.yandex.com"}  # ya.ru is back, .com went down · ya.ru вернулся, .com пропал
        runner.run_once()
        [message] = telegram.sent
        self.assertIn("🟢 <code>imap.ya.ru</code>", str(message["text"]))
        self.assertIn("🔴 <code>imap.yandex.com</code>", str(message["text"]))

        runner.run_once()  # no changes - no messages · без изменений - без сообщений
        self.assertEqual(len(telegram.sent), 1)

    def test_connection_alert_can_go_to_ops_or_off(self) -> None:
        for target, expect_main, expect_ops in (("ops", 0, 1), ("off", 0, 0)):
            with self.subTest(target):
                self.down = {"imap.yandex.ru"}
                runner, telegram, ops = self.make(FakeMailbox({}), CONNECTION_ALERTS=target)
                runner.run_once()
                self.down = set()
                runner.run_once()
                self.assertEqual((len(telegram.sent), len(ops.sent)), (expect_main, expect_ops))

    def test_falls_back_to_next_host_when_session_breaks(self) -> None:
        mailbox = FakeMailbox({1: hh_email(3)})
        used: list[str] = []

        def factory(host: str):
            used.append(host)
            if host == "imap.yandex.ru":
                raise TimeoutError("timed out")
            return mailbox

        settings = load_settings({**ENV, "IMAP_HOSTS": self.HOSTS})
        runner = Runner(settings, self.store, factory, FakeTelegram(), probe=self.probe, sleep=lambda _: None)

        report = runner.run_once()

        self.assertEqual(used, ["imap.yandex.ru", "imap.ya.ru"])
        self.assertEqual(report.imap_host, "imap.ya.ru")
        self.assertEqual(mailbox.folders["Обработано"], [1])

    def test_raw_copies_purged_after_seven_days(self) -> None:
        runner, _, _ = self.make(FakeMailbox({}))
        runner.run_once()
        self.assertEqual(self.store.purge_days, 7)


class GeoTests(unittest.TestCase):
    def test_detect_city(self) -> None:
        from jobs_feed.geo import canonical_city, city_rank, detect_city, distance_km

        self.assertEqual(detect_city("Ульяновск, ул. Мира, 5"), "Ульяновск")
        self.assertEqual(detect_city("г. Чебоксары"), "Чебоксары")
        # EN: a region, not the city of Moscow
        # RU: область, а не город Москва
        self.assertIsNone(detect_city("Московская область"))
        self.assertIsNone(detect_city("м. Северная"))
        self.assertIsNone(detect_city("ул. Кирова"))  # not the city of Kirov · не город Киров
        self.assertEqual(detect_city("Ростов-на-Дону, пр. Ворошиловский"), "Ростов-на-Дону")
        self.assertEqual(canonical_city("ОРЕЛ"), "Орёл")
        self.assertLess(distance_km("Чебоксары", "Казань"), distance_km("Ульяновск", "Казань"))
        self.assertEqual(city_rank("Казань", "Казань"), (0, 0.0))
        self.assertEqual(city_rank("Атлантида", "Казань")[0], 2)
        # EN: no priority city - all equal
        # RU: нет приоритетного города - все равны
        self.assertEqual(city_rank("Москва", None), (0, 0.0))

    def test_extra_cities(self) -> None:
        from jobs_feed.geo import city_from_avito_url, city_rank, detect_city, set_extra_cities

        self.addCleanup(set_extra_cities)
        extra = "Зеленодольск=55.847,48.519,Zelenodolsk; Кукмор = 56.186, 50.897 ;"
        runner, _, _ = make_runner(FakeMailbox({}), FakeStore(), EXTRA_CITIES=extra)
        self.assertEqual(runner.settings.extra_cities,
                         (("Зеленодольск", 55.847, 48.519, "zelenodolsk"), ("Кукмор", 56.186, 50.897, None)))
        self.assertEqual(detect_city("г. Зеленодольск, ул. Ленина"), "Зеленодольск")
        self.assertEqual(city_from_avito_url("https://www.avito.ru/zelenodolsk/vakansii/x_1"), "Зеленодольск")
        self.assertLess(city_rank("Зеленодольск", "Казань"), city_rank("Чебоксары", "Казань"))
        # EN: settings without EXTRA_CITIES - back to the built-in table
        # RU: настройки без EXTRA_CITIES - снова только встроенная таблица
        make_runner(FakeMailbox({}), FakeStore())
        self.assertIsNone(detect_city("Зеленодольск"))
        for bad in ("Зеленодольск", "Зеленодольск=55.8", "=55.8,48.5", "Зеленодольск=north,48.5", "Зеленодольск=95,48.5"):
            with self.subTest(value=bad), self.assertRaises(ConfigError):
                load_settings({**ENV, "EXTRA_CITIES": bad})

    def test_avito_city_from_place_and_url(self) -> None:
        from jobs_feed import parse_email

        raw = avito_email((1, "Кассир", "Ульяновск"), (2, "Кассир", "м. Северная"))
        cities = [v.city for v in parse_email(raw, default_city="Казань")]
        self.assertEqual(cities, ["Ульяновск", "Казань"])
        self.assertEqual([v.city for v in parse_email(raw)], ["Ульяновск", None])  # no DEFAULT_CITY · без DEFAULT_CITY
        html = '<td class="item-body"><a href="https://www.avito.ru/penza/vakansii/kassir_8465482792">Кассир</a></td>'
        [vacancy] = parse_email(make_email("mailings@avito.ru", html), default_city="Казань")
        self.assertEqual(vacancy.city, "Пенза")

    def test_hh_city_from_card_text_without_default_city(self) -> None:
        from jobs_feed import parse_email

        [vacancy] = parse_email(hh_email(1, city_text=" · Чебоксары"))
        self.assertEqual(vacancy.city, "Чебоксары")
        [vacancy] = parse_email(hh_email(2))
        self.assertIsNone(vacancy.city)
        [vacancy] = parse_email(hh_email(3, city_text=" · Чебоксары"), default_city="Казань")
        # EN: DEFAULT_CITY comes before the card text
        # RU: DEFAULT_CITY важнее текста карточки
        self.assertEqual(vacancy.city, "Казань")

    def test_title_key(self) -> None:
        from jobs_feed.models import title_key

        self.assertEqual(title_key("Администратор магазина «Пятёрочка»"), "администратор магазина пятерочка")
        self.assertEqual(title_key(" Продавец-кассир "), title_key("продавец кассир"))

    def test_connection_message(self) -> None:
        from jobs_feed.formatting import connection_message

        text = connection_message([("imap.yandex.ru", True), ("imap.ya.ru", False)], 18 * 60)
        self.assertTrue(text.startswith("🟢 <b>Почта снова на связи</b> · не было 18 мин"))
        self.assertIn("<blockquote>🟢 <code>imap.yandex.ru</code>\n🔴 <code>imap.ya.ru</code></blockquote>", text)


class StopWordTests(unittest.TestCase):
    """EN: 2026-12-24: stop words (Avito and hh.ru) in the title or card text; such vacancies are not posted.
       Applied by the filter process (filter_service) using STOP_WORDS_FILE.
    RU: 2026-12-24: стоп-слова (Авито и hh.ru) - в названии или тексте карточки; такие вакансии в чат не идут.
       Применяет процесс-фильтр (filter_service) по файлу STOP_WORDS_FILE.
    """

    REPO_FILE = Path(__file__).resolve().parent.parent / "stop-words.txt"

    def setUp(self) -> None:
        handle = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        handle.write("# тест\n" + "\n".join(TEST_STOP_WORDS) + "\n")
        handle.close()
        self.path = handle.name
        self.addCleanup(os.unlink, self.path)

    def test_file_settings_and_defaults(self) -> None:
        # EN: the file shipped in the image = the default list
        # RU: файл из образа = список по умолчанию
        self.assertEqual(load_stop_words(str(self.REPO_FILE)), DEFAULT_STOP_WORDS)
        self.assertEqual(len(StopWords(DEFAULT_STOP_WORDS)), len(PROFESSION_STOP_WORDS) + len(COMPANY_STOP_WORDS))
        fold = lambda word: word.casefold().replace("ё", "е")
        # EN: both lists are sorted alphabetically (12-24)
        # RU: оба списка по алфавиту (12-24)
        for words in (PROFESSION_STOP_WORDS, COMPANY_STOP_WORDS):
            self.assertEqual(list(words), sorted(words, key=fold))
        env = {key: value for key, value in ENV.items() if key != "STOP_WORDS_FILE"}
        self.assertEqual(load_settings(env).stop_words_file, "/app/stop-words.txt")
        self.assertIsNone(load_settings(ENV).stop_words_file)  # empty = filter disabled · пусто = фильтр выключен
        self.assertEqual(load_stop_words(None), ())
        self.assertEqual(load_stop_words(self.path + ".missing"), DEFAULT_STOP_WORDS)
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("Грузчик  # комментарий\n\nПовар, Кассир\nГрузчик\n")
        self.assertEqual(load_stop_words(self.path), ("Грузчик", "Повар", "Кассир"))
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("Грузчик\n[компании]  # дальше компании\nМТС, Лента\n")
        self.assertEqual(load_stop_words(self.path), ("Грузчик", "=МТС", "=Лента"))

    def test_filter_service_reloads_file_and_moves_queue(self) -> None:
        store = FakeStore()
        store.history_done = True
        mtime = [1.0]
        service = FilterService(store, self.path, mtime=lambda path: mtime[0])
        mailbox = FakeMailbox({1: avito_email((301, "Повар", "м. Заречная"), (302, "Кассир", "м. Заречная"))})
        settings = load_settings({**ENV, "STOP_WORDS_FILE": self.path})
        runner = Runner(settings, store, lambda host: mailbox, FakeTelegram(), sleep=lambda _: None)
        # EN: without the filter, vacancies wait in new and are not sent
        # RU: без фильтра вакансии ждут в new и не уходят
        runner.run_once()
        self.assertEqual(store.state_of("new"), [1, 2])

        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("Кассир\n")
        mtime[0] = 2.0
        self.assertEqual(service.run_once(), (1, 1))
        self.assertEqual(store.vacancies["avito.ru:301"]["state"], "pending")
        self.assertEqual(store.vacancies["avito.ru:302"]["note"], f"{NOTE_STOP_WORD}: Кассир")

    def test_allow_words_beat_stop_words_in_title_only(self) -> None:
        # EN: the allow list (allow-words.txt next to the stop words) is re-read on the fly
        # RU: белый список (allow-words.txt рядом со стоп-словами) перечитывается на лету
        with tempfile.TemporaryDirectory() as folder:
            stop, allow = Path(folder, "stop-words.txt"), Path(folder, "allow-words.txt")
            stop.write_text("Продавец, Печатник, Курьер\n[компании]\nПример\n", encoding="utf-8")
            service = FilterService(FakeStore(), str(stop))
            self.assertEqual(service.words().match("Чат-поддержка Пример (удалённо)"), "Пример")  # no file yet · файла ещё нет
            allow.write_text("# 🏠 удалёнка\nУдалённо, Чат  # комментарий\n", encoding="utf-8")
            words = service.words()
            self.assertEqual(load_allow_words(str(stop)), ("Удалённо", "Чат"))
            for title in ("Чат-поддержка Пример", "Поддержка продавцов (УДАЛЕННАЯ работа)", "Администратор"):
                self.assertIsNone(words.match(title), title)
            self.assertEqual(words.match("Печатник"), "Печатник")  # start of a word only · только с начала слова
            self.assertEqual(words.match("Курьер", "Курьер удалённо, чат"), "Курьер")  # title only · только название
            allow.unlink()
            self.assertEqual(service.words().match("Чат-поддержка Пример"), "Пример")
        self.assertEqual(load_allow_words(None), ())
        self.assertIn("Белый список (1) — слово в названии, важнее стоп-слов:\n  Чат\n", stop_words_page(None, (), ("Чат",)))

    def test_hard_stop_words_beat_allow_words(self) -> None:
        # EN: "!" before a word: the ban is stronger than the allow list
        # RU: "!" перед словом: запрет сильнее белого списка
        words = WordFilter(("Продавец", "!Вахта", "=!Пример", "=Образец"), ("Удалённо", "Чат"))
        self.assertEqual(words.match("Чат-поддержка ПРИМЕР (удалённо)"), "Пример")
        self.assertEqual(words.match("Чат-поддержка (удалённо)", "компания Пример"), "Пример")
        self.assertEqual(words.match("Оператор чата, вахта"), "Вахта")
        self.assertIsNone(words.match("Чат-поддержка Образец, продавец"))
        page = stop_words_page(None, ("!Вахта", "=!Пример"))
        self.assertIn("  Вахта (всегда)\n", page)
        self.assertIn("  Пример (всегда)\n", page)

    def test_word_forms(self) -> None:
        words = StopWords(TEST_STOP_WORDS)
        cases = {
            "Грузчики на склад": "Грузчик",
            "Требуются продавцы-консультанты": "Продавец",
            "Помощник продавца": "Продавец",
            "Ночная смена": "Ночной",
            "Монтёр пути": "Монтер",
            "Электромонтёр": "Монтер",
            "Торговые агенты": "Торговый агент",
            "Слесаря-ремонтники": "Слесарь",
            "Шиномонтажник": "Монтажник",
            "Посудомойщик": "Мойщик",
            "Оператор ЧПУ": "Оператор",
            "Приёмосдатчик груза": "Приемосдатчик",
            "Укладчик-упаковщик": "Укладчик-упаковщик",  # longest match · самое длинное совпадение
            "Разнорабочие на стройку": "Разнорабочий",
            "Автослесарь в сервис": "Автослесарь",
            "Администратор, ПАО Сбербанк": "Сбербанк",
            "Администратор, Сбер": "Сбер",
            "Администратор гипермаркета «Лента»": "Лента",
            "Администратор зала, Вкусно и точка": "Вкусно и точка",
            "Координатор, Красное & Белое": "Красное&Белое",
            "Администратор (Мегафон)": "МегаФон",
            "ТАНЦОВЩИЦЫ": "Танцовщица",
            "Администратор магазина «Пятерочка»": "Пятёрочка",
            "Администратор магазина Пятёрочки": "Пятёрочка",
        }
        for text, word in cases.items():
            with self.subTest(text=text):
                self.assertEqual(words.match(text), word)
        for text in ("Специалист по подбору персонала", "Администратор салона красоты", "Библиотекарь",
                     # EN: company stop word (Lenta) matches only at the start of a word
                     # RU: стоп-слово-компания («Лента») ищется только с начала слова
                     "Администратор, работа с клиентами",
                     "Специалист отдела кадров (почта, документы)"):
            with self.subTest(text=text):
                self.assertIsNone(words.match(text))

    def test_title_or_card_text_is_not_sent_avito_and_hh(self) -> None:
        store = FakeStore()
        store.history_done = True
        cards = [(201, "Грузчики на склад", "м. Северная"),
                 (202, "Администратор магазина", "м. Южная"),
                 (203, "Администратор", "м. Центральная · ночная смена")]
        mailbox = FakeMailbox({1: avito_email(*cards), 2: hh_email(7)})
        runner, telegram, _ = make_runner(mailbox, store, STOP_WORDS_FILE=self.path)

        report = runner.run_once()

        sent = [str(message["text"]) for message in only_vacancies(telegram)]
        self.assertEqual(len(sent), 1)
        self.assertIn("Администратор магазина", sent[0])
        # EN: hh.ru is filtered too: the accountant vacancy is dropped; the hh e-mail is all stop words, so only Avito counts for «📬».
        # RU: hh.ru тоже фильтруется: вакансия бухгалтера отсеяна; письмо hh целиком из стоп-слов, поэтому для «📬» считается только Авито.
        self.assertEqual(report.alerts_excluded, 3)
        self.assertEqual(store.vacancies["hh.ru:7"]["note"], f"{NOTE_STOP_WORD}: Бухгалтер")
        self.assertEqual(report.new_mail, {"avito.ru": 1})
        self.assertEqual(store.vacancies["avito.ru:201"]["note"], f"{NOTE_STOP_WORD}: Грузчик")
        self.assertEqual(store.vacancies["avito.ru:203"]["note"], f"{NOTE_STOP_WORD}: Ночной")
        self.assertNotIn("грузчики на склад", store.titles)
        self.assertEqual(runner.state["totals"]["alerts_excluded"], 3)  # type: ignore[index]
        self.assertIn("jobfeed_alerts_excluded_total 3", runner.metrics())

        # EN: An e-mail consisting only of stop words: neither vacancies nor the «📬» new-mail message.
        # RU: Письмо целиком из стоп-слов: ни вакансий, ни «📬» о новых письмах.
        before = len(telegram.sent)
        mailbox.messages[3] = avito_email((204, "Повар", "м. Парковая"), (205, "Кладовщик", "м. Заречная"))
        runner.run_once()
        self.assertEqual(len(telegram.sent), before)
        self.assertEqual(store.vacancies["avito.ru:204"]["state"], "skipped")


def hh_notice_email(subject: str, html: str, *, dkim: str = "pass", message_id: str | None = None) -> bytes:
    raw = with_subject(make_email("noreply@hh.ru", html, auth=[auth_results("hh.ru", dkim=dkim)]), subject)
    if message_id:
        message = BytesParser(policy=policy.default).parsebytes(raw)
        message["Message-ID"] = message_id
        raw = message.as_bytes()
    return raw


VIEWS_DAILY_HTML = """
<p>Ваше резюме посмотрели 3 работодателя за день</p>
<table>
  <tr><td><a href="https://hh.ru/employer/1?utm_source=email">ООО Ромашка</a></td></tr>
  <tr><td><a href="https://hh.ru/employer/2">X5 Retail</a></td></tr>
  <tr><td><a href="https://hh.ru/employer/3">Магнит</a></td></tr>
</table>
<p><a href="https://hh.ru/applicant/resume_view_history?resume=abc&amp;token=SECRET">Посмотреть всех</a></p>
<p>Отписаться от уведомлений можно в настройках.</p>
"""

INVITE_HTML = """
<p>Здравствуйте! Компания <a href="https://hh.ru/employer/9">Ромашка</a> приглашает вас на собеседование
по вакансии <a href="https://hh.ru/vacancy/123?from=email">Администратор</a>. Ждём вас в понедельник в 10:00.</p>
<p><a href="https://chatik.hh.ru/chat/555?hhtmFrom=email">Перейти в чат</a></p>
"""


class HhNoticeTests(unittest.TestCase):
    """EN: 2026-12-24: hh notifications (resume views, invitations, rejections, chat) as separate alerts.
       No real sample e-mails: the test e-mails are made up from common traits.
    RU: 2026-12-24: уведомления hh (просмотры резюме, приглашения, отказы, чат) - отдельные алерты.
       Образцов писем нет: письма в тестах придуманы по общим признакам.
    """

    def setUp(self) -> None:
        self.store = FakeStore()
        self.store.history_done = True

    def test_detect_kind(self) -> None:
        cases = {
            ("Ваше резюме посмотрели 5 раз за день", ""): "views_daily",
            ("Сводка просмотров резюме", ""): "views_daily",
            ("Ваше резюме посмотрел работодатель", ""): "views",
            ("Ваше резюме просмотрели", "Сводка за день: компании, которые смотрели ваше резюме"): "views_daily",
            ("Приглашение на собеседование", ""): "invite",
            ("Ответ на ваш отклик", "Приглашаем вас на собеседование"): "invite",
            ("Ответ на ваш отклик", "К сожалению, мы не готовы пригласить вас"): "reject",
            ("Отказ по вакансии «Кассир»", ""): "reject",
            ("Новое сообщение от работодателя", ""): "chat",
            ("Приглашаем на вебинар", "Скидки на курсы"): None,
            ("Анна, c днем рождения!", ""): None,
            ("Подборка: посмотрите, что нового", ""): None,
        }
        for (subject, text), kind in cases.items():
            with self.subTest(subject=subject):
                self.assertEqual(detect_kind(subject, text), kind)

    def test_safe_url_strips_tokens_and_foreign_hosts(self) -> None:
        self.assertEqual(safe_hh_url("https://hh.ru/applicant/negotiations?token=SECRET#x"), "https://hh.ru/applicant/negotiations")
        self.assertEqual(safe_hh_url("https://click.hh.ru/r?url=https%3A%2F%2Fhh.ru%2Fvacancy%2F5%3Fa%3D1"), "https://hh.ru/vacancy/5")
        self.assertIsNone(safe_hh_url("https://hh.ru.evil.test/vacancy/1"))
        self.assertIsNone(safe_hh_url("javascript:alert(1)"))

    def test_daily_views_alert(self) -> None:
        mailbox = FakeMailbox({1: hh_notice_email("Ваше резюме просмотрели 3 работодателя", VIEWS_DAILY_HTML)})
        runner, telegram, _ = make_runner(mailbox, self.store)

        report = runner.run_once()

        self.assertEqual(report.notices_sent, 1)
        # EN: no «📬» new-mail message for notifications
        # RU: «📬» о новых письмах по уведомлениям не шлём
        [message] = telegram.sent
        text = str(message["text"])
        self.assertTrue(text.startswith("👀 <b>Резюме посмотрели: 3</b> · за день"))
        self.assertIn("🏢 ООО Ромашка\n🏢 X5 Retail\n🏢 Магнит", text)
        self.assertEqual(message["button_text"], "Кто смотрел")
        # EN: without the token
        # RU: без token
        self.assertEqual(message["button_url"], "https://hh.ru/applicant/resume_view_history")
        self.assertTrue(message["silent"])
        # EN: copy in the DB, e-mail in "Processed"
        # RU: копия в БД, письмо в «Обработано»
        self.assertEqual(mailbox.folders["Обработано"], [1])
        self.assertEqual(self.store.notices[1]["state"], "sent")
        self.assertIn("jobfeed_notices_sent_total 1", runner.metrics())

    def test_invite_alert_with_text_and_chat_button(self) -> None:
        mailbox = FakeMailbox({1: hh_notice_email("Приглашение на вакансию «Администратор»", INVITE_HTML)})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        [message] = telegram.sent
        text = str(message["text"])
        self.assertTrue(text.startswith("🎉 <b>Приглашение от работодателя</b>\n💼 Администратор\n🏢 Ромашка"))
        self.assertIn("<blockquote>Здравствуйте! Компания Ромашка приглашает вас на собеседование", text)
        self.assertEqual(message["button_text"], "Открыть отклик")
        self.assertEqual(message["button_url"], "https://chatik.hh.ru/chat/555")
        self.assertFalse(message["silent"])  # an invitation is not silent · приглашение не беззвучное

    def test_reject_and_chat(self) -> None:
        reject = hh_notice_email(
            "Ответ на ваш отклик",
            '<p>К сожалению, сейчас мы не готовы пригласить вас на вакансию '
            '<a href="https://hh.ru/vacancy/77">Оператор склада</a>. Желаем удачи в поиске!</p>',
        )
        chat = hh_notice_email(
            "Новое сообщение от работодателя",
            '<p><a href="https://hh.ru/employer/5">Ромашка</a></p>'
            '<p>Добрый день! Подскажите, когда вам удобно созвониться по поводу вакансии?</p>'
            '<p><a href="https://chatik.hh.ru/chat/42">Ответить</a></p>',
        )
        mailbox = FakeMailbox({1: reject, 2: chat})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        first, second = telegram.sent
        self.assertTrue(str(first["text"]).startswith("✖️ <b>Отказ по отклику</b>\n💼 Оператор склада"))
        self.assertTrue(first["silent"])
        self.assertEqual(first["button_url"], "https://hh.ru/vacancy/77")
        self.assertTrue(str(second["text"]).startswith("💬 <b>Сообщение от работодателя</b>\n🏢 Ромашка"))
        self.assertIn("Подскажите, когда вам удобно созвониться", str(second["text"]))
        self.assertEqual((second["button_text"], second["button_url"]), ("Открыть чат", "https://chatik.hh.ru/chat/42"))
        self.assertFalse(second["silent"])

    def test_unknown_layout_falls_back_to_subject(self) -> None:
        notice = parse_notice(hh_notice_email("Ваше резюме посмотрел работодатель", "<p>Коротко.</p>"))
        assert notice is not None
        self.assertEqual(notice.kind, "views")
        self.assertEqual(notice.url, "https://hh.ru/applicant/resumes")
        self.assertIn("<i>Ваше резюме посмотрел работодатель</i>", notice_message(notice))

    def test_spoofed_notice_is_not_trusted(self) -> None:
        mailbox = FakeMailbox({1: hh_notice_email("Приглашение на собеседование", INVITE_HTML, dkim="fail")})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        self.assertEqual(telegram.sent, [])
        self.assertIn(1, mailbox.messages)  # the forgery stays in the inbox · подделка остаётся во входящих
        self.assertEqual(self.store.notices, {})

    def test_telegram_down_keeps_notice_in_queue(self) -> None:
        mailbox = FakeMailbox({1: hh_notice_email("Приглашение на собеседование", INVITE_HTML)})
        telegram = FakeTelegram(fail=TelegramError("down"), fail_times=1)
        runner, _, _ = make_runner(mailbox, self.store, telegram=telegram)

        runner.run_once()
        self.assertEqual(self.store.notices[1]["state"], "pending")
        # EN: e-mail in "Processed", the alert waits in the DB
        # RU: письмо в «Обработано», алерт ждёт в БД
        self.assertEqual(mailbox.messages, {})

        runner.run_once()
        self.assertEqual(len(telegram.sent), 1)
        self.assertEqual(self.store.notices[1]["state"], "sent")

    def test_disabled_kind_stays_ignored_and_history_is_silent(self) -> None:
        mailbox = FakeMailbox({1: hh_notice_email("Ваше резюме посмотрел работодатель", "<p>x</p>")})
        runner, telegram, _ = make_runner(mailbox, self.store, HH_NOTICES="invite,chat")
        runner.run_once()
        self.assertEqual(telegram.sent, [])
        # EN: this kind is disabled - the e-mail is left alone as before
        # RU: вид выключен - письмо как раньше не трогаем
        self.assertIn(1, mailbox.messages)

        with self.assertRaises(ConfigError):
            load_settings({**ENV, "HH_NOTICES": "views,likes"})

        # EN: history import: notification stored, no alert
        # RU: исторический импорт: уведомление в базу, без алерта
        store = FakeStore()
        mailbox = FakeMailbox({1: hh_notice_email("Приглашение на собеседование", INVITE_HTML)})
        runner, telegram, _ = make_runner(mailbox, store)
        runner.run_once()
        self.assertEqual(store.notices[1]["state"], "skipped")
        self.assertEqual(telegram.sent, [])


class StartupTests(unittest.TestCase):
    """EN: 2026-12-24: on startup, log in to each IMAP address in turn and send the "jobs-feed started" alert.
    RU: 2026-12-24: при запуске - вход в каждый адрес IMAP по очереди и алерт «jobs-feed запущен».
    """

    HOSTS = "imap.yandex.ru,imap.ya.ru,imap.yandex.com"

    def test_login_everywhere_and_alert(self) -> None:
        logins: list[str] = []

        def factory(host: str) -> FakeMailbox:
            logins.append(host)
            if host == "imap.yandex.com":
                raise TimeoutError("timed out")
            return FakeMailbox({})

        telegram, sleeps = FakeTelegram(), []
        runner = Runner(load_settings({**ENV, "IMAP_HOSTS": self.HOSTS}), FakeStore(), factory, telegram,
                        sleep=sleeps.append, filter_status=lambda: {"up": True, "healthy": True, "restarts": 0})

        statuses = runner.startup_check()
        runner.notify_startup()
        runner.notify_startup()  # not sent a second time · второй раз не шлёт

        self.assertEqual(logins, ["imap.yandex.ru", "imap.ya.ru", "imap.yandex.com"])
        self.assertEqual(sleeps, [10.0, 10.0])  # sequentially, not concurrently · по очереди, не одновременно
        self.assertEqual(statuses, [("imap.yandex.ru", True), ("imap.ya.ru", True), ("imap.yandex.com", False)])
        [message] = telegram.sent
        text = str(message["text"])
        self.assertTrue(text.startswith("🚀 <b>jobs-feed запущен</b> · почта 2/3\n<blockquote>🟢 <code>imap.yandex.ru</code>"))
        self.assertIn("🔴 <code>imap.yandex.com</code>\n🟢 фильтр стоп-слов</blockquote>", text)
        self.assertTrue(message["silent"])

    def test_filter_down_makes_container_unhealthy(self) -> None:
        status = {"up": False, "healthy": False, "restarts": 3}
        runner = Runner(load_settings(ENV), FakeStore(), lambda host: FakeMailbox({}), FakeTelegram(),
                        filter_status=lambda: status)
        self.assertEqual(runner.health(), (False, "процесс-фильтр стоп-слов не работает"))
        self.assertIn("jobfeed_filter_restarts_total 3", runner.metrics())
        status.update(healthy=True)
        self.assertTrue(runner.health()[0])


class WeeklyTests(unittest.TestCase):
    """EN: 2026-12-24: Sunday 10:00 - hh summary, then the vacancy report; at 12:00 - "Processed" cleanup.
    RU: 2026-12-24: воскресенье 10:00 - сводка hh, потом сводка вакансий; в 12:00 - чистка «Обработано».
    """

    REPO_FILE = Path(__file__).resolve().parent.parent / "stop-words.txt"

    def setUp(self) -> None:
        self.store = FakeStore()
        self.store.history_done = True
        self.tz = load_settings(ENV).report_tz
        self.assertEqual(str(self.tz), "Europe/Moscow")

    def at(self, *args: int) -> float:
        return datetime(*args, tzinfo=self.tz).timestamp()

    def test_last_slot_and_settings(self) -> None:
        weekly = (6, 10, 0)
        prev, this = datetime(2026, 12, 20, 10, 0, tzinfo=self.tz), datetime(2026, 12, 27, 10, 0, tzinfo=self.tz)
        self.assertEqual(last_slot(datetime(2026, 12, 24, 12, 0, tzinfo=self.tz), weekly), prev)
        self.assertEqual(last_slot(datetime(2026, 12, 27, 9, 59, tzinfo=self.tz), weekly), prev)
        self.assertEqual(last_slot(this, weekly), this)
        env = {key: value for key, value in ENV.items() if key != "WEEKLY_REPORT"}
        # EN: default: Sunday 10:00
        # RU: по умолчанию воскресенье 10:00
        self.assertEqual(load_settings(env).weekly_report, weekly)
        self.assertEqual(load_settings(env).purge_delay, 7200)  # cleanup at 12:00 · чистка в 12:00
        with self.assertRaises(ConfigError):
            load_settings({**ENV, "WEEKLY_REPORT": "sunday"})

    def test_report_time_zone(self) -> None:
        # EN: REPORT_TZ, otherwise TZ, otherwise /etc/localtime (Podman --tz sets only that file), otherwise UTC.
        # RU: REPORT_TZ, иначе TZ, иначе /etc/localtime (Podman --tz задаёт только этот файл), иначе UTC.
        missing = "/nonexistent/localtime"
        self.assertEqual(str(_report_tz({"REPORT_TZ": "Europe/Moscow", "TZ": "Asia/Tokyo"}, missing)), "Europe/Moscow")
        self.assertEqual(str(_report_tz({"TZ": "Asia/Tokyo"}, missing)), "Asia/Tokyo")
        self.assertEqual(str(_report_tz({"TZ": ":Asia/Tokyo"}, missing)), "Asia/Tokyo")
        self.assertIs(_report_tz({"TZ": "MSK-3"}, missing), timezone.utc)
        self.assertIs(_report_tz({}, missing), timezone.utc)
        with self.assertRaises(ConfigError):
            load_settings({**ENV, "REPORT_TZ": "Mars/Base"})
        zone = next((Path(root) / "Asia" / "Tokyo" for root in zoneinfo.TZPATH if (Path(root) / "Asia" / "Tokyo").is_file()), None)
        if zone is None:
            self.skipTest("no tzdata files")
        tz = _report_tz({"TZ": "MSK-3"}, str(zone))
        self.assertEqual(datetime(2026, 12, 27, 10, 0, tzinfo=tz).utcoffset(), timedelta(hours=9))

    def test_reports_then_purge_an_hour_later(self) -> None:
        mailbox = FakeMailbox({
            1: avito_email((701, "Библиотекарь", "м. Заречная"), (702, "Библиотекарь", "м. Центральная"), message_id="<a1@avito.ru>"),
            # EN: 701 arrived again in another e-mail - counted once in the report; the loader vacancy is dropped by the filter
            # RU: 701 пришла ещё раз в другом письме - в сводке одна; вакансия грузчика отсеяна фильтром
            2: avito_email((701, "Библиотекарь", "м. Заречная"), (703, "Грузчик", "м. Заречная"), message_id="<a2@avito.ru>"),
            3: hh_notice_email("Ваше резюме просмотрели 3 работодателя", VIEWS_DAILY_HTML, message_id="<v1@hh.ru>"),
            4: hh_notice_email("Приглашение на вакансию «Администратор»", INVITE_HTML, message_id="<i1@hh.ru>"),
        })
        # EN: A foreign e-mail in "Processed" (not in the DB) is left alone by the cleanup.
        # RU: Чужое письмо в «Обработано» (нет в базе) - чистка его не трогает.
        mailbox.boxes["Обработано"] = {50: avito_email((799, "Сторож", "м. Заречная"), message_id="<user@avito.ru>")}
        now = [self.at(2026, 12, 24, 12, 0)]  # Thursday · Четверг
        runner, telegram, _ = make_runner(mailbox, self.store, clock=lambda: now[0],
                                          STOP_WORDS_FILE=str(self.REPO_FILE), WEEKLY_REPORT="sun 10:00",
                                          STOP_WORDS_URL="https://jobs.example.test/0123456789abcdef0123/stop-words.txt")
        self.assertIn("Недельной сводки ещё не было", runner.stop_words_text())
        runner.run_once()
        # EN: e-mail 2 has only a stop-word vacancy
        # RU: письмо 2 - только вакансия со стоп-словом
        self.assertEqual(str(telegram.sent[0]["text"]), "📬 <b>Новые письма: 1</b> · Авито 1")
        self.assertEqual(sorted(mailbox.boxes["Обработано"]), [1, 2, 3, 4, 50])
        before = len(telegram.sent)

        now[0] = self.at(2026, 12, 27, 10, 5)
        runner.run_once()
        # EN: no separate stop-word alert
        # RU: отдельного алерта по стоп-словам нет
        notices, vacancies = [str(m["text"]) for m in telegram.sent[before:]]
        # EN: 2026-12-24: under the vacancy report there is a plain link button to the stop-words text file.
        # RU: 2026-12-24: под сводкой вакансий - обычная кнопка-ссылка на текстовый файл со стоп-словами.
        self.assertEqual(telegram.sent[-1]["button_text"], "🚫 Стоп-слова")
        self.assertEqual(telegram.sent[-1]["button_url"], "https://jobs.example.test/0123456789abcdef0123/stop-words.txt")
        self.assertIsNone(telegram.sent[-2]["button_url"])
        self.assertEqual(notices, "📊 <b>hh.ru за неделю</b> · 20.12–27.12\n"
                                  "👀 Просмотры резюме: 3 по 1 сводке\n"
                                  "<blockquote>🏢 ООО Ромашка · 🏢 X5 Retail · 🏢 Магнит</blockquote>\n"
                                  "🎉 Приглашения: 1\n<blockquote>Администратор — Ромашка</blockquote>")
        self.assertEqual(vacancies, "📊 <b>Вакансии за неделю</b> · 20.12–27.12\n"
                                    "Всего 2: Авито 2 · hh.ru 0 · названий 1\n"
                                    "Отсеяно стоп-словами: 1\n\n"
                                    "1. <b>Библиотекарь</b> — 2 (Авито): Заречная, Центральная")
        page = runner.stop_words_text()
        self.assertTrue(page.startswith("jobs-feed · стоп-слова\n\n"
                                        "Неделя 20.12–27.12: отсеяно 1 (Авито 1 · hh.ru 0)\n"
                                        "  Грузчик — 1 (Авито)\n\n"
                                        "Профессии (5) — ищутся и внутри слова:\n  Грузчик\n  Кладовщик\n"))
        self.assertIn("\nКомпании (2) — только с начала слова:\n  Example Ltd\n", page)
        self.assertIn("  Рога и копыта\n", page)
        self.assertNotIn("=", page)
        before = len(telegram.sent)

        now[0] = self.at(2026, 12, 27, 11, 30)
        runner.run_once()
        # EN: cleanup comes 2 hours after the report (12:00)
        # RU: чистка - через 2 часа после сводки (12:00)
        self.assertEqual(len(telegram.sent), before)
        self.assertIn(1, mailbox.boxes["Обработано"])

        now[0] = self.at(2026, 12, 27, 12, 10)
        report = runner.run_once()
        self.assertEqual(sorted(mailbox.deleted["Обработано"]), [1, 2, 3, 4])
        self.assertEqual(list(mailbox.boxes["Обработано"]), [50])
        self.assertEqual(report.emails_deleted, 4)
        [purge] = telegram.sent[before:]
        self.assertEqual(purge["text"], "🧹 <b>Чистка «Обработано»</b> · удалено писем: 4\n"
                                        "<blockquote>Авито 2 · hh.ru 2\nоставлено (нет в базе): 1</blockquote>")
        self.assertTrue(purge["silent"])

        now[0] = self.at(2026, 12, 27, 12, 20)
        runner.run_once()
        self.assertEqual(len(telegram.sent), before + 1)  # no repeated cleanup or report · повторной чистки и сводки нет

    def test_first_start_does_not_report_last_week(self) -> None:
        now = [self.at(2026, 12, 28, 9, 0)]
        runner, telegram, _ = make_runner(FakeMailbox({}), self.store, clock=lambda: now[0], WEEKLY_REPORT="sun 10:00")
        runner.run_once()
        self.assertEqual(telegram.sent, [])
        self.assertEqual(self.store.state["weekly_vacancy_report_slot"], datetime(2026, 12, 27, 10, 0, tzinfo=self.tz).isoformat())


AVITO_CHAT_HTML = """
<table class="container"><tr><td><div class="padding block">
  <p class="intro">Объявление <a href="https://www.avito.ru/extended-profile/switch?id=1&then=x">Воспитатель детского сада</a></p>
  <table class="row collapse"><tr><th class="content_td"><table><tr><th><p class="name">Детский сад «Солнышко»</p></th></tr></table></th></tr></table>
  <table class="row collapse quote"><tr><th><table><tr><th><p class="quote__content">Завтра в 10:20 удобно подойти на собеседование?</p></th></tr></table></th></tr></table>
  <table class="row collapse quote"><tr><th><table><tr><th><p class="quote__content"><a href="https://www.avito.ru/extended-profile/switch?id=1&then=y">Ещё 2 сообщения</a></p></th></tr></table></th></tr></table>
  <table class="button"><tr><td><a href="https://www.avito.ru/extended-profile/switch?id=1&then=z&token=SECRET">Ответить</a></td></tr></table>
  <p class="text-center note"><a href="https://www.avito.ru/unsubscribe/x">Отключить уведомления о сообщениях</a></p>
</div></td></tr></table>
"""

AVITO_CHAT_PLAIN_HTML = """
<table><tr><td>Мастер Анна</td></tr>
<tr><td>Стоимость работы от 14 до 16 тысяч, обновлять раз в полгода.</td></tr>
<tr><td><a href="https://www.avito.ru/extended-profile/switch?id=2">Ответить</a></td></tr>
<tr><td>Вы получили это письмо, потому что подписаны на уведомления Авито.</td></tr></table>
"""


def avito_mail(subject: str, html: str) -> bytes:
    return with_subject(make_email("messages@avito.ru", html), subject)


def avito_cards_html(*cards: tuple[int, str], extra: str = "") -> str:
    rows = "".join(
        f'<tr><td class="item-body"><a href="https://www.avito.ru/autosearch/get/t?itemId={item}&fromEmail=x">{title}</a>'
        f"<p>50 000 ₽</p><p>Казань</p></td></tr>"
        for item, title in cards
    )
    return f"{extra}<table>{rows}</table>"


class AvitoAndHhRepliesTests(unittest.TestCase):
    """EN: 2026-12-24: Avito messages, "reply to your resume" e-mails from *.hh.ru, Avito e-mails not about jobs
       and vacancies in non-standard Avito e-mails; the startup alert is separate from connectivity alerts.
    RU: 2026-12-24: сообщения Авито, «Ответ на Ваше резюме» с *.hh.ru, письма Авито не о вакансиях
       и вакансии в нестандартных письмах Авито; алерт о запуске отдельно от алертов связи.
    """

    def setUp(self) -> None:
        self.store = FakeStore()
        self.store.history_done = True

    def test_employer_reply_on_resume_is_invite(self) -> None:
        self.assertEqual(detect_kind("Ответ на Ваше резюме", "Приглашаем на вакансию Менеджер по продажам"), "invite")
        html = ("<p>Здравствуйте! Сеть магазинов «Ромашка». Приглашаем на вакансию Менеджер по продажам, "
                "график 5/2, собеседования в будние дни.</p>")
        raw = with_subject(make_email("employer@kazan.hh.ru", html, auth=[auth_results("hh.ru")]), "Ответ на Ваше резюме")
        mailbox = FakeMailbox({1: raw})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        [message] = telegram.sent
        self.assertTrue(str(message["text"]).startswith("🎉 <b>Приглашение от работодателя</b>"))
        self.assertIn("Сеть магазинов «Ромашка»", str(message["text"]))
        self.assertEqual(message["button_url"], "https://hh.ru/applicant/negotiations")
        self.assertEqual(mailbox.folders["Обработано"], [1])

    def test_reject_link_word_is_not_vacancy(self) -> None:
        html = ("<p>К сожалению, мы не готовы пригласить Вас на интервью по вакансии «Кассир».</p>"
                '<p>Посмотреть вакансию можно по этой <a href="https://hh.ru/vacancy/5">ссылке</a></p>')
        notice = parse_notice(hh_notice_email("Работодатель не готов пригласить вас на интервью", html))
        assert notice is not None
        self.assertEqual((notice.kind, notice.vacancy, notice.url), ("reject", None, "https://hh.ru/vacancy/5"))

    def test_avito_chat_alert(self) -> None:
        mailbox = FakeMailbox({1: avito_mail("Вам пришли новые сообщения", AVITO_CHAT_HTML)})
        runner, telegram, _ = make_runner(mailbox, self.store)

        report = runner.run_once()

        self.assertEqual(report.notices_sent, 1)
        [message] = telegram.sent
        self.assertEqual(str(message["text"]), "💬 <b>Авито: новое сообщение</b> · ещё 2\n"
                                               "📌 Воспитатель детского сада\n"
                                               "👤 Детский сад «Солнышко»\n"
                                               "<blockquote>Завтра в 10:20 удобно подойти на собеседование?</blockquote>\n"
                                               "🔗 Авито")
        self.assertEqual(message["button_text"], "Открыть чат")
        # EN: without the token from the e-mail
        # RU: без токена из письма
        self.assertEqual(message["button_url"], "https://www.avito.ru/profile/messenger")
        self.assertFalse(message["silent"])
        self.assertEqual(mailbox.folders["Обработано"], [1])
        self.assertEqual(self.store.vacancies, {})

    def test_avito_chat_without_classes(self) -> None:
        notice = parse_notice(avito_mail("Вам пришло новое сообщение", AVITO_CHAT_PLAIN_HTML))
        assert notice is not None
        self.assertEqual((notice.kind, notice.source, notice.vacancy, notice.count), ("avito_chat", "avito.ru", None, None))
        self.assertEqual(notice.employers, ("Мастер Анна",))
        self.assertEqual(notice.snippet, "Стоимость работы от 14 до 16 тысяч, обновлять раз в полгода.")

    def test_avito_chat_can_be_turned_off(self) -> None:
        mailbox = FakeMailbox({1: avito_mail("Вам пришло новое сообщение", AVITO_CHAT_HTML)})
        runner, _, _ = make_runner(mailbox, self.store, HH_NOTICES="invite,reject,chat")

        runner.run_once()

        self.assertEqual(list(mailbox.messages), [1])  # not ours - left alone · не наше - не трогаем

    def test_avito_listing_kind(self) -> None:
        from jobs_feed.email_parser import avito_listing_kind

        caption = '<a href="https://www.avito.ru/autosearch/get/t">"Запрос" → Вакансии</a>'
        nested = ('<a href="https://www.avito.ru/extended-profile/switch?id=1&then='
                  'https%3A%2F%2Fwww.avito.ru%2FmailStat%2Fclick%3Fredirect%3Dhttps%253A%252F%252Fwww.avito.ru%252Fall%252Fvakansii">x</a>')
        estate = '<a href="https://www.avito.ru/extended-profile/switch?then=https%3A%2F%2Fwww.avito.ru%2Fall%2Fnedvizhimost">x</a>'
        self.assertEqual(avito_listing_kind(avito_mail("Новые объявления", caption)), "jobs")
        self.assertEqual(avito_listing_kind(avito_mail("Это популярно 📈", nested)), "jobs")
        self.assertEqual(avito_listing_kind(avito_mail("Новая вакансия для вас", "<p>x</p>")), "jobs")
        self.assertEqual(avito_listing_kind(avito_mail("🔎🏬 20 новых объявлений", estate)), "other")
        self.assertEqual(avito_listing_kind(avito_mail("Это популярно 📈", '<a href="https://www.avito.ru/123">x</a>')), None)

    def test_avito_real_estate_is_not_a_vacancy(self) -> None:
        estate = '<a href="https://www.avito.ru/extended-profile/switch?then=https%3A%2F%2Fwww.avito.ru%2Fall%2Fnedvizhimost">Недвижимость</a>'
        raw = avito_mail("🔎🏬 20 новых объявлений", avito_cards_html((801, "Офис 40 м²"), (802, "Торговое помещение"), extra=estate))
        mailbox = FakeMailbox({1: raw})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        self.assertEqual(self.store.vacancies, {})
        self.assertEqual(list(mailbox.messages), [1])  # stays in the inbox · остаётся во входящих
        self.assertEqual(only_vacancies(telegram), [])

    def test_avito_single_vacancy_in_other_mailing_is_sent(self) -> None:
        jobs = '<a href="https://www.avito.ru/kazan/vakansii">Все вакансии</a>'
        raw = avito_mail("Для вас нашлось 🔍", avito_cards_html((901, "Бариста-кассир в кофейню"), extra=jobs))
        promo = avito_mail("Это популярно 📈", avito_cards_html((902, "Диван угловой")))
        mailbox = FakeMailbox({1: raw, 2: promo})
        runner, telegram, _ = make_runner(mailbox, self.store)

        runner.run_once()

        # EN: the sofa from an ad is not a vacancy
        # RU: диван из рекламы - не вакансия
        self.assertEqual(list(self.store.vacancies), ["avito.ru:901"])
        self.assertEqual(mailbox.folders["Обработано"], [1])
        self.assertEqual(list(mailbox.messages), [2])

    def test_startup_alert_is_separate_from_connection_alerts(self) -> None:
        for env, expected in (({"CONNECTION_ALERTS": "off"}, 1), ({"CONNECTION_ALERTS": "off", "STARTUP_ALERTS": "off"}, 0)):
            with self.subTest(env=env):
                telegram = FakeTelegram()
                runner = Runner(load_settings({**ENV, **env}), FakeStore(), lambda host: FakeMailbox({}), telegram,
                                sleep=lambda _: None)
                runner.startup_check()
                runner.notify_startup()
                self.assertEqual(len(telegram.sent), expected)
        with self.assertRaises(ConfigError):
            load_settings({**ENV, "STARTUP_ALERTS": "loud"})

    def test_weekly_notice_report_counts_avito_messages(self) -> None:
        import json

        from jobs_feed.weekly import notice_report

        since = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        until = datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
        rows = [("<a@x>", json.dumps({"kind": "avito_chat"})), ("<b@x>", json.dumps({"kind": "avito_chat"})),
                ("<c@x>", json.dumps({"kind": "reject"}))]
        text = notice_report(rows, since, until)
        self.assertTrue(text.startswith("📊 <b>hh.ru и Авито за неделю</b>"))
        self.assertIn("✖️ Отказы: 1 · 💬 Сообщения Авито: 2", text)
        self.assertTrue(notice_report(rows[2:], since, until).startswith("📊 <b>hh.ru за неделю</b>"))

if __name__ == "__main__":
    unittest.main()
