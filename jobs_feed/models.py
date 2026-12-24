from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import re
import unicodedata
from typing import Literal


Source = Literal["hh.ru", "avito.ru"]
LinkKind = Literal["vacancy", "search", "none"]


def title_key(title: str | None) -> str:
    """Ключ склейки по названию (2026-12-24): без регистра, ё = е, без кавычек и знаков.
    «Администратор магазина «Пятёрочка»» = «администратор магазина пятерочка»."""
    text = unicodedata.normalize("NFKC", title or "").casefold().replace("ё", "е")
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def _normalize(value: str | None) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(normalized.split())


@dataclass(frozen=True, slots=True)
class Vacancy:
    source: Source
    source_id: str | None
    title: str
    company: str | None
    salary: str | None
    city: str | None
    location: str | None
    url: str | None
    link_kind: LinkKind
    email_date: datetime | None
    # 2026-12-09: ссылка на конкретную карточку конкретного письма
    # («<sha256 письма>#<номер карточки>»). Её ставит parse_email() карточкам без ID,
    # чтобы разные вакансии с одинаковыми полями не склеивались.
    card_ref: str | None = None
    # 2026-12-24: весь текст карточки в письме - для стоп-слов Авито. В БД не пишется и в ключи не входит.
    card_text: str | None = field(default=None, compare=False, repr=False)

    @property
    def title_key(self) -> str:
        return title_key(self.title)

    @property
    def dedupe_method(self) -> Literal["source_id", "card_ref", "content_fingerprint"]:
        if self.source_id:
            return "source_id"
        if self.card_ref:
            return "card_ref"
        return "content_fingerprint"

    @property
    def dedupe_key(self) -> str:
        # Основной ключ: ID вакансии на сайте (hh.ru — /vacancy/<id>, Avito — itemId).
        if self.source_id:
            return f"{self.source}:{self.source_id}"

        # Карточка без ID: ключ привязан к письму и позиции карточки в нём.
        # Повторная обработка того же письма даёт тот же ключ (идемпотентно),
        # но две разные карточки с одинаковыми полями не сливаются в одну.
        if self.card_ref:
            digest = sha256(self.card_ref.encode("utf-8")).hexdigest()
            return f"{self.source}:card:{digest}"

        # Последний вариант — только для Vacancy, созданных вручную без card_ref.
        identity = "\x1f".join(
            (
                self.source,
                _normalize(self.title),
                _normalize(self.company),
                _normalize(self.salary),
                _normalize(self.city),
                _normalize(self.location),
            )
        )
        digest = sha256(identity.encode("utf-8")).hexdigest()
        return f"{self.source}:fingerprint:{digest}"


# 2026-12-09: зарплата только извлекается для карточки, фильтра по зарплате нет
# (решение пользователя: присылать любые вакансии).
# Сумма: «47000», «47 000», «1 500», «50 тыс.»; разделитель тысяч — пробел/nbsp.
_AMOUNT = r"\d{1,3}(?:[ \u00a0\u202f]?\d{3})*(?:[.,]\d+)?(?:\s*тыс\.?)?"
_CURRENCY = r"(?:₽|руб(?:л(?:ей|я|ь)|\.)?|р\.|\$|€|usd|eur)"
_SALARY_PATTERN = re.compile(
    # Перед суммой не должно быть буквы/цифры/«/»: иначе «2/2 45 000 ₽» давало «2 45 000 ₽».
    r"(?<![\w/.,:])"
    r"(?:(?:от|до)\s+)?" + _AMOUNT
    # Вилка: «от 47 000 до 54 000», «47 000 – 54 000», «от 47 000 ₽ до 54 000 ₽».
    + r"(?:(?:\s*" + _CURRENCY + r")?\s*(?:[-–—]|до)\s*" + _AMOUNT + r")?"
    + r"\s*" + _CURRENCY + r"(?!\w)"
    + r"(?:\s+(?:за|в)\s+(?:месяц|мес\.?|день|час|смену|неделю|сутки))?"
    + r"(?:\s+(?:на\s+руки|до\s+вычета\s+налогов))?",
    re.IGNORECASE,
)


def extract_salary(text: str) -> str | None:
    match = _SALARY_PATTERN.search(text)
    if not match:
        return None
    return " ".join(match.group(0).replace("\u00a0", " ").replace("\u202f", " ").split())
