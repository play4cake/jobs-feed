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
    """EN: Same criterion as filter_by_city, for a single vacancy.
    RU: Тот же критерий, что filter_by_city, для одной вакансии.
    """
    return vacancy.city is not None and _normalize(city) in _normalize(vacancy.city)


# EN: 2026-12-24: stop words (a configurable list) for Avito and hh.ru. A vacancy is not posted if a word appears
#   in its title or in its card text in the e-mail (Avito: salary, date, location; hh: salary, company).
#   Professions: stem match with any ending, so plural and case forms match ("loader" -> "loaders"),
#   and so do compounds that contain the word ("washer" -> "dishwasher", "fitter" -> "tyre fitter").
#   Russian fleeting vowels and adjective endings are handled too (e.g. "seller" in any case, "night" in any gender).
#   Case and the yo/ye letter variants do not matter; a hyphen equals a space.
#   Companies match only AT THE START of a word
#   (a COMPANY_SECTION header in the file, a COMPANY_MARK "=" prefix in the tuple): otherwise a short
#   company name would match inside unrelated words (e.g. "Lenta" inside the Russian word for "clients").
#   Known side effect: a company that shares its beginning with a city also matches that city.
#   The working list is the STOP_WORDS_FILE file (stop-words.txt in the image: a short example, mount your own list);
#   these tuples are the same example, used if the file is missing.
#   Both lists are sorted alphabetically. With several matches the longest one wins
#   ("unskilled workers" -> "unskilled worker", not "worker").
# RU: 2026-12-24: стоп-слова (настраиваемый список) для Авито и hh.ru. Вакансия не уходит в чат, если слово есть
#   в названии или в тексте её карточки в письме (Авито: зарплата, дата, место; hh: зарплата, компания).
#   Профессии: совпадение по основе, окончание любое, поэтому ловятся множественное число и падежи («Грузчик» - «Грузчики»),
#   и составные слова тоже: «Мойщик» - «Посудомойщик», «Монтажник» - «Шиномонтажник».
#   Беглые гласные и окончания прилагательных учтены («Продавец» - «Продавца», «Ночной» - «Ночная»).
#   Регистр и ё/е не важны, дефис равен пробелу.
#   Компании ищутся только С НАЧАЛА слова
#   (в файле - заголовок COMPANY_SECTION, в кортеже - префикс COMPANY_MARK "="): иначе короткое
#   название компании находилось бы внутри посторонних слов («Лента» внутри «клиентов»).
#   Известный побочный эффект: компания, название которой совпадает с началом города, ловит и этот город.
#   Рабочий список - файл STOP_WORDS_FILE (stop-words.txt в образе: короткий пример, подключите свой список);
#   эти кортежи - тот же пример, на случай если файла нет.
#   Оба списка по алфавиту. При нескольких совпадениях берётся самое длинное
#   («Разнорабочие» -> «Разнорабочий», а не «Рабочий»).
PROFESSION_STOP_WORDS: tuple[str, ...] = ("Грузчик", "Кладовщик", "Ночной", "Разнорабочий", "Уборщик")
COMPANY_STOP_WORDS: tuple[str, ...] = ("Example Ltd", "Рога и копыта")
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
    # EN: Drop a soft-sign/vowel ending so that other case forms match too (e.g. "mechanic" -> "of a mechanic").
    # RU: Отбрасываем мягкий знак или гласную на конце, чтобы ловились и другие падежи («Слесарь» -> «Слесаря»).
    if len(token) > 4 and token.endswith(_SOFT_END):
        return re.escape(token[:-1])
    return re.escape(token)


class StopWords:
    """EN: Stop-word search in text: match() returns the list word (as configured) or None.
    RU: Поиск стоп-слова в тексте: match() возвращает слово из списка (как его задали) или None.
    """

    def __init__(self, words: Iterable[str]) -> None:
        self._patterns: list[tuple[str, re.Pattern[str]]] = []
        for entry in dict.fromkeys(word.strip() for word in words if word.strip()):
            company = entry.startswith(COMPANY_MARK)
            word = entry.removeprefix(COMPANY_MARK).strip()
            tokens = re.findall(r"[^\W_]+", _fold(word))
            if tokens:
                body = r"[\W_]+".join(_stem(token) + r"\w*" for token in tokens)
                if company:
                    # EN: company - only at the start of a word
                    # RU: компания - только с начала слова
                    body = r"(?<![^\W_])" + body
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
                # EN: longest match; on a tie, the longer list word wins ("Sberbank" rather than "Sber")
                # RU: самое длинное совпадение, при равенстве - более длинное слово списка («Сбербанк», а не «Сбер»)
                candidate = (found.end() - found.start(), len(word), word)
                if best is None or candidate[:2] > best[:2]:
                    best = candidate
        return best[2] if best else None


def load_stop_words(path: str | None) -> tuple[str, ...]:
    """EN: 2026-12-24: the list from a file (one word/phrase per line or comma-separated, "#" starts a comment).
       Lines after the COMPANY_SECTION header or with a "=" prefix are companies, matched at the start of a word; returned with a "=" prefix.
       Empty path - filter disabled; missing file - the built-in DEFAULT_STOP_WORDS.
    RU: 2026-12-24: список из файла (одно слово/фраза в строке или через запятую, "#" начинает комментарий).
       Строки после заголовка COMPANY_SECTION или с префиксом "=" - компании, ищутся с начала слова; в результате у них префикс "=".
       Пустой путь - фильтр выключен; файла нет - встроенный DEFAULT_STOP_WORDS.
    """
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
