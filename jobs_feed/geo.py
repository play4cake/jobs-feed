"""Cities: detection in card text/links and the distance to the priority city.

2026-12-24 (1.2.0): vacancies with the same title are merged and only one is sent.
PRIORITY_CITY (Samara) takes precedence. If there is no such vacancy in Samara, the one from
the nearest city is sent (straight-line distance, city-centre coordinates below). A city not in
the table counts as the farthest: such a vacancy is sent only if there is no other option.
"""

from __future__ import annotations

from math import asin, cos, radians, sin, sqrt
import re
import unicodedata
from urllib.parse import urlsplit


# City-centre coordinates (latitude, longitude), ~1 km accuracy - enough to pick the "nearest".
CITY_COORDS: dict[str, tuple[float, float]] = {
    # Samara region
    "Самара": (53.195, 50.100),
    "Новокуйбышевск": (53.099, 49.948),
    "Смышляевка": (53.250, 50.380),
    "Кинель": (53.221, 50.634),
    "Чапаевск": (52.977, 49.717),
    "Безенчук": (52.980, 49.430),
    "Красный Яр": (53.500, 50.390),
    "Тольятти": (53.508, 49.420),
    "Жигулёвск": (53.401, 49.495),
    "Богатое": (53.060, 51.330),
    "Отрадный": (53.377, 51.345),
    "Нефтегорск": (52.797, 51.164),
    "Кинель-Черкассы": (53.470, 51.480),
    "Октябрьск": (53.164, 48.671),
    "Сызрань": (53.155, 48.474),
    "Похвистнево": (53.651, 52.123),
    # Neighbouring regions and major cities
    "Димитровград": (54.217, 49.626),
    "Бугуруслан": (53.656, 52.442),
    "Ульяновск": (54.314, 48.403),
    "Бузулук": (52.788, 52.262),
    "Балаково": (52.027, 47.783),
    "Бугульма": (54.537, 52.797),
    "Альметьевск": (54.901, 52.297),
    "Казань": (55.796, 49.108),
    "Набережные Челны": (55.743, 52.396),
    "Пенза": (53.195, 45.018),
    "Саратов": (51.533, 46.034),
    "Оренбург": (51.768, 55.097),
    "Чебоксары": (56.146, 47.251),
    "Уфа": (54.735, 55.958),
    "Нижний Новгород": (56.327, 44.006),
    "Волгоград": (48.708, 44.513),
    "Екатеринбург": (56.838, 60.597),
    "Москва": (55.756, 37.617),
    "Краснодар": (45.035, 38.975),
    "Санкт-Петербург": (59.939, 30.316),
    "Новосибирск": (55.030, 82.920),
}

# City in the Avito link path: avito.ru/<city>/vakansii/... (saved-search redirect links do not have it).
AVITO_SLUGS: dict[str, str] = {
    "samara": "Самара",
    "novokuybyshevsk": "Новокуйбышевск",
    "kinel": "Кинель",
    "chapaevsk": "Чапаевск",
    "tolyatti": "Тольятти",
    "zhigulevsk": "Жигулёвск",
    "otradnyy": "Отрадный",
    "neftegorsk": "Нефтегорск",
    "oktyabrsk": "Октябрьск",
    "syzran": "Сызрань",
    "pohvistnevo": "Похвистнево",
    "dimitrovgrad": "Димитровград",
    "ulyanovsk": "Ульяновск",
    "buzuluk": "Бузулук",
    "kazan": "Казань",
    "penza": "Пенза",
    "saratov": "Саратов",
    "orenburg": "Оренбург",
    "ufa": "Уфа",
    "moskva": "Москва",
    "sankt-peterburg": "Санкт-Петербург",
}

UNKNOWN_DISTANCE = 1_000_000.0


def normalize(value: str | None) -> str:
    """For comparison: NFKC, case-folded, the letter yo folded to ye, whitespace collapsed."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(text.split())


def _pattern(name: str) -> re.Pattern[str]:
    # "Samara" must not match inside "Samara region" (Samarskaya oblast): word boundaries on both sides.
    return re.compile(r"(?<![\w-])" + re.escape(normalize(name)) + r"(?![\w-])")


# Longer names first: "Kinel-Cherkassy" before "Kinel".
_PATTERNS = [(name, _pattern(name)) for name in sorted(CITY_COORDS, key=len, reverse=True)]
_CANONICAL = {normalize(name): name for name in CITY_COORDS}


def canonical_city(value: str | None) -> str | None:
    """Lower-case, "city of ..." or address-like spellings of a known city -> its canonical name.
    Not in the table -> the original string."""
    text = normalize(value)
    if not text:
        return None
    if text in _CANONICAL:
        return _CANONICAL[text]
    found = detect_city(value)
    return found or (value.strip() if value else None)


def detect_city(text: str | None) -> str | None:
    """The first city from the table mentioned in the text (address, location line)."""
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
    return AVITO_SLUGS.get(parts[0].lower()) if parts else None


def distance_km(city_a: str | None, city_b: str | None) -> float:
    a = CITY_COORDS.get(canonical_city(city_a) or "")
    b = CITY_COORDS.get(canonical_city(city_b) or "")
    if a is None or b is None:
        return UNKNOWN_DISTANCE
    lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(h))


def same_city(city: str | None, target: str | None) -> bool:
    return bool(city and target) and normalize(canonical_city(city)) == normalize(canonical_city(target))


def city_rank(city: str | None, priority_city: str | None) -> tuple[int, float]:
    """Sort key: (0, 0) - priority city, (1, km) - known city, (2, inf) - unknown city."""
    if not priority_city:
        return (0, 0.0)
    if same_city(city, priority_city):
        return (0, 0.0)
    distance = distance_km(city, priority_city)
    return (1, distance) if distance < UNKNOWN_DISTANCE else (2, UNKNOWN_DISTANCE)
