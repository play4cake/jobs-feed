from __future__ import annotations

from pathlib import Path
import re
import unittest

from jobs_feed import NoVacanciesFound, parse_email

# EN: Regression tests on real e-mails from samples/ (local only, not committed to Git:
#   they contain personal data). Without the samples/ folder the tests are skipped.
# RU: Регрессия на реальных письмах из samples/ (локально, в Git не попадают:
#   там личные данные). Без папки samples/ тесты пропускаются.
SAMPLES = Path(__file__).resolve().parent.parent / "samples"
SAMPLE_FILES = sorted(SAMPLES.glob("*.eml")) if SAMPLES.is_dir() else []


@unittest.skipUnless(SAMPLE_FILES, "нет локальных samples/*.eml")
class SampleEmailTests(unittest.TestCase):
    def parse_all(self) -> dict[str, list]:
        parsed: dict[str, list] = {}
        for path in SAMPLE_FILES:
            try:
                parsed[path.name] = parse_email(path.read_bytes(), default_city="Казань")
            except NoVacanciesFound:
                # EN: Service e-mails (profile logins, greetings) have no cards.
                # RU: Служебные письма (вход в профиль, поздравления) - без карточек.
                parsed[path.name] = []
        return parsed

    def test_all_samples_pass_sender_verification(self) -> None:
        # EN: Any UnverifiedSenderError here fails the test with an error.
        # RU: Любая UnverifiedSenderError здесь упадёт как ошибка теста.
        self.assertTrue(self.parse_all())

    def test_salary_never_leaks_into_company(self) -> None:
        for name, vacancies in self.parse_all().items():
            for vacancy in vacancies:
                with self.subTest(sample=name, title=vacancy.title):
                    self.assertIsNone(re.search(r"\b(?:от|до)\s*\d", vacancy.company or ""))

    def test_every_avito_card_has_item_id(self) -> None:
        for name, vacancies in self.parse_all().items():
            for vacancy in vacancies:
                if vacancy.source == "avito.ru":
                    with self.subTest(sample=name, title=vacancy.title):
                        self.assertTrue(vacancy.source_id and vacancy.source_id.isdigit())
