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
    """Тот же критерий, что filter_by_city, для одной вакансии."""
    return vacancy.city is not None and _normalize(city) in _normalize(vacancy.city)


# 2026-12-24: стоп-слова (список пользователя) - для Авито и hh.ru. Вакансия не уходит в чат, если слово есть
# в названии или в тексте её карточки в письме (Авито: зарплата, дата, место; hh: зарплата, компания).
# Профессии: совпадение по части слова, окончание любое: «Грузчик» ловит «Грузчики», «Водитель» - «Водителя»,
# составные тоже: «Мойщик» - «Посудомойщик», «Монтажник» - «Шиномонтажник», «Врач» - «Ветврач».
# Беглая «е» и прилагательные: «Продавец» ловит «Продавца/Продавцы», «Ночной» - «Ночная», «Рабочий» - «Рабочие».
# Регистр и ё/е не важны, «Укладчик-упаковщик» = «Укладчик упаковщик».
# Компании (польз. 12-24: «МТС, Мегафон, Сбербанк, Магнит и прочие крупные») - только С НАЧАЛА слова
# (в файле - раздел «[компании]», в кортеже - префикс «=»): иначе «Лента» ловила бы «кЛИЕНТов».
# Известный побочный эффект: «Магнит» ловит и «Магнитогорск».
# Рабочий список - файл STOP_WORDS_FILE (stop-words.txt в образе); эти кортежи - запасные, если файла нет.
# Оба списка по алфавиту (польз. 12-24). При нескольких совпадениях берётся самое длинное
# («Разнорабочие» -> «Разнорабочий», а не «Рабочий»).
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
    # «Слесарь» -> «Слесаря», «Танцовщица» -> «Танцовщицы», «Бариста» -> «Баристы».
    if len(token) > 4 and token.endswith(_SOFT_END):
        return re.escape(token[:-1])
    return re.escape(token)


class StopWords:
    """Поиск стоп-слова в тексте: match() возвращает слово из списка (как его задали) или None."""

    def __init__(self, words: Iterable[str]) -> None:
        self._patterns: list[tuple[str, re.Pattern[str]]] = []
        for entry in dict.fromkeys(word.strip() for word in words if word.strip()):
            company = entry.startswith(COMPANY_MARK)
            word = entry.removeprefix(COMPANY_MARK).strip()
            tokens = re.findall(r"[^\W_]+", _fold(word))
            if tokens:
                body = r"[\W_]+".join(_stem(token) + r"\w*" for token in tokens)
                if company:
                    body = r"(?<![^\W_])" + body  # компания - только с начала слова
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
                # самое длинное совпадение, при равенстве - более длинное слово списка («Сбербанк», а не «Сбер»)
                candidate = (found.end() - found.start(), len(word), word)
                if best is None or candidate[:2] > best[:2]:
                    best = candidate
        return best[2] if best else None


def load_stop_words(path: str | None) -> tuple[str, ...]:
    """2026-12-24: список из файла (одно слово/фраза в строке или через запятую, «#» - комментарий).
    Строки после «[компании]» (или с префиксом «=») - компании, ищутся с начала слова; в результате - с префиксом «=».
    path пустой - фильтр выключен; файла нет - встроенный DEFAULT_STOP_WORDS."""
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
