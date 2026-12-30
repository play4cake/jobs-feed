"""EN: Cities: detection in card text/links and the distance to the priority city.

   2026-12-24 (1.2.0): vacancies with the same title are merged and only one is sent.
   PRIORITY_CITY takes precedence. If there is no such vacancy in that city, the one from
   the nearest city is sent (straight-line distance, city-centre coordinates below). A city not in
   the table counts as the farthest: such a vacancy is sent only if there is no other option.

   The built-in table has the large cities and regional centres of Russia. Smaller towns around your
   city go into EXTRA_CITIES (see config.py); the Runner adds them with set_extra_cities() at startup.
RU: Города: распознавание в тексте карточки/ссылке и расстояние до приоритетного города.

   2026-12-24 (1.2.0): одинаковые по названию вакансии склеиваются, отправляется одна.
   Приоритет у PRIORITY_CITY. Нет такой вакансии в этом городе - отправляется из
   ближайшего города (по прямой, координаты центров ниже). Город не из таблицы считается
   самым дальним: такая вакансия уходит, только если других вариантов нет.

   Во встроенной таблице крупные города и региональные центры России. Небольшие города вокруг вашего
   задаются в EXTRA_CITIES (см. config.py); Runner добавляет их через set_extra_cities() при старте.
"""

from __future__ import annotations

from collections.abc import Iterable
from math import asin, cos, radians, sin, sqrt
import re
import unicodedata
from urllib.parse import urlsplit


# EN: City-centre coordinates (latitude, longitude), ~1 km accuracy - enough to pick the "nearest".
# RU: Координаты центров (широта, долгота), точность ~1 км - для выбора «ближайшего» хватает.
CITY_COORDS: dict[str, tuple[float, float]] = {
    # EN: Cities with a population over one million
    # RU: Города-миллионники
    "Москва": (55.756, 37.617),
    "Санкт-Петербург": (59.939, 30.316),
    "Новосибирск": (55.030, 82.920),
    "Екатеринбург": (56.838, 60.597),
    "Казань": (55.796, 49.108),
    "Нижний Новгород": (56.327, 44.006),
    "Красноярск": (56.010, 92.852),
    "Челябинск": (55.160, 61.403),
    "Самара": (53.195, 50.100),
    "Уфа": (54.735, 55.958),
    "Ростов-на-Дону": (47.222, 39.720),
    "Краснодар": (45.035, 38.975),
    "Омск": (54.989, 73.369),
    "Воронеж": (51.661, 39.200),
    "Пермь": (58.010, 56.229),
    "Волгоград": (48.708, 44.513),
    # EN: Other regional centres
    # RU: Остальные региональные центры
    "Архангельск": (64.539, 40.516),
    "Астрахань": (46.348, 48.033),
    "Барнаул": (53.348, 83.780),
    "Белгород": (50.596, 36.587),
    "Брянск": (53.243, 34.364),
    "Великий Новгород": (58.522, 31.270),
    "Владивосток": (43.116, 131.882),
    "Владимир": (56.129, 40.407),
    "Вологда": (59.220, 39.891),
    "Иваново": (57.000, 40.974),
    "Ижевск": (56.853, 53.212),
    "Иркутск": (52.287, 104.305),
    "Йошкар-Ола": (56.634, 47.900),
    "Калининград": (54.710, 20.452),
    "Калуга": (54.514, 36.262),
    "Кемерово": (55.355, 86.087),
    "Киров": (58.603, 49.668),
    "Кострома": (57.768, 40.927),
    "Курган": (55.441, 65.341),
    "Курск": (51.730, 36.193),
    "Липецк": (52.609, 39.599),
    "Махачкала": (42.983, 47.505),
    "Мурманск": (68.970, 33.075),
    "Оренбург": (51.768, 55.097),
    "Орёл": (52.968, 36.069),
    "Пенза": (53.195, 45.018),
    "Петрозаводск": (61.790, 34.390),
    "Псков": (57.814, 28.350),
    "Рязань": (54.629, 39.736),
    "Саранск": (54.187, 45.183),
    "Саратов": (51.533, 46.034),
    "Смоленск": (54.782, 32.045),
    "Ставрополь": (45.044, 41.969),
    "Сыктывкар": (61.668, 50.836),
    "Тамбов": (52.721, 41.452),
    "Тверь": (56.859, 35.912),
    "Томск": (56.484, 84.948),
    "Тула": (54.193, 37.617),
    "Тюмень": (57.153, 65.534),
    "Улан-Удэ": (51.834, 107.584),
    "Ульяновск": (54.314, 48.403),
    "Хабаровск": (48.480, 135.072),
    "Чебоксары": (56.146, 47.251),
    "Чита": (52.034, 113.499),
    "Якутск": (62.028, 129.732),
    "Ярославль": (57.626, 39.894),
}

# EN: City in the Avito link path: avito.ru/<city>/vakansii/... (saved-search redirect links do not have it).
# RU: Город в пути ссылки Avito: avito.ru/<город>/vakansii/... (у ссылок-редиректов автопоиска его нет).
AVITO_SLUGS: dict[str, str] = {
    "moskva": "Москва",
    "sankt-peterburg": "Санкт-Петербург",
    "novosibirsk": "Новосибирск",
    "ekaterinburg": "Екатеринбург",
    "kazan": "Казань",
    "nizhniy_novgorod": "Нижний Новгород",
    "krasnoyarsk": "Красноярск",
    "chelyabinsk": "Челябинск",
    "samara": "Самара",
    "ufa": "Уфа",
    "rostov-na-donu": "Ростов-на-Дону",
    "krasnodar": "Краснодар",
    "omsk": "Омск",
    "voronezh": "Воронеж",
    "perm": "Пермь",
    "volgograd": "Волгоград",
    "orenburg": "Оренбург",
    "penza": "Пенза",
    "saratov": "Саратов",
    "ulyanovsk": "Ульяновск",
}

UNKNOWN_DISTANCE = 1_000_000.0


def normalize(value: str | None) -> str:
    """EN: For comparison: NFKC, case-folded, the letter yo folded to ye, whitespace collapsed.
    RU: Для сравнения: NFKC, без регистра, ё -> е, пробелы схлопнуты.
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(text.split())


def _pattern(name: str) -> re.Pattern[str]:
    # EN: A city name must not match inside a longer word or a hyphenated name:
    #   word boundaries on both sides, a hyphen counts as part of the word.
    # RU: Название города не должно находиться внутри более длинного слова или имени через дефис:
    #   границы слова с обеих сторон, дефис считается частью слова.
    return re.compile(r"(?<![\w-])" + re.escape(normalize(name)) + r"(?![\w-])")


# EN: The working table: CITY_COORDS plus EXTRA_CITIES. Rebuilt by set_extra_cities().
# RU: Рабочая таблица: CITY_COORDS плюс EXTRA_CITIES. Пересобирается в set_extra_cities().
_COORDS: dict[str, tuple[float, float]] = {}
_SLUGS: dict[str, str] = {}
_PATTERNS: list[tuple[str, re.Pattern[str]]] = []
_CANONICAL: dict[str, str] = {}


def set_extra_cities(extra: Iterable[tuple[str, float, float, str | None]] = ()) -> None:
    """EN: The built-in table plus extra cities (name, latitude, longitude, Avito slug or None).
       Replaces the previous extra set, so calling it again with () goes back to the built-in table.
    RU: Встроенная таблица плюс дополнительные города (название, широта, долгота, slug Авито или None).
       Заменяет прежний набор: повторный вызов с () возвращает только встроенную таблицу.
    """
    _COORDS.clear()
    _COORDS.update(CITY_COORDS)
    _SLUGS.clear()
    _SLUGS.update(AVITO_SLUGS)
    for name, lat, lon, slug in extra:
        _COORDS[name] = (lat, lon)
        if slug:
            _SLUGS[slug.lower()] = name
    # EN: Longer names first: a hyphenated "<Town>-<Suffix>" is found before "<Town>".
    # RU: Длинные имена первыми: имя через дефис «<Город>-<Часть>» находится раньше, чем «<Город>».
    _PATTERNS[:] = [(name, _pattern(name)) for name in sorted(_COORDS, key=len, reverse=True)]
    _CANONICAL.clear()
    _CANONICAL.update({normalize(name): name for name in _COORDS})


set_extra_cities()


def canonical_city(value: str | None) -> str | None:
    """EN: Lower-case, "city of ..." or address-like spellings of a known city -> its canonical name.
       Not in the table -> the original string.
    RU: Известный город строчными буквами, с «г.» или в виде адреса -> его каноническое название.
       Нет в таблице -> исходная строка.
    """
    text = normalize(value)
    if not text:
        return None
    if text in _CANONICAL:
        return _CANONICAL[text]
    found = detect_city(value)
    return found or (value.strip() if value else None)


def detect_city(text: str | None) -> str | None:
    """EN: The first city from the table mentioned in the text (address, location line).
    RU: Первый город из таблицы, упомянутый в тексте (адрес, строка местоположения).
    """
    normalized = normalize(text)
    if not normalized:
        return None
    best: tuple[int, str] | None = None
    for name, pattern in _PATTERNS:
        match = pattern.search(normalized)
        if match and (best is None or match.start() < best[0]):
            best = (match.start(), name)
    return best[1] if best else None


def city_from_avito_url(url: str | None) -> str | None:
    if not url:
        return None
    parts = [part for part in urlsplit(url).path.split("/") if part]
    return _SLUGS.get(parts[0].lower()) if parts else None


def distance_km(city_a: str | None, city_b: str | None) -> float:
    a = _COORDS.get(canonical_city(city_a) or "")
    b = _COORDS.get(canonical_city(city_b) or "")
    if a is None or b is None:
        return UNKNOWN_DISTANCE
    lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(h))


def same_city(city: str | None, target: str | None) -> bool:
    return bool(city and target) and normalize(canonical_city(city)) == normalize(canonical_city(target))


def city_rank(city: str | None, priority_city: str | None) -> tuple[int, float]:
    """EN: Sort key: (0, 0) - priority city, (1, km) - known city, (2, inf) - unknown city.
    RU: Ключ сортировки: (0, 0) - приоритетный город, (1, км) - известный, (2, ∞) - неизвестный.
    """
    if not priority_city:
        return (0, 0.0)
    if same_city(city, priority_city):
        return (0, 0.0)
    distance = distance_km(city, priority_city)
    return (1, distance) if distance < UNKNOWN_DISTANCE else (2, UNKNOWN_DISTANCE)
