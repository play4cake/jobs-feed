from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from .models import Vacancy


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def filter_by_city(vacancies: Iterable[Vacancy], city: str) -> list[Vacancy]:
    target = _normalize(city)
    return [
        vacancy
        for vacancy in vacancies
        if vacancy.city is not None and target in _normalize(vacancy.city)
    ]


def city_matches(vacancy: Vacancy, city: str) -> bool:
    """Same criterion as filter_by_city, for a single vacancy."""
    return vacancy.city is not None and _normalize(city) in _normalize(vacancy.city)


# 2026-12-24: stop words (a user-defined list) for Avito and hh.ru. A vacancy is not posted if a word appears
# in its title or in its card text in the e-mail (Avito: salary, date, location; hh: salary, company).
# Professions: stem match with any ending, so plural and case forms match ("loader" -> "loaders"),
# and so do compounds that contain the word ("washer" -> "dishwasher", "fitter" -> "tyre fitter").
# Russian fleeting vowels and adjective endings are handled too (e.g. "seller" in any case, "night" in any gender).
# Case and the yo/ye letter variants do not matter; a hyphen equals a space.
# Companies (large chains, banks and telecoms) match only AT THE START of a word
# (a COMPANY_SECTION header in the file, a COMPANY_MARK "=" prefix in the tuple): otherwise a short
# company name would match inside unrelated words (e.g. "Lenta" inside the Russian word for "clients").
# Known side effect: the "Magnit" chain also matches the city of Magnitogorsk.
# The working list is the STOP_WORDS_FILE file (stop-words.txt in the image); these tuples are the fallback if the file is missing.
# Both lists are sorted alphabetically. With several matches the longest one wins
# ("unskilled workers" -> "unskilled worker", not "worker").
PROFESSION_STOP_WORDS: tuple[str, ...] = (
    "Автослесарь", "Байер", "Бариста", "Бармен", "Бухгалтер", "Водитель", "Врач", "Выездной", "Газовщик", "Грузчик",
    "Дежурный", "Дизайнер", "Изготовитель", "Инженер", "Кассир", "Кладовщик", "Клиннер", "Комплектовщик",
    "Контролер", "Машинист", "Менеджер", "Мерчендайзер", "Мойщик", "Монтажник", "Монтер", "Наборщик", "Ночной",
    "Оператор", "Официант", "Охранник", "Оценщик", "Повар", "Приемосдатчик", "Продавец", "Прораб", "Рабочий",
    "Разнорабочий", "Сборщик", "Слесарь", "Танцовщица", "Торговый агент", "Уборщик", "Укладчик-упаковщик",
    "Упаковщик", "Управляющий", "Фармацевт", "ЧПУ", "Электрогазосварщик", "Электромеханик", "Юрисконсульт",
)
COMPANY_STOP_WORDS: tuple[str, ...] = (
    "Burger King", "DNS", "Fix Price", "KFC", "Ozon", "Tele2", "Wildberries", "X5", "Альфа-Банк", "Ашан", "Билайн",
    "Бристоль", "Бургер Кинг", "Вайлдберриз", "ВкусВилл", "Вкусно и точка", "ВТБ", "Газпром", "Дикси", "Додо",
    "Красное&Белое", "Лента", "Леруа Мерлен", "Магнит", "Макдоналдс", "МегаФон", "МТС", "Озон", "Перекрёсток",
    "Почта России", "Пятёрочка", "РЖД", "Ростелеком", "Ростикс", "Самокат", "Сбер", "Сбербанк", "Т-Банк", "Т2",
    "Тинькофф", "Фикс Прайс", "Эльдорадо", "Яндекс",
)
COMPANY_MARK = "="
COMPANY_SECTION = "[компании]"
DEFAULT_STOP_WORDS: tuple[str, ...] = PROFESSION_STOP_WORDS + tuple(COMPANY_MARK + word for word in COMPANY_STOP_WORDS)

_ADJECTIVE_END = ("ый", "ий", "ой")
_SOFT_END = ("а", "я", "ь", "о", "е", "ы", "и", "й")


def _fold(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")


def _stem(token: str) -> str:
    if len(token) > 4 and token.endswith("ец"):
        return re.escape(token[:-2]) + "(?:ец|ц)"
    if len(token) > 4 and token.endswith(_ADJECTIVE_END):
        return re.escape(token[:-2])
    # Drop a soft-sign/vowel ending so that other case forms match too (e.g. "mechanic" -> "of a mechanic").
    if len(token) > 4 and token.endswith(_SOFT_END):
        return re.escape(token[:-1])
    return re.escape(token)


class StopWords:
    """Stop-word search in text: match() returns the list word (as configured) or None."""

    def __init__(self, words: Iterable[str]) -> None:
        self._patterns: list[tuple[str, re.Pattern[str]]] = []
        for entry in dict.fromkeys(word.strip() for word in words if word.strip()):
            company = entry.startswith(COMPANY_MARK)
            word = entry.removeprefix(COMPANY_MARK).strip()
            tokens = re.findall(r"[^\W_]+", _fold(word))
            if tokens:
                body = r"[\W_]+".join(_stem(token) + r"\w*" for token in tokens)
                if company:
                    body = r"(?<![^\W_])" + body  # company - only at the start of a word
                self._patterns.append((word, re.compile(body)))

    def __bool__(self) -> bool:
        return bool(self._patterns)

    def __len__(self) -> int:
        return len(self._patterns)

    def match(self, *texts: str | None) -> str | None:
        text = _fold(" ".join(text for text in texts if text))
        best: tuple[int, int, str] | None = None
        for word, pattern in self._patterns:
            found = pattern.search(text)
            if found:
                # longest match; on a tie, the longer list word wins ("Sberbank" rather than "Sber")
                candidate = (found.end() - found.start(), len(word), word)
                if best is None or candidate[:2] > best[:2]:
                    best = candidate
        return best[2] if best else None


def load_stop_words(path: str | None) -> tuple[str, ...]:
    """2026-12-24: the list from a file (one word/phrase per line or comma-separated, "#" starts a comment).
    Lines after the COMPANY_SECTION header or with a "=" prefix are companies, matched at the start of a word; returned with a "=" prefix.
    Empty path - filter disabled; missing file - the built-in DEFAULT_STOP_WORDS."""
    if not path:
        return ()
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return DEFAULT_STOP_WORDS
    words: list[str] = []
    companies = False
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if line.casefold() == COMPANY_SECTION:
            companies = True
            continue
        for item in (item.strip() for item in line.split(",")):
            if item:
                words.append(COMPANY_MARK + item.removeprefix(COMPANY_MARK) if companies else item)
    return tuple(dict.fromkeys(words))
