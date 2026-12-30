from __future__ import annotations

from datetime import datetime
from email.message import EmailMessage
from html import escape
import unittest
from urllib.parse import urlencode

from jobs_feed import (
    EmailParseError,
    NoVacanciesFound,
    UnsupportedSenderError,
    UnverifiedSenderError,
    filter_by_city,
    parse_email,
)
from jobs_feed.models import extract_salary


def auth_results(domain: str, *, server: str = "mail-nwsmtp-mxfront-production-main-1", dkim: str = "pass") -> str:
    # EN: This is what the header added by Yandex's inbound MX looks like (see samples/).
    # RU: Так выглядит заголовок, который дописывает входящий MX Яндекса (см. samples/).
    return f"{server}; spf=pass smtp.mail=no-reply@{domain}; dkim={dkim} header.i=@{domain}"


def _sender_domain(sender: str) -> str:
    return sender.rsplit("@", 1)[-1]


def make_message(sender: str, *, auth: list[str] | None = None) -> EmailMessage:
    message = EmailMessage()
    # EN: The top Authentication-Results comes first, as in real e-mails.
    # RU: Верхний Authentication-Results идёт первым, как в реальных письмах.
    for header in auth if auth is not None else [auth_results(_sender_domain(sender))]:
        message["Authentication-Results"] = header
    message["From"] = sender
    message["To"] = "jobs@example.test"
    message["Date"] = "Tue, 08 Dec 2026 10:00:00 +0000"
    message["Subject"] = "Job alert"
    return message


def make_email(sender: str, html: str, *, auth: list[str] | None = None) -> bytes:
    message = make_message(sender, auth=auth)
    message.set_content("HTML email")
    message.add_alternative(html, subtype="html")
    return message.as_bytes()


AVITO_TWO_SAME_CARDS = """
<td class="item-body"><a href="https://www.avito.ru/autosearch/get/token?itemId={first}&fromEmail=x">Кассир</a>
  <span>65 000 ₽ Сегодня м. Центральная</span></td>
<td class="item-body"><a href="https://www.avito.ru/autosearch/get/token?itemId={second}&fromEmail=x">Кассир</a>
  <span>65 000 ₽ Сегодня м. Центральная</span></td>
"""


class SalaryTests(unittest.TestCase):
    def test_salary_patterns(self) -> None:
        cases = {
            "от 47000 до 54000 ₽ за месяц": "от 47000 до 54000 ₽ за месяц",
            "от 47 000 ₽ до 54 000 ₽": "от 47 000 ₽ до 54 000 ₽",
            "47 000 – 54 000 ₽": "47 000 – 54 000 ₽",
            "График 2/2 45 000 ₽": "45 000 ₽",
            "Сегодня 03:19 270 000 ₽": "270 000 ₽",
            "опыт 1–3 года 60 000 ₽": "60 000 ₽",
            "от 50 тыс. руб.": "от 50 тыс. руб.",
            "зарплата от 40 000 рублей.": "от 40 000 рублей",
            "1 500 ₽ за смену": "1 500 ₽ за смену",
            "до 120 000 ₽ на руки": "до 120 000 ₽ на руки",
            "3 000 $": "3 000 $",
            "47 000 ₽": "47 000 ₽",
            "без зарплаты, 2026 год": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(extract_salary(text), expected)


class EmailParserTests(unittest.TestCase):
    def test_hh_extracts_id_title_company_salary_and_removes_tracking_query(self) -> None:
        raw = make_email(
            "notifications@hh.ru",
            """
            <table class="fullwidth">
              <tr><td><p><a href="https://hh.ru/vacancy/12345?from=letter">Бухгалтер</a></p></td></tr>
              <tr><td>от 56 000 ₽ за месяц</td></tr>
              <tr><td>Совкомбанк</td></tr>
            </table>
            """,
        )

        [vacancy] = parse_email(raw, default_city="Казань")

        self.assertEqual(vacancy.source, "hh.ru")
        self.assertEqual(vacancy.source_id, "12345")
        self.assertEqual(vacancy.title, "Бухгалтер")
        self.assertEqual(vacancy.salary, "от 56 000 ₽ за месяц")
        self.assertEqual(vacancy.company, "Совкомбанк")
        self.assertEqual(vacancy.city, "Казань")
        self.assertEqual(vacancy.url, "https://hh.ru/vacancy/12345")
        self.assertEqual(vacancy.dedupe_method, "source_id")
        self.assertEqual(vacancy.email_date, datetime.fromisoformat("2026-12-08T10:00:00+00:00"))

    def test_hh_salary_range_does_not_leak_into_company(self) -> None:
        # EN: Format from real hh.ru e-mails (samples/hh-2.eml): "from X to Y ₽ per month" (in Russian).
        # RU: Формат из реальных писем hh.ru (samples/hh-2.eml): «от X до Y ₽ за месяц».
        raw = make_email(
            "notifications@hh.ru",
            """
            <table class="fullwidth">
              <tr><td><a href="https://hh.ru/vacancy/118110987">Специалист технической поддержки</a></td></tr>
              <tr><td>от 47000 до 54000 ₽ за месяц</td></tr>
              <tr><td>Триколор</td></tr>
            </table>
            """,
        )

        [vacancy] = parse_email(raw, default_city="Казань")

        self.assertEqual(vacancy.salary, "от 47000 до 54000 ₽ за месяц")
        self.assertEqual(vacancy.company, "Триколор")

    def test_hh_keeps_first_link_when_card_links_twice(self) -> None:
        raw = make_email(
            "notifications@hh.ru",
            """
            <table class="fullwidth">
              <tr><td><a href="https://hh.ru/vacancy/7?from=title">Кассир</a></td></tr>
              <tr><td><a href="https://hh.ru/vacancy/7?from=button">Откликнуться</a></td></tr>
            </table>
            """,
        )

        [vacancy] = parse_email(raw, default_city="Казань")

        self.assertEqual(vacancy.title, "Кассир")

    def test_hh_subscription_card_splits_company_city_and_metro(self) -> None:
        # EN: company, city and metro in one line, the button below
        # RU: компания, город и метро одной строкой, ниже кнопка
        def card(number: int, place: str) -> str:
            link = f"https://hh.ru/vacancy/{number}?from=mail"
            return (f'<table class="fullwidth"><tr><td><a href="{link}">Библиотекарь</a></td></tr>'
                    f"<tr><td><p>до <span>80 000</span> ₽ за месяц</p></td></tr><tr><td><p>{place}</p></td></tr>"
                    f'<tr><td><a href="{link}">Посмотреть вакансию</a></td></tr></table>')
        places = ("Пример, Казань, м. Кремлёвская, Горки", "Образец, Уфа", "Ромашка, компания", "Пример, Посёлок")
        raw = make_email("hh.ru <noreply@hh.ru>", "".join(card(i, place) for i, place in enumerate(places, 101)))
        got = [(v.company, v.city, v.location) for v in parse_email(raw, default_city="Казань")]
        self.assertEqual(got, [("Пример", "Казань", "Кремлёвская, Горки"), ("Образец", "Уфа", None),
                               ("Ромашка, компания", "Казань", None), ("Пример, Посёлок", "Казань", None)])

    def test_avito_digest_layout(self) -> None:
        # EN: the selection e-mail: a link with a token inside two redirects
        # RU: письмо-подборка: ссылка с токеном внутри двух редиректов
        def link(path: str) -> str:
            click = "https://www.avito.ru/mailStat/click?" + urlencode({"redirect": f"https://avito.ru/{path}?utm_source=avito", "token": "SECRET"})
            return escape("https://www.avito.ru/extended-profile/switch?" + urlencode({"id": "1", "then": click}))
        def card(item: str, title: str, address: str) -> str:
            return (f'<table><tr><td><p><a href="{link(item)}">{title}</a></p><p><a href="{link(item)}">63 500 руб.</a></p>'
                    f"<p><span>График: </span>Сменный</p><p><span>Адрес: </span>{address}</p>"
                    f'<table><tr><td><a href="{link(item)}">Посмотреть вакансию</a></td></tr></table></td></tr></table>')
        html = (f'<a href="{link("rossiya/rabota")}">Авито</a>' + card("1234567890", "Оператор", "Казань, м. Горки, улица Мира, 1")
                + card("1234567891", "Библиотекарь", "Уфа, улица Мира, 2") + f'<a href="{link("rossiya/rabota")}">Посмотреть все вакансии</a>')
        first, second = parse_email(make_email("Авито <noreply@avito.ru>", html), default_city="Казань")
        self.assertEqual((first.title, first.salary, first.city, first.location, first.source_id),
                         ("Оператор", "63 500 руб.", "Казань", "Казань, м. Горки, улица Мира, 1", "1234567890"))
        self.assertEqual(first.url, "https://www.avito.ru/1234567890")
        self.assertNotIn("SECRET", repr(first))
        self.assertNotIn("Библиотекарь", first.card_text or "")
        self.assertEqual((second.title, second.city), ("Библиотекарь", "Уфа"))

    def test_avito_uses_item_id_from_link(self) -> None:
        raw = make_email(
            "mailings@avito.ru",
            """
            <td class="item-body">
              <table>
                <tr><td><a href="https://www.avito.ru/autosearch/get/search-token?itemId=8465482792&amp;fromEmail=abc">Кассир</a></td></tr>
                <tr><td>65 000 ₽</td></tr>
              </table>
              Сегодня 11:19 м. Центральная
            </td>
            """,
        )

        [vacancy] = parse_email(raw, default_city="Казань")

        self.assertEqual(vacancy.source, "avito.ru")
        self.assertEqual(vacancy.source_id, "8465482792")
        self.assertEqual(vacancy.title, "Кассир")
        self.assertEqual(vacancy.salary, "65 000 ₽")
        self.assertEqual(vacancy.city, "Казань")
        self.assertEqual(vacancy.location, "Центральная")
        self.assertEqual(vacancy.link_kind, "vacancy")
        self.assertIn("itemId=8465482792", vacancy.url or "")
        self.assertEqual(vacancy.dedupe_key, "avito.ru:8465482792")

    def test_avito_direct_item_link_gives_id(self) -> None:
        raw = make_email(
            "mailings@avito.ru",
            '<td class="item-body"><a href="https://www.avito.ru/kazan/vakansii/kassir_8465482792">Кассир</a></td>',
        )

        [vacancy] = parse_email(raw, default_city="Казань")

        self.assertEqual(vacancy.source_id, "8465482792")

    def test_avito_different_items_with_same_fields_are_not_merged(self) -> None:
        html = AVITO_TWO_SAME_CARDS.format(first="111111111", second="222222222")

        vacancies = parse_email(make_email("mailings@avito.ru", html), default_city="Казань")

        self.assertEqual([v.source_id for v in vacancies], ["111111111", "222222222"])

    def test_avito_same_item_in_two_emails_has_same_key(self) -> None:
        first = parse_email(
            make_email("mailings@avito.ru", AVITO_TWO_SAME_CARDS.format(first="1234567", second="7654321")),
            default_city="Казань",
        )
        second = parse_email(
            make_email(
                "mailings@avito.ru",
                AVITO_TWO_SAME_CARDS.format(first="1234567", second="9999999").replace("Сегодня", "Вчера"),
            ),
            default_city="Казань",
        )

        self.assertEqual(first[0].dedupe_key, second[0].dedupe_key)

    def test_cards_without_id_are_not_merged_but_reparse_is_stable(self) -> None:
        html = """
        <td class="item-body"><a href="https://www.avito.ru/autosearch/get/token">Кассир</a> 65 000 ₽ м. Центральная</td>
        <td class="item-body"><a href="https://www.avito.ru/autosearch/get/token">Кассир</a> 65 000 ₽ м. Центральная</td>
        """
        raw = make_email("mailings@avito.ru", html)

        first = parse_email(raw, default_city="Казань")
        again = parse_email(raw, default_city="Казань")

        self.assertEqual(len(first), 2)
        self.assertNotEqual(first[0].dedupe_key, first[1].dedupe_key)
        self.assertEqual([v.dedupe_method for v in first], ["card_ref", "card_ref"])
        self.assertEqual([v.link_kind for v in first], ["search", "search"])
        self.assertEqual(
            [v.dedupe_key for v in first],
            [v.dedupe_key for v in again],
        )

    def test_city_filter_keeps_only_matching_city(self) -> None:
        kazan = parse_email(
            make_email(
                "notifications@hh.ru",
                '<table class="fullwidth"><a href="https://hh.ru/vacancy/1">Кассир</a></table>',
            ),
            default_city="Казань",
        )[0]
        moscow = parse_email(
            make_email(
                "notifications@hh.ru",
                '<table class="fullwidth"><a href="https://hh.ru/vacancy/2">Кассир</a></table>',
            ),
            default_city="Москва",
        )[0]

        self.assertEqual(filter_by_city([kazan, moscow], "Казань"), [kazan])

    def test_rejects_unsupported_sender(self) -> None:
        raw = make_email("alerts@example.test", "<p>Not a supported source</p>")
        with self.assertRaises(UnsupportedSenderError):
            parse_email(raw)

    def test_reports_recognized_sender_with_unrecognized_template(self) -> None:
        raw = make_email("notifications@hh.ru", "<p>Empty alert</p>")
        with self.assertRaises(NoVacanciesFound):
            parse_email(raw)

    def test_reports_supported_alert_without_html(self) -> None:
        message = make_message("notifications@hh.ru")
        message.set_content("Plain text alert")
        with self.assertRaises(EmailParseError) as caught:
            parse_email(message.as_bytes())
        self.assertNotIsInstance(caught.exception, UnverifiedSenderError)

    def test_hh_parses_text_only_vacancy_without_leaking_greeting(self) -> None:
        message = make_message("notifications@hh.ru")
        message.set_content(
            """Здравствуйте, соискатель!
ООО Примерная компания.

Приглашаем на вакансию Оператор поддержки
График работы: 5/2, зарплата от 40 000 рублей.
Адрес: Казань, улица Примерная, 1
"""
        )

        [vacancy] = parse_email(message.as_bytes())

        self.assertEqual(vacancy.source, "hh.ru")
        self.assertIsNone(vacancy.source_id)
        self.assertEqual(vacancy.title, "Оператор поддержки")
        self.assertEqual(vacancy.company, "ООО Примерная компания")
        self.assertEqual(vacancy.salary, "от 40 000 рублей")
        self.assertEqual(vacancy.city, "Казань")
        self.assertEqual(vacancy.location, "Казань, улица Примерная, 1")
        self.assertIsNone(vacancy.url)
        self.assertEqual(vacancy.link_kind, "none")
        self.assertEqual(vacancy.dedupe_method, "card_ref")


class SenderVerificationTests(unittest.TestCase):
    def test_old_yandex_inbound_name_is_trusted(self) -> None:
        # EN: 2021-2023 e-mails: Yandex's inbound server was named <node>.qloud-c.yandex.net.
        # RU: Письма 2021-2023: входящий сервер Яндекса назывался <узел>.qloud-c.yandex.net.
        raw = make_email(
            "notifications@hh.ru",
            '<a href="https://hh.ru/vacancy/77">Кассир</a>',
            auth=[auth_results("hh.ru", server="node-0123456789ab.qloud-c.yandex.net")],
        )
        [vacancy] = parse_email(raw)
        self.assertEqual(vacancy.source_id, "77")

    HTML = '<table class="fullwidth"><a href="https://hh.ru/vacancy/1">Кассир</a></table>'

    def assert_unverified(self, auth: list[str]) -> None:
        raw = make_email("notifications@hh.ru", self.HTML, auth=auth)
        with self.assertRaises(UnverifiedSenderError):
            parse_email(raw)

    def test_accepts_real_yandex_header_formats(self) -> None:
        for server in (
            "mail-nwsmtp-mxfront-production-main-52.vla.yp-c.yandex.net",
            "mail-nwsmtp-mxfront-production-main-69",
        ):
            with self.subTest(server=server):
                raw = make_email(
                    "notifications@hh.ru",
                    self.HTML,
                    auth=[auth_results("hh.ru", server=server)],
                )
                self.assertEqual(len(parse_email(raw)), 1)

    def test_rejects_missing_header(self) -> None:
        self.assert_unverified([])

    def test_rejects_failed_dkim(self) -> None:
        self.assert_unverified([auth_results("hh.ru", dkim="fail")])

    def test_rejects_dkim_of_other_domain(self) -> None:
        self.assert_unverified([auth_results("evil-hh.ru")])

    def test_rejects_untrusted_server(self) -> None:
        self.assert_unverified([auth_results("hh.ru", server="mx.attacker.example")])

    def test_ignores_forged_header_below_real_one(self) -> None:
        # EN: The top (genuine, from Yandex) header says fail; a forged pass below does not help.
        # RU: Верхний (настоящий, от Яндекса) говорит fail; поддельный pass ниже не спасает.
        self.assert_unverified(
            [
                auth_results("hh.ru", dkim="fail"),
                auth_results("hh.ru"),
            ]
        )

    def test_check_can_be_disabled(self) -> None:
        raw = make_email("notifications@hh.ru", self.HTML, auth=[])
        self.assertEqual(len(parse_email(raw, verify_sender=False)), 1)


if __name__ == "__main__":
    unittest.main()
